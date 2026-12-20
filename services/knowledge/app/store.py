from dataclasses import dataclass
from datetime import datetime

from app.events import MessageCreated, MessageEdited
from app.ids import AuthorId, ChannelId, MessageId
from app.models import Message
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.dml import ReturningDelete, ReturningInsert, ReturningUpdate

type ReturningStatement = (
    ReturningInsert[MessageId] | ReturningUpdate[MessageId] | ReturningDelete[MessageId]
)


@dataclass(frozen=True)
class ChannelStats:
    channel_id: ChannelId
    messages: int
    authors: int
    newest: datetime


class MessageStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def insert(self, event: MessageCreated) -> bool:
        statement = (
            insert(Message)
            .values(
                message_id=event.message_id,
                channel_id=event.channel_id,
                parent_channel_id=event.parent_channel_id,
                reply_to_id=event.reply_to_id,
                author_id=event.author_id,
                content=event.content,
                created_at=event.created_at,
            )
            .on_conflict_do_nothing(index_elements=[Message.message_id])
            .returning(Message.message_id)
        )
        return await self._changed_a_row(statement)

    async def edit(self, event: MessageEdited) -> bool:
        statement = (
            update(Message)
            .where(
                Message.message_id == event.message_id,
                or_(Message.edited_at.is_(None), Message.edited_at < event.edited_at),
            )
            .values(content=event.content, edited_at=event.edited_at)
            .returning(Message.message_id)
        )
        return await self._changed_a_row(statement)

    async def delete(self, message_id: MessageId) -> bool:
        statement = (
            delete(Message).where(Message.message_id == message_id).returning(Message.message_id)
        )
        return await self._changed_a_row(statement)

    async def get(self, message_id: MessageId) -> Message | None:
        async with self._sessions() as session:
            return await session.get(Message, message_id)

    async def delete_by_author(self, author_id: AuthorId) -> int:
        statement = (
            delete(Message).where(Message.author_id == author_id).returning(Message.message_id)
        )
        async with self._sessions.begin() as session:
            return len((await session.execute(statement)).all())

    async def stats(self) -> tuple[ChannelStats, ...]:
        watched = func.coalesce(Message.parent_channel_id, Message.channel_id)
        statement = (
            select(
                watched,
                func.count(),
                func.count(Message.author_id.distinct()),
                func.max(Message.created_at),
            )
            .group_by(watched)
            .order_by(func.count().desc())
        )
        async with self._sessions() as session:
            rows = (await session.execute(statement)).all()
        return tuple(
            ChannelStats(ChannelId(channel), messages, authors, newest)
            for channel, messages, authors, newest in rows
        )

    async def recent(
        self, *, channel_id: ChannelId | None, author_id: AuthorId | None, limit: int
    ) -> tuple[Message, ...]:
        statement = select(Message).order_by(Message.created_at.desc()).limit(limit)
        if channel_id is not None:
            statement = statement.where(
                or_(Message.channel_id == channel_id, Message.parent_channel_id == channel_id)
            )
        if author_id is not None:
            statement = statement.where(Message.author_id == author_id)
        async with self._sessions() as session:
            return tuple((await session.execute(statement)).scalars())

    async def _changed_a_row(self, statement: ReturningStatement) -> bool:
        async with self._sessions.begin() as session:
            result = await session.execute(statement)
            return result.scalar_one_or_none() is not None
