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

-- Held until the transaction ends. Storing a member's message and recording
-- their opt-out both take it, so one cannot happen in the middle of the other.
-- name: LockMember :exec
SELECT pg_advisory_xact_lock(hashtextextended('knowledge.member', sqlc.arg(author_id)::bigint));
