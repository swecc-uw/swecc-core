package swecc.knowledge;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.function.BooleanSupplier;

/** Serves {@code GET /health} with the same JSON object as the Python service. */
final class HealthServer {

    private final HttpServer server;
    private final BooleanSupplier consumerConnected;
    private final int watchedChannels;

    private HealthServer(
            HttpServer server, BooleanSupplier consumerConnected, int watchedChannels) {
        this.server = server;
        this.consumerConnected = consumerConnected;
        this.watchedChannels = watchedChannels;
    }

    static HealthServer start(int port, BooleanSupplier consumerConnected, int watchedChannels)
            throws IOException {
        var health =
                new HealthServer(
                        HttpServer.create(new InetSocketAddress(port), 0),
                        consumerConnected,
                        watchedChannels);
        health.server.createContext("/health", health::respond);
        health.server.start();
        return health;
    }

    void stop() {
        server.stop(0);
    }

    private void respond(HttpExchange exchange) throws IOException {
        try (exchange) {
            if (!exchange.getRequestURI().getPath().equals("/health")) {
                exchange.sendResponseHeaders(404, -1);
            } else if (!exchange.getRequestMethod().equals("GET")) {
                exchange.getResponseHeaders().set("Allow", "GET");
                exchange.sendResponseHeaders(405, -1);
            } else {
                byte[] body =
                        "{\"consumer_connected\":%b,\"watched_channels\":%d}\n"
                                .formatted(consumerConnected.getAsBoolean(), watchedChannels)
                                .getBytes(StandardCharsets.UTF_8);
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        }
    }
}
