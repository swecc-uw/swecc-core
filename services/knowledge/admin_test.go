package main

import (
	"strings"
	"testing"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

const thread db.ChannelID = 99001

// stockedStore holds two messages by one author in the watched channel and a
// long two-line message by another author in a thread under it.
func stockedStore(t *testing.T) MessageStore {
	store := emptyStore(t)
	messages := []MessageCreated{
		created(),
		created(func(e *MessageCreated) {
			e.MessageID, e.AuthorID = 2, otherAuthor
			e.ChannelID, e.ParentChannelID = thread, new(watchedChannel)
			e.Content = "first line\nsecond line " + strings.Repeat("x", 80)
			e.CreatedAt = postedAt.Add(time.Hour)
		}),
		created(func(e *MessageCreated) { e.MessageID, e.CreatedAt = 3, postedAt.Add(2*time.Hour) }),
	}
	for _, message := range messages {
		if _, err := store.Insert(t.Context(), message); err != nil {
			t.Fatal(err)
		}
	}
	return store
}

func admin(t *testing.T, store MessageStore, arguments ...string) string {
	t.Helper()
	output, err := RunAdmin(t.Context(), store, arguments)
	if err != nil {
		t.Fatal(err)
	}
	return output
}

func fields(line string) string { return strings.Join(strings.Fields(line), " ") }

func TestStatsCountThreadMessagesUnderTheirWatchedChannel(t *testing.T) {
	lines := strings.Split(admin(t, stockedStore(t), "stats"), "\n")
	expect(t, "channel row", fields(lines[1]), "88421 3 2 2026-10-14 23:07")
	expect(t, "total row", fields(lines[2]), "total 3")
}

func TestListShowsNewestFirstFilteredAndOnOneLine(t *testing.T) {
	store := stockedStore(t)
	everything := strings.Split(admin(t, store, "list"), "\n")[1:]
	var ids []string
	for _, line := range everything {
		ids = append(ids, strings.Fields(line)[2])
	}
	expect(t, "order", strings.Join(ids, " "), "3 2 1295550012345")

	byAuthor := strings.Split(admin(t, store, "list", "--author", "4401"), "\n")[1:]
	expect(t, "rows by author", len(byAuthor), 1)
	expect(t, "cut short", strings.HasSuffix(byAuthor[0], "…"), true)
	expect(t, "one line", strings.Contains(byAuthor[0], "first line second line"), true)

	inThread := admin(t, store, "list", "--channel", "99001", "--limit", "5")
	expect(t, "rows in thread", len(strings.Split(inThread, "\n")), 2)
	underParent := admin(t, store, "list", "--limit", "2", "--channel", "88421")
	expect(t, "rows under the watched channel, limited", len(strings.Split(underParent, "\n")), 3)
}

func TestShowPrintsTheWholeMessageOrSaysItIsNotStored(t *testing.T) {
	store := stockedStore(t)
	shown := admin(t, store, "show", "2")
	expect(t, "parent channel", strings.Contains(shown, "parent channel  88421"), true)
	expect(t, "full text", strings.HasSuffix(shown, "first line\nsecond line "+strings.Repeat("x", 80)), true)
	expect(t, "missing", admin(t, store, "show", "404"), "not stored")
}

func TestDeleteRemovesOneMessage(t *testing.T) {
	store := stockedStore(t)
	expect(t, "first", admin(t, store, "delete", "3"), "deleted 1 message")
	expect(t, "second", admin(t, store, "delete", "3"), "not stored")
	expect(t, "others kept", stored(t, store, messageID) != nil, true)
}

func TestPurgeAuthorNeedsConfirmationAndSparesOtherAuthors(t *testing.T) {
	store := stockedStore(t)
	unconfirmed := admin(t, store, "purge-author", "4410")
	expect(t, "unconfirmed", strings.HasPrefix(unconfirmed, "nothing removed"), true)
	expect(t, "still stored", stored(t, store, messageID) != nil, true)

	expect(t, "confirmed", admin(t, store, "purge-author", "4410", "--yes"), "deleted 2 messages")
	expect(t, "other author kept", stored(t, store, 2) != nil, true)

	capture := CaptureService{Policy: testSettings.Policy, Store: store}
	expect[Outcome](t, "redelivered after the purge", handle(t, capture, created()), Skipped{PostedBeforePurge})
}

func TestOptOutsListsMembersAndWhenTheyOptedOut(t *testing.T) {
	store := stockedStore(t)
	if _, err := store.OptOut(t.Context(), otherAuthor, postedAt.Add(3*time.Hour)); err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(admin(t, store, "opt-outs"), "\n")
	expect(t, "row", fields(lines[1]), "2026-10-15 00:07 4401")
}

func TestEmptyStoreSaysSo(t *testing.T) {
	store := emptyStore(t)
	expect(t, "stats", admin(t, store, "stats"), "no messages stored")
	expect(t, "list", admin(t, store, "list"), "no messages stored")
	expect(t, "opt-outs", admin(t, store, "opt-outs"), "no members have opted out")
}

func TestUnknownCommandsAndBadArgumentsAreRefused(t *testing.T) {
	store := emptyStore(t)
	for _, arguments := range [][]string{{}, {"drop-everything"}, {"show"}, {"show", "abc"}, {"list", "--limit", "many"}} {
		if output, err := RunAdmin(t.Context(), store, arguments); err == nil {
			t.Errorf("%v: accepted with %q", arguments, output)
		}
	}
}
