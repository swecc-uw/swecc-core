package swecc.knowledge;

import java.time.OffsetDateTime;

/** One message the bot published to swecc-bot-exchange. */
public sealed interface Event {

    /** The {@code event_type} the bot sent. */
    String type();

    /** What the event is about, for logs: never the message content. */
    String subject();

    /** {@code parentChannelId}, {@code replyToId} and {@code authorJoinedAt} may be null. */
    record MessageCreated(
            long messageId,
            long channelId,
            Long parentChannelId,
            Long replyToId,
            long authorId,
            boolean authorIsBot,
            boolean authorVerified,
            OffsetDateTime authorJoinedAt,
            String content,
            OffsetDateTime createdAt)
            implements Event {
        @Override
        public String type() {
            return "message";
        }

        @Override
        public String subject() {
            return "message " + messageId;
        }
    }

    record MessageEdited(long messageId, long channelId, String content, OffsetDateTime editedAt)
            implements Event {
        @Override
        public String type() {
            return "message_edit";
        }

        @Override
        public String subject() {
            return "message " + messageId;
        }
    }

    record MessageDeleted(long messageId, long channelId) implements Event {
        @Override
        public String type() {
            return "message_delete";
        }

        @Override
        public String subject() {
            return "message " + messageId;
        }
    }

    record MemberOptedOut(long authorId, OffsetDateTime requestedAt) implements Event {
        @Override
        public String type() {
            return "knowledge_opt_out";
        }

        @Override
        public String subject() {
            return "member " + authorId;
        }
    }

    record MemberOptedIn(long authorId, OffsetDateTime requestedAt) implements Event {
        @Override
        public String type() {
            return "knowledge_opt_in";
        }

        @Override
        public String subject() {
            return "member " + authorId;
        }
    }

    record MemberLeft(long authorId) implements Event {
        @Override
        public String type() {
            return "member_leave";
        }

        @Override
        public String subject() {
            return "member " + authorId;
        }
    }
}
