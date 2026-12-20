from datetime import timedelta

import pytest
from app.ids import ChannelId
from app.policy import CapturePolicy, Verdict
from tests.factories import POSTED_AT, WATCHED_CHANNEL, created

POLICY = CapturePolicy(
    watched_channels=frozenset({WATCHED_CHANNEL}),
    minimum_membership=timedelta(days=7),
    opt_in_wait=timedelta(hours=24),
)


@pytest.mark.parametrize(
    ("overrides", "verdict"),
    [
        pytest.param({}, Verdict.ELIGIBLE, id="verified long-standing member in a watched channel"),
        pytest.param(
            {"channel_id": ChannelId(99001), "parent_channel_id": WATCHED_CHANNEL},
            Verdict.ELIGIBLE,
            id="thread inside a watched channel",
        ),
        pytest.param(
            {"channel_id": ChannelId(5)}, Verdict.CHANNEL_NOT_WATCHED, id="unwatched channel"
        ),
        pytest.param({"author_is_bot": True}, Verdict.AUTHOR_IS_BOT, id="bot author"),
        pytest.param(
            {"author_verified": False}, Verdict.AUTHOR_NOT_VERIFIED, id="unverified author"
        ),
        pytest.param(
            {"author_joined_at": None}, Verdict.AUTHOR_TOO_NEW, id="author with no join date"
        ),
        pytest.param(
            {"author_joined_at": POSTED_AT - timedelta(days=7) + timedelta(seconds=1)},
            Verdict.AUTHOR_TOO_NEW,
            id="joined one second short of a week ago",
        ),
        pytest.param(
            {"author_joined_at": POSTED_AT - timedelta(days=7)},
            Verdict.ELIGIBLE,
            id="joined exactly a week ago",
        ),
        pytest.param({"content": "  \n"}, Verdict.EMPTY_CONTENT, id="attachment-only message"),
    ],
)
def test_verdict(overrides: dict[str, object], verdict: Verdict) -> None:
    assert POLICY.judge(created(**overrides)) is verdict
