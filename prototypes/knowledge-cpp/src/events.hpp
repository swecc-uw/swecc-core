#pragma once

#include <chrono>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <variant>

namespace knowledge {

using Instant = std::chrono::sys_time<std::chrono::microseconds>;

// A timestamp the bot sent. The original text goes to Postgres unchanged; the
// parsed instant is only for the capture policy.
struct Timestamp {
    std::string text;
    Instant at;
};

// RFC 3339 with a zone ("Z" or an offset). A timestamp without one is refused.
std::optional<Instant> parse_rfc3339(std::string_view text);

struct MessageCreated {
    std::int64_t message_id;
    std::int64_t channel_id;
    std::optional<std::int64_t> parent_channel_id;
    std::optional<std::int64_t> reply_to_id;
    std::int64_t author_id;
    bool author_is_bot;
    bool author_verified;
    std::optional<Timestamp> author_joined_at;
    std::string content;
    Timestamp created_at;
};

struct MessageEdited {
    std::int64_t message_id;
    std::string content;
    Timestamp edited_at;
};

struct MessageDeleted {
    std::int64_t message_id;
};

struct MemberOptedOut {
    std::int64_t author_id;
    Timestamp requested_at;
};

struct MemberOptedIn {
    std::int64_t author_id;
    Timestamp requested_at;
};

struct MemberLeft {
    std::int64_t author_id;
};

using Event = std::variant<MessageCreated, MessageEdited, MessageDeleted, MemberOptedOut,
                           MemberOptedIn, MemberLeft>;

// Names the fields at fault and never the content of the message.
struct MalformedEvent : std::runtime_error {
    using std::runtime_error::runtime_error;
};

Event parse_event(std::string_view body);
std::string_view event_type(const Event& event);
std::string subject(const Event& event);

}  // namespace knowledge
