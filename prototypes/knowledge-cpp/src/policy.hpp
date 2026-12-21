#pragma once

#include <chrono>
#include <cstdint>
#include <string_view>
#include <unordered_set>

#include "events.hpp"

namespace knowledge {

enum class Verdict {
    Eligible,
    ChannelNotWatched,
    AuthorIsBot,
    AuthorNotVerified,
    AuthorTooNew,
    EmptyContent,
    AuthorOptedOut,
};

constexpr std::string_view to_string(Verdict verdict) {
    switch (verdict) {
        case Verdict::Eligible: return "eligible";
        case Verdict::ChannelNotWatched: return "channel_not_watched";
        case Verdict::AuthorIsBot: return "author_is_bot";
        case Verdict::AuthorNotVerified: return "author_not_verified";
        case Verdict::AuthorTooNew: return "author_too_new";
        case Verdict::EmptyContent: return "empty_content";
        case Verdict::AuthorOptedOut: return "author_opted_out";
    }
    return "unknown";
}

struct CapturePolicy {
    std::unordered_set<std::int64_t> watched_channels;
    std::chrono::hours minimum_membership{24 * 7};
    std::chrono::hours opt_in_wait{24};

    Verdict judge(const MessageCreated& event) const {
        if (!watches(event)) return Verdict::ChannelNotWatched;
        if (event.author_is_bot) return Verdict::AuthorIsBot;
        if (!event.author_verified) return Verdict::AuthorNotVerified;
        if (!member_long_enough(event)) return Verdict::AuthorTooNew;
        if (event.content.find_first_not_of(" \t\n\r\f\v") == std::string::npos) {
            return Verdict::EmptyContent;
        }
        return Verdict::Eligible;
    }

  private:
    bool watches(const MessageCreated& event) const {
        return watched_channels.contains(event.channel_id) ||
               (event.parent_channel_id && watched_channels.contains(*event.parent_channel_id));
    }

    bool member_long_enough(const MessageCreated& event) const {
        return event.author_joined_at &&
               event.created_at.at - event.author_joined_at->at >= minimum_membership;
    }
};

}  // namespace knowledge
