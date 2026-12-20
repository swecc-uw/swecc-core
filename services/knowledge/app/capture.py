from dataclasses import dataclass
from enum import StrEnum
from typing import assert_never

from app.events import (
    DiscordEvent,
    MemberLeft,
    MemberOptedIn,
    MemberOptedOut,
    MessageCreated,
    MessageDeleted,
    MessageEdited,
)
from app.policy import CapturePolicy, Verdict
from app.store import MessageStore, OptInResult


class Applied(StrEnum):
    STORED = "stored"
    ALREADY_STORED = "already_stored"
    EDITED = "edited"
    EDIT_IGNORED = "edit_ignored"
    DELETED = "deleted"
    DELETE_IGNORED = "delete_ignored"
    OPTED_IN = "opted_in"
    OPT_IN_IGNORED = "opt_in_ignored"
    OPT_IN_TOO_SOON = "opt_in_too_soon"


@dataclass(frozen=True)
class Skipped:
    verdict: Verdict

    def __str__(self) -> str:
        return f"skipped ({self.verdict})"


class PurgeReason(StrEnum):
    OPTED_OUT = "opted_out"
    LEFT_SERVER = "left_server"


@dataclass(frozen=True)
class Purged:
    reason: PurgeReason
    messages: int

    def __str__(self) -> str:
        return f"{self.reason}, removed {self.messages} messages"


type Outcome = Applied | Skipped | Purged

_OPT_IN_OUTCOMES = {
    OptInResult.OPTED_IN: Applied.OPTED_IN,
    OptInResult.NOT_OPTED_OUT: Applied.OPT_IN_IGNORED,
    OptInResult.TOO_SOON: Applied.OPT_IN_TOO_SOON,
}


class CaptureService:
    def __init__(self, policy: CapturePolicy, store: MessageStore) -> None:
        self._policy = policy
        self._store = store

    async def handle(self, event: DiscordEvent) -> Outcome:
        match event:
            case MessageCreated():
                return await self._create(event)
            case MessageEdited():
                edited = await self._store.edit(event)
                return Applied.EDITED if edited else Applied.EDIT_IGNORED
            case MessageDeleted():
                deleted = await self._store.delete(event.message_id)
                return Applied.DELETED if deleted else Applied.DELETE_IGNORED
            case MemberOptedOut():
                removed = await self._store.opt_out(event.author_id, event.requested_at)
                return Purged(PurgeReason.OPTED_OUT, removed)
            case MemberOptedIn():
                result = await self._store.opt_in(
                    event.author_id, event.requested_at, self._policy.opt_in_wait
                )
                return _OPT_IN_OUTCOMES[result]
            case MemberLeft():
                removed = await self._store.delete_by_author(event.author_id)
                return Purged(PurgeReason.LEFT_SERVER, removed)
            case _:
                assert_never(event)

    async def _create(self, event: MessageCreated) -> Outcome:
        verdict = self._policy.judge(event)
        if verdict is not Verdict.ELIGIBLE:
            return Skipped(verdict)
        if await self._store.is_opted_out(event.author_id):
            return Skipped(Verdict.AUTHOR_OPTED_OUT)
        stored = await self._store.insert(event)
        return Applied.STORED if stored else Applied.ALREADY_STORED
