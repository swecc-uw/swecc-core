"""How producers recover after RabbitMQ closes a channel or connection."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import mq
import mq.producers
import pika
import pytest
from mq.core import manager as manager_module
from mq.core import producer as producer_module
from mq.core.connection_manager import ConnectionManager
from mq.core.manager import RabbitMQManager
from mq.core.producer import AsyncRabbitProducer
from mq.events import ChannelDeleteEvent, MemberLeaveEvent, MessageDeleteEvent


def confirmation(method, tag, multiple=False):
    return SimpleNamespace(method=method(delivery_tag=tag, multiple=multiple))


class FakeBroker:
    """Stands in for the connection: opens channels and answers what is sent on them."""

    def __init__(self):
        self.up = True
        self.reply = pika.spec.Basic.Ack
        self.closes_new_channels = False
        self.channels = []
        self.published = []
        self.bindings = []
        self.bound_when_published = []

    async def connect(self):
        await asyncio.sleep(0)
        return self if self.up else None

    def channel(self, on_open_callback):
        channel = MagicMock()
        channel.sent = 0
        channel.confirm = None

        def confirm_delivery(callback):
            channel.confirm = callback

        def exchange_declare(callback, **_):
            if self.closes_new_channels:
                self.close_channel(channel)
            else:
                asyncio.get_running_loop().call_soon(callback, None)

        def queue_bind(queue, exchange, routing_key, callback):
            self.bindings.append((queue, routing_key))
            asyncio.get_running_loop().call_soon(callback, None)

        def basic_publish(body, routing_key, **_):
            channel.sent += 1
            self.published.append(body)
            self.bound_when_published.append(any(key == routing_key for _, key in self.bindings))
            if channel.confirm and self.reply:
                frame = confirmation(self.reply, channel.sent)
                asyncio.get_running_loop().call_soon(channel.confirm, frame)

        channel.confirm_delivery.side_effect = confirm_delivery
        channel.exchange_declare.side_effect = exchange_declare
        channel.queue_bind.side_effect = queue_bind
        channel.basic_publish.side_effect = basic_publish
        self.channels.append(channel)
        on_open_callback(channel)

    def close_channel(self, channel):
        channel.add_on_close_callback.call_args[0][0](channel, "closed by broker")


@pytest.fixture
def broker():
    fake = FakeBroker()
    with patch.object(producer_module, "ConnectionManager", return_value=fake):
        yield fake


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(producer_module, "MAX_RETRIES", 1)
    monkeypatch.setattr(producer_module, "CHANNEL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(producer_module, "CONFIRM_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(manager_module, "RETRY_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(manager_module, "MAX_RETRY_DELAY_SECONDS", 0.02)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(producer_module.asyncio, "sleep", lambda s: real_sleep(min(s, 0.01)))


def make_producer(confirm=False):
    return AsyncRabbitProducer("amqp://test", "ex", "topic", routing_key="key", confirm=confirm)


async def test_publish_opens_a_new_channel_after_the_old_one_closes(broker):
    producer = make_producer()
    assert await producer.publish("one")

    broker.close_channel(broker.channels[0])

    assert await producer.publish("two")
    assert broker.published == [b"one", b"two"]
    assert len(broker.channels) == 2


async def test_queue_is_bound_again_before_publishing_on_a_new_channel(broker):
    producer = AsyncRabbitProducer("amqp://test", "ex", "topic", routing_key="key", queue="q")
    await producer.publish("one")
    broker.close_channel(broker.channels[0])
    broker.bindings.clear()  # what a RabbitMQ restart does to a non-durable exchange

    await producer.publish("two")

    broker.channels[1].queue_declare.assert_called_once_with(queue="q", durable=True)
    assert broker.bindings == [("q", "key")]
    assert broker.bound_when_published == [True, True]


async def test_late_close_of_an_old_channel_leaves_the_new_one_working(broker):
    producer = make_producer()
    await producer.publish("one")
    broker.close_channel(broker.channels[0])
    await producer.publish("two")

    broker.close_channel(broker.channels[0])

    assert producer._connected
    assert producer._channel is broker.channels[1]


async def test_concurrent_first_messages_share_one_channel(broker):
    producer = make_producer()

    results = await asyncio.gather(*(producer.publish(str(n)) for n in range(5)))

    assert results == [True] * 5
    assert len(broker.channels) == 1


async def test_channel_closed_while_opening_fails_instead_of_hanging(broker):
    producer = make_producer()
    broker.closes_new_channels = True
    assert await asyncio.wait_for(producer.publish("one"), 1) is False

    broker.closes_new_channels = False
    assert await producer.publish("two")


@pytest.mark.parametrize("reply", [pika.spec.Basic.Nack, None])
async def test_message_that_is_refused_or_never_confirmed_is_not_published(broker, reply):
    producer = make_producer(confirm=True)
    broker.reply = reply

    assert await producer.publish("one") is False


async def test_channel_closing_before_confirmation_fails_the_message(broker, monkeypatch):
    monkeypatch.setattr(producer_module, "CONFIRM_TIMEOUT_SECONDS", 30)
    producer = make_producer(confirm=True)
    broker.reply = None
    publishing = asyncio.create_task(producer.publish("one"))
    while not broker.published:
        await asyncio.sleep(0)

    broker.close_channel(broker.channels[0])

    assert await asyncio.wait_for(publishing, 1) is False


async def test_one_confirmation_can_cover_several_messages(broker):
    producer = make_producer(confirm=True)
    broker.reply = None
    publishing = asyncio.gather(*(producer.publish(str(n)) for n in range(3)))
    while len(broker.published) < 3:
        await asyncio.sleep(0)

    producer.on_delivery_confirmation(confirmation(pika.spec.Basic.Ack, 3, multiple=True))

    assert await publishing == [True] * 3


def register(manager, **options):
    @manager.register_producer("ex", routing_key="key", **options)
    async def publish(message):
        return message

    return publish


async def test_retried_messages_are_published_once_rabbitmq_is_back(broker):
    manager = RabbitMQManager()
    publish = register(manager, confirm=True, retry=True)
    broker.up = False
    assert await publish("one") is False
    assert await publish("two") is False
    assert broker.published == []

    broker.up = True
    await asyncio.wait_for(next(iter(manager.retry_tasks.values())), 2)

    assert broker.published == [b"one", b"two"]


@pytest.mark.parametrize(
    "publish, event",
    [
        (
            mq.producers.publish_message_delete_event,
            MessageDeleteEvent(message_id=1295550012345, channel_id=88421),
        ),
        (mq.producers.publish_channel_delete_event, ChannelDeleteEvent(channel_id=99001)),
        (
            mq.producers.publish_member_leave_event,
            MemberLeaveEvent(discord_id=4410, left_at="2026-10-14T22:07:44+00:00"),
        ),
    ],
)
async def test_deletes_and_leaves_survive_an_outage(broker, monkeypatch, publish, event):
    monkeypatch.setattr(mq._manager, "producers", {})
    monkeypatch.setattr(mq._manager, "unsent", {})
    monkeypatch.setattr(mq._manager, "retry_tasks", {})
    broker.up = False
    assert await publish(event) is False

    broker.up = True
    await asyncio.wait_for(next(iter(mq._manager.retry_tasks.values())), 2)

    assert [json.loads(body) for body in broker.published] == [event.__dict__]


async def test_messages_are_not_retried_unless_asked(broker):
    manager = RabbitMQManager()
    publish = register(manager, confirm=True)
    broker.up = False

    assert await publish("one") is False

    assert manager.retry_tasks == {}


async def test_stopping_ends_the_retries(broker):
    manager = RabbitMQManager()
    publish = register(manager, retry=True)
    broker.up = False
    await publish("one")
    task = next(iter(manager.retry_tasks.values()))

    await manager.stop_producers()
    await asyncio.wait([task], timeout=1)

    assert task.cancelled()


@pytest.fixture
def fresh_connection_manager():
    original, ConnectionManager.instance = ConnectionManager.instance, None
    yield
    ConnectionManager.instance = original


async def test_concurrent_connects_open_one_connection(fresh_connection_manager):
    def open_soon(on_open_callback, **_):
        connection = MagicMock(is_closed=False, is_closing=False)
        asyncio.get_running_loop().call_soon(on_open_callback, connection)
        return connection

    with patch("mq.core.connection_manager.AsyncioConnection", side_effect=open_soon) as opened:
        first, second = await asyncio.gather(
            ConnectionManager().connect(), ConnectionManager().connect()
        )

    assert first is second
    opened.assert_called_once()


async def test_failed_connection_is_not_handed_out(fresh_connection_manager):
    def fail_soon(on_open_error_callback, **_):
        asyncio.get_running_loop().call_soon(on_open_error_callback, None, "refused")
        return MagicMock()

    with patch("mq.core.connection_manager.AsyncioConnection", side_effect=fail_soon):
        assert await ConnectionManager().connect() is None
