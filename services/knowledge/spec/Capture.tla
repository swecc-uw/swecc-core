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
(* queue.                                                                  *)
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
    MaxEvents,   \* how many events the bot publishes in one run
    MaxPurges    \* how many times an admin runs purge-author

VARIABLES
    queue,      \* RabbitMQ: events waiting, oldest first
    inflight,   \* RabbitMQ: the unacknowledged event each consumer holds
    phase,      \* consumer: how far it is with its event
    stored,     \* database: message ids in knowledge.message
    optedOut,   \* database: whether knowledge.opt_out has the member
    deleted,    \* database: message ids in knowledge.withheld_message
    purged,     \* database: knowledge.member_purge, nothing posted up to this time may be stored
    chanGone,   \* database: whether knowledge.deleted_channel has the channel
    postedAt,   \* when each message was posted (created_at), 0 if not yet
    count,      \* bot: events published so far, which also serves as the clock
    wantStored, \* what `stored` should be once everything is applied
    wantOut,    \* what `optedOut` should be once everything is applied
    closed,     \* bot: whether the channel was deleted, so nothing more is posted
    purges      \* admin: purge-author runs so far

database == <<stored, optedOut, deleted, purged, chanGone>>
bot == <<postedAt, count, wantStored, wantOut, closed, purges>>
vars == <<queue, inflight, phase, database, bot>>

\* `at` is the time the bot stamps on the event.
Event(type, id, at) == [type |-> type, id |-> id, at |-> at]
None == Event("none", 0, 0)

EventTypes == {"message", "delete", "opt_out", "opt_in", "leave", "channel_delete"}
Times == 0..MaxEvents

TypeOK ==
    /\ queue \in Seq([type : EventTypes, id : MessageIds \cup {0}, at : Times])
    /\ inflight \in [Consumers -> [type : EventTypes \cup {"none"}, id : MessageIds \cup {0}, at : Times]]
    /\ phase \in [Consumers -> {"idle", "received", "applied"}]
    /\ stored \subseteq MessageIds
    /\ optedOut \in BOOLEAN
    /\ deleted \subseteq MessageIds
    /\ purged \in Times
    /\ postedAt \in [MessageIds -> Times]
    /\ count \in Times
    /\ wantStored \subseteq MessageIds
    /\ wantOut \in BOOLEAN
    /\ chanGone \in BOOLEAN
    /\ closed \in BOOLEAN
    /\ purges \in 0..MaxPurges

Init ==
    /\ queue = <<>>
    /\ inflight = [c \in Consumers |-> None]
    /\ phase = [c \in Consumers |-> "idle"]
    /\ stored = {}
    /\ optedOut = FALSE
    /\ deleted = {}
    /\ purged = 0
    /\ postedAt = [m \in MessageIds |-> 0]
    /\ count = 0
    /\ wantStored = {}
    /\ wantOut = FALSE
    /\ chanGone = FALSE
    /\ closed = FALSE
    /\ purges = 0

Max(a, b) == IF a > b THEN a ELSE b

(***************************************************************************)
(* The bot.  wantStored and wantOut record what applying the events one by *)
(* one, in the order they were published, would leave in the database.     *)
(***************************************************************************)
Publish(type, id) ==
    /\ count < MaxEvents
    /\ count' = count + 1
    /\ queue' = Append(queue, Event(type, id, count + 1))
    /\ UNCHANGED <<inflight, phase, database, purges>>

PostMessage(m) ==
    /\ postedAt[m] = 0
    /\ ~closed
    /\ Publish("message", m)
    /\ postedAt' = [postedAt EXCEPT ![m] = count + 1]
    /\ wantStored' = IF wantOut THEN wantStored ELSE wantStored \cup {m}
    /\ UNCHANGED <<wantOut, closed>>

DeleteMessage(m) ==
    /\ postedAt[m] > 0
    /\ Publish("delete", m)
    /\ wantStored' = wantStored \ {m}
    /\ UNCHANGED <<postedAt, wantOut, closed>>

OptOut ==
    /\ Publish("opt_out", 0)
    /\ wantOut' = TRUE
    /\ wantStored' = {}
    /\ UNCHANGED <<postedAt, closed>>

OptIn ==
    /\ Publish("opt_in", 0)
    /\ wantOut' = FALSE
    /\ UNCHANGED <<postedAt, wantStored, closed>>

\* The member leaves the server (and may post again after rejoining).
Leave ==
    /\ Publish("leave", 0)
    /\ wantStored' = {}
    /\ UNCHANGED <<postedAt, wantOut, closed>>

DeleteChannel ==
    /\ ~closed
    /\ Publish("channel_delete", 0)
    /\ closed' = TRUE
    /\ wantStored' = {}
    /\ UNCHANGED <<postedAt, wantOut>>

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
    /\ UNCHANGED <<queue, inflight, phase, optedOut, deleted, chanGone, postedAt, count, wantOut, closed>>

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

\* InsertUnlessRemoved in store.go: one transaction under the member,
\* message and channel locks, which is what makes the checks and the insert one step.
InsertUnlessRemoved(c) ==
    /\ Applying(c, "message")
    /\ stored' = IF optedOut \/ chanGone \/ inflight[c].id \in deleted \/ inflight[c].at <= purged
                  THEN stored
                  ELSE stored \cup {inflight[c].id}
    /\ UNCHANGED <<optedOut, deleted, purged, chanGone>>

\* Delete: remove the message and remember that it was deleted.
ApplyDelete(c) ==
    /\ Applying(c, "delete")
    /\ stored' = stored \ {inflight[c].id}
    /\ deleted' = deleted \cup {inflight[c].id}
    /\ UNCHANGED <<optedOut, purged, chanGone>>

\* OptOut: record it, remove the member's messages, remember the time.
ApplyOptOut(c) ==
    /\ Applying(c, "opt_out")
    /\ optedOut' = TRUE
    /\ stored' = {}
    /\ purged' = Max(purged, inflight[c].at)
    /\ UNCHANGED <<deleted, chanGone>>

\* OptIn: ignored unless the member is opted out and has not left or opted
\* out again since it was requested.  Capture resumes from that time, not
\* from before it.
ApplyOptIn(c) ==
    /\ Applying(c, "opt_in")
    /\ IF optedOut /\ inflight[c].at > purged
       THEN optedOut' = FALSE /\ purged' = inflight[c].at
       ELSE UNCHANGED <<optedOut, purged>>
    /\ UNCHANGED <<stored, deleted, chanGone>>

\* Leave: remove what the member posted until then, remember the time.
ApplyLeave(c) ==
    /\ Applying(c, "leave")
    /\ stored' = {m \in stored : postedAt[m] > inflight[c].at}
    /\ purged' = Max(purged, inflight[c].at)
    /\ UNCHANGED <<optedOut, deleted, chanGone>>

\* DeleteChannel in channels.go: remove the channel's messages and remember
\* that it is gone.
ApplyChannelDelete(c) ==
    /\ Applying(c, "channel_delete")
    /\ stored' = {}
    /\ chanGone' = TRUE
    /\ UNCHANGED <<optedOut, deleted, purged>>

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

Next ==
    \/ \E m \in MessageIds : PostMessage(m) \/ DeleteMessage(m)
    \/ OptOut
    \/ OptIn
    \/ Leave
    \/ DeleteChannel
    \/ AdminPurge
    \/ \E c \in Consumers :
        \/ Receive(c) \/ InsertUnlessRemoved(c)
        \/ ApplyDelete(c) \/ ApplyOptOut(c) \/ ApplyOptIn(c) \/ ApplyLeave(c)
        \/ ApplyChannelDelete(c)
        \/ Ack(c) \/ Fail(c)

Spec == Init /\ [][Next]_vars

(***************************************************************************)
(* The properties.                                                         *)
(***************************************************************************)

\* At no moment does the database hold a message of a member it has
\* recorded as opted out.
NothingStoredWhileOptedOut == optedOut => stored = {}

Settled == queue = <<>> /\ \A c \in Consumers : phase[c] = "idle"

\* Once every published event has been applied and acknowledged, nothing is
\* stored that publish order would not have stored: no deleted message,
\* nothing from a deleted channel, and nothing from before the member left, opted out or was purged by an admin.
\* Holds for any number of consumers.
RemovalsAlwaysWin == Settled => stored \subseteq wantStored

\* Once settled, the database is exactly what applying the events in
\* publish order would give.  Failures and redeliveries make no difference.
\* Holds for one consumer only, and without admin purges: an opt-in still
\* waiting when an admin purges the member is ignored as out of date, so they
\* stay opted out.
MatchesPublishOrder == Settled => (stored = wantStored /\ optedOut = wantOut)
=============================================================================
