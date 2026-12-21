from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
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
    ctx.response = MagicMock(send_message=AsyncMock(), defer=AsyncMock())
    ctx.followup = MagicMock(send=AsyncMock())

    ctx.channel = channel or MagicMock(spec=discord.TextChannel)
    ctx.channel.id = CHANNEL_ID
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
        "http://knowledge:8012", MEMBER_ID, "How long does Acme take?", [CHANNEL_ID]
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


def test_only_channels_every_verified_member_can_read_are_searched():
    guild = MagicMock()
    role = guild.get_role.return_value
    guild.channels = [
        make_channel(1),
        make_channel(2, visible=False),
        make_channel(3, history=False),
        make_channel(4, spec=discord.ForumChannel),
        make_channel(5, spec=discord.CategoryChannel),
    ]

    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID) == [1, 4]
    guild.get_role.assert_called_with(VERIFIED_ROLE_ID)
    guild.channels[0].permissions_for.assert_called_once_with(role)

    guild.get_role.return_value = None
    assert ask.searchable_channel_ids(guild, VERIFIED_ROLE_ID) == []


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
