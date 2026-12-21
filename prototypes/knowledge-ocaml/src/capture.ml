(* Applies one event and describes what happened, in the same words the
   Python service logs. *)

open Lwt_result.Syntax

type t = { policy : Policy.t; store : Store.t }

let skipped verdict =
  Printf.sprintf "skipped (%s)" (Policy.verdict_name verdict)

let create capture (message : Events.message_created) =
  match Policy.judge capture.policy message with
  | Policy.Eligible ->
      let* opted_out = Store.is_opted_out capture.store message.author_id in
      if opted_out then Lwt_result.return (skipped Policy.Author_opted_out)
      else
        let+ stored = Store.insert capture.store message in
        if stored then "stored" else "already_stored"
  | verdict -> Lwt_result.return (skipped verdict)

let handle capture (event : Events.t) =
  match event with
  | Message_created message -> create capture message
  | Message_edited edit ->
      let+ edited = Store.edit capture.store edit in
      if edited then "edited" else "edit_ignored"
  | Message_deleted { message_id; _ } ->
      let+ deleted = Store.delete capture.store message_id in
      if deleted then "deleted" else "delete_ignored"
  | Member_opted_out { author_id; requested_at } ->
      let+ removed = Store.opt_out capture.store author_id requested_at in
      Printf.sprintf "opted_out, removed %d messages" removed
  | Member_opted_in { author_id; requested_at } ->
      let+ result =
        Store.opt_in capture.store author_id requested_at
          ~wait:capture.policy.opt_in_wait
      in
      Store.opt_in_result_name result
  | Member_left { author_id } ->
      let+ removed = Store.delete_by_author capture.store author_id in
      Printf.sprintf "left_server, removed %d messages" removed
