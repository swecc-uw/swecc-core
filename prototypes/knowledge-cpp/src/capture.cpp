#include "capture.hpp"

namespace knowledge {

namespace {

std::string skipped(Verdict verdict) { return "skipped (" + std::string(to_string(verdict)) + ")"; }

}  // namespace

std::string CaptureService::handle(const Event& event) {
    return std::visit([this](const auto& e) { return apply(e); }, event);
}

std::string CaptureService::apply(const MessageCreated& event) {
    if (auto verdict = policy_.judge(event); verdict != Verdict::Eligible) return skipped(verdict);
    if (store_.is_opted_out(event.author_id)) return skipped(Verdict::AuthorOptedOut);
    return store_.insert(event) ? "stored" : "already_stored";
}

std::string CaptureService::apply(const MessageEdited& event) {
    return store_.edit(event) ? "edited" : "edit_ignored";
}

std::string CaptureService::apply(const MessageDeleted& event) {
    return store_.remove(event.message_id) ? "deleted" : "delete_ignored";
}

std::string CaptureService::apply(const MemberOptedOut& event) {
    auto removed = store_.opt_out(event.author_id, event.requested_at);
    return "opted_out, removed " + std::to_string(removed) + " messages";
}

std::string CaptureService::apply(const MemberOptedIn& event) {
    switch (store_.opt_in(event.author_id, event.requested_at, policy_.opt_in_wait)) {
        case OptInResult::OptedIn: return "opted_in";
        case OptInResult::NotOptedOut: return "opt_in_ignored";
        case OptInResult::TooSoon: return "opt_in_too_soon";
    }
    return "unknown";
}

std::string CaptureService::apply(const MemberLeft& event) {
    auto removed = store_.remove_by_author(event.author_id);
    return "left_server, removed " + std::to_string(removed) + " messages";
}

}  // namespace knowledge
