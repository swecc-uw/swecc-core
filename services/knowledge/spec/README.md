# Capture protocol model

`Capture.tla` is a TLA+ model of how an event travels from the bot through
RabbitMQ to the database: the queue, the consumer's steps (receive, check the
opt-out, insert, acknowledge) and failure at any point before the
acknowledgement, after which RabbitMQ delivers the event again. TLC, the TLA+
model checker, tries every order in which those steps can happen and checks
two properties:

- **NothingStoredWhileOptedOut**: at no moment does the database hold a
  message of a member it has recorded as opted out.
- **MatchesPublishOrder**: once every event is applied and acknowledged, the
  database is what applying the events once each, in the order the bot
  published them, would give. Crashes and redeliveries make no difference.

Run it with `make verify-spec` (needs Java 11 or newer; the first run
downloads the pinned TLA+ tools into `spec/.tools/`). CI runs it on every
pull request.

## What it shows

| Run | Result |
|---|---|
| `OneConsumer.cfg`: one consumer, two messages, five events | Both properties hold in all 14,780 reachable states. |
| `TwoConsumers.cfg`: two consumers, two messages, five events | `NothingStoredWhileOptedOut` holds in all 81,053 reachable states. |
| `TwoConsumersInOrder.cfg`: two consumers, two messages, three events | `MatchesPublishOrder` fails. |

Two consumers are safe for opt-outs because storing a message and recording
an opt-out both take a per-member lock (`LockMember` in `queries.sql`), so
the opt-out check and the insert are one step. Without the lock the model
finds this trace, and `TestAMessageRacingAnOptOutIsNeverLeftStored` finds it
in the real code: consumer 1 sees the member is not opted out, consumer 2
records the opt-out and purges, consumer 1 inserts the message, and it stays.

Two consumers still do not keep the order of events, and no lock can fix
that, because RabbitMQ hands the next event to the second consumer before the
first has finished. The shortest trace TLC finds:

1. The member posts a message, then deletes it. Both events are queued.
2. Consumer 1 takes the message. Consumer 2 takes the delete.
3. Consumer 2 applies the delete: nothing to remove yet.
4. Consumer 1 inserts the message. It stays stored although it was deleted.

So the service is still deployed stop-first as a single replica. `check.sh`
expects that failure, so the run also fails if a change to the model makes
two consumers look fully safe without anyone deciding that they are.

## What it does not show

A model is not the code. Three things connect them:

- Each action in `Capture.tla` is one database transaction or one AMQP
  command in `capture.go`, `store.go` and `consumer.go`, named in a comment
  beside the action. Change the order of those steps in the code and the
  model must change with it.
- `property_test.go` runs the real service against a real database with
  generated event histories, redeliveries included, and checks the same two
  properties after every event.
- `consumer_test.go` checks that a failed event is put back on the queue and
  a malformed one is not.

The model leaves out edits (their timestamp guard is covered by the property
test), the capture policy (a function of the event alone) and the opt-in wait
(every opt-in is honoured in the model, which is the harder case). It is
checked for small numbers of messages and events; the protocol has no
counters or thresholds that would behave differently for larger ones.
