-- Every query the service runs. `make generate` turns this file into typed Go
-- functions in db/, checked against the tables in migrations/.

-- name: InsertMessage :execrows
INSERT INTO knowledge.message
    (message_id, channel_id, parent_channel_id, reply_to_id, author_id, content, created_at)
VALUES ($1, $2, $3, $4, $5, $6, $7)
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
-- searched, and never a member who opted out.
-- name: SearchMessages :many
SELECT m.message_id, m.channel_id, m.reply_to_id, m.author_id, m.content, m.created_at
FROM knowledge.message m,
     (SELECT replace(plainto_tsquery('english', sqlc.arg(question)::text)::text, '&', '|')::tsquery AS terms) q
WHERE to_tsvector('english', m.content) @@ q.terms
  AND (m.channel_id = ANY (sqlc.arg(channel_ids)::bigint[])
       OR m.parent_channel_id = ANY (sqlc.arg(channel_ids)::bigint[]))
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
  AND NOT EXISTS (SELECT 1 FROM knowledge.opt_out o WHERE o.author_id = m.author_id);

-- Serializes one member's questions, so two sent together cannot both pass the limits.
-- name: LockAsker :exec
SELECT pg_advisory_xact_lock(hashtextextended('knowledge.ask', 0) # sqlc.arg(asker_id)::bigint);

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
