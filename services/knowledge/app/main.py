import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from app.capture import CaptureService
from app.config import Settings
from app.consumer import CaptureConsumer
from app.store import MessageStore
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class Health(BaseModel):
    consumer_connected: bool
    watched_channels: int


def create_app(settings: Settings) -> FastAPI:
    engine = create_async_engine(settings.database_url)
    store = MessageStore(async_sessionmaker(engine, expire_on_commit=False))
    consumer = CaptureConsumer(settings.amqp_url, CaptureService(settings.capture_policy, store))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        await consumer.start()
        yield
        await consumer.stop()
        await engine.dispose()

    app = FastAPI(title="swecc-knowledge", lifespan=lifespan)

    @app.get("/health")
    async def health() -> Health:
        return Health(
            consumer_connected=consumer.connected,
            watched_channels=len(settings.knowledge_channel_ids),
        )

    return app


def build() -> FastAPI:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    return create_app(Settings())
