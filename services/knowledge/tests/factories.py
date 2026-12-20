from datetime import UTC, datetime, timedelta

from app.events import (
    MemberLeft,
    MemberOptedIn,
    MemberOptedOut,
    MessageCreated,
    MessageDeleted,
    MessageEdited,
)
from app.ids import AuthorId, ChannelId, MessageId

WATCHED_CHANNEL = ChannelId(88421)
POSTED_AT = datetime(2026, 10, 14, 21, 7, 44, tzinfo=UTC)
MESSAGE_ID = MessageId(1295550012345)
AUTHOR = AuthorId(4410)


def created(**overrides: object) -> MessageCreated:
    fields: dict[str, object] = {
        "event_type": "message",
        "message_id": MESSAGE_ID,
        "channel_id": WATCHED_CHANNEL,
        "parent_channel_id": None,
        "reply_to_id": MessageId(1295549998877),
        "discord_id": AUTHOR,
        "author_is_bot": False,
        "author_verified": True,
        "author_joined_at": POSTED_AT - timedelta(days=400),
        "content": "got my invite 9 days after",
        "created_at": POSTED_AT,
    }
    return MessageCreated.model_validate(fields | overrides)


def edited(content: str, minutes_after_posting: int) -> MessageEdited:
    return MessageEdited(
        event_type="message_edit",
        message_id=MESSAGE_ID,
        channel_id=WATCHED_CHANNEL,
        content=content,
        edited_at=POSTED_AT + timedelta(minutes=minutes_after_posting),
    )


def deleted() -> MessageDeleted:
    return MessageDeleted(
        event_type="message_delete", message_id=MESSAGE_ID, channel_id=WATCHED_CHANNEL
    )


def opted_out(hours_after_posting: float = 1) -> MemberOptedOut:
    return MemberOptedOut(
        event_type="knowledge_opt_out",
        author_id=AUTHOR,
        requested_at=POSTED_AT + timedelta(hours=hours_after_posting),
    )


def opted_in(hours_after_posting: float) -> MemberOptedIn:
    return MemberOptedIn(
        event_type="knowledge_opt_in",
        author_id=AUTHOR,
        requested_at=POSTED_AT + timedelta(hours=hours_after_posting),
    )


def left() -> MemberLeft:
    return MemberLeft(event_type="member_leave", author_id=AUTHOR)
