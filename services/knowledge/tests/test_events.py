import json
from collections.abc import Mapping

import pytest
from app.events import (
    MemberLeft,
    MemberOptedIn,
    MemberOptedOut,
    MessageCreated,
    MessageDeleted,
    MessageEdited,
    parse_event,
)
from pydantic import ValidationError

type Payload = Mapping[str, object]

BOT_MESSAGE: Payload = {
    "discord_id": 4410,
    "channel_id": 88421,
    "content": "got my invite 9 days after",
    "event_type": "message",
    "message_id": 1295550012345,
    "created_at": "2026-10-14T21:07:44+00:00",
    "parent_channel_id": None,
    "reply_to_id": None,
    "author_is_bot": False,
    "author_verified": True,
    "author_joined_at": "2025-09-01T00:00:00+00:00",
}
BOT_EDIT: Payload = {
    "message_id": 1295550012345,
    "channel_id": 88421,
    "content": "9 days",
    "edited_at": "2026-10-14T22:00:00+00:00",
    "event_type": "message_edit",
}
BOT_DELETE: Payload = {
    "message_id": 1295550012345,
    "channel_id": 88421,
    "event_type": "message_delete",
}
BOT_OPT_OUT: Payload = {
    "discord_id": 4410,
    "requested_at": "2026-10-14T22:07:44+00:00",
    "event_type": "knowledge_opt_out",
}
BOT_OPT_IN: Payload = {**BOT_OPT_OUT, "event_type": "knowledge_opt_in"}
BOT_LEAVE: Payload = {"discord_id": 4410, "event_type": "member_leave"}


def body(payload: Payload) -> bytes:
    return json.dumps(dict(payload)).encode()


def test_bot_message_payload_becomes_a_created_event() -> None:
    event = parse_event(body(BOT_MESSAGE))

    assert isinstance(event, MessageCreated)
    assert (event.message_id, event.author_id) == (1295550012345, 4410)
    assert event.created_at.utcoffset() is not None


def test_event_type_selects_edit_and_delete() -> None:
    assert isinstance(parse_event(body(BOT_EDIT)), MessageEdited)
    assert isinstance(parse_event(body(BOT_DELETE)), MessageDeleted)


def test_event_type_selects_opt_out_opt_in_and_leave() -> None:
    opt_out = parse_event(body(BOT_OPT_OUT))

    assert isinstance(opt_out, MemberOptedOut)
    assert (opt_out.author_id, opt_out.subject) == (4410, "member 4410")
    assert isinstance(parse_event(body(BOT_OPT_IN)), MemberOptedIn)
    assert isinstance(parse_event(body(BOT_LEAVE)), MemberLeft)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            {"discord_id": 4410, "channel_id": 88421, "content": "hi", "event_type": "message"},
            id="message from a bot that predates the new fields",
        ),
        pytest.param({**BOT_MESSAGE, "event_type": "reaction_add"}, id="unrelated event type"),
        pytest.param(
            {**BOT_MESSAGE, "created_at": "2026-10-14T21:07:44"}, id="timestamp without a zone"
        ),
        pytest.param({"event_type": "knowledge_opt_out"}, id="opt-out that names no member"),
    ],
)
def test_payloads_the_service_cannot_trust_are_rejected(payload: Payload) -> None:
    with pytest.raises(ValidationError):
        parse_event(body(payload))
