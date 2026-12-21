#include "store.hpp"

#include <cstdlib>

namespace knowledge {

namespace {

std::optional<std::string> text(std::int64_t value) { return std::to_string(value); }

std::optional<std::string> text(const std::optional<std::int64_t>& value) {
    return value ? text(*value) : std::nullopt;
}

}  // namespace

MessageStore::Result MessageStore::run(const char* sql, const Parameters& parameters) {
    if (!connection_ || PQstatus(connection_.get()) != CONNECTION_OK) {
        connection_.reset(PQconnectdb(info_.c_str()));
        if (PQstatus(connection_.get()) != CONNECTION_OK) {
            throw StoreError(PQerrorMessage(connection_.get()));
        }
    }
    std::vector<const char*> values;
    values.reserve(parameters.size());
    for (const auto& parameter : parameters) {
        values.push_back(parameter ? parameter->c_str() : nullptr);
    }
    Result result(PQexecParams(connection_.get(), sql, static_cast<int>(values.size()), nullptr,
                               values.data(), nullptr, nullptr, 0));
    auto status = PQresultStatus(result.get());
    if (status != PGRES_COMMAND_OK && status != PGRES_TUPLES_OK) {
        throw StoreError(PQerrorMessage(connection_.get()));
    }
    return result;
}

std::int64_t MessageStore::rows_changed(const char* sql, const Parameters& parameters) {
    return std::atoll(PQcmdTuples(run(sql, parameters).get()));
}

bool MessageStore::insert(const MessageCreated& e) {
    return rows_changed(
               "INSERT INTO knowledge.message"
               " (message_id, channel_id, parent_channel_id, reply_to_id, author_id, content,"
               "  created_at)"
               " VALUES ($1, $2, $3, $4, $5, $6, $7)"
               " ON CONFLICT (message_id) DO NOTHING",
               {text(e.message_id), text(e.channel_id), text(e.parent_channel_id),
                text(e.reply_to_id), text(e.author_id), e.content, e.created_at.text}) == 1;
}

bool MessageStore::edit(const MessageEdited& e) {
    return rows_changed(
               "UPDATE knowledge.message SET content = $2, edited_at = $3"
               " WHERE message_id = $1 AND (edited_at IS NULL OR edited_at < $3)",
               {text(e.message_id), e.content, e.edited_at.text}) == 1;
}

bool MessageStore::remove(std::int64_t message_id) {
    return rows_changed("DELETE FROM knowledge.message WHERE message_id = $1",
                        {text(message_id)}) == 1;
}

std::int64_t MessageStore::remove_by_author(std::int64_t author_id) {
    return rows_changed("DELETE FROM knowledge.message WHERE author_id = $1", {text(author_id)});
}

// One statement, so recording the opt-out and purging happen together.
std::int64_t MessageStore::opt_out(std::int64_t author_id, const Timestamp& at) {
    return rows_changed(
        "WITH recorded AS ("
        "  INSERT INTO knowledge.opt_out (author_id, opted_out_at) VALUES ($1, $2)"
        "  ON CONFLICT (author_id) DO NOTHING)"
        " DELETE FROM knowledge.message WHERE author_id = $1",
        {text(author_id), at.text});
}

OptInResult MessageStore::opt_in(std::int64_t author_id, const Timestamp& at,
                                 std::chrono::hours wait) {
    auto result = run(
        "WITH standing AS ("
        "  SELECT opted_out_at FROM knowledge.opt_out WHERE author_id = $1 FOR UPDATE),"
        " lifted AS ("
        "  DELETE FROM knowledge.opt_out USING standing"
        "  WHERE author_id = $1 AND $2::timestamptz - standing.opted_out_at >= $3::interval"
        "  RETURNING 1)"
        " SELECT (SELECT count(*) FROM standing), (SELECT count(*) FROM lifted)",
        {text(author_id), at.text, std::to_string(wait.count()) + " hours"});
    if (PQgetvalue(result.get(), 0, 0)[0] == '0') return OptInResult::NotOptedOut;
    return PQgetvalue(result.get(), 0, 1)[0] == '0' ? OptInResult::TooSoon : OptInResult::OptedIn;
}

bool MessageStore::is_opted_out(std::int64_t author_id) {
    auto result = run("SELECT EXISTS (SELECT 1 FROM knowledge.opt_out WHERE author_id = $1)",
                      {text(author_id)});
    return PQgetvalue(result.get(), 0, 0)[0] == 't';
}

}  // namespace knowledge
