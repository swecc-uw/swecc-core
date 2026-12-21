#include "events.hpp"

#include <charconv>

#include <nlohmann/json.hpp>

namespace knowledge {

namespace {

using Json = nlohmann::json;

// Reads `count` digits at `position` and moves past them.
std::optional<int> digits(std::string_view text, std::size_t& position, std::size_t count) {
    if (position + count > text.size()) return std::nullopt;
    int value = 0;
    const char* first = text.data() + position;
    auto [end, error] = std::from_chars(first, first + count, value);
    if (error != std::errc{} || end != first + count) return std::nullopt;
    position += count;
    return value;
}

bool skip(std::string_view text, std::size_t& position, std::string_view allowed) {
    if (position >= text.size() || allowed.find(text[position]) == std::string_view::npos) {
        return false;
    }
    ++position;
    return true;
}

// Reads fields out of one JSON object and collects every problem it meets.
class Payload {
  public:
    explicit Payload(std::string_view body)
        : json_(Json::parse(body, nullptr, /*allow_exceptions=*/false)) {
        if (!json_.is_object()) throw MalformedEvent("body is not a JSON object");
    }

    std::int64_t integer(const char* key) {
        const Json* value = present(key);
        if (value && value->is_number_integer()) return value->get<std::int64_t>();
        return fail<std::int64_t>(key, value);
    }

    bool boolean(const char* key) {
        const Json* value = present(key);
        if (value && value->is_boolean()) return value->get<bool>();
        return fail<bool>(key, value);
    }

    std::string text(const char* key) {
        const Json* value = present(key);
        if (value && value->is_string()) return value->get<std::string>();
        return fail<std::string>(key, value);
    }

    Timestamp timestamp(const char* key) {
        const Json* value = present(key);
        if (value && value->is_string()) {
            auto raw = value->get<std::string>();
            if (auto at = parse_rfc3339(raw)) return {std::move(raw), *at};
            problems_ += std::string(problems_.empty() ? "" : "; ") + key + ": not a zoned timestamp";
            return {};
        }
        return fail<Timestamp>(key, value);
    }

    // The key must still be there: a bot too old to send it is not trusted.
    template <typename T>
    std::optional<T> nullable(const char* key, T (Payload::*read)(const char*)) {
        const Json* value = present(key);
        if (value && value->is_null()) return std::nullopt;
        return (this->*read)(key);
    }

    void reject(const std::string& problem) { problems_ += (problems_.empty() ? "" : "; ") + problem; }

    void finish() const {
        if (!problems_.empty()) throw MalformedEvent(problems_);
    }

  private:
    const Json* present(const char* key) const {
        auto found = json_.find(key);
        return found == json_.end() ? nullptr : &*found;
    }

    template <typename T>
    T fail(const char* key, const Json* value) {
        reject(std::string(key) + (value ? ": wrong type" : ": missing"));
        return T{};
    }

    Json json_;
    std::string problems_;
};

}  // namespace

std::optional<Instant> parse_rfc3339(std::string_view text) {
    using namespace std::chrono;
    std::size_t at = 0;
    auto year = digits(text, at, 4);
    if (!year || !skip(text, at, "-")) return std::nullopt;
    auto month = digits(text, at, 2);
    if (!month || !skip(text, at, "-")) return std::nullopt;
    auto day = digits(text, at, 2);
    if (!day || !skip(text, at, "Tt ")) return std::nullopt;
    auto hour = digits(text, at, 2);
    if (!hour || !skip(text, at, ":")) return std::nullopt;
    auto minute = digits(text, at, 2);
    if (!minute || !skip(text, at, ":")) return std::nullopt;
    auto second = digits(text, at, 2);
    if (!second) return std::nullopt;

    std::int64_t micros = 0;
    if (skip(text, at, ".")) {
        std::int64_t scale = 100'000;
        std::size_t start = at;
        for (; at < text.size() && text[at] >= '0' && text[at] <= '9'; ++at, scale /= 10) {
            micros += (text[at] - '0') * scale;
        }
        if (at == start) return std::nullopt;
    }

    minutes offset{0};
    if (!skip(text, at, "Zz")) {
        if (at >= text.size() || (text[at] != '+' && text[at] != '-')) return std::nullopt;
        int sign = text[at++] == '-' ? -1 : 1;
        auto offset_hours = digits(text, at, 2);
        if (!offset_hours || !skip(text, at, ":")) return std::nullopt;
        auto offset_minutes = digits(text, at, 2);
        if (!offset_minutes) return std::nullopt;
        offset = sign * (hours{*offset_hours} + minutes{*offset_minutes});
    }
    if (at != text.size()) return std::nullopt;

    year_month_day date{std::chrono::year{*year}, std::chrono::month(*month), std::chrono::day(*day)};
    if (!date.ok() || *hour > 23 || *minute > 59 || *second > 60) return std::nullopt;
    return Instant{sys_days{date}} + hours{*hour} + minutes{*minute} + seconds{*second} +
           microseconds{micros} - offset;
}

Event parse_event(std::string_view body) {
    Payload payload(body);
    Event event;
    std::string type = payload.text("event_type");
    if (type == "message") {
        event = MessageCreated{
            .message_id = payload.integer("message_id"),
            .channel_id = payload.integer("channel_id"),
            .parent_channel_id = payload.nullable("parent_channel_id", &Payload::integer),
            .reply_to_id = payload.nullable("reply_to_id", &Payload::integer),
            .author_id = payload.integer("discord_id"),
            .author_is_bot = payload.boolean("author_is_bot"),
            .author_verified = payload.boolean("author_verified"),
            .author_joined_at = payload.nullable("author_joined_at", &Payload::timestamp),
            .content = payload.text("content"),
            .created_at = payload.timestamp("created_at"),
        };
    } else if (type == "message_edit") {
        payload.integer("channel_id");
        event = MessageEdited{
            .message_id = payload.integer("message_id"),
            .content = payload.text("content"),
            .edited_at = payload.timestamp("edited_at"),
        };
    } else if (type == "message_delete") {
        payload.integer("channel_id");
        event = MessageDeleted{.message_id = payload.integer("message_id")};
    } else if (type == "knowledge_opt_out") {
        event = MemberOptedOut{payload.integer("discord_id"), payload.timestamp("requested_at")};
    } else if (type == "knowledge_opt_in") {
        event = MemberOptedIn{payload.integer("discord_id"), payload.timestamp("requested_at")};
    } else if (type == "member_leave") {
        event = MemberLeft{payload.integer("discord_id")};
    } else if (!type.empty()) {
        payload.reject("event_type: not handled here");
    }
    payload.finish();
    return event;
}

namespace {

template <typename... Handlers>
struct Overloaded : Handlers... {
    using Handlers::operator()...;
};

}  // namespace

std::string_view event_type(const Event& event) {
    return std::visit(Overloaded{
                          [](const MessageCreated&) { return "message"; },
                          [](const MessageEdited&) { return "message_edit"; },
                          [](const MessageDeleted&) { return "message_delete"; },
                          [](const MemberOptedOut&) { return "knowledge_opt_out"; },
                          [](const MemberOptedIn&) { return "knowledge_opt_in"; },
                          [](const MemberLeft&) { return "member_leave"; },
                      },
                      event);
}

std::string subject(const Event& event) {
    return std::visit(
        [](const auto& e) {
            if constexpr (requires { e.message_id; }) {
                return "message " + std::to_string(e.message_id);
            } else {
                return "member " + std::to_string(e.author_id);
            }
        },
        event);
}

}  // namespace knowledge
