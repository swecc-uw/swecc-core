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
(* out of order, but a removal (delete, opt-out, leave) still always wins: *)
(* the database remembers removals and turns away a message that arrives   *)
(* after its own.  The same holds for an admin purge, which skips the      *)
(* queue.                                                                  *)
(*                                                                         *)
(* A backfill reads old messages from Discord's history and publishes them *)
(* again, with the time they were posted.  It can run long after the       *)
(* database has forgotten its week-old removals, so the model lets the     *)
(* database forget whenever nothing is waiting, and checks that a removal  *)
(* still wins.                                                             *)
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
    MaxAdminRemovals, \* how many times an admin runs purge-author or delete
    KeepOptOutPurges,  \* TRUE as the service is built: an opt-out purge is never forgotten
    KeepAdminRemovals  \* TRUE as the service is built: nor is what an admin removed

VARIABLES
    queue,      \* RabbitMQ: events waiting, oldest first
    inflight,   \* RabbitMQ: the unacknowledged event each consumer holds
    phase,      \* consumer: how far it is with its event
    stored,     \* database: message ids in knowledge.message
    optedOut,   \* database: whether knowledge.opt_out has the member
    deleted,    \* database: message ids in knowledge.withheld_message
    purged,     \* database: knowledge.member_purge, nothing posted up to this time may be stored
    kept,       \* database: whether that row is kept for good (member_purge.keep)
    keptIds,    \* database: the ids in `deleted` that are kept for good (withheld_message.keep)
    postedAt,   \* when each message was posted (created_at), 0 if not yet
    count,      \* bot: events published so far, which also serves as the clock
    wantStored, \* what `stored` should be once everything is applied
    wantOut,    \* what `optedOut` should be once everything is applied
    wantPurged, \* the member's last leave, opt-out or honoured opt-in: nothing posted up to it should be stored
    gone,       \* Discord: messages the member deleted, which history no longer returns
    leftAt,     \* Discord: when the member last left; their join date is later than this
    pending,    \* backfill: messages read from history and not yet published
    backfills,  \* backfill: messages read from history so far
    adminDeleted,  \* admin: messages removed with delete; unlike `gone`, still on Discord
    adminRemovals  \* admin: purge-author and delete runs so far

database == <<stored, optedOut, deleted, purged, kept, keptIds>>
discord == <<postedAt, gone, leftAt>>
admin == <<adminDeleted, adminRemovals>>
backfill == <<pending, backfills>>
bot == <<count, wantStored, wantOut, wantPurged, discord, backfill, admin>>
vars == <<queue, inflight, phase, database, bot>>

\* `at` is the time the bot stamps on the event; for a message, when it was
\* posted.  `joined` is the lower bound the bot knows for the author's join
\* date (author_joined_at), which the capture policy compares with `at`.
Event(type, id, at, joined) == [type |-> type, id |-> id, at |-> at, joined |-> joined]
None == Event("none", 0, 0, 0)

EventTypes == {"message", "delete", "opt_out", "opt_in", "leave"}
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
    /\ keptIds \subseteq MessageIds
    /\ adminDeleted \subseteq MessageIds
    /\ adminRemovals \in 0..MaxAdminRemovals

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
    /\ keptIds = {}
    /\ adminDeleted = {}
    /\ adminRemovals = 0

Max(a, b) == IF a > b THEN a ELSE b

(***************************************************************************)
(* The bot.  wantStored and wantOut record what applying the events one by *)
(* one, in the order they were published, would leave in the database.     *)
(***************************************************************************)
Publish(type, id) ==
    /\ count < MaxEvents
    /\ count' = count + 1
    /\ queue' = Append(queue, Event(type, id, count + 1, IF type = "message" THEN leftAt ELSE 0))
    /\ UNCHANGED <<inflight, phase, database, backfill, admin>>

PostMessage(m) ==
    /\ postedAt[m] = 0
    /\ Publish("message", m)
    /\ postedAt' = [postedAt EXCEPT ![m] = count + 1]
    /\ wantStored' = IF wantOut THEN wantStored ELSE wantStored \cup {m}
    /\ UNCHANGED <<wantOut, wantPurged, gone, leftAt>>

\* A copy a backfill has already read stays in `pending` and is still sent.
DeleteMessage(m) ==
    /\ postedAt[m] > 0
    /\ Publish("delete", m)
    /\ wantStored' = wantStored \ {m}
    /\ gone' = gone \cup {m}
    /\ UNCHANGED <<postedAt, leftAt, wantOut, wantPurged>>

OptOut ==
    /\ Publish("opt_out", 0)
    /\ wantOut' = TRUE
    /\ wantStored' = {}
    /\ wantPurged' = count + 1
    /\ UNCHANGED discord

\* What the member posted before opting out stays out after they opt back in.
OptIn ==
    /\ Publish("opt_in", 0)
    /\ wantOut' = FALSE
    /\ wantPurged' = IF wantOut THEN count + 1 ELSE wantPurged
    /\ UNCHANGED <<discord, wantStored>>

\* The member leaves the server (and may post again after rejoining).
Leave ==
    /\ Publish("leave", 0)
    /\ wantStored' = {}
    /\ wantPurged' = count + 1
    /\ leftAt' = count + 1
    /\ UNCHANGED <<postedAt, gone, wantOut>>

(***************************************************************************)
(* A backfill, in two steps as in slash_commands/backfill.py: the bot      *)
(* reads a page of history, stamping each message with the author's join   *)
(* date as it is then, and publishes the page afterwards.  The member can  *)
(* delete the message, leave or opt out in between.                        *)
(***************************************************************************)
ReadHistory(m) ==
    /\ backfills < MaxBackfills
    /\ postedAt[m] > 0
    /\ m \notin gone
    /\ backfills' = backfills + 1
    /\ pending' = pending \cup {[id |-> m, joined |-> leftAt]}
    /\ UNCHANGED <<queue, inflight, phase, database, count, wantStored, wantOut, wantPurged, discord, admin>>

SendBackfilled(p) ==
    /\ p \in pending
    /\ pending' = pending \ {p}
    /\ queue' = Append(queue, Event("message", p.id, postedAt[p.id], p.joined))
    /\ wantStored' = IF wantOut \/ p.id \in gone \cup adminDeleted \/ postedAt[p.id] <= wantPurged
                      THEN wantStored
                      ELSE wantStored \cup {p.id}
    /\ UNCHANGED <<inflight, phase, database, count, wantOut, wantPurged, discord, backfills, admin>>

(***************************************************************************)
(* An admin runs purge-author (PurgeAuthor in store.go).  It works on the  *)
(* database directly, not through the queue: one transaction under the     *)
(* member lock removes the member's messages and remembers the time.       *)
(* Events published before it may still be waiting.                        *)
(***************************************************************************)
AdminPurge ==
    /\ adminRemovals < MaxAdminRemovals
    /\ adminRemovals' = adminRemovals + 1
    /\ stored' = {}
    /\ purged' = Max(purged, count)
    /\ kept' = (kept \/ KeepAdminRemovals)
    /\ wantStored' = {}
    /\ wantPurged' = count
    /\ UNCHANGED <<queue, inflight, phase, optedOut, deleted, keptIds, count, wantOut, discord, backfill, adminDeleted>>

\* An admin runs delete (AdminDelete in store.go), also directly.
AdminDelete(m) ==
    /\ adminRemovals < MaxAdminRemovals
    /\ postedAt[m] > 0
    /\ adminRemovals' = adminRemovals + 1
    /\ adminDeleted' = adminDeleted \cup {m}
    /\ stored' = stored \ {m}
    /\ deleted' = deleted \cup {m}
    /\ keptIds' = IF KeepAdminRemovals THEN keptIds \cup {m} ELSE keptIds
    /\ wantStored' = wantStored \ {m}
    /\ UNCHANGED <<queue, inflight, phase, optedOut, purged, kept, count, wantOut, wantPurged, discord, backfill>>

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
\* the member and message locks, which is what makes the checks and the
\* insert one step.
InsertUnlessRemoved(c) ==
    /\ Applying(c, "message")
    /\ stored' = IF \/ inflight[c].at <= inflight[c].joined
                     \/ optedOut \/ inflight[c].id \in deleted \/ inflight[c].at <= purged
                  THEN stored
                  ELSE stored \cup {inflight[c].id}
    /\ UNCHANGED <<optedOut, deleted, purged, kept, keptIds>>

\* Delete: remove the message and remember that it was deleted.
ApplyDelete(c) ==
    /\ Applying(c, "delete")
    /\ stored' = stored \ {inflight[c].id}
    /\ deleted' = deleted \cup {inflight[c].id}
    /\ UNCHANGED <<optedOut, purged, kept, keptIds>>

\* OptOut: record it, remove the member's messages, remember the time.
ApplyOptOut(c) ==
    /\ Applying(c, "opt_out")
    /\ optedOut' = TRUE
    /\ stored' = {}
    /\ purged' = Max(purged, inflight[c].at)
    /\ kept' = (kept \/ KeepOptOutPurges)
    /\ UNCHANGED <<deleted, keptIds>>

\* OptIn: ignored unless the member is opted out and has not left or opted
\* out again since it was requested.  Capture resumes from that time, not
\* from before it.
ApplyOptIn(c) ==
    /\ Applying(c, "opt_in")
    /\ IF optedOut /\ inflight[c].at > purged
       THEN optedOut' = FALSE /\ purged' = inflight[c].at /\ kept' = (kept \/ KeepOptOutPurges)
       ELSE UNCHANGED <<optedOut, purged, kept>>
    /\ UNCHANGED <<stored, deleted, keptIds>>

\* Leave: remove what the member posted until then, remember the time.
ApplyLeave(c) ==
    /\ Applying(c, "leave")
    /\ stored' = {m \in stored : postedAt[m] > inflight[c].at}
    /\ purged' = Max(purged, inflight[c].at)
    /\ UNCHANGED <<optedOut, deleted, kept, keptIds>>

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
\* is waiting; what came from an opt-out or an admin is kept.
Forget ==
    /\ queue = <<>>
    /\ pending = {}
    /\ \A c \in Consumers : phase[c] = "idle"
    /\ deleted /= keptIds \/ (purged /= 0 /\ ~kept)
    /\ deleted' = keptIds
    /\ purged' = IF kept THEN purged ELSE 0
    /\ UNCHANGED <<queue, inflight, phase, stored, optedOut, kept, keptIds, bot>>

Next ==
    \/ \E m \in MessageIds : PostMessage(m) \/ DeleteMessage(m) \/ AdminDelete(m)
    \/ OptOut
    \/ OptIn
    \/ Leave
    \/ AdminPurge
    \/ \E m \in MessageIds : ReadHistory(m)
    \/ \E p \in pending : SendBackfilled(p)
    \/ Forget
    \/ \E c \in Consumers :
        \/ Receive(c) \/ InsertUnlessRemoved(c)
        \/ ApplyDelete(c) \/ ApplyOptOut(c) \/ ApplyOptIn(c) \/ ApplyLeave(c)
        \/ Ack(c) \/ Fail(c)

Spec == Init /\ [][Next]_vars

(***************************************************************************)
(* The properties.                                                         *)
(***************************************************************************)

\* At no moment does the database hold a message of a member it has
\* recorded as opted out.
NothingStoredWhileOptedOut == optedOut => stored = {}

Settled == queue = <<>> /\ pending = {} /\ \A c \in Consumers : phase[c] = "idle"

\* Once every published event has been applied and acknowledged, nothing is
\* stored that publish order would not have stored: no deleted message, and
\* nothing from before the member left, opted out or was purged by an admin.
\* Holds for any number of consumers.
RemovalsAlwaysWin == Settled => stored \subseteq wantStored

\* Once settled, the database is exactly what applying the events in
\* publish order would give.  Failures and redeliveries make no difference.
\* Holds for one consumer only, and without admin purges: an opt-in still
\* waiting when an admin purges the member is ignored as out of date, so they
\* stay opted out.
MatchesPublishOrder == Settled => (stored = wantStored /\ optedOut = wantOut)
=============================================================================
