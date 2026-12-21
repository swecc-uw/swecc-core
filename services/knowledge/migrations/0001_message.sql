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

-- +goose Down
DROP TABLE knowledge.message;
