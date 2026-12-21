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
| `OneConsumer.cfg`: one consumer, two messages, five events | Both properties hold in all 17,148 reachable states. |
| `TwoConsumers.cfg`: two consumers, two messages, three events | `NothingStoredWhileOptedOut` fails. |

The failure with two consumers is real, and it is the reason the service is
deployed stop-first as a single replica. The shortest trace TLC finds:

1. The member posts a message, then opts out. Both events are queued.
2. Consumer 1 takes the message. Consumer 2 takes the opt-out.
3. Consumer 1 checks `knowledge.opt_out`: the member is not in it yet.
4. Consumer 2 records the opt-out and purges the member's messages.
5. Consumer 1 inserts the message. It now sits in the database of a member
   who has opted out, and nothing will remove it.

`check.sh` expects that failure, so the run also fails if a change to the
model makes two consumers look safe without anyone deciding that they are.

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
