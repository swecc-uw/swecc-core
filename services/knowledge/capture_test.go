package main

import (
	"testing"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

func TestEligibleMessageIsStoredWithItsContext(t *testing.T) {
	capture := testCapture(t)
	expect[Outcome](t, "outcome", handle(t, capture, created()), Stored)

	row := stored(t, capture.Store, messageID)
	if row == nil {
		t.Fatal("not stored")
	}
	expect(t, "author", row.AuthorID, author)
	expect(t, "channel", row.ChannelID, watchedChannel)
	expect(t, "reply to", *row.ReplyToID, 1295549998877)
	expect(t, "content", row.Content, "got my invite 9 days after")
	expect(t, "created at", row.CreatedAt.Equal(postedAt), true)
	expect(t, "edited at", row.EditedAt, nil)
}

func TestIneligibleMessageIsSkippedAndNotStored(t *testing.T) {
	capture := testCapture(t)
	outcome := handle(t, capture, created(func(e *MessageCreated) { e.ChannelID = 5 }))
	expect[Outcome](t, "outcome", outcome, Skipped{ChannelNotWatched})
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
}

func TestPrivateThreadMessageIsNotStoredButItsRemovalsStillApply(t *testing.T) {
	capture := testCapture(t)
	inPrivateThread := created(func(e *MessageCreated) {
		e.ChannelID, e.ParentChannelID, e.InPrivateThread = 99001, new(watchedChannel), true
	})
	expect[Outcome](t, "outcome", handle(t, capture, inPrivateThread), Skipped{PrivateThread})
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
	expect[Outcome](t, "edit", handle(t, capture, edited("9 days", 5)), EditIgnored)
	expect[Outcome](t, "delete", handle(t, capture, deleted()), DeleteIgnored)
}

func TestRedeliveredMessageDoesNotUndoALaterEdit(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, created())
	handle(t, capture, edited("9 days", 5))
	expect[Outcome](t, "outcome", handle(t, capture, created()), AlreadyStored)
	expect(t, "content", stored(t, capture.Store, messageID).Content, "9 days")
}

func TestOnlyANewerEditReplacesTheContent(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, created())
	expect[Outcome](t, "newer edit", handle(t, capture, edited("second edit", 10)), Edited)
	expect[Outcome](t, "older edit", handle(t, capture, edited("first edit", 5)), EditIgnored)

	row := stored(t, capture.Store, messageID)
	expect(t, "content", row.Content, "second edit")
	expect(t, "edited at", row.EditedAt.Equal(edited("", 10).EditedAt), true)
}

func TestEditOrDeleteOfAMessageNeverStoredChangesNothing(t *testing.T) {
	capture := testCapture(t)
	expect[Outcome](t, "edit", handle(t, capture, edited("9 days", 5)), EditIgnored)
	expect[Outcome](t, "delete", handle(t, capture, deleted()), DeleteIgnored)
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
}

func TestDeleteRemovesTheStoredMessage(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, created())
	expect[Outcome](t, "outcome", handle(t, capture, deleted()), Deleted)
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
}

const (
	otherMessage db.MessageID = 2
	laterMessage db.MessageID = 3
)

// stockedCapture holds one message from each of two authors.
func stockedCapture(t *testing.T) CaptureService {
	capture := testCapture(t)
	handle(t, capture, created())
	handle(t, capture, created(func(e *MessageCreated) { e.MessageID, e.AuthorID = otherMessage, otherAuthor }))
	return capture
}

// later is a second message from the same author, posted two days on.
func later(e *MessageCreated) {
	e.MessageID, e.CreatedAt = laterMessage, hoursAfterPosting(48)
}

func TestOptOutRemovesOnlyThatMembersMessages(t *testing.T) {
	capture := stockedCapture(t)
	outcome := handle(t, capture, MemberOptedOut{author, hoursAfterPosting(1)})
	expect[Outcome](t, "outcome", outcome, Purged{PurgedOptedOut, 1})
	expect(t, "their message", stored(t, capture.Store, messageID), nil)
	expect(t, "other message kept", stored(t, capture.Store, otherMessage) != nil, true)
}

func TestMessagesFromAnOptedOutMemberAreNotStored(t *testing.T) {
	capture := stockedCapture(t)
	handle(t, capture, MemberOptedOut{author, hoursAfterPosting(1)})
	expect[Outcome](t, "outcome", handle(t, capture, created(later)), Skipped{AuthorOptedOut})
	expect(t, "stored", stored(t, capture.Store, laterMessage), nil)
}

func TestRepeatedOptOutKeepsTheFirstTime(t *testing.T) {
	capture := stockedCapture(t)
	handle(t, capture, MemberOptedOut{author, hoursAfterPosting(1)})
	outcome := handle(t, capture, MemberOptedOut{author, hoursAfterPosting(30)})
	expect[Outcome](t, "outcome", outcome, Purged{PurgedOptedOut, 0})

	optOuts, err := capture.Store.OptOuts(t.Context())
	if err != nil || len(optOuts) != 1 {
		t.Fatalf("opt-outs: %v, %v", optOuts, err)
	}
	expect(t, "author", optOuts[0].AuthorID, author)
	expect(t, "time", optOuts[0].OptedOutAt.Equal(hoursAfterPosting(1)), true)
}

func TestOptInIsRefusedUntilTheWaitHasPassed(t *testing.T) {
	capture := stockedCapture(t)
	handle(t, capture, MemberOptedOut{author, hoursAfterPosting(1)})
	outcome := handle(t, capture, MemberOptedIn{author, hoursAfterPosting(24.9)})
	expect[Outcome](t, "outcome", outcome, OptInTooSoon)

	optedOut, err := capture.Store.IsOptedOut(t.Context(), author)
	expect(t, "still opted out", optedOut && err == nil, true)
}

func TestOptInAfterTheWaitResumesCaptureWithoutRestoringMessages(t *testing.T) {
	capture := stockedCapture(t)
	handle(t, capture, MemberOptedOut{author, hoursAfterPosting(1)})
	outcome := handle(t, capture, MemberOptedIn{author, hoursAfterPosting(25)})
	expect[Outcome](t, "outcome", outcome, OptInApplied)
	expect(t, "old message", stored(t, capture.Store, messageID), nil)
	expect[Outcome](t, "new message", handle(t, capture, created(later)), Stored)
}

func TestOptInFromAMemberWhoNeverOptedOutChangesNothing(t *testing.T) {
	capture := stockedCapture(t)
	outcome := handle(t, capture, MemberOptedIn{author, hoursAfterPosting(25)})
	expect[Outcome](t, "outcome", outcome, OptInIgnored)
	expect(t, "message kept", stored(t, capture.Store, messageID) != nil, true)

	optOuts, err := capture.Store.OptOuts(t.Context())
	expect(t, "opt-outs", len(optOuts) == 0 && err == nil, true)
}

func TestLeavingTheServerRemovesMessagesWithoutOptingOut(t *testing.T) {
	capture := stockedCapture(t)
	expect[Outcome](t, "outcome", handle(t, capture, MemberLeft{author, hoursAfterPosting(1)}), Purged{PurgedLeftServer, 1})
	expect(t, "their message", stored(t, capture.Store, messageID), nil)
	expect(t, "other message kept", stored(t, capture.Store, otherMessage) != nil, true)

	optedOut, err := capture.Store.IsOptedOut(t.Context(), author)
	expect(t, "opted out", optedOut || err != nil, false)
}

// The next three cover events that reach the service out of order, which a
// second consumer or a redelivery can cause. A removal must still win.

func TestAMessageThatArrivesAfterItsOwnDeleteIsNotStored(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, deleted())
	expect[Outcome](t, "outcome", handle(t, capture, created()), Skipped{RemovedBeforeArrival})
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
}

func TestAMessageThatArrivesAfterItsOwnEditIsNotStored(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, edited("9 days", 5))
	expect[Outcome](t, "outcome", handle(t, capture, created()), Skipped{RemovedBeforeArrival})
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
}

func TestAMessageThatArrivesAfterItsAuthorLeftIsNotStored(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, MemberLeft{author, hoursAfterPosting(1)})
	expect[Outcome](t, "posted before leaving", handle(t, capture, created()), Skipped{PostedBeforePurge})

	afterRejoining := func(e *MessageCreated) { e.CreatedAt = hoursAfterPosting(2) }
	expect[Outcome](t, "posted after rejoining", handle(t, capture, created(afterRejoining)), Stored)
}

func TestAMessageThatArrivesAfterAnAdminPurgeIsNotStored(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, created())
	if _, err := capture.Store.PurgeAuthor(t.Context(), author, hoursAfterPosting(1)); err != nil {
		t.Fatal(err)
	}
	waiting := func(e *MessageCreated) { e.MessageID = 2 }
	expect[Outcome](t, "waiting in the queue", handle(t, capture, created(waiting)), Skipped{PostedBeforePurge})
	expect[Outcome](t, "redelivered", handle(t, capture, created()), Skipped{PostedBeforePurge})

	postedLater := func(e *MessageCreated) { e.MessageID, e.CreatedAt = 3, hoursAfterPosting(2) }
	expect[Outcome](t, "posted after the purge", handle(t, capture, created(postedLater)), Stored)
	byOther := func(e *MessageCreated) { e.MessageID, e.AuthorID = 4, otherAuthor }
	expect[Outcome](t, "another author", handle(t, capture, created(byOther)), Stored)
}

func TestAMessageFromBeforeAnOptOutIsNotStoredAfterTheOptIn(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, MemberOptedOut{author, hoursAfterPosting(1)})
	handle(t, capture, MemberOptedIn{author, hoursAfterPosting(26)})
	expect[Outcome](t, "outcome", handle(t, capture, created()), Skipped{PostedBeforePurge})
}

func TestRemovalsAreForgottenAfterAWeek(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, deleted())
	handle(t, capture, MemberLeft{otherAuthor, hoursAfterPosting(1)})
	_, err := testPool.Exec(t.Context(), `
		UPDATE knowledge.withheld_message SET recorded_at = now() - interval '8 days';
		UPDATE knowledge.member_purge SET recorded_at = now() - interval '8 days'`)
	if err != nil {
		t.Fatal(err)
	}
	handle(t, capture, MessageDeleted{MessageID: 77, ChannelID: watchedChannel})
	handle(t, capture, MemberLeft{4499, hoursAfterPosting(1)})

	var deletes, purges int
	row := testPool.QueryRow(t.Context(), `
		SELECT (SELECT count(*) FROM knowledge.withheld_message), (SELECT count(*) FROM knowledge.member_purge)`)
	if err := row.Scan(&deletes, &purges); err != nil {
		t.Fatal(err)
	}
	expect(t, "deletes remembered", deletes, 1)
	expect(t, "purges remembered", purges, 1)
}
