package main

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

type OptInResult int

const (
	OptedIn OptInResult = iota
	NotOptedOut
	TooSoon
	Outdated
)

// MessageStore is the service's view of the knowledge schema. The SQL itself
// is in queries.sql; this type adds the transactions and maps events to rows.
type MessageStore struct {
	pool    *pgxpool.Pool
	queries *db.Queries
	now     func() time.Time
}

func NewMessageStore(pool *pgxpool.Pool) MessageStore {
	return MessageStore{pool: pool, queries: db.New(pool), now: time.Now}
}

// atomically runs the queries in one transaction.
func (s MessageStore) atomically(ctx context.Context, work func(*db.Queries) error) error {
	return pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		return work(s.queries.WithTx(tx))
	})
}

// removalMemory is how long a delete or a leave is remembered in order to
// turn away a message that arrives after it. Only a message that waited in
// the queue longer than this could slip past. A backfill reads history at any
// later time, but it cannot read a deleted message, and the policy turns away
// what a member posted before they last joined. What an opt-out removed has
// no such second guard, so that purge is remembered for good (forGood below).
// Neither has what an admin removed: it is forgotten after a week by choice,
// and a later backfill can store it again.
const removalMemory = 7 * 24 * time.Hour

// How long a member's purge is remembered.
const (
	forAWeek = false
	forGood  = true
)

func (s MessageStore) forgetBefore() time.Time { return s.now().Add(-removalMemory) }

type InsertResult int

const (
	Inserted InsertResult = iota
	AlreadyPresent
	AuthorHasOptedOut
	PostedBeforeAuthorWasPurged
	MessageWithheld
	ChannelIsDeleted
	AuthorIsBlocked
)

// InsertUnlessRemoved stores the message unless its author is blocked, has
// opted out, left, opted out or was purged by an admin after posting it, the message was
// deleted or edited before it arrived, or its channel or thread was deleted.
// The locks keep such a removal from landing between the check and the insert,
// which would leave the message behind.
func (s MessageStore) InsertUnlessRemoved(ctx context.Context, e MessageCreated) (InsertResult, error) {
	var result InsertResult
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := queries.LockMember(ctx, int64(e.AuthorID)); err != nil {
			return err
		}
		if err := queries.LockMessage(ctx, int64(e.MessageID)); err != nil {
			return err
		}
		channels := channelsHolding(e)
		for _, channel := range channels {
			if err := queries.LockChannelShared(ctx, channel); err != nil {
				return err
			}
		}
		removals, err := queries.RemovalsCovering(ctx, db.RemovalsCoveringParams{
			AuthorID:   e.AuthorID,
			CreatedAt:  e.CreatedAt,
			MessageID:  e.MessageID,
			ChannelIds: channels,
		})
		switch {
		case err != nil:
			return err
		case removals.OptedOut:
			result = AuthorHasOptedOut
			return nil
		case removals.Blocked:
			result = AuthorIsBlocked
			return nil
		case removals.Purged:
			result = PostedBeforeAuthorWasPurged
			return nil
		case removals.Withheld:
			result = MessageWithheld
			return nil
		case removals.ChannelDeleted:
			result = ChannelIsDeleted
			return nil
		}
		rows, err := queries.InsertMessage(ctx, insertParams(e))
		result = AlreadyPresent
		if rows == 1 {
			result = Inserted
		}
		return err
	})
	return result, err
}

// Insert stores a message without those checks, except that a deleted channel
// still refuses it.
func (s MessageStore) Insert(ctx context.Context, e MessageCreated) (bool, error) {
	rows, err := s.queries.InsertMessage(ctx, insertParams(e))
	return rows == 1, err
}

func insertParams(e MessageCreated) db.InsertMessageParams {
	return db.InsertMessageParams{
		MessageID:       e.MessageID,
		ChannelID:       e.ChannelID,
		ParentChannelID: e.ParentChannelID,
		ReplyToID:       e.ReplyToID,
		AuthorID:        e.AuthorID,
		Content:         e.Content,
		CreatedAt:       e.CreatedAt,
	}
}

// Edit updates a stored message. If the message is not stored, it is
// withheld should it still arrive, because it would arrive with the text
// from before this edit.
func (s MessageStore) Edit(ctx context.Context, e MessageEdited) (bool, error) {
	var rows int64
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := queries.LockMessage(ctx, int64(e.MessageID)); err != nil {
			return err
		}
		var err error
		rows, err = queries.EditMessage(ctx, db.EditMessageParams{
			MessageID: e.MessageID,
			Content:   e.Content,
			EditedAt:  e.EditedAt,
		})
		if err != nil || rows == 1 {
			return err
		}
		if _, err := queries.GetMessage(ctx, e.MessageID); !errors.Is(err, pgx.ErrNoRows) {
			return err // stored, and this edit is older than the one it has
		}
		return withhold(ctx, queries, e.MessageID, s.forgetBefore())
	})
	return rows == 1, err
}

func withhold(ctx context.Context, queries *db.Queries, id db.MessageID, forgetBefore time.Time) error {
	if err := queries.ForgetWithheldMessagesBefore(ctx, forgetBefore); err != nil {
		return err
	}
	return queries.RememberWithheldMessage(ctx, id)
}

// Delete removes the message and withholds it should it arrive again.
func (s MessageStore) Delete(ctx context.Context, id db.MessageID) (bool, error) {
	var rows int64
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := queries.LockMessage(ctx, int64(id)); err != nil {
			return err
		}
		if err := withhold(ctx, queries, id, s.forgetBefore()); err != nil {
			return err
		}
		var err error
		rows, err = queries.DeleteMessage(ctx, id)
		return err
	})
	return rows == 1, err
}

// PurgeAuthor removes every stored message of the member and remembers that
// nothing they posted up to `at` may be stored, so a message of theirs still
// waiting in the queue is turned away. What they post later is not affected.
func (s MessageStore) PurgeAuthor(ctx context.Context, author db.AuthorID, at time.Time) (int64, error) {
	var removed int64
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := s.purgeThrough(ctx, queries, author, at, forAWeek); err != nil {
			return err
		}
		var err error
		removed, err = queries.DeleteMessagesByAuthor(ctx, author)
		return err
	})
	return removed, err
}

// Leave removes what the member posted up to the moment they left, and
// remembers that moment. What they post after rejoining is not affected.
func (s MessageStore) Leave(ctx context.Context, author db.AuthorID, at time.Time) (int64, error) {
	var removed int64
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := s.purgeThrough(ctx, queries, author, at, forAWeek); err != nil {
			return err
		}
		var err error
		removed, err = queries.DeleteMessagesByAuthorThrough(ctx, db.DeleteMessagesByAuthorThroughParams{
			AuthorID: author,
			Through:  at,
		})
		return err
	})
	return removed, err
}

// purgeThrough takes the member lock and remembers that nothing the member
// posted up to `at` may be stored.
func (s MessageStore) purgeThrough(ctx context.Context, queries *db.Queries, author db.AuthorID, at time.Time, keep bool) error {
	if err := queries.LockMember(ctx, int64(author)); err != nil {
		return err
	}
	return s.rememberPurge(ctx, queries, author, at, keep)
}

func (s MessageStore) rememberPurge(ctx context.Context, queries *db.Queries, author db.AuthorID, at time.Time, keep bool) error {
	if err := queries.ForgetMemberPurgesBefore(ctx, s.forgetBefore()); err != nil {
		return err
	}
	return queries.RememberMemberPurge(ctx, db.RememberMemberPurgeParams{AuthorID: author, PurgedThrough: at, Keep: keep})
}

// Get returns nil when the message is not stored.
func (s MessageStore) Get(ctx context.Context, id db.MessageID) (*db.KnowledgeMessage, error) {
	message, err := s.queries.GetMessage(ctx, id)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return &message, err
}

// OptOut records the opt-out and purges the member's messages in one
// transaction, under the member lock so that no message of theirs is being
// stored meanwhile. A repeated opt-out keeps the first time.
func (s MessageStore) OptOut(ctx context.Context, author db.AuthorID, at time.Time) (int64, error) {
	var removed int64
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := s.purgeThrough(ctx, queries, author, at, forGood); err != nil {
			return err
		}
		record := db.RecordOptOutParams{AuthorID: author, OptedOutAt: at}
		if err := queries.RecordOptOut(ctx, record); err != nil {
			return err
		}
		var err error
		removed, err = queries.DeleteMessagesByAuthor(ctx, author)
		return err
	})
	return removed, err
}

func (s MessageStore) OptIn(ctx context.Context, author db.AuthorID, at time.Time, wait time.Duration) (OptInResult, error) {
	result := OptedIn
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := queries.LockMember(ctx, int64(author)); err != nil {
			return err
		}
		optedOutAt, err := queries.LockOptOut(ctx, author)
		if errors.Is(err, pgx.ErrNoRows) {
			result = NotOptedOut
			return nil
		}
		if err != nil {
			return err
		}
		if at.Sub(optedOutAt) < wait {
			result = TooSoon
			return nil
		}
		// An opt-in that arrives after a later opt-out of theirs is out of date.
		outdated, err := queries.PurgedSince(ctx, db.PurgedSinceParams{AuthorID: author, Since: at})
		if err != nil || outdated {
			result = Outdated
			return err
		}
		if err := queries.DeleteOptOut(ctx, author); err != nil {
			return err
		}
		// Capture resumes from this moment: what they posted while opted
		// out stays out even if it reaches the service only now, or a
		// backfill reads it again much later.
		return s.rememberPurge(ctx, queries, author, at, forGood)
	})
	return result, err
}

func (s MessageStore) IsOptedOut(ctx context.Context, author db.AuthorID) (bool, error) {
	return s.queries.IsOptedOut(ctx, author)
}

func (s MessageStore) OptOuts(ctx context.Context) ([]db.KnowledgeOptOut, error) {
	return s.queries.ListOptOuts(ctx)
}

func (s MessageStore) Stats(ctx context.Context) ([]db.ChannelStatsRow, error) {
	return s.queries.ChannelStats(ctx)
}

// Recent lists the newest messages, optionally from one channel (or the
// threads under it) and one author.
func (s MessageStore) Recent(ctx context.Context, channel *db.ChannelID, author *db.AuthorID, limit int32) ([]db.KnowledgeMessage, error) {
	params := db.RecentMessagesParams{RowLimit: limit}
	if channel != nil {
		params.ChannelID = new(int64(*channel))
	}
	if author != nil {
		params.AuthorID = new(int64(*author))
	}
	return s.queries.RecentMessages(ctx, params)
}

func (s MessageStore) SaveBackfillProgress(ctx context.Context, e BackfillCheckpoint) error {
	return s.queries.SaveBackfillProgress(ctx, db.SaveBackfillProgressParams{
		ChannelID:       e.ChannelID,
		ParentChannelID: e.ParentChannelID,
		StartMessageID:  e.StartMessageID,
		LastMessageID:   e.LastMessageID,
	})
}

// BackfillProgress lists the rows of a channel and of the threads under it.
func (s MessageStore) BackfillProgress(ctx context.Context, channel db.ChannelID) ([]db.KnowledgeBackfillProgress, error) {
	return s.queries.BackfillProgress(ctx, channel)
}

// CountInChannel counts the stored messages of a channel and its threads.
func (s MessageStore) CountInChannel(ctx context.Context, channel db.ChannelID) (int64, error) {
	return s.queries.CountChannelMessages(ctx, channel)
}
