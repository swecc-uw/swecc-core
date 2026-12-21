# Capture protocol model

`Capture.tla` is a TLA+ model of how an event travels from the bot through
RabbitMQ to the database: the queue, the consumer's steps (receive, check the
opt-out, insert, acknowledge) and failure at any point before the
acknowledgement, after which RabbitMQ delivers the event again. TLC, the TLA+
model checker, tries every order in which those steps can happen and checks
three properties:

- **NothingStoredWhileOptedOut**: at no moment does the database hold a
  message of a member it has recorded as opted out.
- **RemovalsAlwaysWin**: once every event is applied and acknowledged,
  nothing is stored that should not be: no deleted message, and nothing a
  member posted before leaving, opting out or being purged by an admin.
  Holds for any number of consumers.
- **MatchesPublishOrder**: once every event is applied and acknowledged, the
  database is exactly what applying the events once each, in the order the
  bot published them, would give. Crashes and redeliveries make no
  difference. Holds for one consumer when no admin purges the member.

Run it with `make verify-spec` (needs Java 11 or newer; the first run
downloads the pinned TLA+ tools into `spec/.tools/`). CI runs it on every
pull request.

## What it shows

| Run | Result |
|---|---|
| `OneConsumer.cfg`: one consumer, two messages, five events | All three properties hold in all 92,222 reachable states. |
| `TwoConsumers.cfg`: two consumers, two messages, five events | The first two properties hold in all 1,444,812 reachable states. |
| `AdminPurge.cfg`: two consumers, two messages, four events, one admin purge | The first two properties hold in all 695,436 reachable states. |
| `TwoConsumersInOrder.cfg`: two consumers, two messages, three events | `MatchesPublishOrder` fails. |

Two consumers receive events in order but can finish them out of order, so
the service does not rely on order to keep removed content out. Two things
make removals win whatever the order:

- **Locks.** Storing a message takes a lock on its author, on the message
  and on its channel and thread; a delete, opt-out, leave, channel delete or
  admin purge takes the lock for what it removes (`LockMember`, `LockMessage`
  and `LockChannel` in `queries.sql`). The channel lock is shared between
  messages, so a busy channel does not slow itself down. A removal therefore
  cannot land between "is this allowed?" and the insert.
- **Memory.** The database remembers for a week which messages were deleted
  (`knowledge.withheld_message`) and up to what time each member's posts
  were purged (`knowledge.member_purge`). A message that arrives after its
  own removal is turned away.

The model found each of these the hard way. Earlier versions failed with:

1. A message checked against the opt-outs by one consumer, then inserted
   after the other consumer had applied the opt-out and purge.
2. A delete applied before its message, which was then stored for good.
3. A message from before an opt-out, stored after the later opt-in.
4. An old opt-in applied after a newer opt-out, which cancelled it.

`TestAMessageRacingItsRemovalIsNeverLeftStored` reproduces the first two in
the real code when the locks are taken out.

`purge-author` does not travel through the queue: it changes the database
while events published before it may still be waiting. It takes the same lock
and leaves the same record as a leave, so those events cannot bring the
messages back. An opt-in that is still waiting at that moment is ignored as
out of date, which is why `MatchesPublishOrder` is not claimed with admin
purges.

What two consumers still cannot promise is the exact outcome of publish
order. The shortest trace TLC finds: a member opts out and later opts back
in, the opt-in is applied first and ignored, and the member stays opted out.
Every such difference errs towards storing less. `check.sh` expects that
failure, so the run also fails if a change to the model makes two consumers
look order-exact without anyone deciding that they are.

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

The model leaves out edits (an edit that overtakes its message makes the
service withhold that message; `TestAMessageRacingItsEditNeverKeepsTheOldText`
and the property test cover this), the capture policy (a function of the event alone) and the opt-in wait
(the model honours an opt-in as soon as it follows the opt-out, which is the harder case). It is
checked for small numbers of messages and events; the protocol has no
counters or thresholds that would behave differently for larger ones.
