import asyncio
from datetime import UTC, datetime

from evals.cases import Case, CaseId
from evals.prompt import build_prompt
from evals.provider import ModelId, Provider, ProviderError, ReasoningUsed
from pydantic import AwareDatetime, BaseModel, ConfigDict


class Attempt(BaseModel):
    model_config = ConfigDict(frozen=True, protected_namespaces=())

    model: ModelId
    case_id: CaseId
    repeat: int
    answer: str | None
    first_token_seconds: float | None
    total_seconds: float | None
    reasoning: ReasoningUsed | None
    error: str | None


class Run(BaseModel):
    model_config = ConfigDict(frozen=True)

    started_at: AwareDatetime
    models: tuple[ModelId, ...]
    repeats: int
    attempts: tuple[Attempt, ...]


async def run(
    provider: Provider, models: tuple[ModelId, ...], cases: tuple[Case, ...], repeats: int
) -> Run:
    started_at = datetime.now(UTC)
    per_model = await asyncio.gather(
        *(_run_model(provider, model, cases, repeats) for model in models)
    )
    attempts = tuple(attempt for batch in per_model for attempt in batch)
    return Run(started_at=started_at, models=models, repeats=repeats, attempts=attempts)


async def _run_model(
    provider: Provider, model: ModelId, cases: tuple[Case, ...], repeats: int
) -> list[Attempt]:
    return [
        await _attempt(provider, model, case, repeat)
        for repeat in range(1, repeats + 1)
        for case in cases
    ]


async def _attempt(provider: Provider, model: ModelId, case: Case, repeat: int) -> Attempt:
    try:
        completion = await provider.complete(model, build_prompt(case))
    except ProviderError as error:
        return Attempt(
            model=model,
            case_id=case.id,
            repeat=repeat,
            answer=None,
            first_token_seconds=None,
            total_seconds=None,
            reasoning=None,
            error=str(error),
        )
    return Attempt(
        model=model,
        case_id=case.id,
        repeat=repeat,
        answer=completion.text,
        first_token_seconds=completion.first_token_seconds,
        total_seconds=completion.total_seconds,
        reasoning=completion.reasoning,
        error=None,
    )
