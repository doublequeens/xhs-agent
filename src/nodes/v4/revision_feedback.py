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
from types import MappingProxyType
from typing import Any


# Deterministic repair guidance keyed by failure code. The revision ledger
# carries only codes and page ids; without these hints the provider has to
# infer the repair from the base prompt alone and played content-volume
# whack-a-mole across three consecutive candidates on 2026-09-20 (each
# REPAGINATE fixed the flagged page by overloading a different one until the
# budget exhausted).
_REPAIR_HINTS_V4: Mapping[str, str] = MappingProxyType(
    {
        "PAGE_CONTENT_OVERSIZED": (
            "content volume exceeded a page's density budget: REDISTRIBUTE "
            "fragments across pages or RAISE page_count (the 5..18 range exists "
            "for exactly this); never push the overflow onto one already-loaded "
            "page. Per-page budgets: low <= 6 fragments / 200 visible characters, "
            "medium <= 9 / 320, high <= 14 / 480"
        ),
        "BEAT_TASK_KIND_MISMATCH": (
            "a beat's task_kind must accept EVERY fragment assigned to it: each "
            "fragment's semantic_role must appear under that task_kind in the "
            "supplied task_kind_compatible_roles table. Move incompatible "
            "fragments to a beat whose task_kind accepts them (e.g. warning "
            "belongs to diagnosis, step belongs to step) or retype the beat"
        ),
        "BEAT_FRAGMENT_BINDING_MISMATCH": (
            "each page's fragment_refs must exactly equal its bound narrative "
            "beat's fragment_refs — same set, no additions, no omissions; "
            "assign fragments at the beat level first, then mirror them into "
            "the page brief"
        ),
    }
)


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
        failures = []
        for fingerprint in _event_field(event, "fingerprints"):
            node = _event_field_single(fingerprint, "node")
            page_id = _event_field_single(fingerprint, "page_id")
            code = _event_field_single(fingerprint, "failure_code")
            region = _event_field_single(fingerprint, "geometry_region")
            fragments = _event_field(fingerprint, "affected_fragment_ids")
            if all(isinstance(value, str) for value in (node, page_id, code)):
                failures.append({
                    "node": node, "page_id": page_id, "failure_code": code,
                    "affected_fragment_ids": tuple(value for value in fragments if isinstance(value, str)),
                    "geometry_region": region if isinstance(region, str) else None,
                })
        operation = _event_field_single(event, "operation")
        failed_checks.append(
            {
                "target_layer": layer if isinstance(layer, str) else "",
                "operation": operation if isinstance(operation, str) else "",
                "failures": tuple(failures),
                "failure_codes": codes,
                "affected_pages": pages,
            }
        )
    if not failed_checks:
        return None
    all_codes = sorted(
        {
            code
            for check in failed_checks
            for code in check["failure_codes"]
            if code in _REPAIR_HINTS_V4
        }
    )
    repair_hints = tuple(_REPAIR_HINTS_V4[code] for code in all_codes)
    return {
        "prior_revisions": len(tuple(history)),
        "failed_checks": tuple(failed_checks),
        "repair_hints": repair_hints,
    }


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
