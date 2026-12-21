package main

import (
	"encoding/json"
	"log/slog"
	"net/http"
	"strconv"
	"time"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

// BackfillStatus is what the bot reads before a backfill: whether the channel
// is captured at all, and where an earlier run stopped in it and its threads.
// It holds IDs and counts only, never message text.
type BackfillStatus struct {
	ChannelID      db.ChannelID      `json:"channel_id"`
	Watched        bool              `json:"watched"`
	StoredMessages int64             `json:"stored_messages"`
	Channels       []ChannelProgress `json:"channels"`
}

type ChannelProgress struct {
	ChannelID      db.ChannelID `json:"channel_id"`
	StartMessageID db.MessageID `json:"start_message_id"`
	LastMessageID  db.MessageID `json:"last_message_id"`
	UpdatedAt      time.Time    `json:"updated_at"`
}

func backfillProgressHandler(policy CapturePolicy, store MessageStore) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id, err := strconv.ParseInt(r.URL.Query().Get("channel_id"), 10, 64)
		if err != nil {
			http.Error(w, "channel_id must be a number", http.StatusBadRequest)
			return
		}
		channel := db.ChannelID(id)
		status := BackfillStatus{
			ChannelID: channel,
			Watched:   policy.Watches(channel, nil),
			Channels:  []ChannelProgress{},
		}
		rows, err := store.BackfillProgress(r.Context(), channel)
		if err == nil {
			status.StoredMessages, err = store.CountInChannel(r.Context(), channel)
		}
		if err != nil {
			slog.Error("could not read backfill progress", "channel", channel, "error", err)
			http.Error(w, "could not read backfill progress", http.StatusInternalServerError)
			return
		}
		for _, row := range rows {
			status.Channels = append(status.Channels,
				ChannelProgress{row.ChannelID, row.StartMessageID, row.LastMessageID, row.UpdatedAt})
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(status)
	})
}
