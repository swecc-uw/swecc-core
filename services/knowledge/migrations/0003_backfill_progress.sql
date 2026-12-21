-- +goose Up
-- How far a backfill has got in one channel or thread: every message with an
-- ID above start_message_id and up to last_message_id has been handled.
CREATE TABLE knowledge.backfill_progress (
    channel_id        bigint      PRIMARY KEY,
    parent_channel_id bigint,
    start_message_id  bigint      NOT NULL,
    last_message_id   bigint      NOT NULL,
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ix_backfill_progress_parent ON knowledge.backfill_progress (parent_channel_id);

-- +goose Down
DROP TABLE knowledge.backfill_progress;
