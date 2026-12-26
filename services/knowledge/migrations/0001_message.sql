-- +goose Up
CREATE SCHEMA IF NOT EXISTS knowledge;

CREATE TABLE knowledge.message (
    message_id        bigint      PRIMARY KEY,
    channel_id        bigint      NOT NULL,
    parent_channel_id bigint,
    reply_to_id       bigint,
    author_id         bigint      NOT NULL,
    content           text        NOT NULL,
    created_at        timestamptz NOT NULL,
    edited_at         timestamptz,
    stored_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ix_message_channel_created ON knowledge.message (channel_id, created_at);

-- Channels and threads deleted on Discord, so that a message which reaches the
-- service after its channel was deleted is not stored. Discord never reuses
-- an ID, so the rows are kept.
CREATE TABLE knowledge.deleted_channel (
    channel_id bigint      PRIMARY KEY,
    deleted_at timestamptz NOT NULL DEFAULT now()
);

-- +goose Down
DROP TABLE knowledge.deleted_channel;
DROP TABLE knowledge.message;
