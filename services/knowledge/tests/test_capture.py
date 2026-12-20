import pytest
from app.capture import Applied, CaptureService, Skipped
from app.config import Settings
from app.ids import ChannelId
from app.policy import Verdict
from app.store import MessageStore
from tests.factories import MESSAGE_ID, POSTED_AT, created, deleted, edited


@pytest.fixture
def capture(settings: Settings, store: MessageStore) -> CaptureService:
    return CaptureService(settings.capture_policy, store)


async def test_eligible_message_is_stored_with_its_context(
    capture: CaptureService, store: MessageStore
) -> None:
    assert await capture.handle(created()) is Applied.STORED

    row = await store.get(MESSAGE_ID)
    assert row is not None
    assert (row.author_id, row.channel_id, row.reply_to_id) == (4410, 88421, 1295549998877)
    assert (row.content, row.created_at, row.edited_at) == (
        "got my invite 9 days after",
        POSTED_AT,
        None,
    )


async def test_ineligible_message_is_skipped_and_not_stored(
    capture: CaptureService, store: MessageStore
) -> None:
    outcome = await capture.handle(created(channel_id=ChannelId(5)))

    assert outcome == Skipped(Verdict.CHANNEL_NOT_WATCHED)
    assert await store.get(MESSAGE_ID) is None


async def test_redelivered_message_does_not_undo_a_later_edit(
    capture: CaptureService, store: MessageStore
) -> None:
    await capture.handle(created())
    await capture.handle(edited("9 days", minutes_after_posting=5))

    assert await capture.handle(created()) is Applied.ALREADY_STORED
    row = await store.get(MESSAGE_ID)
    assert row is not None
    assert row.content == "9 days"


async def test_only_a_newer_edit_replaces_the_content(
    capture: CaptureService, store: MessageStore
) -> None:
    await capture.handle(created())

    assert await capture.handle(edited("second edit", minutes_after_posting=10)) is Applied.EDITED
    assert (
        await capture.handle(edited("first edit", minutes_after_posting=5)) is Applied.EDIT_IGNORED
    )
    row = await store.get(MESSAGE_ID)
    assert row is not None
    assert (row.content, row.edited_at) == ("second edit", edited("", 10).edited_at)


async def test_edit_or_delete_of_a_message_never_stored_changes_nothing(
    capture: CaptureService, store: MessageStore
) -> None:
    assert await capture.handle(edited("9 days", minutes_after_posting=5)) is Applied.EDIT_IGNORED
    assert await capture.handle(deleted()) is Applied.DELETE_IGNORED
    assert await store.get(MESSAGE_ID) is None


async def test_delete_removes_the_stored_message(
    capture: CaptureService, store: MessageStore
) -> None:
    await capture.handle(created())

    assert await capture.handle(deleted()) is Applied.DELETED
    assert await store.get(MESSAGE_ID) is None
