package swecc.knowledge;

import swecc.knowledge.Event.MemberLeft;
import swecc.knowledge.Event.MemberOptedIn;
import swecc.knowledge.Event.MemberOptedOut;
import swecc.knowledge.Event.MessageCreated;
import swecc.knowledge.Event.MessageDeleted;
import swecc.knowledge.Event.MessageEdited;

import tools.jackson.core.JacksonException;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeFormatterBuilder;
import java.time.format.DateTimeParseException;
import java.time.format.ResolverStyle;
import java.time.temporal.ChronoField;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Function;

/** Turns a message body into an {@link Event}, accepting only the event types handled here. */
public final class EventParser {

    private static final JsonMapper JSON =
            JsonMapper.builder().enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS).build();

    /** RFC 3339: seconds are required, and so is a zone ("Z" or an offset such as "+00:00"). */
    private static final DateTimeFormatter RFC_3339 =
            new DateTimeFormatterBuilder()
                    .append(DateTimeFormatter.ISO_LOCAL_DATE)
                    .appendLiteral('T')
                    .appendPattern("HH:mm:ss")
                    .optionalStart()
                    .appendFraction(ChronoField.NANO_OF_SECOND, 1, 9, true)
                    .optionalEnd()
                    .appendOffset("+HH:MM", "Z")
                    .toFormatter()
                    .withResolverStyle(ResolverStyle.STRICT);

    private EventParser() {}

    public static Event parse(byte[] body) throws MalformedEventException {
        JsonNode root;
        try {
            root = JSON.readTree(body);
        } catch (JacksonException notJson) {
            root = null;
        }
        if (root == null || !root.isObject()) {
            throw new MalformedEventException(List.of("body is not a JSON object"));
        }
        var payload = new Payload(root);
        Event event =
                switch (payload.string("event_type")) {
                    case null -> null; // a missing or non-string event_type is already noted
                    case "message" ->
                            new MessageCreated(
                                    payload.int64("message_id"),
                                    payload.int64("channel_id"),
                                    payload.nullableInt64("parent_channel_id"),
                                    payload.nullableInt64("reply_to_id"),
                                    payload.int64("discord_id"),
                                    payload.bool("author_is_bot"),
                                    payload.bool("author_verified"),
                                    payload.nullableTime("author_joined_at"),
                                    payload.string("content"),
                                    payload.time("created_at"));
                    case "message_edit" ->
                            new MessageEdited(
                                    payload.int64("message_id"),
                                    payload.int64("channel_id"),
                                    payload.string("content"),
                                    payload.time("edited_at"));
                    case "message_delete" ->
                            new MessageDeleted(
                                    payload.int64("message_id"), payload.int64("channel_id"));
                    case "knowledge_opt_out" ->
                            new MemberOptedOut(
                                    payload.int64("discord_id"), payload.time("requested_at"));
                    case "knowledge_opt_in" ->
                            new MemberOptedIn(
                                    payload.int64("discord_id"), payload.time("requested_at"));
                    case "member_leave" -> new MemberLeft(payload.int64("discord_id"));
                    default -> {
                        payload.problems.add("event_type: not handled here");
                        yield null;
                    }
                };
        if (!payload.problems.isEmpty()) {
            throw new MalformedEventException(payload.problems);
        }
        return event;
    }

    /**
     * Reads fields and remembers every problem, so a rejected event is logged with all of its
     * faults and none of its content. A field with a problem reads as 0, false or null.
     */
    private static final class Payload {
        private final JsonNode fields;
        private final List<String> problems = new ArrayList<>();

        Payload(JsonNode fields) {
            this.fields = fields;
        }

        long int64(String key) {
            Long value = required(key, Payload::asInt64);
            return value == null ? 0 : value;
        }

        Long nullableInt64(String key) {
            return nullable(key, Payload::asInt64);
        }

        boolean bool(String key) {
            return Boolean.TRUE.equals(
                    required(key, node -> node.isBoolean() ? node.booleanValue() : null));
        }

        String string(String key) {
            return required(key, node -> node.isString() ? node.stringValue() : null);
        }

        OffsetDateTime time(String key) {
            return required(key, Payload::asTime);
        }

        OffsetDateTime nullableTime(String key) {
            return nullable(key, Payload::asTime);
        }

        /** {@code read} returns null when the value has the wrong type. */
        private <T> T required(String key, Function<JsonNode, T> read) {
            JsonNode node = fields.get(key);
            if (node == null) {
                problems.add(key + ": missing");
                return null;
            }
            if (node.isNull()) {
                problems.add(key + ": must not be null");
                return null;
            }
            T value = read.apply(node);
            if (value == null) {
                problems.add(key + ": wrong type");
            }
            return value;
        }

        /** Still requires the key: a bot too old to send it is not trusted. */
        private <T> T nullable(String key, Function<JsonNode, T> read) {
            JsonNode node = fields.get(key);
            return node != null && node.isNull() ? null : required(key, read);
        }

        private static Long asInt64(JsonNode node) {
            return node.isIntegralNumber() && node.canConvertToLong() ? node.longValue() : null;
        }

        private static OffsetDateTime asTime(JsonNode node) {
            if (!node.isString()) {
                return null;
            }
            try {
                return OffsetDateTime.parse(node.stringValue(), RFC_3339);
            } catch (DateTimeParseException notRfc3339) {
                return null;
            }
        }
    }
}
