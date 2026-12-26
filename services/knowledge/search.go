package main

import (
	"context"
	"sort"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// Source is a stored message offered to the model as evidence.
type Source struct {
	MessageID db.MessageID
	ChannelID db.ChannelID
	ReplyToID *db.MessageID
	AuthorID  db.AuthorID
	Content   string
	CreatedAt time.Time
}

// SearchLimits bound how much of the store one question may pull in.
type SearchLimits struct {
	Matches          int32         // best-matching messages
	MatchesPerAuthor int32         // of those, how many may be by one member
	Nearby           int32         // messages of surrounding conversation per match
	Before           time.Duration // how far back the surrounding conversation reaches
	After            time.Duration // and how far forward
	MaxSources       int           // total handed to the model
	MaxPerAuthor     int           // of those, how many may be by one member
}

var defaultSearchLimits = SearchLimits{
	Matches:          6,
	MatchesPerAuthor: 2,
	Nearby:           6,
	Before:           15 * time.Minute,
	After:            time.Hour,
	MaxSources:       16,
	MaxPerAuthor:     4,
}

// SearchScope says which channels one question may read. A message counts when
// its channel, or the channel its thread is in, is in both lists.
type SearchScope struct {
	Readable []db.ChannelID // what everyone who sees the answer can read
	Watched  []db.ChannelID // what is captured now; others may still have messages stored
}

func channelInts(channels []db.ChannelID) []int64 {
	ids := make([]int64, len(channels))
	for i, channel := range channels {
		ids[i] = int64(channel)
	}
	return ids
}

// FindSources returns the messages that best match the question, each with the
// message it replies to and the conversation around it, oldest first. A chat
// answer ("9 days for me") often shares no word with the question, so the
// surrounding messages matter as much as the match. Only the channels in
// scope and their threads are read, and nothing by a member who opted out.
// The limits per author keep one member's messages from being most of what the
// model sees.
func (s MessageStore) FindSources(ctx context.Context, question string, scope SearchScope, limits SearchLimits) ([]Source, error) {
	readable, watched := channelInts(scope.Readable), channelInts(scope.Watched)
	matches, err := s.queries.SearchMessages(ctx, db.SearchMessagesParams{
		Question: question, ChannelIds: readable, WatchedIds: watched,
		PerAuthor: limits.MatchesPerAuthor, RowLimit: limits.Matches,
	})
	if err != nil || len(matches) == 0 {
		return nil, err
	}

	var sources []Source
	seen := map[db.MessageID]bool{}
	byAuthor := map[db.AuthorID]int{}
	add := func(source Source) {
		if !seen[source.MessageID] && len(sources) < limits.MaxSources && byAuthor[source.AuthorID] < limits.MaxPerAuthor {
			seen[source.MessageID] = true
			byAuthor[source.AuthorID]++
			sources = append(sources, source)
		}
	}
	var parents []int64
	for _, match := range matches {
		add(Source(match))
		if match.ReplyToID != nil {
			parents = append(parents, int64(*match.ReplyToID))
		}
	}
	if len(parents) > 0 {
		rows, err := s.queries.MessagesByID(ctx, db.MessagesByIDParams{MessageIds: parents, ChannelIds: readable, WatchedIds: watched})
		if err != nil {
			return nil, err
		}
		for _, row := range rows {
			add(Source(row))
		}
	}
	for _, match := range matches {
		rows, err := s.queries.NearbyMessages(ctx, db.NearbyMessagesParams{
			ChannelID: match.ChannelID,
			Earliest:  match.CreatedAt.Add(-limits.Before),
			Latest:    match.CreatedAt.Add(limits.After),
			Around:    match.CreatedAt,
			PerAuthor: int32(limits.MaxPerAuthor),
			RowLimit:  limits.Nearby + 1, // the match itself is its own nearest message
		})
		if err != nil {
			return nil, err
		}
		for _, row := range rows {
			add(Source(row))
		}
	}
	sort.Slice(sources, func(i, j int) bool {
		if !sources[i].CreatedAt.Equal(sources[j].CreatedAt) {
			return sources[i].CreatedAt.Before(sources[j].CreatedAt)
		}
		return sources[i].MessageID < sources[j].MessageID
	})
	return sources, nil
}

// SourcesUnchanged reports whether every source is still stored with the same
// text and may still be read: not deleted, edited or purged, and not by a
// member who has since opted out.
func (s MessageStore) SourcesUnchanged(ctx context.Context, sources []Source, scope SearchScope) (bool, error) {
	ids := make([]int64, len(sources))
	for i, source := range sources {
		ids[i] = int64(source.MessageID)
	}
	rows, err := s.queries.MessagesByID(ctx, db.MessagesByIDParams{
		MessageIds: ids, ChannelIds: channelInts(scope.Readable), WatchedIds: channelInts(scope.Watched),
	})
	if err != nil {
		return false, err
	}
	content := make(map[db.MessageID]string, len(rows))
	for _, row := range rows {
		content[row.MessageID] = row.Content
	}
	for _, source := range sources {
		if now, stored := content[source.MessageID]; !stored || now != source.Content {
			return false, nil
		}
	}
	return true, nil
}

// AskLimits protect the model budget and the channel from one member, and
// from all members together.
type AskLimits struct {
	Cooldown    time.Duration
	MemberDaily int
	ServerDaily int
}

type AskRefusal string

const (
	AskAllowed     AskRefusal = ""
	AskCoolingDown AskRefusal = "cooldown"
	AskMemberDaily AskRefusal = "member_daily"
	AskServerDaily AskRefusal = "server_daily"
)

const askWindow = 24 * time.Hour

// ClaimAsk counts one question against the limits, or says why it may not be
// asked and how long until the member can try again. Questions are checked one
// at a time; only this short transaction waits, not the answering.
func (s MessageStore) ClaimAsk(ctx context.Context, asker db.AuthorID, now time.Time, limits AskLimits) (AskRefusal, time.Duration, error) {
	refusal, wait := AskAllowed, time.Duration(0)
	err := pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		queries := s.queries.WithTx(tx)
		if err := queries.LockAsks(ctx); err != nil {
			return err
		}
		if err := queries.DeleteAsksBefore(ctx, now.Add(-askWindow)); err != nil {
			return err
		}
		mine, err := queries.AsksByMember(ctx, asker)
		if err != nil {
			return err
		}
		everyone, err := queries.CountAsks(ctx)
		if err != nil {
			return err
		}
		switch {
		case len(mine) > 0 && now.Sub(mine[0]) < limits.Cooldown:
			refusal, wait = AskCoolingDown, limits.Cooldown-now.Sub(mine[0])
		case len(mine) >= limits.MemberDaily:
			// The oldest of the member's last MemberDaily questions frees a slot when it ages out.
			refusal, wait = AskMemberDaily, askWindow-now.Sub(mine[limits.MemberDaily-1])
		case everyone >= int64(limits.ServerDaily):
			refusal, wait = AskServerDaily, time.Hour
		default:
			return queries.RecordAsk(ctx, db.RecordAskParams{AskerID: asker, AskedAt: now})
		}
		return nil
	})
	return refusal, wait, err
}

// ReleaseAsk gives back a claim whose question could not be answered through
// no fault of the member.
func (s MessageStore) ReleaseAsk(ctx context.Context, asker db.AuthorID, at time.Time) error {
	return s.queries.ForgetAsk(ctx, db.ForgetAskParams{AskerID: asker, AskedAt: at})
}
