from dataclasses import dataclass
from typing import Literal, NewType, Protocol

from evals.prompt import Prompt

ModelId = NewType("ModelId", str)

type ReasoningUsed = Literal["off", "minimal"]


@dataclass(frozen=True)
class Completion:
    text: str
    first_token_seconds: float
    total_seconds: float
    reasoning: ReasoningUsed


class ProviderError(Exception):
    pass


class ReasoningRequiredError(ProviderError):
    pass


class Provider(Protocol):
    async def complete(self, model: ModelId, prompt: Prompt) -> Completion: ...
