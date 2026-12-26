import logging
import math
import time
from datetime import datetime, timezone
from typing import Callable, Dict, Optional

import discord
import mq.producers
from discord import app_commands
from mq.events import DiscordEventType, KnowledgePreferenceEvent

from . import backfill, moderation

NOT_IN_SERVER = "Run this command in the SWECC server."
NOT_VERIFIED = (
    "Only messages from verified members are stored for the club knowledge base, "
    "so none of yours are stored and there is nothing to change."
)
NOT_RECORDED = "Your request could not be recorded. Please try again in a few minutes."


class MemberCooldown:
    """Allows each member one use per period. Kept in memory, so it resets when the bot restarts."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic):
        self._seconds = seconds
        self._clock = clock
        self._free_at: Dict[int, float] = {}

    def claim(self, member_id: int) -> float:
        """Returns 0 and starts the member's cooldown, or the seconds left on a running one."""
        now = self._clock()
        self._free_at = {member: free for member, free in self._free_at.items() if free > now}
        remaining = self._free_at.get(member_id, now) - now
        if remaining > 0:
            return remaining
        self._free_at[member_id] = now + self._seconds
        return 0

    def release(self, member_id: int) -> None:
        self._free_at.pop(member_id, None)


def refusal(ctx: discord.Interaction, swecc_server: int, verified_role_id: int) -> Optional[str]:
    if ctx.guild is None or ctx.guild.id != swecc_server:
        return NOT_IN_SERVER
    member = ctx.user
    if not isinstance(member, discord.Member) or all(
        role.id != verified_role_id for role in member.roles
    ):
        return NOT_VERIFIED
    return None


def wait_message(seconds: float) -> str:
    minutes = math.ceil(seconds / 60)
    unit = "minute" if minutes == 1 else "minutes"
    return f"You changed this setting recently. Try again in {minutes} {unit}."


def opt_out_confirmation(wait_hours: int) -> str:
    return (
        "Your opt-out was recorded. Your messages will no longer be stored for the club "
        "knowledge base, and any already stored will be removed shortly. "
        f"You can opt back in with `/knowledge opt-in` once {wait_hours} hours have passed."
    )


def opt_in_confirmation(wait_hours: int) -> str:
    return (
        "Your opt-in was recorded. It takes effect only if you opted out at least "
        f"{wait_hours} hours ago; if it has been less, run this again later. "
        "Messages removed when you opted out are not restored."
    )


async def request_preference(
    ctx: discord.Interaction, event_type: DiscordEventType, publish, confirmation: str
) -> None:
    refused = refusal(ctx, bot_context.swecc_server, bot_context.verified_role_id)
    if refused is not None:
        await ctx.response.send_message(refused, ephemeral=True)
        return
    remaining = cooldown.claim(ctx.user.id)
    if remaining > 0:
        await ctx.response.send_message(wait_message(remaining), ephemeral=True)
        return

    await ctx.response.defer(ephemeral=True)
    event = KnowledgePreferenceEvent(
        discord_id=ctx.user.id,
        requested_at=datetime.now(timezone.utc).isoformat(),
        event_type=event_type,
    )
    try:
        published = await publish(event)
    except Exception:
        logging.exception(f"could not publish {event_type.value} for member {ctx.user.id}")
        published = False
    if not published:
        cooldown.release(ctx.user.id)
        await ctx.followup.send(NOT_RECORDED, ephemeral=True)
        return
    await ctx.followup.send(confirmation, ephemeral=True)


async def opt_out(ctx: discord.Interaction):
    await request_preference(
        ctx,
        DiscordEventType.KNOWLEDGE_OPT_OUT,
        mq.producers.publish_knowledge_opt_out_event,
        opt_out_confirmation(bot_context.knowledge_opt_in_wait_hours),
    )


async def opt_in(ctx: discord.Interaction):
    await request_preference(
        ctx,
        DiscordEventType.KNOWLEDGE_OPT_IN,
        mq.producers.publish_knowledge_opt_in_event,
        opt_in_confirmation(bot_context.knowledge_opt_in_wait_hours),
    )


def setup(client, context):
    global bot_context, cooldown
    bot_context = context
    cooldown = MemberCooldown(context.knowledge_command_cooldown_seconds)

    group = app_commands.Group(
        name="knowledge", description="Control whether your messages feed the club knowledge base"
    )
    group.command(
        name="opt-out",
        description="Stop storing your messages for the knowledge base and remove stored ones",
    )(opt_out)
    group.command(
        name="opt-in", description="Let your messages be stored for the knowledge base again"
    )(opt_in)
    backfill.register(group, client, context)
    moderation.register(group, client, context)
    client.tree.add_command(group)
