from dataclasses import dataclass
from typing import Dict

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


class KnowledgeAPI:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    async def backfill_state(self, channel_id: int) -> BackfillState:
        """Whether the channel is captured, and where earlier backfills stopped in it and its threads."""
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                f"{self.url}/backfill/progress", params={"channel_id": str(channel_id)}
            ) as response:
                response.raise_for_status()
                body = await response.json()
        return BackfillState(
            watched=body["watched"],
            stored_messages=body["stored_messages"],
            markers={
                row["channel_id"]: Marker(row["start_message_id"], row["last_message_id"])
                for row in body["channels"]
            },
        )
