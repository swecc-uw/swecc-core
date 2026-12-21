package swecc.knowledge;

import java.time.Duration;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;

/** Configuration from the environment, with the same names and defaults as the Python service. */
public record Settings(Database database, Rabbit rabbit, CapturePolicy policy) {

    public record Database(String url, String user, String password) {}

    public record Rabbit(String host, int port, String virtualHost, String user, String password) {}

    /** Throws {@link IllegalArgumentException} naming the variable that cannot be read. */
    public static Settings load(Map<String, String> env) {
        var database =
                new Database(
                        "jdbc:postgresql://%s:%s/%s"
                                .formatted(
                                        env.getOrDefault("DB_HOST", "swecc-db-instance"),
                                        env.getOrDefault("DB_PORT", "5432"),
                                        env.getOrDefault("DB_NAME", "swecc")),
                        env.getOrDefault("DB_USER", "swecc"),
                        env.getOrDefault("DB_PASSWORD", "swecc_dev_password"));
        var rabbit =
                new Rabbit(
                        env.getOrDefault("RABBIT_HOST", "swecc-rabbitmq-instance"),
                        integer(env, "RABBIT_PORT", 5672),
                        env.getOrDefault("RABBIT_VHOST", "/"),
                        env.getOrDefault("KNOWLEDGE_RABBIT_USER", "guest"),
                        env.getOrDefault("KNOWLEDGE_RABBIT_PASS", "guest"));
        var policy =
                new CapturePolicy(
                        channelIds(env.getOrDefault("KNOWLEDGE_CHANNEL_IDS", "")),
                        Duration.ofDays(integer(env, "KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS", 7)),
                        Duration.ofHours(integer(env, "KNOWLEDGE_OPT_IN_WAIT_HOURS", 24)));
        return new Settings(database, rabbit, policy);
    }

    private static Set<Long> channelIds(String commaSeparated) {
        Set<Long> ids = new HashSet<>();
        for (String part : commaSeparated.split(",")) {
            if (!part.isBlank()) {
                ids.add(parse("KNOWLEDGE_CHANNEL_IDS", part.strip(), Long::valueOf));
            }
        }
        return Set.copyOf(ids);
    }

    private static int integer(Map<String, String> env, String key, int fallback) {
        String value = env.get(key);
        return value == null ? fallback : parse(key, value, Integer::valueOf);
    }

    private static <T> T parse(String key, String value, Function<String, T> parser) {
        try {
            return parser.apply(value);
        } catch (NumberFormatException notANumber) {
            throw new IllegalArgumentException(key + ": " + notANumber.getMessage());
        }
    }
}
