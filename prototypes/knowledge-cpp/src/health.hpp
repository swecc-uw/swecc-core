#pragma once

#include <atomic>
#include <functional>
#include <string>

namespace knowledge {

// Answers GET /health on `port` with the JSON `body()` returns, and 404 for
// anything else, until `stop` is set. Enough HTTP for a Swarm health check.
void serve_health(int port, const std::function<std::string()>& body,
                  const std::atomic<bool>& stop);

}  // namespace knowledge
