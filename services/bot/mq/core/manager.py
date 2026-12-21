import asyncio
import logging
import os
import urllib.parse
from collections import deque
from typing import Any, Callable, Coroutine, Deque, Dict, List, Optional

import pika
from discord.ext import commands
from pika.exchange_type import ExchangeType

from .connection_manager import ConnectionManager
from .consumer import AsyncRabbitConsumer
from .producer import AsyncRabbitProducer

LOGGER = logging.getLogger(__name__)

RETRY_DELAY_SECONDS = 1
MAX_RETRY_DELAY_SECONDS = 30


class RabbitMQManager:

    def __init__(self):
        self.consumers: Dict[str, AsyncRabbitConsumer] = {}
        self.producers: Dict[str, AsyncRabbitProducer] = {}
        self.default_amqp_url = self._build_amqp_url()
        self.callbacks: Dict[str, Dict[str, Any]] = {}

        self.producer_factories: Dict[str, Callable] = {}

        # messages waiting to be published again, per producer
        self.unsent: Dict[str, Deque[Callable[[], Coroutine]]] = {}
        self.retry_tasks: Dict[str, asyncio.Task] = {}

    def set_context(self, client, bot_context):
        self.client = client
        self.bot_context = bot_context

    def _build_amqp_url(self) -> str:
        user = os.getenv("BOT_RABBIT_USER", "guest")
        password = os.getenv("BOT_RABBIT_PASS", "guest")
        host = os.getenv("RABBIT_HOST", "rabbitmq-host")
        port = os.getenv("RABBIT_PORT", "5672")
        vhost = os.getenv("RABBIT_VHOST", "/")
        vhost = urllib.parse.quote(vhost, safe="")
        return f"amqp://{user}:{password}@{host}:{port}/{vhost}"

    def register_callback(
        self,
        exchange,
        declare_exchange,
        queue,
        routing_key,
        exchange_type=ExchangeType.topic,
        needs_context=False,  # whether the callback needs client/bot_context
    ):
        def decorator(callback):
            name = f"{callback.__module__}.{callback.__name__}"

            self.callbacks[name] = {
                "callback": callback,
                "exchange": exchange,
                "queue": queue,
                "routing_key": routing_key,
                "exchange_type": exchange_type,
                "declare_exchange": declare_exchange,
                "needs_context": needs_context,
            }

            return callback

        return decorator

    def register_producer(
        self,
        exchange,
        exchange_type=ExchangeType.topic,
        routing_key=None,
        needs_context=False,
        confirm=False,
        retry=False,
        queue=None,
    ):
        """
        confirm: report a message as published only once RabbitMQ has acknowledged it
        retry: keep trying in the background until a message is published. The caller still
            gets the result of the first attempt. Kept in memory, so a bot restart loses it.
        queue: durable queue that must be bound to routing_key before anything is published
        """

        def decorator(func):
            producer_name = f"{func.__module__}.{func.__name__}"

            async def producer_factory(message, routing_key_override=None, properties=None):
                loop = asyncio.get_event_loop()
                producer = self.get_or_create_producer(
                    producer_name,
                    exchange,
                    exchange_type,
                    routing_key,
                    loop=loop,
                    confirm=confirm,
                    queue=queue,
                )

                if needs_context:
                    assert (
                        self.client and self.bot_context
                    ), "Producer needs context but no client or bot_context set"
                    processed_message = await func(message, self.client, self.bot_context)
                else:
                    processed_message = await func(message)

                actual_routing_key = routing_key_override or routing_key

                async def send():
                    return await producer.publish(
                        processed_message,
                        routing_key=actual_routing_key,
                        properties=properties,
                    )

                published = await send()
                if retry and not published:
                    self._retry_later(producer_name, send)
                return published

            self.producer_factories[producer_name] = producer_factory
            return producer_factory

        return decorator

    def _retry_later(self, name, send):
        self.unsent.setdefault(name, deque()).append(send)
        LOGGER.warning(f"{name}: {len(self.unsent[name])} messages waiting to be published again")
        task = self.retry_tasks.get(name)
        if task is None or task.done():
            self.retry_tasks[name] = asyncio.ensure_future(self._publish_unsent(name))

    async def _publish_unsent(self, name):
        unsent = self.unsent[name]
        delay = RETRY_DELAY_SECONDS
        while unsent:
            await asyncio.sleep(delay)
            while unsent:
                try:
                    published = await unsent[0]()
                except Exception as e:
                    LOGGER.error(f"{name}: retry failed: {str(e)}")
                    published = False
                if not published:
                    delay = min(delay * 2, MAX_RETRY_DELAY_SECONDS)
                    break
                unsent.popleft()
                delay = RETRY_DELAY_SECONDS
        LOGGER.info(f"{name}: all waiting messages were published")

    def get_or_create_producer(
        self,
        name,
        exchange,
        exchange_type,
        routing_key=None,
        loop=None,
        confirm=False,
        queue=None,
    ):
        if name not in self.producers:
            producer = AsyncRabbitProducer(
                amqp_url=self.default_amqp_url,
                exchange=exchange,
                exchange_type=exchange_type,
                routing_key=routing_key,
                loop=loop,
                confirm=confirm,
                queue=queue,
            )
            self.producers[name] = producer

        return self.producers[name]

    def create_consumers(self):

        for name, config in self.callbacks.items():

            if config["needs_context"] and self.client and self.bot_context:
                original_callback = config["callback"]

                async def context_callback(body, properties):
                    return await original_callback(body, properties, self.client, self.bot_context)

                callback = context_callback
            else:
                callback = config["callback"]

            self.add_consumer(
                name=name,
                callback=callback,
                exchange=config["exchange"],
                queue=config["queue"],
                routing_key=config["routing_key"],
                exchange_type=config["exchange_type"],
                declare_exchange=config["declare_exchange"],
            )

    def add_consumer(
        self,
        name: str,
        callback: Callable[[bytes, Any], Coroutine],
        exchange: str,
        declare_exchange: bool,
        queue: str,
        routing_key: str,
        exchange_type: ExchangeType = ExchangeType.topic,
        amqp_url: Optional[str] = None,
        prefetch_count: int = 1,
    ) -> AsyncRabbitConsumer:
        if name in self.consumers:
            raise ValueError(f"Consumer with name '{name}' already exists")

        url = amqp_url or self.default_amqp_url

        consumer = AsyncRabbitConsumer(
            amqp_url=url,
            exchange=exchange,
            exchange_type=exchange_type,
            queue=queue,
            routing_key=routing_key,
            callback=callback,
            prefetch_count=prefetch_count,
            declare_exchange=declare_exchange,
        )

        self.consumers[name] = consumer
        return consumer

    async def start_consumers(self, loop):
        LOGGER.info(f"Starting {len(self.consumers)} RabbitMQ consumers")
        for name, consumer in self.consumers.items():
            LOGGER.info(f"Starting consumer: {name}")
            await consumer.connect(loop=loop)

    async def stop_all(self):
        await self.stop_consumers()
        await self.stop_producers()
        # No need to specify `loop` here, as ConnectionManager is already initialized
        # and will use the same loop.
        await ConnectionManager().close()

    async def stop_consumers(self):
        LOGGER.info(f"Stopping {len(self.consumers)} RabbitMQ consumers")
        for name, consumer in self.consumers.items():
            LOGGER.info(f"Stopping consumer: {name}")
            await consumer.shutdown()

        self.consumers.clear()

    async def stop_producers(self):
        for task in self.retry_tasks.values():
            task.cancel()
        self.retry_tasks.clear()
        for name, unsent in self.unsent.items():
            if unsent:
                LOGGER.error(f"{name}: stopping with {len(unsent)} messages never published")
        self.unsent.clear()

        LOGGER.info(f"Stopping {len(self.producers)} RabbitMQ producers")
        for name, producer in self.producers.items():
            LOGGER.info(f"Stopping producer: {name}")
            await producer.close()

        self.producers.clear()

    async def connect_producers(self, loop):
        LOGGER.info(f"Connecting {len(self.producers)} RabbitMQ producers")
        for name, producer in self.producers.items():
            if not producer._connected:
                LOGGER.info(f"Connecting producer: {name}")
                await producer.connect(loop=loop)

    async def start_health_monitor(self, bot):

        LOGGER.info("Starting RabbitMQ connection health monitor")

        async def health_monitor():
            while True:
                try:

                    if not ConnectionManager(loop=bot.loop).is_connected():
                        LOGGER.warning("RabbitMQ connection lost, attempting to reconnect")
                        try:
                            await ConnectionManager(loop=bot.loop).connect()
                        except Exception as e:
                            LOGGER.error(f"Failed to reconnect: {str(e)}")
                            await asyncio.sleep(20)
                            continue

                    for name, consumer in list(self.consumers.items()):
                        if not consumer._connection or not consumer._channel:
                            LOGGER.warning(f"Consumer {name} disconnected, attempting to reconnect")
                            try:
                                await consumer.connect(loop=bot.loop)
                            except Exception as e:
                                LOGGER.error(f"Failed to reconnect consumer {name}: {str(e)}")

                    for name, producer in list(self.producers.items()):
                        if not producer._connected or not producer._channel:
                            LOGGER.warning(f"Producer {name} disconnected, attempting to reconnect")
                            try:
                                await producer.connect(loop=bot.loop)
                            except Exception as e:
                                LOGGER.error(f"Failed to reconnect producer {name}: {str(e)}")

                    await asyncio.sleep(30)
                except Exception as e:
                    LOGGER.error(f"Error in health monitor: {str(e)}")
                    await asyncio.sleep(60)

        bot.loop.create_task(health_monitor())
