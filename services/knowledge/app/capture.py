from dataclasses import dataclass
from enum import StrEnum
from typing import assert_never

from app.events import DiscordEvent, MessageCreated, MessageDeleted, MessageEdited
from app.policy import CapturePolicy, Verdict
from app.store import MessageStore


class Applied(StrEnum):
    STORED = "stored"
    ALREADY_STORED = "already_stored"
    EDITED = "edited"
    EDIT_IGNORED = "edit_ignored"
    DELETED = "deleted"
    DELETE_IGNORED = "delete_ignored"


@dataclass(frozen=True)
class Skipped:
    verdict: Verdict

    def __str__(self) -> str:
        return f"skipped ({self.verdict})"


type Outcome = Applied | Skipped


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
            case _:
                assert_never(event)

    async def _create(self, event: MessageCreated) -> Outcome:
        verdict = self._policy.judge(event)
        if verdict is not Verdict.ELIGIBLE:
            return Skipped(verdict)
        stored = await self._store.insert(event)
        return Applied.STORED if stored else Applied.ALREADY_STORED
