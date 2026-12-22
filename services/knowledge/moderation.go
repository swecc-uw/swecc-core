package main

import (
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"strconv"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// MemberBlocked is an officer's decision that nothing by the member may be
// stored until an officer lifts it.
type MemberBlocked struct {
	AuthorID    db.AuthorID
	BlockedBy   db.AuthorID
	RequestedAt time.Time
}

type MemberUnblocked struct {
	AuthorID    db.AuthorID
	RequestedAt time.Time
}

func (MemberBlocked) Type() string        { return "knowledge_block" }
func (MemberUnblocked) Type() string      { return "knowledge_unblock" }
func (e MemberBlocked) Subject() string   { return fmt.Sprintf("member %d", e.AuthorID) }
func (e MemberUnblocked) Subject() string { return fmt.Sprintf("member %d", e.AuthorID) }

const AuthorBlocked Verdict = "author_blocked"

// Block records the block and removes the member's messages in one
// transaction, under the member lock so that no message of theirs is being
// stored meanwhile.
func (s MessageStore) Block(ctx context.Context, author, officer db.AuthorID, at time.Time) (int64, error) {
	var removed int64
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := s.purgeThrough(ctx, queries, author, at, forGood); err != nil {
			return err
		}
		block := db.BlockMemberParams{AuthorID: author, BlockedAt: at, BlockedBy: officer}
		if err := queries.BlockMember(ctx, block); err != nil {
			return err
		}
		var err error
		removed, err = queries.DeleteMessagesByAuthor(ctx, author)
		return err
	})
	return removed, err
}

// Unblock lifts the block and reports whether there was one to lift. Storing
// resumes from this moment: what they posted before it stays out, also when
// a backfill reads it again much later.
func (s MessageStore) Unblock(ctx context.Context, author db.AuthorID, at time.Time) (bool, error) {
	var lifted bool
	err := s.atomically(ctx, func(queries *db.Queries) error {
		if err := queries.LockMember(ctx, int64(author)); err != nil {
			return err
		}
		rows, err := queries.UnblockMember(ctx, db.UnblockMemberParams{AuthorID: author, UnblockedAt: at})
		if err != nil || rows == 0 {
			return err
		}
		lifted = true
		return s.rememberPurge(ctx, queries, author, at, forGood)
	})
	return lifted, err
}

func (s MessageStore) BlockedMembers(ctx context.Context) ([]db.KnowledgeBlockedMember, error) {
	return s.queries.ListBlockedMembers(ctx)
}

// ModerationStatus is what an officer needs to know before removing messages
// or blocking someone. It holds IDs and counts only, never message text.
type ModerationStatus struct {
	Messages []StoredMessageAuthor `json:"messages"` // those asked about that are stored
	Authors  []AuthorStatus        `json:"authors"`  // who wrote them, and the member asked about
}

type StoredMessageAuthor struct {
	MessageID db.MessageID `json:"message_id"`
	ChannelID db.ChannelID `json:"channel_id"`
	AuthorID  db.AuthorID  `json:"author_id"`
}

type AuthorStatus struct {
	AuthorID       db.AuthorID `json:"author_id"`
	StoredMessages int64       `json:"stored_messages"`
	Blocked        bool        `json:"blocked"`
}

type BlockedMember struct {
	AuthorID  db.AuthorID `json:"author_id"`
	BlockedAt time.Time   `json:"blocked_at"`
	BlockedBy db.AuthorID `json:"blocked_by"`
}

// ModerationStatus looks up the messages and their authors. The extra authors
// are reported on whether or not any message of theirs is stored.
func (s MessageStore) ModerationStatus(ctx context.Context, messages []int64, authors []db.AuthorID) (ModerationStatus, error) {
	status := ModerationStatus{Messages: []StoredMessageAuthor{}, Authors: []AuthorStatus{}}
	rows, err := s.queries.MessageAuthors(ctx, messages)
	if err != nil {
		return status, err
	}
	for _, row := range rows {
		status.Messages = append(status.Messages, StoredMessageAuthor(row))
		authors = append(authors, row.AuthorID)
	}
	seen := map[db.AuthorID]bool{}
	for _, author := range authors {
		if seen[author] {
			continue
		}
		seen[author] = true
		count, err := s.queries.CountMessagesByAuthor(ctx, author)
		if err != nil {
			return status, err
		}
		blocked, err := s.queries.IsBlocked(ctx, author)
		if err != nil {
			return status, err
		}
		status.Authors = append(status.Authors, AuthorStatus{author, count, blocked})
	}
	return status, nil
}

const maxModerationIDs = 50

// moderationHandler serves GET /moderation?message_id=1&message_id=2&author_id=3.
func moderationHandler(store MessageStore) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		messages, messagesOK := queryIDs(r, "message_id")
		members, membersOK := queryIDs(r, "author_id")
		if !messagesOK || !membersOK || len(messages)+len(members) > maxModerationIDs {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "message_id and author_id must be a few numbers"})
			return
		}
		authors := make([]db.AuthorID, len(members))
		for i, member := range members {
			authors[i] = db.AuthorID(member)
		}
		status, err := store.ModerationStatus(r.Context(), messages, authors)
		if err != nil {
			slog.Error("could not read moderation status", "error", err)
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "failed"})
			return
		}
		writeJSON(w, http.StatusOK, status)
	})
}

func blockedHandler(store MessageStore) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rows, err := store.BlockedMembers(r.Context())
		if err != nil {
			slog.Error("could not list blocked members", "error", err)
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "failed"})
			return
		}
		members := make([]BlockedMember, len(rows))
		for i, row := range rows {
			members[i] = BlockedMember(row)
		}
		writeJSON(w, http.StatusOK, map[string][]BlockedMember{"members": members})
	})
}

func queryIDs(r *http.Request, name string) ([]int64, bool) {
	ids := []int64{}
	for _, text := range r.URL.Query()[name] {
		id, err := strconv.ParseInt(text, 10, 64)
		if err != nil {
			return nil, false
		}
		ids = append(ids, id)
	}
	return ids, true
}
