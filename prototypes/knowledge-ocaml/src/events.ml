(* Events the bot publishes to swecc-bot-exchange. *)

type message_created = {
  message_id : int64;
  channel_id : int64;
  parent_channel_id : int64 option;
  reply_to_id : int64 option;
  author_id : int64;
  author_is_bot : bool;
  author_verified : bool;
  author_joined_at : Ptime.t option;
  content : string;
  created_at : Ptime.t;
}

type message_edited = {
  message_id : int64;
  channel_id : int64;
  content : string;
  edited_at : Ptime.t;
}

type t =
  | Message_created of message_created
  | Message_edited of message_edited
  | Message_deleted of { message_id : int64; channel_id : int64 }
  | Member_opted_out of { author_id : int64; requested_at : Ptime.t }
  | Member_opted_in of { author_id : int64; requested_at : Ptime.t }
  | Member_left of { author_id : int64 }

let event_type = function
  | Message_created _ -> "message"
  | Message_edited _ -> "message_edit"
  | Message_deleted _ -> "message_delete"
  | Member_opted_out _ -> "knowledge_opt_out"
  | Member_opted_in _ -> "knowledge_opt_in"
  | Member_left _ -> "member_leave"

let subject = function
  | Message_created { message_id; _ }
  | Message_edited { message_id; _ }
  | Message_deleted { message_id; _ } ->
      Printf.sprintf "message %Ld" message_id
  | Member_opted_out { author_id; _ }
  | Member_opted_in { author_id; _ }
  | Member_left { author_id } ->
      Printf.sprintf "member %Ld" author_id

(* Decoding collects every problem, so a rejected event is logged with all of
   its faults and none of its content. *)

type 'a decoded = ('a, string list) result

let ( let+ ) decoded f = Result.map f decoded

let ( and+ ) first second =
  match (first, second) with
  | Ok first, Ok second -> Ok (first, second)
  | Error problems, Ok _ | Ok _, Error problems -> Error problems
  | Error first, Error second -> Error (first @ second)

let int64 = function
  | `Int number -> Some (Int64.of_int number)
  | `Intlit digits -> Int64.of_string_opt digits
  | _ -> None

let bool = function `Bool value -> Some value | _ -> None
let string = function `String value -> Some value | _ -> None

(* RFC 3339 requires a zone, so "2026-10-14T21:07:44" is refused. *)
let timestamp = function
  | `String text -> (
      match Ptime.of_rfc3339 ~strict:true text with
      | Ok (time, _, _) -> Some time
      | Error _ -> None)
  | _ -> None

let required decode fields key : _ decoded =
  match List.assoc_opt key fields with
  | None -> Error [ key ^ ": missing" ]
  | Some `Null -> Error [ key ^ ": must not be null" ]
  | Some value -> Option.to_result ~none:[ key ^ ": wrong type" ] (decode value)

(* Still requires the key: a bot too old to send it is not trusted. *)
let nullable decode fields key : _ decoded =
  match List.assoc_opt key fields with
  | Some `Null -> Ok None
  | _ -> Result.map Option.some (required decode fields key)

let message_created fields =
  let required decode key = required decode fields key in
  let nullable decode key = nullable decode fields key in
  let+ message_id = required int64 "message_id"
  and+ channel_id = required int64 "channel_id"
  and+ parent_channel_id = nullable int64 "parent_channel_id"
  and+ reply_to_id = nullable int64 "reply_to_id"
  and+ author_id = required int64 "discord_id"
  and+ author_is_bot = required bool "author_is_bot"
  and+ author_verified = required bool "author_verified"
  and+ author_joined_at = nullable timestamp "author_joined_at"
  and+ content = required string "content"
  and+ created_at = required timestamp "created_at" in
  Message_created
    {
      message_id;
      channel_id;
      parent_channel_id;
      reply_to_id;
      author_id;
      author_is_bot;
      author_verified;
      author_joined_at;
      content;
      created_at;
    }

let message_edited fields =
  let required decode key = required decode fields key in
  let+ message_id = required int64 "message_id"
  and+ channel_id = required int64 "channel_id"
  and+ content = required string "content"
  and+ edited_at = required timestamp "edited_at" in
  Message_edited { message_id; channel_id; content; edited_at }

let message_deleted fields =
  let+ message_id = required int64 fields "message_id"
  and+ channel_id = required int64 fields "channel_id" in
  Message_deleted { message_id; channel_id }

let member_request make fields =
  let+ author_id = required int64 fields "discord_id"
  and+ requested_at = required timestamp fields "requested_at" in
  make author_id requested_at

let member_left fields =
  let+ author_id = required int64 fields "discord_id" in
  Member_left { author_id }

(* Accepts only the event types this service handles; unknown keys are
   ignored. *)
let of_fields fields =
  match required string fields "event_type" with
  | Error problems -> Error problems
  | Ok "message" -> message_created fields
  | Ok "message_edit" -> message_edited fields
  | Ok "message_delete" -> message_deleted fields
  | Ok "knowledge_opt_out" ->
      member_request
        (fun author_id requested_at ->
          Member_opted_out { author_id; requested_at })
        fields
  | Ok "knowledge_opt_in" ->
      member_request
        (fun author_id requested_at ->
          Member_opted_in { author_id; requested_at })
        fields
  | Ok "member_leave" -> member_left fields
  | Ok _ -> Error [ "event_type: not handled here" ]

let parse body : t decoded =
  match Yojson.Safe.from_string body with
  | `Assoc fields -> of_fields fields
  | _ -> Error [ "body is not a JSON object" ]
  | exception Yojson.Json_error _ -> Error [ "body is not a JSON object" ]
