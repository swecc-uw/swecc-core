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
)

// MessageStore is the service's view of the knowledge schema. The SQL itself
// is in queries.sql; this type adds the transactions and maps events to rows.
type MessageStore struct {
	pool    *pgxpool.Pool
	queries *db.Queries
}

func NewMessageStore(pool *pgxpool.Pool) MessageStore {
	return MessageStore{pool: pool, queries: db.New(pool)}
}

type InsertResult int

const (
	Inserted InsertResult = iota
	AlreadyPresent
	AuthorHasOptedOut
)

// InsertUnlessOptedOut checks the opt-out and stores the message as one step:
// the member lock keeps an opt-out for the same author from landing between
// the check and the insert, which would leave the message behind after the purge.
func (s MessageStore) InsertUnlessOptedOut(ctx context.Context, e MessageCreated) (InsertResult, error) {
	result := AuthorHasOptedOut
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		queries := s.queries.WithTx(tx)
		if err := queries.LockMember(ctx, int64(e.AuthorID)); err != nil {
			return err
		}
		if optedOut, err := queries.IsOptedOut(ctx, e.AuthorID); err != nil || optedOut {
			return err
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

// Insert stores a message without asking whether its author has opted out.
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

func (s MessageStore) Edit(ctx context.Context, e MessageEdited) (bool, error) {
	rows, err := s.queries.EditMessage(ctx, db.EditMessageParams{
		MessageID: e.MessageID,
		Content:   e.Content,
		EditedAt:  e.EditedAt,
	})
	return rows == 1, err
}

func (s MessageStore) Delete(ctx context.Context, id db.MessageID) (bool, error) {
	rows, err := s.queries.DeleteMessage(ctx, id)
	return rows == 1, err
}

func (s MessageStore) DeleteByAuthor(ctx context.Context, author db.AuthorID) (int64, error) {
	return s.queries.DeleteMessagesByAuthor(ctx, author)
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
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		queries := s.queries.WithTx(tx)
		if err := queries.LockMember(ctx, int64(author)); err != nil {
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
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		queries := s.queries.WithTx(tx)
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
		return queries.DeleteOptOut(ctx, author)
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
