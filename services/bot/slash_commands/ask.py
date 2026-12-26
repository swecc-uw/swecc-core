import logging
import math
from typing import Any, Dict, List, Optional

import aiohttp
import discord
from APIs.KnowledgeAPI import auth_headers
from discord import app_commands

NOT_IN_SERVER = "Run this command in the SWECC server."
NOT_VERIFIED = "Only verified members can ask the club knowledge base."
NOTHING_FOUND = "The club has no notes on that yet."
NOT_ANSWERED = "Your question could not be answered right now. Please try again in a few minutes."
SERVER_LIMIT = "The club has reached today's limit of questions. Try again later."
DISCLAIMER = (
    "-# Written by a model from members' messages. Members can be wrong, so check the sources."
)

MAX_QUESTION_LENGTH = 300
MAX_MESSAGE_LENGTH = 2000
MAX_THREAD_NAME_LENGTH = 90
# The model call behind the knowledge service can take most of a minute. The
# service gives up first, after askTimeout in its main.go.
REQUEST_TIMEOUT_SECONDS = 75
NO_MENTIONS = discord.AllowedMentions.none()


def refusal(ctx: discord.Interaction, swecc_server: int, verified_role_id: int) -> Optional[str]:
    if ctx.guild is None or ctx.guild.id != swecc_server:
        return NOT_IN_SERVER
    member = ctx.user
    if not isinstance(member, discord.Member) or all(
        role.id != verified_role_id for role in member.roles
    ):
        return NOT_VERIFIED
    return None


def answer_readers(guild: discord.Guild, asked_in: Any) -> Optional[List[Any]]:
    """The roles and members who can read an answer posted where it was asked.

    A member who can see a channel can see it through @everyone, through one
    of their roles alone, or through a permission set on them by name, so
    checking each of those covers every reader. Bots' own roles are left out.
    None means the readers are unknown.
    """
    place = asked_in.parent if isinstance(asked_in, discord.Thread) else asked_in
    if place is None:
        return None
    readers: List[Any] = [
        role
        for role in guild.roles
        if not role.is_bot_managed() and place.permissions_for(role).view_channel
    ]
    for target in place.overwrites:
        if isinstance(target, discord.Member) and not target.bot:
            if place.permissions_for(target).view_channel:
                readers.append(target)
    return readers


def searchable_channel_ids(guild: discord.Guild, verified_role_id: int, asked_in: Any) -> List[int]:
    """Channels that everyone who can read the answer can already read.

    The answer is posted where anyone in the channel can see it, so it is
    built only from messages all of them could already read, whatever else
    the asking member has access to. That is every verified member, plus
    anyone else who can see the channel the question was asked in: in a
    channel open to unverified people, verified-only channels are left out.
    """
    role = guild.get_role(verified_role_id)
    readers = answer_readers(guild, asked_in)
    if role is None or readers is None:
        return []
    readers = [role] + [reader for reader in readers if reader != role]
    ids = []
    for channel in guild.channels:
        if isinstance(channel, discord.CategoryChannel):
            continue
        if all(can_read(channel, reader) for reader in readers):
            ids.append(channel.id)
    return ids


def can_read(channel: Any, reader: Any) -> bool:
    permissions = channel.permissions_for(reader)
    return permissions.view_channel and permissions.read_message_history


async def request_answer(
    url: str, api_key: str, asker_id: int, question: str, channel_ids: List[int]
) -> dict:
    """Asks the knowledge service. Raises when it cannot be reached or fails."""
    body = {"asker_id": asker_id, "question": question, "channel_ids": channel_ids}
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout, headers=auth_headers(api_key)) as session:
        async with session.post(f"{url}/ask", json=body) as response:
            response.raise_for_status()
            return await response.json()


def wait_text(seconds: int) -> str:
    if seconds < 90:
        return f"{max(seconds, 1)} seconds"
    minutes = math.ceil(seconds / 60)
    if minutes < 90:
        return f"{minutes} minutes"
    return f"{math.ceil(minutes / 60)} hours"


def limit_message(result: Dict[str, Any]) -> str:
    wait = wait_text(int(result.get("retry_after_seconds", 0)))
    if result.get("limit") == "cooldown":
        return f"You asked a question recently. Try again in {wait}."
    if result.get("limit") == "member_daily":
        return f"You have reached today's limit of questions. Try again in {wait}."
    return SERVER_LIMIT


def answer_message(guild_id: int, result: Dict[str, Any]) -> str:
    """The answer, links to the messages it cites, and a note on what it is."""
    answer = result["answer"]
    links = []
    for source in result.get("sources", []):
        url = (
            f"https://discord.com/channels/{guild_id}/{source['channel_id']}/{source['message_id']}"
        )
        link = f"[{source['number']}]({url})"
        room = MAX_MESSAGE_LENGTH - len(answer) - len(DISCLAIMER) - len("\n\nSources: \n")
        if len(" · ".join(links + [link])) > room:
            break
        links.append(link)
    parts = [answer]
    if links:
        parts.append("Sources: " + " · ".join(links))
    return "\n\n".join(parts) + "\n" + DISCLAIMER


def question_header(member: discord.Member, question: str) -> str:
    return f"{member.mention} asked: {discord.utils.escape_markdown(question)}"


def thread_name(question: str) -> str:
    if len(question) <= MAX_THREAD_NAME_LENGTH:
        return question
    return question[: MAX_THREAD_NAME_LENGTH - 1] + "…"


async def post_answer(ctx: discord.Interaction, question: str, text: str) -> str:
    """Posts the question in the channel and the answer in a thread under it.

    Returns a link to the answer. Inside a thread, or where the bot may not
    open one, the answer is a reply to the question instead.
    """
    channel = ctx.channel
    header = await channel.send(question_header(ctx.user, question), allowed_mentions=NO_MENTIONS)
    if not isinstance(channel, discord.Thread):
        try:
            thread = await header.create_thread(name=thread_name(question))
            answer = await thread.send(text, allowed_mentions=NO_MENTIONS, suppress_embeds=True)
            return answer.jump_url
        except discord.HTTPException:
            logging.warning(f"could not open an answer thread in channel {channel.id}")
    answer = await header.reply(text, allowed_mentions=NO_MENTIONS, suppress_embeds=True)
    return answer.jump_url


async def ask(ctx: discord.Interaction, question: app_commands.Range[str, 1, MAX_QUESTION_LENGTH]):
    refused = refusal(ctx, bot_context.swecc_server, bot_context.verified_role_id)
    if refused is not None:
        await ctx.response.send_message(refused, ephemeral=True)
        return
    question = " ".join(question.split())
    if not question:
        await ctx.response.send_message("Ask a question.", ephemeral=True)
        return

    # Refusals and failures stay private; only an answer is posted for everyone.
    await ctx.response.defer(ephemeral=True)
    channel_ids = searchable_channel_ids(ctx.guild, bot_context.verified_role_id, ctx.channel)
    try:
        result = await request_answer(
            bot_context.knowledge_api_url,
            bot_context.knowledge_api_key,
            ctx.user.id,
            question,
            channel_ids,
        )
    except Exception as error:
        logging.error(f"knowledge ask failed for member {ctx.user.id}: {type(error).__name__}")
        await ctx.followup.send(NOT_ANSWERED, ephemeral=True)
        return

    status = result.get("status")
    if status == "limited":
        await ctx.followup.send(limit_message(result), ephemeral=True)
        return
    if status != "answered":
        await ctx.followup.send(NOTHING_FOUND, ephemeral=True)
        return

    text = answer_message(ctx.guild.id, result)
    try:
        link = await post_answer(ctx, question, text)
    except discord.HTTPException:
        # The bot cannot post here, so the member still gets what they asked for.
        await ctx.followup.send(text, ephemeral=True, suppress_embeds=True)
        return
    await ctx.followup.send(f"Answered here: {link}", ephemeral=True)


def setup(client, context):
    global bot_context
    bot_context = context

    client.tree.command(
        name="ask", description="Ask a question answered from what members have posted"
    )(app_commands.describe(question="What you want to know")(ask))
