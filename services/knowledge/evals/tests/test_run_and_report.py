from dataclasses import dataclass

from evals.cases import load_cases
from evals.prompt import ABSTENTION, Prompt
from evals.provider import Completion, ModelId, ProviderError
from evals.report import grade, render, summarize
from evals.runner import run

CAREFUL = ModelId("careful")
SLOPPY = ModelId("sloppy")
BROKEN = ModelId("broken")
CASES = tuple(
    case for case in load_cases() if case.id in {"timeline-two-reports", "no-relevant-messages"}
)


@dataclass
class ScriptedProvider:
    async def complete(self, model: ModelId, prompt: Prompt) -> Completion:
        if model == BROKEN:
            raise ProviderError("HTTP 503")
        if model == SLOPPY:
            return Completion("It takes 9 days.", 0.2, 0.4, "off")
        if "Wayne Enterprises" in prompt.user:
            return Completion(ABSTENTION, 1.0, 2.0, "minimal")
        answer = "In October 2026, two members reported 9 days [2] and 12 days [3]."
        return Completion(answer, 1.0, 3.0, "minimal")


async def test_run_grades_every_model_on_every_case_and_ranks_them() -> None:
    result = await run(ScriptedProvider(), (SLOPPY, BROKEN, CAREFUL), CASES, repeats=2)

    summaries = summarize(grade(result, CASES))

    assert [summary.model for summary in summaries] == [CAREFUL, SLOPPY, BROKEN]
    careful, sloppy, broken = summaries
    assert (careful.attempts, careful.passed, careful.errors) == (4, 4, 0)
    assert (careful.median_first_token_seconds, careful.median_total_seconds) == (1.0, 2.5)
    assert (sloppy.passed, sloppy.median_total_seconds) == (0, 0.4)
    assert (careful.reasoning, sloppy.reasoning, broken.reasoning) == ("minimal", "off", "n/a")
    assert (broken.passed, broken.errors, broken.mean_score) == (0, 4, 0.0)
    assert broken.median_total_seconds is None


async def test_report_shows_ranking_and_escapes_model_answers() -> None:
    result = await run(ScriptedProvider(), (CAREFUL, BROKEN), CASES, repeats=1)
    tampered = result.model_copy(
        update={
            "attempts": (
                result.attempts[0].model_copy(update={"answer": "<script>alert(1)</script>"}),
                *result.attempts[1:],
            )
        }
    )

    page = render(tampered, CASES)

    assert page.index("careful") < page.index("broken")
    assert "HTTP 503" in page
    assert "<script>" not in page
