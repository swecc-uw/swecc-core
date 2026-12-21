package main

import (
	"testing"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

const botChannelDelete = `{"channel_id": 88421, "event_type": "channel_delete"}`

func TestBotChannelDeleteBecomesAnEvent(t *testing.T) {
	event, err := ParseEvent([]byte(botChannelDelete))
	expect(t, "error", err, nil)
	expect[Event](t, "event", event, ChannelDeleted{watchedChannel})
}

// capturedConversation holds a message in the watched channel (messageID), one
// in a thread under it and one in a thread under another watched channel.
func capturedConversation(t *testing.T) CaptureService {
	const otherChannel, otherThread db.ChannelID = 88422, 99002
	capture := testCapture(t)
	capture.Policy.WatchedChannels = map[db.ChannelID]struct{}{watchedChannel: {}, otherChannel: {}}
	handle(t, capture, created())
	handle(t, capture, created(func(e *MessageCreated) { e.MessageID = otherMessage }, inThread(thread, watchedChannel)))
	handle(t, capture, created(later, inThread(otherThread, otherChannel)))
	return capture
}

func inThread(id, parent db.ChannelID) func(*MessageCreated) {
	return func(e *MessageCreated) { e.ChannelID, e.ParentChannelID = id, &parent }
}

func TestDeletingAThreadRemovesOnlyItsMessages(t *testing.T) {
	capture := capturedConversation(t)
	expect[Outcome](t, "outcome", handle(t, capture, ChannelDeleted{thread}), Purged{PurgedWithChannel, 1})
	expect(t, "in the thread", stored(t, capture.Store, otherMessage), nil)
	expect(t, "in its parent", stored(t, capture.Store, messageID) != nil, true)
	expect(t, "in another thread", stored(t, capture.Store, laterMessage) != nil, true)
}

func TestDeletingAChannelRemovesItsMessagesAndThoseInItsThreads(t *testing.T) {
	capture := capturedConversation(t)
	expect[Outcome](t, "outcome", handle(t, capture, ChannelDeleted{watchedChannel}), Purged{PurgedWithChannel, 2})
	expect(t, "in the channel", stored(t, capture.Store, messageID), nil)
	expect(t, "in its thread", stored(t, capture.Store, otherMessage), nil)
	expect(t, "elsewhere", stored(t, capture.Store, laterMessage) != nil, true)

	repeated := handle(t, capture, ChannelDeleted{watchedChannel})
	expect[Outcome](t, "repeated", repeated, Purged{PurgedWithChannel, 0})
}

func TestMessagesArrivingAfterTheirChannelWasDeletedAreNotStored(t *testing.T) {
	capture := testCapture(t)
	handle(t, capture, ChannelDeleted{thread})
	expect[Outcome](t, "in the deleted thread",
		handle(t, capture, created(inThread(thread, watchedChannel))), Skipped{InDeletedChannel})
	expect[Outcome](t, "in the parent, which still exists", handle(t, capture, created(later)), Stored)

	handle(t, capture, ChannelDeleted{watchedChannel})
	expect[Outcome](t, "in the deleted channel", handle(t, capture, created()), Skipped{InDeletedChannel})
	expect[Outcome](t, "in a thread under the deleted channel",
		handle(t, capture, created(inThread(99003, watchedChannel))), Skipped{InDeletedChannel})
	expect(t, "stored", stored(t, capture.Store, messageID), nil)
}

func TestChannelDeletedNeedsConfirmationAndRemovesThreadsToo(t *testing.T) {
	store := stockedStore(t)
	refused := admin(t, store, "channel-deleted", "88421")
	expect(t, "without --yes", refused, "nothing removed: pass --yes to confirm")
	expect(t, "with --yes", admin(t, store, "channel-deleted", "88421", "--yes"), "deleted 3 messages")
}
