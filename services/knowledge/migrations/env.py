import asyncio
import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from alembic.script import write_hooks
from app.config import Settings
from app.models import SCHEMA, Base
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine

MIGRATION_LOCK = 5_907_214

GENERATED_MARKER = "# ###"


@write_hooks.register("strip_generated_comments")
def _strip_generated_comments(filename: str, _: dict[str, str]) -> None:
    path = Path(filename)
    kept = [line for line in path.read_text().splitlines() if GENERATED_MARKER not in line]
    path.write_text("\n".join(kept) + "\n")


def _in_knowledge_schema(name: str | None, kind: str, _: object) -> bool:
    return kind != "schema" or name == SCHEMA


def _migrate(connection: Connection) -> None:
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        version_table_schema=SCHEMA,
        include_schemas=True,
        include_name=_in_knowledge_schema,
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
