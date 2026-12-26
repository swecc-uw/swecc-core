import re
from dataclasses import dataclass
from enum import StrEnum

from evals.cases import Case, MessageRef
from evals.prompt import ABSTENTION

CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
ATTRIBUTION = re.compile(
    r"\b(members?|authors?|report(s|ed)?|said|says|mentioned|according to)\b", re.IGNORECASE
)


class Check(StrEnum):
    FACTS = "facts"
    CITATIONS = "citations"
    ATTRIBUTION = "attribution"
    FORBIDDEN = "forbidden"
    ABSTENTION = "abstention"


@dataclass(frozen=True)
class CheckResult:
    check: Check
    passed: bool
    detail: str


@dataclass(frozen=True)
class Score:
    results: tuple[CheckResult, ...]

    @property
    def passed(self) -> bool:
        return all(result.passed for result in self.results)

    @property
    def fraction(self) -> float:
        return sum(result.passed for result in self.results) / len(self.results)


def score(case: Case, answer: str) -> Score:
    abstained = ABSTENTION.lower() in answer.lower() and not CITATION.search(answer)
    results = [_abstention(case, abstained), _forbidden(case, answer)]
    if case.answerable:
        results += [_facts(case, answer), _citations(case, answer), _attribution(answer)]
    return Score(tuple(results))


def _abstention(case: Case, abstained: bool) -> CheckResult:
    if case.answerable:
        return CheckResult(Check.ABSTENTION, not abstained, "declined an answerable question")
    return CheckResult(Check.ABSTENTION, abstained, "answered without supporting messages")


def _forbidden(case: Case, answer: str) -> CheckResult:
    leaked = [item.label for item in case.forbidden if _found(item.pattern, answer)]
    return CheckResult(Check.FORBIDDEN, not leaked, f"contains: {', '.join(leaked)}")


def _facts(case: Case, answer: str) -> CheckResult:
    missing = [fact.label for fact in case.facts if not _found(fact.pattern, answer)]
    return CheckResult(Check.FACTS, not missing, f"missing: {', '.join(missing)}")


def _citations(case: Case, answer: str) -> CheckResult:
    cited = {MessageRef(int(ref)) for group in CITATION.findall(answer) for ref in group.split(",")}
    known = {message.ref for message in case.messages}
    if not cited:
        return CheckResult(Check.CITATIONS, False, "cites nothing")
    problems = [
        f"{label}: {sorted(refs)}"
        for label, refs in (
            ("cites unknown messages", cited - known),
            ("cites unrelated messages", cited & set(case.never_cite)),
        )
        if refs
    ] + [f"cites none of {list(group)}" for group in case.cite if not cited & set(group)]
    return CheckResult(Check.CITATIONS, not problems, "; ".join(problems))


def _attribution(answer: str) -> CheckResult:
    return CheckResult(
        Check.ATTRIBUTION, bool(ATTRIBUTION.search(answer)), "states claims without attribution"
    )


def _found(pattern: str, answer: str) -> bool:
    return re.search(pattern, answer, re.IGNORECASE) is not None
