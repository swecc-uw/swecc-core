from datetime import timedelta

import pytest
from app.admin import parser, run
from app.ids import AuthorId, ChannelId, MessageId
from app.store import MessageStore
from tests.factories import MESSAGE_ID, POSTED_AT, WATCHED_CHANNEL, created

OTHER_AUTHOR = AuthorId(4401)
THREAD = ChannelId(99001)


@pytest.fixture
async def stocked(store: MessageStore) -> MessageStore:
    await store.insert(created())
    await store.insert(
        created(
            message_id=MessageId(2),
            channel_id=THREAD,
            parent_channel_id=WATCHED_CHANNEL,
            discord_id=OTHER_AUTHOR,
            content="first line\nsecond line " + "x" * 80,
            created_at=POSTED_AT + timedelta(hours=1),
        )
    )
    await store.insert(created(message_id=MessageId(3), created_at=POSTED_AT + timedelta(hours=2)))
    return store


async def admin(store: MessageStore, *arguments: str) -> str:
    return await run(parser().parse_args(arguments), store)


async def test_stats_count_thread_messages_under_their_watched_channel(
    stocked: MessageStore,
) -> None:
    lines = (await admin(stocked, "stats")).splitlines()

    assert lines[1].split() == ["88421", "3", "2", "2026-10-14", "23:07"]
    assert lines[2].split() == ["total", "3"]


async def test_list_shows_newest_first_filtered_and_on_one_line(stocked: MessageStore) -> None:
    everything = (await admin(stocked, "list")).splitlines()[1:]
    by_author = (await admin(stocked, "list", "--author", str(OTHER_AUTHOR))).splitlines()[1:]
    in_thread = await admin(stocked, "list", "--channel", str(THREAD), "--limit", "5")

    assert [line.split()[2] for line in everything] == ["3", "2", str(MESSAGE_ID)]
    assert len(by_author) == 1
    assert by_author[0].endswith("…")
    assert "first line second line" in by_author[0]
    assert len(in_thread.splitlines()) == 2


async def test_show_prints_the_whole_message_or_says_it_is_not_stored(
    stocked: MessageStore,
) -> None:
    shown = await admin(stocked, "show", "2")

    assert "parent channel  88421" in shown
    assert shown.endswith("first line\nsecond line " + "x" * 80)
    assert await admin(stocked, "show", "404") == "not stored"


async def test_delete_removes_one_message(stocked: MessageStore) -> None:
    assert await admin(stocked, "delete", "3") == "deleted 1 message"
    assert await admin(stocked, "delete", "3") == "not stored"
    assert await stocked.get(MESSAGE_ID) is not None


async def test_purge_author_needs_confirmation_and_spares_other_authors(
    stocked: MessageStore,
) -> None:
    assert (await admin(stocked, "purge-author", "4410")).startswith("nothing removed")
    assert await stocked.get(MESSAGE_ID) is not None

    assert await admin(stocked, "purge-author", "4410", "--yes") == "deleted 2 messages"
    assert await stocked.get(MessageId(2)) is not None
    assert await admin(stocked, "stats") != "no messages stored"


async def test_opt_outs_lists_members_and_when_they_opted_out(stocked: MessageStore) -> None:
    await stocked.opt_out(OTHER_AUTHOR, POSTED_AT + timedelta(hours=3))

    lines = (await admin(stocked, "opt-outs")).splitlines()

    assert lines[1].split() == ["2026-10-15", "00:07", str(OTHER_AUTHOR)]


async def test_empty_store_says_so(store: MessageStore) -> None:
    assert await admin(store, "stats") == "no messages stored"
    assert await admin(store, "list") == "no messages stored"
    assert await admin(store, "opt-outs") == "no members have opted out"
