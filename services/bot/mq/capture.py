from dataclasses import replace
from typing import Iterable, List, Optional

import discord
from mq.events import DiscordEventType, MessageDeleteEvent, MessageEditEvent, MessageEvent


def build_message_event(message: discord.Message, verified_role_id: int) -> MessageEvent:
    author = message.author
    channel = message.channel
    is_member = isinstance(author, discord.Member)
    is_thread = isinstance(channel, discord.Thread)
    joined_at = author.joined_at if is_member else None
    return MessageEvent(
        discord_id=author.id,
        channel_id=channel.id,
        content=message.content,
        message_id=message.id,
        created_at=message.created_at.isoformat(),
        parent_channel_id=channel.parent_id if is_thread else None,
        in_private_thread=is_thread and channel.is_private(),
        reply_to_id=message.reference.message_id if message.reference else None,
        author_is_bot=bool(author.bot),
        author_verified=is_member and any(role.id == verified_role_id for role in author.roles),
        author_joined_at=joined_at.isoformat() if joined_at else None,
    )


def build_backfill_event(message: discord.Message, verified_role_id: int) -> MessageEvent:
    """A message read from history. Its author is a plain user, and so unverified, once they have left."""
    return replace(
        build_message_event(message, verified_role_id),
        event_type=DiscordEventType.MESSAGE_BACKFILL,
    )


def build_edit_event(payload: discord.RawMessageUpdateEvent) -> Optional[MessageEditEvent]:
    content = payload.data.get("content")
    edited_at = payload.data.get("edited_timestamp")
    if content is None or edited_at is None:
        return None
    return MessageEditEvent(
        message_id=payload.message_id,
        channel_id=payload.channel_id,
        content=content,
        edited_at=edited_at,
    )


def build_delete_events(message_ids: Iterable[int], channel_id: int) -> List[MessageDeleteEvent]:
    return [
        MessageDeleteEvent(message_id=message_id, channel_id=channel_id)
        for message_id in message_ids
    ]
