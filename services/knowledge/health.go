package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"time"
)

const healthAddress = ":8012"

type Health struct {
	ConsumerConnected bool `json:"consumer_connected"`
	WatchedChannels   int  `json:"watched_channels"`
}

// healthServer answers 503 until the consumer has reached its queue once, so a
// release with a wrong RabbitMQ setting is not taken for a working one. Losing
// RabbitMQ later keeps the 200: the consumer reconnects by itself, a restart
// would not help, and consumer_connected tells the current state.
func healthServer(consumer *Consumer, policy CapturePolicy, store MessageStore) *http.Server {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if !consumer.Started() {
			w.WriteHeader(http.StatusServiceUnavailable)
		}
		_ = json.NewEncoder(w).Encode(Health{consumer.Connected(), len(policy.WatchedChannels)})
	})
	mux.Handle("GET /backfill/progress", backfillProgressHandler(policy, store))
	return &http.Server{Addr: healthAddress, Handler: mux, ReadHeaderTimeout: 5 * time.Second}
}

// checkHealth is the container health check: the image has no shell or curl,
// so the binary asks its own running copy.
func checkHealth(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://127.0.0.1"+healthAddress+"/health", nil)
	if err != nil {
		return err
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("health check answered %s", response.Status)
	}
	return nil
}
