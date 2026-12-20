from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from app.events import MessageCreated
from app.ids import ChannelId


class Verdict(StrEnum):
    ELIGIBLE = "eligible"
    CHANNEL_NOT_WATCHED = "channel_not_watched"
    AUTHOR_IS_BOT = "author_is_bot"
    AUTHOR_NOT_VERIFIED = "author_not_verified"
    AUTHOR_TOO_NEW = "author_too_new"
    EMPTY_CONTENT = "empty_content"
    AUTHOR_OPTED_OUT = "author_opted_out"


@dataclass(frozen=True)
class CapturePolicy:
    watched_channels: frozenset[ChannelId]
    minimum_membership: timedelta
    opt_in_wait: timedelta

    def judge(self, event: MessageCreated) -> Verdict:
        if not self._watches(event):
            return Verdict.CHANNEL_NOT_WATCHED
        if event.author_is_bot:
            return Verdict.AUTHOR_IS_BOT
        if not event.author_verified:
            return Verdict.AUTHOR_NOT_VERIFIED
        if not self._member_long_enough(event):
            return Verdict.AUTHOR_TOO_NEW
        if not event.content.strip():
            return Verdict.EMPTY_CONTENT
        return Verdict.ELIGIBLE

    def _watches(self, event: MessageCreated) -> bool:
        return (
            event.channel_id in self.watched_channels
            or event.parent_channel_id in self.watched_channels
        )

    def _member_long_enough(self, event: MessageCreated) -> bool:
        if event.author_joined_at is None:
            return False
        return event.created_at - event.author_joined_at >= self.minimum_membership
