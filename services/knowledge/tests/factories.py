from datetime import UTC, datetime, timedelta

from app.events import MessageCreated, MessageDeleted, MessageEdited
from app.ids import AuthorId, ChannelId, MessageId

WATCHED_CHANNEL = ChannelId(88421)
POSTED_AT = datetime(2026, 10, 14, 21, 7, 44, tzinfo=UTC)
MESSAGE_ID = MessageId(1295550012345)


def created(**overrides: object) -> MessageCreated:
    fields: dict[str, object] = {
        "event_type": "message",
        "message_id": MESSAGE_ID,
        "channel_id": WATCHED_CHANNEL,
        "parent_channel_id": None,
        "reply_to_id": MessageId(1295549998877),
        "discord_id": AuthorId(4410),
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
