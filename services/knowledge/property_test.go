package main

import (
	"context"
	"errors"
	"maps"
	"slices"
	"sync"
	"testing"
	"time"

	"pgregory.net/rapid"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// These tests hold the real service, on a real database, to the
// properties that spec/Capture.tla proves for the protocol. rapid makes up
// event histories, delivers some events more than once as RabbitMQ does after
// a failure, and shrinks any history that breaks a property to a short one.

// reference is the service's rules written as plainly as possible: what the
// database should hold after the events so far, each applied exactly once.
type reference struct {
	policy   CapturePolicy
	messages map[db.MessageID]storedMessage
	optedOut map[db.AuthorID]time.Time
	withheld map[db.MessageID]bool     // deleted, or edited before it arrived
	purged   map[db.AuthorID]time.Time // nothing posted up to this time may be stored
	gone     map[db.ChannelID]bool     // deleted channels and threads
	blocked  map[db.AuthorID]time.Time
}

func newReference(policy CapturePolicy) *reference {
	return &reference{
		policy:   policy,
		messages: map[db.MessageID]storedMessage{},
		optedOut: map[db.AuthorID]time.Time{},
		withheld: map[db.MessageID]bool{},
		purged:   map[db.AuthorID]time.Time{},
		gone:     map[db.ChannelID]bool{},
		blocked:  map[db.AuthorID]time.Time{},
	}
}

type storedMessage struct {
	Author    db.AuthorID
	Content   string
	CreatedAt time.Time
	EditedAt  time.Time // zero when never edited
}

func (r *reference) apply(event Event) {
	switch e := event.(type) {
	case MessageCreated:
		_, optedOut := r.optedOut[e.AuthorID]
		_, blocked := r.blocked[e.AuthorID]
		_, present := r.messages[e.MessageID]
		purged, everPurged := r.purged[e.AuthorID]
		removed := optedOut || blocked || r.withheld[e.MessageID] || (everPurged && !e.CreatedAt.After(purged)) ||
			r.gone[e.ChannelID] || (e.ParentChannelID != nil && r.gone[*e.ParentChannelID])
		if r.policy.Judge(e) == Eligible && !removed && !present {
			r.messages[e.MessageID] = storedMessage{Author: e.AuthorID, Content: e.Content, CreatedAt: e.CreatedAt}
		}
	case MessageEdited:
		message, present := r.messages[e.MessageID]
		if !present {
			r.withheld[e.MessageID] = true
		} else if message.EditedAt.Before(e.EditedAt) {
			message.Content, message.EditedAt = e.Content, e.EditedAt
			r.messages[e.MessageID] = message
		}
	case MessageDeleted:
		delete(r.messages, e.MessageID)
		r.withheld[e.MessageID] = true
	case MemberOptedOut:
		if _, already := r.optedOut[e.AuthorID]; !already {
			r.optedOut[e.AuthorID] = e.RequestedAt
		}
		r.purge(e.AuthorID, e.RequestedAt)
		r.forget(e.AuthorID, func(storedMessage) bool { return true })
	case MemberOptedIn:
		since, optedOut := r.optedOut[e.AuthorID]
		if optedOut && e.RequestedAt.Sub(since) >= r.policy.OptInWait && e.RequestedAt.After(r.purged[e.AuthorID]) {
			delete(r.optedOut, e.AuthorID)
			r.purge(e.AuthorID, e.RequestedAt)
		}
	case MemberBlocked:
		if e.RequestedAt.After(r.blocked[e.AuthorID]) {
			r.blocked[e.AuthorID] = e.RequestedAt
		}
		r.purge(e.AuthorID, e.RequestedAt)
		r.forget(e.AuthorID, func(storedMessage) bool { return true })
	case MemberUnblocked:
		if since, blocked := r.blocked[e.AuthorID]; blocked && e.RequestedAt.After(since) {
			delete(r.blocked, e.AuthorID)
			r.purge(e.AuthorID, e.RequestedAt)
		}
	case MemberLeft:
		r.purge(e.AuthorID, e.LeftAt)
		r.forget(e.AuthorID, func(m storedMessage) bool { return !m.CreatedAt.After(e.LeftAt) })
	case ChannelDeleted:
		r.gone[e.ChannelID] = true
		maps.DeleteFunc(r.messages, func(id db.MessageID, _ storedMessage) bool {
			return e.ChannelID == watchedChannel || e.ChannelID == threadOf(id)
		})
	}
}

func (r *reference) purge(author db.AuthorID, through time.Time) {
	if through.After(r.purged[author]) {
		r.purged[author] = through
	}
}

func (r *reference) forget(author db.AuthorID, which func(storedMessage) bool) {
	maps.DeleteFunc(r.messages, func(_ db.MessageID, m storedMessage) bool { return m.Author == author && which(m) })
}

// A handful of members and messages, so that histories keep returning to the
// same rows. A message always belongs to the same member and to the same
// thread under the watched channel.
var (
	someAuthors  = []db.AuthorID{4401, 4410, 4422}
	someMessages = []db.MessageID{1, 2, 3, 4, 5, 6}
)

func authorOf(id db.MessageID) db.AuthorID {
	return someAuthors[int(id)%len(someAuthors)]
}

func threadOf(id db.MessageID) db.ChannelID {
	return db.ChannelID(99100 + int64(id)%2)
}

func anyEvent(policy CapturePolicy) *rapid.Generator[Event] {
	return rapid.Custom(func(t *rapid.T) Event {
		id := rapid.SampledFrom(someMessages).Draw(t, "message")
		member := rapid.SampledFrom(someAuthors).Draw(t, "member")
		// Minutes are coarse enough to repeat and to land on both sides of the opt-in wait.
		at := postedAt.Add(time.Duration(rapid.IntRange(0, int(3*policy.OptInWait/time.Minute)).Draw(t, "minutes")) * time.Minute)
		content := rapid.SampledFrom([]string{"first", "second", "third"}).Draw(t, "content")
		switch rapid.SampledFrom([]string{"message", "message", "edit", "delete", "opt_out", "opt_in", "leave", "channel_delete", "block", "unblock"}).Draw(t, "type") {
		case "message":
			return created(inThread(threadOf(id), watchedChannel), func(e *MessageCreated) {
				e.MessageID, e.AuthorID, e.Content, e.CreatedAt = id, authorOf(id), content, at
				// One message in five is one the policy turns away.
				e.AuthorVerified = rapid.IntRange(1, 5).Draw(t, "verified") > 1
			})
		case "edit":
			return MessageEdited{MessageID: id, ChannelID: watchedChannel, Content: content, EditedAt: at}
		case "delete":
			return MessageDeleted{MessageID: id, ChannelID: watchedChannel}
		case "opt_out":
			return MemberOptedOut{AuthorID: member, RequestedAt: at}
		case "opt_in":
			return MemberOptedIn{AuthorID: member, RequestedAt: at}
		case "block":
			return MemberBlocked{AuthorID: member, BlockedBy: officer, RequestedAt: at}
		case "unblock":
			return MemberUnblocked{AuthorID: member, RequestedAt: at}
		case "channel_delete":
			// Mostly a thread: once the whole channel is gone, nothing more is stored.
			if rapid.IntRange(1, 4).Draw(t, "whole channel") == 1 {
				return ChannelDeleted{watchedChannel}
			}
			return ChannelDeleted{threadOf(id)}
		}
		return MemberLeft{AuthorID: member, LeftAt: at}
	})
}

func TestTheDatabaseAlwaysMatchesEventsAppliedOnceInOrder(t *testing.T) {
	ctx := context.Background()
	rapid.Check(t, func(t *rapid.T) {
		if _, err := testPool.Exec(ctx, emptyEveryTable); err != nil {
			t.Fatal(err)
		}
		capture := CaptureService{Policy: testSettings.Policy, Store: NewMessageStore(testPool)}
		want := newReference(capture.Policy)

		for _, event := range rapid.SliceOfN(anyEvent(capture.Policy), 1, 40).Draw(t, "events") {
			deliveries := rapid.IntRange(1, 3).Draw(t, "deliveries")
			for range deliveries {
				if _, err := capture.Handle(ctx, event); err != nil {
					t.Fatal(err)
				}
			}
			want.apply(event)

			messages, optedOut := databaseContents(ctx, t, capture.Store)
			if !maps.Equal(messages, want.messages) {
				t.Fatalf("after %s delivered %d times: stored %v, want %v", event.Type(), deliveries, messages, want.messages)
			}
			if !maps.EqualFunc(optedOut, want.optedOut, time.Time.Equal) {
				t.Fatalf("after %s delivered %d times: opted out %v, want %v", event.Type(), deliveries, optedOut, want.optedOut)
			}
			blocked := blockedInDatabase(ctx, t, capture.Store)
			if !maps.EqualFunc(blocked, want.blocked, time.Time.Equal) {
				t.Fatalf("after %s delivered %d times: blocked %v, want %v", event.Type(), deliveries, blocked, want.blocked)
			}
			for id, message := range messages {
				if _, out := optedOut[message.Author]; out {
					t.Fatalf("message %d is stored although member %d has opted out", id, message.Author)
				}
				if _, isBlocked := blocked[message.Author]; isBlocked {
					t.Fatalf("message %d is stored although member %d is blocked", id, message.Author)
				}
			}
		}
	})
}

func databaseContents(ctx context.Context, t *rapid.T, store MessageStore) (map[db.MessageID]storedMessage, map[db.AuthorID]time.Time) {
	rows, err := store.Recent(ctx, nil, nil, 1000)
	if err != nil {
		t.Fatal(err)
	}
	messages := map[db.MessageID]storedMessage{}
	for _, row := range rows {
		message := storedMessage{Author: row.AuthorID, Content: row.Content, CreatedAt: row.CreatedAt.UTC()}
		if row.EditedAt != nil {
			message.EditedAt = row.EditedAt.UTC()
		}
		messages[row.MessageID] = message
	}
	optOuts, err := store.OptOuts(ctx)
	if err != nil {
		t.Fatal(err)
	}
	optedOut := map[db.AuthorID]time.Time{}
	for _, row := range optOuts {
		optedOut[row.AuthorID] = row.OptedOutAt
	}
	return messages, optedOut
}

func blockedInDatabase(ctx context.Context, t *rapid.T, store MessageStore) map[db.AuthorID]time.Time {
	rows, err := store.BlockedMembers(ctx)
	if err != nil {
		t.Fatal(err)
	}
	blocked := map[db.AuthorID]time.Time{}
	for _, row := range rows {
		blocked[row.AuthorID] = row.BlockedAt
	}
	return blocked
}

// The reference model is itself checked against the cases the spec names, so
// that a mistake in it cannot hide the same mistake in the service.
func TestReferenceModelFollowsTheSpec(t *testing.T) {
	policy := testSettings.Policy
	message := created(func(e *MessageCreated) { e.MessageID, e.AuthorID = 3, authorOf(3) })
	optOut := MemberOptedOut{AuthorID: message.AuthorID, RequestedAt: postedAt}
	early := MemberOptedIn{AuthorID: message.AuthorID, RequestedAt: postedAt.Add(policy.OptInWait - time.Minute)}
	onTime := MemberOptedIn{AuthorID: message.AuthorID, RequestedAt: postedAt.Add(policy.OptInWait)}

	later := message
	later.CreatedAt = onTime.RequestedAt.Add(time.Minute)

	blocked := MemberBlocked{message.AuthorID, officer, postedAt}
	lifted := MemberUnblocked{message.AuthorID, postedAt.Add(time.Minute)}

	inAThread := message
	inThread(threadOf(3), watchedChannel)(&inAThread)

	cases := []struct {
		name   string
		events []Event
		stored []db.MessageID
		out    bool
	}{
		{"a message is stored", []Event{message}, []db.MessageID{3}, false},
		{"an opt-out purges", []Event{message, optOut}, nil, true},
		{"nothing is stored while opted out", []Event{optOut, message}, nil, true},
		{"an early opt-in is not honoured", []Event{optOut, early, message}, nil, true},
		{"an opt-in after the wait is honoured", []Event{optOut, onTime, later}, []db.MessageID{3}, false},
		{"a delete removes", []Event{message, MessageDeleted{MessageID: 3}}, nil, false},
		{"leaving purges without opting out", []Event{message, MemberLeft{message.AuthorID, postedAt}}, nil, false},
		{"a message is not stored after its delete", []Event{MessageDeleted{MessageID: 3}, message}, nil, false},
		{"a message is not stored after its author left", []Event{MemberLeft{message.AuthorID, postedAt}, message}, nil, false},
		{"deleting a thread removes its messages", []Event{inAThread, ChannelDeleted{threadOf(3)}}, nil, false},
		{"a message is not stored after its channel's delete", []Event{ChannelDeleted{watchedChannel}, inAThread}, nil, false},
		{"deleting another thread keeps it", []Event{inAThread, ChannelDeleted{threadOf(4)}}, []db.MessageID{3}, false},
		{"a block purges", []Event{message, blocked}, nil, false},
		{"nothing is stored while blocked", []Event{blocked, later}, nil, false},
		{"an unblock lets later messages in", []Event{blocked, lifted, later}, []db.MessageID{3}, false},
		{"an old message is not stored after the unblock", []Event{blocked, lifted, message}, nil, false},
		{"an old message is not stored after the opt-in", []Event{optOut, onTime, message}, nil, false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			model := newReference(policy)
			for _, event := range c.events {
				model.apply(event)
			}
			if got := slices.Sorted(maps.Keys(model.messages)); !slices.Equal(got, c.stored) {
				t.Errorf("stored: got %v, want %v", got, c.stored)
			}
			_, out := model.optedOut[message.AuthorID]
			expect(t, "opted out", out, c.out)
		})
	}
}

// With two copies of the service on the queue, a member's message and its
// removal can be applied at the same moment, in either order. Whichever wins,
// the message must not be left behind; spec/Capture.tla proves this for the
// protocol.
func TestAMessageRacingItsRemovalIsNeverLeftStored(t *testing.T) {
	event := func(removal func(MessageCreated) Event) func(context.Context, CaptureService, MessageCreated) error {
		return func(ctx context.Context, capture CaptureService, m MessageCreated) error {
			_, err := capture.Handle(ctx, removal(m))
			return err
		}
	}
	removals := map[string]func(context.Context, CaptureService, MessageCreated) error{
		"opt-out":        event(func(m MessageCreated) Event { return MemberOptedOut{m.AuthorID, m.CreatedAt.Add(time.Minute)} }),
		"leave":          event(func(m MessageCreated) Event { return MemberLeft{m.AuthorID, m.CreatedAt.Add(time.Minute)} }),
		"block":          event(func(m MessageCreated) Event { return MemberBlocked{m.AuthorID, officer, m.CreatedAt.Add(time.Minute)} }),
		"delete":         event(func(m MessageCreated) Event { return MessageDeleted{m.MessageID, m.ChannelID} }),
		"thread delete":  event(func(m MessageCreated) Event { return ChannelDeleted{m.ChannelID} }),
		"channel delete": event(func(m MessageCreated) Event { return ChannelDeleted{*m.ParentChannelID} }),
		"admin purge": func(ctx context.Context, capture CaptureService, m MessageCreated) error {
			_, err := capture.Store.PurgeAuthor(ctx, m.AuthorID, m.CreatedAt.Add(time.Minute))
			return err
		},
	}
	for name, removal := range removals {
		t.Run(name, func(t *testing.T) {
			capture := testCapture(t)
			ctx := context.Background()
			for round := range 300 {
				message := created(func(e *MessageCreated) {
					e.MessageID, e.AuthorID = db.MessageID(round+1), db.AuthorID(round+1)
				}, inThread(db.ChannelID(2*round+1), db.ChannelID(2*round+2)))
				capture.Policy.WatchedChannels = map[db.ChannelID]struct{}{*message.ParentChannelID: {}}
				var failures [2]error
				var both sync.WaitGroup
				both.Go(func() { _, failures[0] = capture.Handle(ctx, message) })
				both.Go(func() { failures[1] = removal(ctx, capture, message) })
				both.Wait()
				if err := errors.Join(failures[:]...); err != nil {
					t.Fatal(err)
				}
				if left := stored(t, capture.Store, message.MessageID); left != nil {
					t.Fatalf("round %d: the message is still stored", round)
				}
			}
		})
	}
}

// An edit that overtakes its message must not leave the old text stored:
// either the message is stored and then edited, or it is not stored at all.
func TestAMessageRacingItsEditNeverKeepsTheOldText(t *testing.T) {
	capture := testCapture(t)
	ctx := context.Background()
	for round := range 300 {
		message := created(func(e *MessageCreated) { e.MessageID = db.MessageID(round + 1) })
		edit := MessageEdited{message.MessageID, message.ChannelID, "edited", message.CreatedAt.Add(time.Minute)}

		var failures [2]error
		var both sync.WaitGroup
		both.Go(func() { _, failures[0] = capture.Handle(ctx, message) })
		both.Go(func() { _, failures[1] = capture.Handle(ctx, edit) })
		both.Wait()
		if err := errors.Join(failures[:]...); err != nil {
			t.Fatal(err)
		}
		if kept := stored(t, capture.Store, message.MessageID); kept != nil && kept.Content != "edited" {
			t.Fatalf("round %d: stored %q", round, kept.Content)
		}
	}
}

// A backfill long after the events: the week of removal memory has passed,
// and every message Discord still has is sent again, stamped with its
// author's join date as Discord gives it now. Whatever the history was,
// nothing a member removed may come back. spec/Capture.tla proves this for
// the protocol; here rapid tries it on the real service.
func TestBackfillAfterAnyHistoryBringsNothingRemovedBack(t *testing.T) {
	ctx := context.Background()
	rapid.Check(t, func(t *rapid.T) {
		if _, err := testPool.Exec(ctx, emptyEveryTable); err != nil {
			t.Fatal(err)
		}
		capture := CaptureService{Policy: testSettings.Policy, Store: NewMessageStore(testPool)}
		want := newReference(capture.Policy)
		onDiscord := map[db.MessageID]MessageCreated{}
		rejoined := map[db.AuthorID]time.Time{}

		for _, event := range rapid.SliceOfN(anyEvent(capture.Policy), 1, 40).Draw(t, "events") {
			if _, err := capture.Handle(ctx, event); err != nil {
				t.Fatal(err)
			}
			want.apply(event)
			switch e := event.(type) {
			case MessageCreated:
				if _, posted := onDiscord[e.MessageID]; !posted {
					onDiscord[e.MessageID] = e
				}
			case MessageDeleted:
				delete(onDiscord, e.MessageID)
			case ChannelDeleted:
				maps.DeleteFunc(onDiscord, func(id db.MessageID, _ MessageCreated) bool {
					return e.ChannelID == watchedChannel || e.ChannelID == threadOf(id)
				})
			case MemberLeft:
				// The hardest case: they are back, and verified, a minute later.
				if back := e.LeftAt.Add(time.Minute); back.After(rejoined[e.AuthorID]) {
					rejoined[e.AuthorID] = back
				}
			}
		}

		// Months pass, and some other member's removal makes the service forget old rows.
		capture.Store = laterStore(capture.Store, 90*24*time.Hour)
		if _, err := capture.Handle(ctx, MemberLeft{AuthorID: 1, LeftAt: postedAt}); err != nil {
			t.Fatal(err)
		}

		for _, id := range slices.Sorted(maps.Keys(onDiscord)) {
			message := onDiscord[id]
			message.Backfilled, message.AuthorVerified = true, true
			if back, left := rejoined[message.AuthorID]; left {
				message.AuthorJoinedAt = &back
			}
			for range rapid.IntRange(1, 2).Draw(t, "deliveries") {
				if _, err := capture.Handle(ctx, message); err != nil {
					t.Fatal(err)
				}
			}
		}

		messages, optedOut := databaseContents(ctx, t, capture.Store)
		for id, message := range messages {
			if _, out := optedOut[message.Author]; out {
				t.Fatalf("message %d is stored although member %d has opted out", id, message.Author)
			}
			if _, isBlocked := want.blocked[message.Author]; isBlocked {
				t.Fatalf("message %d is stored although member %d is blocked", id, message.Author)
			}
			if purged, ever := want.purged[message.Author]; ever && !message.CreatedAt.After(purged) {
				t.Fatalf("message %d from %s is stored although member %d left or opted out at %s",
					id, message.CreatedAt, message.Author, purged)
			}
			if _, exists := onDiscord[id]; !exists {
				t.Fatalf("message %d is stored although it was deleted", id)
			}
		}
	})
}
