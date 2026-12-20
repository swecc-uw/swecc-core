from typing import Annotated, Literal

from app.ids import AuthorId, ChannelId, MessageId
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter


class Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class MessageCreated(Event):
    event_type: Literal["message"]
    message_id: MessageId
    channel_id: ChannelId
    parent_channel_id: ChannelId | None
    reply_to_id: MessageId | None
    author_id: AuthorId = Field(validation_alias="discord_id")
    author_is_bot: bool
    author_verified: bool
    author_joined_at: AwareDatetime | None
    content: str
    created_at: AwareDatetime


class MessageEdited(Event):
    event_type: Literal["message_edit"]
    message_id: MessageId
    channel_id: ChannelId
    content: str
    edited_at: AwareDatetime


class MessageDeleted(Event):
    event_type: Literal["message_delete"]
    message_id: MessageId
    channel_id: ChannelId


type DiscordEvent = Annotated[
    MessageCreated | MessageEdited | MessageDeleted, Field(discriminator="event_type")
]

_EVENT_ADAPTER: TypeAdapter[DiscordEvent] = TypeAdapter(DiscordEvent)


def parse_event(body: bytes) -> DiscordEvent:
    return _EVENT_ADAPTER.validate_json(body)
