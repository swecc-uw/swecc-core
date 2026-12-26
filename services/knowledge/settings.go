package main

import (
	"fmt"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// Settings come from the environment. The names are shared with the other
// services through the root .env file.
type Settings struct {
	DatabaseURL string
	AMQPURL     string
	Policy      CapturePolicy
	// APIKey is what the bot must send to every route but /health; empty refuses all.
	APIKey    string
	AIURL     string
	AskLimits AskLimits
	// Longest question accepted, in characters.
	MaxQuestionRunes int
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

func watchedChannels() (map[db.ChannelID]struct{}, error) {
	channels := map[db.ChannelID]struct{}{}
	for part := range strings.SplitSeq(env("KNOWLEDGE_CHANNEL_IDS", ""), ",") {
		if part = strings.TrimSpace(part); part == "" {
			continue
		}
		id, err := strconv.ParseInt(part, 10, 64)
		if err != nil {
			return nil, fmt.Errorf("KNOWLEDGE_CHANNEL_IDS: %w", err)
		}
		channels[db.ChannelID(id)] = struct{}{}
	}
	return channels, nil
}

func LoadSettings() (Settings, error) {
	channels, err := watchedChannels()
	if err != nil {
		return Settings{}, err
	}
	membershipDays, err := envInt("KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS", 7)
	if err != nil {
		return Settings{}, err
	}
	optInHours, err := envInt("KNOWLEDGE_OPT_IN_WAIT_HOURS", 24)
	if err != nil {
		return Settings{}, err
	}
	ask := map[string]int{
		"KNOWLEDGE_ASK_COOLDOWN_SECONDS": 60,
		"KNOWLEDGE_ASK_MEMBER_DAILY":     20,
		"KNOWLEDGE_ASK_SERVER_DAILY":     300,
		"KNOWLEDGE_ASK_MAX_QUESTION":     300,
	}
	for key, fallback := range ask {
		if ask[key], err = envInt(key, fallback); err != nil {
			return Settings{}, err
		}
		if ask[key] < 1 {
			return Settings{}, fmt.Errorf("%s: must be at least 1", key)
		}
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
		APIKey:      strings.TrimSpace(env("KNOWLEDGE_API_KEY", "")),
		Policy: CapturePolicy{
			WatchedChannels:   channels,
			MinimumMembership: time.Duration(membershipDays) * 24 * time.Hour,
			OptInWait:         time.Duration(optInHours) * time.Hour,
		},
		AIURL: strings.TrimRight(env("AI_API_URL", "http://ai:8008"), "/"),
		AskLimits: AskLimits{
			Cooldown:    time.Duration(ask["KNOWLEDGE_ASK_COOLDOWN_SECONDS"]) * time.Second,
			MemberDaily: ask["KNOWLEDGE_ASK_MEMBER_DAILY"],
			ServerDaily: ask["KNOWLEDGE_ASK_SERVER_DAILY"],
		},
		MaxQuestionRunes: ask["KNOWLEDGE_ASK_MAX_QUESTION"],
	}, nil
}
