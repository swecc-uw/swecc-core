"""Officer controls for what the club knowledge base holds.

"Moderate knowledge" in a message's right-click menu opens a private panel. On
a member's message the officer can remove its stored copy or block its author.
On an /ask answer they can delete the answer and open the same panel for each
message it cites. `/knowledge blocked` lists the blocked members.

The panel reads from the knowledge service over HTTP. What an officer decides
travels through RabbitMQ, like a delete or an opt-out, so it is applied even if
the service is down at that moment.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable, List, Optional

import discord
import mq.producers
from APIs.KnowledgeAPI import (
    AuthorStatus,
    BlockedMember,
    KnowledgeAPI,
    ModerationStatus,
)
from discord import app_commands
from mq.events import KnowledgeBlockEvent, KnowledgeUnblockEvent, MessageDeleteEvent

from .ask import DISCLAIMER
from .backfill import count, refusal

PANEL_TIMEOUT_SECONDS = 600
PAGE_SIZE = 25  # the most options Discord allows in one menu

NOT_REACHED = "The knowledge service could not be reached. Please try again in a few minutes."
FROM_A_BOT = "Messages from bots are never stored in the knowledge base."
NOBODY_BLOCKED = "No members are blocked from the knowledge base."
NOT_RECORDED = "That could not be recorded. Please try again in a few minutes."
STILL_TRYING = "RabbitMQ did not confirm the removal. The bot keeps trying until it restarts."
NOT_DELETED = "Discord did not delete the answer. Please try again."

CITED_MESSAGE = re.compile(r"\[(\d+)\]\(https://discord\.com/channels/\d+/(\d+)/(\d+)\)")
NO_MENTIONS = discord.AllowedMentions.none()

Action = Callable[[discord.Interaction], Awaitable[None]]


@dataclass(frozen=True)
class Subject:
    """A message a member posted, which may or may not be stored."""

    message_id: int
    channel_id: int
    author_id: int
    link: str
    number: Optional[int] = None  # how the answer cites it


@dataclass(frozen=True)
class Citation:
    number: int
    channel_id: int
    message_id: int
    link: str


def answer_citations(message: discord.Message) -> Optional[List[Citation]]:
    """The messages an /ask answer cites, or None if the message is not an answer.

    Only the source line the bot wrote is read, not links the model repeated.
    """
    lines = message.content.splitlines()
    if message.author.id != client.user.id or len(lines) < 2 or lines[-1] != DISCLAIMER:
        return None
    if not lines[-2].startswith("Sources: "):
        return []
    return [
        Citation(int(m[1]), int(m[2]), int(m[3]), m[0][m[0].index("(") + 1 : -1])
        for m in CITED_MESSAGE.finditer(lines[-2])
    ]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def report(text: str) -> None:
    """Tells the admin channel what an officer did. Never includes message text."""
    channel = client.get_channel(bot_context.admin_channel)
    if channel is None:
        logging.warning("knowledge moderation: the admin channel was not found")
        return
    try:
        await channel.send(text, allowed_mentions=NO_MENTIONS, suppress_embeds=True)
    except discord.HTTPException:
        logging.exception("could not post a knowledge moderation action")


async def publish(send: Callable, event: object) -> bool:
    try:
        return await send(event)
    except Exception:
        logging.exception("could not publish a knowledge moderation event")
        return False


async def unblock_member(officer: discord.Member, author_id: int) -> bool:
    event = KnowledgeUnblockEvent(discord_id=author_id, requested_at=now())
    if not await publish(mq.producers.publish_knowledge_unblock_event, event):
        return False
    await report(f"{officer.mention} unblocked <@{author_id}> from the knowledge base.")
    return True


def member_name(guild: discord.Guild, member_id: int) -> str:
    member = guild.get_member(member_id)
    return member.display_name if member else f"Member {member_id}"


class Screens(discord.ui.View):
    """A private message whose text and buttons change as the officer goes along."""

    def __init__(self):
        super().__init__(timeout=PANEL_TIMEOUT_SECONDS)
        self.embed = discord.Embed()
        self._working = False

    async def interaction_check(self, ctx: discord.Interaction) -> bool:
        # The panel stays open for a while, so the role is checked on every click.
        refused = refusal(ctx, bot_context.swecc_server, bot_context.officer_role_id)
        if refused is not None:
            await ctx.response.send_message(refused, ephemeral=True)
        return refused is None

    def show(self, title: str, lines: List[str], note: str = "") -> None:
        self.clear_items()
        text = "\n".join(lines)
        self.embed = discord.Embed(title=title, description=f"{note}\n\n{text}" if note else text)

    def button(self, label: str, action: Action, style=discord.ButtonStyle.secondary) -> None:
        button = discord.ui.Button(label=label, style=style)
        button.callback = self._handler(action)
        self.add_item(button)

    def menu(
        self,
        placeholder: str,
        options: List[discord.SelectOption],
        action: Callable[[discord.Interaction, int], Awaitable[None]],
    ) -> None:
        select = discord.ui.Select(placeholder=placeholder, options=options)

        async def chosen(ctx: discord.Interaction) -> None:
            await action(ctx, int(select.values[0]))

        select.callback = self._handler(chosen)
        self.add_item(select)

    def _handler(self, action: Action) -> Action:
        async def handle(ctx: discord.Interaction) -> None:
            await ctx.response.defer()
            if self._working:  # a second click while the first is still being carried out
                return
            self._working = True
            try:
                await action(ctx)
            finally:
                self._working = False
            await ctx.edit_original_response(embed=self.embed, view=self)

        return handle


class ModerationPanel(Screens):
    def __init__(
        self,
        status: ModerationStatus,
        answer: Optional[discord.Message] = None,
        citations: Optional[List[Citation]] = None,
        guild: Optional[discord.Guild] = None,
    ):
        super().__init__()
        # Changed here as the officer acts, because the service applies events a moment later.
        self.status = status
        self.answer = answer
        self.answer_deleted = False
        self.guild = guild
        self.citations = citations or []
        self.subjects = {
            c.message_id: Subject(
                c.message_id,
                c.channel_id,
                status.message_authors[c.message_id],
                c.link,
                c.number,
            )
            for c in self.citations
            if c.message_id in status.message_authors
        }

    def author(self, subject: Subject) -> AuthorStatus:
        return self.status.authors[subject.author_id]

    def is_stored(self, subject: Subject) -> bool:
        return subject.message_id in self.status.message_authors

    def describe_author(self, subject: Subject) -> str:
        author = self.author(subject)
        blocked = ", **blocked**" if author.blocked else ""
        return f"<@{subject.author_id}> ({count(author.stored, 'stored message')}{blocked})"

    def show_answer(self, note: str = "") -> None:
        lines = []
        for citation in self.citations:
            subject = self.subjects.get(citation.message_id)
            link = f"[{citation.number}]({citation.link})"
            if subject is None:
                lines.append(f"{link} is no longer stored")
            elif self.is_stored(subject):
                lines.append(f"{link} by {self.describe_author(subject)}")
            else:
                lines.append(f"{link} by {self.describe_author(subject)}, removed")
        self.show("Moderate this answer", lines or ["It cites no messages."], note)
        if self.subjects:
            options = [
                discord.SelectOption(
                    label=f"[{s.number}] by {member_name(self.guild, s.author_id)}"[:100],
                    value=str(s.message_id),
                )
                for s in self.subjects.values()
            ]
            self.menu("Choose a cited message", options, self.choose)
        if not self.answer_deleted:
            self.button("Delete answer", self.delete_answer, discord.ButtonStyle.danger)

    def show_message(self, subject: Subject, note: str = "") -> None:
        stored = "is stored" if self.is_stored(subject) else "is not stored"
        self.show(
            "Moderate this message",
            [
                f"[The message]({subject.link}) {stored}.",
                f"Author: {self.describe_author(subject)}",
            ],
            note,
        )
        if self.is_stored(subject):
            self.button("Remove message", lambda ctx: self.remove(ctx, subject))
        if self.author(subject).blocked:
            self.button("Unblock member", lambda ctx: self.unblock(ctx, subject))
        else:

            async def ask_first(ctx: discord.Interaction) -> None:
                self.show_confirmation(subject)

            self.button("Block member", ask_first, discord.ButtonStyle.danger)
        if self.answer is not None:

            async def back(ctx: discord.Interaction) -> None:
                self.show_answer()

            self.button("Back to the answer", back)

    def show_confirmation(self, subject: Subject) -> None:
        stored = count(self.author(subject).stored, "stored message")
        self.show(
            "Block this member?",
            [
                f"This removes {stored} by <@{subject.author_id}> and stops new ones from being "
                "stored until an officer lifts the block. Removed messages do not come back.",
                "They are not told, and they keep their roles.",
            ],
        )

        async def cancel(ctx: discord.Interaction) -> None:
            self.show_message(subject)

        self.button(
            "Block member",
            lambda ctx: self.block(ctx, subject),
            discord.ButtonStyle.danger,
        )
        self.button("Cancel", cancel)

    async def choose(self, ctx: discord.Interaction, message_id: int) -> None:
        self.show_message(self.subjects[message_id])

    async def delete_answer(self, ctx: discord.Interaction) -> None:
        try:
            await self.answer.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            self.show_answer(NOT_DELETED)
            return
        self.answer_deleted = True
        await report(
            f"{ctx.user.mention} deleted an `/ask` answer in {self.answer.channel.mention}."
        )
        self.show_answer("The answer was deleted.")

    async def remove(self, ctx: discord.Interaction, subject: Subject) -> None:
        event = MessageDeleteEvent(message_id=subject.message_id, channel_id=subject.channel_id)
        published = await publish(mq.producers.publish_message_delete_event, event)
        del self.status.message_authors[subject.message_id]
        self.author(subject).stored -= 1
        # The removal is retried until it gets through, so it is reported either way.
        waiting = "" if published else " It has not reached RabbitMQ yet."
        await report(
            f"{ctx.user.mention} removed [a message]({subject.link}) by <@{subject.author_id}> "
            f"from the knowledge base.{waiting}"
        )
        self.show_message(
            subject,
            ("The message was removed from the knowledge base." if published else STILL_TRYING),
        )

    async def block(self, ctx: discord.Interaction, subject: Subject) -> None:
        event = KnowledgeBlockEvent(
            discord_id=subject.author_id, officer_id=ctx.user.id, requested_at=now()
        )
        if not await publish(mq.producers.publish_knowledge_block_event, event):
            self.show_message(subject, NOT_RECORDED)
            return
        author = self.author(subject)
        removed, author.stored, author.blocked = author.stored, 0, True
        self.status.message_authors = {
            message: by
            for message, by in self.status.message_authors.items()
            if by != subject.author_id
        }
        await report(
            f"{ctx.user.mention} blocked <@{subject.author_id}> from the knowledge base, "
            f"removing {count(removed, 'stored message')}."
        )
        self.show_message(subject, "The member was blocked.")

    async def unblock(self, ctx: discord.Interaction, subject: Subject) -> None:
        if not await unblock_member(ctx.user, subject.author_id):
            self.show_message(subject, NOT_RECORDED)
            return
        self.author(subject).blocked = False
        self.show_message(subject, "The member was unblocked.")


class BlockedPanel(Screens):
    def __init__(self, members: List[BlockedMember], guild: discord.Guild):
        super().__init__()
        self.members = members
        self.guild = guild
        self.start = 0
        self.show_members()

    def show_members(self, note: str = "") -> None:
        if self.start >= len(self.members):
            self.start = max(0, self.start - PAGE_SIZE)
        page = self.members[self.start : self.start + PAGE_SIZE]
        self.show(
            f"Blocked from the knowledge base: {len(self.members)}",
            [
                f"<@{m.author_id}>, blocked by <@{m.blocked_by}> on <t:{int(m.blocked_at.timestamp())}:D>"
                for m in page
            ]
            or [NOBODY_BLOCKED],
            note,
        )
        if page:
            options = [
                discord.SelectOption(
                    label=member_name(self.guild, m.author_id)[:100],
                    value=str(m.author_id),
                    description=str(m.author_id),
                )
                for m in page
            ]
            self.menu("Choose a member to unblock", options, self.unblock)
        if self.start > 0:
            self.button("Newer", lambda ctx: self.turn(-PAGE_SIZE))
        if self.start + PAGE_SIZE < len(self.members):
            self.button("Older", lambda ctx: self.turn(PAGE_SIZE))

    async def turn(self, step: int) -> None:
        self.start += step
        self.show_members()

    async def unblock(self, ctx: discord.Interaction, author_id: int) -> None:
        if not await unblock_member(ctx.user, author_id):
            self.show_members(NOT_RECORDED)
            return
        self.members = [m for m in self.members if m.author_id != author_id]
        self.show_members(f"<@{author_id}> was unblocked.")


async def refused(ctx: discord.Interaction) -> bool:
    reason = refusal(ctx, bot_context.swecc_server, bot_context.officer_role_id)
    if reason is not None:
        await ctx.response.send_message(reason, ephemeral=True)
    return reason is not None


@app_commands.guild_only()
async def moderate(ctx: discord.Interaction, message: discord.Message):
    if await refused(ctx):
        return
    citations = answer_citations(message)
    if citations is None and message.author.bot:
        await ctx.response.send_message(FROM_A_BOT, ephemeral=True)
        return

    await ctx.response.defer(ephemeral=True)
    try:
        if citations is None:
            status = await knowledge_api.moderation_status([message.id], [message.author.id])
        else:
            status = await knowledge_api.moderation_status([c.message_id for c in citations])
    except Exception as error:
        logging.error(f"knowledge moderation status failed: {type(error).__name__}")
        await ctx.followup.send(NOT_REACHED, ephemeral=True)
        return

    if citations is None:
        panel = ModerationPanel(status)
        panel.show_message(
            Subject(message.id, message.channel.id, message.author.id, message.jump_url)
        )
    else:
        panel = ModerationPanel(status, message, citations, ctx.guild)
        panel.show_answer()
    await ctx.followup.send(embed=panel.embed, view=panel, ephemeral=True)


async def blocked(ctx: discord.Interaction):
    if await refused(ctx):
        return
    await ctx.response.defer(ephemeral=True)
    try:
        members = await knowledge_api.blocked_members()
    except Exception as error:
        logging.error(f"knowledge blocked list failed: {type(error).__name__}")
        await ctx.followup.send(NOT_REACHED, ephemeral=True)
        return
    if not members:
        await ctx.followup.send(NOBODY_BLOCKED, ephemeral=True)
        return
    panel = BlockedPanel(members, ctx.guild)
    await ctx.followup.send(embed=panel.embed, view=panel, ephemeral=True)


def register(group: app_commands.Group, discord_client, context) -> None:
    global client, bot_context, knowledge_api
    client = discord_client
    bot_context = context
    knowledge_api = KnowledgeAPI(context.knowledge_api_url, context.knowledge_api_key)

    group.command(name="blocked", description="Officers: list blocked members and unblock them")(
        blocked
    )
    client.tree.add_command(app_commands.ContextMenu(name="Moderate knowledge", callback=moderate))
