from dataclasses import dataclass
from typing import Literal, NewType, Protocol

from evals.prompt import Prompt

ModelId = NewType("ModelId", str)

# Every run now uses "minimal", like /ask. "off" is kept so that older saved
# runs can still be graded.
type ReasoningUsed = Literal["off", "minimal"]


@dataclass(frozen=True)
class Completion:
    text: str
    first_token_seconds: float
    total_seconds: float
    reasoning: ReasoningUsed


class ProviderError(Exception):
    pass


class Provider(Protocol):
    async def complete(self, model: ModelId, prompt: Prompt) -> Completion: ...
