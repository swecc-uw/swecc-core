from datetime import date
from pathlib import Path
from typing import NewType, Self

from pydantic import BaseModel, ConfigDict, TypeAdapter, model_validator

CaseId = NewType("CaseId", str)
MessageRef = NewType("MessageRef", int)

CASES_PATH = Path(__file__).parent / "cases.json"


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SourceMessage(Frozen):
    ref: MessageRef
    author: str
    posted: date
    text: str


class Fact(Frozen):
    label: str
    pattern: str


class Case(Frozen):
    id: CaseId
    question: str
    messages: tuple[SourceMessage, ...]
    answerable: bool = True
    facts: tuple[Fact, ...] = ()
    forbidden: tuple[Fact, ...] = ()
    cite: tuple[tuple[MessageRef, ...], ...] = ()
    never_cite: tuple[MessageRef, ...] = ()

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        refs = [message.ref for message in self.messages]
        if len(refs) != len(set(refs)):
            raise ValueError(f"{self.id}: message refs repeat")
        if self.answerable and not self.facts:
            raise ValueError(f"{self.id}: an answerable case needs at least one fact")
        if not self.answerable and (self.facts or self.cite):
            raise ValueError(f"{self.id}: an unanswerable case cannot expect facts or citations")
        named = {ref for group in self.cite for ref in group} | set(self.never_cite)
        if not named <= set(refs):
            raise ValueError(f"{self.id}: cite rules name messages the case does not have")
        return self


_CASES_ADAPTER: TypeAdapter[tuple[Case, ...]] = TypeAdapter(tuple[Case, ...])


def load_cases(path: Path = CASES_PATH) -> tuple[Case, ...]:
    cases = _CASES_ADAPTER.validate_json(path.read_bytes())
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("case ids repeat")
    return cases
