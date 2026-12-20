import pytest
from app.config import Settings
from app.policy import Verdict
from tests.factories import created


def test_capture_is_off_until_channels_are_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KNOWLEDGE_CHANNEL_IDS", raising=False)

    assert Settings().capture_policy.judge(created()) is Verdict.CHANNEL_NOT_WATCHED


def test_channel_ids_are_read_as_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNOWLEDGE_CHANNEL_IDS", "88421, 101010101")

    assert Settings().knowledge_channel_ids == frozenset({88421, 101010101})
