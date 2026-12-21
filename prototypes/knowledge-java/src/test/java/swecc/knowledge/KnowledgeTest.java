package swecc.knowledge;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertThrows;

import static java.nio.charset.StandardCharsets.UTF_8;

import org.junit.jupiter.api.Test;

import swecc.knowledge.CapturePolicy.Verdict;
import swecc.knowledge.Event.MemberLeft;
import swecc.knowledge.Event.MemberOptedIn;
import swecc.knowledge.Event.MemberOptedOut;
import swecc.knowledge.Event.MessageCreated;
import swecc.knowledge.Event.MessageDeleted;
import swecc.knowledge.Event.MessageEdited;

import java.time.Duration;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.Map;
import java.util.Set;

class KnowledgeTest {

    private static final String BOT_MESSAGE =
            """
            {"discord_id": 4410, "channel_id": 88421, "content": "got my invite 9 days after",
             "event_type": "message", "message_id": 1295550012345,
             "created_at": "2026-10-14T21:07:44+00:00", "parent_channel_id": null,
             "reply_to_id": null, "author_is_bot": false, "author_verified": true,
             "author_joined_at": "2025-09-01T00:00:00+00:00"}\
            """;

    private static final OffsetDateTime POSTED =
            OffsetDateTime.of(2026, 10, 14, 21, 7, 44, 0, ZoneOffset.UTC);
    private static final OffsetDateTime JOINED = POSTED.minusDays(400);
    private static final long WATCHED = 88421;

    private static MessageCreated message(
            long channelId,
            Long parentChannelId,
            boolean authorIsBot,
            boolean authorVerified,
            OffsetDateTime authorJoinedAt,
            String content) {
        return new MessageCreated(
                1,
                channelId,
                parentChannelId,
                null,
                4410,
                authorIsBot,
                authorVerified,
                authorJoinedAt,
                content,
                POSTED);
    }

    private static Event parse(String body) throws MalformedEventException {
        return EventParser.parse(body.getBytes(UTF_8));
    }

    @Test
    void botPayloadsBecomeEvents() throws MalformedEventException {
        Map<String, Class<? extends Event>> payloads =
                Map.of(
                        BOT_MESSAGE,
                        MessageCreated.class,
                        """
                        {"message_id": 1, "channel_id": 2, "content": "9 days",
                         "edited_at": "2026-10-14T22:00:00+00:00", "event_type": "message_edit"}\
                        """,
                        MessageEdited.class,
                        """
                        {"message_id": 1, "channel_id": 2, "event_type": "message_delete"}\
                        """,
                        MessageDeleted.class,
                        """
                        {"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00",
                         "event_type": "knowledge_opt_out"}\
                        """,
                        MemberOptedOut.class,
                        """
                        {"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00",
                         "event_type": "knowledge_opt_in"}\
                        """,
                        MemberOptedIn.class,
                        """
                        {"discord_id": 4410, "event_type": "member_leave"}\
                        """,
                        MemberLeft.class);
        for (var payload : payloads.entrySet()) {
            assertInstanceOf(payload.getValue(), parse(payload.getKey()));
        }
        var message = (MessageCreated) parse(BOT_MESSAGE);
        assertEquals(1295550012345L, message.messageId());
        assertEquals(4410L, message.authorId());
    }

    @Test
    void payloadsTheServiceCannotTrustAreRejected() {
        Map<String, String> payloads =
                Map.of(
                        "message from a bot that predates the new fields",
                        """
                        {"discord_id": 4410, "channel_id": 88421, "content": "hi",
                         "event_type": "message"}\
                        """,
                        "unrelated event type",
                        BOT_MESSAGE.replaceFirst("\"message\"", "\"reaction_add\""),
                        "timestamp without a zone",
                        BOT_MESSAGE.replaceFirst("21:07:44\\+00:00", "21:07:44"),
                        "opt-out that names no member",
                        """
                        {"event_type": "knowledge_opt_out"}\
                        """,
                        "not an object",
                        "[1, 2]");
        for (var payload : payloads.entrySet()) {
            assertThrows(
                    MalformedEventException.class,
                    () -> parse(payload.getValue()),
                    payload.getKey());
        }
    }

    @Test
    void policyJudgesInOrder() {
        var policy = new CapturePolicy(Set.of(WATCHED), Duration.ofDays(7), Duration.ofHours(24));
        Map<Verdict, MessageCreated> cases =
                Map.of(
                        Verdict.ELIGIBLE, message(WATCHED, null, false, true, JOINED, "hello"),
                        Verdict.CHANNEL_NOT_WATCHED, message(5, null, false, true, JOINED, "hello"),
                        Verdict.AUTHOR_IS_BOT, message(WATCHED, null, true, true, JOINED, "hello"),
                        Verdict.AUTHOR_NOT_VERIFIED,
                                message(WATCHED, null, false, false, JOINED, "hello"),
                        Verdict.AUTHOR_TOO_NEW,
                                message(WATCHED, null, false, true, POSTED.minusDays(2), "hello"),
                        Verdict.EMPTY_CONTENT, message(WATCHED, null, false, true, JOINED, "  \n"));
        for (var expected : cases.entrySet()) {
            assertEquals(expected.getKey(), policy.judge(expected.getValue()));
        }
        assertEquals(
                Verdict.ELIGIBLE,
                policy.judge(message(5, WATCHED, false, true, JOINED, "hello")),
                "thread under a watched channel");
        assertEquals(
                Verdict.AUTHOR_TOO_NEW,
                policy.judge(message(WATCHED, null, false, true, null, "hello")),
                "unknown join date");
    }
}
