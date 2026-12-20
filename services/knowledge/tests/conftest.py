import os
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.config import Settings
from app.store import MessageStore
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from tests.factories import WATCHED_CHANNEL

SERVICE_ROOT = Path(__file__).parent.parent


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(
        db_host=os.environ.get("KNOWLEDGE_TEST_DB_HOST", "localhost"),
        db_name=os.environ.get("KNOWLEDGE_TEST_DB_NAME", "swecc_test"),
        rabbit_host=os.environ.get("KNOWLEDGE_TEST_RABBIT_HOST", "localhost"),
        knowledge_channel_ids=frozenset({WATCHED_CHANNEL}),
    )


@pytest.fixture(scope="session")
def migrated_database(settings: Settings) -> str:
    config = Config(str(SERVICE_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(SERVICE_ROOT / "migrations"))
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("KNOWLEDGE_DATABASE_URL", settings.database_url)
        command.upgrade(config, "head")
    return settings.database_url


@pytest.fixture
async def store(migrated_database: str) -> AsyncGenerator[MessageStore]:
    engine = create_async_engine(migrated_database)
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE knowledge.message"))
    yield MessageStore(async_sessionmaker(engine, expire_on_commit=False))
    await engine.dispose()
