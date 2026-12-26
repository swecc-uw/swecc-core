"""Officer commands that read a channel's history into the club knowledge base.

A run pages through one channel and its threads, oldest message first, and
sends each message to the knowledge service, which applies the same rules as
for live messages. After every page it sends a checkpoint; the service saves
it, and the next run of that channel continues from there.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, Optional, Union

import aiohttp
import discord
import mq.producers
from APIs.KnowledgeAPI import KnowledgeAPI, Marker
from discord import app_commands
from mq.capture import build_backfill_event
from mq.events import BackfillCheckpointEvent, MessageEvent

PAGE_SIZE = 100  # the most Discord returns for one history request
RETRY_DELAYS = (2, 4, 8, 16, 32)  # seconds before each new attempt at a failed request

NOT_OFFICER = "Only officers can use this command, in the SWECC server."
BAD_DATE = "`after` must be a date like 2026-01-31."
NOT_REACHED = "The knowledge service could not be reached, so nothing was started."
NONE_RUNNING = "No backfill is running."
NEVER_RAN = "No backfill has run since the bot last started."
STOPPING = "The backfill will stop after the page it is on."

RUNNING = "running"
FINISHED = "finished"
LIMIT_REACHED = "stopped at its message limit"
STOPPED = "stopped by an officer"
FAILED = "failed"

FROM_BOT = "from bots"
NOT_VERIFIED = "from authors who are not verified or have left"
NO_TEXT = "with no text"

Backfillable = Union[discord.TextChannel, discord.ForumChannel]


@dataclass
class BackfillOptions:
    after: Optional[datetime] = None
    limit: int = 5000
    pace: float = 1.0
    threads: bool = True
    dry_run: bool = True
    restart: bool = False


class BackfillFailed(Exception):
    pass


def skip_reason(event: MessageEvent) -> Optional[str]:
    """Why the knowledge service would refuse the message, as far as the bot can tell.

    The service checks again, and alone knows about membership age and opt-outs.
    """
    if event.author_is_bot:
        return FROM_BOT
    if not event.author_verified:
        return NOT_VERIFIED
    if not event.content.strip():
        return NO_TEXT
    return None


def is_temporary(error: Exception) -> bool:
    """discord.py has already waited out and retried rate limits by the time one reaches here."""
    if isinstance(error, discord.HTTPException):
        return error.status == 429 or error.status >= 500
    return isinstance(error, (aiohttp.ClientError, asyncio.TimeoutError, BackfillFailed))


def count(number: int, noun: str) -> str:
    return f"{number:,} {noun}" if number == 1 else f"{number:,} {noun}s"


def places(number: int) -> str:
    return "1 channel or thread" if number == 1 else f"{number:,} channels and threads"


@dataclass
class BackfillRun:
    channel: Backfillable
    options: BackfillOptions
    verified_role_id: int
    started_by: int
    publish: Callable[[object], Awaitable[bool]]
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    markers: Dict[int, Marker] = field(default_factory=dict)

    status: str = RUNNING
    stop_requested: bool = False
    read: int = 0
    sent: int = 0
    skipped: Dict[str, int] = field(default_factory=dict)
    channels_read: int = 0
    channels_unreadable: int = 0

    async def run(self) -> None:
        try:
            self.status = await self._read_all()
        except Exception as error:
            # The error names a request, never message text.
            logging.exception(f"knowledge backfill of channel {self.channel.id} failed")
            self.status = f"{FAILED} ({type(error).__name__})"

    async def _read_all(self) -> str:
        for target in await self._targets():
            try:
                stopped = await self._read(target)
            except (discord.Forbidden, discord.NotFound):
                self.channels_unreadable += 1
                continue
            self.channels_read += 1
            if stopped is not None:
                return stopped
        return FINISHED

    async def _targets(self) -> List[discord.abc.Messageable]:
        targets: List[discord.abc.Messageable] = []
        if isinstance(self.channel, discord.TextChannel):
            targets.append(self.channel)
        if self.options.threads:
            threads = {thread.id: thread for thread in self.channel.threads}

            async def archived():
                return [thread async for thread in self.channel.archived_threads(limit=None)]

            for thread in await self._attempt(archived):
                threads[thread.id] = thread
            # Private threads were written for the few people in them.
            targets += [thread for _, thread in sorted(threads.items()) if not thread.is_private()]
        return targets

    async def _read(self, target) -> Optional[str]:
        """Reads one channel or thread. Returns why the whole run must stop, if it must."""
        start = discord.utils.time_snowflake(self.options.after) if self.options.after else 0
        marker = None if self.options.restart else self.markers.get(target.id)
        # A marker that starts later than this run does not cover its older messages.
        resumed = marker is not None and marker.start <= start
        position = max(marker.last, start) if resumed else start
        range_start = marker.start if resumed else start
        newest = target.last_message_id

        while newest is not None and position < newest:
            if self.stop_requested:
                return STOPPED
            size = min(PAGE_SIZE, self.options.limit - self.read)
            if size <= 0:
                return LIMIT_REACHED

            async def page(after=position, size=size):
                history = target.history(
                    limit=size,
                    after=discord.Object(id=after) if after else None,
                    oldest_first=True,
                )
                return [message async for message in history]

            messages = await self._attempt(page)
            for message in messages:
                await self._handle(message)
            if messages:
                position = messages[-1].id
                if not self.options.dry_run:
                    await self._send(
                        BackfillCheckpointEvent(
                            channel_id=target.id,
                            parent_channel_id=(
                                target.parent_id if isinstance(target, discord.Thread) else None
                            ),
                            start_message_id=range_start,
                            last_message_id=position,
                        )
                    )
            await self.sleep(self.options.pace)
            if len(messages) < size:
                break
        return None

    async def _handle(self, message: discord.Message) -> None:
        self.read += 1
        event = build_backfill_event(message, self.verified_role_id)
        reason = skip_reason(event)
        if reason is not None:
            self.skipped[reason] = self.skipped.get(reason, 0) + 1
            return
        if not self.options.dry_run:
            await self._send(event)
        self.sent += 1

    async def _send(self, event) -> None:
        async def publish():
            if not await self.publish(event):
                raise BackfillFailed("the message queue did not accept an event")

        await self._attempt(publish)

    async def _attempt(self, request):
        for delay in (*RETRY_DELAYS, None):
            try:
                return await request()
            except Exception as error:
                if delay is None or not is_temporary(error):
                    raise
                logging.warning(
                    f"knowledge backfill: {type(error).__name__}, trying again in {delay}s"
                )
                await self.sleep(delay)

    def summary(self) -> str:
        kind = "Dry run of the knowledge backfill" if self.options.dry_run else "Knowledge backfill"
        lines = [
            f"{kind} of {self.channel.mention}, started by <@{self.started_by}>: {self.status}.",
            f"Read {count(self.read, 'message')} in {places(self.channels_read)}.",
        ]
        if self.options.dry_run:
            lines.append(
                f"Would send {self.sent:,} to the knowledge service. Nothing was sent or saved."
            )
        else:
            lines.append(
                f"Sent {self.sent:,} to the knowledge service, which also applies the "
                "membership-age and opt-out rules, so it may store fewer."
            )
        if self.skipped:
            reasons = ", ".join(f"{number:,} {reason}" for reason, number in self.skipped.items())
            lines.append(f"Skipped {reasons}.")
        if self.channels_unreadable:
            lines.append(f"Could not read {places(self.channels_unreadable)}.")
        if self.status not in (RUNNING, FINISHED) and not self.options.dry_run:
            lines.append("Run it again to continue from the saved position.")
        return "\n".join(lines)


def refusal(ctx: discord.Interaction, swecc_server: int, officer_role_id: int) -> Optional[str]:
    member = ctx.user
    if (
        ctx.guild is None
        or ctx.guild.id != swecc_server
        or not isinstance(member, discord.Member)
        or all(role.id != officer_role_id for role in member.roles)
    ):
        return NOT_OFFICER
    return None


def parse_date(text: Optional[str]) -> Optional[datetime]:
    if text is None:
        return None
    return datetime.strptime(text.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)


async def _refused(ctx: discord.Interaction) -> bool:
    refused = refusal(ctx, bot_context.swecc_server, bot_context.officer_role_id)
    if refused is not None:
        await ctx.response.send_message(refused, ephemeral=True)
    return refused is not None


async def _finish(run: BackfillRun) -> None:
    await run.run()
    admin_channel = client.get_channel(bot_context.admin_channel)
    if admin_channel is None:
        logging.warning("knowledge backfill ended, but the admin channel was not found")
        return
    try:
        await admin_channel.send(run.summary(), allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        logging.exception("could not post the knowledge backfill result")


async def start(
    ctx: discord.Interaction,
    channel: Backfillable,
    after: Optional[str] = None,
    limit: app_commands.Range[int, 1, 100_000] = 5000,
    pace: app_commands.Range[float, 0.2, 30.0] = 1.0,
    threads: bool = True,
    dry_run: bool = True,
    restart: bool = False,
):
    global current, task
    if await _refused(ctx):
        return
    try:
        cutoff = parse_date(after)
    except ValueError:
        await ctx.response.send_message(BAD_DATE, ephemeral=True)
        return
    if channel.guild.id != bot_context.swecc_server:
        await ctx.response.send_message(NOT_OFFICER, ephemeral=True)
        return
    if current is not None and current.status == RUNNING:
        await ctx.response.send_message(
            f"A backfill of {current.channel.mention} is already running. "
            "See `/knowledge backfill-status`.",
            ephemeral=True,
        )
        return

    # Claimed before the first await, so two officers cannot both start one.
    run = current = BackfillRun(
        channel=channel,
        options=BackfillOptions(cutoff, limit, pace, threads, dry_run, restart),
        verified_role_id=bot_context.verified_role_id,
        started_by=ctx.user.id,
        publish=mq.producers.publish_backfill_event,
    )
    await ctx.response.defer(ephemeral=True)
    try:
        state = await knowledge_api.backfill_state(channel.id)
    except Exception as error:
        logging.warning(f"knowledge backfill: no answer from the service ({type(error).__name__})")
        run.status = f"{FAILED} (knowledge service not reached)"
        await ctx.followup.send(NOT_REACHED, ephemeral=True)
        return
    if not state.watched:
        run.status = f"{FAILED} (channel not captured)"
        await ctx.followup.send(
            f"{channel.mention} is not captured for the knowledge base, so there is nothing "
            "to backfill. Channels are chosen with `KNOWLEDGE_CHANNEL_IDS`.",
            ephemeral=True,
        )
        return

    run.markers = state.markers
    task = asyncio.create_task(_finish(run))
    logging.info(
        f"knowledge backfill of channel {channel.id} started by {ctx.user.id}, dry_run={dry_run}"
    )
    kind = "a dry run of the backfill" if dry_run else "the backfill"
    await ctx.followup.send(
        f"Started {kind} of {channel.mention}. The knowledge base holds "
        f"{count(state.stored_messages, 'message')} from it now. The result is posted in "
        f"<#{bot_context.admin_channel}>; `/knowledge backfill-status` shows progress.",
        ephemeral=True,
    )


async def status(ctx: discord.Interaction):
    if await _refused(ctx):
        return
    await ctx.response.send_message(
        NEVER_RAN if current is None else current.summary(),
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )


async def stop(ctx: discord.Interaction):
    if await _refused(ctx):
        return
    if current is None or current.status != RUNNING:
        await ctx.response.send_message(NONE_RUNNING, ephemeral=True)
        return
    current.stop_requested = True
    logging.info(f"knowledge backfill stop requested by {ctx.user.id}")
    await ctx.response.send_message(STOPPING, ephemeral=True)


def register(group: app_commands.Group, discord_client, context) -> None:
    global client, bot_context, knowledge_api, current, task
    client = discord_client
    bot_context = context
    knowledge_api = KnowledgeAPI(context.knowledge_api_url, context.knowledge_api_key)
    current = None
    task = None

    describe = app_commands.describe(
        channel="The captured channel to read",
        after="Only messages from this date on, as YYYY-MM-DD (UTC)",
        limit="Most messages to read in this run (default 5000)",
        pace="Seconds to wait between pages of 100 messages (default 1)",
        threads="Also read the channel's public threads (default yes)",
        dry_run="Only count, send nothing (default yes)",
        restart="Ignore the saved position and read from the start (default no)",
    )
    group.command(
        name="backfill",
        description="Officers: read a channel's history into the knowledge base",
    )(describe(start))
    group.command(
        name="backfill-status", description="Officers: show the current or last backfill"
    )(status)
    group.command(name="backfill-stop", description="Officers: stop the running backfill")(stop)
