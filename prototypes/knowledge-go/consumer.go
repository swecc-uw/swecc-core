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
	queue    = "knowledge.discord-message"
)

var routingKeys = []string{
	"discord.message",
	"discord.message.edit",
	"discord.message.delete",
	"discord.knowledge.opt_out",
	"discord.knowledge.opt_in",
	"discord.member.leave",
}

type Consumer struct {
	URL        string
	Capture    CaptureService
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
	if err := channel.Qos(1, 0, false); err != nil {
		return err
	}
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
			if err := c.onDelivery(ctx, delivery); err != nil {
				return err
			}
		}
	}
}

func (c *Consumer) onDelivery(ctx context.Context, delivery amqp.Delivery) error {
	event, err := ParseEvent(delivery.Body)
	if err != nil {
		slog.Warn("dropping malformed event", "problems", strings.ReplaceAll(err.Error(), "\n", "; "))
		return delivery.Reject(false)
	}
	outcome, err := c.Capture.Handle(ctx, event)
	if err != nil {
		slog.Error("could not apply event", "event_type", event.Type(), "subject", event.Subject(), "error", err)
		time.Sleep(c.RetryDelay)
		return delivery.Nack(false, true)
	}
	slog.Info("applied", "event_type", event.Type(), "subject", event.Subject(), "outcome", outcome)
	return delivery.Ack(false)
}
