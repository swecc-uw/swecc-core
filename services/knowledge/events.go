package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// Event is one message the bot published to swecc-bot-exchange.
type Event interface {
	Type() string
	Subject() string
}

type MessageCreated struct {
	MessageID       db.MessageID
	ChannelID       db.ChannelID
	ParentChannelID *db.ChannelID
	InPrivateThread bool
	ReplyToID       *db.MessageID
	AuthorID        db.AuthorID
	AuthorIsBot     bool
	AuthorVerified  bool
	AuthorJoinedAt  *time.Time
	Content         string
	CreatedAt       time.Time
}

type MessageEdited struct {
	MessageID db.MessageID
	ChannelID db.ChannelID
	Content   string
	EditedAt  time.Time
}

type MessageDeleted struct {
	MessageID db.MessageID
	ChannelID db.ChannelID
}

type MemberOptedOut struct {
	AuthorID    db.AuthorID
	RequestedAt time.Time
}

type MemberOptedIn struct {
	AuthorID    db.AuthorID
	RequestedAt time.Time
}

type MemberLeft struct {
	AuthorID db.AuthorID
	LeftAt   time.Time
}

func (MessageCreated) Type() string { return "message" }
func (MessageEdited) Type() string  { return "message_edit" }
func (MessageDeleted) Type() string { return "message_delete" }
func (MemberOptedOut) Type() string { return "knowledge_opt_out" }
func (MemberOptedIn) Type() string  { return "knowledge_opt_in" }
func (MemberLeft) Type() string     { return "member_leave" }

func (e MessageCreated) Subject() string { return fmt.Sprintf("message %d", e.MessageID) }
func (e MessageEdited) Subject() string  { return fmt.Sprintf("message %d", e.MessageID) }
func (e MessageDeleted) Subject() string { return fmt.Sprintf("message %d", e.MessageID) }
func (e MemberOptedOut) Subject() string { return fmt.Sprintf("member %d", e.AuthorID) }
func (e MemberOptedIn) Subject() string  { return fmt.Sprintf("member %d", e.AuthorID) }
func (e MemberLeft) Subject() string     { return fmt.Sprintf("member %d", e.AuthorID) }

// payload reads fields out of a JSON object and remembers every problem, so a
// rejected event is logged with all of its faults and none of its content.
type payload struct {
	fields   map[string]json.RawMessage
	problems []error
}

func required[T any](p *payload, key string) T {
	var value T
	raw, present := p.fields[key]
	switch {
	case !present:
		p.problems = append(p.problems, fmt.Errorf("%s: missing", key))
	case string(raw) == "null":
		p.problems = append(p.problems, fmt.Errorf("%s: must not be null", key))
	case json.Unmarshal(raw, &value) != nil:
		p.problems = append(p.problems, fmt.Errorf("%s: wrong type", key))
	}
	return value
}

// nullable still requires the key: a bot too old to send it is not trusted.
func nullable[T any](p *payload, key string) *T {
	if raw, present := p.fields[key]; present && string(raw) == "null" {
		return nil
	}
	value := required[T](p, key)
	return &value
}

// ParseEvent accepts only the event types this service handles. Timestamps
// must carry a zone, which RFC 3339 parsing of time.Time already enforces.
func ParseEvent(body []byte) (Event, error) {
	p := &payload{}
	if err := json.Unmarshal(body, &p.fields); err != nil || p.fields == nil {
		return nil, errors.New("body is not a JSON object")
	}
	var event Event
	switch eventType := required[string](p, "event_type"); eventType {
	case "message":
		event = MessageCreated{
			MessageID:       required[db.MessageID](p, "message_id"),
			ChannelID:       required[db.ChannelID](p, "channel_id"),
			ParentChannelID: nullable[db.ChannelID](p, "parent_channel_id"),
			InPrivateThread: required[bool](p, "in_private_thread"),
			ReplyToID:       nullable[db.MessageID](p, "reply_to_id"),
			AuthorID:        required[db.AuthorID](p, "discord_id"),
			AuthorIsBot:     required[bool](p, "author_is_bot"),
			AuthorVerified:  required[bool](p, "author_verified"),
			AuthorJoinedAt:  nullable[time.Time](p, "author_joined_at"),
			Content:         required[string](p, "content"),
			CreatedAt:       required[time.Time](p, "created_at"),
		}
	case "message_edit":
		event = MessageEdited{
			MessageID: required[db.MessageID](p, "message_id"),
			ChannelID: required[db.ChannelID](p, "channel_id"),
			Content:   required[string](p, "content"),
			EditedAt:  required[time.Time](p, "edited_at"),
		}
	case "message_delete":
		event = MessageDeleted{
			MessageID: required[db.MessageID](p, "message_id"),
			ChannelID: required[db.ChannelID](p, "channel_id"),
		}
	case "channel_delete":
		event = ChannelDeleted{ChannelID: required[db.ChannelID](p, "channel_id")}
	case "knowledge_opt_out":
		event = MemberOptedOut{
			AuthorID:    required[db.AuthorID](p, "discord_id"),
			RequestedAt: required[time.Time](p, "requested_at"),
		}
	case "knowledge_opt_in":
		event = MemberOptedIn{
			AuthorID:    required[db.AuthorID](p, "discord_id"),
			RequestedAt: required[time.Time](p, "requested_at"),
		}
	case "member_leave":
		event = MemberLeft{
			AuthorID: required[db.AuthorID](p, "discord_id"),
			LeftAt:   required[time.Time](p, "left_at"),
		}
	default:
		if len(p.problems) == 0 {
			p.problems = append(p.problems, errors.New("event_type: not handled here"))
		}
	}
	if len(p.problems) > 0 {
		return nil, errors.Join(p.problems...)
	}
	return event, nil
}
