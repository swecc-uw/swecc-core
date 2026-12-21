-- +goose Up
-- Numbered 0004 because 0003 is taken by the removals migration on the
-- knowledge-verify branch.
-- Search matches on word stems, so "interviews" finds "interviewed". The index
-- is over the stored text itself: removing a message removes it from search.
CREATE INDEX ix_message_search ON knowledge.message USING gin (to_tsvector('english', content));

-- One row per accepted question, kept for a day to enforce the ask limits.
-- It holds who asked and when, never the question.
CREATE TABLE knowledge.ask (
    asker_id bigint      NOT NULL,
    asked_at timestamptz NOT NULL
);

CREATE INDEX ix_ask_asker ON knowledge.ask (asker_id, asked_at);
CREATE INDEX ix_ask_asked_at ON knowledge.ask (asked_at);

-- +goose Down
DROP TABLE knowledge.ask;
DROP INDEX knowledge.ix_message_search;
