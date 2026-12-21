open Knowledge

let bot_message =
  {|{"discord_id": 4410, "channel_id": 88421, "content": "got my invite 9 days after",
    "event_type": "message", "message_id": 1295550012345, "created_at": "2026-10-14T21:07:44+00:00",
    "parent_channel_id": null, "reply_to_id": null, "author_is_bot": false, "author_verified": true,
    "author_joined_at": "2025-09-01T00:00:00+00:00"}|}

let replace_first ~pattern ~by text =
  let length = String.length pattern in
  let rec find index =
    if String.sub text index length = pattern then index else find (index + 1)
  in
  let index = find 0 in
  String.sub text 0 index ^ by
  ^ String.sub text (index + length) (String.length text - index - length)

let test_bot_payloads_become_events () =
  let payloads =
    [
      (bot_message, "message");
      ( {|{"message_id": 1, "channel_id": 2, "content": "9 days", "edited_at": "2026-10-14T22:00:00+00:00", "event_type": "message_edit"}|},
        "message_edit" );
      ( {|{"message_id": 1, "channel_id": 2, "event_type": "message_delete"}|},
        "message_delete" );
      ( {|{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_opt_out"}|},
        "knowledge_opt_out" );
      ( {|{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_opt_in"}|},
        "knowledge_opt_in" );
      ({|{"discord_id": 4410, "event_type": "member_leave"}|}, "member_leave");
    ]
  in
  List.iter
    (fun (body, want) ->
      match Events.parse body with
      | Ok event -> Alcotest.(check string) want want (Events.event_type event)
      | Error problems -> Alcotest.fail (String.concat "; " problems))
    payloads;
  match Events.parse bot_message with
  | Ok (Message_created message) ->
      Alcotest.(check int64) "message id" 1295550012345L message.message_id;
      Alcotest.(check int64) "author id" 4410L message.author_id
  | _ -> Alcotest.fail "bot message was not a created message"

let test_untrusted_payloads_are_rejected () =
  let payloads =
    [
      ( "message from a bot that predates the new fields",
        {|{"discord_id": 4410, "channel_id": 88421, "content": "hi", "event_type": "message"}|}
      );
      ( "unrelated event type",
        replace_first ~pattern:{|"message"|} ~by:{|"reaction_add"|} bot_message
      );
      ( "timestamp without a zone",
        replace_first ~pattern:"21:07:44+00:00" ~by:"21:07:44" bot_message );
      ("opt-out that names no member", {|{"event_type": "knowledge_opt_out"}|});
      ("not an object", "[1, 2]");
    ]
  in
  List.iter
    (fun (name, body) ->
      match Events.parse body with
      | Ok event ->
          Alcotest.failf "%s: accepted as %s" name (Events.event_type event)
      | Error _ -> ())
    payloads

let days count = Ptime.Span.of_int_s (count * 86_400)
let posted = Ptime.of_date_time ((2026, 10, 14), ((21, 7, 44), 0)) |> Option.get
let before span = Ptime.sub_span posted span |> Option.get

let policy : Policy.t =
  {
    watched_channels = Policy.Channels.singleton 88421L;
    minimum_membership = days 7;
    opt_in_wait = days 1;
  }

let eligible : Events.message_created =
  {
    message_id = 1L;
    channel_id = 88421L;
    parent_channel_id = None;
    reply_to_id = None;
    author_id = 4410L;
    author_is_bot = false;
    author_verified = true;
    author_joined_at = Some (before (days 400));
    content = "hello";
    created_at = posted;
  }

let verdict =
  Alcotest.testable
    (fun formatter verdict ->
      Format.pp_print_string formatter (Policy.verdict_name verdict))
    ( = )

let test_policy_judges_in_order () =
  let cases =
    [
      (Policy.Eligible, eligible);
      (Channel_not_watched, { eligible with channel_id = 5L });
      (Author_is_bot, { eligible with author_is_bot = true });
      (Author_not_verified, { eligible with author_verified = false });
      ( Author_too_new,
        { eligible with author_joined_at = Some (before (days 2)) } );
      (Empty_content, { eligible with content = "  \n" });
      ( Eligible,
        { eligible with channel_id = 5L; parent_channel_id = Some 88421L } );
      (Author_too_new, { eligible with author_joined_at = None });
    ]
  in
  List.iter
    (fun (want, event) ->
      Alcotest.check verdict (Policy.verdict_name want) want
        (Policy.judge policy event))
    cases

let () =
  Alcotest.run "knowledge"
    [
      ( "events",
        [
          Alcotest.test_case "bot payloads become events" `Quick
            test_bot_payloads_become_events;
          Alcotest.test_case "untrusted payloads are rejected" `Quick
            test_untrusted_payloads_are_rejected;
        ] );
      ( "policy",
        [
          Alcotest.test_case "judges in order" `Quick
            test_policy_judges_in_order;
        ] );
    ]
