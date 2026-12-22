import asyncio
import functools
import json
import logging
from typing import Any, Callable, Coroutine, Optional

import pydantic
from pika.exchange_type import ExchangeType

from .connection_manager import ConnectionManager

LOGGER = logging.getLogger(__name__)


class AsyncRabbitConsumer:
    def __init__(
        self,
        exchange: str,
        exchange_type: ExchangeType,
        declare_exchange: bool,
        queue: str,
        routing_key: str,
        callback: Callable[[bytes, Any], Coroutine],
        prefetch_count: int = 1,
        schema: Optional[pydantic.BaseModel] = None,
    ):
        # queue config
        self._exchange = exchange
        self._exchange_type = exchange_type
        self._queue = queue
        self._routing_key = routing_key
        self.message_callback = callback
        self._prefetch_count = prefetch_count
        self._declare_exchange = declare_exchange
        self.schema = schema

        # connection state
        self._connection = None
        self._channel = None
        # the connection a channel is being opened on, until that channel is open
        self._opening_on = None
        self._closing = False
        self._consumer_tag = None

    async def connect(self, loop=None):
        try:
            self._connection = await ConnectionManager(loop=loop).connect()
        except Exception as e:
            LOGGER.error(f"Failed to create connection for {self._queue}: {str(e)}")
            self._connection = None
            raise

        # the health monitor may call this before the first channel has opened
        if self._connection and self._opening_on is self._connection:
            return

        self.open_channel()

    def open_channel(self):
        LOGGER.info(f"Creating a new channel for {self._queue}")
        if self._connection:
            self._connection.channel(on_open_callback=self.on_channel_open)
            self._opening_on = self._connection
        else:
            LOGGER.warning(f"Connection is not open for {self._queue}")

    def on_channel_open(self, channel):
        LOGGER.info(f"Channel opened for {self._queue}")
        self._channel = channel
        self._opening_on = None
        self._channel.add_on_close_callback(self.on_channel_closed)
        self.setup_exchange(self._exchange)

    def on_channel_closed(self, channel, reason):
        LOGGER.warning(f"Channel was closed for {self._queue}: {reason}")
        if channel is self._channel:
            # the health monitor only reconnects a consumer that has no channel
            self._channel = None
            self._consumer_tag = None

    def setup_exchange(self, exchange_name):
        """declare exchange"""
        if self._declare_exchange:
            LOGGER.info(f"Declaring exchange: {exchange_name}")
            cb = functools.partial(self.on_exchange_declareok, exchange_name=exchange_name)
            if self._channel:
                self._channel.exchange_declare(
                    exchange=exchange_name,
                    exchange_type=self._exchange_type,
                    callback=cb,
                )
            else:
                LOGGER.warning(f"Channel is not open for exchange declaration: {exchange_name}")
        else:
            LOGGER.info(f"Skipping exchange declaration for {exchange_name}")
            self.setup_queue(self._queue)

    def on_exchange_declareok(self, _unused_frame, exchange_name):
        """exchange is declared"""
        LOGGER.info(f"Exchange declared: {exchange_name}")
        self.setup_queue(self._queue)

    def setup_queue(self, queue_name):
        """declare the queue"""
        LOGGER.info(f"Declaring queue {queue_name}")
        cb = functools.partial(self.on_queue_declareok, queue_name=queue_name)
        if self._channel:
            self._channel.queue_declare(queue=queue_name, callback=cb)
        else:
            LOGGER.warning(f"Channel is not open for queue declaration: {queue_name}")

    def on_queue_declareok(self, _unused_frame, queue_name):
        """queue is declared"""
        LOGGER.info(f"Binding {self._exchange} to {queue_name} with {self._routing_key}")
        cb = functools.partial(self.on_bindok, queue_name=queue_name)
        if self._channel:
            self._channel.queue_bind(
                queue_name, self._exchange, routing_key=self._routing_key, callback=cb
            )
        else:
            LOGGER.warning(f"Channel is not open for queue binding: {queue_name}")

    def on_bindok(self, _unused_frame, queue_name):
        """queue bound to exchange"""
        LOGGER.info(f"Queue bound: {queue_name}")
        self.set_qos()

    def set_qos(self):
        """set prefetch count"""
        if self._channel:
            self._channel.basic_qos(
                prefetch_count=self._prefetch_count, callback=self.on_basic_qos_ok
            )
        else:
            LOGGER.warning(f"Channel is not open for setting QoS: {self._queue}")

    def on_basic_qos_ok(self, _unused_frame):
        """called when QoS set"""
        LOGGER.info(f"QOS set to: {self._prefetch_count} for {self._queue}")
        self.start_consuming()

    def start_consuming(self):
        LOGGER.info(f"Starting to consume messages for {self._queue}")
        if self._channel:
            self._consumer_tag = self._channel.basic_consume(
                self._queue, on_message_callback=self.on_message, auto_ack=False
            )
        else:
            LOGGER.warning(f"Channel is not open for consuming messages: {self._queue}")

    def on_message(self, channel, basic_deliver, properties, body):
        LOGGER.info(f"Received message # {basic_deliver.delivery_tag} on {self._queue}")

        # process in event loop
        asyncio.create_task(self._process_message(channel, basic_deliver, properties, body))

    async def _process_message(self, channel, basic_deliver, properties, body):
        """Runs the callback, then settles the message on the channel that delivered it."""
        tag = basic_deliver.delivery_tag
        try:
            if self.message_callback:
                await self.process_message(body, properties)
        except Exception:
            # one more try, so that a message that can never be handled does not block the queue
            requeue = not basic_deliver.redelivered
            LOGGER.exception(
                f"Failed to process message # {tag} on {self._queue}, "
                f"{'trying once more' if requeue else 'dropping it'}"
            )
            if channel.is_open:
                channel.basic_nack(tag, requeue=requeue)
            return

        # if the channel closed meanwhile, RabbitMQ has already taken the message back
        if channel.is_open:
            channel.basic_ack(tag)

    def stop_consuming(self):
        if self._channel:
            LOGGER.info(f"Stopping consumption for {self._queue}")
            self._channel.basic_cancel(self._consumer_tag, self.on_cancelok)

    def on_cancelok(self, _unused_frame):
        """consumption is cancelled"""
        LOGGER.info(f"Consumption cancelled for {self._queue}")
        self.close_channel()

    def close_channel(self):
        LOGGER.info(f"Closing the channel for {self._queue}")
        if self._channel:
            self._channel.close()
        else:
            LOGGER.warning(f"Channel is already closed for {self._queue}")

    async def process_message(self, body, properties):
        if self.schema:
            try:
                body = self.schema(**json.loads(body))
            except Exception as e:
                # it would fail the same way every time, so it is dropped
                LOGGER.error(f"Error: {e}")
                LOGGER.error(f"Failed to parse schema for {self._queue}")
                return
        await self.message_callback(body, properties)

    async def shutdown(self):
        LOGGER.info(f"Shutting down consumer for {self._queue}")
        try:
            if self._channel:
                self.stop_consuming()
        except Exception as e:
            LOGGER.error(f"Error during shutdown for {self._queue}: {str(e)}")
        finally:
            self._channel = None
            self._consumer_tag = None
