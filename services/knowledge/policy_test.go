package main

import (
	"testing"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

func TestVerdict(t *testing.T) {
	policy := CapturePolicy{
		WatchedChannels:   map[db.ChannelID]struct{}{watchedChannel: {}},
		MinimumMembership: 7 * 24 * time.Hour,
		OptInWait:         24 * time.Hour,
	}
	weekAgo := postedAt.Add(-7 * 24 * time.Hour)
	almostAWeekAgo := weekAgo.Add(time.Second)
	cases := []struct {
		name    string
		change  func(*MessageCreated)
		verdict Verdict
	}{
		{"verified long-standing member in a watched channel", func(*MessageCreated) {}, Eligible},
		{"thread inside a watched channel", func(e *MessageCreated) {
			e.ChannelID, e.ParentChannelID = 99001, new(watchedChannel)
		}, Eligible},
		{"private thread inside a watched channel", func(e *MessageCreated) {
			e.ChannelID, e.ParentChannelID, e.InPrivateThread = 99001, new(watchedChannel), true
		}, PrivateThread},
		{"unwatched channel", func(e *MessageCreated) { e.ChannelID = 5 }, ChannelNotWatched},
		{"bot author", func(e *MessageCreated) { e.AuthorIsBot = true }, AuthorIsBot},
		{"unverified author", func(e *MessageCreated) { e.AuthorVerified = false }, AuthorNotVerified},
		{"author with no join date", func(e *MessageCreated) { e.AuthorJoinedAt = nil }, AuthorTooNew},
		{"joined one second short of a week ago", func(e *MessageCreated) { e.AuthorJoinedAt = &almostAWeekAgo }, AuthorTooNew},
		{"joined exactly a week ago", func(e *MessageCreated) { e.AuthorJoinedAt = &weekAgo }, Eligible},
		{"attachment-only message", func(e *MessageCreated) { e.Content = "  \n" }, EmptyContent},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			expect(t, "verdict", policy.Judge(created(c.change)), c.verdict)
		})
	}
}
