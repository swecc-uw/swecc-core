open Amqp_client_lwt
open Lwt.Syntax

let exchange_name = "swecc-bot-exchange"
let queue_name = "knowledge.discord-message"

let routing_keys =
  [
    "discord.message";
    "discord.message.edit";
    "discord.message.delete";
    "discord.knowledge.opt_out";
    "discord.knowledge.opt_in";
    "discord.member.leave";
  ]

type t = {
  rabbit : Settings.rabbit;
  capture : Capture.t;
  retry_delay : float;
  mutable connected : bool;
}

let create ~rabbit ~capture ~retry_delay =
  { rabbit; capture; retry_delay; connected = false }

let connected consumer = consumer.connected

let on_delivery consumer channel (delivery : Message.t) =
  let _properties, body = delivery.message in
  match Events.parse body with
  | Error problems ->
      Logs.warn (fun m ->
          m "dropping malformed event problems=%S" (String.concat "; " problems));
      Message.reject ~requeue:false channel delivery
  | Ok event -> (
      let event_type = Events.event_type event in
      let subject = Events.subject event in
      let* outcome = Capture.handle consumer.capture event in
      match outcome with
      | Ok outcome ->
          Logs.info (fun m ->
              m "applied event_type=%s subject=%S outcome=%S" event_type subject
                outcome);
          Message.ack channel delivery
      | Error error ->
          Logs.err (fun m ->
              m "could not apply event event_type=%s subject=%S error=%S"
                event_type subject
                (Store.error_message error));
          let* () = Lwt_unix.sleep consumer.retry_delay in
          Message.reject ~requeue:true channel delivery)

(* The exchange is not durable, to match the bot's declaration of it. *)
let declare_queue channel =
  let* () = Channel.set_prefetch ~count:1 channel in
  let* exchange = Exchange.declare channel Exchange.topic_t exchange_name in
  let* queue = Queue.declare channel ~durable:true queue_name in
  let+ () =
    Lwt_list.iter_s
      (fun key -> Queue.bind channel queue exchange (`Topic key))
      routing_keys
  in
  queue

(* Returns when the server closes the channel or cancels the consumer. Waiting
   on [Channel.on_closed] also stops amqp-client from raising the close into
   [Lwt.async_exception_hook]. *)
let consume consumer connection =
  let* channel =
    Connection.open_channel ~id:"knowledge" Channel.no_confirm connection
  in
  let channel_closed = Channel.on_closed channel in
  let cancelled, cancel = Lwt.wait () in
  let deliver () =
    let* queue = declare_queue channel in
    let* _consumer, deliveries =
      Queue.consume ~id:"knowledge" ~no_ack:false
        ~on_cancel:(Lwt.wakeup_later cancel) channel queue
    in
    consumer.connected <- true;
    Logs.info (fun m ->
        m "consuming routing_keys=%S exchange=%s"
          (String.concat ", " routing_keys)
          exchange_name);
    Thread.Pipe.iter deliveries ~f:(on_delivery consumer channel)
  in
  Lwt.pick [ channel_closed; cancelled; deliver () ]

let connect { Settings.host; port; virtual_host; user; password } =
  Connection.connect ~id:"knowledge" ~virtual_host ~port
    ~credentials:(user, password) host

(* amqp-client never resolves a request the server drops mid-handshake, so the
   handshake gets a deadline. *)
let handshake_timeout = 10.0

let close_quietly connection =
  Lwt.pick
    [
      Lwt.catch
        (fun () -> Connection.close connection)
        (fun _ -> Lwt.return_unit);
      Lwt_unix.sleep 1.0;
    ]

(* One connection, from dial to loss. *)
let session consumer =
  let* connection =
    Lwt_unix.with_timeout handshake_timeout (fun () -> connect consumer.rabbit)
  in
  let closed = Connection.on_closed connection in
  Lwt.finalize
    (fun () -> Lwt.pick [ closed; consume consumer connection ])
    (fun () ->
      consumer.connected <- false;
      if Lwt.is_sleeping closed then close_quietly connection
      else Lwt.return_unit)

(* amqp-client does not reconnect by itself, so each lost connection starts a
   new session after [retry_delay]. Never returns. *)
let rec run consumer =
  let* result = Lwt_result.catch (fun () -> session consumer) in
  let reason =
    match result with
    | Ok () -> "connection closed"
    | Error exn -> Printexc.to_string exn
  in
  Logs.warn (fun m -> m "lost RabbitMQ, reconnecting error=%S" reason);
  let* () = Lwt_unix.sleep consumer.retry_delay in
  run consumer
