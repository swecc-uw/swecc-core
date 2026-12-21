-- +goose Up
-- A purge that came from an opt-out is kept for good. The week in
-- 0003_removals.sql is enough for events waiting in the queue, but a backfill
-- reads a channel's history at any later time, and must not bring back what a
-- member's opt-out removed once they have opted in again.
ALTER TABLE knowledge.member_purge ADD COLUMN keep boolean NOT NULL DEFAULT false;

UPDATE knowledge.member_purge
SET keep = true
WHERE author_id IN (SELECT author_id FROM knowledge.opt_out);

-- +goose Down
ALTER TABLE knowledge.member_purge DROP COLUMN keep;
