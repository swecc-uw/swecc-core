-- +goose Up
-- The week in 0003_removals.sql is enough for events waiting in the queue, but
-- a backfill reads a channel's history at any later time. Two kinds of removal
-- are therefore kept for good, because nothing else would stop a backfill from
-- bringing the messages back:
--   * a purge that came from an opt-out, once the member has opted in again;
--   * what an admin purged or deleted, which is still in Discord's history.
ALTER TABLE knowledge.member_purge ADD COLUMN keep boolean NOT NULL DEFAULT false;
ALTER TABLE knowledge.withheld_message ADD COLUMN keep boolean NOT NULL DEFAULT false;

UPDATE knowledge.member_purge
SET keep = true
WHERE author_id IN (SELECT author_id FROM knowledge.opt_out);

-- +goose Down
ALTER TABLE knowledge.withheld_message DROP COLUMN keep;
ALTER TABLE knowledge.member_purge DROP COLUMN keep;
