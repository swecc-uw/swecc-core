(* Reads and writes the knowledge schema. The schema itself is still owned by
   the Alembic migrations in services/knowledge. *)

open Lwt_result.Syntax

(* Caqti's errors, plus the one [exec_with_affected_count] adds for drivers
   that cannot count rows. *)
type error = [ Caqti.Error.t | `Unsupported ]

let error_message : error -> string = function
  | `Unsupported -> "the driver cannot count affected rows"
  | #Caqti.Error.t as error -> Caqti.Error.show error

type t = (Caqti_lwt.connection, error) Caqti_lwt_unix.Pool.t
type opt_in_result = Opted_in | Not_opted_out | Too_soon

let opt_in_result_name = function
  | Opted_in -> "opted_in"
  | Not_opted_out -> "opt_in_ignored"
  | Too_soon -> "opt_in_too_soon"

module Sql = struct
  open Caqti.Templater

  let insert =
    static
      T.(
        t7 int64 int64 (option int64) (option int64) int64 string ptime
        -->. unit)
      {|INSERT INTO knowledge.message
          (message_id, channel_id, parent_channel_id, reply_to_id, author_id, content, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (message_id) DO NOTHING|}

  let edit =
    static
      T.(t3 int64 string ptime -->. unit)
      {|UPDATE knowledge.message SET content = $2, edited_at = $3
        WHERE message_id = $1 AND (edited_at IS NULL OR edited_at < $3)|}

  let delete =
    static
      T.(int64 -->. unit)
      "DELETE FROM knowledge.message WHERE message_id = $1"

  let delete_by_author =
    static
      T.(int64 -->. unit)
      "DELETE FROM knowledge.message WHERE author_id = $1"

  let record_opt_out =
    static
      T.(t2 int64 ptime -->. unit)
      {|INSERT INTO knowledge.opt_out (author_id, opted_out_at) VALUES ($1, $2)
        ON CONFLICT (author_id) DO NOTHING|}

  let lock_opt_out =
    static
      T.(int64 -->? ptime)
      "SELECT opted_out_at FROM knowledge.opt_out WHERE author_id = $1 FOR \
       UPDATE"

  let clear_opt_out =
    static
      T.(int64 -->. unit)
      "DELETE FROM knowledge.opt_out WHERE author_id = $1"

  let is_opted_out =
    static
      T.(int64 -->! bool)
      "SELECT EXISTS (SELECT 1 FROM knowledge.opt_out WHERE author_id = $1)"
end

let use (store : t) f = Caqti_lwt_unix.Pool.use f store

let changed_a_row store request params =
  use store (fun (module Db : Caqti_lwt.CONNECTION) ->
      let+ changed = Db.exec_with_affected_count request params in
      changed = 1)

let insert store (event : Events.message_created) =
  changed_a_row store Sql.insert
    ( event.message_id,
      event.channel_id,
      event.parent_channel_id,
      event.reply_to_id,
      event.author_id,
      event.content,
      event.created_at )

let edit store (event : Events.message_edited) =
  changed_a_row store Sql.edit (event.message_id, event.content, event.edited_at)

let delete store message_id = changed_a_row store Sql.delete message_id

let delete_by_author store author_id =
  use store (fun (module Db : Caqti_lwt.CONNECTION) ->
      Db.exec_with_affected_count Sql.delete_by_author author_id)

(* Records the opt-out and purges the member's messages in one transaction. *)
let opt_out store author_id at =
  use store (fun (module Db : Caqti_lwt.CONNECTION) ->
      Db.with_transaction (fun () ->
          let* () = Db.exec Sql.record_opt_out (author_id, at) in
          Db.exec_with_affected_count Sql.delete_by_author author_id))

let opt_in store author_id at ~wait =
  use store (fun (module Db : Caqti_lwt.CONNECTION) ->
      Db.with_transaction (fun () ->
          let* opted_out_at = Db.find_opt Sql.lock_opt_out author_id in
          match opted_out_at with
          | None -> Lwt_result.return Not_opted_out
          | Some opted_out_at
            when Ptime.Span.compare (Ptime.diff at opted_out_at) wait < 0 ->
              Lwt_result.return Too_soon
          | Some _ ->
              let+ () = Db.exec Sql.clear_opt_out author_id in
              Opted_in))

let is_opted_out store author_id =
  use store (fun (module Db : Caqti_lwt.CONNECTION) ->
      Db.find Sql.is_opted_out author_id)
