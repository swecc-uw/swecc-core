import json
from collections.abc import Iterator

import httpx
import pytest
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
    assert completion.reasoning == "off"
    assert sent[0]["model"] == "vendor/model"
    assert sent[0]["reasoning"] == {"enabled": False}
    assert sent[0]["messages"] == [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "question"},
    ]


async def test_model_that_cannot_disable_reasoning_is_retried_at_minimal_effort() -> None:
    sent: list[object] = []

    def respond(request: httpx.Request) -> httpx.Response:
        reasoning = json.loads(request.content)["reasoning"]
        sent.append(reasoning)
        if reasoning == {"enabled": False}:
            return httpx.Response(400, content=b"Reasoning is mandatory for this endpoint")
        return httpx.Response(200, content=stream(chunk("ok"), "data: [DONE]"))

    openrouter = provider(httpx.MockTransport(respond))
    first = await openrouter.complete(MODEL, PROMPT)
    second = await openrouter.complete(MODEL, PROMPT)

    assert (first.reasoning, second.reasoning) == ("minimal", "minimal")
    assert sent == [{"enabled": False}, {"effort": "minimal"}, {"effort": "minimal"}]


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
