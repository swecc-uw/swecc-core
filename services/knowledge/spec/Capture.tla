------------------------------ MODULE Capture ------------------------------
(***************************************************************************)
(* The capture protocol of the knowledge service, for one member.          *)
(*                                                                         *)
(* The bot publishes events to a RabbitMQ queue.  Consumers take one event *)
(* at a time (prefetch 1), apply it to the database and acknowledge it.    *)
(* A consumer may crash, lose its connection or fail at any point before   *)
(* the acknowledgement; RabbitMQ then puts the event back at the front of  *)
(* the queue and delivers it again.                                        *)
(*                                                                         *)
(* The model checker tries every interleaving of these steps and checks    *)
(* the properties at the end of this file.  With one consumer the database *)
(* always ends up as publish order says.  With two, events can be applied  *)
(* out of order, but a removal (delete, opt-out, leave, channel delete)    *)
(* still always wins:                                                      *)
(* the database remembers removals and turns away a message that arrives   *)
(* after its own.  The same holds for an admin purge, which skips the      *)
(* queue, and for an officer's block, which lasts until it is lifted.      *)
(*                                                                         *)
(* A backfill reads old messages from Discord's history and publishes them *)
(* again, with the time they were posted.  It can run long after the       *)
(* database has forgotten its week-old removals, so the model lets the     *)
(* database forget whenever nothing is waiting, and checks that a removal  *)
(* still wins.                                                             *)
(*                                                                         *)
(* All messages are in one channel, which may be deleted.  Deleting a      *)
(* thread is the same event with the thread's own ID.                      *)
(*                                                                         *)
(* Left out on purpose: edits (guarded by timestamps, covered by tests),   *)
(* the capture policy (a pure function of the event) and the opt-in wait   *)
(* (an opt-in is honoured as soon as it follows the opt-out, which is the   *)
(* harder case for safety).                                                *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS
    Consumers,   \* the service's replicas, e.g. {"c1"}
    MessageIds,  \* messages the member may post, e.g. 1..2
    MaxEvents,   \* how many live events the bot publishes in one run
    MaxBackfills,     \* how many messages a backfill reads from history
    MaxPurges,        \* how many times an admin runs purge-author
    MaxBlocks,        \* how many times an officer blocks or unblocks the member
    KeepOptOutPurges  \* TRUE as the service is built: an opt-out purge is never forgotten

VARIABLES
    queue,      \* RabbitMQ: events waiting, oldest first
    inflight,   \* RabbitMQ: the unacknowledged event each consumer holds
    phase,      \* consumer: how far it is with its event
    stored,     \* database: message ids in knowledge.message
    optedOut,   \* database: whether knowledge.opt_out has the member
    deleted,    \* database: message ids in knowledge.withheld_message
    purged,     \* database: knowledge.member_purge, nothing posted up to this time may be stored
    kept,       \* database: whether that row is kept for good (member_purge.keep)
    blocked,    \* database: when the member was blocked (knowledge.blocked_member), 0 if they are not
    chanGone,   \* database: whether knowledge.deleted_channel has the channel
    postedAt,   \* when each message was posted (created_at), 0 if not yet
    count,      \* bot: events published so far, which also serves as the clock
    wantStored, \* what `stored` should be once everything is applied
    wantOut,    \* what `optedOut` should be once everything is applied
    wantBlocked, \* whether the member should be blocked once everything is applied
    wantPurged, \* the member's last leave, opt-out, block, or honoured opt-in or unblock: nothing posted up to it should be stored
    gone,       \* Discord: messages the member deleted, which history no longer returns
    leftAt,     \* Discord: when the member last left; their join date is later than this
    closed,     \* Discord: whether the channel was deleted: nothing more is posted and history is gone
    pending,    \* backfill: messages read from history and not yet published
    backfills,  \* backfill: messages read from history so far
    purges,     \* admin: purge-author runs so far
    blocks      \* officers: blocks and unblocks so far

database == <<stored, optedOut, deleted, purged, kept, blocked, chanGone>>
discord == <<postedAt, gone, leftAt, closed>>
backfill == <<pending, backfills>>
moderation == <<wantBlocked, blocks>>
bot == <<count, wantStored, wantOut, wantPurged, discord, backfill, purges, moderation>>
vars == <<queue, inflight, phase, database, bot>>

\* `at` is the time the bot stamps on the event; for a message, when it was
\* posted.  `joined` is the lower bound the bot knows for the author's join
\* date (author_joined_at), which the capture policy compares with `at`.
Event(type, id, at, joined) == [type |-> type, id |-> id, at |-> at, joined |-> joined]
None == Event("none", 0, 0, 0)

EventTypes == {"message", "delete", "opt_out", "opt_in", "leave", "channel_delete", "block", "unblock"}
Times == 0..MaxEvents

TypeOK ==
    /\ queue \in Seq([type : EventTypes, id : MessageIds \cup {0}, at : Times, joined : Times])
    /\ inflight \in [Consumers -> [type : EventTypes \cup {"none"}, id : MessageIds \cup {0}, at : Times, joined : Times]]
    /\ phase \in [Consumers -> {"idle", "received", "applied"}]
    /\ stored \subseteq MessageIds
    /\ optedOut \in BOOLEAN
    /\ deleted \subseteq MessageIds
    /\ purged \in Times
    /\ kept \in BOOLEAN
    /\ wantPurged \in Times
    /\ gone \subseteq MessageIds
    /\ leftAt \in Times
    /\ pending \subseteq [id : MessageIds, joined : Times]
    /\ backfills \in 0..MaxBackfills
    /\ postedAt \in [MessageIds -> Times]
    /\ count \in Times
    /\ wantStored \subseteq MessageIds
    /\ wantOut \in BOOLEAN
    /\ chanGone \in BOOLEAN
    /\ closed \in BOOLEAN
    /\ purges \in 0..MaxPurges
    /\ blocked \in Times
    /\ wantBlocked \in BOOLEAN
    /\ blocks \in 0..MaxBlocks

Init ==
    /\ queue = <<>>
    /\ inflight = [c \in Consumers |-> None]
    /\ phase = [c \in Consumers |-> "idle"]
    /\ stored = {}
    /\ optedOut = FALSE
    /\ deleted = {}
    /\ purged = 0
    /\ kept = FALSE
    /\ wantPurged = 0
    /\ gone = {}
    /\ leftAt = 0
    /\ pending = {}
    /\ backfills = 0
    /\ postedAt = [m \in MessageIds |-> 0]
    /\ count = 0
    /\ wantStored = {}
    /\ wantOut = FALSE
    /\ chanGone = FALSE
    /\ closed = FALSE
    /\ purges = 0
    /\ blocked = 0
    /\ wantBlocked = FALSE
    /\ blocks = 0

Max(a, b) == IF a > b THEN a ELSE b

(***************************************************************************)
(* The bot.  wantStored and wantOut record what applying the events one by *)
(* one, in the order they were published, would leave in the database.     *)
(***************************************************************************)
Publish(type, id) ==
    /\ count < MaxEvents
    /\ count' = count + 1
    /\ queue' = Append(queue, Event(type, id, count + 1, IF type = "message" THEN leftAt ELSE 0))
    /\ UNCHANGED <<inflight, phase, database, backfill, purges>>

PostMessage(m) ==
    /\ postedAt[m] = 0
    /\ ~closed
    /\ Publish("message", m)
    /\ postedAt' = [postedAt EXCEPT ![m] = count + 1]
    /\ wantStored' = IF wantOut \/ wantBlocked THEN wantStored ELSE wantStored \cup {m}
    /\ UNCHANGED <<wantOut, wantPurged, gone, leftAt, closed, moderation>>

\* A copy a backfill has already read stays in `pending` and is still sent.
DeleteMessage(m) ==
    /\ postedAt[m] > 0
    /\ Publish("delete", m)
    /\ wantStored' = wantStored \ {m}
    /\ gone' = gone \cup {m}
    /\ UNCHANGED <<postedAt, leftAt, closed, wantOut, wantPurged, moderation>>

OptOut ==
    /\ Publish("opt_out", 0)
    /\ wantOut' = TRUE
    /\ wantStored' = {}
    /\ wantPurged' = count + 1
    /\ UNCHANGED <<discord, moderation>>

\* What the member posted before opting out stays out after they opt back in.
OptIn ==
    /\ Publish("opt_in", 0)
    /\ wantOut' = FALSE
    /\ wantPurged' = IF wantOut THEN count + 1 ELSE wantPurged
    /\ UNCHANGED <<discord, wantStored, moderation>>

\* The member leaves the server (and may post again after rejoining).
Leave ==
    /\ Publish("leave", 0)
    /\ wantStored' = {}
    /\ wantPurged' = count + 1
    /\ leftAt' = count + 1
    /\ UNCHANGED <<postedAt, gone, wantOut, closed, moderation>>

DeleteChannel ==
    /\ ~closed
    /\ Publish("channel_delete", 0)
    /\ closed' = TRUE
    /\ wantStored' = {}
    /\ UNCHANGED <<postedAt, gone, leftAt, wantOut, wantPurged, moderation>>

\* An officer blocks the member (slash_commands/moderation.py).
Block ==
    /\ blocks < MaxBlocks
    /\ blocks' = blocks + 1
    /\ Publish("block", 0)
    /\ wantBlocked' = TRUE
    /\ wantStored' = {}
    /\ wantPurged' = count + 1
    /\ UNCHANGED <<discord, wantOut>>

\* What the member posted before the block was lifted stays out.
Unblock ==
    /\ blocks < MaxBlocks
    /\ blocks' = blocks + 1
    /\ Publish("unblock", 0)
    /\ wantBlocked' = FALSE
    /\ wantPurged' = IF wantBlocked THEN count + 1 ELSE wantPurged
    /\ UNCHANGED <<discord, wantStored, wantOut>>

(***************************************************************************)
(* A backfill, in two steps as in slash_commands/backfill.py: the bot      *)
(* reads a page of history, stamping each message with the author's join   *)
(* date as it is then, and publishes the page afterwards.  The member can  *)
(* delete the message, leave or opt out in between, and the channel can be *)
(* deleted.                                                                *)
(***************************************************************************)
ReadHistory(m) ==
    /\ backfills < MaxBackfills
    /\ postedAt[m] > 0
    /\ m \notin gone
    /\ ~closed
    /\ backfills' = backfills + 1
    /\ pending' = pending \cup {[id |-> m, joined |-> leftAt]}
    /\ UNCHANGED <<queue, inflight, phase, database, count, wantStored, wantOut, wantPurged, discord, purges, moderation>>

SendBackfilled(p) ==
    /\ p \in pending
    /\ pending' = pending \ {p}
    /\ queue' = Append(queue, Event("message", p.id, postedAt[p.id], p.joined))
    /\ wantStored' = IF wantOut \/ wantBlocked \/ closed \/ p.id \in gone \/ postedAt[p.id] <= wantPurged
                      THEN wantStored
                      ELSE wantStored \cup {p.id}
    /\ UNCHANGED <<inflight, phase, database, count, wantOut, wantPurged, discord, backfills, purges, moderation>>

(***************************************************************************)
(* An admin runs purge-author (PurgeAuthor in store.go).  It works on the  *)
(* database directly, not through the queue: one transaction under the     *)
(* member lock removes the member's messages and remembers the time.       *)
(* Events published before it may still be waiting.                        *)
(***************************************************************************)
AdminPurge ==
    /\ purges < MaxPurges
    /\ purges' = purges + 1
    /\ stored' = {}
    /\ purged' = Max(purged, count)
    /\ wantStored' = {}
    /\ wantPurged' = count
    /\ UNCHANGED <<queue, inflight, phase, optedOut, deleted, kept, blocked, chanGone, count, wantOut, discord, backfill, moderation>>

(***************************************************************************)
(* A consumer.  Each action is one database transaction or one AMQP        *)
(* command, so other consumers can act between any two of them.            *)
(***************************************************************************)
Receive(c) ==
    /\ phase[c] = "idle"
    /\ queue /= <<>>
    /\ inflight' = [inflight EXCEPT ![c] = Head(queue)]
    /\ queue' = Tail(queue)
    /\ phase' = [phase EXCEPT ![c] = "received"]
    /\ UNCHANGED <<database, bot>>

Applying(c, type) ==
    /\ phase[c] = "received"
    /\ inflight[c].type = type
    /\ phase' = [phase EXCEPT ![c] = "applied"]
    /\ UNCHANGED <<queue, inflight, bot>>

\* The capture policy (Judge in policy.go) turns away a message posted
\* before its author's join date, which is every message from before they
\* last left.  Then InsertUnlessRemoved in store.go: one transaction under
\* the member, message and channel locks, which is what makes the checks
\* and the insert one step.
InsertUnlessRemoved(c) ==
    /\ Applying(c, "message")
    /\ stored' = IF \/ inflight[c].at <= inflight[c].joined
                     \/ optedOut \/ blocked > 0 \/ chanGone \/ inflight[c].id \in deleted \/ inflight[c].at <= purged
                  THEN stored
                  ELSE stored \cup {inflight[c].id}
    /\ UNCHANGED <<optedOut, deleted, purged, kept, blocked, chanGone>>

\* Delete: remove the message and remember that it was deleted.
ApplyDelete(c) ==
    /\ Applying(c, "delete")
    /\ stored' = stored \ {inflight[c].id}
    /\ deleted' = deleted \cup {inflight[c].id}
    /\ UNCHANGED <<optedOut, purged, kept, blocked, chanGone>>

\* OptOut: record it, remove the member's messages, remember the time.
ApplyOptOut(c) ==
    /\ Applying(c, "opt_out")
    /\ optedOut' = TRUE
    /\ stored' = {}
    /\ purged' = Max(purged, inflight[c].at)
    /\ kept' = (kept \/ KeepOptOutPurges)
    /\ UNCHANGED <<deleted, blocked, chanGone>>

\* OptIn: ignored unless the member is opted out and has not left or opted
\* out again since it was requested.  Capture resumes from that time, not
\* from before it.
ApplyOptIn(c) ==
    /\ Applying(c, "opt_in")
    /\ IF optedOut /\ inflight[c].at > purged
       THEN optedOut' = FALSE /\ purged' = inflight[c].at /\ kept' = (kept \/ KeepOptOutPurges)
       ELSE UNCHANGED <<optedOut, purged, kept>>
    /\ UNCHANGED <<stored, deleted, blocked, chanGone>>

\* Leave: remove what the member posted until then, remember the time.
ApplyLeave(c) ==
    /\ Applying(c, "leave")
    /\ stored' = {m \in stored : postedAt[m] > inflight[c].at}
    /\ purged' = Max(purged, inflight[c].at)
    /\ UNCHANGED <<optedOut, deleted, kept, blocked, chanGone>>

\* DeleteChannel in channels.go: remove the channel's messages and remember
\* that it is gone.
ApplyChannelDelete(c) ==
    /\ Applying(c, "channel_delete")
    /\ stored' = {}
    /\ chanGone' = TRUE
    /\ UNCHANGED <<optedOut, deleted, purged, kept, blocked>>

\* Block in moderation.go: record it, remove the member's messages, remember
\* the time for good.
ApplyBlock(c) ==
    /\ Applying(c, "block")
    /\ blocked' = Max(blocked, inflight[c].at)
    /\ stored' = {}
    /\ purged' = Max(purged, inflight[c].at)
    /\ kept' = TRUE
    /\ UNCHANGED <<optedOut, deleted, chanGone>>

\* Unblock: ignored unless the member was blocked before it was requested.
ApplyUnblock(c) ==
    /\ Applying(c, "unblock")
    /\ IF blocked > 0 /\ inflight[c].at > blocked
       THEN blocked' = 0 /\ purged' = Max(purged, inflight[c].at) /\ kept' = TRUE
       ELSE UNCHANGED <<blocked, purged, kept>>
    /\ UNCHANGED <<stored, optedOut, deleted, chanGone>>

Ack(c) ==
    /\ phase[c] = "applied"
    /\ inflight' = [inflight EXCEPT ![c] = None]
    /\ phase' = [phase EXCEPT ![c] = "idle"]
    /\ UNCHANGED <<queue, database, bot>>

\* A crash, a lost connection or a nack, anywhere before the ack: whatever
\* the consumer already wrote stays written, and the event is delivered again.
Fail(c) ==
    /\ phase[c] /= "idle"
    /\ queue' = <<inflight[c]>> \o queue
    /\ inflight' = [inflight EXCEPT ![c] = None]
    /\ phase' = [phase EXCEPT ![c] = "idle"]
    /\ UNCHANGED <<database, bot>>

\* The database forgets removals after a week (removalMemory in store.go).
\* No event waits in the queue that long, so this happens only when nothing
\* is waiting; a purge that came from an opt-out is kept.
Forget ==
    /\ queue = <<>>
    /\ pending = {}
    /\ \A c \in Consumers : phase[c] = "idle"
    /\ deleted /= {} \/ (purged /= 0 /\ ~kept)
    /\ deleted' = {}
    /\ purged' = IF kept THEN purged ELSE 0
    /\ UNCHANGED <<queue, inflight, phase, stored, optedOut, kept, blocked, chanGone, bot>>

Next ==
    \/ \E m \in MessageIds : PostMessage(m) \/ DeleteMessage(m)
    \/ OptOut
    \/ OptIn
    \/ Leave
    \/ DeleteChannel
    \/ Block
    \/ Unblock
    \/ AdminPurge
    \/ \E m \in MessageIds : ReadHistory(m)
    \/ \E p \in pending : SendBackfilled(p)
    \/ Forget
    \/ \E c \in Consumers :
        \/ Receive(c) \/ InsertUnlessRemoved(c)
        \/ ApplyDelete(c) \/ ApplyOptOut(c) \/ ApplyOptIn(c) \/ ApplyLeave(c)
        \/ ApplyChannelDelete(c) \/ ApplyBlock(c) \/ ApplyUnblock(c)
        \/ Ack(c) \/ Fail(c)

Spec == Init /\ [][Next]_vars

(***************************************************************************)
(* The properties.                                                         *)
(***************************************************************************)

\* At no moment does the database hold a message of a member it has
\* recorded as opted out.
NothingStoredWhileOptedOut == optedOut => stored = {}

\* The same for a member it has recorded as blocked.
NothingStoredWhileBlocked == blocked > 0 => stored = {}

Settled == queue = <<>> /\ pending = {} /\ \A c \in Consumers : phase[c] = "idle"

\* Once every published event has been applied and acknowledged, nothing is
\* stored that publish order would not have stored: no deleted message,
\* nothing from a deleted channel, and nothing from before the member left, opted out,
\* was blocked or was purged by an admin.
\* Holds for any number of consumers.
RemovalsAlwaysWin == Settled => stored \subseteq wantStored

\* Once settled, the database is exactly what applying the events in
\* publish order would give.  Failures and redeliveries make no difference.
\* Holds for one consumer only, and without admin purges: an opt-in still
\* waiting when an admin purges the member is ignored as out of date, so they
\* stay opted out.
MatchesPublishOrder == Settled => (stored = wantStored /\ optedOut = wantOut /\ (blocked > 0) = wantBlocked)
=============================================================================
