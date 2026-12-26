package main

import (
	"bytes"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const testKey = "a-key-for-tests"

// respond sends one request to the whole server, with the header unless empty.
func respond(server *http.Server, method, target, authorization string) *httptest.ResponseRecorder {
	request := httptest.NewRequest(method, target, nil)
	if authorization != "" {
		request.Header.Set("Authorization", authorization)
	}
	response := httptest.NewRecorder()
	server.Handler.ServeHTTP(response, request)
	return response
}

// Every route but /health. A path that does not exist is refused in the same
// way, so a route added later is covered without being listed here.
var keyedRoutes = []struct{ method, target string }{
	{http.MethodPost, "/ask"},
	{http.MethodGet, "/backfill/progress?channel_id=88421"},
	{http.MethodGet, "/moderation?author_id=4410"},
	{http.MethodGet, "/moderation/blocked"},
	{http.MethodGet, "/a-route-added-later"},
}

func TestRoutesAreRefusedWithoutTheRightKey(t *testing.T) {
	var log bytes.Buffer
	before := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&log, nil)))
	defer slog.SetDefault(before)

	server := httpServer(&Consumer{}, testSettings.Policy, emptyStore(t), AskService{}, testKey)
	for _, route := range keyedRoutes {
		for _, authorization := range []string{"", "Bearer", "Bearer ", "Bearer wrong-key", testKey, "Bearer " + testKey + "x"} {
			response := respond(server, route.method, route.target, authorization)
			expect(t, route.target+" with "+authorization, response.Code, http.StatusUnauthorized)
		}
	}
	for _, secret := range []string{testKey, "wrong-key"} {
		expect(t, secret+" is logged", strings.Contains(log.String(), secret), false)
	}
	response := respond(server, http.MethodGet, "/backfill/progress?channel_id=88421", "Bearer "+testKey)
	expect(t, "with the key", response.Code, http.StatusOK)
}

func TestRoutesAreClosedWhileNoKeyIsConfigured(t *testing.T) {
	server := httpServer(&Consumer{}, testSettings.Policy, emptyStore(t), AskService{}, "")
	for _, route := range keyedRoutes {
		for _, authorization := range []string{"", "Bearer", "Bearer "} {
			response := respond(server, route.method, route.target, authorization)
			expect(t, route.target+" with "+authorization, response.Code, http.StatusServiceUnavailable)
		}
	}
}

func TestHealthNeedsNoKey(t *testing.T) {
	consumer := &Consumer{}
	consumer.started.Store(true)
	for _, key := range []string{"", testKey} {
		server := httpServer(consumer, testSettings.Policy, MessageStore{}, AskService{}, key)
		expect(t, "health", respond(server, http.MethodGet, "/health", "").Code, http.StatusOK)
	}
}
