from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Sequence, Tuple

import aiohttp


@dataclass
class Marker:
    """An earlier backfill sent every message above start and up to last."""

    start: int
    last: int


@dataclass
class BackfillState:
    watched: bool
    stored_messages: int
    markers: Dict[int, Marker]


@dataclass
class AuthorStatus:
    stored: int
    blocked: bool


@dataclass
class ModerationStatus:
    message_authors: Dict[int, int]  # stored messages only
    authors: Dict[int, AuthorStatus]


@dataclass
class BlockedMember:
    author_id: int
    blocked_at: datetime
    blocked_by: int


def auth_headers(api_key: str) -> Dict[str, str]:
    """What the knowledge service requires on every route but /health."""
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


class KnowledgeAPI:
    def __init__(self, url: str, api_key: str):
        self.url = url.rstrip("/")
        self._headers = auth_headers(api_key)

    async def _get(self, path: str, params: Sequence[Tuple[str, str]] = ()) -> Any:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout, headers=self._headers) as session:
            async with session.get(f"{self.url}{path}", params=list(params)) as response:
                response.raise_for_status()
                return await response.json()

    async def backfill_state(self, channel_id: int) -> BackfillState:
        """Whether the channel is captured, and where earlier backfills stopped in it and its threads."""
        body = await self._get("/backfill/progress", [("channel_id", str(channel_id))])
        return BackfillState(
            watched=body["watched"],
            stored_messages=body["stored_messages"],
            markers={
                row["channel_id"]: Marker(row["start_message_id"], row["last_message_id"])
                for row in body["channels"]
            },
        )

    async def moderation_status(
        self, message_ids: Sequence[int], author_ids: Sequence[int] = ()
    ) -> ModerationStatus:
        """Who wrote those of the messages that are stored, and where their authors stand."""
        params = [("message_id", str(message)) for message in message_ids]
        params += [("author_id", str(author)) for author in author_ids]
        body = await self._get("/moderation", params)
        return ModerationStatus(
            message_authors={row["message_id"]: row["author_id"] for row in body["messages"]},
            authors={
                row["author_id"]: AuthorStatus(row["stored_messages"], row["blocked"])
                for row in body["authors"]
            },
        )

    async def blocked_members(self) -> List[BlockedMember]:
        """Newest block first."""
        body = await self._get("/moderation/blocked")
        return [
            BlockedMember(
                row["author_id"],
                datetime.fromisoformat(row["blocked_at"]),
                row["blocked_by"],
            )
            for row in body["members"]
        ]
