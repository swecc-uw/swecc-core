import asyncio
import json
from collections.abc import Awaitable, Callable

import aio_pika
import httpx
from app.config import Settings
from app.consumer import EXCHANGE
from app.ids import MessageId
from app.main import create_app
from app.models import Message
from app.store import MessageStore
from tests.factories import MESSAGE_ID
from tests.test_events import BOT_DELETE, BOT_EDIT, BOT_MESSAGE, BOT_OPT_OUT, Payload


async def eventually(
    read: Callable[[], Awaitable[Message | None]], accept: Callable[[Message | None], bool]
) -> Message | None:
    for _ in range(100):
        row = await read()
        if accept(row):
            return row
        await asyncio.sleep(0.05)
    raise TimeoutError


async def test_events_published_by_the_bot_reach_the_database(
    settings: Settings, store: MessageStore
) -> None:
    app = create_app(settings)
    async with app.router.lifespan_context(app), await aio_pika.connect(settings.amqp_url) as bot:
        exchange = await (await bot.channel()).declare_exchange(
            EXCHANGE, aio_pika.ExchangeType.TOPIC
        )

        async def publish(payload: Payload, routing_key: str) -> None:
            message = aio_pika.Message(json.dumps(dict(payload)).encode())
            await exchange.publish(message, routing_key)

        def read() -> Awaitable[Message | None]:
            return store.get(MESSAGE_ID)

        await publish(BOT_MESSAGE, "discord.message")
        stored = await eventually(read, lambda row: row is not None)
        assert stored is not None
        assert stored.content == "got my invite 9 days after"

        await publish(BOT_EDIT, "discord.message.edit")
        await eventually(read, lambda row: row is not None and row.content == "9 days")

        await publish(BOT_DELETE, "discord.message.delete")
        await eventually(read, lambda row: row is None)

        await publish(BOT_MESSAGE, "discord.message")
        await eventually(read, lambda row: row is not None)
        await publish(BOT_OPT_OUT, "discord.knowledge.opt_out")
        await eventually(read, lambda row: row is None)
        await publish(BOT_MESSAGE, "discord.message")
        await publish({**BOT_MESSAGE, "message_id": 7, "discord_id": 4401}, "discord.message")
        await eventually(lambda: store.get(MessageId(7)), lambda row: row is not None)
        assert await store.get(MESSAGE_ID) is None

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://knowledge"
        ) as client:
            health = await client.get("/health")
        assert health.json() == {"consumer_connected": True, "watched_channels": 1}
