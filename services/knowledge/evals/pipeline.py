"""Runs the cases through the real knowledge service.

`run` hands a model the messages of a case directly. `ask` stores every
case's messages in a scratch database, starts the service, and puts each
question to its /ask route, so the grade also covers search, the limits on
what the model is shown, and the checks the service applies to the reply.
The harness stands in for the ai service: the knowledge service sends it the
prompt it built, and the harness forwards that to the model under test.
"""

import asyncio
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import time as clock_time
from datetime import timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol

import httpx
import psycopg
from evals.cases import Case, MessageRef
from evals.prompt import ABSTENTION, Prompt
from evals.provider import Completion, ModelId, Provider, ProviderError
from evals.runner import Attempt, Run
from evals.scoring import CITATION
from psycopg import sql

SERVICE_DIRECTORY = Path(__file__).parent.parent
SERVICE_URL = "http://127.0.0.1:8012"
# Far from real Discord IDs, so a scratch database is recognisable as one.
FIRST_CHANNEL = 9_000_001
IDS_PER_CASE = 1_000


@dataclass(frozen=True)
class StoredMessage:
    message_id: int
    channel_id: int
    author_id: int
    content: str
    created_at: datetime


@dataclass(frozen=True)
class Seeded:
    """Where each case's messages went, and how to read a citation back."""

    rows: tuple[StoredMessage, ...]
    channels: dict[str, int]
    refs: dict[int, MessageRef]


def seed(cases: tuple[Case, ...]) -> Seeded:
    """Gives every case its own channel and every message a minute of its own.

    The cases carry a date and no time; the service looks at the conversation
    around a match, so messages of one day are spaced a minute apart in the
    order the case lists them.
    """
    rows: list[StoredMessage] = []
    channels: dict[str, int] = {}
    refs: dict[int, MessageRef] = {}
    for index, case in enumerate(cases):
        if len(case.messages) >= IDS_PER_CASE:
            raise ValueError(f"{case.id}: more than {IDS_PER_CASE - 1} messages")
        channels[case.id] = FIRST_CHANNEL + index
        base = (index + 1) * IDS_PER_CASE
        authors = list(dict.fromkeys(message.author for message in case.messages))
        for position, message in enumerate(case.messages):
            message_id = base + position
            refs[message_id] = message.ref
            posted = datetime.combine(message.posted, clock_time(12), UTC)
            rows.append(
                StoredMessage(
                    message_id=message_id,
                    channel_id=channels[case.id],
                    author_id=base + authors.index(message.author),
                    content=message.text,
                    created_at=posted + timedelta(minutes=position),
                )
            )
    return Seeded(tuple(rows), channels, refs)


def as_case_answer(response: dict[str, object], case: Case, seeded: Seeded) -> str:
    """Rewrites the service's reply into what the case's checks expect.

    The service numbers the messages it found, not the case's. Each citation
    is mapped back to the case's own number; a message of another case keeps
    its stored ID, which no case uses, so it is graded as a wrong citation.
    """
    if response["status"] == "nothing_found":
        return ABSTENTION
    own = {message.ref for message in case.messages}
    numbers: dict[int, int] = {}
    for source in response.get("sources", []):  # type: ignore[union-attr]
        message_id = int(source["message_id"])
        ref = seeded.refs.get(message_id)
        in_case = message_id // IDS_PER_CASE == seeded.channels[case.id] - FIRST_CHANNEL + 1
        numbers[int(source["number"])] = ref if in_case and ref in own else message_id

    def renumber(match: re.Match[str]) -> str:
        cited = [numbers[int(part)] for part in match.group(1).split(",")]
        return "[" + ", ".join(str(number) for number in cited) + "]"

    return CITATION.sub(renumber, str(response["answer"]))


class Service(Protocol):
    async def ask(self, asker_id: int, question: str, channel_ids: list[int]) -> dict: ...


class ModelUnderTest:
    """The model the stand-in ai service forwards to, and what it last did."""

    def __init__(self) -> None:
        self.model: ModelId | None = None
        self.completion: Completion | None = None


async def run_pipeline(
    service: Service,
    under_test: ModelUnderTest,
    models: tuple[ModelId, ...],
    cases: tuple[Case, ...],
    repeats: int,
    pooled: bool,
) -> Run:
    """Asks the service every case once per model and repeat, one at a time."""
    seeded = seed(cases)
    started_at = datetime.now(UTC)
    attempts: list[Attempt] = []
    asker = 0
    for model in models:
        under_test.model = model
        for repeat in range(1, repeats + 1):
            for case in cases:
                # A new member each time, so the per-member limits never apply.
                asker += 1
                channels = list(seeded.channels.values()) if pooled else [seeded.channels[case.id]]
                under_test.completion = None
                clock = time.perf_counter()
                answer, error = None, None
                try:
                    response = await service.ask(asker, case.question, channels)
                    if response["status"] == "limited":
                        raise ProviderError(f"the service limited the question: {response}")
                    answer = as_case_answer(response, case, seeded)
                except ProviderError as failure:
                    error = str(failure)
                completion = under_test.completion
                attempts.append(
                    Attempt(
                        model=model,
                        case_id=case.id,
                        repeat=repeat,
                        answer=answer,
                        first_token_seconds=completion and completion.first_token_seconds,
                        total_seconds=None if answer is None else time.perf_counter() - clock,
                        reasoning=completion and completion.reasoning,
                        error=error,
                    )
                )
    return Run(started_at=started_at, models=models, repeats=repeats, attempts=tuple(attempts))


class HttpService:
    def __init__(self, client: httpx.AsyncClient, api_key: str, url: str = SERVICE_URL) -> None:
        self._client = client
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._url = url

    async def ask(self, asker_id: int, question: str, channel_ids: list[int]) -> dict:
        body = {"asker_id": asker_id, "question": question, "channel_ids": channel_ids}
        try:
            response = await self._client.post(f"{self._url}/ask", json=body, headers=self._headers)
        except httpx.HTTPError as error:
            raise ProviderError(f"{type(error).__name__}: {error}") from error
        if response.status_code != httpx.codes.OK:
            raise ProviderError(f"the service answered {response.status_code}: {response.text}")
        return response.json()


@contextmanager
def stand_in_ai(
    provider: Provider, under_test: ModelUnderTest, loop: asyncio.AbstractEventLoop
) -> Iterator[str]:
    """Serves POST /knowledge/answer like the ai service and yields its URL."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = Prompt(system=body["system"], user=body["prompt"])
            assert under_test.model is not None
            pending = asyncio.run_coroutine_threadsafe(
                provider.complete(under_test.model, prompt), loop
            )
            try:
                completion = pending.result()
            except ProviderError as error:
                self._reply(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
                return
            under_test.completion = completion
            self._reply(HTTPStatus.OK, {"answer": completion.text})

        def _reply(self, status: HTTPStatus, body: dict[str, str]) -> None:
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@dataclass(frozen=True)
class Database:
    host: str
    port: str
    user: str
    password: str
    name: str

    @classmethod
    def from_environment(cls) -> "Database":
        return cls(
            host=os.environ.get("DB_HOST", "localhost"),
            port=os.environ.get("DB_PORT", "5432"),
            user=os.environ.get("DB_USER", "swecc"),
            password=os.environ.get("DB_PASSWORD", "swecc_dev_password"),
            name=os.environ.get("KNOWLEDGE_EVAL_DB_NAME", "swecc_evals"),
        )

    def connect(self, name: str | None = None) -> psycopg.Connection:
        return psycopg.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            dbname=name or self.name,
            autocommit=True,
        )

    def create_if_missing(self) -> None:
        with self.connect("postgres") as connection:
            exists = connection.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (self.name,)
            ).fetchone()
            if not exists:
                connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.name)))

    def replace_messages(self, rows: tuple[StoredMessage, ...]) -> None:
        """Empties the scratch database and stores the cases' messages."""
        with self.connect() as connection, connection.transaction():
            connection.execute("TRUNCATE knowledge.message, knowledge.opt_out, knowledge.ask")
            with connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO knowledge.message"
                    " (message_id, channel_id, author_id, content, created_at)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    [
                        (row.message_id, row.channel_id, row.author_id, row.content, row.created_at)
                        for row in rows
                    ],
                )


@asynccontextmanager
async def running_service(
    database: Database, ai_url: str, api_key: str, channels: Iterable[int], log: Path
) -> AsyncIterator[None]:
    """Builds the service, runs it against the scratch database, and stops it after."""
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(directory) / "knowledge"
        subprocess.run(["go", "build", "-o", binary, "."], cwd=SERVICE_DIRECTORY, check=True)
        environment = os.environ | {
            "DB_HOST": database.host,
            "DB_PORT": database.port,
            "DB_USER": database.user,
            "DB_PASSWORD": database.password,
            "DB_NAME": database.name,
            "AI_API_URL": ai_url,
            "KNOWLEDGE_API_KEY": api_key,
            # /ask only reads captured channels. The per-member and daily limits are lifted.
            "KNOWLEDGE_CHANNEL_IDS": ",".join(map(str, channels)),
            "KNOWLEDGE_ASK_MEMBER_DAILY": "1000000",
            "KNOWLEDGE_ASK_SERVER_DAILY": "1000000",
            "RABBIT_HOST": os.environ.get("RABBIT_HOST", "localhost"),
        }
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("w") as output:
            process = subprocess.Popen(
                [binary, "serve"], env=environment, stdout=output, stderr=subprocess.STDOUT
            )
            try:
                await _until_answering(process, log)
                yield
            finally:
                process.terminate()
                process.wait(timeout=10)


async def _until_answering(process: subprocess.Popen[bytes], log: Path) -> None:
    """Any answer will do: /health stays 503 without RabbitMQ, which an eval does not need."""
    async with httpx.AsyncClient() as client:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError(f"the knowledge service stopped; see {log}")
            try:
                await client.get(f"{SERVICE_URL}/health")
                return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
    raise RuntimeError(f"the knowledge service did not start; see {log}")


async def ask_all(
    provider: Provider,
    models: tuple[ModelId, ...],
    cases: tuple[Case, ...],
    repeats: int,
    pooled: bool,
    log: Path,
) -> Run:
    database = Database.from_environment()
    database.create_if_missing()
    under_test = ModelUnderTest()
    seeded = seed(cases)
    api_key = secrets.token_hex(16)
    with stand_in_ai(provider, under_test, asyncio.get_running_loop()) as ai_url:
        # Starting the service applies its migrations to the scratch database.
        async with running_service(database, ai_url, api_key, seeded.channels.values(), log):
            database.replace_messages(seeded.rows)
            async with httpx.AsyncClient(timeout=httpx.Timeout(150)) as client:
                return await run_pipeline(
                    HttpService(client, api_key), under_test, models, cases, repeats, pooled
                )
