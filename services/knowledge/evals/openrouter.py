import json
import time
from collections.abc import Callable

import httpx
from evals.prompt import Prompt
from evals.provider import (
    Completion,
    ModelId,
    ProviderError,
    ReasoningRequiredError,
    ReasoningUsed,
)

URL = "https://openrouter.ai/api/v1/chat/completions"

REASONING_REQUIRED = "Reasoning is mandatory"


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
        self._cannot_disable: set[ModelId] = set()

    async def complete(self, model: ModelId, prompt: Prompt) -> Completion:
        try:
            return await self._request(model, prompt, self._setting(model))
        except ReasoningRequiredError:
            self._cannot_disable.add(model)
            return await self._request(model, prompt, "minimal")

    def _setting(self, model: ModelId) -> ReasoningUsed:
        return "minimal" if model in self._cannot_disable else "off"

    async def _request(
        self, model: ModelId, prompt: Prompt, reasoning: ReasoningUsed
    ) -> Completion:
        started = self._clock()
        first_token: float | None = None
        parts: list[str] = []
        try:
            async with self._client.stream(
                "POST",
                URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=_body(model, prompt, reasoning),
            ) as response:
                if response.status_code != httpx.codes.OK:
                    detail = (await response.aread()).decode(errors="replace")[:300]
                    if REASONING_REQUIRED in detail:
                        raise ReasoningRequiredError(detail)
                    raise ProviderError(f"HTTP {response.status_code}: {detail}")
                async for line in response.aiter_lines():
                    text = _delta_text(line)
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
            reasoning=reasoning,
        )


def _body(model: ModelId, prompt: Prompt, reasoning: ReasoningUsed) -> dict[str, object]:
    body: dict[str, object] = {
        "model": model,
        "stream": True,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user},
        ],
    }
    body["reasoning"] = {"enabled": False} if reasoning == "off" else {"effort": "minimal"}
    return body


def _delta_text(line: str) -> str:
    if not line.startswith("data: ") or line == "data: [DONE]":
        return ""
    chunk = json.loads(line.removeprefix("data: "))
    if "error" in chunk:
        raise ProviderError(str(chunk["error"].get("message", chunk["error"])))
    choices = chunk.get("choices") or [{}]
    return choices[0].get("delta", {}).get("content") or ""
