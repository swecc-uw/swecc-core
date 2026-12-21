-- +goose Up
CREATE TABLE knowledge.opt_out (
    author_id    bigint      PRIMARY KEY,
    opted_out_at timestamptz NOT NULL
);

CREATE INDEX ix_message_author ON knowledge.message (author_id);

-- +goose Down
DROP INDEX knowledge.ix_message_author;
DROP TABLE knowledge.opt_out;
