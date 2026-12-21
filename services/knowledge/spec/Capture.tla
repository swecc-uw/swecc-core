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
(* the two properties at the end of this file.  With one consumer they     *)
(* hold.  With two they do not, which is why the service is deployed       *)
(* stop-first and never scaled past one replica.                           *)
(*                                                                         *)
(* Left out on purpose: edits (guarded by timestamps, covered by tests),   *)
(* the capture policy (a pure function of the event) and the opt-in wait   *)
(* (here every opt-in is honoured, which is the harder case for safety).   *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS
    Consumers,   \* the service's replicas, e.g. {"c1"}
    MessageIds,  \* messages the member may post, e.g. 1..2
    MaxEvents    \* how many events the bot publishes in one run

VARIABLES
    queue,      \* RabbitMQ: events waiting, oldest first
    inflight,   \* RabbitMQ: the unacknowledged event each consumer holds
    phase,      \* consumer: how far it is with its event
    stored,     \* database: message ids in knowledge.message
    optedOut,   \* database: whether knowledge.opt_out has the member
    posted,     \* bot: message ids already used
    count,      \* bot: events published so far
    wantStored, \* what `stored` should be once everything is applied
    wantOut     \* what `optedOut` should be once everything is applied

vars == <<queue, inflight, phase, stored, optedOut, posted, count, wantStored, wantOut>>

Event(type, id) == [type |-> type, id |-> id]
None == Event("none", 0)

EventTypes == {"message", "delete", "opt_out", "opt_in"}

TypeOK ==
    /\ queue \in Seq([type : EventTypes, id : MessageIds \cup {0}])
    /\ inflight \in [Consumers -> [type : EventTypes \cup {"none"}, id : MessageIds \cup {0}]]
    /\ phase \in [Consumers -> {"idle", "received", "checked", "applied"}]
    /\ stored \subseteq MessageIds
    /\ optedOut \in BOOLEAN
    /\ posted \subseteq MessageIds
    /\ count \in 0..MaxEvents
    /\ wantStored \subseteq MessageIds
    /\ wantOut \in BOOLEAN

Init ==
    /\ queue = <<>>
    /\ inflight = [c \in Consumers |-> None]
    /\ phase = [c \in Consumers |-> "idle"]
    /\ stored = {}
    /\ optedOut = FALSE
    /\ posted = {}
    /\ count = 0
    /\ wantStored = {}
    /\ wantOut = FALSE

(***************************************************************************)
(* The bot.  wantStored and wantOut record what applying the events one by *)
(* one, in the order they were published, would leave in the database.     *)
(***************************************************************************)
Publish(event) ==
    /\ count < MaxEvents
    /\ count' = count + 1
    /\ queue' = Append(queue, event)
    /\ UNCHANGED <<inflight, phase, stored, optedOut>>

PostMessage(m) ==
    /\ m \notin posted
    /\ Publish(Event("message", m))
    /\ posted' = posted \cup {m}
    /\ wantStored' = IF wantOut THEN wantStored ELSE wantStored \cup {m}
    /\ UNCHANGED wantOut

DeleteMessage(m) ==
    /\ m \in posted
    /\ Publish(Event("delete", m))
    /\ wantStored' = wantStored \ {m}
    /\ UNCHANGED <<posted, wantOut>>

OptOut ==
    /\ Publish(Event("opt_out", 0))
    /\ wantOut' = TRUE
    /\ wantStored' = {}
    /\ UNCHANGED posted

OptIn ==
    /\ Publish(Event("opt_in", 0))
    /\ wantOut' = FALSE
    /\ UNCHANGED <<posted, wantStored>>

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
    /\ UNCHANGED <<stored, optedOut, posted, count, wantStored, wantOut>>

\* SELECT EXISTS (... FROM knowledge.opt_out ...): skip the message, or go on to insert it.
CheckOptOut(c) ==
    /\ phase[c] = "received"
    /\ inflight[c].type = "message"
    /\ phase' = [phase EXCEPT ![c] = IF optedOut THEN "applied" ELSE "checked"]
    /\ UNCHANGED <<queue, inflight, stored, optedOut, posted, count, wantStored, wantOut>>

\* INSERT ... ON CONFLICT DO NOTHING, in its own transaction after the check.
Insert(c) ==
    /\ phase[c] = "checked"
    /\ stored' = stored \cup {inflight[c].id}
    /\ phase' = [phase EXCEPT ![c] = "applied"]
    /\ UNCHANGED <<queue, inflight, optedOut, posted, count, wantStored, wantOut>>

ApplyDelete(c) ==
    /\ phase[c] = "received"
    /\ inflight[c].type = "delete"
    /\ stored' = stored \ {inflight[c].id}
    /\ phase' = [phase EXCEPT ![c] = "applied"]
    /\ UNCHANGED <<queue, inflight, optedOut, posted, count, wantStored, wantOut>>

\* One transaction: record the opt-out and remove the member's messages.
ApplyOptOut(c) ==
    /\ phase[c] = "received"
    /\ inflight[c].type = "opt_out"
    /\ optedOut' = TRUE
    /\ stored' = {}
    /\ phase' = [phase EXCEPT ![c] = "applied"]
    /\ UNCHANGED <<queue, inflight, posted, count, wantStored, wantOut>>

ApplyOptIn(c) ==
    /\ phase[c] = "received"
    /\ inflight[c].type = "opt_in"
    /\ optedOut' = FALSE
    /\ phase' = [phase EXCEPT ![c] = "applied"]
    /\ UNCHANGED <<queue, inflight, stored, posted, count, wantStored, wantOut>>

Ack(c) ==
    /\ phase[c] = "applied"
    /\ inflight' = [inflight EXCEPT ![c] = None]
    /\ phase' = [phase EXCEPT ![c] = "idle"]
    /\ UNCHANGED <<queue, stored, optedOut, posted, count, wantStored, wantOut>>

\* A crash, a lost connection or a nack, anywhere before the ack: whatever
\* the consumer already wrote stays written, and the event is delivered again.
Fail(c) ==
    /\ phase[c] /= "idle"
    /\ queue' = <<inflight[c]>> \o queue
    /\ inflight' = [inflight EXCEPT ![c] = None]
    /\ phase' = [phase EXCEPT ![c] = "idle"]
    /\ UNCHANGED <<stored, optedOut, posted, count, wantStored, wantOut>>

Next ==
    \/ \E m \in MessageIds : PostMessage(m) \/ DeleteMessage(m)
    \/ OptOut
    \/ OptIn
    \/ \E c \in Consumers :
        \/ Receive(c) \/ CheckOptOut(c) \/ Insert(c)
        \/ ApplyDelete(c) \/ ApplyOptOut(c) \/ ApplyOptIn(c)
        \/ Ack(c) \/ Fail(c)

Spec == Init /\ [][Next]_vars

(***************************************************************************)
(* The properties.                                                         *)
(***************************************************************************)

\* At no moment does the database hold a message of a member it has
\* recorded as opted out.
NothingStoredWhileOptedOut == optedOut => stored = {}

\* Once every published event has been applied and acknowledged, the
\* database is exactly what applying them in publish order would give.
\* Failures and redeliveries along the way make no difference.
Settled == queue = <<>> /\ \A c \in Consumers : phase[c] = "idle"
MatchesPublishOrder == Settled => (stored = wantStored /\ optedOut = wantOut)
=============================================================================
