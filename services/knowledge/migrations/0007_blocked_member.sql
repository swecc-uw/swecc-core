-- +goose Up
-- Members an officer has blocked: nothing they post is stored until an
-- officer lifts the block. Kept until then, also when the member leaves.
CREATE TABLE knowledge.blocked_member (
    author_id  bigint      PRIMARY KEY,
    blocked_at timestamptz NOT NULL,
    blocked_by bigint      NOT NULL
);

-- +goose Down
DROP TABLE knowledge.blocked_member;
