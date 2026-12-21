package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"

	"github.com/swecc-uw/swecc-core/services/knowledge/db"
)

type recordedDelivery struct {
	body    string
	settled []string
}

func (d *recordedDelivery) Body() []byte { return []byte(d.body) }

func (d *recordedDelivery) Ack() error {
	d.settled = append(d.settled, "ack")
	return nil
}

func (d *recordedDelivery) Nack(requeue bool) error {
	d.settled = append(d.settled, "nack requeue="+map[bool]string{true: "true", false: "false"}[requeue])
	return nil
}

func (d *recordedDelivery) Reject(requeue bool) error {
	d.settled = append(d.settled, "reject requeue="+map[bool]string{true: "true", false: "false"}[requeue])
	return nil
}

type recordingHandler struct {
	fails bool
	seen  []Event
}

func (h *recordingHandler) Handle(_ context.Context, event Event) (Outcome, error) {
	h.seen = append(h.seen, event)
	if h.fails {
		return nil, errors.New("database unavailable")
	}
	return Deleted, nil
}

func deliver(t *testing.T, handler *recordingHandler, body string) []string {
	t.Helper()
	delivery := &recordedDelivery{body: body}
	consumer := &Consumer{Handler: handler}
	if err := consumer.OnDelivery(t.Context(), delivery); err != nil {
		t.Fatal(err)
	}
	return delivery.settled
}

func TestValidEventReachesTheHandlerAndIsAcknowledged(t *testing.T) {
	handler := &recordingHandler{}
	settled := deliver(t, handler, botDelete)
	expect(t, "handled", slices.Equal(handler.seen, []Event{deleted()}), true)
	expect(t, "settled", slices.Equal(settled, []string{"ack"}), true)
}

func TestMalformedEventIsDroppedWithoutReachingTheHandler(t *testing.T) {
	handler := &recordingHandler{}
	settled := deliver(t, handler, `{"event_type": "message"}`)
	expect(t, "handled", len(handler.seen), 0)
	expect(t, "settled", slices.Equal(settled, []string{"reject requeue=false"}), true)
}

func TestEventIsRequeuedWhenItCannotBeApplied(t *testing.T) {
	settled := deliver(t, &recordingHandler{fails: true}, botDelete)
	expect(t, "settled", slices.Equal(settled, []string{"nack requeue=true"}), true)
}

// eventually waits for the consumer to catch up with what was published.
func eventually(t *testing.T, what string, condition func() bool) {
	t.Helper()
	for range 200 {
		if condition() {
			return
		}
		time.Sleep(25 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for %s", what)
}

func TestEventsPublishedByTheBotReachTheDatabase(t *testing.T) {
	store := emptyStore(t)
	consumer := &Consumer{
		URL:        testSettings.AMQPURL,
		Handler:    CaptureService{Policy: testSettings.Policy, Store: store},
		RetryDelay: 50 * time.Millisecond,
	}
	ctx, stop := context.WithCancel(t.Context())
	finished := make(chan struct{})
	go func() {
		consumer.Run(ctx)
		close(finished)
	}()
	t.Cleanup(func() {
		stop()
		<-finished
	})
	eventually(t, "the consumer to connect", consumer.Connected)

	bot, err := amqp.Dial(testSettings.AMQPURL)
	if err != nil {
		t.Fatal(err)
	}
	defer bot.Close()
	channel, err := bot.Channel()
	if err != nil {
		t.Fatal(err)
	}
	publishTo := func(exchange, routingKey, body string) {
		t.Helper()
		message := amqp.Publishing{Body: []byte(body)}
		if err := channel.PublishWithContext(ctx, exchange, routingKey, false, false, message); err != nil {
			t.Fatal(err)
		}
	}
	publish := func(routingKey, body string) {
		t.Helper()
		publishTo(exchange, routingKey, body)
	}
	content := func(id db.MessageID) string {
		if row := stored(t, store, id); row != nil {
			return row.Content
		}
		return ""
	}

	publish("discord.message", botMessage)
	eventually(t, "the message", func() bool { return content(messageID) == "got my invite 9 days after" })

	publish("discord.message.edit", botEdit)
	eventually(t, "the edit", func() bool { return content(messageID) == "9 days" })

	publish("discord.message.delete", botDelete)
	eventually(t, "the delete", func() bool { return stored(t, store, messageID) == nil })

	// A deleted message stays deleted even if it is delivered again.
	another := strings.Replace(botMessage, fmt.Sprint(messageID), "1295550012399", 1)
	publish("discord.message", botMessage)
	publish("discord.message", another)
	eventually(t, "another message", func() bool { return stored(t, store, 1295550012399) != nil })
	expect(t, "deleted message", stored(t, store, messageID), nil)
	publish("discord.knowledge.opt_out", botOptOut)
	eventually(t, "the opt-out purge", func() bool { return stored(t, store, 1295550012399) == nil })

	// The opted-out member posts again, then someone else does. Events are
	// applied in order, so once the second is stored the first was skipped.
	fromSomeoneElse := `{"discord_id": 4401, "channel_id": 88421, "content": "same here",
		"event_type": "message", "message_id": 7, "created_at": "2026-10-14T23:00:00+00:00",
		"parent_channel_id": null, "in_private_thread": false, "reply_to_id": null, "author_is_bot": false,
		"author_verified": true, "author_joined_at": "2025-09-01T00:00:00+00:00"}`
	publish("discord.message", botMessage)
	publish("discord.message", "not json")
	publish("discord.message", fromSomeoneElse)
	eventually(t, "the other member's message", func() bool { return stored(t, store, 7) != nil })
	expect(t, "opted-out member's message", stored(t, store, messageID), nil)

	// A backfill arrives on its own exchange and lands in the same queue: the
	// history message is stored, then the checkpoint behind it is saved.
	fromHistory := strings.NewReplacer(`"message_id": 1295550012345`, `"message_id": 5`,
		`"discord_id": 4410`, `"discord_id": 4401`).Replace(botBackfillMessage)
	publishTo(backfillExchange, backfillKey, fromHistory)
	publishTo(backfillExchange, backfillKey, botCheckpoint)
	eventually(t, "the checkpoint", func() bool {
		rows, err := store.BackfillProgress(ctx, watchedChannel)
		return err == nil && len(rows) == 1 && rows[0].LastMessageID == messageID
	})
	expect(t, "history message", content(5), "got my invite 9 days after")

	response := httptest.NewRecorder()
	httpServer(consumer, testSettings.Policy, store, AskService{}).Handler.
		ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/health", nil))
	var health Health
	if err := json.Unmarshal(response.Body.Bytes(), &health); err != nil {
		t.Fatal(err)
	}
	expect(t, "health", health, Health{ConsumerConnected: true, WatchedChannels: 1})

	publish("discord.channel.delete", botChannelDelete)
	eventually(t, "the channel purge", func() bool { return stored(t, store, 7) == nil })
}
