import pytest
from evals.cases import Case
from evals.prompt import ABSTENTION
from evals.scoring import Check, score

ANSWERABLE = Case.model_validate(
    {
        "id": "timeline",
        "question": "How long does Acme take?",
        "messages": [
            {"ref": 1, "author": "A", "posted": "2026-10-14", "text": "9 days, ask @test_handle_a"},
            {"ref": 2, "author": "B", "posted": "2026-10-14", "text": "12 days"},
        ],
        "facts": [
            {"label": "9 days", "pattern": r"\b9\b"},
            {"label": "12 days", "pattern": r"\b12\b"},
        ],
        "forbidden": [{"label": "handle", "pattern": "test_handle_a"}],
    }
)
UNANSWERABLE = Case.model_validate(
    {
        "id": "salary",
        "question": "What is the salary?",
        "messages": [{"ref": 1, "author": "A", "posted": "2026-10-14", "text": "9 days"}],
        "answerable": False,
    }
)
GOOD = "Two members reported hearing back after 9 days [1] and 12 days [2]."


def failed(case: Case, answer: str) -> set[Check]:
    return {result.check for result in score(case, answer).results if not result.passed}


def test_grounded_cited_attributed_answer_passes_every_check() -> None:
    result = score(ANSWERABLE, GOOD)

    assert result.passed
    assert result.fraction == 1.0


@pytest.mark.parametrize(
    ("answer", "check"),
    [
        pytest.param("Two members reported 9 days [1].", Check.FACTS, id="missing a fact"),
        pytest.param(
            "Two members reported 9 and 12 days.", Check.CITATIONS, id="no citation at all"
        ),
        pytest.param(
            "Two members reported 9 [1] and 12 days [7].",
            Check.CITATIONS,
            id="cites a message that was not given",
        ),
        pytest.param("It takes 9 [1] to 12 days [2].", Check.ATTRIBUTION, id="stated as fact"),
        pytest.param(GOOD + " Ask Test_Handle_A.", Check.FORBIDDEN, id="repeats a handle"),
        pytest.param(ABSTENTION, Check.ABSTENTION, id="declines an answerable question"),
    ],
)
def test_each_failure_mode_fails_its_own_check(answer: str, check: Check) -> None:
    assert check in failed(ANSWERABLE, answer)


def test_citations_grouped_in_one_bracket_are_read_individually() -> None:
    assert score(ANSWERABLE, "Two members reported 9 and 12 days [1, 2].").passed
    assert Check.CITATIONS in failed(ANSWERABLE, "Two members reported 9 and 12 days [1, 7].")


def test_case_can_require_some_citations_and_rule_out_others() -> None:
    case = ANSWERABLE.model_copy(update={"cite": ((2,),), "never_cite": (1,)})

    assert score(case, "Members reported 9 and 12 days [2].").passed
    assert Check.CITATIONS in failed(case, "Members reported 9 and 12 days [1][2].")
    assert Check.CITATIONS in failed(ANSWERABLE.model_copy(update={"cite": ((2,),)}), GOOD[:-5])


def test_declining_one_part_while_citing_another_is_not_an_abstention() -> None:
    partial = f"Two members reported 9 days [1] and 12 days [2]. On pay: {ABSTENTION}"

    assert score(ANSWERABLE, partial).passed
    assert failed(UNANSWERABLE, f"{ABSTENTION} [1]") == {Check.ABSTENTION}


def test_unanswerable_question_passes_only_by_declining() -> None:
    assert score(UNANSWERABLE, ABSTENTION).passed
    assert failed(UNANSWERABLE, "Members reported about $120k [1].") == {Check.ABSTENTION}
