package swecc.knowledge;

import com.rabbitmq.client.BuiltinExchangeType;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Connection;
import com.rabbitmq.client.ConnectionFactory;
import com.rabbitmq.client.Delivery;

import java.io.IOException;
import java.sql.SQLException;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** Consumes the bot's events, one at a time, and reconnects whenever RabbitMQ goes away. */
public final class Consumer {

    static final String EXCHANGE = "swecc-bot-exchange";
    static final String QUEUE = "knowledge.discord-message";
    static final List<String> ROUTING_KEYS =
            List.of(
                    "discord.message",
                    "discord.message.edit",
                    "discord.message.delete",
                    "discord.knowledge.opt_out",
                    "discord.knowledge.opt_in",
                    "discord.member.leave");

    private final ConnectionFactory factory;
    private final CaptureService capture;
    private final Duration retryDelay;
    private final CountDownLatch stopRequested = new CountDownLatch(1);
    private volatile Connection connection;
    private volatile boolean connected;

    public Consumer(Settings.Rabbit rabbit, CaptureService capture, Duration retryDelay) {
        this.factory = connectionFactory(rabbit);
        this.capture = capture;
        this.retryDelay = retryDelay;
    }

    public boolean connected() {
        return connected;
    }

    /** Consumes until {@link #stop()} is called. */
    public void run() throws InterruptedException {
        while (!stopping()) {
            String lost;
            try {
                lost = consumeUntilClosed();
            } catch (IOException | TimeoutException | RuntimeException failure) {
                lost = String.valueOf(failure);
            } finally {
                connected = false;
            }
            if (stopping()) {
                return;
            }
            Log.warn("lost RabbitMQ, reconnecting", "error", lost);
            stopRequested.await(retryDelay.toMillis(), TimeUnit.MILLISECONDS);
        }
    }

    public void stop() {
        stopRequested.countDown();
        Connection current = connection;
        if (current != null) {
            current.abort(1000);
        }
    }

    /**
     * The client's automatic recovery is switched off: it does not cover a failed first connect,
     * and one reconnect loop that handles every case is easier to follow.
     */
    private static ConnectionFactory connectionFactory(Settings.Rabbit rabbit) {
        var factory = new ConnectionFactory();
        factory.setHost(rabbit.host());
        factory.setPort(rabbit.port());
        factory.setVirtualHost(rabbit.virtualHost());
        factory.setUsername(rabbit.user());
        factory.setPassword(rabbit.password());
        factory.setAutomaticRecoveryEnabled(false);
        factory.setTopologyRecoveryEnabled(false);
        return factory;
    }

    private boolean stopping() {
        return stopRequested.getCount() == 0;
    }

    /** Returns why consuming ended. */
    private String consumeUntilClosed() throws IOException, TimeoutException {
        Connection opened = factory.newConnection("knowledge");
        connection = opened;
        try {
            if (stopping()) {
                return "stopping";
            }
            Channel channel = opened.createChannel();
            var ended = new CompletableFuture<String>();
            channel.addShutdownListener(cause -> ended.complete(cause.getMessage()));
            channel.basicQos(1);
            channel.exchangeDeclare(EXCHANGE, BuiltinExchangeType.TOPIC, false);
            channel.queueDeclare(QUEUE, true, false, false, null);
            for (String key : ROUTING_KEYS) {
                channel.queueBind(QUEUE, EXCHANGE, key);
            }
            channel.basicConsume(
                    QUEUE,
                    false,
                    (tag, delivery) -> onDelivery(channel, delivery),
                    tag -> ended.complete("consumer cancelled by the broker"));
            connected = true;
            Log.info(
                    "consuming",
                    "routing_keys",
                    String.join(", ", ROUTING_KEYS),
                    "exchange",
                    EXCHANGE);
            return ended.join();
        } finally {
            opened.abort();
            connection = null;
        }
    }

    private void onDelivery(Channel channel, Delivery delivery) throws IOException {
        long tag = delivery.getEnvelope().getDeliveryTag();
        Event event;
        try {
            event = EventParser.parse(delivery.getBody());
        } catch (MalformedEventException malformed) {
            Log.warn("dropping malformed event", "problems", malformed.getMessage());
            channel.basicReject(tag, false);
            return;
        }
        try {
            String outcome = capture.handle(event);
            Log.info(
                    "applied",
                    "event_type",
                    event.type(),
                    "subject",
                    event.subject(),
                    "outcome",
                    outcome);
            channel.basicAck(tag, false);
        } catch (SQLException failure) {
            Log.error(
                    "could not apply event",
                    "event_type",
                    event.type(),
                    "subject",
                    event.subject(),
                    "error",
                    failure.getMessage());
            pause();
            channel.basicNack(tag, false, true);
        }
    }

    private void pause() {
        try {
            Thread.sleep(retryDelay);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }
}
