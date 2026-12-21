package main

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

type OptInResult string

const (
	OptedIn     OptInResult = "opted_in"
	NotOptedOut OptInResult = "opt_in_ignored"
	TooSoon     OptInResult = "opt_in_too_soon"
)

// MessageStore reads and writes the knowledge schema. The schema itself is
// still owned by the Alembic migrations in services/knowledge.
type MessageStore struct {
	pool *pgxpool.Pool
}

func (s MessageStore) Insert(ctx context.Context, e MessageCreated) (bool, error) {
	return s.changedARow(ctx, `
		INSERT INTO knowledge.message
			(message_id, channel_id, parent_channel_id, reply_to_id, author_id, content, created_at)
		VALUES ($1, $2, $3, $4, $5, $6, $7)
		ON CONFLICT (message_id) DO NOTHING`,
		e.MessageID, e.ChannelID, e.ParentChannelID, e.ReplyToID, e.AuthorID, e.Content, e.CreatedAt)
}

func (s MessageStore) Edit(ctx context.Context, e MessageEdited) (bool, error) {
	return s.changedARow(ctx, `
		UPDATE knowledge.message SET content = $2, edited_at = $3
		WHERE message_id = $1 AND (edited_at IS NULL OR edited_at < $3)`,
		e.MessageID, e.Content, e.EditedAt)
}

func (s MessageStore) Delete(ctx context.Context, messageID int64) (bool, error) {
	return s.changedARow(ctx, `DELETE FROM knowledge.message WHERE message_id = $1`, messageID)
}

func (s MessageStore) DeleteByAuthor(ctx context.Context, authorID int64) (int64, error) {
	tag, err := s.pool.Exec(ctx, `DELETE FROM knowledge.message WHERE author_id = $1`, authorID)
	return tag.RowsAffected(), err
}

// OptOut records the opt-out and purges the member's messages in one transaction.
func (s MessageStore) OptOut(ctx context.Context, authorID int64, at time.Time) (int64, error) {
	var removed int64
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, `
			INSERT INTO knowledge.opt_out (author_id, opted_out_at) VALUES ($1, $2)
			ON CONFLICT (author_id) DO NOTHING`, authorID, at); err != nil {
			return err
		}
		tag, err := tx.Exec(ctx, `DELETE FROM knowledge.message WHERE author_id = $1`, authorID)
		removed = tag.RowsAffected()
		return err
	})
	return removed, err
}

func (s MessageStore) OptIn(ctx context.Context, authorID int64, at time.Time, wait time.Duration) (OptInResult, error) {
	result := OptedIn
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		var optedOutAt time.Time
		err := tx.QueryRow(ctx, `
			SELECT opted_out_at FROM knowledge.opt_out WHERE author_id = $1 FOR UPDATE`,
			authorID).Scan(&optedOutAt)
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
		_, err = tx.Exec(ctx, `DELETE FROM knowledge.opt_out WHERE author_id = $1`, authorID)
		return err
	})
	return result, err
}

func (s MessageStore) IsOptedOut(ctx context.Context, authorID int64) (bool, error) {
	var optedOut bool
	err := s.pool.QueryRow(ctx,
		`SELECT EXISTS (SELECT 1 FROM knowledge.opt_out WHERE author_id = $1)`, authorID).Scan(&optedOut)
	return optedOut, err
}

func (s MessageStore) changedARow(ctx context.Context, sql string, args ...any) (bool, error) {
	tag, err := s.pool.Exec(ctx, sql, args...)
	return tag.RowsAffected() == 1, err
}
