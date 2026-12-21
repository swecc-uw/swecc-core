import asyncio
import logging
from datetime import datetime, timezone

import admin.filter as filter
import aiohttp
import discord
import mq
import mq.producers
import slash_commands.admin as admin
import slash_commands.ask as ask
import slash_commands.auth as auth
import slash_commands.knowledge as knowledge
import slash_commands.misc as misc
import slash_commands.reading as reading
from APIs.GeminiAPI import GeminiAPI
from APIs.SweccAPI import SweccAPI
from discord.ext import commands
from dotenv import load_dotenv
from mq.capture import build_delete_events, build_edit_event, build_message_event
from mq.events import ChannelDeleteEvent, DiscordEventType, MemberLeaveEvent, ReactionEvent
from settings.context import BotContext
from tasks.index import start_daily_tasks

load_dotenv()

swecc = SweccAPI()
gemini = GeminiAPI()
bot_context = BotContext()
intents = discord.Intents.all()
intents.message_content = True
do_not_timeout = set()
client = commands.Bot(command_prefix=bot_context.prefix, intents=intents)
logging.basicConfig(
    level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s"
)


@client.event
async def on_ready():
    logging.info(f"{client.user} has connected to Discord!")
    try:
        synced = await client.tree.sync()
        logging.info(f"Synced {synced} commands")
    except Exception as e:
        logging.info(f"Failed to sync commands: {e}")

    logging.info("Bot is ready")


@client.event
async def on_member_remove(member: discord.Member):
    if member.guild.id == bot_context.swecc_server:
        left_at = datetime.now(timezone.utc).isoformat()
        await mq.producers.publish_member_leave_event(
            MemberLeaveEvent(discord_id=member.id, left_at=left_at)
        )
        await bot_context.log(member, f"{member.display_name} ({member.id}) has left the server.")


@client.event
async def on_member_join(member: discord.Member):
    if member.guild.id == bot_context.swecc_server:
        await bot_context.log(member, f"{member.display_name} ({member.id}) has joined the server.")
        await member.send(
            f"Welcome to the Software Engineering Career Club Discord server, {member.mention}!"
            " In order to become a member, please register"
            " using the `/register` command, or by signing up on https://engagement.swecc.org."
        )


@client.event
async def on_message(message):
    member = message.author
    if member == client.user:
        return

    await mq.producers.publish_message_event(
        build_message_event(message, bot_context.verified_role_id)
    )
    await filter.filter_message(message, bot_context)
    await swecc.process_message_event(message)
    await gemini.process_message_event(message)


@client.event
async def on_raw_message_edit(payload: discord.RawMessageUpdateEvent):
    event = build_edit_event(payload)
    if event is not None:
        await mq.producers.publish_message_edit_event(event)


@client.event
async def on_raw_message_delete(payload: discord.RawMessageDeleteEvent):
    for event in build_delete_events([payload.message_id], payload.channel_id):
        await mq.producers.publish_message_delete_event(event)


@client.event
async def on_raw_bulk_message_delete(payload: discord.RawBulkMessageDeleteEvent):
    for event in build_delete_events(sorted(payload.message_ids), payload.channel_id):
        await mq.producers.publish_message_delete_event(event)


@client.event
async def on_raw_thread_delete(payload: discord.RawThreadDeleteEvent):
    await mq.producers.publish_channel_delete_event(ChannelDeleteEvent(payload.thread_id))


@client.event
async def on_guild_channel_delete(channel: discord.abc.GuildChannel):
    await mq.producers.publish_channel_delete_event(ChannelDeleteEvent(channel.id))


@client.event
async def on_thread_create(thread):
    if thread.guild.id == bot_context.swecc_server:

        if thread.parent_id == bot_context.resume_channel:
            await asyncio.sleep(5)
            message = await thread.fetch_message(thread.id)
            if not message.attachments or not message.attachments[0].content_type.startswith(
                "image"
            ):
                try:
                    channelName = thread.parent.mention
                except:
                    channelName = thread.parent.name
                await message.thread.delete()
                if not message.attachments:
                    await message.author.send(
                        f"Hello {message.author.mention}, your resume post in {channelName} was deleted because it didn't contain a screenshot of your resume. Please try again."
                    )
                else:
                    await message.author.send(
                        f"Hello {message.author.mention}, your resume post in {channelName} was deleted because it didn't contain a screenshot of your resume. Please try again with a screenshot instead of {message.attachments[0].content_type}."
                    )

                await bot_context.log(
                    message,
                    f"{message.author.mention}'s resume post in {channelName} was deleted. File type: {message.attachments[0].content_type if message.attachments else 'none'}",
                )


@client.event
async def on_raw_reaction_add(payload):
    await swecc.process_reaction_event(payload, "REACTION_ADD")
    await mq.producers.publish_reaction_add_event(
        ReactionEvent(
            discord_id=payload.user_id,
            channel_id=payload.channel_id,
            message_id=payload.message_id,
            emoji=payload.emoji.name,
            event_type=DiscordEventType.REACTION_ADD,
        )
    )


@client.event
async def on_raw_reaction_remove(payload):
    await swecc.process_reaction_event(payload, "REACTION_REMOVE")
    await mq.producers.publish_reaction_remove_event(
        ReactionEvent(
            discord_id=payload.user_id,
            channel_id=payload.channel_id,
            message_id=payload.message_id,
            emoji=payload.emoji.name,
            event_type=DiscordEventType.REACTION_REMOVE,
        )
    )


misc.setup(client, bot_context)
auth.setup(client, bot_context)
admin.setup(client, bot_context)
reading.setup(client, bot_context)
knowledge.setup(client, bot_context)
ask.setup(client, bot_context)


async def main():
    async with aiohttp.ClientSession() as session, client:
        client.session = session
        swecc.set_session(session)

        try:
            start_daily_tasks(client, bot_context).start_tasks()
            logging.info("Started daily tasks successfully!!!")
        except Exception as e:
            logging.info(f"Failed to start daily tasks: {e}")

        try:
            await client.start(bot_context.token)
        except Exception as e:
            logging.info(f"Failed to start client: {e}")
        finally:
            await mq.shutdown_rabbitmq()


mq.setup(client, bot_context)

if __name__ == "__main__":
    asyncio.run(main())
