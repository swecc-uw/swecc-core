from datetime import datetime

from app.ids import AuthorId, ChannelId, MessageId
from sqlalchemy import BigInteger, DateTime, Index, MetaData, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "knowledge"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class Message(Base):
    __tablename__ = "message"
    __table_args__ = (
        Index("ix_message_channel_created", "channel_id", "created_at"),
        Index("ix_message_author", "author_id"),
    )

    message_id: Mapped[MessageId] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    channel_id: Mapped[ChannelId] = mapped_column(BigInteger)
    parent_channel_id: Mapped[ChannelId | None] = mapped_column(BigInteger)
    reply_to_id: Mapped[MessageId | None] = mapped_column(BigInteger)
    author_id: Mapped[AuthorId] = mapped_column(BigInteger)
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OptOut(Base):
    __tablename__ = "opt_out"

    author_id: Mapped[AuthorId] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    opted_out_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
