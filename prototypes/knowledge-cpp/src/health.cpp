#include "health.hpp"

#include <stdexcept>
#include <string_view>

#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

namespace knowledge {

namespace {

void respond(int client, const std::function<std::string()>& body) {
    timeval patience{.tv_sec = 2, .tv_usec = 0};
    setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &patience, sizeof patience);
    char request[1024];
    std::string head;
    while (head.find("\r\n\r\n") == std::string::npos && head.size() < 8192) {
        auto count = recv(client, request, sizeof request, 0);
        if (count <= 0) return;
        head.append(request, static_cast<std::size_t>(count));
    }
    bool health = std::string_view(head).starts_with("GET /health ");
    std::string payload = health ? body() : R"({"detail":"Not Found"})";
    std::string response = std::string("HTTP/1.1 ") + (health ? "200 OK" : "404 Not Found") +
                           "\r\nContent-Type: application/json\r\nContent-Length: " +
                           std::to_string(payload.size()) + "\r\nConnection: close\r\n\r\n" +
                           payload;
    send(client, response.data(), response.size(), MSG_NOSIGNAL);
}

}  // namespace

void serve_health(int port, const std::function<std::string()>& body,
                  const std::atomic<bool>& stop) {
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    int yes = 1;
    setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes);
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_ANY);
    address.sin_port = htons(static_cast<uint16_t>(port));
    if (bind(listener, reinterpret_cast<sockaddr*>(&address), sizeof address) != 0 ||
        listen(listener, 16) != 0) {
        close(listener);
        throw std::runtime_error("could not listen on port " + std::to_string(port));
    }
    while (!stop) {
        pollfd waiting{.fd = listener, .events = POLLIN, .revents = 0};
        if (poll(&waiting, 1, 500) <= 0) continue;
        int client = accept(listener, nullptr, nullptr);
        if (client < 0) continue;
        respond(client, body);
        close(client);
    }
    close(listener);
}

}  // namespace knowledge
