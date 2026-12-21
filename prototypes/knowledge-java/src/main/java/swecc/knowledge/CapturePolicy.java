package swecc.knowledge;

import swecc.knowledge.Event.MessageCreated;

import java.time.Duration;
import java.util.Locale;
import java.util.Set;

/** Decides whether a new message may be stored, checking in a fixed order. */
public record CapturePolicy(
        Set<Long> watchedChannels, Duration minimumMembership, Duration optInWait) {

    public enum Verdict {
        ELIGIBLE,
        CHANNEL_NOT_WATCHED,
        AUTHOR_IS_BOT,
        AUTHOR_NOT_VERIFIED,
        AUTHOR_TOO_NEW,
        EMPTY_CONTENT,
        AUTHOR_OPTED_OUT;

        /** The word the Python service logs, such as {@code author_too_new}. */
        public String label() {
            return name().toLowerCase(Locale.ROOT);
        }
    }

    public Verdict judge(MessageCreated message) {
        if (!watches(message)) {
            return Verdict.CHANNEL_NOT_WATCHED;
        }
        if (message.authorIsBot()) {
            return Verdict.AUTHOR_IS_BOT;
        }
        if (!message.authorVerified()) {
            return Verdict.AUTHOR_NOT_VERIFIED;
        }
        if (!memberLongEnough(message)) {
            return Verdict.AUTHOR_TOO_NEW;
        }
        if (message.content().isBlank()) {
            return Verdict.EMPTY_CONTENT;
        }
        return Verdict.ELIGIBLE;
    }

    private boolean watches(MessageCreated message) {
        return watchedChannels.contains(message.channelId())
                || (message.parentChannelId() != null
                        && watchedChannels.contains(message.parentChannelId()));
    }

    private boolean memberLongEnough(MessageCreated message) {
        return message.authorJoinedAt() != null
                && Duration.between(message.authorJoinedAt(), message.createdAt())
                                .compareTo(minimumMembership)
                        >= 0;
    }
}
