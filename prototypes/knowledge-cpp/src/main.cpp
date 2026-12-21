// Prototype of services/knowledge in C++: the same events, policy, SQL and
// /health reply. Migrations and the admin CLI stay in the Python service.

#include <atomic>
#include <csignal>
#include <cstdlib>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>

#include "consumer.hpp"
#include "health.hpp"
#include "log.hpp"

namespace {

std::atomic<bool> stop_requested{false};

std::string setting(const char* key, const char* fallback) {
    const char* value = std::getenv(key);
    return value ? value : fallback;
}

long long number(const char* key, const char* fallback) {
    std::string value = setting(key, fallback);
    std::size_t used = 0;
    long long parsed = 0;
    try {
        parsed = std::stoll(value, &used);
    } catch (const std::exception&) {
        used = 0;
    }
    if (used != value.size() || value.empty()) {
        throw std::runtime_error(std::string(key) + ": not a number");
    }
    return parsed;
}

std::unordered_set<std::int64_t> watched_channels() {
    std::unordered_set<std::int64_t> channels;
    std::istringstream parts(setting("KNOWLEDGE_CHANNEL_IDS", ""));
    for (std::string part; std::getline(parts, part, ',');) {
        if (part.find_first_not_of(' ') == std::string::npos) continue;
        std::size_t used = 0;
        std::int64_t id = 0;
        try {
            id = std::stoll(part, &used);
        } catch (const std::exception&) {
            throw std::runtime_error("KNOWLEDGE_CHANNEL_IDS: not a number");
        }
        if (part.find_first_not_of(' ', used) != std::string::npos) {
            throw std::runtime_error("KNOWLEDGE_CHANNEL_IDS: not a number");
        }
        channels.insert(id);
    }
    return channels;
}

// libpq keyword=value form; quotes and backslashes in a value are escaped.
std::string quoted(const std::string& value) {
    std::string result = "'";
    for (char c : value) {
        if (c == '\'' || c == '\\') result += '\\';
        result += c;
    }
    return result + "'";
}

int run() {
    using namespace knowledge;
    CapturePolicy policy{
        .watched_channels = watched_channels(),
        .minimum_membership =
            std::chrono::hours(24 * number("KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS", "7")),
        .opt_in_wait = std::chrono::hours(number("KNOWLEDGE_OPT_IN_WAIT_HOURS", "24")),
    };
    auto watched = policy.watched_channels.size();
    std::string database = "host=" + quoted(setting("DB_HOST", "swecc-db-instance")) +
                           " port=" + std::to_string(number("DB_PORT", "5432")) +
                           " dbname=" + quoted(setting("DB_NAME", "swecc")) +
                           " user=" + quoted(setting("DB_USER", "swecc")) +
                           " password=" + quoted(setting("DB_PASSWORD", "swecc_dev_password"));
    RabbitSettings rabbit{
        .host = setting("RABBIT_HOST", "swecc-rabbitmq-instance"),
        .port = static_cast<int>(number("RABBIT_PORT", "5672")),
        .vhost = setting("RABBIT_VHOST", "/"),
        .user = setting("KNOWLEDGE_RABBIT_USER", "guest"),
        .password = setting("KNOWLEDGE_RABBIT_PASS", "guest"),
    };
    Consumer consumer(std::move(rabbit), CaptureService(std::move(policy), MessageStore(database)),
                      std::chrono::seconds(1));

    std::signal(SIGTERM, [](int) { stop_requested = true; });
    std::signal(SIGINT, [](int) { stop_requested = true; });

    std::jthread health([&] {
        try {
            serve_health(
                8012,
                [&] {
                    return std::string(R"({"consumer_connected":)") +
                           (consumer.connected() ? "true" : "false") +
                           R"(,"watched_channels":)" + std::to_string(watched) + "}";
                },
                stop_requested);
        } catch (const std::exception& error) {
            log("ERROR", error.what());
            stop_requested = true;
        }
    });
    consumer.run(stop_requested);
    return 0;
}

}  // namespace

int main() {
    try {
        return run();
    } catch (const std::exception& error) {
        knowledge::log("ERROR", "stopped: ", error.what());
        return 1;
    }
}
