// The knowledge service stores messages from chosen Discord channels. It
// consumes the bot's events from RabbitMQ and keeps eligible messages in the
// knowledge schema of the shared Postgres database.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

const usage = `usage: knowledge [command]

  serve            apply migrations, then consume events and answer /health, /ask and /backfill/progress (default)
  migrate          apply migrations and exit
  admin <command>  inspect or remove stored messages; "knowledge admin" lists the commands
  health           exit 0 when the running service is healthy`

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(ctx context.Context, arguments []string) error {
	command := "serve"
	if len(arguments) > 0 {
		command, arguments = arguments[0], arguments[1:]
	}
	if command == "health" {
		return checkHealth(ctx)
	}
	if command != "serve" && command != "migrate" && command != "admin" {
		return errors.New(usage)
	}

	settings, err := LoadSettings()
	if err != nil {
		return err
	}
	pool, err := pgxpool.New(ctx, settings.DatabaseURL)
	if err != nil {
		return err
	}
	defer pool.Close()

	switch command {
	case "migrate":
		return Migrate(ctx, pool)
	case "admin":
		output, err := RunAdmin(ctx, NewMessageStore(pool), arguments)
		if err != nil {
			return err
		}
		fmt.Println(output)
		return nil
	}
	if err := Migrate(ctx, pool); err != nil {
		return fmt.Errorf("migrations: %w", err)
	}
	return serve(ctx, settings, pool)
}

// askTimeout must stay below REQUEST_TIMEOUT_SECONDS (75) in the bot's
// slash_commands/ask.py, so that the bot is still waiting when a question fails.
const askTimeout = 70 * time.Second

func serve(ctx context.Context, settings Settings, pool *pgxpool.Pool) error {
	if settings.APIKey == "" {
		slog.Warn("KNOWLEDGE_API_KEY is not set: messages are captured, but every route except /health is refused")
	}
	store := NewMessageStore(pool)
	consumer := &Consumer{
		URL:        settings.AMQPURL,
		Handler:    CaptureService{Policy: settings.Policy, Store: store},
		RetryDelay: time.Second,
	}
	consuming := make(chan struct{})
	go func() {
		consumer.Run(ctx)
		close(consuming)
	}()

	ask := AskService{
		Policy:           settings.Policy,
		Store:            store,
		Answerer:         AIAnswerer{URL: settings.AIURL, Client: &http.Client{Timeout: 60 * time.Second}},
		Limits:           settings.AskLimits,
		Search:           defaultSearchLimits,
		MaxQuestionRunes: settings.MaxQuestionRunes,
		Timeout:          askTimeout,
		Now:              time.Now,
	}
	server := httpServer(consumer, settings.Policy, store, ask, settings.APIKey)
	go func() {
		<-ctx.Done()
		_ = server.Shutdown(context.Background())
	}()
	if err := server.ListenAndServe(); err != http.ErrServerClosed {
		return err
	}
	<-consuming
	return nil
}
