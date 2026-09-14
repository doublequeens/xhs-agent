"""Shared revision-feedback summary for gateway repair re-entries.

A first pass has no revision history and must stay fingerprint-identical to
keep the gateway's resume/reuse semantics.  A repair re-entry carries the
failed checks so the provider gets actionable guidance and the gateway issues
a genuinely different request instead of reusing the rejected draft
(observed on runs 23/25/27).

Checkpoint-rebuilt events arrive as raw mappings (model_construct with
nested dicts), so every field is read leniently and only sanitized short
strings cross the payload boundary.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def revision_feedback(history: Any) -> dict[str, Any] | None:
    if not history:
        return None
    failed_checks: list[dict[str, Any]] = []
    for event in history:
        codes = tuple(
            item.get("failure_code") if isinstance(item, Mapping) else getattr(item, "failure_code", None)
            for item in _event_field(event, "fingerprints")
        )
        codes = tuple(code for code in codes if isinstance(code, str))
        pages = tuple(
            page for page in _event_field(event, "affected_pages") if isinstance(page, str)
        )
        layer = _event_field_single(event, "target_layer")
        if not codes:
            continue
        failed_checks.append(
            {
                "target_layer": layer if isinstance(layer, str) else "",
                "failure_codes": codes,
                "affected_pages": pages,
            }
        )
    if not failed_checks:
        return None
    return {"prior_revisions": len(tuple(history)), "failed_checks": tuple(failed_checks)}


def _event_field(event: Any, field_name: str) -> tuple[Any, ...]:
    if isinstance(event, Mapping):
        value = event.get(field_name, ())
    else:
        value = getattr(event, field_name, ())
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return ()


def _event_field_single(event: Any, field_name: str) -> Any:
    if isinstance(event, Mapping):
        return event.get(field_name)
    return getattr(event, field_name, None)


__all__ = ["revision_feedback"]
