# /// script
# requires-python = ">=3.12"
# dependencies = ["aio-pika>=9.5", "asyncpg>=0.30", "httpx>=0.28"]
# ///
"""Runs one knowledge service image and measures it.

Needs Postgres (migrated with `make migrate` in services/knowledge) and
RabbitMQ on localhost, a Docker daemon using cgroup v1, and the image built.

    uv run bench.py knowledge-python knowledge-go knowledge-rust --rounds 3
"""

import argparse
import asyncio
import json
import statistics
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aio_pika
import asyncpg
import httpx

EXCHANGE = "swecc-bot-exchange"
QUEUE = "knowledge.discord-message"
WATCHED, UNWATCHED = 88421, 5
AUTHOR, OTHER_AUTHOR = 4410, 4401
POSTED_AT = datetime(2026, 10, 14, 21, 7, 44, tzinfo=UTC)
CONTAINER = "knowledge-bench"
DATABASE = "postgresql://swecc:swecc_dev_password@localhost/swecc"
CGROUP = Path("/sys/fs/cgroup")
MB = 1024 * 1024


def created(message_id: int, **overrides: object) -> dict[str, object]:
    return {
        "discord_id": AUTHOR,
        "channel_id": WATCHED,
        "content": "got my invite 9 days after applying, then the OA a week later",
        "event_type": "message",
        "message_id": message_id,
        "created_at": POSTED_AT.isoformat(),
        "parent_channel_id": None,
        "reply_to_id": None,
        "author_is_bot": False,
        "author_verified": True,
        "author_joined_at": (POSTED_AT - timedelta(days=400)).isoformat(),
    } | overrides


def edited(message_id: int, content: str, minutes: int) -> dict[str, object]:
    return {
        "message_id": message_id,
        "channel_id": WATCHED,
        "content": content,
        "edited_at": (POSTED_AT + timedelta(minutes=minutes)).isoformat(),
        "event_type": "message_edit",
    }


def deleted(message_id: int) -> dict[str, object]:
    return {"message_id": message_id, "channel_id": WATCHED, "event_type": "message_delete"}


def member(event_type: str, hours: float, author: int = AUTHOR) -> dict[str, object]:
    return {
        "discord_id": author,
        "requested_at": (POSTED_AT + timedelta(hours=hours)).isoformat(),
        "event_type": event_type,
    }


ROUTING_KEYS = {
    "message": "discord.message",
    "message_edit": "discord.message.edit",
    "message_delete": "discord.message.delete",
    "knowledge_opt_out": "discord.knowledge.opt_out",
    "knowledge_opt_in": "discord.knowledge.opt_in",
    "member_leave": "discord.member.leave",
}


class Bench:
    def __init__(self, exchange: aio_pika.abc.AbstractExchange, db: asyncpg.Connection) -> None:
        self.exchange = exchange
        self.db = db

    async def publish(self, *payloads: dict[str, object]) -> None:
        for payload in payloads:
            body = json.dumps(payload).encode()
            key = ROUTING_KEYS.get(str(payload.get("event_type")), "discord.message")
            await self.exchange.publish(aio_pika.Message(body), key)

    async def content(self, message_id: int) -> str | None:
        return await self.db.fetchval(
            "SELECT content FROM knowledge.message WHERE message_id = $1", message_id
        )

    async def wait_for(self, message_id: int, want: str | None, timeout: float = 120) -> None:
        deadline = time.monotonic() + timeout
        while await self.content(message_id) != want:
            if time.monotonic() > deadline:
                raise TimeoutError(f"message {message_id} never became {want!r}")
            await asyncio.sleep(0.005)

    async def check_behaviour(self) -> None:
        """Each step ends on a marker row, so everything before it has been applied."""
        text = str(created(1)["content"])
        await self.publish(created(1), edited(1, "9 days", 53))
        await self.wait_for(1, "9 days")
        await self.publish(edited(1, "stale", 10), deleted(1), created(2))
        await self.wait_for(2, text)
        assert await self.content(1) is None, "delete was not applied"

        skipped = [
            created(10, channel_id=UNWATCHED),
            created(11, author_is_bot=True),
            created(12, author_verified=False),
            created(13, author_joined_at=(POSTED_AT - timedelta(days=2)).isoformat()),
            created(14, author_joined_at=None),
            created(15, content="   "),
            {"event_type": "message", "content": "predates the new fields", "discord_id": 1},
            {**created(16), "created_at": "2026-10-14T21:07:44"},
            {**created(17), "event_type": "reaction_add"},
        ]
        thread = created(18, channel_id=UNWATCHED, parent_channel_id=WATCHED)
        await self.publish(*skipped, thread, created(3))
        await self.wait_for(3, text)
        stored = await self.db.fetch("SELECT message_id FROM knowledge.message ORDER BY 1")
        assert [row[0] for row in stored] == [2, 3, 18], f"policy differs: {stored}"

        await self.publish(
            created(4, discord_id=OTHER_AUTHOR),
            member("knowledge_opt_out", 1),
            created(5),
            member("knowledge_opt_in", 2),
            created(6),
            created(7, discord_id=OTHER_AUTHOR),
        )
        await self.wait_for(7, text)
        stored = await self.db.fetch("SELECT message_id FROM knowledge.message ORDER BY 1")
        assert [row[0] for row in stored] == [4, 7], f"opt-out differs: {stored}"

        await self.publish(member("knowledge_opt_in", 26), created(8), created(9))
        await self.wait_for(9, text)
        assert await self.content(8) == text, "opt-in after the wait was not honoured"
        await self.publish(
            {"discord_id": AUTHOR, "event_type": "member_leave"},
            created(20, discord_id=OTHER_AUTHOR),
        )
        await self.wait_for(20, text)
        stored = await self.db.fetch("SELECT message_id FROM knowledge.message ORDER BY 1")
        assert [row[0] for row in stored] == [4, 7, 20], f"leave differs: {stored}"

    async def load(self, messages: int, paused: "Container | None" = None) -> float:
        """Publishes a burst and times how long the service takes to work through it.

        The clock covers the publishing too, which holds back the faster services. Given a
        `paused` container, the whole burst is queued before it resumes and the clock starts.
        """
        first = 2_000_000 if paused else 1_000_000
        burst = [
            created(
                first + n, channel_id=WATCHED if n % 10 else UNWATCHED, discord_id=5000 + n % 200
            )
            for n in range(messages)
        ]
        burst += [edited(first + n, "edited", 5) for n in range(1, messages, 20)]
        burst += [deleted(first + n) for n in range(3, messages, 40)]
        marker = first + messages
        if paused:
            docker("pause", paused.id)
        started = time.monotonic()
        await self.publish(*burst, created(marker))
        if paused:
            started = time.monotonic()
            docker("unpause", paused.id)
        await self.wait_for(marker, str(created(marker)["content"]), timeout=600)
        elapsed = time.monotonic() - started
        expected = messages - len(range(0, messages, 10)) - len(range(3, messages, 40)) + 1
        count = await self.db.fetchval(
            "SELECT count(*) FROM knowledge.message WHERE message_id BETWEEN $1 AND $2",
            first,
            marker,
        )
        assert count == expected, f"stored {count} of {expected}"
        return (len(burst) + 1) / elapsed


def docker(*arguments: str) -> str:
    return subprocess.run(
        ["docker", *arguments], check=True, capture_output=True, text=True
    ).stdout.strip()


class Container:
    def __init__(self, image: str) -> None:
        docker("rm", "-f", CONTAINER)
        self.started = time.monotonic()
        self.id = docker(
            "run", "-d", "--name", CONTAINER, "--network", "host", "--memory", "256m",
            "-e", "DB_HOST=localhost", "-e", "RABBIT_HOST=localhost",
            "-e", f"KNOWLEDGE_CHANNEL_IDS={WATCHED}", image,
        )  # fmt: skip

    async def seconds_until_healthy(self) -> float:
        async with httpx.AsyncClient() as client:
            while time.monotonic() - self.started < 60:
                try:
                    health = (await client.get("http://localhost:8012/health")).json()
                    if health == {"consumer_connected": True, "watched_channels": 1}:
                        return time.monotonic() - self.started
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.01)
        raise TimeoutError(docker("logs", "--tail", "20", CONTAINER))

    def _read(self, controller: str, name: str) -> str:
        return (CGROUP / controller / "docker" / self.id / name).read_text()

    def resident_mb(self) -> float:
        stat = dict(line.split() for line in self._read("memory", "memory.stat").splitlines())
        return int(stat["rss"]) / MB

    def peak_mb(self) -> float:
        """Highest charge against the 256 MB limit, page cache included."""
        return int(self._read("memory", "memory.max_usage_in_bytes")) / MB

    def cpu_seconds(self) -> float:
        return int(self._read("cpuacct", "cpuacct.usage")) / 1e9

    def stop(self) -> float:
        started = time.monotonic()
        docker("stop", CONTAINER)
        docker("rm", CONTAINER)
        return time.monotonic() - started


async def measure(image: str, messages: int) -> dict[str, float]:
    db = await asyncpg.connect(DATABASE)
    rabbit = await aio_pika.connect("amqp://guest:guest@localhost/")
    channel = await rabbit.channel()
    await channel.queue_delete(QUEUE)
    await db.execute("TRUNCATE knowledge.message, knowledge.opt_out")
    exchange = await channel.declare_exchange(EXCHANGE, aio_pika.ExchangeType.TOPIC)
    bench = Bench(exchange, db)

    container = Container(image)
    result = {"startup_s": await container.seconds_until_healthy()}
    await bench.check_behaviour()
    await asyncio.sleep(10)
    result["idle_mb"] = container.resident_mb()
    idle_cpu = container.cpu_seconds()
    await asyncio.sleep(10)
    result["idle_cpu_ms_per_min"] = (container.cpu_seconds() - idle_cpu) * 6000

    cpu = container.cpu_seconds()
    result["events_per_s"] = await bench.load(messages)
    result["cpu_ms_per_event"] = (container.cpu_seconds() - cpu) * 1000 / (messages * 1.075 + 1)
    result["after_load_mb"] = container.resident_mb()
    result["peak_mb"] = container.peak_mb()
    result["queued_events_per_s"] = await bench.load(messages, paused=container)
    result["stop_s"] = container.stop()
    result["image_mb"] = int(docker("image", "inspect", image, "--format", "{{.Size}}")) / 1e6
    await rabbit.close()
    await db.close()
    return result


def main() -> None:
    arguments = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments.add_argument("images", nargs="+")
    arguments.add_argument("--rounds", type=int, default=3)
    arguments.add_argument("--messages", type=int, default=20000)
    options = arguments.parse_args()

    report: dict[str, dict[str, float]] = {}
    for round_number in range(options.rounds):
        for image in options.images:
            result = asyncio.run(measure(image, options.messages))
            print(
                round_number,
                image,
                json.dumps({k: round(v, 3) for k, v in result.items()}),
                flush=True,
            )
            for key, value in result.items():
                report.setdefault(key, {}).setdefault(image, [])  # type: ignore[arg-type]
                report[key][image].append(value)  # type: ignore[attr-defined]
    print("\nmedian of", options.rounds, "rounds")
    print(f"{'':22}" + "".join(f"{image:>20}" for image in options.images))
    for key, by_image in report.items():
        medians = (statistics.median(by_image[image]) for image in options.images)  # type: ignore[arg-type]
        print(f"{key:22}" + "".join(f"{value:20.2f}" for value in medians))


if __name__ == "__main__":
    main()
