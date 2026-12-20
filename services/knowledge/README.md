# swecc-knowledge

Stores messages from chosen Discord channels so the bot can later answer recruiting questions from them. This is the capture stage only: the service consumes the bot's message, edit and delete events from RabbitMQ and keeps eligible messages in the `knowledge.message` table.

A message is stored when all of these hold:

- its channel, or the parent channel of its thread, is listed in `KNOWLEDGE_CHANNEL_IDS`
- its author is not a bot, holds the verified role, and joined at least `KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS` days before posting
- it has text

`KNOWLEDGE_CHANNEL_IDS` is empty by default, so nothing is stored until channels are configured.

## Commands

Run `make help` in this directory for the full list.

| Command | What it does |
|---|---|
| `make sync` | Install dependencies with uv |
| `make infra` | Start Postgres and RabbitMQ from the root compose file |
| `make check` | Lint, type check, migration check and tests |
| `make format` | Apply ruff fixes and formatting |
| `make run` | Apply migrations, then serve on port 8012 |
| `docker compose --profile knowledge up knowledge` | Run it in Docker from the repo root; a bare `docker compose up` leaves it out |
| `make admin a='stats'` | Inspect or remove stored messages |

From the repo root, `./s/ci/lint.sh knowledge`, `./s/ci/test.sh knowledge`, `./run_tests.sh knowledge` and `make test-knowledge` all work. Pre-commit runs ruff on this directory in place of black, isort and flake8.

Tests need Postgres and RabbitMQ on localhost and create the `swecc_test` database if it is missing. `KNOWLEDGE_TEST_DB_HOST`, `KNOWLEDGE_TEST_DB_NAME` and `KNOWLEDGE_TEST_RABBIT_HOST` override the defaults. Because of that dependency, `./run_tests.sh` with no arguments does not include this service.

## Migrations

Unlike the other services, this one owns its tables: they live in the `knowledge` schema and are migrated by Alembic here, not by the Django server.

| Step | Command |
|---|---|
| Change a model in `app/models.py` | |
| Generate the migration | `make migration m='what changed'` |
| Review the new file in `migrations/versions/` | |
| Apply it | `make migrate` |
| Confirm models and migrations agree | `make check-migrations` |

Generated migrations are numbered in order and formatted by ruff. CI fails if a model changes without a migration. Migrations take a Postgres advisory lock, so two containers starting together cannot run them at the same time.

## Admin commands

There is no admin page for these tables, so the service ships a command line for whoever operates it. It uses the same database settings as the service.

| Command | What it does |
|---|---|
| `make admin a='stats'` | Messages and distinct authors per watched channel |
| `make admin a='list --channel ID --author ID --limit N'` | Most recent stored messages, one line each |
| `make admin a='show MESSAGE_ID'` | One message in full |
| `make admin a='delete MESSAGE_ID'` | Remove one message |
| `make admin a='purge-author AUTHOR_ID --yes'` | Remove every message by one author |

In production, run it inside the container: `docker exec <container> python -m app.admin stats`.

## Model evals

`evals/` compares models on answering questions from stored conversations. See `evals/README.md`.
