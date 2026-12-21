package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"time"
)

const maxAskBody = 64 << 10

// askHandler serves POST /ask for the bot. Like the other services' internal
// routes it has no login of its own: it must only be reachable from inside
// the services' network. The log line carries who asked and how it went, and
// never the question or the answer.
func askHandler(ask AskService) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		started := time.Now()
		var request AskRequest
		body := http.MaxBytesReader(w, r.Body, maxAskBody)
		if err := json.NewDecoder(body).Decode(&request); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "the body is not a valid ask request"})
			return
		}
		response, err := ask.Ask(r.Context(), request)
		status, outcome := http.StatusOK, string(response.Status)
		switch {
		case errors.Is(err, ErrBadQuestion):
			status, outcome = http.StatusBadRequest, "bad_question"
		case errors.Is(err, ErrNoAnswer):
			status, outcome = http.StatusBadGateway, "no_answer"
		case err != nil:
			status, outcome = http.StatusInternalServerError, "failed"
		}
		log := slog.With("asker", request.AskerID, "outcome", outcome,
			"sources", len(response.Sources), "seconds", time.Since(started).Seconds())
		if err != nil {
			log.Error("ask", "error", err)
			writeJSON(w, status, map[string]string{"error": outcome})
			return
		}
		log.Info("ask")
		writeJSON(w, status, response)
	}
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

// AIAnswerer asks the ai service, which holds the model key and picks the model.
type AIAnswerer struct {
	URL    string
	Client *http.Client
}

func (a AIAnswerer) Answer(ctx context.Context, system, prompt string) (string, error) {
	body, err := json.Marshal(map[string]string{"system": system, "prompt": prompt})
	if err != nil {
		return "", err
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, a.URL+"/knowledge/answer", bytes.NewReader(body))
	if err != nil {
		return "", err
	}
	request.Header.Set("Content-Type", "application/json")
	response, err := a.Client.Do(request)
	if err != nil {
		return "", err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return "", fmt.Errorf("the ai service answered %s", response.Status)
	}
	var reply struct {
		Answer string `json:"answer"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 1<<20)).Decode(&reply); err != nil {
		return "", err
	}
	if reply.Answer == "" {
		return "", errors.New("the ai service sent an empty answer")
	}
	return reply.Answer, nil
}
