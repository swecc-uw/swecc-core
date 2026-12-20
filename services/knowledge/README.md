# swecc-knowledge

Stores messages from chosen Discord channels so the bot can later answer recruiting questions from them. This is the capture stage only: the service consumes the bot's message, edit and delete events from RabbitMQ and keeps eligible messages in the `knowledge.message` table.

A message is stored when all of these hold:

- its channel, or the parent channel of its thread, is listed in `KNOWLEDGE_CHANNEL_IDS`
- its author is not a bot, holds the verified role, and joined at least `KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS` days before posting
- it has text

`KNOWLEDGE_CHANNEL_IDS` is empty by default, so nothing is stored until channels are configured.

## Commands

```bash
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:build --factory --port 8012
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run ty check
```

From the repo root, `docker compose --profile knowledge up knowledge` runs it in Docker; a bare `docker compose up` leaves it out.

Tests need Postgres and RabbitMQ on localhost, with a `swecc_test` database owned by the `DB_USER` account. `KNOWLEDGE_TEST_DB_HOST`, `KNOWLEDGE_TEST_DB_NAME` and `KNOWLEDGE_TEST_RABBIT_HOST` override the defaults.

Unlike the other services, this one owns its tables: they live in the `knowledge` schema and are migrated by Alembic here, not by the Django server.
