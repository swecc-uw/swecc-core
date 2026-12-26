import json
import logging
from typing import Union

import mq
from mq.events import (
    AttendanceEvent,
    BackfillCheckpointEvent,
    ChannelDeleteEvent,
    ChannelSnapshot,
    CohortStatsUpdate,
    KnowledgeBlockEvent,
    KnowledgePreferenceEvent,
    KnowledgeUnblockEvent,
    MemberLeaveEvent,
    MessageDeleteEvent,
    MessageEditEvent,
    MessageEvent,
    ReactionEvent,
)

logging.basicConfig(level=logging.INFO)

# must match the queue in services/knowledge/consumer.go
KNOWLEDGE_QUEUE = "knowledge.discord-message"


@mq.producer(routing_key="discord.message")
async def publish_message_event(event: MessageEvent):
    logging.info(
        f"publishing message event for {event.discord_id} in channel {event.channel_id} with content {event.content}"
    )

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.message.edit")
async def publish_message_edit_event(event: MessageEditEvent):
    logging.info(f"publishing edit event for message {event.message_id}")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.message.delete", confirm=True, retry=True, queue=KNOWLEDGE_QUEUE)
async def publish_message_delete_event(event: MessageDeleteEvent):
    logging.info(f"publishing delete event for message {event.message_id}")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.channel.delete", confirm=True, retry=True, queue=KNOWLEDGE_QUEUE)
async def publish_channel_delete_event(event: ChannelDeleteEvent):
    logging.info(f"publishing delete event for channel {event.channel_id}")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.knowledge.opt_out", confirm=True, queue=KNOWLEDGE_QUEUE)
async def publish_knowledge_opt_out_event(event: KnowledgePreferenceEvent):
    logging.info(f"publishing knowledge opt-out for member {event.discord_id}")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.knowledge.opt_in", confirm=True, queue=KNOWLEDGE_QUEUE)
async def publish_knowledge_opt_in_event(event: KnowledgePreferenceEvent):
    logging.info(f"publishing knowledge opt-in for member {event.discord_id}")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.knowledge.block", confirm=True, queue=KNOWLEDGE_QUEUE)
async def publish_knowledge_block_event(event: KnowledgeBlockEvent):
    logging.info(f"publishing knowledge block of member {event.discord_id}")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.knowledge.unblock", confirm=True, queue=KNOWLEDGE_QUEUE)
async def publish_knowledge_unblock_event(event: KnowledgeUnblockEvent):
    logging.info(f"publishing knowledge unblock of member {event.discord_id}")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.member.leave", confirm=True, retry=True, queue=KNOWLEDGE_QUEUE)
async def publish_member_leave_event(event: MemberLeaveEvent):
    logging.info(f"publishing leave event for member {event.discord_id}")

    return json.dumps(event.__dict__)


# Backfilled history goes to its own exchange and is not logged here: every
# body on swecc-bot-exchange is written to the bot's log. One producer carries
# both event types, so a page's checkpoint cannot overtake its messages. Waiting
# for confirmation keeps a RabbitMQ restart from losing part of a run that is
# reported as sent; the run itself tries again, so retry stays off.
@mq.producer(
    exchange="swecc-knowledge-exchange",
    routing_key="knowledge.backfill",
    confirm=True,
    queue=KNOWLEDGE_QUEUE,
)
async def publish_backfill_event(event: Union[MessageEvent, BackfillCheckpointEvent]):
    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.attendance")
async def publish_attend_event(event: AttendanceEvent):
    logging.info(
        "Attempting to attend event with key %s for user with discord ID %d",
        event.session_key,
        event.discord_id,
    )

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.channels")
async def publish_channel_snapshot(event: ChannelSnapshot):
    logging.info("Syncing channels with backend")

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.cohort_stats")
async def publish_cohort_stats_update_event(event: CohortStatsUpdate):
    logging.info(
        f"Attempting to update cohort stats {event.stat_url} for user with discord ID {event.discord_id}"
    )

    return json.dumps(event.__dict__)


async def _process_reaction_event(event: ReactionEvent):
    logging.info(
        f"Processing reaction event for user {event.discord_id} in channel "
        f"{event.channel_id} with emoji {event.emoji} and message {event.message_id}"
    )

    return json.dumps(event.__dict__)


@mq.producer(routing_key="discord.reactions.add")
async def publish_reaction_add_event(event: ReactionEvent):
    return await _process_reaction_event(event)


@mq.producer(routing_key="discord.reactions.remove")
async def publish_reaction_remove_event(event: ReactionEvent):
    return await _process_reaction_event(event)
