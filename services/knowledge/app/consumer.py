import asyncio
import logging
from typing import TYPE_CHECKING, Protocol

import aio_pika
from app.capture import Outcome
from app.events import DiscordEvent, parse_event
from pydantic import ValidationError

if TYPE_CHECKING:
    from aio_pika.abc import AbstractRobustConnection

LOGGER = logging.getLogger(__name__)

EXCHANGE = "swecc-bot-exchange"
QUEUE = "knowledge.discord-message"
ROUTING_KEYS = (
    "discord.message",
    "discord.message.edit",
    "discord.message.delete",
    "discord.knowledge.opt_out",
    "discord.knowledge.opt_in",
    "discord.member.leave",
)


class Delivery(Protocol):
    @property
    def body(self) -> bytes: ...

    async def ack(self) -> None: ...

    async def nack(self, *, requeue: bool) -> None: ...

    async def reject(self, *, requeue: bool) -> None: ...


class EventHandler(Protocol):
    async def handle(self, event: DiscordEvent) -> Outcome: ...


class CaptureConsumer:
    def __init__(
        self, amqp_url: str, capture: EventHandler, retry_delay_seconds: float = 1.0
    ) -> None:
        self._amqp_url = amqp_url
        self._capture = capture
        self._retry_delay_seconds = retry_delay_seconds
        self._connection: AbstractRobustConnection | None = None

    @property
    def connected(self) -> bool:
        return self._connection is not None and not self._connection.is_closed

    async def start(self) -> None:
        self._connection = await aio_pika.connect_robust(self._amqp_url)
        channel = await self._connection.channel()
        await channel.set_qos(prefetch_count=1)
        exchange = await channel.declare_exchange(EXCHANGE, aio_pika.ExchangeType.TOPIC)
        queue = await channel.declare_queue(QUEUE, durable=True)
        for routing_key in ROUTING_KEYS:
            await queue.bind(exchange, routing_key)
        await queue.consume(self.on_delivery)
        LOGGER.info("consuming %s from %s", ", ".join(ROUTING_KEYS), EXCHANGE)

    async def stop(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None

    async def on_delivery(self, delivery: Delivery) -> None:
        try:
            event = parse_event(delivery.body)
        except ValidationError as error:
            LOGGER.warning("dropping malformed event: %s", _summary(error))
            await delivery.reject(requeue=False)
            return
        try:
            outcome = await self._capture.handle(event)
        except Exception:
            LOGGER.exception("could not apply %s for %s", event.event_type, event.subject)
            await asyncio.sleep(self._retry_delay_seconds)
            await delivery.nack(requeue=True)
            return
        LOGGER.info("%s for %s: %s", event.event_type, event.subject, outcome)
        await delivery.ack()


def _summary(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in detail['loc'])}: {detail['msg']}"
        for detail in error.errors(include_input=False)
    )
