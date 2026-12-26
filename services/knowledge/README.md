# swecc-knowledge

Stores messages from chosen Discord channels and answers members' recruiting questions from them. The service consumes the bot's message, edit, delete, channel delete, opt-out, block, leave and backfill events from RabbitMQ and keeps eligible messages in the `knowledge.message` table. The bot's `/ask` command sends a question to this service, which searches the stored messages and has a model answer from what it found.

A message is stored when all of these hold:

- its channel, or the parent channel of its thread, is listed in `KNOWLEDGE_CHANNEL_IDS`
- it is not in a private thread
- its author is not a bot, holds the verified role, and joined at least `KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS` days before posting
- its author has not opted out and is not blocked by an officer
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

The requests travel through the same queue as messages, and a removal always wins: a message is never stored after its own delete, after its author's opt-out or leave, after its channel or thread was deleted, after an admin purged its author, or with the text from before an edit, even when events are redelivered or two copies of the service overlap and apply them out of order. For that the service remembers for a week which messages were deleted or edited before they arrived (`knowledge.withheld_message`, IDs only) and up to what time each member's posts were purged (`knowledge.member_purge`). A purge that came from an opt-out is kept for good, a member ID and a time, so that a later backfill cannot bring those messages back after the member opts in again. With two copies it may skip a message it could have stored, never the reverse, so one copy is still the normal deployment. [`spec/`](spec/README.md) has a TLA+ model of the protocol that proves this. The bot confirms that a request was recorded, not that it was applied: while this service is down, requests wait in the queue. A leave that happens while the bot is offline is not seen; remove that member with `purge-author`.

When RabbitMQ is unreachable, the bot keeps deletes and leaves in memory and sends them once it is back; restarting the bot before then loses them. An opt-out or opt-in is not kept: the member is told it was not recorded and can try again. The bot declares this service's queue too, so these events are held even if RabbitMQ restarts or this service has not started yet.

## Moderation

Officers moderate the knowledge base from Discord. Everything below is refused to anyone else, and the panels are visible only to the officer who opened them.

| Where | What an officer can do |
|---|---|
| Right-click a member's message, Apps, "Moderate knowledge" | Remove the stored copy of the message, or block its author |
| The same on an `/ask` answer | See who wrote each message it cites, delete the answer, and remove a cited message or block its author |
| `/knowledge blocked` | List the blocked members and unblock them |

Blocking a member removes everything stored from them and refuses what they post from then on, in one transaction. The block is recorded in `knowledge.blocked_member` (member ID, when, and which officer) and lasts until an officer lifts it, also if the member leaves and rejoins. An opt-in does not lift it. After an unblock, only what the member posts from then on is stored: as with an opt-out, the time is kept for good in `knowledge.member_purge`, so a later backfill cannot bring the earlier messages back.

Each action is posted in the bot's admin channel with the officer's name and never the message text. A blocked member is not told, keeps their roles and can still use `/ask`.

Removing a message uses the same event as a delete on Discord, so it is remembered for a week. If the message stays up on Discord, a backfill more than a week later stores it again unless its author is blocked. Answers that were already posted are not changed when a source is removed; delete them from the panel.

Removals and blocks travel through the queue, so they are applied even if this service is down when an officer clicks. The panels read from `GET /moderation?message_id=ID&author_id=ID` and `GET /moderation/blocked` on port 8012, which hold IDs, counts and times only and need the [key](#access).

## Deleted channels and threads

Discord documents a single delete event for a deleted channel, thread or forum post, and none for the messages in it. The bot passes that event on, and the service removes every stored message in the channel and in the threads under it. It also records the ID in `knowledge.deleted_channel`, so a message that arrives later, for example from the queue, is not stored.

Deleting a thread that was started from a message leaves that message in place, on Discord and here.

A deletion that happens while the bot is offline is not seen; apply it with `channel-deleted`.

## Backfill

Capture only sees messages posted while it is on. An officer fills in the history of a captured channel with the bot:

| Command | What it does |
|---|---|
| `/knowledge backfill channel:#x` | Reads the channel and its public threads, oldest message first, and sends each message here. It is a dry run that only counts unless `dry_run` is set to false. |
| `/knowledge backfill-status` | Progress of the running backfill, or the result of the last one |
| `/knowledge backfill-stop` | Stops the running backfill after the page it is on |

A backfilled message goes through the same rules as a live one, with the author's roles and join date as they are now. So messages from members who have left, lost the verified role or opted out are not stored, and a member who left and rejoined has only the messages since they rejoined stored. Private threads are not read. Sending a message twice changes nothing, because rows are keyed by message ID.

| Option | Default | Meaning |
|---|---|---|
| `after` | none | Only messages from this date on (`YYYY-MM-DD`, UTC) |
| `limit` | 5000 | Most messages to read in one run |
| `pace` | 1 | Seconds between requests to Discord. Each request returns at most 100 messages. |
| `threads` | yes | Also read the channel's active and archived public threads |
| `dry_run` | yes | Count what would be sent and send nothing |
| `restart` | no | Ignore the saved position and read from the start |

Only officers can run these, in the server, and one backfill runs at a time. The result is posted in the bot's admin channel with who started it.

**Rate limits and failures.** discord.py waits out Discord's rate limits by itself, both per channel and global, and repeats the request. If a request still fails with a rate limit, a server error or a dropped connection, the bot waits 2, 4, 8, 16 and 32 seconds between further attempts and then ends the run as failed. Nothing is lost: run the command again and it continues. A message counts as sent only once RabbitMQ confirms that it holds it, so a RabbitMQ restart during a run loses nothing either.

**Resuming.** After each page the bot sends a checkpoint behind that page's messages, and this service saves it in `knowledge.backfill_progress`, one row per channel and thread. Because events are applied in order, a saved checkpoint means the messages before it were handled. The next run asks `GET /backfill/progress?channel_id=ID` on port 8012 where each channel got to and continues from there, also after a bot restart. The bot finds the service at `KNOWLEDGE_API_URL` (default `http://knowledge:8012`, the service's name on the Swarm network and in the compose file). The answer holds IDs and counts only, and is given only to a caller with the [key](#access).

Backfill events travel on their own exchange, `swecc-knowledge-exchange`, into the same queue as live events. The bot logs every body that passes through `swecc-bot-exchange`, so history sent there would be copied into its log.

A message deleted between the bot reading its page and this service applying it is not stored, and neither is anything a member's opt-out or leave, or the deletion of its channel, removed, however long ago; [`spec/`](spec/README.md) proves this with the rest of the protocol. A message that was never stored and is edited in the week before a backfill is skipped by that backfill, because the service cannot tell the copy from one with the old text; a run with `restart` after that week picks it up.

What an admin removed with `delete` or `purge-author` is remembered for a week only, by choice, so that no record of it is kept long term. The messages are still on Discord, so a backfill that reads them more than a week later stores them again. To keep them out, delete them on Discord too, or repeat the admin command after the backfill.

## Asking

`/ask question:<text>` in the bot calls `POST /ask` here. What happens to a question:

1. The limits below are checked and the question is counted.
2. Stored messages are searched by word stem, with the question's words OR-ed. Each match brings the message it replies to and the conversation around it (same channel, up to 15 minutes before and an hour after), because a chat answer such as "9 days for me" rarely repeats the question's words. At most 16 messages go to the model. One member can supply at most 2 of the 6 best matches and 4 of the 16 messages, so nobody's messages crowd out everyone else's.
3. The prompt numbers the messages and replaces each author with a letter. It is sent to the ai service (`POST /knowledge/answer`), which holds the model key. The model is `meta/muse-ember-1.1`, which passed every attempt of the evals; `KNOWLEDGE_MODEL` on the ai service overrides it.
4. The sources are read again once the model has replied. If one was deleted, edited or purged in the meantime, or its author opted out, the reply is dropped and the question is asked once more of what is stored now. If they change again, the member is told to try again.
5. The reply is dropped if it cites a number it was not given or cites nothing. Otherwise it goes back to the bot with the messages it cites.

The bot posts the question in the channel and the answer in a thread under it, with links to the cited messages. Refusals, limits and "no notes on that" go to the asking member only.

What keeps this safe:

| Rule | Where it is enforced |
|---|---|
| Nothing by a member who opted out reaches an answer | Opt-out removes their messages, and the search queries also exclude them. Search reads the live table; nothing is cached or indexed elsewhere. |
| An answer never shows what its readers could not already read | The bot sends the channels that every verified member can read and that everyone who can see the channel the question was asked in can read too, and only those and their threads are searched. So a question asked in a channel open to unverified people is answered from channels they can read. |
| Answers do not name members | The model sees authors as letters and is told not to write names. |
| Verified members in the server only | The bot. |
| One question per member per `KNOWLEDGE_ASK_COOLDOWN_SECONDS` (default 60), `KNOWLEDGE_ASK_MEMBER_DAILY` per member (20) and `KNOWLEDGE_ASK_SERVER_DAILY` for everyone (300) in any 24 hours | Here, from the `knowledge.ask` table, which holds who asked and when and is emptied after a day. A bot restart does not reset it. |
| Questions up to `KNOWLEDGE_ASK_MAX_QUESTION` characters (300), answers up to 1,500 | Here; the bot also limits the option. |
| No pings | The bot sends with mentions disabled. |
| The question and answer are not logged | Here and on the ai service's `/knowledge/answer`. The log line has the asker, the outcome and the time taken. |

A question that fails because the model did not give a usable answer is not counted against the member.

`POST /ask` is refused without the [key](#access) that only the bot has. That matters most here: this service takes the bot's word for who is asking and which channels the readers can see.

Taking a channel off `KNOWLEDGE_CHANNEL_IDS` stops its messages from being stored and from being used in answers, those in its threads included. What was stored before stays in the database, so putting the channel back brings it back. To remove them instead, use `channel-deleted` from the [admin commands](#admin-commands); after that the channel can never be captured again.

Private threads are never searched, because neither capture nor backfill stores their messages. That holds for a private thread under a searchable channel too.

`make evals a='ask --models ...'` measures answer quality through this whole path; see `evals/README.md`.

## Layout

The service is one Go program. Go 1.26 or newer is the only thing to install.

| File | What it holds |
|---|---|
| `main.go` | Command line: `serve` (default), `migrate`, `admin`, `health` |
| `search.go` | Finding the messages for a question, and the ask limits |
| `ask.go`, `ask_http.go` | The prompt, the checks on the model's reply, `POST /ask` and the call to the ai service |
| `settings.go` | Environment variables |
| `events.go` | The event types and strict parsing of what the bot sends |
| `policy.go` | The rules above |
| `moderation.go` | Blocking and unblocking a member, and what the bot's moderation panels read |
| `channels.go` | What happens when a channel or thread is deleted |
| `capture.go` | What each event does and the outcome that is logged |
| `backfill.go` | `GET /backfill/progress`, which the bot reads before a backfill |
| `consumer.go` | RabbitMQ: one event at a time, reconnects by itself; drops an event whose data Postgres can never store |
| `store.go` | Transactions around the generated queries |
| `queries.sql`, `migrations/` | All SQL. `db/` is generated from them, see below |
| `api_key.go` | The key check in front of every route but `/health` |
| `admin.go`, `health.go`, `migrate.go` | Admin commands, `/health`, migrations |
| `spec/` | TLA+ model of the capture protocol, checked in CI |

## Commands

Run `make help` in this directory for the full list.

| Command | What it does |
|---|---|
| `make infra` | Start Postgres and RabbitMQ from the root compose file |
| `make check` | Lint, generated-code check and tests |
| `make format` | Apply gofmt |
| `make verify-spec` | Model-check the capture protocol in `spec/` (needs Java) |
| `make run` | Apply migrations, then serve on port 8012 |
| `docker compose --profile knowledge up knowledge` | Run it in Docker from the repo root; a bare `docker compose up` leaves it out |
| `make admin a='stats'` | Inspect or remove stored messages |

`make run`, `make migrate` and `make admin` read the same variables as the container. Outside Docker, point them at your machine: `DB_HOST=localhost RABBIT_HOST=localhost make run`.

From the repo root, `./s/ci/lint.sh knowledge`, `./s/ci/test.sh knowledge`, `./run_tests.sh knowledge` and `make test-knowledge` all work.

Tests need Postgres and RabbitMQ on localhost and create the `swecc_test` database if it is missing. `KNOWLEDGE_TEST_DB_HOST`, `KNOWLEDGE_TEST_DB_NAME` and `KNOWLEDGE_TEST_RABBIT_HOST` override the defaults. Because of that dependency, `./run_tests.sh` with no arguments does not include this service.

## Access

Every route except `/health` needs `Authorization: Bearer <KNOWLEDGE_API_KEY>`. The bot and this service read the same `KNOWLEDGE_API_KEY` from their environment. The check is there because other containers on the Swarm network can reach port 8012, and `bench-sandbox` is one of them and runs submitted code.

| `KNOWLEDGE_API_KEY` | What happens |
|---|---|
| The same in both | The bot's requests are answered. |
| Different, or missing in the bot | 401. The bot tells the officer or member that the service could not be reached. |
| Missing in this service | 503 on every route except `/health`, and a warning at startup. Messages are still captured, and opt-outs and deletes still applied, because those arrive through RabbitMQ. |

Make one with `openssl rand -hex 32`. In production it is a secret in `swecc-infra`, which writes it to both the `bot_env` and `knowledge_env` configs. To change it, set the new value there and deploy both services. The key is never logged.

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

## Model evals

`evals/` compares models on answering questions from stored conversations. It is a separate Python tool with its own environment, not part of the service or its image. See `evals/README.md`.

## Admin commands

There is no admin page for these tables, so the service ships a command line for whoever operates it. It uses the same database settings as the service.

| Command | What it does |
|---|---|
| `make admin a='stats'` | Messages and distinct authors per watched channel |
| `make admin a='list --channel ID --author ID --limit N'` | Most recent stored messages, one line each |
| `make admin a='show MESSAGE_ID'` | One message in full |
| `make admin a='delete MESSAGE_ID'` | Remove one message, and turn it away for a week if it arrives again |
| `make admin a='purge-author AUTHOR_ID --yes'` | Remove every message by one author. What they posted until now is also turned away for a week if it arrives again; what they post from now on is captured as usual. If an opt-in of theirs is still waiting in the queue it is ignored, and they have to opt in again. |
| `make admin a='opt-outs'` | Members who opted out and when, most recent first |
| `make admin a='channel-deleted CHANNEL_ID --yes'` | Treat a channel or thread as deleted on Discord: remove its messages and never store more from it |

In production, run it inside the container: `docker exec <container> /knowledge admin stats`.
