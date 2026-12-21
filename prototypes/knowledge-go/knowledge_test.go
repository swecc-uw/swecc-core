package main

import (
	"strings"
	"testing"
	"time"
)

const botMessage = `{"discord_id": 4410, "channel_id": 88421, "content": "got my invite 9 days after",
	"event_type": "message", "message_id": 1295550012345, "created_at": "2026-10-14T21:07:44+00:00",
	"parent_channel_id": null, "reply_to_id": null, "author_is_bot": false, "author_verified": true,
	"author_joined_at": "2025-09-01T00:00:00+00:00"}`

func TestBotPayloadsBecomeEvents(t *testing.T) {
	payloads := map[string]Event{
		botMessage: MessageCreated{},
		`{"message_id": 1, "channel_id": 2, "content": "9 days", "edited_at": "2026-10-14T22:00:00+00:00", "event_type": "message_edit"}`: MessageEdited{},
		`{"message_id": 1, "channel_id": 2, "event_type": "message_delete"}`:                                                              MessageDeleted{},
		`{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_opt_out"}`:                            MemberOptedOut{},
		`{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_opt_in"}`:                             MemberOptedIn{},
		`{"discord_id": 4410, "event_type": "member_leave"}`:                                                                              MemberLeft{},
	}
	for body, want := range payloads {
		event, err := ParseEvent([]byte(body))
		if err != nil || event.Type() != want.Type() {
			t.Errorf("%s: got %v, %v", want.Type(), event, err)
		}
	}
	created, _ := ParseEvent([]byte(botMessage))
	if message := created.(MessageCreated); message.MessageID != 1295550012345 || message.AuthorID != 4410 {
		t.Errorf("ids were not read: %+v", message)
	}
}

func TestPayloadsTheServiceCannotTrustAreRejected(t *testing.T) {
	payloads := map[string]string{
		"message from a bot that predates the new fields": `{"discord_id": 4410, "channel_id": 88421, "content": "hi", "event_type": "message"}`,
		"unrelated event type":                            strings.Replace(botMessage, `"message"`, `"reaction_add"`, 1),
		"timestamp without a zone":                        strings.Replace(botMessage, "21:07:44+00:00", "21:07:44", 1),
		"opt-out that names no member":                    `{"event_type": "knowledge_opt_out"}`,
		"not an object":                                   `[1, 2]`,
	}
	for name, body := range payloads {
		if event, err := ParseEvent([]byte(body)); err == nil {
			t.Errorf("%s: accepted as %+v", name, event)
		}
	}
}

func TestPolicyJudgesInOrder(t *testing.T) {
	posted := time.Date(2026, 10, 14, 21, 7, 44, 0, time.UTC)
	joined := posted.Add(-400 * 24 * time.Hour)
	recent := posted.Add(-2 * 24 * time.Hour)
	thread := int64(88421)
	policy := CapturePolicy{
		WatchedChannels:   map[int64]struct{}{88421: {}},
		MinimumMembership: 7 * 24 * time.Hour,
	}
	eligible := MessageCreated{
		ChannelID: 88421, AuthorVerified: true, AuthorJoinedAt: &joined, Content: "hello", CreatedAt: posted,
	}
	change := func(edit func(*MessageCreated)) MessageCreated {
		event := eligible
		edit(&event)
		return event
	}
	cases := map[Verdict]MessageCreated{
		Eligible:          eligible,
		ChannelNotWatched: change(func(e *MessageCreated) { e.ChannelID = 5 }),
		AuthorIsBot:       change(func(e *MessageCreated) { e.AuthorIsBot = true }),
		AuthorNotVerified: change(func(e *MessageCreated) { e.AuthorVerified = false }),
		AuthorTooNew:      change(func(e *MessageCreated) { e.AuthorJoinedAt = &recent }),
		EmptyContent:      change(func(e *MessageCreated) { e.Content = "  \n" }),
	}
	for want, event := range cases {
		if got := policy.Judge(event); got != want {
			t.Errorf("want %s, got %s", want, got)
		}
	}
	inThread := change(func(e *MessageCreated) { e.ChannelID, e.ParentChannelID = 5, &thread })
	if got := policy.Judge(inThread); got != Eligible {
		t.Errorf("thread under a watched channel: got %s", got)
	}
	unknownJoin := change(func(e *MessageCreated) { e.AuthorJoinedAt = nil })
	if got := policy.Judge(unknownJoin); got != AuthorTooNew {
		t.Errorf("unknown join date: got %s", got)
	}
}
