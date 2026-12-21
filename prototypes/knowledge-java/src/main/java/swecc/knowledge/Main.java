package swecc.knowledge;

import java.io.IOException;
import java.time.Duration;

/**
 * Prototype of services/knowledge in plain Java: the same events, policy, SQL and /health reply.
 * Migrations and the admin CLI stay in the Python service.
 */
public final class Main {

    private static final int PORT = 8012;
    private static final Duration RETRY_DELAY = Duration.ofSeconds(1);
    private static final Duration SHUTDOWN_GRACE = Duration.ofSeconds(5);

    private Main() {}

    public static void main(String[] args) throws InterruptedException {
        try {
            run(Settings.load(System.getenv()));
        } catch (IllegalArgumentException | IOException failure) {
            Log.error("stopped", "error", failure.getMessage());
            System.exit(1);
        }
    }

    private static void run(Settings settings) throws IOException, InterruptedException {
        var database = settings.database();
        var store = new MessageStore(database.url(), database.user(), database.password());
        var consumer =
                new Consumer(
                        settings.rabbit(),
                        new CaptureService(settings.policy(), store),
                        RETRY_DELAY);
        var health =
                HealthServer.start(
                        PORT, consumer::connected, settings.policy().watchedChannels().size());

        // SIGTERM runs this hook, and the JVM exits as soon as it returns, so it waits for the
        // main thread to close everything.
        Thread mainThread = Thread.currentThread();
        Runtime.getRuntime()
                .addShutdownHook(
                        new Thread(() -> {
                            consumer.stop();
                            try {
                                mainThread.join(SHUTDOWN_GRACE);
                            } catch (InterruptedException interrupted) {
                                Thread.currentThread().interrupt();
                            }
                        }));

        consumer.run();
        health.stop();
        store.close();
    }
}
