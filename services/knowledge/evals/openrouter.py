import asyncio
import json
import time
from collections.abc import Callable

import httpx
from evals.prompt import Prompt
from evals.provider import Completion, ModelId, ProviderError, ReasoningUsed

URL = "https://openrouter.ai/api/v1/chat/completions"

# What the ai service sends for /ask (services/ai/app/llm/openrouter.py, and the
# knowledge client in services/ai/app/main.py). A score only says something
# about /ask while these match.
TEMPERATURE = 0.2
COMPLETION_MAX_TOKENS = 2000
REASONING_EFFORT: ReasoningUsed = "minimal"
REQUEST_TIMEOUT_SECONDS = 45.0


class OpenRouter:
    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._client = client
        self._api_key = api_key
        self._clock = clock

    async def complete(self, model: ModelId, prompt: Prompt) -> Completion:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                return await self._request(model, prompt)
        except TimeoutError as error:
            raise ProviderError(f"no answer within {REQUEST_TIMEOUT_SECONDS:.0f} s") from error

    async def _request(self, model: ModelId, prompt: Prompt) -> Completion:
        started = self._clock()
        first_token: float | None = None
        parts: list[str] = []
        try:
            async with self._client.stream(
                "POST",
                URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=_body(model, prompt),
            ) as response:
                if response.status_code != httpx.codes.OK:
                    detail = (await response.aread()).decode(errors="replace")[:300]
                    raise ProviderError(f"HTTP {response.status_code}: {detail}")
                async for line in response.aiter_lines():
                    text, finish_reason = _delta(line)
                    if finish_reason == "length":
                        # The ai service drops a cut-off reply, so /ask fails too.
                        raise ProviderError("the reply was cut off (finish_reason=length)")
                    if text:
                        if first_token is None:
                            first_token = self._clock() - started
                        parts.append(text)
        except httpx.HTTPError as error:
            raise ProviderError(f"{type(error).__name__}: {error}") from error
        if first_token is None:
            raise ProviderError("the model returned no text")
        return Completion(
            text="".join(parts),
            first_token_seconds=first_token,
            total_seconds=self._clock() - started,
            reasoning=REASONING_EFFORT,
        )


def _body(model: ModelId, prompt: Prompt) -> dict[str, object]:
    return {
        "model": model,
        "stream": True,
        "max_tokens": COMPLETION_MAX_TOKENS,
        "temperature": TEMPERATURE,
        "reasoning": {"exclude": True, "effort": REASONING_EFFORT},
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user},
        ],
    }


def _delta(line: str) -> tuple[str, str | None]:
    if not line.startswith("data: ") or line == "data: [DONE]":
        return "", None
    chunk = json.loads(line.removeprefix("data: "))
    if "error" in chunk:
        raise ProviderError(str(chunk["error"].get("message", chunk["error"])))
    choice = (chunk.get("choices") or [{}])[0]
    return choice.get("delta", {}).get("content") or "", choice.get("finish_reason")
