"""Tests for GeminiAPI."""

import asyncio
import time
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from APIs.GeminiAPI import FAILED_RESPONSE_MESSAGE, GeminiAPI, Metadata


class FakeAI:
    """The AI service's inference routes, with its in-memory configs and results."""

    def __init__(self):
        self.configs = {}
        self.completions = []
        self.requests = 0
        self.polls_until_done = 0
        self.result = {"status": "success", "result": "Response: hi"}
        self.result_status = 200
        self.config_status = 200
        self.hang = asyncio.Event()
        self.hang.set()

    def restart(self):
        self.configs.clear()

    async def config(self, request):
        self.requests += 1
        await self.hang.wait()
        if self.config_status == 200:
            self.configs.setdefault(request.match_info["key"], await request.json())
        return web.json_response({}, status=self.config_status)

    async def complete(self, request):
        self.requests += 1
        self.completions.append((request.match_info["key"], await request.json()))
        return web.json_response({"request_id": "req-1"}, status=202)

    async def status(self, request):
        self.requests += 1
        if self.completions[-1][0] not in self.configs:
            return web.json_response({"status": "error", "error": "no config"}, status=500)
        if self.polls_until_done:
            self.polls_until_done -= 1
            return web.json_response({"status": "in_progress"})
        return web.json_response(self.result, status=self.result_status)


@pytest.fixture
async def ai():
    fake = FakeAI()
    app = web.Application()
    app.router.add_post("/inference/{key}/config", fake.config)
    app.router.add_post("/inference/{key}/complete", fake.complete)
    app.router.add_get("/inference/status/{request_id}", fake.status)
    async with TestServer(app) as server:
        fake.url = str(server.make_url("")).rstrip("/")
        yield fake
        fake.hang.set()


def discord_message(content, role_id=789012, bot=False):
    message = Mock()
    message.content = content
    message.author.bot = bot
    message.author.roles = [Mock(id=role_id)]
    message.channel.id = 123456
    message.channel.send = AsyncMock()
    return message


async def longest_stall(coro):
    """Run coro and return the longest time the event loop went without running."""
    longest = 0.0

    async def tick():
        nonlocal longest
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            longest = max(longest, now - last)
            last = now

    ticker = asyncio.create_task(tick())
    await asyncio.sleep(0)
    await coro
    await asyncio.sleep(0.02)
    ticker.cancel()
    return longest


class TestMetadata:
    """Test suite for Metadata dataclass."""

    def test_metadata_creation(self):
        """Test creating Metadata instance."""
        # Arrange & Act
        metadata = Metadata(is_authorized=True, author="test_user")

        # Assert
        assert metadata.is_authorized is True
        assert metadata.author == "test_user"

    def test_metadata_frozen(self):
        """Test that Metadata is immutable."""
        # Arrange
        metadata = Metadata(is_authorized=True, author="test_user")

        # Act & Assert
        with pytest.raises((AttributeError, TypeError)):  # FrozenInstanceError
            metadata.is_authorized = False

    def test_metadata_optional_fields(self):
        """Test Metadata with None values."""
        # Arrange & Act
        metadata = Metadata(is_authorized=None, author=None)

        # Assert
        assert metadata.is_authorized is None
        assert metadata.author is None


class TestGeminiAPI:
    """Test suite for GeminiAPI."""

    @pytest.fixture
    def api(self):
        """Create a GeminiAPI instance for testing."""
        with patch.dict(
            "os.environ",
            {
                "OFF_TOPIC_CHANNEL_ID": "123456",
                "OFFICER_ROLE_ID": "789012",
                "AI_API_URL": "http://test-ai:8008",
            },
        ):
            return GeminiAPI()

    def test_init(self, api):
        """Test API initialization."""
        # Arrange & Act - done in fixture
        # Assert
        assert api.OFF_TOPIC_CHANNEL_ID == 123456
        assert api.allowlisted_roles_id == [789012]
        assert api.url == "http://test-ai:8008"
        assert api.max_context_length == 2000
        assert api.context_invalidation_time_seconds == 600

    def test_init_with_custom_params(self):
        """Test API initialization with custom parameters."""
        # Arrange & Act
        with patch.dict(
            "os.environ", {"OFF_TOPIC_CHANNEL_ID": "123456", "OFFICER_ROLE_ID": "789012"}
        ):
            api = GeminiAPI(max_context_length=5000, context_invalidation_time_seconds=1200)

        # Assert
        assert api.max_context_length == 5000
        assert api.context_invalidation_time_seconds == 1200

    def test_generate_system_instruction(self, api):
        """Test system instruction generation."""
        # Arrange & Act
        instruction = api.generate_system_instruction()

        # Assert
        assert api.ROLE in instruction
        assert api.REPLY_INSTRUCTION in instruction
        assert api.AUTHORIZED_INSTRUCTION not in instruction
        assert api.UNAUTHORIZED_INSTRUCTION not in instruction
        assert "is_authorized" not in instruction

    def test_policy_instruction_follows_the_role_check(self, api):
        """The Discord role check selects the instruction. The model does not."""
        assert api.policy_instruction(True) == api.AUTHORIZED_INSTRUCTION
        assert api.policy_instruction(False) == api.UNAUTHORIZED_INSTRUCTION

    def test_format_user_message(self, api):
        """Test formatting user message."""
        # Arrange
        mock_message = Mock()
        mock_message.content = "rusty what is the weather?"

        # Act
        result = api.format_user_message(mock_message)

        # Assert
        assert result == "what is the weather?"

    def test_format_user_message_case_insensitive(self, api):
        """Test formatting user message is case insensitive."""
        # Arrange
        mock_message = Mock()
        mock_message.content = "RUSTY tell me a joke"

        # Act
        result = api.format_user_message(mock_message)

        # Assert
        assert result == "tell me a joke"

    def test_is_authorized_with_authorized_user(self, api):
        """Test authorization check for authorized user."""
        # Arrange
        mock_role = Mock()
        mock_role.id = 789012
        mock_message = Mock()
        mock_message.author.roles = [mock_role]

        # Act
        result = api.is_authorized(mock_message)

        # Assert
        assert result is True

    def test_is_authorized_with_unauthorized_user(self, api):
        """Test authorization check for unauthorized user."""
        # Arrange
        mock_role = Mock()
        mock_role.id = 999999
        mock_message = Mock()
        mock_message.author.roles = [mock_role]

        # Act
        result = api.is_authorized(mock_message)

        # Assert
        assert result is False

    def test_clean_response_removes_prefix(self, api):
        """Test cleaning response removes prefix."""
        # Arrange
        response = "Response: This is the actual response"

        # Act
        result = api.clean_response(response)

        # Assert
        assert result == "This is the actual response"

    def test_clean_response_truncates_long_response(self, api):
        """Test cleaning response truncates long messages."""
        # Arrange
        response = "a" * 2500

        # Act
        result = api.clean_response(response)

        # Assert
        assert len(result) == 2000
        assert result.endswith("...")

    def test_clean_response_blocks_mentions(self, api):
        """Test cleaning response blocks @ mentions."""
        # Arrange
        response = "Hello @user, how are you?"

        # Act
        result = api.clean_response(response)

        # Assert
        assert result == "NO"

    @pytest.fixture
    def connected(self, api, ai):
        api.url = ai.url
        api.polling_interval = 0.01
        return api

    async def test_question_is_answered(self, connected, ai):
        message = discord_message("rusty what is a mutex")

        await connected.process_message_event(message)

        message.channel.send.assert_awaited_once_with("hi")
        key, body = ai.completions[0]
        assert key == "swecc-bot"
        assert body["message"] == "what is a mutex"
        assert body["metadata"]["is_authorized"] is True
        assert body["system_instruction"] == connected.AUTHORIZED_INSTRUCTION
        assert ai.configs[key]["system_instruction"] == connected.generate_system_instruction()

    @pytest.mark.parametrize(
        "message",
        [discord_message("good morning"), discord_message("rusty hi", bot=True)],
        ids=["ordinary", "from a bot"],
    )
    async def test_other_messages_do_not_contact_the_ai_service(self, connected, ai, message):
        await connected.process_message_event(message)

        assert ai.requests == 0
        message.channel.send.assert_not_awaited()

    async def test_event_loop_keeps_running_while_the_model_works(self, connected, ai):
        ai.polls_until_done = 3
        connected.polling_interval = 0.3
        message = discord_message("rusty hi")

        stall = await longest_stall(connected.process_message_event(message))

        message.channel.send.assert_awaited_once_with("hi")
        assert stall < 0.25

    async def test_unresponsive_service_times_out_without_blocking(self, connected, ai):
        ai.hang.clear()
        connected.request_timeout = aiohttp.ClientTimeout(total=0.5)
        message = discord_message("rusty hi")

        stall = await longest_stall(connected.process_message_event(message))

        message.channel.send.assert_awaited_once_with(FAILED_RESPONSE_MESSAGE)
        assert stall < 0.25

    async def test_service_restart_between_questions(self, connected, ai):
        for _ in range(2):
            message = discord_message("rusty hi")
            await connected.process_message_event(message)
            message.channel.send.assert_awaited_once_with("hi")
            assert await connected.process_timeline_message("OA 1/1", True, "u") == "hi"
            ai.restart()

    async def test_unreachable_service_gives_a_reply(self, api, unused_tcp_port):
        api.url = f"http://127.0.0.1:{unused_tcp_port}"
        message = discord_message("rusty hi")

        await api.process_message_event(message)

        message.channel.send.assert_awaited_once_with(FAILED_RESPONSE_MESSAGE)

    async def test_rejected_config_stops_the_request(self, connected, ai):
        ai.config_status = 500

        result = await connected.get_welcome_message("TestUser", "1")

        assert result == FAILED_RESPONSE_MESSAGE
        assert ai.completions == []

    async def test_model_failure(self, connected, ai):
        ai.result, ai.result_status = {"status": "error", "error": "upstream"}, 500

        assert await connected.get_welcome_message("TestUser", "1") == FAILED_RESPONSE_MESSAGE

    async def test_error_status(self, connected, ai):
        ai.result = {"status": "error"}

        assert "Error occurred" in await connected.get_welcome_message("TestUser", "1")

    async def test_polling_gives_up(self, connected, ai):
        ai.polls_until_done = 100
        connected.max_tries = 3

        assert await connected.get_welcome_message("TestUser", "1") == FAILED_RESPONSE_MESSAGE

    async def test_get_welcome_message(self, connected, ai):
        ai.result = {"status": "success", "result": "Welcome to SWECC!"}

        assert await connected.get_welcome_message("TestUser", "123456789") == "Welcome to SWECC!"

        key, body = ai.completions[0]
        assert key == "welcome_message"
        assert body["needs_context"] is False
        assert "<@123456789>" in body["message"]
