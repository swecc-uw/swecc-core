// Plain asserts, no test framework: `ctest` runs this binary.

#include <cstdlib>
#include <iostream>
#include <string>

#include "events.hpp"
#include "policy.hpp"

using namespace knowledge;

namespace {

int failures = 0;

void expect(bool condition, const std::string& what) {
    if (!condition) {
        std::cerr << "FAILED: " << what << '\n';
        ++failures;
    }
}

const std::string kBotMessage = R"({"discord_id": 4410, "channel_id": 88421,
    "content": "got my invite 9 days after", "event_type": "message",
    "message_id": 1295550012345, "created_at": "2026-10-14T21:07:44+00:00",
    "parent_channel_id": null, "reply_to_id": null, "author_is_bot": false,
    "author_verified": true, "author_joined_at": "2025-09-01T00:00:00+00:00"})";

std::string replaced(std::string text, const std::string& from, const std::string& to) {
    return text.replace(text.find(from), from.size(), to);
}

bool rejected(const std::string& body) {
    try {
        parse_event(body);
        return false;
    } catch (const MalformedEvent&) {
        return true;
    }
}

void bot_payloads_become_events() {
    const std::pair<std::string, std::string> payloads[] = {
        {kBotMessage, "message"},
        {R"({"message_id": 1, "channel_id": 2, "content": "9 days",
             "edited_at": "2026-10-14T22:00:00+00:00", "event_type": "message_edit"})",
         "message_edit"},
        {R"({"message_id": 1, "channel_id": 2, "event_type": "message_delete"})",
         "message_delete"},
        {R"({"discord_id": 4410, "requested_at": "2026-10-14T22:07:44Z",
             "event_type": "knowledge_opt_out"})",
         "knowledge_opt_out"},
        {R"({"discord_id": 4410, "requested_at": "2026-10-14T22:07:44.250-08:00",
             "event_type": "knowledge_opt_in"})",
         "knowledge_opt_in"},
        {R"({"discord_id": 4410, "event_type": "member_leave"})", "member_leave"},
    };
    for (const auto& [body, type] : payloads) {
        expect(event_type(parse_event(body)) == type, "parses " + type);
    }
    auto created = std::get<MessageCreated>(parse_event(kBotMessage));
    expect(created.message_id == 1295550012345 && created.author_id == 4410, "reads the ids");
    expect(!created.parent_channel_id, "null parent channel");
    expect(subject(parse_event(kBotMessage)) == "message 1295550012345", "message subject");
}

void payloads_the_service_cannot_trust_are_rejected() {
    expect(rejected(R"({"discord_id": 1, "channel_id": 2, "content": "hi", "event_type": "message"})"),
           "message from a bot that predates the new fields");
    expect(rejected(replaced(kBotMessage, R"("message")", R"("reaction_add")")),
           "unrelated event type");
    expect(rejected(replaced(kBotMessage, "21:07:44+00:00", "21:07:44")),
           "timestamp without a zone");
    expect(rejected(R"({"event_type": "knowledge_opt_out"})"), "opt-out that names no member");
    expect(rejected("[1, 2]"), "not an object");
    expect(rejected("{not json"), "not JSON");
}

void timestamps_compare_across_zones() {
    auto utc = parse_rfc3339("2026-10-14T21:07:44+00:00");
    auto pacific = parse_rfc3339("2026-10-14T14:07:44-07:00");
    expect(utc && pacific && *utc == *pacific, "same instant in two zones");
    expect(!parse_rfc3339("2026-13-01T00:00:00Z"), "month 13");
    expect(!parse_rfc3339("2026-10-14T21:07:44+0000 trailing"), "trailing text");
}

void policy_judges_in_order() {
    CapturePolicy policy{.watched_channels = {88421}};
    auto eligible = std::get<MessageCreated>(parse_event(kBotMessage));
    auto judge = [&](auto change) {
        auto event = eligible;
        change(event);
        return policy.judge(event);
    };
    expect(policy.judge(eligible) == Verdict::Eligible, "eligible");
    expect(judge([](auto& e) { e.channel_id = 5; }) == Verdict::ChannelNotWatched, "channel");
    expect(judge([](auto& e) { e.author_is_bot = true; }) == Verdict::AuthorIsBot, "bot");
    expect(judge([](auto& e) { e.author_verified = false; }) == Verdict::AuthorNotVerified,
           "unverified");
    expect(judge([](auto& e) { e.author_joined_at->at = e.created_at.at - std::chrono::days(2); }) ==
               Verdict::AuthorTooNew,
           "too new");
    expect(judge([](auto& e) { e.author_joined_at.reset(); }) == Verdict::AuthorTooNew,
           "unknown join date");
    expect(judge([](auto& e) { e.content = "  \n"; }) == Verdict::EmptyContent, "empty");
    expect(judge([](auto& e) {
               e.channel_id = 5;
               e.parent_channel_id = 88421;
           }) == Verdict::Eligible,
           "thread under a watched channel");
}

}  // namespace

int main() {
    bot_payloads_become_events();
    payloads_the_service_cannot_trust_are_rejected();
    timestamps_compare_across_zones();
    policy_judges_in_order();
    std::cout << (failures == 0 ? "all passed" : "some failed") << '\n';
    return failures == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}
