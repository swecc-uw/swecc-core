import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from mq.events import DiscordEventType, MemberLeaveEvent
from slash_commands import knowledge
from slash_commands.knowledge import MemberCooldown

SWECC_SERVER = 123456789
VERIFIED_ROLE_ID = 666666666
MEMBER_ID = 4410


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make_interaction(member_id=MEMBER_ID, role_ids=(VERIFIED_ROLE_ID,), guild_id=SWECC_SERVER):
    ctx = MagicMock(spec=discord.Interaction)
    ctx.user = MagicMock(spec=discord.Member)
    ctx.user.id = member_id
    ctx.user.roles = [MagicMock(id=role_id) for role_id in role_ids]
    ctx.guild = None if guild_id is None else MagicMock(id=guild_id)
    ctx.response = MagicMock(send_message=AsyncMock(), defer=AsyncMock())
    ctx.followup = MagicMock(send=AsyncMock())
    return ctx


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(bot_context, clock):
    client = MagicMock()
    knowledge.setup(client, bot_context)
    knowledge.cooldown = MemberCooldown(600, clock)
    return client


@pytest.fixture
def publish_opt_out(monkeypatch):
    publish = AsyncMock(return_value=True)
    monkeypatch.setattr(knowledge.mq.producers, "publish_knowledge_opt_out_event", publish)
    return publish


@pytest.fixture
def publish_opt_in(monkeypatch):
    publish = AsyncMock(return_value=True)
    monkeypatch.setattr(knowledge.mq.producers, "publish_knowledge_opt_in_event", publish)
    return publish


def test_setup_registers_opt_out_and_opt_in_under_one_group(client):
    (group,) = client.tree.add_command.call_args.args

    assert group.name == "knowledge"
    assert sorted(command.name for command in group.commands) == [
        "backfill",
        "backfill-status",
        "backfill-stop",
        "blocked",
        "opt-in",
        "opt-out",
    ]


async def test_opt_out_publishes_the_callers_own_id_and_replies_privately(client, publish_opt_out):
    ctx = make_interaction()

    await knowledge.opt_out(ctx)

    (event,) = publish_opt_out.call_args.args
    payload = json.loads(json.dumps(event.__dict__))
    assert (payload["discord_id"], payload["event_type"]) == (MEMBER_ID, "knowledge_opt_out")
    assert datetime.fromisoformat(payload["requested_at"]).utcoffset() is not None
    ctx.response.defer.assert_awaited_once_with(ephemeral=True)
    ctx.followup.send.assert_awaited_once_with(knowledge.opt_out_confirmation(24), ephemeral=True)


async def test_opt_in_publishes_an_opt_in_event_and_states_the_wait(client, publish_opt_in):
    ctx = make_interaction()

    await knowledge.opt_in(ctx)

    (event,) = publish_opt_in.call_args.args
    assert event.event_type is DiscordEventType.KNOWLEDGE_OPT_IN
    (reply,) = ctx.followup.send.call_args.args
    assert "at least 24 hours ago" in reply


async def test_second_use_of_either_command_inside_the_cooldown_publishes_nothing(
    client, clock, publish_opt_out, publish_opt_in
):
    await knowledge.opt_out(make_interaction())
    clock.now += 61
    ctx = make_interaction()

    await knowledge.opt_in(ctx)

    publish_opt_in.assert_not_awaited()
    ctx.response.send_message.assert_awaited_once_with(
        "You changed this setting recently. Try again in 9 minutes.", ephemeral=True
    )


async def test_cooldown_is_per_member_and_ends(client, clock, publish_opt_out):
    await knowledge.opt_out(make_interaction())
    await knowledge.opt_out(make_interaction(member_id=4401))
    clock.now += 600
    await knowledge.opt_out(make_interaction())

    assert [call.args[0].discord_id for call in publish_opt_out.call_args_list] == [
        MEMBER_ID,
        4401,
        MEMBER_ID,
    ]


@pytest.mark.parametrize(
    "interaction, reply",
    [
        pytest.param(make_interaction(guild_id=None), knowledge.NOT_IN_SERVER, id="direct message"),
        pytest.param(make_interaction(guild_id=5), knowledge.NOT_IN_SERVER, id="another server"),
        pytest.param(make_interaction(role_ids=(1,)), knowledge.NOT_VERIFIED, id="unverified"),
    ],
)
async def test_callers_who_are_not_verified_members_in_the_server_are_refused(
    client, publish_opt_out, interaction, reply
):
    await knowledge.opt_out(interaction)

    publish_opt_out.assert_not_awaited()
    interaction.response.send_message.assert_awaited_once_with(reply, ephemeral=True)


@pytest.mark.parametrize(
    "failure", [{"return_value": False}, {"side_effect": ConnectionError("rabbit down")}]
)
async def test_failed_publish_tells_the_member_and_does_not_start_the_cooldown(
    client, publish_opt_out, failure
):
    publish_opt_out.configure_mock(**failure)
    ctx = make_interaction()

    await knowledge.opt_out(ctx)

    ctx.followup.send.assert_awaited_once_with(knowledge.NOT_RECORDED, ephemeral=True)
    assert knowledge.cooldown.claim(MEMBER_ID) == 0


def test_cooldown_forgets_members_whose_wait_has_ended(clock):
    cooldown = MemberCooldown(600, clock)
    cooldown.claim(1)
    clock.now += 600
    cooldown.claim(2)

    assert list(cooldown._free_at) == [2]


def test_leave_event_carries_the_member_id_and_time():
    event = MemberLeaveEvent(discord_id=MEMBER_ID, left_at="2026-10-14T22:07:44+00:00")
    assert json.loads(json.dumps(event.__dict__)) == {
        "discord_id": MEMBER_ID,
        "left_at": "2026-10-14T22:07:44+00:00",
        "event_type": "member_leave",
    }
