-- Every query the service runs. `make generate` turns this file into typed Go
-- functions in db/, checked against the tables in migrations/.

-- Inserts nothing when the message's channel, or its thread's parent, was deleted.
-- name: InsertMessage :execrows
INSERT INTO knowledge.message
    (message_id, channel_id, parent_channel_id, reply_to_id, author_id, content, created_at)
SELECT @message_id, @channel_id, @parent_channel_id, @reply_to_id, @author_id, @content, @created_at
WHERE NOT EXISTS (SELECT 1 FROM knowledge.deleted_channel d
                  WHERE d.channel_id IN (@channel_id, @parent_channel_id))
ON CONFLICT (message_id) DO NOTHING;

-- name: EditMessage :execrows
UPDATE knowledge.message
SET content = @content, edited_at = @edited_at::timestamptz
WHERE message_id = @message_id
  AND (edited_at IS NULL OR edited_at < @edited_at::timestamptz);

-- name: DeleteMessage :execrows
DELETE FROM knowledge.message WHERE message_id = $1;

-- name: DeleteMessagesByAuthor :execrows
DELETE FROM knowledge.message WHERE author_id = $1;

-- A channel's messages include those in the threads under it.
-- name: DeleteMessagesByChannel :execrows
DELETE FROM knowledge.message
WHERE channel_id = @channel_id OR parent_channel_id = @channel_id;

-- name: RememberDeletedChannel :exec
INSERT INTO knowledge.deleted_channel (channel_id)
VALUES ($1)
ON CONFLICT (channel_id) DO NOTHING;

-- name: GetMessage :one
SELECT * FROM knowledge.message WHERE message_id = $1;

-- name: RecentMessages :many
SELECT * FROM knowledge.message
WHERE (sqlc.narg(channel_id)::bigint IS NULL
       OR channel_id = sqlc.narg(channel_id)::bigint
       OR parent_channel_id = sqlc.narg(channel_id)::bigint)
  AND (sqlc.narg(author_id)::bigint IS NULL OR author_id = sqlc.narg(author_id)::bigint)
ORDER BY created_at DESC
LIMIT sqlc.arg(row_limit);

-- A thread's messages count under the watched channel the thread belongs to.
-- name: ChannelStats :many
SELECT coalesce(parent_channel_id, channel_id)::bigint AS channel_id,
       count(*)                                        AS messages,
       count(DISTINCT author_id)                       AS authors,
       max(created_at)::timestamptz                    AS newest
FROM knowledge.message
GROUP BY 1
ORDER BY count(*) DESC;

-- name: RecordOptOut :exec
INSERT INTO knowledge.opt_out (author_id, opted_out_at)
VALUES ($1, $2)
ON CONFLICT (author_id) DO NOTHING;

-- name: LockOptOut :one
SELECT opted_out_at FROM knowledge.opt_out WHERE author_id = $1 FOR UPDATE;

-- name: DeleteOptOut :exec
DELETE FROM knowledge.opt_out WHERE author_id = $1;

-- name: IsOptedOut :one
SELECT EXISTS (SELECT 1 FROM knowledge.opt_out WHERE author_id = $1);

-- name: ListOptOuts :many
SELECT * FROM knowledge.opt_out ORDER BY opted_out_at DESC;

-- Messages sharing a word stem with the question, best match first. The
-- question's words are OR-ed, because a chat answer rarely repeats every word
-- of the question. Only the given channels (and threads under them) are
-- searched, and never a member who opted out. A channel no longer on the watch
-- list keeps its stored messages, so watched_ids leaves those out.
-- name: SearchMessages :many
SELECT m.message_id, m.channel_id, m.reply_to_id, m.author_id, m.content, m.created_at
FROM knowledge.message m,
     (SELECT replace(plainto_tsquery('english', sqlc.arg(question)::text)::text, '&', '|')::tsquery AS terms) q
WHERE to_tsvector('english', m.content) @@ q.terms
  AND (m.channel_id = ANY (sqlc.arg(channel_ids)::bigint[])
       OR m.parent_channel_id = ANY (sqlc.arg(channel_ids)::bigint[]))
  AND (m.channel_id = ANY (sqlc.arg(watched_ids)::bigint[])
       OR m.parent_channel_id = ANY (sqlc.arg(watched_ids)::bigint[]))
  AND NOT EXISTS (SELECT 1 FROM knowledge.opt_out o WHERE o.author_id = m.author_id)
ORDER BY ts_rank(to_tsvector('english', m.content), q.terms) DESC, m.created_at DESC
LIMIT sqlc.arg(row_limit);

-- The conversation around a match: what was posted in the same channel
-- shortly before and after it.
-- name: NearbyMessages :many
SELECT m.message_id, m.channel_id, m.reply_to_id, m.author_id, m.content, m.created_at
FROM knowledge.message m
WHERE m.channel_id = sqlc.arg(channel_id)
  AND m.created_at BETWEEN sqlc.arg(earliest)::timestamptz AND sqlc.arg(latest)::timestamptz
  AND NOT EXISTS (SELECT 1 FROM knowledge.opt_out o WHERE o.author_id = m.author_id)
ORDER BY abs(extract(epoch FROM m.created_at - sqlc.arg(around)::timestamptz))
LIMIT sqlc.arg(row_limit);

-- name: MessagesByID :many
SELECT m.message_id, m.channel_id, m.reply_to_id, m.author_id, m.content, m.created_at
FROM knowledge.message m
WHERE m.message_id = ANY (sqlc.arg(message_ids)::bigint[])
  AND (m.channel_id = ANY (sqlc.arg(channel_ids)::bigint[])
       OR m.parent_channel_id = ANY (sqlc.arg(channel_ids)::bigint[]))
  AND (m.channel_id = ANY (sqlc.arg(watched_ids)::bigint[])
       OR m.parent_channel_id = ANY (sqlc.arg(watched_ids)::bigint[]))
  AND NOT EXISTS (SELECT 1 FROM knowledge.opt_out o WHERE o.author_id = m.author_id);

-- Checks one question at a time, whoever asks: one limit is per member and one
-- is shared by everyone, and questions sent together must not both pass either.
-- name: LockAsks :exec
SELECT pg_advisory_xact_lock(hashtextextended('knowledge.ask', 0));

-- name: DeleteAsksBefore :exec
DELETE FROM knowledge.ask WHERE asked_at < $1;

-- name: CountAsks :one
SELECT count(*) FROM knowledge.ask;

-- Newest first.
-- name: AsksByMember :many
SELECT asked_at FROM knowledge.ask WHERE asker_id = $1 ORDER BY asked_at DESC;

-- name: RecordAsk :exec
INSERT INTO knowledge.ask (asker_id, asked_at) VALUES ($1, $2);

-- name: ForgetAsk :exec
DELETE FROM knowledge.ask WHERE asker_id = $1 AND asked_at = $2;

-- name: DeleteMessagesByAuthorThrough :execrows
DELETE FROM knowledge.message
WHERE author_id = @author_id AND created_at <= @through::timestamptz;

-- These locks are held until the transaction ends. Storing a message takes
-- the ones for its author, itself, its channel and its thread; a removal takes
-- the one for what it removes, so it cannot land between the checks below and
-- the insert.
-- name: LockMember :exec
SELECT pg_advisory_xact_lock(hashtextextended('knowledge.member', sqlc.arg(author_id)::bigint));

-- name: LockMessage :exec
SELECT pg_advisory_xact_lock(hashtextextended('knowledge.message', sqlc.arg(message_id)::bigint));

-- name: LockChannel :exec
SELECT pg_advisory_xact_lock(hashtextextended('knowledge.channel', sqlc.arg(channel_id)::bigint));

-- Shared, so that storing messages in the same channel does not wait on each
-- other, only on the deletion of the channel.
-- name: LockChannelShared :exec
SELECT pg_advisory_xact_lock_shared(hashtextextended('knowledge.channel', sqlc.arg(channel_id)::bigint));

-- Why a message must not be stored, if it must not.
-- name: RemovalsCovering :one
SELECT
    EXISTS (SELECT 1 FROM knowledge.opt_out o WHERE o.author_id = @author_id) AS opted_out,
    EXISTS (SELECT 1 FROM knowledge.member_purge p
            WHERE p.author_id = @author_id AND p.purged_through >= @created_at::timestamptz) AS purged,
    EXISTS (SELECT 1 FROM knowledge.withheld_message d WHERE d.message_id = @message_id) AS withheld,
    EXISTS (SELECT 1 FROM knowledge.deleted_channel c
            WHERE c.channel_id = ANY(@channel_ids::bigint[])) AS channel_deleted;

-- name: RememberWithheldMessage :exec
INSERT INTO knowledge.withheld_message (message_id)
VALUES ($1)
ON CONFLICT (message_id) DO NOTHING;

-- name: RememberMemberPurge :exec
INSERT INTO knowledge.member_purge (author_id, purged_through, keep)
VALUES ($1, $2, $3)
ON CONFLICT (author_id) DO UPDATE
SET purged_through = GREATEST(knowledge.member_purge.purged_through, EXCLUDED.purged_through),
    keep = knowledge.member_purge.keep OR EXCLUDED.keep,
    recorded_at = now();

-- True when the member left, opted out or was purged at or after the given time.
-- name: PurgedSince :one
SELECT EXISTS (SELECT 1 FROM knowledge.member_purge
               WHERE author_id = @author_id AND purged_through >= @since::timestamptz);

-- name: ForgetWithheldMessagesBefore :exec
DELETE FROM knowledge.withheld_message WHERE recorded_at < $1;

-- name: ForgetMemberPurgesBefore :exec
DELETE FROM knowledge.member_purge WHERE recorded_at < $1 AND NOT keep;

-- The bot decides the range, so a newer checkpoint replaces the row.
-- name: SaveBackfillProgress :exec
INSERT INTO knowledge.backfill_progress
    (channel_id, parent_channel_id, start_message_id, last_message_id)
VALUES ($1, $2, $3, $4)
ON CONFLICT (channel_id) DO UPDATE
SET parent_channel_id = EXCLUDED.parent_channel_id,
    start_message_id  = EXCLUDED.start_message_id,
    last_message_id   = EXCLUDED.last_message_id,
    updated_at        = now();

-- A channel's own row and the rows of the threads under it.
-- name: BackfillProgress :many
SELECT * FROM knowledge.backfill_progress
WHERE channel_id = $1 OR parent_channel_id = $1
ORDER BY channel_id;

-- name: CountChannelMessages :one
SELECT count(*) FROM knowledge.message
WHERE channel_id = $1 OR parent_channel_id = $1;
