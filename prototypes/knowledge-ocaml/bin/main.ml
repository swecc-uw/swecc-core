(* Prototype of services/knowledge in OCaml: the same events, policy, SQL and
   /health reply. Migrations and the admin CLI stay in the Python service. *)

open Knowledge
open Lwt.Syntax
module Server = Cohttp_lwt_unix.Server

let health consumer (policy : Policy.t) =
  `Assoc
    [
      ("consumer_connected", `Bool (Consumer.connected consumer));
      ( "watched_channels",
        `Int (Policy.Channels.cardinal policy.watched_channels) );
    ]

let serve_health ~stop consumer policy =
  let json = Cohttp.Header.init_with "content-type" "application/json" in
  let callback _connection request _body =
    match
      (Cohttp.Request.meth request, Uri.path (Cohttp.Request.uri request))
    with
    | `GET, "/health" ->
        let body = Yojson.Safe.to_string (health consumer policy) in
        Server.respond_string ~status:`OK ~headers:json ~body ()
    | _, "/health" ->
        Server.respond_string ~status:`Method_not_allowed ~body:"" ()
    | _ -> Server.respond_not_found ()
  in
  Server.create ~stop ~mode:(`TCP (`Port 8012)) (Server.make ~callback ())

(* Resolves on the first SIGINT or SIGTERM. Handling the signal also makes it
   work as PID 1, where the default action is ignored. *)
let shutdown_requested () =
  let requested, request = Lwt.wait () in
  let on_signal _ =
    if Lwt.is_sleeping requested then Lwt.wakeup_later request ()
  in
  List.iter
    (fun signal ->
      ignore (Lwt_unix.on_signal signal on_signal : Lwt_unix.signal_handler_id))
    [ Sys.sigint; Sys.sigterm ];
  requested

let setup_logging () =
  Logs.set_reporter (Logs_fmt.reporter ~dst:Format.std_formatter ());
  Logs.set_level (Some Logs.Info);
  (* amqp-client reports some failures here; the default hook exits. *)
  Lwt.async_exception_hook :=
    fun exn ->
      Logs.err (fun m ->
          m "background failure error=%S" (Printexc.to_string exn))

let run (settings : Settings.t) =
  (* The pool connects on first use, so Postgres is not needed at startup. *)
  match Caqti_lwt_unix.connect_pool settings.database with
  | Error error -> Lwt.return_error (Caqti.Error.show error)
  | Ok store ->
      let consumer =
        Consumer.create ~rabbit:settings.rabbit
          ~capture:{ policy = settings.policy; store }
          ~retry_delay:1.0
      in
      Lwt.async (fun () -> Consumer.run consumer);
      let+ () =
        serve_health ~stop:(shutdown_requested ()) consumer settings.policy
      in
      Ok ()

let () =
  setup_logging ();
  let outcome =
    match Settings.load () with
    | Error problem -> Error problem
    | Ok settings -> Lwt_main.run (run settings)
  in
  match outcome with
  | Ok () -> ()
  | Error problem ->
      Logs.err (fun m -> m "stopped error=%S" problem);
      exit 1
