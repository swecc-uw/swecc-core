package main

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"os"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// Tests that touch the database or the broker use real ones on localhost;
// `make infra` starts them. They share one migrated test database.
var (
	testSettings Settings
	testPool     *pgxpool.Pool
)

const (
	watchedChannel db.ChannelID = 88421
	messageID      db.MessageID = 1295550012345
	author         db.AuthorID  = 4410
	otherAuthor    db.AuthorID  = 4401
)

var postedAt = time.Date(2026, 10, 14, 21, 7, 44, 0, time.UTC)

func TestMain(m *testing.M) {
	slog.SetDefault(slog.New(slog.NewTextHandler(io.Discard, nil)))
	os.Setenv("DB_HOST", env("KNOWLEDGE_TEST_DB_HOST", "localhost"))
	os.Setenv("DB_NAME", env("KNOWLEDGE_TEST_DB_NAME", "swecc_test"))
	os.Setenv("RABBIT_HOST", env("KNOWLEDGE_TEST_RABBIT_HOST", "localhost"))
	os.Setenv("KNOWLEDGE_CHANNEL_IDS", fmt.Sprint(watchedChannel))
	if err := openTestDatabase(context.Background()); err != nil {
		fmt.Fprintln(os.Stderr, "test database:", err)
		os.Exit(1)
	}
	code := m.Run()
	testPool.Close()
	os.Exit(code)
}

func openTestDatabase(ctx context.Context) error {
	var err error
	if testSettings, err = LoadSettings(); err != nil {
		return err
	}
	if err := createDatabaseIfMissing(ctx, env("DB_NAME", "")); err != nil {
		return err
	}
	if testPool, err = pgxpool.New(ctx, testSettings.DatabaseURL); err != nil {
		return err
	}
	return Migrate(ctx, testPool)
}

func createDatabaseIfMissing(ctx context.Context, name string) error {
	config, err := pgx.ParseConfig(testSettings.DatabaseURL)
	if err != nil {
		return err
	}
	config.Database = "postgres"
	maintenance, err := pgx.ConnectConfig(ctx, config)
	if err != nil {
		return err
	}
	defer maintenance.Close(ctx)
	var exists bool
	query := "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = $1)"
	if err := maintenance.QueryRow(ctx, query, name).Scan(&exists); err != nil || exists {
		return err
	}
	_, err = maintenance.Exec(ctx, "CREATE DATABASE "+pgx.Identifier{name}.Sanitize())
	return err
}

const emptyEveryTable = "TRUNCATE knowledge.message, knowledge.opt_out, knowledge.withheld_message, knowledge.member_purge, knowledge.backfill_progress, knowledge.deleted_channel, knowledge.ask, knowledge.blocked_member"

// emptyStore returns a store over the test database with every table emptied.
func emptyStore(t *testing.T) MessageStore {
	t.Helper()
	if _, err := testPool.Exec(t.Context(), emptyEveryTable); err != nil {
		t.Fatal(err)
	}
	return NewMessageStore(testPool)
}

func testCapture(t *testing.T) CaptureService {
	return CaptureService{Policy: testSettings.Policy, Store: emptyStore(t)}
}

// created is an eligible message; each change adjusts it for one test.
func created(changes ...func(*MessageCreated)) MessageCreated {
	joined := postedAt.Add(-400 * 24 * time.Hour)
	event := MessageCreated{
		MessageID:      messageID,
		ChannelID:      watchedChannel,
		ReplyToID:      new(db.MessageID(1295549998877)),
		AuthorID:       author,
		AuthorVerified: true,
		AuthorJoinedAt: &joined,
		Content:        "got my invite 9 days after",
		CreatedAt:      postedAt,
	}
	for _, change := range changes {
		change(&event)
	}
	return event
}

func edited(content string, minutesAfterPosting int) MessageEdited {
	return MessageEdited{
		MessageID: messageID,
		ChannelID: watchedChannel,
		Content:   content,
		EditedAt:  postedAt.Add(time.Duration(minutesAfterPosting) * time.Minute),
	}
}

func deleted() MessageDeleted {
	return MessageDeleted{MessageID: messageID, ChannelID: watchedChannel}
}

func hoursAfterPosting(hours float64) time.Time {
	return postedAt.Add(time.Duration(hours * float64(time.Hour)))
}

// handle applies an event and fails the test on a database error.
func handle(t *testing.T, capture CaptureService, event Event) Outcome {
	t.Helper()
	outcome, err := capture.Handle(t.Context(), event)
	if err != nil {
		t.Fatal(err)
	}
	return outcome
}

func stored(t *testing.T, store MessageStore, id db.MessageID) *db.KnowledgeMessage {
	t.Helper()
	message, err := store.Get(t.Context(), id)
	if err != nil {
		t.Fatal(err)
	}
	return message
}

func expect[T comparable](t *testing.T, what string, got, want T) {
	t.Helper()
	if got != want {
		t.Errorf("%s: got %v, want %v", what, got, want)
	}
}
