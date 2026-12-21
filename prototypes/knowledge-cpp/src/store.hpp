#pragma once

#include <chrono>
#include <cstdint>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <libpq-fe.h>

#include "events.hpp"

namespace knowledge {

struct StoreError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

enum class OptInResult { OptedIn, NotOptedOut, TooSoon };

// Reads and writes the knowledge schema over one connection, opened on first
// use and reopened when it drops. The schema itself is still owned by the
// Alembic migrations in services/knowledge.
class MessageStore {
  public:
    explicit MessageStore(std::string connection_info) : info_(std::move(connection_info)) {}

    bool insert(const MessageCreated& event);
    bool edit(const MessageEdited& event);
    bool remove(std::int64_t message_id);
    std::int64_t remove_by_author(std::int64_t author_id);
    std::int64_t opt_out(std::int64_t author_id, const Timestamp& at);
    OptInResult opt_in(std::int64_t author_id, const Timestamp& at, std::chrono::hours wait);
    bool is_opted_out(std::int64_t author_id);

  private:
    struct Close {
        void operator()(PGconn* connection) const { PQfinish(connection); }
        void operator()(PGresult* result) const { PQclear(result); }
    };
    using Result = std::unique_ptr<PGresult, Close>;
    using Parameters = std::vector<std::optional<std::string>>;

    Result run(const char* sql, const Parameters& parameters);
    std::int64_t rows_changed(const char* sql, const Parameters& parameters);

    std::string info_;
    std::unique_ptr<PGconn, Close> connection_;
};

}  // namespace knowledge
