"""How the RabbitMQ consumers and producers come back after losing their connection."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from app.mq.core.connection_manager import ConnectionManager
from app.mq.core.consumer import AsyncRabbitConsumer
from app.mq.core.producer import AsyncRabbitProducer
from pika.exchange_type import ExchangeType


@pytest.fixture
def callback():
    return AsyncMock()


@pytest.fixture
def consumer(callback):
    return AsyncRabbitConsumer(
        exchange="test-exchange",
        exchange_type=ExchangeType.topic,
        declare_exchange=True,
        queue="test-queue",
        routing_key="test.key",
        callback=callback,
    )


@pytest.fixture
def producer():
    return AsyncRabbitProducer(
        amqp_url="amqp://test",
        exchange="test-exchange",
        exchange_type=ExchangeType.topic,
        routing_key="test.key",
    )


def connected_to(module, connection):
    """Makes the shared connection manager return this connection."""
    manager = patch(f"app.mq.core.{module}.ConnectionManager")
    started = manager.start()
    started.return_value.connect = AsyncMock(return_value=connection)
    return manager


@pytest.fixture
def connect(consumer):
    """Connects the consumer over the given connection."""

    async def _connect(connection):
        manager = connected_to("consumer", connection)
        try:
            await consumer.connect()
        finally:
            manager.stop()

    return _connect


def delivery(redelivered=False):
    return MagicMock(delivery_tag=7, redelivered=redelivered)


def test_closed_channel_is_forgotten(consumer):
    channel = MagicMock()
    consumer.on_channel_open(channel)

    consumer.on_channel_closed(channel, "connection lost")

    # the health monitor reconnects a consumer only if it has no channel
    assert consumer._channel is None


def test_late_close_of_an_old_channel_keeps_the_new_one(consumer):
    old, new = MagicMock(), MagicMock()
    consumer.on_channel_open(old)
    consumer.on_channel_open(new)

    consumer.on_channel_closed(old, "connection lost")

    assert consumer._channel is new


@pytest.mark.asyncio
async def test_connect_while_opening_does_not_open_a_second_channel(connect):
    connection = MagicMock()

    await connect(connection)
    await connect(connection)

    connection.channel.assert_called_once()


@pytest.mark.asyncio
async def test_connection_lost_while_opening_is_retried_on_the_new_one(connect):
    lost, new = MagicMock(), MagicMock()

    await connect(lost)
    await connect(new)

    new.channel.assert_called_once()


def test_messages_are_not_acknowledged_on_delivery(consumer):
    channel = MagicMock()
    consumer.on_channel_open(channel)

    consumer.start_consuming()

    assert channel.basic_consume.call_args.kwargs["auto_ack"] is False


@pytest.mark.asyncio
async def test_message_is_acknowledged_after_its_handler(consumer, callback):
    channel = MagicMock()
    callback.side_effect = lambda *_: channel.basic_ack.assert_not_called()

    await consumer._process_message(channel, delivery(), None, b"body")

    callback.assert_awaited_once_with(b"body", None)
    channel.basic_ack.assert_called_once_with(7)
    channel.basic_nack.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("redelivered, requeue", [(False, True), (True, False)])
async def test_failed_message_is_tried_once_more(consumer, callback, redelivered, requeue):
    channel = MagicMock()
    callback.side_effect = RuntimeError("handler failed")

    await consumer._process_message(channel, delivery(redelivered), None, b"body")

    channel.basic_nack.assert_called_once_with(7, requeue=requeue)
    channel.basic_ack.assert_not_called()


@pytest.mark.asyncio
async def test_message_that_does_not_fit_the_schema_is_dropped(consumer, callback):
    channel = MagicMock()
    consumer.schema = MagicMock(side_effect=ValueError("missing field"))

    await consumer._process_message(channel, delivery(), None, b"{}")

    callback.assert_not_awaited()
    channel.basic_ack.assert_called_once_with(7)


@pytest.mark.asyncio
async def test_message_is_not_settled_on_a_closed_channel(consumer, callback):
    channel = MagicMock(is_open=False)

    await consumer._process_message(channel, delivery(), None, b"body")
    callback.side_effect = RuntimeError("failed")
    await consumer._process_message(channel, delivery(), None, b"body")

    channel.basic_ack.assert_not_called()
    channel.basic_nack.assert_not_called()


def opening(channel):
    """A connection that opens this channel, and declares its exchange, a moment later."""
    channel.exchange_declare.side_effect = lambda callback, **_: callback(None)
    connection = MagicMock()
    connection.channel.side_effect = lambda on_open_callback: (
        asyncio.get_running_loop().call_soon(on_open_callback, channel)
    )
    return connection


@pytest.mark.asyncio
async def test_simultaneous_first_publishes_are_both_sent(producer):
    channel = MagicMock()
    connection = opening(channel)
    manager = connected_to("producer", connection)
    try:
        sent = await asyncio.gather(producer.publish("a"), producer.publish("b"))
    finally:
        manager.stop()

    assert sent == [True, True]
    assert channel.basic_publish.call_count == 2
    connection.channel.assert_called_once()


@pytest.mark.asyncio
async def test_producer_opens_a_new_channel_after_losing_its_own(producer):
    lost, new = MagicMock(), MagicMock()
    manager = connected_to("producer", opening(lost))
    try:
        await producer.publish("a")
        producer.on_channel_closed(lost, "connection lost")
        manager.stop()
        manager = connected_to("producer", opening(new))
        sent = await producer.publish("b")
    finally:
        manager.stop()

    assert sent is True
    new.basic_publish.assert_called_once()


@pytest.mark.asyncio
async def test_simultaneous_connects_share_one_connection():
    ConnectionManager.instance = None
    try:
        with patch("app.mq.core.connection_manager.AsyncioConnection") as connection:
            connection.return_value.is_closed = False
            connection.return_value.is_closing = False
            manager = ConnectionManager()
            connects = asyncio.gather(manager.connect(), manager.connect())
            await asyncio.sleep(0.01)
            manager.on_connection_open(connection.return_value)
            first, second = await connects
    finally:
        ConnectionManager.instance = None

    connection.assert_called_once()
    assert first is second is connection.return_value


@pytest.mark.asyncio
async def test_failed_connection_is_not_kept():
    ConnectionManager.instance = None
    try:
        with patch("app.mq.core.connection_manager.AsyncioConnection"):
            manager = ConnectionManager()
            connect = asyncio.ensure_future(manager.connect())
            await asyncio.sleep(0.01)
            manager.on_connection_open_error(None, "refused")
            result = await connect
    finally:
        ConnectionManager.instance = None

    assert result is None
