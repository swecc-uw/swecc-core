#pragma once

#include <string>

#include "events.hpp"
#include "policy.hpp"
#include "store.hpp"

namespace knowledge {

// Applies one event and describes what happened, in the same words the Python
// service logs.
class CaptureService {
  public:
    CaptureService(CapturePolicy policy, MessageStore store)
        : policy_(std::move(policy)), store_(std::move(store)) {}

    std::string handle(const Event& event);

  private:
    std::string apply(const MessageCreated& event);
    std::string apply(const MessageEdited& event);
    std::string apply(const MessageDeleted& event);
    std::string apply(const MemberOptedOut& event);
    std::string apply(const MemberOptedIn& event);
    std::string apply(const MemberLeft& event);

    CapturePolicy policy_;
    MessageStore store_;
};

}  // namespace knowledge
