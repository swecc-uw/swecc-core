package main

import (
	"crypto/sha256"
	"crypto/subtle"
	"log/slog"
	"net/http"
)

// requireKey lets a request through only if it carries the key the bot and
// this service share, as "Authorization: Bearer <key>". Other containers on the
// same network, some of which run code from outside, must not read what is here.
// Without a key configured every request is refused, so a missing setting closes
// the routes instead of opening them. Neither key is ever logged.
func requireKey(key string, next http.Handler) http.Handler {
	want := sha256.Sum256([]byte("Bearer " + key))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if key == "" {
			slog.Warn("refused a request: KNOWLEDGE_API_KEY is not set", "path", r.URL.Path)
			http.Error(w, "KNOWLEDGE_API_KEY is not set on the knowledge service", http.StatusServiceUnavailable)
			return
		}
		// Hashed first, so the comparison takes the same time for any length.
		got := sha256.Sum256([]byte(r.Header.Get("Authorization")))
		if subtle.ConstantTimeCompare(got[:], want[:]) != 1 {
			slog.Warn("refused a request without the right key", "path", r.URL.Path)
			http.Error(w, "the key is missing or wrong", http.StatusUnauthorized)
			return
		}
		next.ServeHTTP(w, r)
	})
}
