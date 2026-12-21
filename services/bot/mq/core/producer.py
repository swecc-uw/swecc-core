import asyncio
import logging
from typing import Any, Dict, Optional, Union

import pika
from pika.adapters.asyncio_connection import AsyncioConnection

from .connection_manager import ConnectionManager

LOGGER = logging.getLogger(__name__)

MAX_RETRIES = 3
CHANNEL_TIMEOUT_SECONDS = 10
CONFIRM_TIMEOUT_SECONDS = 10


class AsyncRabbitProducer:

    def __init__(
        self,
        amqp_url,
        exchange,
        exchange_type,
        routing_key=None,
        loop=None,
        confirm=False,
        queue=None,
    ):
        # config
        self._url = amqp_url
        self._exchange = exchange
        self._exchange_type = exchange_type
        self._default_routing_key = routing_key
        # wait for RabbitMQ to acknowledge each message before reporting it as published
        self._confirm = confirm
        # durable queue to declare and bind to routing_key before publishing
        self._queue = queue

        # connection state
        self._connection = None
        self._channel = None
        self._connected = False
        self._ready = asyncio.Event()
        self._connecting = None

        # confirm state, reset with every channel
        self._last_delivery_tag = 0
        self._unconfirmed: Dict[int, asyncio.Future] = {}

    async def connect(self, loop=None):

        if self._connected:
            return self._connection

        # callers that arrive during an attempt share it instead of opening another channel
        if self._connecting is None or self._connecting.done():
            self._connecting = asyncio.ensure_future(self._connect(loop))
        return await asyncio.shield(self._connecting)

    async def _connect(self, loop):
        self._ready.clear()

        self._connection = await ConnectionManager(loop=loop).connect()

        LOGGER.info(f"Producer connecting to {self._url} for exchange {self._exchange}")
        if not self._connection:
            LOGGER.error(f"Failed to create connection for producer {self._exchange}")
            return False
        self.open_channel()

        await asyncio.wait_for(self._ready.wait(), CHANNEL_TIMEOUT_SECONDS)
        if not self._channel:
            LOGGER.error(f"Channel closed while opening for producer {self._exchange}")
            return False

        self._connected = True
        return self._connection

    def open_channel(self):
        LOGGER.info(f"Creating a new channel for producer {self._exchange}")
        if self._connection:
            self._connection.channel(on_open_callback=self.on_channel_open)

    def on_channel_open(self, channel):
        LOGGER.info(f"Channel opened for producer {self._exchange}")
        self._channel = channel
        self._channel.add_on_close_callback(self.on_channel_closed)
        if self._confirm:
            # delivery tags start again from 1 on every channel
            self._settle(list(self._unconfirmed), False)
            self._last_delivery_tag = 0
            self._channel.confirm_delivery(self.on_delivery_confirmation)
        self.setup_exchange()

    def on_channel_closed(self, channel, reason):
        LOGGER.warning(f"Channel was closed for producer {self._exchange}: {reason}")
        if channel is not self._channel:
            return
        self._channel = None
        # without this, connect() would keep returning early and never open a new channel
        self._connected = False
        # wakes a connect() that is still waiting for this channel
        self._ready.set()
        self._settle(list(self._unconfirmed), False)

    def on_delivery_confirmation(self, frame):
        tag = frame.method.delivery_tag
        tags = [t for t in self._unconfirmed if t <= tag] if frame.method.multiple else [tag]
        self._settle(tags, isinstance(frame.method, pika.spec.Basic.Ack))

    def _settle(self, tags, confirmed):
        for tag in tags:
            future = self._unconfirmed.pop(tag, None)
            if future and not future.done():
                future.set_result(confirmed)

    def setup_exchange(self):
        LOGGER.info(f"Declaring exchange: {self._exchange}")
        if self._channel:
            self._channel.exchange_declare(
                exchange=self._exchange,
                exchange_type=self._exchange_type,
                callback=self.on_exchange_declareok,
            )
        else:
            LOGGER.warning(f"Channel is not open for exchange declaration: {self._exchange}")

    def on_exchange_declareok(self, _unused_frame):
        LOGGER.info(f"Exchange declared: {self._exchange}")
        if self._queue and self._channel:
            # The exchange is not durable, so a RabbitMQ restart removes its bindings, and a
            # message with no binding is confirmed and then discarded. RabbitMQ handles these
            # in order, and closes the channel if either one fails.
            self._channel.queue_declare(queue=self._queue, durable=True)
            self._channel.queue_bind(
                self._queue,
                self._exchange,
                routing_key=self._default_routing_key,
                callback=self.on_ready,
            )
        else:
            self.on_ready(None)

    def on_ready(self, _unused_frame):
        # signal ready to publish
        self._ready.set()

    async def publish(self, message, routing_key=None, properties=None, mandatory=False):
        retry_count = 0

        while not self._connected and retry_count < MAX_RETRIES:
            try:
                connected = await self.connect()
                if not connected:
                    LOGGER.warning(
                        f"Failed to connect to RabbitMQ for publishing to {self._exchange}, attempt {retry_count+1}/{MAX_RETRIES}"
                    )
                    retry_count += 1
                    await asyncio.sleep(1)
                else:
                    break
            except Exception as e:
                LOGGER.error(f"Error connecting to RabbitMQ: {str(e)}")
                retry_count += 1
                await asyncio.sleep(1)

        if not self._connected or not self._channel:
            LOGGER.error(f"No connection or channel available for publishing to {self._exchange}")
            return False

        await self._ready.wait()

        actual_routing_key = routing_key or self._default_routing_key
        if not actual_routing_key:
            LOGGER.error("No routing key specified for publishing")
            return False

        if isinstance(message, str):
            # convert to bytes
            message = message.encode("utf-8")

        if self._confirm and properties is None:
            properties = pika.BasicProperties(delivery_mode=pika.DeliveryMode.Persistent)

        try:
            self._channel.basic_publish(
                exchange=self._exchange,
                routing_key=actual_routing_key,
                body=message,
                properties=properties,
                mandatory=mandatory,
            )
            if self._confirm and not await self._confirmed():
                LOGGER.error(f"RabbitMQ did not confirm a message to {actual_routing_key}")
                return False
            LOGGER.debug(
                f"Published message to {self._exchange} with routing key {actual_routing_key}"
            )
            return True
        except Exception as e:
            LOGGER.error(f"Failed to publish message: {str(e)}")
            # mark as disconnected so the health monitor will reconnect it
            # debatable whether this is the right approach, will have
            # to see how common failures are and whether they are naturally
            # recovered
            self._connected = False
            return False

    async def _confirmed(self):
        """Waits for the outcome of the message that was just published."""
        self._last_delivery_tag += 1
        tag = self._last_delivery_tag
        future = asyncio.get_running_loop().create_future()
        self._unconfirmed[tag] = future
        try:
            return await asyncio.wait_for(future, CONFIRM_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            return False
        finally:
            self._unconfirmed.pop(tag, None)

    async def close(self):
        LOGGER.info(f"Closing producer for {self._exchange}")
        if self._channel and self._channel.is_open:
            self._channel.close()
        self._channel = None
