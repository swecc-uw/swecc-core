// Prototype of services/knowledge in Go: the same events, policy, SQL and
// /health reply. Migrations and the admin CLI stay in the Python service.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

type Settings struct {
	DatabaseURL string
	AMQPURL     string
	Policy      CapturePolicy
}

func env(key, fallback string) string {
	if value, set := os.LookupEnv(key); set {
		return value
	}
	return fallback
}

func envInt(key string, fallback int) (int, error) {
	value, err := strconv.Atoi(env(key, strconv.Itoa(fallback)))
	if err != nil {
		return 0, fmt.Errorf("%s: %w", key, err)
	}
	return value, nil
}

func LoadSettings() (Settings, error) {
	channels := map[int64]struct{}{}
	for _, part := range strings.Split(env("KNOWLEDGE_CHANNEL_IDS", ""), ",") {
		if part = strings.TrimSpace(part); part == "" {
			continue
		}
		id, err := strconv.ParseInt(part, 10, 64)
		if err != nil {
			return Settings{}, fmt.Errorf("KNOWLEDGE_CHANNEL_IDS: %w", err)
		}
		channels[id] = struct{}{}
	}
	membershipDays, err := envInt("KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS", 7)
	if err != nil {
		return Settings{}, err
	}
	optInHours, err := envInt("KNOWLEDGE_OPT_IN_WAIT_HOURS", 24)
	if err != nil {
		return Settings{}, err
	}
	database := url.URL{
		Scheme: "postgres",
		User:   url.UserPassword(env("DB_USER", "swecc"), env("DB_PASSWORD", "swecc_dev_password")),
		Host:   env("DB_HOST", "swecc-db-instance") + ":" + env("DB_PORT", "5432"),
		Path:   "/" + env("DB_NAME", "swecc"),
	}
	rabbit := fmt.Sprintf("amqp://%s@%s:%s/%s",
		url.UserPassword(env("KNOWLEDGE_RABBIT_USER", "guest"), env("KNOWLEDGE_RABBIT_PASS", "guest")),
		env("RABBIT_HOST", "swecc-rabbitmq-instance"), env("RABBIT_PORT", "5672"),
		url.PathEscape(env("RABBIT_VHOST", "/")))
	return Settings{
		DatabaseURL: database.String(),
		AMQPURL:     rabbit,
		Policy: CapturePolicy{
			WatchedChannels:   channels,
			MinimumMembership: time.Duration(membershipDays) * 24 * time.Hour,
			OptInWait:         time.Duration(optInHours) * time.Hour,
		},
	}, nil
}

func run() error {
	settings, err := LoadSettings()
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	pool, err := pgxpool.New(ctx, settings.DatabaseURL)
	if err != nil {
		return err
	}
	defer pool.Close()

	consumer := &Consumer{
		URL:        settings.AMQPURL,
		Capture:    CaptureService{Policy: settings.Policy, Store: MessageStore{pool}},
		RetryDelay: time.Second,
	}
	consuming := make(chan struct{})
	go func() {
		consumer.Run(ctx)
		close(consuming)
	}()

	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"consumer_connected": consumer.Connected(),
			"watched_channels":   len(settings.Policy.WatchedChannels),
		})
	})
	server := &http.Server{Addr: ":8012", Handler: mux, ReadHeaderTimeout: 5 * time.Second}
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

func main() {
	if err := run(); err != nil {
		slog.Error("stopped", "error", err)
		os.Exit(1)
	}
}
