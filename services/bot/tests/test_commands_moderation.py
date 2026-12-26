from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from aiohttp import web
from APIs.KnowledgeAPI import (
    AuthorStatus,
    BlockedMember,
    KnowledgeAPI,
    ModerationStatus,
)
from discord import app_commands
from slash_commands import ask, moderation
from slash_commands.backfill import NOT_OFFICER

SWECC_SERVER = 123456789
OFFICER_ROLE_ID = 777777777
ADMIN_CHANNEL = 111111111
OFFICER_ID = 9001
BOT_ID = 123456
SPAMMER = 4410
OTHER = 4401
CHANNEL_ID = 88421


def make_interaction(role_ids=(OFFICER_ROLE_ID,)):
    ctx = MagicMock(spec=discord.Interaction)
    ctx.user = MagicMock(spec=discord.Member)
    ctx.user.id = OFFICER_ID
    ctx.user.mention = f"<@{OFFICER_ID}>"
    ctx.user.roles = [MagicMock(id=role_id) for role_id in role_ids]
    ctx.guild = MagicMock(id=SWECC_SERVER)
    ctx.guild.get_member.return_value = None
    ctx.response = MagicMock(send_message=AsyncMock(), defer=AsyncMock())
    ctx.followup = MagicMock(send=AsyncMock())
    ctx.edit_original_response = AsyncMock()
    return ctx


def make_message(content="Acme replies in 1 day", author_id=SPAMMER, bot=False):
    message = MagicMock(spec=discord.Message)
    message.id = 1001
    message.content = content
    message.author = MagicMock(id=author_id, bot=bot)
    message.channel = MagicMock(id=CHANNEL_ID, mention=f"<#{CHANNEL_ID}>")
    message.jump_url = "https://discord.com/channels/1/88421/1001"
    message.delete = AsyncMock()
    return message


def make_answer():
    result = {
        "answer": "One member reported 1 day [1]. See [9](https://discord.com/channels/1/2/3).",
        "sources": [
            {"number": 1, "message_id": 1001, "channel_id": CHANNEL_ID},
            {"number": 2, "message_id": 1002, "channel_id": CHANNEL_ID},
            {"number": 3, "message_id": 1003, "channel_id": CHANNEL_ID},
        ],
    }
    return make_message(ask.answer_message(SWECC_SERVER, result), BOT_ID, bot=True)


@pytest.fixture
def admin_channel():
    return MagicMock(send=AsyncMock())


@pytest.fixture
def client(bot_context, admin_channel):
    client = MagicMock()
    client.user.id = BOT_ID
    client.get_channel.side_effect = {ADMIN_CHANNEL: admin_channel}.get
    moderation.register(app_commands.Group(name="knowledge", description="x"), client, bot_context)
    return client


@pytest.fixture
def service(client, monkeypatch):
    service = MagicMock()
    service.moderation_status = AsyncMock(
        return_value=ModerationStatus(
            message_authors={1001: SPAMMER, 1002: OTHER},
            authors={SPAMMER: AuthorStatus(12, False), OTHER: AuthorStatus(3, False)},
        )
    )
    monkeypatch.setattr(moderation, "knowledge_api", service)
    return service


@pytest.fixture
def sent(monkeypatch):
    """What was published, by producer. Set a mock's return_value to False to make it fail."""
    producers = {
        name: AsyncMock(return_value=True)
        for name in ("message_delete", "knowledge_block", "knowledge_unblock")
    }
    for name, producer in producers.items():
        monkeypatch.setattr(moderation.mq.producers, f"publish_{name}_event", producer)
    return producers


def labels(panel):
    return [item.label for item in panel.children if isinstance(item, discord.ui.Button)]


async def click(panel, label, ctx=None):
    ctx = ctx or make_interaction()
    (button,) = [i for i in panel.children if getattr(i, "label", None) == label]
    await button.callback(ctx)
    return ctx


async def choose(panel, value, ctx=None):
    (select,) = [i for i in panel.children if isinstance(i, discord.ui.Select)]
    assert str(value) in [option.value for option in select.options]
    select._values = [str(value)]
    await select.callback(ctx or make_interaction())


async def open_panel(message):
    ctx = make_interaction()
    await moderation.moderate(ctx, message)
    sent = ctx.followup.send.call_args.kwargs
    assert sent["ephemeral"] is True
    return sent["view"]


def test_the_action_is_in_the_message_menu(client):
    (menu,) = client.tree.add_command.call_args.args
    assert (menu.name, menu.type) == (
        "Moderate knowledge",
        discord.AppCommandType.message,
    )


async def test_members_who_are_not_officers_are_refused(client, service):
    for command in (
        lambda c: moderation.moderate(c, make_message()),
        moderation.blocked,
    ):
        ctx = make_interaction(role_ids=(1,))
        await command(ctx)
        ctx.response.send_message.assert_awaited_once_with(NOT_OFFICER, ephemeral=True)
    service.moderation_status.assert_not_awaited()


async def test_a_click_by_someone_who_lost_the_role_is_refused(client, service):
    panel = await open_panel(make_message())
    assert await panel.interaction_check(make_interaction()) is True
    assert await panel.interaction_check(make_interaction(role_ids=())) is False


async def test_a_members_message_can_be_removed(client, service, sent, admin_channel):
    panel = await open_panel(make_message())
    assert labels(panel) == ["Remove message", "Block member"]

    ctx = await click(panel, "Remove message")

    (event,) = sent["message_delete"].call_args.args
    assert (event.message_id, event.channel_id) == (1001, CHANNEL_ID)
    assert labels(panel) == ["Block member"]
    assert "11 stored messages" in panel.embed.description
    ctx.edit_original_response.assert_awaited_once_with(embed=panel.embed, view=panel)
    (text,) = admin_channel.send.call_args.args
    assert f"<@{OFFICER_ID}> removed" in text and f"<@{SPAMMER}>" in text
    assert "Acme" not in text


async def test_blocking_asks_first_and_can_be_cancelled(client, service, sent):
    panel = await open_panel(make_message())

    await click(panel, "Block member")
    assert "removes 12 stored messages" in panel.embed.description
    await click(panel, "Cancel")

    assert labels(panel) == ["Remove message", "Block member"]
    sent["knowledge_block"].assert_not_awaited()


async def test_block_and_unblock(client, service, sent, admin_channel):
    panel = await open_panel(make_message())
    await click(panel, "Block member")
    await click(panel, "Block member")

    (event,) = sent["knowledge_block"].call_args.args
    assert (event.discord_id, event.officer_id) == (SPAMMER, OFFICER_ID)
    assert datetime.fromisoformat(event.requested_at).utcoffset() is not None
    assert labels(panel) == ["Unblock member"]
    assert "removing 12 stored messages" in admin_channel.send.call_args.args[0]

    await click(panel, "Unblock member")
    assert sent["knowledge_unblock"].call_args.args[0].discord_id == SPAMMER
    assert labels(panel) == ["Block member"]


async def test_a_block_that_was_not_recorded_is_not_reported_as_done(
    client, service, sent, admin_channel
):
    sent["knowledge_block"].return_value = False
    panel = await open_panel(make_message())
    await click(panel, "Block member")
    await click(panel, "Block member")

    assert moderation.NOT_RECORDED in panel.embed.description
    assert labels(panel) == ["Remove message", "Block member"]
    admin_channel.send.assert_not_awaited()


async def test_an_answer_lists_the_messages_it_cites(client, service):
    panel = await open_panel(make_answer())

    service.moderation_status.assert_awaited_once_with([1001, 1002, 1003])
    first, second, third = panel.embed.description.splitlines()
    assert f"<@{SPAMMER}> (12 stored messages)" in first
    assert f"<@{OTHER}>" in second
    assert third.endswith("is no longer stored")


async def test_an_answer_can_be_deleted(client, service, admin_channel):
    answer = make_answer()
    panel = await open_panel(answer)

    await click(panel, "Delete answer")

    answer.delete.assert_awaited_once_with()
    assert labels(panel) == []
    assert "deleted an `/ask` answer" in admin_channel.send.call_args.args[0]


async def test_a_cited_messages_author_can_be_blocked_from_the_answer(client, service, sent):
    panel = await open_panel(make_answer())

    await choose(panel, 1001)
    await click(panel, "Block member")
    await click(panel, "Block member")
    await click(panel, "Back to the answer")

    assert sent["knowledge_block"].call_args.args[0].discord_id == SPAMMER
    assert "**blocked**), removed" in panel.embed.description.splitlines()[0]


async def test_a_question_that_imitates_an_answer_is_not_taken_for_one(client, service):
    member = MagicMock(mention=f"<@{OTHER}>")
    header = make_message(ask.question_header(member, ask.DISCLAIMER), BOT_ID, bot=True)
    copied = make_answer()
    copied.author = MagicMock(id=OTHER, bot=False)

    assert moderation.answer_citations(header) is None
    assert moderation.answer_citations(copied) is None


async def test_messages_from_bots_have_nothing_to_moderate(client, service):
    ctx = make_interaction()
    await moderation.moderate(ctx, make_message(author_id=5, bot=True))
    ctx.response.send_message.assert_awaited_once_with(moderation.FROM_A_BOT, ephemeral=True)


async def test_an_unreachable_service_is_reported(client, service):
    service.moderation_status.side_effect = OSError()
    ctx = make_interaction()
    await moderation.moderate(ctx, make_message())
    ctx.followup.send.assert_awaited_once_with(moderation.NOT_REACHED, ephemeral=True)


def blocked_members(number):
    at = datetime(2026, 12, 22, tzinfo=timezone.utc)
    return [BlockedMember(author_id, at, OFFICER_ID) for author_id in range(1, number + 1)]


async def test_blocked_members_are_listed_and_unblocked(client, service, sent):
    service.blocked_members = AsyncMock(return_value=blocked_members(26))
    ctx = make_interaction()
    await moderation.blocked(ctx)
    panel = ctx.followup.send.call_args.kwargs["view"]
    assert labels(panel) == ["Older"]

    await click(panel, "Older")
    await choose(panel, 26)

    assert sent["knowledge_unblock"].call_args.args[0].discord_id == 26
    assert len(panel.members) == 25
    assert panel.start == 0 and labels(panel) == []


async def test_nobody_blocked(client, service):
    service.blocked_members = AsyncMock(return_value=[])
    ctx = make_interaction()
    await moderation.blocked(ctx)
    ctx.followup.send.assert_awaited_once_with(moderation.NOBODY_BLOCKED, ephemeral=True)


async def test_the_api_reads_what_the_service_sends():
    async def status(request):
        assert request.query.getall("message_id") == ["1", "2"]
        assert request.query.getall("author_id") == ["7"]
        return web.json_response(
            {
                "messages": [{"message_id": 1, "channel_id": 5, "author_id": 7}],
                "authors": [{"author_id": 7, "stored_messages": 4, "blocked": True}],
            }
        )

    async def blocked(request):
        assert request.headers["Authorization"] == "Bearer the-key"
        row = {
            "author_id": 7,
            "blocked_at": "2026-12-22T05:00:00.123456Z",
            "blocked_by": 9,
        }
        return web.json_response({"members": [row]})

    app = web.Application()
    app.router.add_get("/moderation", status)
    app.router.add_get("/moderation/blocked", blocked)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        api = KnowledgeAPI(f"http://127.0.0.1:{runner.addresses[0][1]}", "the-key")
        assert await api.moderation_status([1, 2], [7]) == ModerationStatus(
            {1: 7}, {7: AuthorStatus(4, True)}
        )
        (member,) = await api.blocked_members()
        assert (member.author_id, member.blocked_by, member.blocked_at.year) == (
            7,
            9,
            2026,
        )
    finally:
        await runner.cleanup()
