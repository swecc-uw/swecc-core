package main

import (
	"context"
	"log/slog"
	"strings"
	"sync/atomic"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
)

const (
	exchange = "swecc-bot-exchange"
	// Backfilled history has its own exchange: the bot logs every body that
	// passes through swecc-bot-exchange.
	backfillExchange = "swecc-knowledge-exchange"
	backfillKey      = "knowledge.backfill"
	queue            = "knowledge.discord-message"
)

var routingKeys = []string{
	"discord.message",
	"discord.message.edit",
	"discord.message.delete",
	"discord.channel.delete",
	"discord.knowledge.opt_out",
	"discord.knowledge.opt_in",
	"discord.member.leave",
	"discord.knowledge.block",
	"discord.knowledge.unblock",
}

// EventHandler is what the consumer hands parsed events to.
type EventHandler interface {
	Handle(ctx context.Context, event Event) (Outcome, error)
}

// Delivery is the part of an AMQP delivery the consumer uses.
type Delivery interface {
	Body() []byte
	Ack() error
	Nack(requeue bool) error
	Reject(requeue bool) error
}

type amqpDelivery struct{ delivery amqp.Delivery }

func (d amqpDelivery) Body() []byte              { return d.delivery.Body }
func (d amqpDelivery) Ack() error                { return d.delivery.Ack(false) }
func (d amqpDelivery) Nack(requeue bool) error   { return d.delivery.Nack(false, requeue) }
func (d amqpDelivery) Reject(requeue bool) error { return d.delivery.Reject(requeue) }

type Consumer struct {
	URL        string
	Handler    EventHandler
	RetryDelay time.Duration
	connected  atomic.Bool
}

func (c *Consumer) Connected() bool { return c.connected.Load() }

// Run consumes until ctx ends. amqp091-go does not reconnect by itself, so
// each lost connection starts a new session after RetryDelay.
func (c *Consumer) Run(ctx context.Context) {
	for ctx.Err() == nil {
		err := c.session(ctx)
		c.connected.Store(false)
		if ctx.Err() != nil {
			return
		}
		slog.Warn("lost RabbitMQ, reconnecting", "error", err)
		select {
		case <-ctx.Done():
		case <-time.After(c.RetryDelay):
		}
	}
}

func (c *Consumer) session(ctx context.Context) error {
	connection, err := amqp.Dial(c.URL)
	if err != nil {
		return err
	}
	defer connection.Close()
	channel, err := connection.Channel()
	if err != nil {
		return err
	}
	// One event at a time, so an opt-out is never overtaken by an older message.
	if err := channel.Qos(1, 0, false); err != nil {
		return err
	}
	// The bot declares this exchange too, so the arguments must match its: not durable.
	if err := channel.ExchangeDeclare(exchange, "topic", false, false, false, false, nil); err != nil {
		return err
	}
	if _, err := channel.QueueDeclare(queue, true, false, false, false, nil); err != nil {
		return err
	}
	for _, key := range routingKeys {
		if err := channel.QueueBind(queue, key, exchange, false, nil); err != nil {
			return err
		}
	}
	// Same queue, so backfilled messages and live events are still applied one at a time.
	if err := channel.ExchangeDeclare(backfillExchange, "topic", false, false, false, false, nil); err != nil {
		return err
	}
	if err := channel.QueueBind(queue, backfillKey, backfillExchange, false, nil); err != nil {
		return err
	}
	deliveries, err := channel.Consume(queue, "", false, false, false, false, nil)
	if err != nil {
		return err
	}
	c.connected.Store(true)
	slog.Info("consuming", "routing_keys", strings.Join(routingKeys, ", "), "exchange", exchange)
	closed := connection.NotifyClose(make(chan *amqp.Error, 1))
	for {
		select {
		case <-ctx.Done():
			return nil
		case err := <-closed:
			return err
		case delivery, open := <-deliveries:
			if !open {
				return <-closed
			}
			if err := c.OnDelivery(ctx, amqpDelivery{delivery}); err != nil {
				return err
			}
		}
	}
}

// OnDelivery applies one delivery and settles it. The error it returns is a
// failure to settle, which ends the session.
func (c *Consumer) OnDelivery(ctx context.Context, delivery Delivery) error {
	event, err := ParseEvent(delivery.Body())
	if err != nil {
		slog.Warn("dropping malformed event", "problems", strings.ReplaceAll(err.Error(), "\n", "; "))
		return delivery.Reject(false)
	}
	outcome, err := c.Handler.Handle(ctx, event)
	if err != nil {
		slog.Error("could not apply event", "event_type", event.Type(), "subject", event.Subject(), "error", err)
		select {
		case <-ctx.Done():
		case <-time.After(c.RetryDelay):
		}
		return delivery.Nack(true)
	}
	slog.Info("applied", "event_type", event.Type(), "subject", event.Subject(), "outcome", outcome.String())
	return delivery.Ack()
}
