import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

import discord
from mq.capture import (
    build_backfill_event,
    build_delete_events,
    build_edit_event,
    build_message_event,
)
from mq.events import DiscordEventType

VERIFIED_ROLE_ID = 666
POSTED_AT = datetime(2026, 10, 14, 21, 7, 44, tzinfo=timezone.utc)
JOINED_AT = datetime(2025, 9, 1, tzinfo=timezone.utc)


def make_member(role_ids, bot=False):
    member = MagicMock(spec=discord.Member)
    member.id = 4410
    member.bot = bot
    member.joined_at = JOINED_AT
    member.roles = [MagicMock(id=role_id) for role_id in role_ids]
    return member


def make_message(author, channel, reference=None):
    message = MagicMock(spec=discord.Message)
    message.id = 1295550012345
    message.author = author
    message.channel = channel
    message.content = "got my invite 9 days after"
    message.created_at = POSTED_AT
    message.reference = reference
    return message


def make_channel(spec, channel_id, parent_id=None, private=False):
    channel = MagicMock(spec=spec)
    channel.id = channel_id
    channel.parent_id = parent_id
    if spec is discord.Thread:
        channel.is_private.return_value = private
    return channel


def test_channel_message_carries_identity_time_and_eligibility_fields():
    message = make_message(
        make_member([VERIFIED_ROLE_ID]), make_channel(discord.TextChannel, 88421)
    )

    event = build_message_event(message, VERIFIED_ROLE_ID)

    assert json.loads(json.dumps(event.__dict__)) == {
        "discord_id": 4410,
        "channel_id": 88421,
        "content": "got my invite 9 days after",
        "event_type": "message",
        "message_id": 1295550012345,
        "created_at": "2026-10-14T21:07:44+00:00",
        "parent_channel_id": None,
        "in_private_thread": False,
        "reply_to_id": None,
        "author_is_bot": False,
        "author_verified": True,
        "author_joined_at": "2025-09-01T00:00:00+00:00",
    }


def test_thread_message_reports_parent_channel():
    message = make_message(
        make_member([VERIFIED_ROLE_ID]), make_channel(discord.Thread, 99001, parent_id=88421)
    )

    event = build_message_event(message, VERIFIED_ROLE_ID)

    assert (event.channel_id, event.parent_channel_id) == (99001, 88421)
    assert event.in_private_thread is False


def test_private_thread_message_says_so():
    message = make_message(
        make_member([VERIFIED_ROLE_ID]),
        make_channel(discord.Thread, 99001, parent_id=88421, private=True),
    )

    assert build_message_event(message, VERIFIED_ROLE_ID).in_private_thread is True


def test_reply_reports_the_message_it_answers():
    reference = MagicMock(spec=discord.MessageReference)
    reference.message_id = 1295549998877
    message = make_message(
        make_member([VERIFIED_ROLE_ID]), make_channel(discord.TextChannel, 88421), reference
    )

    assert build_message_event(message, VERIFIED_ROLE_ID).reply_to_id == 1295549998877


def test_member_without_verified_role_is_not_verified():
    message = make_message(make_member([111]), make_channel(discord.TextChannel, 88421))

    assert build_message_event(message, VERIFIED_ROLE_ID).author_verified is False


def test_author_outside_a_guild_has_no_join_date_and_is_not_verified():
    user = MagicMock(spec=discord.User)
    user.id = 4410
    user.bot = False
    message = make_message(user, make_channel(discord.DMChannel, 5))

    event = build_message_event(message, VERIFIED_ROLE_ID)

    assert (event.author_verified, event.author_joined_at) == (False, None)


def make_update(data):
    payload = MagicMock(spec=discord.RawMessageUpdateEvent)
    payload.message_id = 1295550012345
    payload.channel_id = 88421
    payload.data = data
    return payload


def test_edit_event_carries_new_content_and_edit_time():
    event = build_edit_event(
        make_update({"content": "9 days", "edited_timestamp": "2026-10-14T22:00:00+00:00"})
    )

    assert event is not None
    assert json.loads(json.dumps(event.__dict__)) == {
        "message_id": 1295550012345,
        "channel_id": 88421,
        "content": "9 days",
        "edited_at": "2026-10-14T22:00:00+00:00",
        "event_type": "message_edit",
    }


def test_update_without_an_edit_timestamp_is_not_an_edit():
    assert build_edit_event(make_update({"content": "9 days", "edited_timestamp": None})) is None
    assert build_edit_event(make_update({"embeds": []})) is None


def test_delete_events_cover_every_message_id():
    events = build_delete_events([1, 2], 88421)

    assert [(e.message_id, e.channel_id, e.event_type) for e in events] == [
        (1, 88421, DiscordEventType.MESSAGE_DELETE),
        (2, 88421, DiscordEventType.MESSAGE_DELETE),
    ]


def test_history_message_is_the_live_event_under_its_own_type():
    message = make_message(
        make_member([VERIFIED_ROLE_ID]), make_channel(discord.Thread, 90001, parent_id=88421)
    )

    live = build_message_event(message, VERIFIED_ROLE_ID).__dict__
    backfilled = build_backfill_event(message, VERIFIED_ROLE_ID).__dict__

    assert backfilled.pop("event_type") is DiscordEventType.MESSAGE_BACKFILL
    assert live.pop("event_type") is DiscordEventType.MESSAGE
    assert backfilled == live
