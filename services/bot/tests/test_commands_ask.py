from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from slash_commands import ask

SWECC_SERVER = 123456789
VERIFIED_ROLE_ID = 666666666
MEMBER_ID = 4410
CHANNEL_ID = 88421

ANSWERED = {
    "status": "answered",
    "answer": "Two members reported 9 and 12 days [2, 3].",
    "sources": [
        {"number": 2, "message_id": 1002, "channel_id": CHANNEL_ID},
        {"number": 3, "message_id": 1003, "channel_id": 99},
    ],
}
ANSWER_TEXT = (
    "Two members reported 9 and 12 days [2, 3].\n\n"
    "Sources: [2](https://discord.com/channels/123456789/88421/1002)"
    " · [3](https://discord.com/channels/123456789/99/1003)\n" + ask.DISCLAIMER
)


def make_channel(channel_id, visible=True, history=True, spec=discord.TextChannel):
    channel = MagicMock(spec=spec)
    channel.id = channel_id
    channel.permissions_for.return_value = MagicMock(
        view_channel=visible, read_message_history=history
    )
    return channel


def make_interaction(role_ids=(VERIFIED_ROLE_ID,), guild_id=SWECC_SERVER, channel=None):
    ctx = MagicMock(spec=discord.Interaction)
    ctx.user = MagicMock(spec=discord.Member)
    ctx.user.id = MEMBER_ID
    ctx.user.mention = f"<@{MEMBER_ID}>"
    ctx.user.roles = [MagicMock(id=role_id) for role_id in role_ids]
    ctx.guild = None if guild_id is None else MagicMock(id=guild_id)
    if ctx.guild is not None:
        ctx.guild.channels = [make_channel(CHANNEL_ID)]
        ctx.guild.roles = []
    ctx.response = MagicMock(send_message=AsyncMock(), defer=AsyncMock())
    ctx.followup = MagicMock(send=AsyncMock())

    ctx.channel = channel or MagicMock(spec=discord.TextChannel)
    ctx.channel.id = CHANNEL_ID
    ctx.channel.overwrites = {}
    header = MagicMock()
    thread = MagicMock()
    thread.send = AsyncMock(return_value=MagicMock(jump_url="https://discord.test/in-thread"))
    header.create_thread = AsyncMock(return_value=thread)
    header.reply = AsyncMock(return_value=MagicMock(jump_url="https://discord.test/reply"))
    ctx.channel.send = AsyncMock(return_value=header)
    ctx.header, ctx.thread = header, thread
    return ctx


@pytest.fixture
def client(bot_context):
    client = MagicMock()
    ask.setup(client, bot_context)
    return client


@pytest.fixture
def service(monkeypatch):
    request = AsyncMock(return_value=dict(ANSWERED))
    monkeypatch.setattr(ask, "request_answer", request)
    return request


def test_setup_registers_ask(client):
    assert client.tree.command.call_args.kwargs["name"] == "ask"


async def test_answer_is_posted_in_a_thread_under_the_question(client, service):
    ctx = make_interaction()

    await ask.ask(ctx, "  How long does\nAcme take?  ")

    service.assert_awaited_once_with(
        "http://knowledge:8012",
        "test_knowledge_key",
        MEMBER_ID,
        "How long does Acme take?",
        [CHANNEL_ID],
    )
    ctx.response.defer.assert_awaited_once_with(ephemeral=True)
    ctx.channel.send.assert_awaited_once_with(
        "<@4410> asked: How long does Acme take?", allowed_mentions=ask.NO_MENTIONS
    )
    ctx.header.create_thread.assert_awaited_once_with(name="How long does Acme take?")
    ctx.thread.send.assert_awaited_once_with(
        ANSWER_TEXT, allowed_mentions=ask.NO_MENTIONS, suppress_embeds=True
    )
    ctx.header.reply.assert_not_awaited()
    ctx.followup.send.assert_awaited_once_with(
        "Answered here: https://discord.test/in-thread", ephemeral=True
    )


async def test_inside_a_thread_the_answer_is_a_reply(client, service):
    ctx = make_interaction(channel=MagicMock(spec=discord.Thread))

    await ask.ask(ctx, "How long does Acme take?")

    ctx.header.create_thread.assert_not_awaited()
    ctx.header.reply.assert_awaited_once_with(
        ANSWER_TEXT, allowed_mentions=ask.NO_MENTIONS, suppress_embeds=True
    )
    ctx.followup.send.assert_awaited_once_with(
        "Answered here: https://discord.test/reply", ephemeral=True
    )


async def test_answer_is_a_reply_when_a_thread_cannot_be_opened(client, service):
    ctx = make_interaction()
    ctx.header.create_thread.side_effect = discord.HTTPException(MagicMock(status=403), "no")

    await ask.ask(ctx, "How long does Acme take?")

    ctx.header.reply.assert_awaited_once()
    ctx.followup.send.assert_awaited_once_with(
        "Answered here: https://discord.test/reply", ephemeral=True
    )


async def test_answer_is_private_when_the_bot_cannot_post_in_the_channel(client, service):
    ctx = make_interaction()
    ctx.channel.send.side_effect = discord.HTTPException(MagicMock(status=403), "no")

    await ask.ask(ctx, "How long does Acme take?")

    ctx.followup.send.assert_awaited_once_with(ANSWER_TEXT, ephemeral=True, suppress_embeds=True)


@pytest.mark.parametrize(
    "make, message",
    [
        (lambda: make_interaction(guild_id=None), ask.NOT_IN_SERVER),
        (lambda: make_interaction(guild_id=42), ask.NOT_IN_SERVER),
        (lambda: make_interaction(role_ids=(1, 2)), ask.NOT_VERIFIED),
    ],
)
async def test_only_verified_members_in_the_server_may_ask(client, service, make, message):
    ctx = make()

    await ask.ask(ctx, "How long does Acme take?")

    ctx.response.send_message.assert_awaited_once_with(message, ephemeral=True)
    service.assert_not_awaited()
    ctx.channel.send.assert_not_awaited()


@pytest.mark.parametrize(
    "result, message",
    [
        (
            {"status": "limited", "limit": "cooldown", "retry_after_seconds": 40},
            "You asked a question recently. Try again in 40 seconds.",
        ),
        (
            {"status": "limited", "limit": "member_daily", "retry_after_seconds": 21 * 3600},
            "You have reached today's limit of questions. Try again in 21 hours.",
        ),
        ({"status": "limited", "limit": "server_daily"}, ask.SERVER_LIMIT),
        ({"status": "nothing_found"}, ask.NOTHING_FOUND),
    ],
)
async def test_limits_and_empty_results_are_told_privately(client, service, result, message):
    service.return_value = result
    ctx = make_interaction()

    await ask.ask(ctx, "How long does Acme take?")

    ctx.followup.send.assert_awaited_once_with(message, ephemeral=True)
    ctx.channel.send.assert_not_awaited()


async def test_a_failed_request_is_told_privately_without_logging_the_question(
    client, service, caplog
):
    service.side_effect = RuntimeError("secret question text")
    ctx = make_interaction()

    await ask.ask(ctx, "secret question text")

    ctx.followup.send.assert_awaited_once_with(ask.NOT_ANSWERED, ephemeral=True)
    assert "secret question text" not in caplog.text


def make_role(role_id, bot_managed=False):
    role = MagicMock(spec=discord.Role)
    role.id = role_id
    role.is_bot_managed.return_value = bot_managed
    return role


def make_place(channel_id, readers, spec=discord.TextChannel, overwrites=()):
    """A channel that only the given roles and members can see and read."""
    channel = MagicMock(spec=spec)
    channel.id = channel_id
    channel.overwrites = {target: MagicMock() for target in overwrites}
    channel.permissions_for.side_effect = lambda who: MagicMock(
        view_channel=who in readers, read_message_history=who in readers
    )
    return channel


def make_server():
    """A server with a public channel, a members channel and an officers channel."""
    everyone, verified, officer = make_role(1), make_role(VERIFIED_ROLE_ID), make_role(3)
    bot_role = make_role(4, bot_managed=True)
    guild = MagicMock()
    guild.roles = [everyone, verified, officer, bot_role]
    guild.get_role.side_effect = lambda role_id: verified if role_id == VERIFIED_ROLE_ID else None
    welcome = make_place(10, [everyone, verified, officer, bot_role])
    members = make_place(11, [verified, officer])
    forum = make_place(12, [verified, officer], spec=discord.ForumChannel)
    officers = make_place(13, [officer, bot_role])
    category = make_place(14, [everyone, verified, officer], spec=discord.CategoryChannel)
    guild.channels = [welcome, members, forum, officers, category]
    return guild, welcome, members, officers


def test_only_channels_every_verified_member_can_read_are_searched():
    guild, _, members, officers = make_server()

    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, members) == [10, 11, 12]
    # Asked among officers, the answer is still built for every verified member.
    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, officers) == [10, 11, 12]

    guild.channels.append(make_channel(15, history=False))
    assert 15 not in ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, members)

    guild.get_role.side_effect = None
    guild.get_role.return_value = None
    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, members) == []


def test_verified_only_channels_are_left_out_where_unverified_people_can_read():
    guild, welcome, members, _ = make_server()

    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, welcome) == [10]

    thread = MagicMock(spec=discord.Thread)
    thread.parent = welcome
    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, thread) == [10]
    thread.parent = members
    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, thread) == [10, 11, 12]
    # A thread whose channel is not known could be read by anyone.
    thread.parent = None
    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, thread) == []


def test_a_guest_let_into_a_members_channel_by_name_narrows_the_search():
    guild, _, members, _ = make_server()
    guest = MagicMock(spec=discord.Member, bot=False)
    helper_bot = MagicMock(spec=discord.Member, bot=True)
    readers = guild.roles[1:3] + [guest, helper_bot]
    lounge = make_place(16, readers, overwrites=[guest, helper_bot, guild.roles[1]])
    guild.channels.append(lounge)

    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, lounge) == [16]
    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID, members) == [10, 11, 12, 16]


async def test_the_channel_asked_in_decides_what_is_searched(client, service, monkeypatch):
    seen = MagicMock(return_value=[CHANNEL_ID])
    monkeypatch.setattr(ask, "searchable_channel_ids", seen)
    ctx = make_interaction()

    await ask.ask(ctx, "how long did Acme take?")

    seen.assert_called_once_with(ctx.guild, VERIFIED_ROLE_ID, ctx.channel)
    assert service.await_args.args[4] == [CHANNEL_ID]


def test_question_cannot_ping_or_format_and_long_thread_names_are_cut():
    member = MagicMock(mention="<@4410>")
    assert ask.question_header(member, "is **Acme** hiring?") == (
        "<@4410> asked: is \\*\\*Acme\\*\\* hiring?"
    )
    assert ask.NO_MENTIONS.everyone is False and ask.NO_MENTIONS.users is False
    assert ask.thread_name("x" * 90) == "x" * 90
    assert ask.thread_name("x" * 91) == "x" * 89 + "…"


def test_answer_message_always_fits_in_one_discord_message():
    sources = [
        {"number": n, "message_id": 10**18 + n, "channel_id": 10**18 + n} for n in range(1, 17)
    ]
    text = ask.answer_message(10**18, {"answer": "a" * 1500, "sources": sources})

    assert len(text) <= ask.MAX_MESSAGE_LENGTH
    assert text.startswith("a" * 1500 + "\n\nSources: [1](")
    assert text.endswith(ask.DISCLAIMER)


async def test_request_carries_the_key_and_a_refused_one_raises():
    async def answer(request):
        if request.headers.get("Authorization") != "Bearer the-key":
            return web.Response(status=401)
        return web.json_response({"status": "nothing_found", "asked": await request.json()})

    app = web.Application()
    app.router.add_post("/ask", answer)
    async with TestServer(app) as server:
        url = str(server.make_url("/")).rstrip("/")
        result = await ask.request_answer(url, "the-key", MEMBER_ID, "Acme?", [CHANNEL_ID])
        for wrong in ("", "another"):
            with pytest.raises(aiohttp.ClientResponseError) as refused:
                await ask.request_answer(url, wrong, MEMBER_ID, "Acme?", [CHANNEL_ID])
            assert refused.value.status == 401

    assert result["asked"] == {
        "asker_id": MEMBER_ID,
        "question": "Acme?",
        "channel_ids": [CHANNEL_ID],
    }
