import argparse
import asyncio
import sys

from app.config import Settings
from app.ids import AuthorId, ChannelId, MessageId
from app.models import Message, OptOut
from app.store import ChannelStats, MessageStore
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

PREVIEW_LENGTH = 70


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="python -m app.admin", description="Inspect and remove stored Discord messages."
    )
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("stats", help="message and author counts per watched channel")
    listing = commands.add_parser("list", help="most recent stored messages")
    listing.add_argument("--channel", type=int)
    listing.add_argument("--author", type=int)
    listing.add_argument("--limit", type=int, default=20)
    show = commands.add_parser("show", help="one stored message in full")
    show.add_argument("message_id", type=int)
    delete = commands.add_parser("delete", help="remove one stored message")
    delete.add_argument("message_id", type=int)
    purge = commands.add_parser("purge-author", help="remove every stored message by one author")
    purge.add_argument("author_id", type=int)
    purge.add_argument("--yes", action="store_true", help="required to confirm the removal")
    commands.add_parser("opt-outs", help="members who opted out, most recent first")
    return root


async def run(arguments: argparse.Namespace, store: MessageStore) -> str:
    match arguments.command:
        case "stats":
            return _stats(await store.stats())
        case "list":
            messages = await store.recent(
                channel_id=None if arguments.channel is None else ChannelId(arguments.channel),
                author_id=None if arguments.author is None else AuthorId(arguments.author),
                limit=arguments.limit,
            )
            return _listing(messages)
        case "show":
            message = await store.get(MessageId(arguments.message_id))
            return "not stored" if message is None else _detail(message)
        case "delete":
            deleted = await store.delete(MessageId(arguments.message_id))
            return "deleted 1 message" if deleted else "not stored"
        case "purge-author":
            if not arguments.yes:
                return "nothing removed: pass --yes to confirm"
            removed = await store.delete_by_author(AuthorId(arguments.author_id))
            return f"deleted {removed} messages"
        case "opt-outs":
            return _opt_outs(await store.opt_outs())
        case _:
            raise ValueError(arguments.command)


def _stats(stats: tuple[ChannelStats, ...]) -> str:
    if not stats:
        return "no messages stored"
    lines = [f"{'channel':<22}{'messages':>10}{'authors':>9}  newest"]
    lines += [
        f"{row.channel_id:<22}{row.messages:>10}{row.authors:>9}  {row.newest:%Y-%m-%d %H:%M}"
        for row in stats
    ]
    lines.append(f"{'total':<22}{sum(row.messages for row in stats):>10}")
    return "\n".join(lines)


def _listing(messages: tuple[Message, ...]) -> str:
    if not messages:
        return "no messages stored"
    lines = [f"{'posted':<18}{'message':<21}{'author':<10}text"]
    lines += [
        f"{message.created_at:%Y-%m-%d %H:%M}  {message.message_id:<21}{message.author_id:<10}"
        f"{_preview(message.content)}"
        for message in messages
    ]
    return "\n".join(lines)


def _opt_outs(opt_outs: tuple[OptOut, ...]) -> str:
    if not opt_outs:
        return "no members have opted out"
    lines = [f"{'opted out':<18}author"]
    lines += [f"{row.opted_out_at:%Y-%m-%d %H:%M}  {row.author_id}" for row in opt_outs]
    return "\n".join(lines)


def _detail(message: Message) -> str:
    fields = {
        "message": message.message_id,
        "channel": message.channel_id,
        "parent channel": message.parent_channel_id,
        "reply to": message.reply_to_id,
        "author": message.author_id,
        "posted": message.created_at,
        "edited": message.edited_at,
        "stored": message.stored_at,
    }
    lines = [f"{label:<16}{value}" for label, value in fields.items() if value is not None]
    return "\n".join([*lines, "", message.content])


def _preview(content: str) -> str:
    flat = " ".join(content.split())
    return flat if len(flat) <= PREVIEW_LENGTH else f"{flat[: PREVIEW_LENGTH - 1]}…"


async def _main(arguments: argparse.Namespace) -> str:
    engine = create_async_engine(Settings().database_url)
    try:
        return await run(arguments, MessageStore(async_sessionmaker(engine)))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.stdout.write(asyncio.run(_main(parser().parse_args())) + "\n")
