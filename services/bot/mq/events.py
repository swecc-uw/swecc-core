from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional


class DiscordEventType(str, Enum):
    MESSAGE = "message"
    ATTENDANCE = "attendance"
    CHANNEL_SNAPSHOT = "channel_snapshot"
    COHORT_STATS_UPDATE = "cohort_stats_update"
    REACTION_ADD = "reaction_add"
    REACTION_REMOVE = "reaction_remove"
    MESSAGE_EDIT = "message_edit"
    MESSAGE_DELETE = "message_delete"
    CHANNEL_DELETE = "channel_delete"
    KNOWLEDGE_OPT_OUT = "knowledge_opt_out"
    KNOWLEDGE_OPT_IN = "knowledge_opt_in"
    KNOWLEDGE_BLOCK = "knowledge_block"
    KNOWLEDGE_UNBLOCK = "knowledge_unblock"
    MEMBER_LEAVE = "member_leave"
    MESSAGE_BACKFILL = "message_backfill"
    KNOWLEDGE_BACKFILL_CHECKPOINT = "knowledge_backfill_checkpoint"


@dataclass
class MessageEvent:
    discord_id: int
    channel_id: int
    content: str
    event_type: DiscordEventType = DiscordEventType.MESSAGE
    message_id: Optional[int] = None
    created_at: Optional[str] = None
    parent_channel_id: Optional[int] = None
    in_private_thread: bool = False
    reply_to_id: Optional[int] = None
    author_is_bot: bool = False
    author_verified: bool = False
    author_joined_at: Optional[str] = None


@dataclass
class MessageEditEvent:
    message_id: int
    channel_id: int
    content: str
    edited_at: str
    event_type: DiscordEventType = DiscordEventType.MESSAGE_EDIT


@dataclass
class MessageDeleteEvent:
    message_id: int
    channel_id: int
    event_type: DiscordEventType = DiscordEventType.MESSAGE_DELETE


@dataclass
class ChannelDeleteEvent:
    """A deleted channel or thread; Discord documents no delete events for its messages."""

    channel_id: int
    event_type: DiscordEventType = DiscordEventType.CHANNEL_DELETE


@dataclass
class KnowledgePreferenceEvent:
    discord_id: int
    requested_at: str
    event_type: DiscordEventType


@dataclass
class KnowledgeBlockEvent:
    discord_id: int
    officer_id: int
    requested_at: str
    event_type: DiscordEventType = DiscordEventType.KNOWLEDGE_BLOCK


@dataclass
class KnowledgeUnblockEvent:
    discord_id: int
    requested_at: str
    event_type: DiscordEventType = DiscordEventType.KNOWLEDGE_UNBLOCK


@dataclass
class MemberLeaveEvent:
    discord_id: int
    left_at: str
    event_type: DiscordEventType = DiscordEventType.MEMBER_LEAVE


@dataclass
class BackfillCheckpointEvent:
    """Every message of the channel above start_message_id and up to last_message_id was sent."""

    channel_id: int
    parent_channel_id: Optional[int]
    start_message_id: int
    last_message_id: int
    event_type: DiscordEventType = DiscordEventType.KNOWLEDGE_BACKFILL_CHECKPOINT


@dataclass
class AttendanceEvent:
    discord_id: int
    session_key: str
    event_type: DiscordEventType = DiscordEventType.ATTENDANCE


@dataclass
class ChannelSnapshot:
    channels: List[Dict[str, Any]]
    event_type: DiscordEventType = DiscordEventType.CHANNEL_SNAPSHOT


@dataclass
class CohortStatsUpdate:
    discord_id: int
    stat_url: str
    cohort_name: Optional[str] = None
    event_type: DiscordEventType = DiscordEventType.COHORT_STATS_UPDATE


@dataclass
class ReactionEvent:
    discord_id: int
    channel_id: int
    message_id: int
    emoji: str
    event_type: DiscordEventType
