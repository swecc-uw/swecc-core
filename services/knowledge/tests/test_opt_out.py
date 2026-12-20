from datetime import timedelta

import pytest
from app.capture import Applied, CaptureService, Purged, PurgeReason, Skipped
from app.config import Settings
from app.ids import AuthorId, MessageId
from app.policy import Verdict
from app.store import MessageStore
from tests.factories import AUTHOR, MESSAGE_ID, POSTED_AT, created, left, opted_in, opted_out

OTHER_AUTHOR = AuthorId(4401)
OTHER_MESSAGE = MessageId(2)
LATER_MESSAGE = MessageId(3)


@pytest.fixture
def capture(settings: Settings, store: MessageStore) -> CaptureService:
    return CaptureService(settings.capture_policy, store)


@pytest.fixture
async def stocked(capture: CaptureService) -> CaptureService:
    await capture.handle(created())
    await capture.handle(created(message_id=OTHER_MESSAGE, discord_id=OTHER_AUTHOR))
    return capture


async def test_opt_out_removes_only_that_members_messages(
    stocked: CaptureService, store: MessageStore
) -> None:
    assert await stocked.handle(opted_out()) == Purged(PurgeReason.OPTED_OUT, 1)

    assert await store.get(MESSAGE_ID) is None
    assert await store.get(OTHER_MESSAGE) is not None


async def test_messages_from_an_opted_out_member_are_not_stored(
    stocked: CaptureService, store: MessageStore
) -> None:
    await stocked.handle(opted_out())

    outcome = await stocked.handle(created(message_id=LATER_MESSAGE))

    assert outcome == Skipped(Verdict.AUTHOR_OPTED_OUT)
    assert await store.get(LATER_MESSAGE) is None


async def test_repeated_opt_out_keeps_the_first_time(
    stocked: CaptureService, store: MessageStore
) -> None:
    await stocked.handle(opted_out(hours_after_posting=1))

    assert await stocked.handle(opted_out(hours_after_posting=30)) == Purged(
        PurgeReason.OPTED_OUT, 0
    )
    (opt_out,) = await store.opt_outs()
    assert (opt_out.author_id, opt_out.opted_out_at) == (AUTHOR, POSTED_AT + timedelta(hours=1))


async def test_opt_in_is_refused_until_the_wait_has_passed(
    stocked: CaptureService, store: MessageStore
) -> None:
    await stocked.handle(opted_out(hours_after_posting=1))

    assert await stocked.handle(opted_in(hours_after_posting=24.9)) is Applied.OPT_IN_TOO_SOON
    assert await store.is_opted_out(AUTHOR)


async def test_opt_in_after_the_wait_resumes_capture_without_restoring_messages(
    stocked: CaptureService, store: MessageStore
) -> None:
    await stocked.handle(opted_out(hours_after_posting=1))

    assert await stocked.handle(opted_in(hours_after_posting=25)) is Applied.OPTED_IN
    assert await store.get(MESSAGE_ID) is None
    assert await stocked.handle(created(message_id=LATER_MESSAGE)) is Applied.STORED


async def test_opt_in_from_a_member_who_never_opted_out_changes_nothing(
    stocked: CaptureService, store: MessageStore
) -> None:
    assert await stocked.handle(opted_in(hours_after_posting=25)) is Applied.OPT_IN_IGNORED
    assert await store.get(MESSAGE_ID) is not None
    assert await store.opt_outs() == ()


async def test_leaving_the_server_removes_messages_without_opting_out(
    stocked: CaptureService, store: MessageStore
) -> None:
    assert await stocked.handle(left()) == Purged(PurgeReason.LEFT_SERVER, 1)

    assert await store.get(MESSAGE_ID) is None
    assert await store.get(OTHER_MESSAGE) is not None
    assert not await store.is_opted_out(AUTHOR)
