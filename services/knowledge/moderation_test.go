package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

const officer db.AuthorID = 9001

func block(hours float64) MemberBlocked {
	return MemberBlocked{AuthorID: author, BlockedBy: officer, RequestedAt: hoursAfterPosting(hours)}
}

func unblock(hours float64) MemberUnblocked {
	return MemberUnblocked{AuthorID: author, RequestedAt: hoursAfterPosting(hours)}
}

func postedAfter(hours float64, id db.MessageID) MessageCreated {
	return created(func(e *MessageCreated) { e.MessageID, e.CreatedAt = id, hoursAfterPosting(hours) })
}

func TestABlockRemovesTheMembersMessagesAndRefusesNewOnes(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, created())
	handle(t, capture, created(func(e *MessageCreated) { e.MessageID, e.AuthorID = 2, otherAuthor }))

	expect(t, "outcome", handle(t, capture, block(1)).String(), "blocked, removed 1 messages")
	expect(t, "later message", handle(t, capture, postedAfter(2, 3)).String(), "skipped (author_blocked)")

	expect(t, "blocked member's message is gone", stored(t, capture.Store, messageID) == nil, true)
	expect(t, "other member's message is kept", stored(t, capture.Store, 2) != nil, true)
}

func TestABlockOutlastsLeavingTheServer(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, block(1))
	handle(t, capture, MemberLeft{AuthorID: author, LeftAt: hoursAfterPosting(2)})
	expect(t, "after rejoining", handle(t, capture, postedAfter(3, 3)).String(), "skipped (author_blocked)")
}

func TestABlockedMemberCannotLiftTheBlockByOptingIn(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, block(1))
	handle(t, capture, MemberOptedOut{AuthorID: author, RequestedAt: hoursAfterPosting(2)})
	expect(t, "opt-in", handle(t, capture, MemberOptedIn{AuthorID: author, RequestedAt: hoursAfterPosting(50)}).String(), "opted_in")
	expect(t, "message", handle(t, capture, postedAfter(51, 3)).String(), "skipped (author_blocked)")
}

func TestAnUnblockStoresOnlyWhatIsPostedAfterIt(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, created())
	handle(t, capture, block(1))
	expect(t, "unblock", handle(t, capture, unblock(5)).String(), "unblocked")
	expect(t, "second unblock", handle(t, capture, unblock(6)).String(), "unblock_ignored")

	// A backfill months later reads what they posted before and during the block.
	capture.Store = laterStore(capture.Store, 90*24*time.Hour)
	handle(t, capture, MemberLeft{AuthorID: 1, LeftAt: postedAt}) // makes the service forget old rows
	for _, message := range []MessageCreated{created(), postedAfter(3, 3)} {
		message.Backfilled = true
		handle(t, capture, message)
		expect(t, "old message stays out", stored(t, capture.Store, message.MessageID) == nil, true)
	}
	expect(t, "new message", handle(t, capture, postedAfter(7, 4)).String(), "stored")
}

func TestAnUnblockFromBeforeTheLatestBlockIsIgnored(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, block(1))
	handle(t, capture, block(3))
	expect(t, "outdated unblock", handle(t, capture, unblock(2)).String(), "unblock_ignored")

	handle(t, capture, block(2)) // delivered late: the newer block stands
	members, err := capture.Store.BlockedMembers(t.Context())
	if err != nil || len(members) != 1 {
		t.Fatal(members, err)
	}
	expect(t, "blocked at", members[0].BlockedAt.Equal(hoursAfterPosting(3)), true)
}

func getJSON(t *testing.T, handler http.Handler, path string, into any) int {
	t.Helper()
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest(http.MethodGet, path, nil))
	if response.Code == http.StatusOK {
		if err := json.Unmarshal(response.Body.Bytes(), into); err != nil {
			t.Fatal(err)
		}
	}
	return response.Code
}

func TestModerationStatusNamesAuthorsCountsAndBlocks(t *testing.T) {
	capture := testCapture(t)
	said(t, capture.Store, 1, author, "one")
	said(t, capture.Store, 2, author, "two")
	handle(t, capture, MemberBlocked{AuthorID: 4402, BlockedBy: officer, RequestedAt: postedAt})

	var status ModerationStatus
	code := getJSON(t, moderationHandler(capture.Store), "/moderation?message_id=1&message_id=77&author_id=4402", &status)
	expect(t, "code", code, http.StatusOK)
	if len(status.Messages) != 1 || len(status.Authors) != 2 {
		t.Fatalf("got %+v", status)
	}
	expect(t, "message", status.Messages[0], StoredMessageAuthor{1, watchedChannel, author})
	expect(t, "asked about", status.Authors[0], AuthorStatus{4402, 0, true})
	expect(t, "author", status.Authors[1], AuthorStatus{author, 2, false})
}

func TestModerationStatusRefusesWhatIsNotAnID(t *testing.T) {
	code := getJSON(t, moderationHandler(emptyStore(t)), "/moderation?message_id=x", nil)
	expect(t, "code", code, http.StatusBadRequest)
}

func TestBlockedMembersAreListedWithWhoBlockedThem(t *testing.T) {
	capture := testCapture(t)
	list := func() []BlockedMember {
		var body struct{ Members []BlockedMember }
		expect(t, "code", getJSON(t, blockedHandler(capture.Store), "/moderation/blocked", &body), http.StatusOK)
		return body.Members
	}
	expect(t, "nobody yet", len(list()), 0)

	handle(t, capture, block(1))
	members := list()
	expect(t, "members", len(members), 1)
	expect(t, "member", members[0].AuthorID, author)
	expect(t, "officer", members[0].BlockedBy, officer)
}

func TestOneMembersSpamCannotCrowdOthersOutOfAnAnswer(t *testing.T) {
	store := emptyStore(t)
	for id := db.MessageID(1); id <= 40; id++ {
		said(t, store, id, author, "Acme Acme Acme replies in 1 day")
	}
	said(t, store, 41, otherAuthor, "I waited a while on Acme, about 12 days")

	sources, err := store.FindSources(t.Context(), "How long does Acme take?", SearchScope{Readable: []db.ChannelID{watchedChannel}, Watched: []db.ChannelID{watchedChannel}}, defaultSearchLimits)
	if err != nil {
		t.Fatal(err)
	}
	counts := map[db.AuthorID]int{}
	for _, source := range sources {
		counts[source.AuthorID]++
	}
	expect(t, "spammer's messages", counts[author], defaultSearchLimits.MaxPerAuthor)
	expect(t, "other member's messages", counts[otherAuthor], 1)
}
