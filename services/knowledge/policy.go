package main

import (
	"strings"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

type Verdict string

const (
	Eligible             Verdict = "eligible"
	ChannelNotWatched    Verdict = "channel_not_watched"
	PrivateThread        Verdict = "private_thread"
	AuthorIsBot          Verdict = "author_is_bot"
	AuthorNotVerified    Verdict = "author_not_verified"
	AuthorTooNew         Verdict = "author_too_new"
	EmptyContent         Verdict = "empty_content"
	AuthorOptedOut       Verdict = "author_opted_out"
	PostedBeforePurge    Verdict = "posted_before_author_left_or_opted_out"
	RemovedBeforeArrival Verdict = "deleted_or_edited_before_arrival"
)

type CapturePolicy struct {
	WatchedChannels   map[db.ChannelID]struct{}
	MinimumMembership time.Duration
	OptInWait         time.Duration
}

// Judge decides from the event alone. The last three verdicts come
// afterwards, from what the database remembers.
func (p CapturePolicy) Judge(event MessageCreated) Verdict {
	switch {
	case !p.Watches(event.ChannelID, event.ParentChannelID):
		return ChannelNotWatched
	case event.AuthorIsBot:
		return AuthorIsBot
	case !event.AuthorVerified:
		return AuthorNotVerified
	case !p.memberLongEnough(event):
		return AuthorTooNew
	case event.InPrivateThread:
		// A private thread was written for the few people in it.
		return PrivateThread
	case strings.TrimSpace(event.Content) == "":
		return EmptyContent
	}
	return Eligible
}

// Watches reports whether a channel is watched itself or is a thread of a
// watched channel.
func (p CapturePolicy) Watches(channel db.ChannelID, parent *db.ChannelID) bool {
	if _, watched := p.WatchedChannels[channel]; watched {
		return true
	}
	if parent == nil {
		return false
	}
	_, watched := p.WatchedChannels[*parent]
	return watched
}

func (p CapturePolicy) memberLongEnough(event MessageCreated) bool {
	if event.AuthorJoinedAt == nil {
		return false
	}
	return event.CreatedAt.Sub(*event.AuthorJoinedAt) >= p.MinimumMembership
}
