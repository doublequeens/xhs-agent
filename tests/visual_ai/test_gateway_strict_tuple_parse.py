"""Regression tests: gateway JSON parsing must accept strict tuple contracts.

LLM providers can only return JSON.  A JSON array parses to a Python ``list``,
and the frozen v4 draft contracts (``strict=True`` with ``tuple[...]`` fields)
must therefore validate through the JSON seam, not the python-dict seam.
These tests reproduce the production ``SCHEMA_INVALID (worker)`` interruption
first observed while resuming run 21 at ``semantic_modeling``.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from typing_extensions import Literal

from src.visual_ai.gateway import _strict_parse
from src.schemas.v4.semantic import SemanticModelingDraftV4


class _StrictTupleDraft(BaseModel):
    """Minimal stand-in mirroring the frozen v4 draft contract shape."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    items: tuple[StrictStr, ...] = ()
    count: StrictInt = 0
    role: Literal["a", "b"] = "a"


def _valid_semantic_json() -> str:
    return json.dumps(
        {
            "fragments": [
                {
                    "fragment_id": "frag-0",
                    "source_atom_id": "atom-0",
                    "start": 0,
                    "end": 3,
                    "semantic_role": "title",
                    "parent_fragment_id": None,
                    "sequence_index": 0,
                }
            ],
            "groups": [
                {
                    "group_id": "group-0",
                    "group_kind": "steps",
                    "fragment_ids": ["frag-0"],
                    "ordering": 0,
                }
            ],
        }
    )


def test_strict_parse_accepts_json_arrays_for_tuple_fields() -> None:
    parsed = _strict_parse(_valid_semantic_json(), SemanticModelingDraftV4)
    assert isinstance(parsed, SemanticModelingDraftV4)
    assert isinstance(parsed.fragments, tuple)
    assert isinstance(parsed.groups, tuple)
    assert parsed.groups[0].fragment_ids == ("frag-0",)


def test_strict_parse_accepts_fenced_json_for_strict_tuple_contract() -> None:
    fenced = "```json\n" + _valid_semantic_json() + "\n```"
    parsed = _strict_parse(fenced, SemanticModelingDraftV4)
    assert isinstance(parsed, SemanticModelingDraftV4)


def test_strict_parse_preserves_scalar_strictness_for_strict_contract() -> None:
    payload = {
        "fragments": [
            {
                "fragment_id": "frag-0",
                "source_atom_id": "atom-0",
                "start": "0",
                "end": "3",
                "semantic_role": "title",
                "sequence_index": 0,
            }
        ],
        "groups": [],
    }
    result = _strict_parse(json.dumps(payload), SemanticModelingDraftV4)
    assert getattr(result, "status", None) == "SCHEMA_INVALID"


def test_strict_parse_rejects_extra_fields_for_strict_contract() -> None:
    payload = json.loads(_valid_semantic_json())
    payload["exact_text"] = "provider must not return visible text"
    result = _strict_parse(json.dumps(payload), SemanticModelingDraftV4)
    assert getattr(result, "status", None) == "SCHEMA_INVALID"


def test_strict_parse_repairs_trailing_comma_json() -> None:
    """Run 27: the provider returns large fenced JSON whose objects carry
    trailing commas; stdlib ``json.loads`` rejects them and every attempt
    aborted as INVALID_JSON.  The v3 adapter already repairs this dialect
    with ``json_repair`` — the v4 seam must do the same."""
    raw = '```json\n{"fragments": [{"fragment_id": "f0", "source_atom_id": "a0", "start": 0, "end": 3, "semantic_role": "title", "sequence_index": 0,},], "groups": [],}\n```'
    parsed = _strict_parse(raw, SemanticModelingDraftV4)
    assert isinstance(parsed, SemanticModelingDraftV4)
    assert parsed.fragments[0].fragment_id == "f0"


def test_strict_parse_repairs_unbalanced_braces_minimally() -> None:
    raw = '{"items": ["a",'
    parsed = _strict_parse(raw, _StrictTupleDraft)
    assert parsed.items == ("a",)


def test_strict_parse_rejects_duplicate_keys_as_invalid_json() -> None:
    raw = '{"items": ["a"], "items": ["b"], "count": 1}'
    result = _strict_parse(raw, _StrictTupleDraft)
    assert getattr(result, "status", None) == "INVALID_JSON"


def test_strict_parse_rejects_non_standard_constants_as_invalid_json() -> None:
    raw = '{"items": ["a"], "count": NaN}'
    result = _strict_parse(raw, _StrictTupleDraft)
    assert getattr(result, "status", None) == "INVALID_JSON"


def test_strict_parse_rejects_malformed_json() -> None:
    # Truncated delimiters are now repairable; structureless text is not.
    result = _strict_parse("this is not json at all", _StrictTupleDraft)
    assert getattr(result, "status", None) == "INVALID_JSON"
    empty = _strict_parse("   ", _StrictTupleDraft)
    assert getattr(empty, "status", None) == "INVALID_JSON"
    assert getattr(empty, "issue_code", None) == "empty_response"
