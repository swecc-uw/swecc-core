type rabbit = {
  host : string;
  port : int;
  virtual_host : string;
  user : string;
  password : string;
}

type t = { database : Uri.t; rabbit : rabbit; policy : Policy.t }

let ( let* ) = Result.bind
let env key default = Option.value (Sys.getenv_opt key) ~default

let env_int key default =
  let value = env key (string_of_int default) in
  Option.to_result ~none:(key ^ ": not an integer") (int_of_string_opt value)

let watched_channels () =
  String.split_on_char ',' (env "KNOWLEDGE_CHANNEL_IDS" "")
  |> List.map String.trim
  |> List.filter (( <> ) "")
  |> List.fold_left
       (fun channels part ->
         let* channels = channels in
         match Int64.of_string_opt part with
         | Some id -> Ok (Policy.Channels.add id channels)
         | None -> Error ("KNOWLEDGE_CHANNEL_IDS: not an integer: " ^ part))
       (Ok Policy.Channels.empty)

let hours count = Ptime.Span.of_int_s (count * 3600)

let load () =
  let* watched_channels = watched_channels () in
  let* membership_days = env_int "KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS" 7 in
  let* opt_in_hours = env_int "KNOWLEDGE_OPT_IN_WAIT_HOURS" 24 in
  let* database_port = env_int "DB_PORT" 5432 in
  let* rabbit_port = env_int "RABBIT_PORT" 5672 in
  let database =
    Uri.make ~scheme:"postgresql"
      ~userinfo:
        (env "DB_USER" "swecc" ^ ":" ^ env "DB_PASSWORD" "swecc_dev_password")
      ~host:(env "DB_HOST" "swecc-db-instance")
      ~port:database_port
      ~path:("/" ^ env "DB_NAME" "swecc")
      ()
  in
  let rabbit =
    {
      host = env "RABBIT_HOST" "swecc-rabbitmq-instance";
      port = rabbit_port;
      virtual_host = env "RABBIT_VHOST" "/";
      user = env "KNOWLEDGE_RABBIT_USER" "guest";
      password = env "KNOWLEDGE_RABBIT_PASS" "guest";
    }
  in
  Ok
    {
      database;
      rabbit;
      policy =
        {
          watched_channels;
          minimum_membership = hours (membership_days * 24);
          opt_in_wait = hours opt_in_hours;
        };
    }
