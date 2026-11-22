"""Output schema ``research.v1`` of the Research Agent (M3.1 spec §3.2).

The model output must be exactly one JSON object matching :class:`ResearchOutput`. Unknown keys, wrong types, values
over the limits, markup in free text, and ``source_ref`` labels outside the bundle are refused. Evidence quotes are
checked against the sources later, by the stage's deterministic post-processing, never here.
"""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

SCHEMA_ID = "research.v1"
MAX_SUMMARY = 4000
MAX_CLAIMS = 60
MAX_STATEMENT = 1000
MAX_RATIONALE = 1000
MAX_EVIDENCE = 5
MAX_QUOTE = 500
MAX_GAPS = 20
MAX_GAP = 300
_MARKUP = re.compile(r"<\s*/?\s*[A-Za-z!?][^>]*>")
_LABEL = re.compile(r"^S[1-9][0-9]{0,2}$")


def _plain(value: str) -> str:
    if _MARKUP.search(value):
        raise ValueError("markup is not allowed")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Evidence(_Strict):
    source_ref: str = Field(pattern=_LABEL.pattern)
    relation: Literal["supports", "contradicts", "context"]
    quote: str = Field(min_length=1, max_length=MAX_QUOTE)


class Claim(_Strict):
    statement: str = Field(min_length=1, max_length=MAX_STATEMENT)
    criticality: Literal["low", "medium", "high", "critical"]
    proposed_disposition: Literal["supported", "contradicted", "unresolved", "opinion"]
    rationale: str = Field(max_length=MAX_RATIONALE)
    evidence: list[Evidence] = Field(max_length=MAX_EVIDENCE)

    @field_validator("statement", "rationale")
    @classmethod
    def _plain_text(cls, value: str) -> str:
        return _plain(value)


class ResearchOutput(_Strict):
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY)
    claims: list[Claim] = Field(max_length=MAX_CLAIMS)
    gaps: list[str] = Field(max_length=MAX_GAPS)

    @field_validator("summary")
    @classmethod
    def _plain_summary(cls, value: str) -> str:
        return _plain(value)

    @field_validator("gaps")
    @classmethod
    def _gaps(cls, values: list[str]) -> list[str]:
        for value in values:
            if not 1 <= len(value) <= MAX_GAP:
                raise ValueError(f"each gap must be 1 to {MAX_GAP} characters")
            _plain(value)
        return values


class OutputInvalid(ValueError):
    """The model output does not match ``research.v1``. ``problems`` hold field locations and kinds, never values."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("the model output does not match research.v1")
        self.problems = problems


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _value in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def parse(text: str, labels: frozenset[str]) -> ResearchOutput:
    """Strictly parse the raw model text; every ``source_ref`` must be one of the bundle's ``labels``."""
    try:
        raw = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except ValueError:
        raise OutputInvalid(["output: not a single JSON object"]) from None
    if not isinstance(raw, dict):
        raise OutputInvalid(["output: not a JSON object"])
    try:
        output = ResearchOutput.model_validate(raw)
    except ValidationError as exc:
        raise OutputInvalid(sorted({".".join(str(part) for part in error["loc"]) + ": " + error["type"]
                                    for error in exc.errors()})) from None
    outside = sorted({f"claims.{index}.evidence.{position}.source_ref: not_in_bundle"
                      for index, claim in enumerate(output.claims)
                      for position, item in enumerate(claim.evidence) if item.source_ref not in labels})
    if outside:
        raise OutputInvalid(outside)
    return output
