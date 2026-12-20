from typing import Annotated, Literal

from app.ids import AuthorId, ChannelId, MessageId
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter


class Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)


class MessageEvent(Event):
    message_id: MessageId

    @property
    def subject(self) -> str:
        return f"message {self.message_id}"


class MemberEvent(Event):
    author_id: AuthorId = Field(validation_alias="discord_id")

    @property
    def subject(self) -> str:
        return f"member {self.author_id}"


class MessageCreated(MessageEvent):
    event_type: Literal["message"]
    channel_id: ChannelId
    parent_channel_id: ChannelId | None
    reply_to_id: MessageId | None
    author_id: AuthorId = Field(validation_alias="discord_id")
    author_is_bot: bool
    author_verified: bool
    author_joined_at: AwareDatetime | None
    content: str
    created_at: AwareDatetime


class MessageEdited(MessageEvent):
    event_type: Literal["message_edit"]
    channel_id: ChannelId
    content: str
    edited_at: AwareDatetime


class MessageDeleted(MessageEvent):
    event_type: Literal["message_delete"]
    channel_id: ChannelId


class MemberOptedOut(MemberEvent):
    event_type: Literal["knowledge_opt_out"]
    requested_at: AwareDatetime


class MemberOptedIn(MemberEvent):
    event_type: Literal["knowledge_opt_in"]
    requested_at: AwareDatetime


class MemberLeft(MemberEvent):
    event_type: Literal["member_leave"]


type DiscordEvent = Annotated[
    MessageCreated | MessageEdited | MessageDeleted | MemberOptedOut | MemberOptedIn | MemberLeft,
    Field(discriminator="event_type"),
]

_EVENT_ADAPTER: TypeAdapter[DiscordEvent] = TypeAdapter(DiscordEvent)


def parse_event(body: bytes) -> DiscordEvent:
    return _EVENT_ADAPTER.validate_json(body)
