"""How a consumer comes back after losing its channel, and when it settles a message."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mq.core.consumer import AsyncRabbitConsumer
from pika.exchange_type import ExchangeType


@pytest.fixture
def callback():
    return AsyncMock()


@pytest.fixture
def consumer(callback):
    return AsyncRabbitConsumer(
        amqp_url="amqp://test",
        exchange="test-exchange",
        exchange_type=ExchangeType.topic,
        declare_exchange=True,
        queue="test-queue",
        routing_key="test.key",
        callback=callback,
    )


@pytest.fixture
def connect(consumer):
    """Connects the consumer over the given connection."""

    async def _connect(connection):
        with patch("mq.core.consumer.ConnectionManager") as manager:
            manager.return_value.connect = AsyncMock(return_value=connection)
            await consumer.connect()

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
async def test_connect_while_opening_does_not_open_a_second_channel(consumer, connect):
    connection = MagicMock()

    await connect(connection)
    await connect(connection)

    connection.channel.assert_called_once()


@pytest.mark.asyncio
async def test_connection_lost_while_opening_is_retried_on_the_new_one(consumer, connect):
    lost, new = MagicMock(), MagicMock()

    await connect(lost)
    await connect(new)

    new.channel.assert_called_once()


@pytest.mark.asyncio
async def test_channel_lost_on_a_live_connection_is_reopened(consumer, connect):
    connection, channel = MagicMock(), MagicMock()
    await connect(connection)
    consumer.on_channel_open(channel)
    consumer.on_channel_closed(channel, "closed by broker")

    await connect(connection)

    assert connection.channel.call_count == 2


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
    callback.side_effect = RuntimeError("Discord is unavailable")

    await consumer._process_message(channel, delivery(redelivered), None, b"body")

    channel.basic_nack.assert_called_once_with(7, requeue=requeue)
    channel.basic_ack.assert_not_called()


@pytest.mark.asyncio
async def test_message_is_not_settled_on_a_closed_channel(consumer, callback):
    channel = MagicMock(is_open=False)

    await consumer._process_message(channel, delivery(), None, b"body")
    callback.side_effect = RuntimeError("failed")
    await consumer._process_message(channel, delivery(), None, b"body")

    channel.basic_ack.assert_not_called()
    channel.basic_nack.assert_not_called()
