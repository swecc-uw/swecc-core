from dataclasses import dataclass, field

from app.capture import Applied, Outcome
from app.consumer import CaptureConsumer
from app.events import DiscordEvent
from tests.factories import deleted


@dataclass
class RecordedDelivery:
    body: bytes
    settled: list[str] = field(default_factory=list)

    async def ack(self) -> None:
        self.settled.append("ack")

    async def nack(self, *, requeue: bool) -> None:
        self.settled.append(f"nack requeue={requeue}")

    async def reject(self, *, requeue: bool) -> None:
        self.settled.append(f"reject requeue={requeue}")


@dataclass
class RecordingHandler:
    fails: bool = False
    seen: list[DiscordEvent] = field(default_factory=list)

    async def handle(self, event: DiscordEvent) -> Outcome:
        self.seen.append(event)
        if self.fails:
            raise ConnectionError("database unavailable")
        return Applied.DELETED


def consumer(handler: RecordingHandler) -> CaptureConsumer:
    return CaptureConsumer("amqp://unused", handler, retry_delay_seconds=0)


async def test_valid_event_reaches_the_handler_and_is_acknowledged() -> None:
    handler = RecordingHandler()
    delivery = RecordedDelivery(deleted().model_dump_json().encode())

    await consumer(handler).on_delivery(delivery)

    assert handler.seen == [deleted()]
    assert delivery.settled == ["ack"]


async def test_malformed_event_is_dropped_without_reaching_the_handler() -> None:
    handler = RecordingHandler()
    delivery = RecordedDelivery(b'{"event_type": "message"}')

    await consumer(handler).on_delivery(delivery)

    assert handler.seen == []
    assert delivery.settled == ["reject requeue=False"]


async def test_event_is_requeued_when_it_cannot_be_applied() -> None:
    delivery = RecordedDelivery(deleted().model_dump_json().encode())

    await consumer(RecordingHandler(fails=True)).on_delivery(delivery)

    assert delivery.settled == ["nack requeue=True"]
