#include "consumer.hpp"

#include <array>
#include <memory>
#include <thread>

#include <rabbitmq-c/amqp.h>
#include <rabbitmq-c/tcp_socket.h>
#include <sys/time.h>

#include "log.hpp"

namespace knowledge {

namespace {

constexpr const char* kExchange = "swecc-bot-exchange";
constexpr const char* kQueue = "knowledge.discord-message";
constexpr std::array kRoutingKeys = {
    "discord.message",           "discord.message.edit",     "discord.message.delete",
    "discord.knowledge.opt_out", "discord.knowledge.opt_in", "discord.member.leave",
};
constexpr amqp_channel_t kChannel = 1;
constexpr int kHeartbeatSeconds = 30;

void check(int status, const char* step) {
    if (status != AMQP_STATUS_OK) {
        throw RabbitError(std::string(step) + ": " + amqp_error_string2(status));
    }
}

void check(const amqp_rpc_reply_t& reply, const char* step) {
    switch (reply.reply_type) {
        case AMQP_RESPONSE_NORMAL: return;
        case AMQP_RESPONSE_LIBRARY_EXCEPTION: check(reply.library_error, step); return;
        default: throw RabbitError(std::string(step) + ": refused by the broker");
    }
}

struct CloseConnection {
    void operator()(amqp_connection_state_t connection) const {
        amqp_connection_close(connection, AMQP_REPLY_SUCCESS);
        amqp_destroy_connection(connection);
    }
};

}  // namespace

void Consumer::run(const std::atomic<bool>& stop) {
    while (!stop) {
        try {
            session(stop);
        } catch (const RabbitError& error) {
            log("WARN", "lost RabbitMQ, reconnecting: ", error.what());
        }
        connected_ = false;
        if (!stop) std::this_thread::sleep_for(retry_delay_);
    }
}

void Consumer::session(const std::atomic<bool>& stop) {
    std::unique_ptr<amqp_connection_state_t_, CloseConnection> owner(amqp_new_connection());
    amqp_connection_state_t connection = owner.get();
    amqp_socket_t* socket = amqp_tcp_socket_new(connection);
    if (socket == nullptr) throw RabbitError("could not create a socket");
    check(amqp_socket_open(socket, settings_.host.c_str(), settings_.port), "connect");
    check(amqp_login(connection, settings_.vhost.c_str(), 0, AMQP_DEFAULT_FRAME_SIZE,
                     kHeartbeatSeconds, AMQP_SASL_METHOD_PLAIN, settings_.user.c_str(),
                     settings_.password.c_str()),
          "login");
    amqp_channel_open(connection, kChannel);
    check(amqp_get_rpc_reply(connection), "open channel");
    amqp_basic_qos(connection, kChannel, 0, 1, 0);
    check(amqp_get_rpc_reply(connection), "set prefetch");
    amqp_exchange_declare(connection, kChannel, amqp_cstring_bytes(kExchange),
                          amqp_cstring_bytes("topic"), 0, 0, 0, 0, amqp_empty_table);
    check(amqp_get_rpc_reply(connection), "declare exchange");
    amqp_queue_declare(connection, kChannel, amqp_cstring_bytes(kQueue), 0, /*durable=*/1, 0, 0,
                       amqp_empty_table);
    check(amqp_get_rpc_reply(connection), "declare queue");
    for (const char* key : kRoutingKeys) {
        amqp_queue_bind(connection, kChannel, amqp_cstring_bytes(kQueue),
                        amqp_cstring_bytes(kExchange), amqp_cstring_bytes(key), amqp_empty_table);
        check(amqp_get_rpc_reply(connection), "bind queue");
    }
    amqp_basic_consume(connection, kChannel, amqp_cstring_bytes(kQueue), amqp_empty_bytes, 0,
                       /*no_ack=*/0, 0, amqp_empty_table);
    check(amqp_get_rpc_reply(connection), "consume");
    connected_ = true;
    log("INFO", "consuming from ", kExchange);

    while (!stop) {
        amqp_envelope_t envelope;
        timeval timeout{.tv_sec = 1, .tv_usec = 0};
        amqp_maybe_release_buffers(connection);
        auto reply = amqp_consume_message(connection, &envelope, &timeout, 0);
        if (reply.reply_type == AMQP_RESPONSE_LIBRARY_EXCEPTION &&
            reply.library_error == AMQP_STATUS_TIMEOUT) {
            continue;  // nothing arrived; look at `stop` again
        }
        check(reply, "receive");
        std::unique_ptr<amqp_envelope_t, decltype(&amqp_destroy_envelope)> release(
            &envelope, amqp_destroy_envelope);
        std::string_view body(static_cast<const char*>(envelope.message.body.bytes),
                              envelope.message.body.len);
        auto tag = envelope.delivery_tag;

        Event event;
        try {
            event = parse_event(body);
        } catch (const MalformedEvent& problem) {
            log("WARN", "dropping malformed event: ", problem.what());
            check(amqp_basic_reject(connection, kChannel, tag, /*requeue=*/0), "reject");
            continue;
        }
        try {
            auto outcome = capture_.handle(event);
            log("INFO", event_type(event), " for ", subject(event), ": ", outcome);
            check(amqp_basic_ack(connection, kChannel, tag, 0), "ack");
        } catch (const StoreError& problem) {
            log("ERROR", "could not apply ", event_type(event), " for ", subject(event), ": ",
                problem.what());
            std::this_thread::sleep_for(retry_delay_);
            check(amqp_basic_nack(connection, kChannel, tag, 0, /*requeue=*/1), "nack");
        }
    }
}

}  // namespace knowledge
