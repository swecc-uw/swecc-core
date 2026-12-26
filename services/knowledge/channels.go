package main

import (
	"context"
	"fmt"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// ChannelDeleted covers a deleted channel, with every thread under it, and a
// single deleted thread or forum post.
type ChannelDeleted struct {
	ChannelID db.ChannelID
}

func (ChannelDeleted) Type() string      { return "channel_delete" }
func (e ChannelDeleted) Subject() string { return fmt.Sprintf("channel %d", e.ChannelID) }

const (
	InDeletedChannel  Verdict     = "channel_deleted"
	PurgedWithChannel PurgeReason = "channel_deleted"
)

// DeleteChannel removes every message in the channel and in threads under it,
// and refuses any that arrive later. The channel lock keeps one that is being
// stored meanwhile from being left behind.
func (s MessageStore) DeleteChannel(ctx context.Context, channel db.ChannelID) (int64, error) {
	var removed int64
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := queries.LockChannel(ctx, int64(channel)); err != nil {
			return err
		}
		if err := queries.RememberDeletedChannel(ctx, channel); err != nil {
			return err
		}
		var err error
		removed, err = queries.DeleteMessagesByChannel(ctx, channel)
		return err
	})
	return removed, err
}

// channelsHolding lists the channels whose deletion removes the message: the
// one it was posted in and, for a message in a thread, the thread's parent.
func channelsHolding(e MessageCreated) []int64 {
	channels := []int64{int64(e.ChannelID)}
	if e.ParentChannelID != nil {
		channels = append(channels, int64(*e.ParentChannelID))
	}
	return channels
}
