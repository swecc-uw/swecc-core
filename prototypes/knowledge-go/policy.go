package main

import (
	"strings"
	"time"
)

type Verdict string

const (
	Eligible          Verdict = "eligible"
	ChannelNotWatched Verdict = "channel_not_watched"
	AuthorIsBot       Verdict = "author_is_bot"
	AuthorNotVerified Verdict = "author_not_verified"
	AuthorTooNew      Verdict = "author_too_new"
	EmptyContent      Verdict = "empty_content"
	AuthorOptedOut    Verdict = "author_opted_out"
)

type CapturePolicy struct {
	WatchedChannels   map[int64]struct{}
	MinimumMembership time.Duration
	OptInWait         time.Duration
}

func (p CapturePolicy) Judge(event MessageCreated) Verdict {
	switch {
	case !p.watches(event):
		return ChannelNotWatched
	case event.AuthorIsBot:
		return AuthorIsBot
	case !event.AuthorVerified:
		return AuthorNotVerified
	case !p.memberLongEnough(event):
		return AuthorTooNew
	case strings.TrimSpace(event.Content) == "":
		return EmptyContent
	}
	return Eligible
}

func (p CapturePolicy) watches(event MessageCreated) bool {
	if _, watched := p.WatchedChannels[event.ChannelID]; watched {
		return true
	}
	if event.ParentChannelID == nil {
		return false
	}
	_, watched := p.WatchedChannels[*event.ParentChannelID]
	return watched
}

func (p CapturePolicy) memberLongEnough(event MessageCreated) bool {
	if event.AuthorJoinedAt == nil {
		return false
	}
	return event.CreatedAt.Sub(*event.AuthorJoinedAt) >= p.MinimumMembership
}
