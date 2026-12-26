import asyncio
import json
import logging
import random
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from APIs.KnowledgeAPI import BackfillState, KnowledgeAPI, Marker
from mq import producers
from slash_commands import backfill, knowledge
from slash_commands.backfill import BackfillOptions, BackfillRun

SWECC_SERVER = 123456789
ADMIN_CHANNEL = 111111111
VERIFIED_ROLE_ID = 666666666
OFFICER_ROLE_ID = 777777777
OFFICER_ID = 9001
CHANNEL_ID = 88421
JOINED_AT = datetime(2025, 9, 1, tzinfo=timezone.utc)
FIRST_DAY = datetime(2026, 1, 1, tzinfo=timezone.utc)


def message_id(day: int) -> int:
    """The ID Discord would give a message posted at noon, `day` days into 2026."""
    return discord.utils.time_snowflake(FIRST_DAY + timedelta(days=day, hours=12))


def make_author(verified=True, bot=False, left=False):
    author = MagicMock(spec=discord.User if left else discord.Member)
    author.id = 4410
    author.bot = bot
    if not left:
        author.joined_at = JOINED_AT
        author.roles = [MagicMock(id=VERIFIED_ROLE_ID)] if verified else []
    return author


def make_message(channel, day, content="got my invite 9 days after", **author):
    message = MagicMock(spec=discord.Message)
    message.id = message_id(day)
    message.author = make_author(**author)
    message.channel = channel
    message.content = content
    message.created_at = FIRST_DAY + timedelta(days=day, hours=12)
    message.reference = None
    return message


def http_error(kind, status):
    return kind(MagicMock(status=status, reason="test"), "test")


def make_channel(days=(), spec=discord.TextChannel, channel_id=CHANNEL_ID, private=False):
    """A channel holding one eligible message for each day. `failures` are raised by its next requests."""
    channel = MagicMock(spec=spec)
    channel.id = channel_id
    channel.mention = f"<#{channel_id}>"
    channel.guild = MagicMock(id=SWECC_SERVER)
    channel.messages = [make_message(channel, day) for day in days]
    channel.last_message_id = channel.messages[-1].id if channel.messages else None
    channel.failures = []
    channel.requests = []
    channel.threads = []
    if spec is discord.Thread:
        channel.parent_id = CHANNEL_ID
        channel.is_private.return_value = private

    async def history(limit, after, oldest_first):
        assert oldest_first
        channel.requests.append(after.id if after else 0)
        if channel.failures:
            raise channel.failures.pop(0)
        newer = [m for m in channel.messages if m.id > (after.id if after else 0)]
        for message in newer[:limit]:
            yield message

    async def archived_threads(limit):
        for thread in channel.archived:
            yield thread

    channel.history = history
    channel.archived = []
    channel.archived_threads = archived_threads
    return channel


class Recorder:
    """Stands in for the queue and the clock."""

    def __init__(self):
        self.events = []
        self.sleeps = []
        self.refusals = 0

    async def publish(self, event):
        if self.refusals:
            self.refusals -= 1
            return False
        self.events.append(json.loads(json.dumps(event.__dict__)))
        return True

    async def sleep(self, seconds):
        self.sleeps.append(seconds)

    def messages(self):
        return [e["message_id"] for e in self.events if e["event_type"] == "message_backfill"]

    def checkpoints(self):
        return [
            (e["channel_id"], e["start_message_id"], e["last_message_id"])
            for e in self.events
            if e["event_type"] == "knowledge_backfill_checkpoint"
        ]


@pytest.fixture
def queue():
    return Recorder()


def make_run(channel, queue, markers=None, **options):
    options.setdefault("dry_run", False)
    return BackfillRun(
        channel=channel,
        options=BackfillOptions(**options),
        verified_role_id=VERIFIED_ROLE_ID,
        started_by=OFFICER_ID,
        publish=queue.publish,
        sleep=queue.sleep,
        markers=markers or {},
    )


async def test_history_is_sent_oldest_first_with_a_checkpoint_behind_every_page(queue):
    channel = make_channel(days=range(250))
    run = make_run(channel, queue)

    await run.run()

    ids = [message.id for message in channel.messages]
    assert run.status == backfill.FINISHED
    assert queue.messages() == ids
    assert queue.checkpoints() == [
        (CHANNEL_ID, 0, ids[99]),
        (CHANNEL_ID, 0, ids[199]),
        (CHANNEL_ID, 0, ids[249]),
    ]
    # Each checkpoint follows the last message of its page.
    assert queue.events[100]["last_message_id"] == queue.events[99]["message_id"]
    assert channel.requests == [0, ids[99], ids[199]]
    assert (run.read, run.sent) == (250, 250)


async def test_backfilled_message_is_the_live_event_with_its_own_type(queue):
    channel = make_channel(days=[3])

    await make_run(channel, queue).run()

    assert queue.events[0] == {
        "discord_id": 4410,
        "channel_id": CHANNEL_ID,
        "content": "got my invite 9 days after",
        "event_type": "message_backfill",
        "message_id": message_id(3),
        "created_at": "2026-01-04T12:00:00+00:00",
        "parent_channel_id": None,
        "in_private_thread": False,
        "reply_to_id": None,
        "author_is_bot": False,
        "author_verified": True,
        "author_joined_at": "2025-09-01T00:00:00+00:00",
    }


async def test_messages_the_service_would_refuse_are_counted_and_not_sent(queue):
    channel = make_channel(days=[0])
    channel.messages += [
        make_message(channel, 1, bot=True),
        make_message(channel, 2, verified=False),
        make_message(channel, 3, left=True),
        make_message(channel, 4, content="  "),
    ]
    channel.last_message_id = message_id(4)
    run = make_run(channel, queue)

    await run.run()

    assert queue.messages() == [message_id(0)]
    assert run.skipped == {backfill.FROM_BOT: 1, backfill.NOT_VERIFIED: 2, backfill.NO_TEXT: 1}
    # The skipped ones are still behind the checkpoint: the next run does not read them again.
    assert queue.checkpoints() == [(CHANNEL_ID, 0, message_id(4))]
    assert "Skipped 1 from bots, 2 from authors who are not verified or have left" in run.summary()


async def test_dry_run_counts_and_sends_nothing(queue):
    run = make_run(make_channel(days=range(120)), queue, dry_run=True)

    await run.run()

    assert queue.events == []
    assert (run.read, run.sent) == (120, 120)
    assert "Would send 120 to the knowledge service. Nothing was sent or saved." in run.summary()


async def test_next_run_continues_after_the_saved_marker(queue):
    channel = make_channel(days=range(10))
    markers = {CHANNEL_ID: Marker(start=0, last=message_id(6))}

    await make_run(channel, queue, markers).run()

    assert channel.requests == [message_id(6)]
    assert queue.messages() == [message_id(7), message_id(8), message_id(9)]
    assert queue.checkpoints() == [(CHANNEL_ID, 0, message_id(9))]


async def test_channel_with_nothing_new_costs_no_request(queue):
    channel = make_channel(days=range(10))
    run = make_run(channel, queue, {CHANNEL_ID: Marker(start=0, last=message_id(9))})

    await run.run()

    assert (channel.requests, queue.events, queue.sleeps) == ([], [], [])
    assert run.status == backfill.FINISHED


async def test_date_cutoff_leaves_older_messages_alone(queue):
    channel = make_channel(days=range(10))
    cutoff = discord.utils.time_snowflake(FIRST_DAY + timedelta(days=7))

    await make_run(channel, queue, after=FIRST_DAY + timedelta(days=7)).run()

    assert queue.messages() == [message_id(7), message_id(8), message_id(9)]
    assert queue.checkpoints() == [(CHANNEL_ID, cutoff, message_id(9))]


async def test_marker_from_a_later_cutoff_does_not_hide_older_messages(queue):
    channel = make_channel(days=range(10))
    later_cutoff = discord.utils.time_snowflake(FIRST_DAY + timedelta(days=7))
    markers = {CHANNEL_ID: Marker(start=later_cutoff, last=message_id(9))}

    await make_run(channel, queue, markers).run()

    assert queue.messages() == [message.id for message in channel.messages]
    assert queue.checkpoints() == [(CHANNEL_ID, 0, message_id(9))]


async def test_marker_that_reaches_further_back_than_the_cutoff_is_kept(queue):
    channel = make_channel(days=range(10))
    markers = {CHANNEL_ID: Marker(start=0, last=message_id(8))}

    await make_run(channel, queue, markers, after=FIRST_DAY + timedelta(days=3)).run()

    assert queue.messages() == [message_id(9)]
    assert queue.checkpoints() == [(CHANNEL_ID, 0, message_id(9))]


async def test_restart_ignores_the_marker(queue):
    channel = make_channel(days=range(3))
    markers = {CHANNEL_ID: Marker(start=0, last=message_id(2))}

    await make_run(channel, queue, markers, restart=True).run()

    assert len(queue.messages()) == 3


async def test_run_stops_at_its_message_limit_and_the_next_one_goes_on(queue):
    channel = make_channel(days=range(250))
    run = make_run(channel, queue, limit=130)

    await run.run()

    assert run.status == backfill.LIMIT_REACHED
    assert run.read == 130
    ((_, _, reached),) = queue.checkpoints()[-1:]
    assert reached == channel.messages[129].id
    assert "Run it again to continue from the saved position." in run.summary()

    second = Recorder()
    await make_run(channel, second, {CHANNEL_ID: Marker(0, reached)}, limit=130).run()
    assert second.messages() == [message.id for message in channel.messages[130:]]


async def test_stop_ends_the_run_before_the_next_page(queue):
    channel = make_channel(days=range(250))
    run = make_run(channel, queue)

    async def stop_after_first_page(seconds):
        run.stop_requested = True

    run.sleep = stop_after_first_page
    await run.run()

    assert run.status == backfill.STOPPED
    assert len(queue.messages()) == 100


async def test_run_waits_its_pace_after_every_request(queue):
    await make_run(make_channel(days=range(250)), queue, pace=2.5).run()

    assert queue.sleeps == [2.5, 2.5, 2.5]


async def test_threads_are_read_after_the_channel_with_their_parent_on_the_checkpoint(queue):
    channel = make_channel(days=[0])
    active = make_channel(days=[1], spec=discord.Thread, channel_id=90002)
    archived = make_channel(days=[2], spec=discord.Thread, channel_id=90001)
    private = make_channel(days=[3], spec=discord.Thread, channel_id=90003, private=True)
    channel.threads = [active, private]
    channel.archived = [archived]

    run = make_run(channel, queue)
    await run.run()

    assert queue.messages() == [message_id(0), message_id(2), message_id(1)]
    assert [e["parent_channel_id"] for e in queue.events] == [None, None] + [CHANNEL_ID] * 4
    assert private.requests == []
    assert run.channels_read == 3


async def test_threads_can_be_left_out(queue):
    channel = make_channel(days=[0])
    channel.threads = [make_channel(days=[1], spec=discord.Thread, channel_id=90002)]

    await make_run(channel, queue, threads=False).run()

    assert queue.messages() == [message_id(0)]


async def test_forum_channel_is_read_through_its_threads(queue):
    forum = make_channel(spec=discord.ForumChannel)
    forum.threads = [make_channel(days=[1], spec=discord.Thread, channel_id=90002)]

    await make_run(forum, queue).run()

    assert queue.messages() == [message_id(1)]
    assert forum.requests == []


async def test_failed_request_is_tried_again_after_a_growing_wait(queue):
    channel = make_channel(days=range(3))
    channel.failures = [
        http_error(discord.HTTPException, 429),
        http_error(discord.DiscordServerError, 503),
        asyncio.TimeoutError(),
    ]
    run = make_run(channel, queue, pace=1)

    await run.run()

    assert run.status == backfill.FINISHED
    assert len(queue.messages()) == 3
    assert queue.sleeps == [2, 4, 8, 1]
    # Every attempt asked for the same page.
    assert channel.requests == [0, 0, 0, 0]


async def test_run_fails_after_five_retries_and_saves_no_position_for_that_page(queue):
    channel = make_channel(days=range(150))
    run = make_run(channel, queue)
    first_page = channel.history

    async def fail_from_second_page(limit, after, oldest_first):
        if after is None:
            async for message in first_page(limit=limit, after=after, oldest_first=oldest_first):
                yield message
        else:
            raise http_error(discord.DiscordServerError, 503)

    channel.history = fail_from_second_page
    await run.run()

    assert run.status == "failed (DiscordServerError)"
    assert queue.sleeps == [1.0, 2, 4, 8, 16, 32]
    assert queue.checkpoints() == [(CHANNEL_ID, 0, channel.messages[99].id)]


async def test_request_discord_refuses_for_good_is_not_retried(queue):
    channel = make_channel(days=range(3))
    channel.failures = [http_error(discord.HTTPException, 400)]
    run = make_run(channel, queue)

    await run.run()

    assert run.status == "failed (HTTPException)"
    assert queue.sleeps == []


async def test_thread_the_bot_cannot_read_is_counted_and_the_run_goes_on(queue):
    channel = make_channel(days=[0])
    hidden = make_channel(days=[1], spec=discord.Thread, channel_id=90001)
    hidden.failures = [http_error(discord.Forbidden, 403)]
    channel.threads = [hidden, make_channel(days=[2], spec=discord.Thread, channel_id=90002)]
    run = make_run(channel, queue)

    await run.run()

    assert run.status == backfill.FINISHED
    assert queue.messages() == [message_id(0), message_id(2)]
    assert run.channels_unreadable == 1
    assert "Could not read 1 channel or thread." in run.summary()


async def test_event_the_queue_refuses_is_sent_again(queue):
    queue.refusals = 2
    run = make_run(make_channel(days=[0]), queue)

    await run.run()

    assert run.status == backfill.FINISHED
    assert queue.messages() == [message_id(0)]
    assert queue.sleeps[:2] == [2, 4]


async def test_run_fails_when_the_queue_keeps_refusing(queue):
    queue.refusals = 100
    run = make_run(make_channel(days=[0]), queue)

    await run.run()

    assert run.status == "failed (BackfillFailed)"
    assert queue.events == []


# The commands


def make_interaction(role_ids=(OFFICER_ROLE_ID,), guild_id=SWECC_SERVER):
    ctx = MagicMock(spec=discord.Interaction)
    ctx.user = MagicMock(spec=discord.Member)
    ctx.user.id = OFFICER_ID
    ctx.user.roles = [MagicMock(id=role_id) for role_id in role_ids]
    ctx.guild = None if guild_id is None else MagicMock(id=guild_id)
    ctx.response = MagicMock(send_message=AsyncMock(), defer=AsyncMock())
    ctx.followup = MagicMock(send=AsyncMock())
    return ctx


def reply(ctx):
    sent = ctx.followup.send if ctx.followup.send.await_count else ctx.response.send_message
    assert sent.call_args.kwargs["ephemeral"] is True
    return sent.call_args.args[0]


@pytest.fixture
def admin_channel():
    return MagicMock(send=AsyncMock())


@pytest.fixture
def service(monkeypatch):
    return AsyncMock(return_value=BackfillState(watched=True, stored_messages=12, markers={}))


@pytest.fixture
def commands(bot_context, admin_channel, service, queue, monkeypatch):
    client = MagicMock()
    client.get_channel = lambda channel_id: admin_channel if channel_id == ADMIN_CHANNEL else None
    knowledge.setup(client, bot_context)
    monkeypatch.setattr(backfill.knowledge_api, "backfill_state", service)
    monkeypatch.setattr(backfill.mq.producers, "publish_backfill_event", queue.publish)
    return backfill


async def test_commands_are_refused_to_anyone_but_officers_in_the_server(commands, service):
    channel = make_channel(days=[0])
    for ctx_options in ({"role_ids": (VERIFIED_ROLE_ID,)}, {"guild_id": None}, {"guild_id": 5}):
        for command in (lambda ctx: commands.start(ctx, channel), commands.status, commands.stop):
            ctx = make_interaction(**ctx_options)
            await command(ctx)
            assert reply(ctx) == backfill.NOT_OFFICER
    service.assert_not_awaited()
    assert commands.current is None


async def test_backfill_runs_in_the_background_and_reports_to_the_admin_channel(
    commands, queue, admin_channel
):
    channel = make_channel(days=range(3))
    ctx = make_interaction()

    await commands.start(ctx, channel, dry_run=False, pace=0.2)
    await commands.task

    assert reply(ctx) == (
        f"Started the backfill of <#{CHANNEL_ID}>. The knowledge base holds 12 messages from it "
        f"now. The result is posted in <#{ADMIN_CHANNEL}>; `/knowledge backfill-status` shows "
        "progress."
    )
    assert len(queue.messages()) == 3
    (report,) = admin_channel.send.call_args.args
    assert report.splitlines() == [
        f"Knowledge backfill of <#{CHANNEL_ID}>, started by <@{OFFICER_ID}>: finished.",
        "Read 3 messages in 1 channel or thread.",
        "Sent 3 to the knowledge service, which also applies the membership-age and opt-out "
        "rules, so it may store fewer.",
    ]
    mentions = admin_channel.send.call_args.kwargs["allowed_mentions"]
    assert not mentions.users and not mentions.everyone


async def test_backfill_is_a_dry_run_unless_told_otherwise(commands, queue, admin_channel):
    await commands.start(make_interaction(), make_channel(days=range(3)), pace=0.2)
    await commands.task

    assert queue.events == []
    assert admin_channel.send.call_args.args[0].startswith("Dry run of the knowledge backfill")


async def test_backfill_continues_from_the_markers_the_service_holds(commands, queue, service):
    service.return_value.markers = {CHANNEL_ID: Marker(0, message_id(1))}

    await commands.start(make_interaction(), make_channel(days=range(3)), dry_run=False, pace=0.2)
    await commands.task

    service.assert_awaited_once_with(CHANNEL_ID)
    assert queue.messages() == [message_id(2)]


async def test_only_one_backfill_runs_at_a_time(commands, service):
    answer = asyncio.Event()

    async def slow_service(channel_id):
        await answer.wait()
        return BackfillState(watched=True, stored_messages=0, markers={})

    service.side_effect = slow_service
    first = asyncio.create_task(commands.start(make_interaction(), make_channel(days=[0])))
    await asyncio.sleep(0)
    second = make_interaction()

    await commands.start(second, make_channel(days=[0], channel_id=5))

    assert reply(second).startswith(f"A backfill of <#{CHANNEL_ID}> is already running.")
    answer.set()
    await first
    await commands.task


async def test_backfill_does_not_start_when_the_service_is_unreachable(commands, service, queue):
    service.side_effect = OSError("connection refused")
    ctx = make_interaction()

    await commands.start(ctx, make_channel(days=[0]), dry_run=False)

    assert reply(ctx) == backfill.NOT_REACHED
    assert (commands.task, queue.events) == (None, [])
    # The slot is free again.
    service.side_effect = None
    await commands.start(make_interaction(), make_channel(days=[0]), pace=0.2)
    await commands.task


async def test_backfill_of_a_channel_that_is_not_captured_is_refused(commands, service, queue):
    service.return_value.watched = False
    ctx = make_interaction()

    await commands.start(ctx, make_channel(days=[0]), dry_run=False)

    assert "is not captured for the knowledge base" in reply(ctx)
    assert (commands.task, queue.events) == (None, [])


async def test_date_that_cannot_be_read_is_refused(commands, service):
    ctx = make_interaction()

    await commands.start(ctx, make_channel(days=[0]), after="last week")

    assert reply(ctx) == backfill.BAD_DATE
    service.assert_not_awaited()


async def test_after_is_read_as_a_utc_date(commands, queue):
    await commands.start(
        make_interaction(), make_channel(days=range(5)), after="2026-01-04", dry_run=False, pace=0.2
    )
    await commands.task

    assert queue.messages() == [message_id(3), message_id(4)]


async def test_status_and_stop_before_any_run(commands):
    status, stop = make_interaction(), make_interaction()

    await commands.status(status)
    await commands.stop(stop)

    assert (reply(status), reply(stop)) == (backfill.NEVER_RAN, backfill.NONE_RUNNING)


async def test_stop_ends_a_running_backfill_and_status_shows_it(commands, queue, monkeypatch):
    resume = asyncio.Event()

    async def wait(seconds):
        await resume.wait()

    monkeypatch.setattr(BackfillRun, "sleep", staticmethod(wait))
    await commands.start(make_interaction(), make_channel(days=range(250)), dry_run=False)
    while not queue.checkpoints():
        await asyncio.sleep(0)

    stop, status = make_interaction(), make_interaction()
    await commands.stop(stop)
    resume.set()
    await commands.task
    await commands.status(status)

    assert reply(stop) == backfill.STOPPING
    assert len(queue.messages()) == 100
    assert "stopped by an officer" in reply(status)


# The queue and the service


async def test_backfill_events_leave_on_their_own_exchange_and_are_not_logged(caplog, monkeypatch):
    published = {}

    class Producer:
        async def publish(self, message, routing_key, properties):
            published.update(message=message, routing_key=routing_key)
            return True

    def get_or_create_producer(name, exchange, exchange_type, routing_key, **options):
        published.update(exchange=exchange, options=options)
        return Producer()

    monkeypatch.setattr(producers.mq._manager, "get_or_create_producer", get_or_create_producer)
    channel = make_channel(days=[0])
    event = backfill.build_backfill_event(channel.messages[0], VERIFIED_ROLE_ID)

    with caplog.at_level(logging.DEBUG):
        assert await producers.publish_backfill_event(event)

    assert (published["exchange"], published["routing_key"]) == (
        "swecc-knowledge-exchange",
        "knowledge.backfill",
    )
    assert json.loads(published["message"])["event_type"] == "message_backfill"
    assert "got my invite" not in caplog.text
    # Reported as sent only once RabbitMQ holds it in the service's own queue.
    assert published["options"]["confirm"] is True
    assert published["options"]["queue"] == producers.KNOWLEDGE_QUEUE


async def test_service_answer_becomes_markers_by_channel():
    async def progress(request):
        assert request.headers["Authorization"] == "Bearer the-key"
        assert request.query["channel_id"] == str(CHANNEL_ID)
        return web.json_response(
            {
                "channel_id": CHANNEL_ID,
                "watched": True,
                "stored_messages": 12,
                "channels": [
                    {"channel_id": CHANNEL_ID, "start_message_id": 0, "last_message_id": 200},
                    {"channel_id": 90001, "start_message_id": 50, "last_message_id": 150},
                ],
            }
        )

    app = web.Application()
    app.router.add_get("/backfill/progress", progress)
    async with TestServer(app) as server:
        state = await KnowledgeAPI(str(server.make_url("/")), "the-key").backfill_state(CHANNEL_ID)

    assert state == BackfillState(
        watched=True,
        stored_messages=12,
        markers={CHANNEL_ID: Marker(0, 200), 90001: Marker(50, 150)},
    )


# Resume, tried on many made-up sequences of runs


@pytest.mark.parametrize("seed", range(60))
async def test_runs_that_stop_or_fail_anywhere_skip_nothing_once_one_finishes(seed):
    """Whatever cuts runs short, the saved markers never pass a message that was not sent."""
    rng = random.Random(seed)
    channel = make_channel(days=range(rng.randint(0, 320)))
    channel.threads = [
        make_channel(
            days=range(400 + 200 * n, 400 + 200 * n + rng.randint(0, 130)),
            spec=discord.Thread,
            channel_id=90001 + n,
        )
        for n in range(rng.randint(0, 3))
    ]
    places = [channel, *channel.threads]
    everything = {message.id for place in places for message in place.messages}
    markers, sent = {}, set()

    for _ in range(80):
        queue = Recorder()
        run = make_run(channel, queue, dict(markers), limit=rng.randint(1, 250))
        cut = rng.choice(["nothing", "nothing", "retries", "discord down", "queue down", "stop"])
        if cut == "retries":
            rng.choice(places).failures = [http_error(discord.DiscordServerError, 503)] * 3
        elif cut == "discord down":
            rng.choice(places).failures = [http_error(discord.DiscordServerError, 503)] * 6
        elif cut == "queue down":
            original, after = queue.publish, rng.randint(0, 150)

            async def publish(event, original=original, after=after):
                return len(queue.events) < after and await original(event)

            run.publish = publish
        elif cut == "stop":
            pages = rng.randint(1, 3)

            async def sleep(seconds, run=run, pages=pages):
                run.stop_requested = len(queue.checkpoints()) >= pages

            run.sleep = sleep

        await run.run()

        # The service applies what the queue accepted, in order.
        this_run = queue.messages()
        assert len(this_run) == len(set(this_run)), "a run sent a message twice"
        sent.update(this_run)
        for place_id, start, last in queue.checkpoints():
            markers[place_id] = Marker(start, last)
        for place in places:
            marker = markers.get(place.id)
            behind = {m.id for m in place.messages if marker and m.id <= marker.last}
            assert behind <= sent, f"{cut}: the marker passed a message that was never sent"
        for place in places:
            place.failures = []
        if run.status == backfill.FINISHED:
            break

    assert run.status == backfill.FINISHED
    assert sent == everything

    again = Recorder()
    await make_run(channel, again, dict(markers)).run()
    assert again.events == []
