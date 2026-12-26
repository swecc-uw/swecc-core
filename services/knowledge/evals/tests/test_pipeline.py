import asyncio

import httpx
from evals.cases import load_cases
from evals.pipeline import (
    FIRST_CHANNEL,
    ModelUnderTest,
    as_case_answer,
    run_pipeline,
    seed,
    stand_in_ai,
)
from evals.prompt import ABSTENTION, Prompt
from evals.provider import Completion, ModelId, ProviderError
from evals.report import grade, summarize

CASES = tuple(
    case for case in load_cases() if case.id in {"timeline-two-reports", "no-relevant-messages"}
)
TIMELINE, UNANSWERABLE = CASES
MODEL = ModelId("careful")


def test_seed_gives_each_case_a_channel_and_keeps_messages_in_order() -> None:
    seeded = seed(CASES)

    assert seeded.channels == {TIMELINE.id: FIRST_CHANNEL, UNANSWERABLE.id: FIRST_CHANNEL + 1}
    first, second, third = seeded.rows[:3]
    assert (first.message_id, first.channel_id, first.content) == (
        1000,
        FIRST_CHANNEL,
        TIMELINE.messages[0].text,
    )
    assert first.created_at.isoformat() == "2026-10-14T12:00:00+00:00"
    assert (second.created_at - first.created_at).total_seconds() == 60
    assert len({first.author_id, second.author_id, third.author_id}) == 3
    assert [seeded.refs[row.message_id] for row in seeded.rows[:3]] == [1, 2, 3]
    assert len({row.message_id for row in seeded.rows}) == len(seeded.rows)


def test_citations_are_mapped_back_to_the_cases_own_numbers() -> None:
    seeded = seed(CASES)
    response = {
        "status": "answered",
        "answer": "Two members reported 9 days [1] and 12 days [2, 3].",
        "sources": [
            {"number": 1, "message_id": 1001, "channel_id": FIRST_CHANNEL},
            {"number": 2, "message_id": 1002, "channel_id": FIRST_CHANNEL},
            # A message of the other case: not one of this case's numbers.
            {"number": 3, "message_id": 2000, "channel_id": FIRST_CHANNEL + 1},
        ],
    }

    answer = as_case_answer(response, TIMELINE, seeded)

    assert answer == "Two members reported 9 days [2] and 12 days [3, 2000]."
    assert as_case_answer({"status": "nothing_found"}, TIMELINE, seeded) == ABSTENTION


class ScriptedService:
    """Answers like the knowledge service, without one."""

    def __init__(self, under_test: ModelUnderTest) -> None:
        self.under_test = under_test
        self.asked: list[tuple[int, str, list[int]]] = []

    async def ask(self, asker_id: int, question: str, channel_ids: list[int]) -> dict:
        self.asked.append((asker_id, question, channel_ids))
        if question == UNANSWERABLE.question:
            return {"status": "nothing_found"}
        if len(self.asked) == 1:
            raise ProviderError("the service answered 502")
        self.under_test.completion = Completion("unused", 0.25, 0.5, "minimal")
        return {
            "status": "answered",
            "answer": "In October 2026, two members reported 9 days [1] and 12 days [2].",
            "sources": [
                {"number": 1, "message_id": 1001, "channel_id": FIRST_CHANNEL},
                {"number": 2, "message_id": 1002, "channel_id": FIRST_CHANNEL},
            ],
        }


async def test_every_case_is_asked_as_a_new_member_and_graded() -> None:
    under_test = ModelUnderTest()
    service = ScriptedService(under_test)

    result = await run_pipeline(service, under_test, (MODEL,), CASES, repeats=2, pooled=False)

    assert [asker for asker, _, _ in service.asked] == [1, 2, 3, 4]
    assert service.asked[0][1:] == (TIMELINE.question, [FIRST_CHANNEL])
    assert service.asked[1][1:] == (UNANSWERABLE.question, [FIRST_CHANNEL + 1])
    failed, declined, answered, _ = result.attempts
    assert (failed.answer, failed.error) == (None, "the service answered 502")
    assert (declined.answer, declined.first_token_seconds) == (ABSTENTION, None)
    assert (answered.first_token_seconds, answered.reasoning) == (0.25, "minimal")
    (summary,) = summarize(grade(result, CASES))
    assert (summary.attempts, summary.passed, summary.errors) == (4, 3, 1)


async def test_pooled_searches_every_cases_channel() -> None:
    under_test = ModelUnderTest()
    service = ScriptedService(under_test)

    await run_pipeline(service, under_test, (MODEL,), CASES, repeats=1, pooled=True)

    assert service.asked[0][2] == [FIRST_CHANNEL, FIRST_CHANNEL + 1]


class EchoProvider:
    async def complete(self, model: ModelId, prompt: Prompt) -> Completion:
        if prompt.user == "fail":
            raise ProviderError("HTTP 503")
        return Completion(f"{model}|{prompt.system}|{prompt.user}", 0.1, 0.2, "off")


async def test_stand_in_ai_forwards_the_services_prompt_to_the_model_under_test() -> None:
    under_test = ModelUnderTest()
    under_test.model = MODEL
    with stand_in_ai(EchoProvider(), under_test, asyncio.get_running_loop()) as url:
        async with httpx.AsyncClient() as client:
            body = {"system": "the rules", "prompt": "the messages"}
            answered = await client.post(f"{url}/knowledge/answer", json=body)
            failed = await client.post(
                f"{url}/knowledge/answer", json={"system": "the rules", "prompt": "fail"}
            )

    assert answered.json() == {"answer": "careful|the rules|the messages"}
    assert under_test.completion is not None and under_test.completion.total_seconds == 0.2
    assert failed.status_code == 502
