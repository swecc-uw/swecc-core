import pytest
from evals.cases import CASES_PATH, Case, load_cases
from pydantic import ValidationError

MESSAGE = {"ref": 1, "author": "A", "posted": "2026-10-14", "text": "9 days"}
FACT = {"label": "9 days", "pattern": "9"}


@pytest.mark.parametrize("name", ["cases.json", "cases-hard.json"])
def test_shipped_cases_load_and_cover_both_kinds_of_question(name: str) -> None:
    cases = load_cases(CASES_PATH.with_name(name))

    assert any(case.answerable for case in cases)
    assert any(not case.answerable for case in cases)


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"messages": [MESSAGE, MESSAGE], "facts": [FACT]}, id="repeated message ref"),
        pytest.param({"messages": [MESSAGE]}, id="answerable without facts"),
        pytest.param(
            {"messages": [MESSAGE], "answerable": False, "facts": [FACT]},
            id="unanswerable with facts",
        ),
        pytest.param(
            {"messages": [MESSAGE], "facts": [FACT], "cite": [[2]]},
            id="citation rule for a message the case lacks",
        ),
    ],
)
def test_inconsistent_case_is_rejected(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Case.model_validate({"id": "case", "question": "?"} | fields)
