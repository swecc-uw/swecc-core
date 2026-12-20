import asyncio
import os
from logging.config import fileConfig

from alembic import context
from app.config import Settings
from app.models import SCHEMA, Base
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine


def _migrate(connection: Connection) -> None:
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        version_table_schema=SCHEMA,
        include_schemas=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run() -> None:
    url = os.environ.get("KNOWLEDGE_DATABASE_URL") or Settings().database_url
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(_migrate)
    await engine.dispose()


if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

asyncio.run(_run())
