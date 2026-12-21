-- +goose Up
-- What was removed recently, so that a message which reaches the service
-- after its own removal (redelivery, or a second consumer) is not stored.
-- Rows are dropped after a week; neither table holds message content.

-- Messages that were deleted, or edited before they arrived: the text the
-- service would store for them is no longer what the member wants kept.
CREATE TABLE knowledge.withheld_message (
    message_id  bigint      PRIMARY KEY,
    recorded_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ix_withheld_message_recorded ON knowledge.withheld_message (recorded_at);

-- A member who left or opted out: nothing they posted up to purged_through
-- may be stored.
CREATE TABLE knowledge.member_purge (
    author_id      bigint      PRIMARY KEY,
    purged_through timestamptz NOT NULL,
    recorded_at    timestamptz NOT NULL DEFAULT now()
);

-- +goose Down
DROP TABLE knowledge.member_purge;
DROP TABLE knowledge.withheld_message;
