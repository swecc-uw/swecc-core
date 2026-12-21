package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

func backfilled(changes ...func(*MessageCreated)) MessageCreated {
	return created(append([]func(*MessageCreated){func(e *MessageCreated) { e.Backfilled = true }}, changes...)...)
}

func checkpoint(channel db.ChannelID, parent *db.ChannelID, start, last db.MessageID) BackfillCheckpoint {
	return BackfillCheckpoint{ChannelID: channel, ParentChannelID: parent, StartMessageID: start, LastMessageID: last}
}

func backfillStatus(t *testing.T, capture CaptureService, query string) (int, BackfillStatus) {
	t.Helper()
	response := httptest.NewRecorder()
	backfillProgressHandler(capture.Policy, capture.Store).
		ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/backfill/progress?"+query, nil))
	var status BackfillStatus
	if response.Code == http.StatusOK {
		if err := json.Unmarshal(response.Body.Bytes(), &status); err != nil {
			t.Fatal(err)
		}
	}
	return response.Code, status
}

func TestBackfilledMessageIsStoredUnderTheSameRulesAsALiveOne(t *testing.T) {
	capture := testCapture(t)
	expect[Outcome](t, "eligible", handle(t, capture, backfilled()), Stored)
	expect[Outcome](t, "sent again by a second run", handle(t, capture, backfilled()), AlreadyStored)

	unverified := backfilled(func(e *MessageCreated) { e.MessageID, e.AuthorVerified = 2, false })
	expect[Outcome](t, "unverified author", handle(t, capture, unverified), Skipped{AuthorNotVerified})

	// History gives no join date for a member who has left.
	gone := backfilled(func(e *MessageCreated) { e.MessageID, e.AuthorJoinedAt = 3, nil })
	expect[Outcome](t, "author who left", handle(t, capture, gone), Skipped{AuthorTooNew})

	elsewhere := backfilled(func(e *MessageCreated) { e.MessageID, e.ChannelID = 4, 5 })
	expect[Outcome](t, "unwatched channel", handle(t, capture, elsewhere), Skipped{ChannelNotWatched})
}

func TestBackfillDoesNotStoreMessagesOfAnOptedOutMember(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, MemberOptedOut{AuthorID: author, RequestedAt: hoursAfterPosting(1)})

	expect[Outcome](t, "outcome", handle(t, capture, backfilled()), Skipped{AuthorOptedOut})
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
}

func TestCheckpointRecordsHowFarEachChannelAndThreadHasGot(t *testing.T) {
	capture := testCapture(t)
	parent := watchedChannel
	expect[Outcome](t, "channel", handle(t, capture, checkpoint(watchedChannel, nil, 0, 100)), Checkpointed)
	expect[Outcome](t, "next page", handle(t, capture, checkpoint(watchedChannel, nil, 0, 200)), Checkpointed)
	expect[Outcome](t, "thread", handle(t, capture, checkpoint(thread, &parent, 50, 150)), Checkpointed)
	handle(t, capture, backfilled())
	handle(t, capture, backfilled(func(e *MessageCreated) { e.MessageID, e.ChannelID, e.ParentChannelID = 9, thread, &parent }))

	code, status := backfillStatus(t, capture, "channel_id=88421")
	expect(t, "status code", code, http.StatusOK)
	expect(t, "watched", status.Watched, true)
	expect(t, "stored messages, threads included", status.StoredMessages, 2)
	if len(status.Channels) != 2 {
		t.Fatalf("channels: got %+v", status.Channels)
	}
	expect(t, "channel row", status.Channels[0].ChannelID, watchedChannel)
	expect(t, "channel start", status.Channels[0].StartMessageID, 0)
	expect(t, "channel last", status.Channels[0].LastMessageID, 200)
	expect(t, "thread row", status.Channels[1].ChannelID, thread)
	expect(t, "thread start", status.Channels[1].StartMessageID, 50)
	expect(t, "thread last", status.Channels[1].LastMessageID, 150)
}

func TestARestartedBackfillReplacesTheCheckpoint(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, checkpoint(watchedChannel, nil, 500, 900))
	handle(t, capture, checkpoint(watchedChannel, nil, 0, 100))

	_, status := backfillStatus(t, capture, "channel_id=88421")
	expect(t, "start", status.Channels[0].StartMessageID, 0)
	expect(t, "last", status.Channels[0].LastMessageID, 100)
}

func TestCheckpointForAnUnwatchedChannelIsNotSaved(t *testing.T) {
	capture := testCapture(t)
	expect[Outcome](t, "outcome", handle(t, capture, checkpoint(5, nil, 0, 100)), Skipped{ChannelNotWatched})

	code, status := backfillStatus(t, capture, "channel_id=5")
	expect(t, "status code", code, http.StatusOK)
	expect(t, "watched", status.Watched, false)
	expect(t, "rows", len(status.Channels), 0)
}

func TestProgressRequestWithoutAChannelIsRefused(t *testing.T) {
	capture := testCapture(t)
	for _, query := range []string{"", "channel_id=general"} {
		code, _ := backfillStatus(t, capture, query)
		expect(t, "status code for "+query, code, http.StatusBadRequest)
	}
}

// laterStore is the same database seen some time later.
func laterStore(store MessageStore, later time.Duration) MessageStore {
	store.now = func() time.Time { return time.Now().Add(later) }
	return store
}

// The service forgets most removals after a week, which is longer than any event
// waits in the queue. A backfill reads history at any time, so what it must
// not bring back has to be remembered for good. spec/Capture.tla finds each
// of these cases when the rule that covers it is taken out.
func TestBackfillLongAfterARemovalDoesNotBringTheMessagesBack(t *testing.T) {
	optOut := MemberOptedOut{AuthorID: author, RequestedAt: hoursAfterPosting(1)}
	optIn := MemberOptedIn{AuthorID: author, RequestedAt: hoursAfterPosting(30)}
	left := MemberLeft{AuthorID: author, LeftAt: hoursAfterPosting(1)}
	rejoined := hoursAfterPosting(2)
	// Some other member's removal, months later, is when old rows are forgotten.
	muchLater := MemberLeft{AuthorID: otherAuthor, LeftAt: hoursAfterPosting(24 * 90)}

	cases := []struct {
		name     string
		removal  []Event
		backfill MessageCreated
		want     Outcome
	}{
		{"opted out and back in", []Event{optOut, optIn}, backfilled(), Skipped{PostedBeforePurge}},
		{"still opted out", []Event{optOut}, backfilled(), Skipped{AuthorOptedOut}},
		{"left and rejoined", []Event{left},
			backfilled(func(e *MessageCreated) { e.AuthorJoinedAt = &rejoined }), Skipped{AuthorTooNew}},
		{"left for good", []Event{left},
			backfilled(func(e *MessageCreated) { e.AuthorVerified, e.AuthorJoinedAt = false, nil }), Skipped{AuthorNotVerified}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			capture := testCapture(t)
			expect[Outcome](t, "live message", handle(t, capture, created()), Stored)
			for _, event := range c.removal {
				handle(t, capture, event)
			}
			expect(t, "stored after the removal", stored(t, capture.Store, messageID), nil)

			capture.Store = laterStore(capture.Store, 90*24*time.Hour)
			handle(t, capture, muchLater)
			expect(t, "backfill", handle(t, capture, c.backfill), c.want)
			expect(t, "stored after the backfill", stored(t, capture.Store, messageID), nil)
		})
	}
}

// An admin's removal leaves the messages on Discord and the author a member,
// so only the service's own record keeps a later backfill from storing them.
func TestBackfillLongAfterAnAdminRemovalDoesNotBringTheMessagesBack(t *testing.T) {
	cases := []struct {
		name    string
		command []string
		want    Outcome
	}{
		{"purge-author", []string{"purge-author", "4410", "--yes"}, Skipped{PostedBeforePurge}},
		{"delete", []string{"delete", "1295550012345"}, Skipped{RemovedBeforeArrival}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			capture := testCapture(t)
			handle(t, capture, created())
			// A delete on Discord of the same message must not shorten the record.
			admin(t, capture.Store, c.command...)
			handle(t, capture, deleted())
			handle(t, capture, MemberLeft{AuthorID: author, LeftAt: hoursAfterPosting(-1)})

			capture.Store = laterStore(capture.Store, 90*24*time.Hour)
			handle(t, capture, MemberLeft{AuthorID: otherAuthor, LeftAt: hoursAfterPosting(24 * 90)})
			handle(t, capture, MessageDeleted{MessageID: 77, ChannelID: watchedChannel})
			expect(t, "backfill", handle(t, capture, backfilled()), c.want)
			expect(t, "stored after the backfill", stored(t, capture.Store, messageID), nil)
		})
	}
}

// What the member posts after opting back in is backfilled like anyone's.
func TestBackfillStoresWhatWasPostedAfterTheOptIn(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, MemberOptedOut{AuthorID: author, RequestedAt: hoursAfterPosting(1)})
	handle(t, capture, MemberOptedIn{AuthorID: author, RequestedAt: hoursAfterPosting(30)})
	capture.Store = laterStore(capture.Store, 90*24*time.Hour)

	later := backfilled(func(e *MessageCreated) { e.MessageID, e.CreatedAt = 2, hoursAfterPosting(31) })
	expect[Outcome](t, "posted after the opt-in", handle(t, capture, later), Stored)
	expect[Outcome](t, "posted before the opt-out", handle(t, capture, backfilled()), Skipped{PostedBeforePurge})
}
