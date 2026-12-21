package main

import (
	"context"
	"fmt"

	"github.com/jackc/pgx/v5"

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
// and refuses any that arrive later.
func (s MessageStore) DeleteChannel(ctx context.Context, channel db.ChannelID) (int64, error) {
	var removed int64
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		queries := s.queries.WithTx(tx)
		if err := queries.RememberDeletedChannel(ctx, channel); err != nil {
			return err
		}
		var err error
		removed, err = queries.DeleteMessagesByChannel(ctx, channel)
		return err
	})
	return removed, err
}

func (s MessageStore) InDeletedChannel(ctx context.Context, e MessageCreated) (bool, error) {
	channels := []int64{int64(e.ChannelID)}
	if e.ParentChannelID != nil {
		channels = append(channels, int64(*e.ParentChannelID))
	}
	return s.queries.IsAnyChannelDeleted(ctx, channels)
}
