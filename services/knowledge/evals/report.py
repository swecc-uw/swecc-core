from dataclasses import dataclass
from html import escape
from statistics import mean, median

from evals.cases import Case, CaseId
from evals.provider import ModelId
from evals.runner import Attempt, Run
from evals.scoring import Check, Score, score


@dataclass(frozen=True)
class Graded:
    attempt: Attempt
    score: Score | None

    @property
    def passed(self) -> bool:
        return self.score is not None and self.score.passed


@dataclass(frozen=True)
class ModelSummary:
    model: ModelId
    attempts: int
    passed: int
    errors: int
    mean_score: float
    median_first_token_seconds: float | None
    median_total_seconds: float | None
    reasoning: str
    failures_by_check: dict[Check, int]

    @property
    def pass_rate(self) -> float:
        return self.passed / self.attempts


def grade(run: Run, cases: tuple[Case, ...]) -> tuple[Graded, ...]:
    by_id = {case.id: case for case in cases}
    return tuple(
        Graded(
            attempt,
            None if attempt.answer is None else score(by_id[attempt.case_id], attempt.answer),
        )
        for attempt in run.attempts
    )


def summarize(graded: tuple[Graded, ...]) -> tuple[ModelSummary, ...]:
    models = list(dict.fromkeys(item.attempt.model for item in graded))
    summaries = [_summarize_model(model, graded) for model in models]
    return tuple(
        sorted(
            summaries,
            key=lambda summary: (
                -summary.pass_rate,
                -summary.mean_score,
                summary.median_total_seconds or float("inf"),
            ),
        )
    )


def _summarize_model(model: ModelId, graded: tuple[Graded, ...]) -> ModelSummary:
    own = [item for item in graded if item.attempt.model == model]
    scored = [item.score for item in own if item.score is not None]
    first_tokens = [
        item.attempt.first_token_seconds
        for item in own
        if item.attempt.first_token_seconds is not None
    ]
    totals = [item.attempt.total_seconds for item in own if item.attempt.total_seconds is not None]
    return ModelSummary(
        model=model,
        attempts=len(own),
        passed=sum(item.passed for item in own),
        errors=sum(item.attempt.error is not None for item in own),
        mean_score=mean([item.fraction for item in scored] + [0.0] * (len(own) - len(scored))),
        median_first_token_seconds=median(first_tokens) if first_tokens else None,
        median_total_seconds=median(totals) if totals else None,
        reasoning=", ".join(
            sorted({item.attempt.reasoning for item in own if item.attempt.reasoning is not None})
        )
        or "n/a",
        failures_by_check={
            check: sum(
                not result.passed
                for item in scored
                for result in item.results
                if result.check is check
            )
            for check in Check
        },
    )


def render(run: Run, cases: tuple[Case, ...]) -> str:
    graded = grade(run, cases)
    summaries = summarize(graded)
    return _PAGE.format(
        started=escape(run.started_at.strftime("%Y-%m-%d %H:%M UTC")),
        cases=len(cases),
        repeats=run.repeats,
        summary_rows="".join(_summary_row(rank, s) for rank, s in enumerate(summaries, 1)),
        check_head="".join(f"<th>{escape(check.value)}</th>" for check in Check),
        check_rows="".join(_check_row(summary) for summary in summaries),
        case_head="".join(f"<th>{escape(summary.model)}</th>" for summary in summaries),
        case_rows="".join(_case_row(case.id, summaries, graded) for case in cases),
        answers="".join(_answer(item) for item in graded),
    )


def _seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f} s"


def _summary_row(rank: int, summary: ModelSummary) -> str:
    return (
        f"<tr><td>{rank}</td><td class='model'>{escape(summary.model)}</td>"
        f"<td>{summary.passed} / {summary.attempts}</td>"
        f"<td>{summary.pass_rate:.0%}</td><td>{summary.mean_score:.0%}</td>"
        f"<td>{_seconds(summary.median_first_token_seconds)}</td>"
        f"<td>{_seconds(summary.median_total_seconds)}</td>"
        f"<td>{escape(summary.reasoning)}</td><td>{summary.errors}</td></tr>"
    )


def _check_row(summary: ModelSummary) -> str:
    cells = "".join(
        f"<td class='{'bad' if count else 'good'}'>{count}</td>"
        for count in summary.failures_by_check.values()
    )
    return f"<tr><td class='model'>{escape(summary.model)}</td>{cells}</tr>"


def _case_row(
    case_id: CaseId, summaries: tuple[ModelSummary, ...], graded: tuple[Graded, ...]
) -> str:
    cells = []
    for summary in summaries:
        own = [
            item
            for item in graded
            if item.attempt.model == summary.model and item.attempt.case_id == case_id
        ]
        passed = sum(item.passed for item in own)
        state = "good" if passed == len(own) else "bad" if passed == 0 else "mixed"
        cells.append(f"<td class='{state}'>{passed} / {len(own)}</td>")
    return f"<tr><td class='model'>{escape(case_id)}</td>{''.join(cells)}</tr>"


def _answer(item: Graded) -> str:
    attempt = item.attempt
    if item.score is None:
        verdict = f"<span class='bad'>error</span> {escape(attempt.error or '')}"
        body = ""
    else:
        failed = [result for result in item.score.results if not result.passed]
        notes = "; ".join(f"{result.check.value}: {result.detail}" for result in failed)
        verdict = (
            "<span class='good'>pass</span>"
            if item.score.passed
            else f"<span class='bad'>fail</span> {escape(notes)}"
        )
        body = f"<pre>{escape(attempt.answer or '')}</pre>"
    return (
        f"<details><summary><b>{escape(attempt.model)}</b> · {escape(attempt.case_id)} · "
        f"run {attempt.repeat} · {_seconds(attempt.total_seconds)} · {verdict}</summary>"
        f"{body}</details>"
    )


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Knowledge answer evals</title>
<style>
body {{ font: 15px/1.5 system-ui, sans-serif; color: #1d1a26; background: #f7f6fa;
  max-width: 1040px; margin: 32px auto; padding: 0 20px; }}
h1 {{ font-size: 26px; margin: 0 0 4px; }} h2 {{ font-size: 18px; margin: 32px 0 8px; }}
p.meta {{ color: #5f5a70; margin: 0; }}
table {{ border-collapse: collapse; width: 100%; background: #fff; }}
th, td {{ text-align: right; padding: 8px 12px; border: 1px solid #d9d5e3;
  font-variant-numeric: tabular-nums; }}
th {{ background: #ece7f6; font-size: 13px; }}
td.model, th:first-child {{ text-align: left; }}
td.model {{ font-family: ui-monospace, monospace; font-size: 13px; }}
.good {{ color: #14633a; }} .bad {{ color: #a3211c; font-weight: 600; }}
.mixed {{ color: #8a5a00; font-weight: 600; }}
details {{ background: #fff; border: 1px solid #d9d5e3; padding: 6px 12px; margin: 4px 0; }}
pre {{ white-space: pre-wrap; margin: 8px 0; font: 13px/1.5 ui-monospace, monospace; }}
</style></head><body>
<h1>Knowledge answer evals</h1>
<p class="meta">Run started {started} · {cases} cases · {repeats} runs per case per model</p>
<h2>Ranking</h2>
<table><thead><tr><th>#</th><th>Model</th><th>Passed</th><th>Pass rate</th>
<th>Mean score</th><th>Median first token</th><th>Median total</th>
<th>Reasoning</th><th>Errors</th></tr></thead>
<tbody>{summary_rows}</tbody></table>
<h2>Failed checks by model</h2>
<table><thead><tr><th>Model</th>{check_head}</tr></thead><tbody>{check_rows}</tbody></table>
<h2>Passes by case</h2>
<table><thead><tr><th>Case</th>{case_head}</tr></thead><tbody>{case_rows}</tbody></table>
<h2>Answers</h2>
{answers}
</body></html>
"""
