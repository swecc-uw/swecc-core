import json

from mq.events import ChannelDeleteEvent


def test_channel_delete_carries_only_the_channel():
    assert json.loads(json.dumps(ChannelDeleteEvent(99001).__dict__)) == {
        "channel_id": 99001,
        "event_type": "channel_delete",
    }
