#pragma once

#include <atomic>
#include <chrono>
#include <stdexcept>
#include <string>

#include "capture.hpp"

namespace knowledge {

struct RabbitSettings {
    std::string host = "swecc-rabbitmq-instance";
    int port = 5672;
    std::string vhost = "/";
    std::string user = "guest";
    std::string password = "guest";
};

struct RabbitError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

class Consumer {
  public:
    Consumer(RabbitSettings settings, CaptureService capture, std::chrono::milliseconds retry_delay)
        : settings_(std::move(settings)), capture_(std::move(capture)), retry_delay_(retry_delay) {}

    // Consumes until `stop` is set. rabbitmq-c does not reconnect by itself,
    // so each lost connection starts a new session after the retry delay.
    void run(const std::atomic<bool>& stop);

    bool connected() const { return connected_; }

  private:
    void session(const std::atomic<bool>& stop);

    RabbitSettings settings_;
    CaptureService capture_;
    std::chrono::milliseconds retry_delay_;
    std::atomic<bool> connected_{false};
};

}  // namespace knowledge
