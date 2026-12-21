import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from evals import openrouter
from evals.openrouter import OpenRouter
from evals.prompt import Prompt
from evals.provider import ModelId, ProviderError

PROMPT = Prompt(system="rules", user="question")
MODEL = ModelId("vendor/model")


def stream(*lines: str) -> bytes:
    return "".join(f"{line}\n\n" for line in lines).encode()


def chunk(text: str) -> str:
    return "data: " + json.dumps({"choices": [{"delta": {"content": text}}]})


def ticking_clock() -> Iterator[float]:
    moment = 0.0
    while True:
        yield moment
        moment += 0.5


def provider(handler: httpx.MockTransport) -> OpenRouter:
    ticks = ticking_clock()
    return OpenRouter(httpx.AsyncClient(transport=handler), "key", clock=lambda: next(ticks))


async def test_streamed_chunks_become_one_answer_with_timings() -> None:
    sent: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = stream(": keep-alive", chunk("Two members "), chunk("reported."), "data: [DONE]")
        return httpx.Response(200, content=body)

    completion = await provider(httpx.MockTransport(respond)).complete(MODEL, PROMPT)

    assert completion.text == "Two members reported."
    assert (completion.first_token_seconds, completion.total_seconds) == (0.5, 1.0)
    assert completion.reasoning == "capped"
    assert sent[0]["model"] == "vendor/model"
    assert sent[0]["temperature"] == 0.2
    assert sent[0]["max_tokens"] == 2000
    assert sent[0]["reasoning"] == {"exclude": True, "max_tokens": 1000}
    assert sent[0]["messages"] == [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "question"},
    ]


async def test_a_reply_cut_off_at_the_token_limit_is_an_error() -> None:
    cut = "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "length"}]})
    response = httpx.Response(200, content=stream(chunk("Two members"), cut, "data: [DONE]"))

    with pytest.raises(ProviderError, match="cut off"):
        await provider(httpx.MockTransport(lambda _: response)).complete(MODEL, PROMPT)


async def test_a_reply_slower_than_the_ai_services_timeout_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("evals.openrouter.REQUEST_TIMEOUT_SECONDS", 0.01)

    async def never(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(60)
        raise AssertionError

    with pytest.raises(ProviderError, match="no answer within"):
        await provider(httpx.MockTransport(never)).complete(MODEL, PROMPT)


def test_token_limits_and_timeout_match_the_ai_service() -> None:
    source = (Path(__file__).parents[3] / "ai/app/llm/openrouter.py").read_text()

    for name in ("COMPLETION_MAX_TOKENS", "REASONING_MAX_TOKENS", "REQUEST_TIMEOUT_SECONDS"):
        assert f"\n{name} = {getattr(openrouter, name)}\n" in source


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(httpx.Response(402, content=b"insufficient credits"), id="http error"),
        pytest.param(
            httpx.Response(200, content=stream('data: {"error": {"message": "overloaded"}}')),
            id="error inside the stream",
        ),
        pytest.param(httpx.Response(200, content=stream("data: [DONE]")), id="empty answer"),
    ],
)
async def test_failed_call_raises_a_provider_error(response: httpx.Response) -> None:
    transport = httpx.MockTransport(lambda _: response)

    with pytest.raises(ProviderError):
        await provider(transport).complete(MODEL, PROMPT)
