# swecc-knowledge

Stores messages from chosen Discord channels so the bot can later answer recruiting questions from them. This is the capture stage only: the service consumes the bot's message, edit, delete, channel delete, opt-out and leave events from RabbitMQ and keeps eligible messages in the `knowledge.message` table.

A message is stored when all of these hold:

- its channel, or the parent channel of its thread, is listed in `KNOWLEDGE_CHANNEL_IDS`
- it is not in a private thread
- its author is not a bot, holds the verified role, and joined at least `KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS` days before posting
- its author has not opted out
- it has text

`KNOWLEDGE_CHANNEL_IDS` is empty by default, so nothing is stored until channels are configured.

## Opt-out

Members control their own messages with two bot commands. Both take no arguments and act on the caller only.

| Command | What the service does |
|---|---|
| `/knowledge opt-out` | Records the member in `knowledge.opt_out` and removes every stored message of theirs, in one transaction. Always honoured; repeating it changes nothing. |
| `/knowledge opt-in` | Removes the record, so later messages are stored again. Honoured only when the opt-out is at least `KNOWLEDGE_OPT_IN_WAIT_HOURS` (default 24) old. Removed messages are not restored. |

When a member leaves the server, or is kicked or banned, their stored messages are removed. No opt-out is recorded, so a member who rejoins is captured again once they meet the rules above.

The bot allows each member one use of either command per `KNOWLEDGE_COMMAND_COOLDOWN_SECONDS` (default 600), and only for verified members in the server. That cooldown is held in the bot's memory and resets when the bot restarts; the opt-in wait is enforced here from the stored opt-out time.

The requests travel through the same queue as messages and are applied in order, so a message sent before an opt-out cannot be stored after it. The bot confirms that a request was recorded, not that it was applied: while this service is down, requests wait in the queue. A leave that happens while the bot is offline is not seen; remove that member with `purge-author`.

When RabbitMQ is unreachable, the bot keeps deletes and leaves in memory and sends them once it is back; restarting the bot before then loses them. An opt-out or opt-in is not kept: the member is told it was not recorded and can try again. The bot declares this service's queue too, so these events are held even if RabbitMQ restarts or this service has not started yet.

## Deleted channels and threads

Discord documents a single delete event for a deleted channel, thread or forum post, and none for the messages in it. The bot passes that event on, and the service removes every stored message in the channel and in the threads under it. It also records the ID in `knowledge.deleted_channel`, so a message that arrives later, for example from the queue, is not stored.

Deleting a thread that was started from a message leaves that message in place, on Discord and here.

A deletion that happens while the bot is offline is not seen; apply it with `channel-deleted`.

## Layout

The service is one Go program. Go 1.26 or newer is the only thing to install.

| File | What it holds |
|---|---|
| `main.go` | Command line: `serve` (default), `migrate`, `admin`, `health` |
| `settings.go` | Environment variables |
| `events.go` | The event types and strict parsing of what the bot sends |
| `policy.go` | The rules above |
| `channels.go` | What happens when a channel or thread is deleted |
| `capture.go` | What each event does and the outcome that is logged |
| `consumer.go` | RabbitMQ: one event at a time, reconnects by itself; drops an event whose data Postgres can never store |
| `store.go` | Transactions around the generated queries |
| `queries.sql`, `migrations/` | All SQL. `db/` is generated from them, see below |
| `admin.go`, `health.go`, `migrate.go` | Admin commands, `/health`, migrations |

## Commands

Run `make help` in this directory for the full list.

| Command | What it does |
|---|---|
| `make infra` | Start Postgres and RabbitMQ from the root compose file |
| `make check` | Lint, generated-code check and tests |
| `make format` | Apply gofmt |
| `make run` | Apply migrations, then serve on port 8012 |
| `docker compose --profile knowledge up knowledge` | Run it in Docker from the repo root; a bare `docker compose up` leaves it out |
| `make admin a='stats'` | Inspect or remove stored messages |

`make run`, `make migrate` and `make admin` read the same variables as the container. Outside Docker, point them at your machine: `DB_HOST=localhost RABBIT_HOST=localhost make run`.

From the repo root, `./s/ci/lint.sh knowledge`, `./s/ci/test.sh knowledge`, `./run_tests.sh knowledge` and `make test-knowledge` all work.

Tests need Postgres and RabbitMQ on localhost and create the `swecc_test` database if it is missing. `KNOWLEDGE_TEST_DB_HOST`, `KNOWLEDGE_TEST_DB_NAME` and `KNOWLEDGE_TEST_RABBIT_HOST` override the defaults. Because of that dependency, `./run_tests.sh` with no arguments does not include this service.

## Health

`GET /health` on port 8012 answers 503 until the service has reached its queue in RabbitMQ once, and 200 from then on. A wrong RabbitMQ login or host therefore shows up as a failed start. Losing RabbitMQ later keeps the 200, because the service reconnects by itself every second and a restart would not help. The body has the state right now: `consumer_connected` is false while RabbitMQ is unreachable, and `watched_channels` is how many channels are captured. `/knowledge health` in the container exits 0 on a 200.

## SQL

Queries are checked against the tables before the service is built, so a misspelled column or a wrong type is a build error and not a failure in production.

- `migrations/*.sql` define the tables.
- `queries.sql` holds every query, each with a name.
- `make generate` runs [sqlc](https://sqlc.dev), which reads both and writes typed Go functions into `db/`. Do not edit those files by hand.
- Discord IDs have their own types (`db/ids.go`), so the compiler refuses a message ID where an author ID belongs.

To add or change a query, edit `queries.sql`, run `make generate`, and call the new function from `store.go`. CI runs `make check-generated` and fails if `db/` does not match the SQL.

## Migrations

Unlike the other services, this one owns its tables: they live in the `knowledge` schema and are migrated here, not by the Django server. The migration files are built into the binary and applied every time the service starts.

| Step | Command |
|---|---|
| Start the next migration file | `make migration m='what changed'` |
| Write the SQL under `-- +goose Up` and how to undo it under `-- +goose Down` | |
| Regenerate the query code | `make generate` |
| Apply it | `make migrate` |

Applied versions are recorded in `knowledge.schema_version`. Migrations take a Postgres advisory lock, so two containers starting together cannot run them at the same time.

If your local database still has tables from the earlier Python version of this service, drop them once with `DROP SCHEMA knowledge CASCADE;` and start the service again.

## Admin commands

There is no admin page for these tables, so the service ships a command line for whoever operates it. It uses the same database settings as the service.

| Command | What it does |
|---|---|
| `make admin a='stats'` | Messages and distinct authors per watched channel |
| `make admin a='list --channel ID --author ID --limit N'` | Most recent stored messages, one line each |
| `make admin a='show MESSAGE_ID'` | One message in full |
| `make admin a='delete MESSAGE_ID'` | Remove one message |
| `make admin a='purge-author AUTHOR_ID --yes'` | Remove every message by one author |
| `make admin a='opt-outs'` | Members who opted out and when, most recent first |
| `make admin a='channel-deleted CHANNEL_ID --yes'` | Treat a channel or thread as deleted on Discord: remove its messages and never store more from it |

In production, run it inside the container: `docker exec <container> /knowledge admin stats`.

## Deployment

`.github/workflows/deploy-knowledge.yml` builds the image and deploys it to the Swarm on a push to `main` that touches this directory, and can be run by hand. "Deploy All Services" includes it too.

The service reads its environment from the `knowledge_env` Swarm config, which is kept in `swecc-infra`. The deploy fails until that config exists.

| Variable | Notes |
|---|---|
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | The user must be allowed to create the `knowledge` schema, because migrations run when the container starts. |
| `RABBIT_HOST`, `RABBIT_PORT`, `RABBIT_VHOST` | Same broker as the bot. |
| `KNOWLEDGE_RABBIT_USER`, `KNOWLEDGE_RABBIT_PASS` | Each deploy creates this login, or resets its password to match, before starting the service. The "RabbitMQ User Setup" workflow does the same by hand. |
| `KNOWLEDGE_CHANNEL_IDS` | Comma-separated channel IDs. Leave empty to deploy without storing anything. |
| `KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS`, `KNOWLEDGE_OPT_IN_WAIT_HOURS` | Optional; default to 7 and 24. |

Updates stop the old container before starting the new one. Two containers reading the queue at once could store a message after its author's opt-out; with one, events wait in the queue for the few seconds the service is down.

The image's health check runs `/knowledge health`, which calls `/health` and fails until the service has reached RabbitMQ once. The service tries every second, and the container is given about 100 seconds before it counts as failed. So a release that cannot start, or cannot log in to RabbitMQ, is rolled back to the previous image and settings, and the deploy fails. On a first deploy there is nothing to roll back to, so the service keeps restarting. Either way, fix the cause and deploy again; the service does not have to be removed first. Losing RabbitMQ after that first connection does not fail the check. A container that starts while RabbitMQ is down is restarted until RabbitMQ is back.

The container is limited to 64 MB of memory (`get_resource_limits` in `s/lib.sh`). It uses about 2 MB idle and under 10 MB while working through a burst of 20,000 events.
