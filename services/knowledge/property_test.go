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

// These tests hold the real service, on a real database, to the two
// properties that spec/Capture.tla proves for the protocol. rapid makes up
// event histories, delivers some events more than once as RabbitMQ does after
// a failure, and shrinks any history that breaks a property to a short one.

// reference is the service's rules written as plainly as possible: what the
// database should hold after the events so far, each applied exactly once.
type reference struct {
	policy   CapturePolicy
	messages map[db.MessageID]storedMessage
	optedOut map[db.AuthorID]time.Time
}

type storedMessage struct {
	Author   db.AuthorID
	Content  string
	EditedAt time.Time // zero when never edited
}

func (r *reference) apply(event Event) {
	switch e := event.(type) {
	case MessageCreated:
		_, optedOut := r.optedOut[e.AuthorID]
		_, present := r.messages[e.MessageID]
		if r.policy.Judge(e) == Eligible && !optedOut && !present {
			r.messages[e.MessageID] = storedMessage{Author: e.AuthorID, Content: e.Content}
		}
	case MessageEdited:
		if message, present := r.messages[e.MessageID]; present && message.EditedAt.Before(e.EditedAt) {
			r.messages[e.MessageID] = storedMessage{message.Author, e.Content, e.EditedAt}
		}
	case MessageDeleted:
		delete(r.messages, e.MessageID)
	case MemberOptedOut:
		if _, already := r.optedOut[e.AuthorID]; !already {
			r.optedOut[e.AuthorID] = e.RequestedAt
		}
		r.forget(e.AuthorID)
	case MemberOptedIn:
		if since, optedOut := r.optedOut[e.AuthorID]; optedOut && e.RequestedAt.Sub(since) >= r.policy.OptInWait {
			delete(r.optedOut, e.AuthorID)
		}
	case MemberLeft:
		r.forget(e.AuthorID)
	}
}

func (r *reference) forget(author db.AuthorID) {
	maps.DeleteFunc(r.messages, func(_ db.MessageID, m storedMessage) bool { return m.Author == author })
}

// A handful of members and messages, so that histories keep returning to the
// same rows. A message always belongs to the same member.
var (
	someAuthors  = []db.AuthorID{4401, 4410, 4422}
	someMessages = []db.MessageID{1, 2, 3, 4, 5, 6}
)

func authorOf(id db.MessageID) db.AuthorID {
	return someAuthors[int(id)%len(someAuthors)]
}

func anyEvent(policy CapturePolicy) *rapid.Generator[Event] {
	return rapid.Custom(func(t *rapid.T) Event {
		id := rapid.SampledFrom(someMessages).Draw(t, "message")
		member := rapid.SampledFrom(someAuthors).Draw(t, "member")
		// Minutes are coarse enough to repeat and to land on both sides of the opt-in wait.
		at := postedAt.Add(time.Duration(rapid.IntRange(0, int(3*policy.OptInWait/time.Minute)).Draw(t, "minutes")) * time.Minute)
		content := rapid.SampledFrom([]string{"first", "second", "third"}).Draw(t, "content")
		switch rapid.SampledFrom([]string{"message", "message", "edit", "delete", "opt_out", "opt_in", "leave"}).Draw(t, "type") {
		case "message":
			return created(func(e *MessageCreated) {
				e.MessageID, e.AuthorID, e.Content = id, authorOf(id), content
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
		}
		return MemberLeft{AuthorID: member}
	})
}

func TestTheDatabaseAlwaysMatchesEventsAppliedOnceInOrder(t *testing.T) {
	ctx := context.Background()
	rapid.Check(t, func(t *rapid.T) {
		if _, err := testPool.Exec(ctx, "TRUNCATE knowledge.message, knowledge.opt_out"); err != nil {
			t.Fatal(err)
		}
		capture := CaptureService{Policy: testSettings.Policy, Store: NewMessageStore(testPool)}
		want := &reference{capture.Policy, map[db.MessageID]storedMessage{}, map[db.AuthorID]time.Time{}}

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
			for id, message := range messages {
				if _, out := optedOut[message.Author]; out {
					t.Fatalf("message %d is stored although member %d has opted out", id, message.Author)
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
		message := storedMessage{Author: row.AuthorID, Content: row.Content}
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

// The reference model is itself checked against the cases the spec names, so
// that a mistake in it cannot hide the same mistake in the service.
func TestReferenceModelFollowsTheSpec(t *testing.T) {
	policy := testSettings.Policy
	message := created(func(e *MessageCreated) { e.MessageID, e.AuthorID = 3, authorOf(3) })
	optOut := MemberOptedOut{AuthorID: message.AuthorID, RequestedAt: postedAt}
	early := MemberOptedIn{AuthorID: message.AuthorID, RequestedAt: postedAt.Add(policy.OptInWait - time.Minute)}
	onTime := MemberOptedIn{AuthorID: message.AuthorID, RequestedAt: postedAt.Add(policy.OptInWait)}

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
		{"an opt-in after the wait is honoured", []Event{optOut, onTime, message}, []db.MessageID{3}, false},
		{"a delete removes", []Event{message, MessageDeleted{MessageID: 3}}, nil, false},
		{"leaving purges without opting out", []Event{message, MemberLeft{AuthorID: message.AuthorID}}, nil, false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			model := &reference{policy, map[db.MessageID]storedMessage{}, map[db.AuthorID]time.Time{}}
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

// With two copies of the service on the queue, a member's message and their
// opt-out can be applied at the same moment. Whichever wins, the message must
// not be left behind; spec/Capture.tla proves this for the protocol.
func TestAMessageRacingAnOptOutIsNeverLeftStored(t *testing.T) {
	capture := testCapture(t)
	ctx := context.Background()
	for round := range 300 {
		message := created(func(e *MessageCreated) {
			e.MessageID, e.AuthorID = db.MessageID(round+1), db.AuthorID(round+1)
		})
		optOut := MemberOptedOut{AuthorID: message.AuthorID, RequestedAt: postedAt}

		var failures [2]error
		var both sync.WaitGroup
		both.Go(func() { _, failures[0] = capture.Handle(ctx, message) })
		both.Go(func() { _, failures[1] = capture.Handle(ctx, optOut) })
		both.Wait()
		if err := errors.Join(failures[:]...); err != nil {
			t.Fatal(err)
		}
		if left := stored(t, capture.Store, message.MessageID); left != nil {
			t.Fatalf("round %d: the message was stored although its author opted out", round)
		}
	}
}
