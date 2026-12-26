package main

import (
	"strings"
	"testing"
)

const (
	botMessage = `{"discord_id": 4410, "channel_id": 88421, "content": "got my invite 9 days after",
		"event_type": "message", "message_id": 1295550012345, "created_at": "2026-10-14T21:07:44+00:00",
		"parent_channel_id": null, "in_private_thread": false, "reply_to_id": null,
		"author_is_bot": false, "author_verified": true,
		"author_joined_at": "2025-09-01T00:00:00+00:00"}`
	botEdit = `{"message_id": 1295550012345, "channel_id": 88421, "content": "9 days",
		"edited_at": "2026-10-14T22:00:00+00:00", "event_type": "message_edit"}`
	botDelete  = `{"message_id": 1295550012345, "channel_id": 88421, "event_type": "message_delete"}`
	botOptOut  = `{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_opt_out"}`
	botOptIn   = `{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_opt_in"}`
	botLeave   = `{"discord_id": 4410, "left_at": "2026-10-14T22:07:44+00:00", "event_type": "member_leave"}`
	botBlock   = `{"discord_id": 4410, "officer_id": 9001, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_block"}`
	botUnblock = `{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_unblock"}`
	// What the bot's backfill sends: a message read from history, then the page's checkpoint.
	botBackfillMessage = `{"discord_id": 4410, "channel_id": 88421, "content": "got my invite 9 days after",
		"event_type": "message_backfill", "message_id": 1295550012345, "created_at": "2026-10-14T21:07:44+00:00",
		"parent_channel_id": null, "in_private_thread": false, "reply_to_id": null,
		"author_is_bot": false, "author_verified": true,
		"author_joined_at": "2025-09-01T00:00:00+00:00"}`
	botCheckpoint = `{"channel_id": 88421, "parent_channel_id": null, "start_message_id": 0,
		"last_message_id": 1295550012345, "event_type": "knowledge_backfill_checkpoint"}`
)

func TestBotPayloadsBecomeEvents(t *testing.T) {
	payloads := map[string]Event{
		botMessage: MessageCreated{},
		botEdit:    MessageEdited{},
		botDelete:  MessageDeleted{},
		botOptOut:  MemberOptedOut{},
		botOptIn:   MemberOptedIn{},
		botLeave:   MemberLeft{},
		botBlock:   MemberBlocked{},
		botUnblock: MemberUnblocked{},

		botBackfillMessage: MessageCreated{Backfilled: true},
		botCheckpoint:      BackfillCheckpoint{},
	}
	for body, want := range payloads {
		event, err := ParseEvent([]byte(body))
		if err != nil || event.Type() != want.Type() {
			t.Errorf("%s: got %v, %v", want.Type(), event, err)
		}
	}
}

func TestMessagePayloadKeepsItsIDsAndZone(t *testing.T) {
	event, err := ParseEvent([]byte(botMessage))
	if err != nil {
		t.Fatal(err)
	}
	message := event.(MessageCreated)
	expect(t, "message id", message.MessageID, messageID)
	expect(t, "author id", message.AuthorID, author)
	expect(t, "created at", message.CreatedAt.Equal(postedAt), true)
	expect(t, "subject", message.Subject(), "message 1295550012345")

	optOut, _ := ParseEvent([]byte(botOptOut))
	expect(t, "member subject", optOut.Subject(), "member 4410")
}

func TestPayloadsTheServiceCannotTrustAreRejected(t *testing.T) {
	payloads := map[string]string{
		"message from a bot that predates the new fields": `{"discord_id": 4410, "channel_id": 88421, "content": "hi", "event_type": "message"}`,
		"message silent on whether its thread is private": strings.Replace(botMessage, `"in_private_thread": false, `, "", 1),
		"unrelated event type":                            strings.Replace(botMessage, `"message"`, `"reaction_add"`, 1),
		"timestamp without a zone":                        strings.Replace(botMessage, "21:07:44+00:00", "21:07:44", 1),
		"opt-out that names no member":                    `{"event_type": "knowledge_opt_out"}`,
		"block that names no officer":                     strings.Replace(botBlock, `"officer_id": 9001, `, "", 1),
		"not an object":                                   `[1, 2]`,
		"checkpoint that covers nothing":                  strings.Replace(botCheckpoint, `"start_message_id": 0`, `"start_message_id": 1295550012345`, 1),
		"checkpoint without a range":                      `{"channel_id": 88421, "parent_channel_id": null, "event_type": "knowledge_backfill_checkpoint"}`,
	}
	for name, body := range payloads {
		if event, err := ParseEvent([]byte(body)); err == nil {
			t.Errorf("%s: accepted as %+v", name, event)
		}
	}
}

func TestRejectionNamesFieldsAndNotContent(t *testing.T) {
	_, err := ParseEvent([]byte(`{"event_type": "message_edit", "content": "a secret", "message_id": "x"}`))
	if err == nil {
		t.Fatal("accepted")
	}
	problems := err.Error()
	for _, field := range []string{"message_id: wrong type", "channel_id: missing", "edited_at: missing"} {
		if !strings.Contains(problems, field) {
			t.Errorf("%q is not reported in %q", field, problems)
		}
	}
	if strings.Contains(problems, "a secret") {
		t.Errorf("content leaked into %q", problems)
	}
}
