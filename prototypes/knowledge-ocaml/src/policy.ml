type verdict =
  | Eligible
  | Channel_not_watched
  | Author_is_bot
  | Author_not_verified
  | Author_too_new
  | Empty_content
  | Author_opted_out

let verdict_name = function
  | Eligible -> "eligible"
  | Channel_not_watched -> "channel_not_watched"
  | Author_is_bot -> "author_is_bot"
  | Author_not_verified -> "author_not_verified"
  | Author_too_new -> "author_too_new"
  | Empty_content -> "empty_content"
  | Author_opted_out -> "author_opted_out"

module Channels = Set.Make (Int64)

type t = {
  watched_channels : Channels.t;
  minimum_membership : Ptime.Span.t;
  opt_in_wait : Ptime.Span.t;
}

let watches policy (event : Events.message_created) =
  let watched channel = Channels.mem channel policy.watched_channels in
  watched event.channel_id
  || Option.fold ~none:false ~some:watched event.parent_channel_id

let member_long_enough policy (event : Events.message_created) =
  match event.author_joined_at with
  | None -> false
  | Some joined ->
      let membership = Ptime.diff event.created_at joined in
      Ptime.Span.compare membership policy.minimum_membership >= 0

(* Unicode White_Space, the set Python's str.strip and Go's TrimSpace use. *)
let is_white_space code =
  (code >= 0x09 && code <= 0x0D)
  || code = 0x20 || code = 0x85 || code = 0xA0 || code = 0x1680
  || (code >= 0x2000 && code <= 0x200A)
  || code = 0x2028 || code = 0x2029 || code = 0x202F || code = 0x205F
  || code = 0x3000

let is_blank text =
  let rec from index =
    index >= String.length text
    ||
    let decoded = String.get_utf_8_uchar text index in
    Uchar.utf_decode_is_valid decoded
    && is_white_space (Uchar.to_int (Uchar.utf_decode_uchar decoded))
    && from (index + Uchar.utf_decode_length decoded)
  in
  from 0

let judge policy (event : Events.message_created) =
  if not (watches policy event) then Channel_not_watched
  else if event.author_is_bot then Author_is_bot
  else if not event.author_verified then Author_not_verified
  else if not (member_long_enough policy event) then Author_too_new
  else if is_blank event.content then Empty_content
  else Eligible
