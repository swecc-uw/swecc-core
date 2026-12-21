package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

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
