"""Deterministic Q1 hard gate for v4 carousel authoring."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Approximate per-page content budgets by density level. Calibrated from the
# run-40 whitespace overflow (11 fragments / 248 characters / low density →
# 0.254 whitespace vs 0.480 minimum) with headroom for legitimate layouts.
_PAGE_FRAGMENT_BUDGETS = {"low": 6, "medium": 9, "high": 14}
_PAGE_CHARACTER_BUDGETS = {"low": 200, "medium": 320, "high": 480}

# The character budget approximates RENDERED volume. Table grids render far
# denser than the same characters as paragraphs (runs 2026-09-20: five
# candidates died on whole-table pages the compiler could actually place),
# so table-role characters count at a discount. True geometry overflow is
# still caught deterministically by the layout compiler at Q2.
TABLE_CHARACTER_WEIGHT_V4 = 0.5
_TABLE_ROLES = frozenset(
    {"table_header", "table_row", "table_cell", "comparison_label", "comparison_value"}
)


def effective_fragment_chars_v4(fragment: Any) -> int:
    """Characters of one fragment weighted by its rendered density class."""
    role = getattr(fragment, "semantic_role", None)
    weight = TABLE_CHARACTER_WEIGHT_V4 if role in _TABLE_ROLES else 1.0
    return int(len(getattr(fragment, "exact_text", "")) * weight)

from src.schemas.content_lock import ContentLock
from src.schemas.v4.content import ContentAtomSetV4, canonical_sha256_v4
from src.schemas.v4.direction import (
    AuthoringIssueV4,
    AuthoringQAResultV4,
    ASSET_PURPOSES_V4,
    ASSET_ROLES_V4,
    TASK_KIND_FRAGMENT_ROLES_V4,
    CarouselNarrativeV4,
    AssetDirectiveCandidateV4,
    PageBriefCandidateV4,
    PageBriefSetCandidateV4,
    PageBriefSetV4,
    PageBriefV4,
    VisualDirectionPlanV4,
    contains_forbidden_visible_copy,
)
from src.visual_design.v4.tokens import DENSITY_LEVEL_VALUES_V4, get_family_tokens
from src.schemas.v4.semantic import (
    SemanticContentModelV4,
    SemanticFragmentV4,
    SemanticGroupV4,
)


_ZERO_SHA256 = "0" * 64


@dataclass(frozen=True)
class AuthoringCandidatePreflightV4:
    """Internal candidate gate; never serialized as durable Q1 state."""

    candidate_sha256: str
    issues: tuple[AuthoringIssueV4, ...]

    def __post_init__(self) -> None:
        if (
            len(self.candidate_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.candidate_sha256)
            or self.candidate_sha256 == _ZERO_SHA256
        ):
            raise ValueError("candidate_sha256 must be a non-zero lowercase sha256")

    @property
    def passed(self) -> bool:
        return not self.issues


def _safe_hash(value: Any) -> str:
    if isinstance(value, str) and len(value) == 64 and all(
        character in "0123456789abcdef" for character in value
    ):
        return value
    return _ZERO_SHA256


def _optional_hash(value: Any) -> str | None:
    return _safe_hash(value) if value is not None else None


def _payload(value: Any) -> Mapping[str, Any] | None:
    try:
        candidate = (
            value.model_dump(mode="python", warnings="none")
            if hasattr(value, "model_dump")
            else value
        )
        return candidate if isinstance(candidate, Mapping) else None
    except Exception:
        return None


def _issue(
    code: str,
    *,
    location: str,
    message: str,
    page_id: str | None = None,
    fragment_id: str | None = None,
    directive_id: str | None = None,
) -> AuthoringIssueV4:
    return AuthoringIssueV4(
        code=code,  # type: ignore[arg-type]
        location=location,
        message=message,
        evidence="deterministic authoring contract check",
        page_id=page_id,
        fragment_id=fragment_id,
        directive_id=directive_id,
    )


def _candidate_page(raw: Any) -> PageBriefCandidateV4 | None:
    page_payload = _payload(raw)
    if page_payload is None:
        return None
    page_payload = dict(page_payload)
    page_payload.pop("canonical_sha256", None)
    directives: list[AssetDirectiveCandidateV4] = []
    for directive_raw in page_payload.get("asset_directives", ()):
        directive_payload = _payload(directive_raw)
        if directive_payload is None:
            return None
        directive_payload = dict(directive_payload)
        # Minimum resolution is injected only while converting a passing
        # candidate to the durable contract; it is not provider semantics.
        for key in ("canonical_sha256", "min_width", "min_height", "resolution", "source"):
            directive_payload.pop(key, None)
        try:
            directives.append(AssetDirectiveCandidateV4.model_validate(directive_payload))
        except Exception:
            return None
    page_payload["asset_directives"] = tuple(directives)
    try:
        return PageBriefCandidateV4.model_validate(page_payload)
    except Exception:
        return None


def _coerce_page_brief_set(
    value: Any,
) -> tuple[PageBriefSetV4 | PageBriefSetCandidateV4 | None, bool, bool]:
    """Revalidate durable data or parse an explicit relaxed candidate DTO.

    The third return value records that the caller supplied a durable model
    instance which failed revalidation.  It lets Q1 report hash drift without
    manufacturing a durable object through ``model_construct``.
    """

    supplied_durable = isinstance(value, PageBriefSetV4)
    if isinstance(value, PageBriefSetCandidateV4):
        return value, True, False
    raw = _payload(value)
    if raw is None:
        return None, False, supplied_durable
    try:
        return PageBriefSetV4.model_validate(raw), True, supplied_durable
    except Exception:
        candidate_payload = dict(raw)
        original_hash = candidate_payload.pop("canonical_sha256", None)
        page_candidates: list[PageBriefCandidateV4] = []
        for page_raw in candidate_payload.get("pages", ()):
            page = _candidate_page(page_raw)
            if page is None:
                return None, False, supplied_durable
            page_candidates.append(page)
        candidate_payload["pages"] = tuple(page_candidates)
        try:
            candidate = PageBriefSetCandidateV4.model_validate(candidate_payload)
        except Exception:
            return None, False, supplied_durable
        # A mapping without a durable digest is a preflight candidate.  A
        # digest supplied by a model_copy-ed durable object remains a drift.
        candidate_ok = original_hash is None and not supplied_durable
        return candidate, candidate_ok, supplied_durable


def _coerce_semantic_model(value: Any) -> tuple[SemanticContentModelV4 | None, bool]:
    raw = _payload(value)
    if raw is None:
        return None, False
    try:
        checked = SemanticContentModelV4.model_validate(raw)
        return checked, True
    except Exception:
        try:
            fragments = tuple(
                SemanticFragmentV4.model_validate(
                    item.model_dump(mode="python")
                    if isinstance(item, SemanticFragmentV4)
                    else item
                )
                for item in raw["fragments"]
            )
            groups = tuple(
                SemanticGroupV4.model_validate(
                    item.model_dump(mode="python")
                    if isinstance(item, SemanticGroupV4)
                    else item
                )
                for item in raw.get("groups", ())
            )
            repaired = {
                "content_atom_set_sha256": raw["content_atom_set_sha256"],
                "fragments": fragments,
                "groups": groups,
            }
            expected = canonical_sha256_v4(repaired)
            original = raw.get("canonical_sha256")
            checked = SemanticContentModelV4(
                **repaired,
                canonical_sha256=expected,
            )
            return checked, original == expected
        except Exception:
            return None, False


def _coerce_narrative(value: Any) -> tuple[CarouselNarrativeV4 | None, bool]:
    raw = _payload(value)
    if raw is None:
        return None, False
    try:
        checked = CarouselNarrativeV4.model_validate(raw)
        return checked, True
    except Exception:
        if isinstance(value, CarouselNarrativeV4):
            # A persisted model_copy can be inspected for deterministic drift
            # evidence, but it is never rebuilt into a trusted durable model.
            return value, False
        return None, False


def _coerce_plan(value: Any) -> tuple[VisualDirectionPlanV4 | None, bool]:
    raw = _payload(value)
    if raw is None:
        return None, False
    try:
        checked = VisualDirectionPlanV4.model_validate(raw)
        return checked, True
    except Exception:
        if isinstance(value, VisualDirectionPlanV4):
            return value, False
        return None, False


def _coerce_lock(value: Any) -> tuple[ContentLock | None, bool]:
    raw = _payload(value)
    if raw is None:
        return None, False
    try:
        checked = ContentLock.model_validate(raw)
        expected = canonical_sha256_v4(
            checked.model_dump(mode="json", exclude={"canonical_sha256"})
        )
        return checked, checked.canonical_sha256 == expected
    except Exception:
        return None, False


def _coerce_atom_set(value: Any) -> tuple[ContentAtomSetV4 | None, bool]:
    raw = _payload(value)
    if raw is None:
        return None, False
    try:
        checked = ContentAtomSetV4.model_validate(raw)
        return checked, True
    except Exception:
        try:
            atoms = tuple(
                item.model_dump(mode="python") if hasattr(item, "model_dump") else item
                for item in raw["atoms"]
            )
            repaired = {
                "projection_sha256": raw["projection_sha256"],
                "atoms": atoms,
            }
            expected = canonical_sha256_v4(repaired)
            original = raw.get("canonical_sha256")
            checked = ContentAtomSetV4(**repaired, canonical_sha256=expected)
            return checked, original == expected
        except Exception:
            return None, False


def _scan_forbidden(value: Any, *, location: str = "authoring") -> bool:
    if isinstance(value, str):
        return contains_forbidden_visible_copy(value)
    if isinstance(value, Mapping):
        return any(
            _scan_forbidden(item, location=f"{location}.{key}")
            for key, item in value.items()
            if key not in {"forbidden_patterns", "negative_constraints"}
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_scan_forbidden(item, location=location) for item in value)
    return False


def _append_unique(issues: list[AuthoringIssueV4], issue: AuthoringIssueV4) -> None:
    key = (issue.code, issue.location, issue.page_id, issue.fragment_id, issue.directive_id)
    if not any(
        (existing.code, existing.location, existing.page_id, existing.fragment_id, existing.directive_id)
        == key
        for existing in issues
    ):
        issues.append(issue)


def _result(
    issues: list[AuthoringIssueV4],
    *,
    semantic_model: SemanticContentModelV4 | None,
    narrative: CarouselNarrativeV4 | None,
    page_brief_set: PageBriefSetV4 | None,
    plan: VisualDirectionPlanV4 | None,
    content_lock: ContentLock | None,
    content_atom_set: ContentAtomSetV4 | None,
    candidate: PageBriefSetCandidateV4 | None = None,
) -> AuthoringQAResultV4 | AuthoringCandidatePreflightV4:
    if candidate is not None:
        return AuthoringCandidatePreflightV4(
            candidate_sha256=candidate.candidate_sha256,
            issues=tuple(issues),
        )

    # The two-argument public seam intentionally supports standalone Q1
    # diagnostics.  Without a narrative and durable plan there is no
    # hash-complete AuthoringQAResultV4 to publish, so expose the deterministic
    # page-set check as the same internal preflight state used by the node.
    if page_brief_set is not None and (narrative is None or plan is None):
        return AuthoringCandidatePreflightV4(
            candidate_sha256=page_brief_set.canonical_sha256,
            issues=tuple(issues),
        )

    payload = {
        "passed": not issues,
        "issues": tuple(issues),
        "content_atom_set_sha256": _optional_hash(
            getattr(content_atom_set, "canonical_sha256", None)
            or getattr(semantic_model, "content_atom_set_sha256", None)
        ),
        "content_lock_sha256": _optional_hash(getattr(content_lock, "canonical_sha256", None)),
        "semantic_content_model_sha256": _optional_hash(
            getattr(semantic_model, "canonical_sha256", None)
        ),
        "narrative_sha256": _optional_hash(getattr(narrative, "canonical_sha256", None)),
        "page_brief_set_sha256": _optional_hash(
            getattr(page_brief_set, "canonical_sha256", None)
        ),
        "visual_direction_plan_sha256": _optional_hash(
            getattr(plan, "canonical_sha256", None)
        ),
        "candidate_sha256": None,
    }
    return AuthoringQAResultV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(payload),
    )


def evaluate_authoring(
    page_brief_set: PageBriefSetV4 | Mapping[str, Any],
    semantic_model: SemanticContentModelV4 | Mapping[str, Any],
    narrative: CarouselNarrativeV4 | Mapping[str, Any] | None = None,
    visual_direction_plan: VisualDirectionPlanV4 | Mapping[str, Any] | None = None,
    *,
    content_lock: ContentLock | Mapping[str, Any] | None = None,
    content_atom_set: ContentAtomSetV4 | Mapping[str, Any] | None = None,
) -> AuthoringQAResultV4 | AuthoringCandidatePreflightV4:
    """Evaluate authoring semantics without model/provider side effects.

    The first two positional parameters intentionally form the small public
    API used by unit tests.  Full workflow callers may pass the optional
    narrative, plan, lock and atom-set bindings for stronger cross-contract
    validation.
    """

    issues: list[AuthoringIssueV4] = []
    page_set, page_set_ok, page_set_was_durable = _coerce_page_brief_set(page_brief_set)
    candidate = page_set if isinstance(page_set, PageBriefSetCandidateV4) else None
    model, model_ok = _coerce_semantic_model(semantic_model)
    narrative_obj: CarouselNarrativeV4 | None = None
    narrative_ok = True
    if narrative is not None:
        narrative_obj, narrative_ok = _coerce_narrative(narrative)
    plan, plan_ok = (None, True)
    if visual_direction_plan is not None:
        plan, plan_ok = _coerce_plan(visual_direction_plan)
        if narrative is None and plan is not None:
            narrative_obj = plan.narrative
            narrative_ok = plan_ok
    lock, lock_ok = (None, True)
    if content_lock is not None:
        lock, lock_ok = _coerce_lock(content_lock)
    atom_set, atom_set_ok = (None, True)
    if content_atom_set is not None:
        atom_set, atom_set_ok = _coerce_atom_set(content_atom_set)

    if page_set is None:
        _append_unique(
            issues,
            _issue(
                "SCHEMA_INVALID",
                location="page_brief_set",
                message="page brief set could not be revalidated",
            ),
        )
    elif not page_set_ok and page_set_was_durable:
        _append_unique(
            issues,
            _issue(
                "HASH_BINDING_MISMATCH",
                location="page_brief_set.canonical_sha256",
                message="page brief set canonical hash does not match its payload",
            ),
        )
    if model is None:
        _append_unique(
            issues,
            _issue(
                "SCHEMA_INVALID",
                location="semantic_content_model",
                message="semantic content model could not be revalidated",
            ),
        )
    elif not model_ok:
        _append_unique(
            issues,
            _issue(
                "HASH_BINDING_MISMATCH",
                location="semantic_content_model.canonical_sha256",
                message="semantic model canonical hash does not match its payload",
            ),
        )
    if narrative is not None and (narrative_obj is None or not narrative_ok):
        _append_unique(
            issues,
            _issue(
                "HASH_BINDING_MISMATCH" if narrative_obj is not None else "SCHEMA_INVALID",
                location="narrative.canonical_sha256",
                message="narrative could not be revalidated without trusting provider data",
            ),
        )
    if visual_direction_plan is not None and (plan is None or not plan_ok):
        _append_unique(
            issues,
            _issue(
                "HASH_BINDING_MISMATCH" if plan is not None else "SCHEMA_INVALID",
                location="visual_direction_plan.canonical_sha256",
                message="visual direction plan could not be revalidated",
            ),
        )
    if content_lock is not None and (lock is None or not lock_ok):
        _append_unique(
            issues,
            _issue(
                "HASH_BINDING_MISMATCH",
                location="content_lock.canonical_sha256",
                message="content lock canonical hash does not match its payload",
            ),
        )
    if content_atom_set is not None and (atom_set is None or not atom_set_ok):
        _append_unique(
            issues,
            _issue(
                "HASH_BINDING_MISMATCH",
                location="content_atom_set.canonical_sha256",
                message="content atom set canonical hash does not match its payload",
            ),
        )

    if page_set is not None:
        pages = page_set.pages
        page_ids = [page.page_id for page in pages]
        page_id_counts = Counter(page_ids)
        for page_id in sorted(
            page_id for page_id, count in page_id_counts.items() if not page_id or count > 1
        ):
            _append_unique(
                issues,
                _issue(
                    "PAGE_ID_INVALID",
                    location="page_brief_set.pages.page_id",
                    message="page IDs must be non-empty and unique",
                    page_id=page_id or None,
                ),
            )
        if page_set.page_count < 5 or page_set.page_count > 18:
            _append_unique(
                issues,
                _issue(
                    "PAGE_COUNT_INVALID",
                    location="page_brief_set.page_count",
                    message="page count must be between five and eighteen",
                ),
            )
        if page_set.page_count != len(pages):
            _append_unique(
                issues,
                _issue(
                    "PAGE_COUNT_MISMATCH",
                    location="page_brief_set.page_count",
                    message="page count must equal the number of page briefs",
                ),
            )
        if [page.sequence for page in pages] != list(range(1, len(pages) + 1)):
            _append_unique(
                issues,
                _issue(
                    "PAGE_SEQUENCE_INVALID",
                    location="page_brief_set.pages.sequence",
                    message="page sequences must be unique, continuous, and one-based",
                ),
            )

        # Use a supplied narrative when available; a standalone Q1 call can
        # still validate rhythm from the page budgets themselves.
        expected_density = (
            tuple(page.density_budget for page in pages)
            if narrative_obj is None
            else narrative_obj.density_curve
        )
        actual_density = tuple(page.density_budget for page in pages)
        if narrative_obj is not None and actual_density != expected_density:
            _append_unique(
                issues,
                _issue(
                    "DENSITY_CURVE_MISMATCH",
                    location="page_brief_set.pages.density_budget",
                    message="page density budgets must match the narrative density curve",
                ),
            )
        run = 0
        for index, density in enumerate(actual_density):
            run = run + 1 if density == "high" else 0
            if run >= 3:
                _append_unique(
                    issues,
                    _issue(
                        "DENSITY_CURVE_UNBALANCED",
                        location=f"page_brief_set.pages[{index - 2}:{index + 1}]",
                        message="three consecutive high-density pages are not allowed",
                    ),
                )
                break

        fragments_by_id = (
            {fragment.fragment_id: fragment for fragment in model.fragments}
            if model is not None
            else {}
        )
        known_fragment_ids = set(fragments_by_id)
        owned_ids = [
            fragment_id
            for page in pages
            for fragment_id in page.fragment_refs
        ]
        counts = Counter(owned_ids)
        duplicated = sorted(fragment_id for fragment_id, count in counts.items() if count > 1)
        unknown = sorted(set(owned_ids) - known_fragment_ids)
        missing = sorted(known_fragment_ids - set(owned_ids))
        for fragment_id in duplicated:
            _append_unique(
                issues,
                _issue(
                    "FRAGMENT_OWNERSHIP_DUPLICATED",
                    location="page_brief_set.fragment_refs",
                    message="a semantic fragment is owned by more than one page",
                    fragment_id=fragment_id,
                ),
            )
        for fragment_id in missing:
            _append_unique(
                issues,
                _issue(
                    "FRAGMENT_OWNERSHIP_MISSING",
                    location="page_brief_set.fragment_refs",
                    message="a semantic fragment is not owned by any page",
                    fragment_id=fragment_id,
                ),
            )
        for fragment_id in unknown:
            _append_unique(
                issues,
                _issue(
                    "FRAGMENT_OWNERSHIP_UNKNOWN",
                    location="page_brief_set.fragment_refs",
                    message="a page references an unknown semantic fragment",
                    fragment_id=fragment_id,
                ),
            )

        if narrative_obj is not None:
            beat_ids = {beat.beat_id for beat in narrative_obj.beats}
            known_group_ids = (
                {group.group_id for group in model.groups}
                if model is not None
                else set()
            )
            for beat in sorted(narrative_obj.beats, key=lambda item: item.sequence):
                if not beat.fragment_refs:
                    _append_unique(
                        issues,
                        _issue(
                            "BEAT_FRAGMENT_MISSING",
                            location=f"narrative.beats[{beat.sequence}].fragment_refs",
                            message="every narrative beat must bind at least one semantic fragment",
                            fragment_id=beat.beat_id,
                        ),
                    )
                for fragment_id in beat.fragment_refs:
                    if fragment_id not in known_fragment_ids:
                        _append_unique(
                            issues,
                            _issue(
                                "BEAT_FRAGMENT_UNKNOWN",
                                location=f"narrative.beats[{beat.sequence}].fragment_refs",
                                message="narrative beat references an unknown semantic fragment",
                                fragment_id=fragment_id,
                            ),
                        )
                    elif model is not None and (
                        fragments_by_id[fragment_id].semantic_role
                        not in TASK_KIND_FRAGMENT_ROLES_V4[beat.task_kind]
                    ):
                        _append_unique(
                            issues,
                            _issue(
                                "BEAT_TASK_KIND_MISMATCH",
                                location=f"narrative.beats[{beat.sequence}].task_kind",
                                message="beat task kind is incompatible with its semantic fragment role",
                                fragment_id=fragment_id,
                            ),
                        )
                for group_id in beat.group_refs:
                    if group_id not in known_group_ids:
                        _append_unique(
                            issues,
                            _issue(
                                "BEAT_GROUP_UNKNOWN",
                                location=f"narrative.beats[{beat.sequence}].group_refs",
                                message="narrative beat references an unknown semantic group",
                                fragment_id=group_id,
                            ),
                        )
            beat_refs = [getattr(page, "beat_ref", "") for page in pages]
            beat_counts = Counter(beat_refs)
            for beat_id in sorted(
                beat_id for beat_id, count in beat_counts.items() if count > 1
            ):
                _append_unique(
                    issues,
                    _issue(
                        "BEAT_OWNERSHIP_DUPLICATED",
                        location="page_brief_set.beat_ref",
                        message="a narrative beat must be owned by exactly one page",
                        fragment_id=beat_id,
                    ),
                )
            for beat_id in sorted(beat_ids - set(beat_refs)):
                _append_unique(
                    issues,
                    _issue(
                        "BEAT_OWNERSHIP_MISSING",
                        location="page_brief_set.beat_ref",
                        message="a narrative beat is not owned by any page",
                        fragment_id=beat_id,
                    ),
                )
            for beat_id in sorted(set(beat_refs) - beat_ids):
                _append_unique(
                    issues,
                    _issue(
                        "BEAT_OWNERSHIP_UNKNOWN",
                        location="page_brief_set.beat_ref",
                        message="a page references an unknown narrative beat",
                        fragment_id=beat_id,
                    ),
                )
            beats_by_id = {beat.beat_id: beat for beat in narrative_obj.beats}
            for page in pages:
                beat = beats_by_id.get(getattr(page, "beat_ref", ""))
                if beat is not None and tuple(page.fragment_refs) != tuple(beat.fragment_refs):
                    _append_unique(
                        issues,
                        _issue(
                            "BEAT_FRAGMENT_BINDING_MISMATCH",
                            location=f"pages[{page.sequence}].fragment_refs",
                            message="page fragment ownership must exactly match its narrative beat",
                            page_id=page.page_id or None,
                            fragment_id=beat.beat_id,
                        ),
                    )

        # Family/page-count consistency is checked at every available layer.
        families = []
        if page_set.template_family is not None:
            families.append(("page_brief_set.template_family", page_set.template_family))
        if narrative_obj is not None:
            families.append(("narrative.template_family", narrative_obj.template_family))
            if narrative_obj.page_count != page_set.page_count:
                _append_unique(
                    issues,
                    _issue(
                        "PAGE_COUNT_MISMATCH",
                        location="narrative.page_count",
                        message="narrative and page brief set page counts differ",
                    ),
                )
        if plan is not None:
            families.append(("visual_direction_plan.template_family", plan.template_family))
            if plan.page_count != page_set.page_count:
                _append_unique(
                    issues,
                    _issue(
                        "PAGE_COUNT_MISMATCH",
                        location="visual_direction_plan.page_count",
                        message="plan and page brief set page counts differ",
                    ),
                )
        if families and any(value != families[0][1] for _, value in families[1:]):
            _append_unique(
                issues,
                _issue(
                    "FAMILY_MISMATCH",
                    location="authoring.template_family",
                    message="all authoring contracts must use one template family",
                ),
            )
        if families:
            # The prompt (rule 9) already exposes density_envelope_levels via
            # family_constraints; this is the deterministic hard-gate twin.
            # Run 2026-09-20T134447: green_catalog (0.45-0.85) + a 'low' page
            # slipped past Q1 and crashed composition planning unrecoverably
            # (family envelopes are grammar-independent, so no fallback
            # grammar could ever place the page).
            family = families[0][1]
            family_envelope = get_family_tokens(family).density_envelope
            allowed_levels = tuple(
                level
                for level, value in DENSITY_LEVEL_VALUES_V4.items()
                if family_envelope.low <= value <= family_envelope.high
            )
            if any(page.density_budget not in allowed_levels for page in pages):
                _append_unique(
                    issues,
                    _issue(
                        "FAMILY_DENSITY_OUT_OF_ENVELOPE",
                        location="page_brief_set.pages.density_budget",
                        message=(
                            "page density budgets must stay within family "
                            f"'{family}' density envelope "
                            f"(allowed levels: {', '.join(allowed_levels)})"
                        ),
                    ),
                )

        # Hash bindings are compared rather than trusted, including the
        # optional top-level source bindings carried by PageBriefSet.
        if model is not None:
            if (
                narrative_obj is not None
                and narrative_obj.content_atom_set_sha256 is not None
                and narrative_obj.content_atom_set_sha256 != model.content_atom_set_sha256
            ):
                _append_unique(
                    issues,
                    _issue(
                        "HASH_BINDING_MISMATCH",
                        location="narrative.content_atom_set_sha256",
                        message="narrative atom hash does not match semantic model",
                    ),
                )
            if (
                page_set.semantic_content_model_sha256 is not None
                and page_set.semantic_content_model_sha256 != model.canonical_sha256
            ):
                _append_unique(
                    issues,
                    _issue(
                        "HASH_BINDING_MISMATCH",
                        location="page_brief_set.semantic_content_model_sha256",
                        message="page brief set semantic hash does not match model",
                    ),
                )
            if (
                page_set.content_atom_set_sha256 is not None
                and page_set.content_atom_set_sha256 != model.content_atom_set_sha256
            ):
                _append_unique(
                    issues,
                    _issue(
                        "HASH_BINDING_MISMATCH",
                        location="page_brief_set.content_atom_set_sha256",
                        message="page brief set atom hash does not match model",
                    ),
                )
        if plan is not None and model is not None:
            if plan.semantic_content_model.canonical_sha256 != model.canonical_sha256:
                _append_unique(
                    issues,
                    _issue(
                        "HASH_BINDING_MISMATCH",
                        location="visual_direction_plan.semantic_content_model",
                        message="plan embeds a different semantic model revision",
                    ),
                )
            if isinstance(page_set, PageBriefSetV4) and plan.page_brief_set.canonical_sha256 != page_set.canonical_sha256:
                _append_unique(
                    issues,
                    _issue(
                        "HASH_BINDING_MISMATCH",
                        location="visual_direction_plan.page_brief_set",
                        message="plan embeds a different page brief set revision",
                    ),
                )
            if narrative_obj is not None and plan.narrative.canonical_sha256 != narrative_obj.canonical_sha256:
                _append_unique(
                    issues,
                    _issue(
                        "HASH_BINDING_MISMATCH",
                        location="visual_direction_plan.narrative",
                        message="plan embeds a different narrative revision",
                    ),
                )

        # Page task, rhythm and notes checks.
        for index, page in enumerate(pages):
            if not page.narrative_role.strip():
                _append_unique(
                    issues,
                    _issue(
                        "NARRATIVE_ROLE_EMPTY",
                        location=f"pages[{page.sequence}].narrative_role",
                        message="each page must have a non-empty narrative role",
                        page_id=page.page_id,
                    ),
                )
            if (
                not page.fragment_refs
                or not page.visual_priority
                or not page.preferred_compositions
            ):
                _append_unique(
                    issues,
                    _issue(
                        "PAGE_BRIEF_DUTY_EMPTY",
                        location=f"pages[{page.sequence}].semantic_duty",
                        message="each page must own fragments, priority and a composition candidate",
                        page_id=page.page_id or None,
                    ),
                )
            if model is not None:
                # Approximate content-volume guard for the density budget.
                # The deterministic layout compiler measures actual occupied
                # area against the family whitespace envelope (run 40:
                # INSUFFICIENT_WHITESPACE on an 11-fragment low-density cover);
                # catching the obvious overloads here turns them into an
                # actionable REPAGINATE revision instead of a hard interrupt.
                owned_characters = sum(
                    effective_fragment_chars_v4(fragments_by_id[ref])
                    for ref in page.fragment_refs
                    if ref in fragments_by_id
                )
                fragment_budget = _PAGE_FRAGMENT_BUDGETS.get(page.density_budget)
                character_budget = _PAGE_CHARACTER_BUDGETS.get(page.density_budget)
                if (
                    fragment_budget is not None
                    and len(page.fragment_refs) > fragment_budget
                ) or (
                    character_budget is not None
                    and owned_characters > character_budget
                ):
                    _append_unique(
                        issues,
                        _issue(
                            "PAGE_CONTENT_OVERSIZED",
                            location=f"pages[{page.sequence}].fragment_refs",
                            message=(
                                "page content volume exceeds its density budget;"
                                " move fragments to another page or raise the page density"
                            ),
                            page_id=page.page_id or None,
                        ),
                    )
            if _scan_forbidden(_payload(page) or {}):
                _append_unique(
                    issues,
                    _issue(
                        "FORBIDDEN_VISIBLE_COPY",
                        location=f"pages[{page.sequence}]",
                        message="authoring page semantics cannot carry system copy",
                        page_id=page.page_id or None,
                    ),
                )
            local_priority = tuple(
                fragment_id
                for fragment_id in page.visual_priority
                if fragment_id in set(page.fragment_refs)
                and fragment_id in fragments_by_id
            )
            for fragment_id in page.visual_priority:
                if fragment_id not in fragments_by_id or fragment_id not in set(page.fragment_refs):
                    _append_unique(
                        issues,
                        _issue(
                            "VISUAL_PRIORITY_UNKNOWN",
                            location=f"pages[{page.sequence}].visual_priority",
                            message="visual priority must reference a fragment owned by this page",
                            page_id=page.page_id,
                            fragment_id=fragment_id,
                        ),
                    )
            if local_priority and model is not None:
                local_fragments = [fragments_by_id[fragment_id] for fragment_id in local_priority]
                non_note_refs = [
                    fragment_id
                    for fragment_id in page.fragment_refs
                    if fragment_id in fragments_by_id
                    and fragments_by_id[fragment_id].semantic_role != "note"
                ]
                priority_roles = [fragment.semantic_role for fragment in local_fragments]
                if all(role == "note" for role in priority_roles):
                    _append_unique(
                        issues,
                        _issue(
                            "NOTES_CANNOT_BE_PRIMARY",
                            location=f"pages[{page.sequence}].visual_priority",
                            message="note fragments cannot be the only primary visual priority",
                            page_id=page.page_id,
                        ),
                    )

            if index > 0:
                previous = pages[index - 1]
                previous_comp = previous.preferred_compositions[0] if previous.preferred_compositions else None
                current_comp = page.preferred_compositions[0] if page.preferred_compositions else None
                if previous_comp is not None and previous_comp == current_comp:
                    _append_unique(
                        issues,
                        _issue(
                            "COMPOSITION_REPEATED",
                            location=f"pages[{previous.sequence}:{page.sequence}].preferred_compositions",
                            message="adjacent pages must not repeat the same preferred information organization",
                            page_id=page.page_id,
                        ),
                    )
                if (
                    previous.narrative_role == page.narrative_role
                    and previous_comp == current_comp
                    and previous.density_budget == page.density_budget
                ):
                    _append_unique(
                        issues,
                        _issue(
                            "PAGE_BRIEF_DUPLICATE_SIGNATURE",
                            location=f"pages[{previous.sequence}:{page.sequence}]",
                            message="adjacent pages have the same role, density and composition signature",
                            page_id=page.page_id,
                        ),
                    )
            if index >= 2 and all(
                pages[index - offset].narrative_role == page.narrative_role
                for offset in (1, 2)
            ):
                _append_unique(
                    issues,
                    _issue(
                        "NARRATIVE_ROLE_REPEATED",
                        location=f"pages[{page.sequence - 2}:{page.sequence + 1}].narrative_role",
                        message="three consecutive pages cannot repeat one narrative role",
                        page_id=page.page_id,
                    ),
                )

            for directive in page.asset_directives:
                if directive.page_id != page.page_id:
                    _append_unique(
                        issues,
                        _issue(
                            "ASSET_DIRECTIVE_PAGE_MISMATCH",
                            location=f"pages[{page.sequence}].asset_directives",
                            message="asset directive page ownership must match its containing brief",
                            page_id=page.page_id,
                            directive_id=directive.directive_id,
                        ),
                    )
                source = directive.preferred_source
                if source == "none":
                    invalid = directive.required or directive.query_or_prompt is not None
                else:
                    invalid = directive.query_or_prompt is None
                role = getattr(directive, "role", "")
                purpose = getattr(directive, "purpose", "")
                if (
                    invalid
                    or role not in ASSET_ROLES_V4
                    or purpose not in ASSET_PURPOSES_V4
                ):
                    _append_unique(
                        issues,
                        _issue(
                            "ASSET_DIRECTIVE_MISMATCH",
                            location=f"pages[{page.sequence}].asset_directives[{directive.directive_id}]",
                            message="asset directive source, role, purpose and query must be coherent",
                            page_id=page.page_id,
                            directive_id=directive.directive_id,
                        ),
                    )
                supports = tuple(getattr(directive, "supports_fragment_refs", ()))
                if not supports:
                    _append_unique(
                        issues,
                        _issue(
                            "ASSET_DIRECTIVE_FRAGMENT_MISSING",
                            location=f"pages[{page.sequence}].asset_directives[{directive.directive_id}].supports_fragment_refs",
                            message="asset directives must support at least one page fragment",
                            page_id=page.page_id,
                            directive_id=directive.directive_id,
                        ),
                    )
                for fragment_id in supports:
                    if fragment_id not in known_fragment_ids:
                        code = "ASSET_DIRECTIVE_FRAGMENT_UNKNOWN"
                    elif fragment_id not in set(page.fragment_refs):
                        code = "ASSET_DIRECTIVE_FRAGMENT_CROSS_PAGE"
                    else:
                        continue
                    _append_unique(
                        issues,
                        _issue(
                            code,
                            location=f"pages[{page.sequence}].asset_directives[{directive.directive_id}].supports_fragment_refs",
                            message="asset directive support references must belong to the containing page",
                            page_id=page.page_id,
                            fragment_id=fragment_id,
                            directive_id=directive.directive_id,
                        ),
                    )

        directive_ids = [
            directive.directive_id
            for page in pages
            for directive in page.asset_directives
        ]
        directive_counts = Counter(directive_ids)
        for directive_id, count in sorted(directive_counts.items()):
            if not directive_id:
                _append_unique(
                    issues,
                    _issue(
                        "ASSET_DIRECTIVE_OWNERSHIP_MISSING",
                        location="page_brief_set.asset_directives.directive_id",
                        message="asset directive IDs must be non-empty",
                    ),
                )
            if count > 1:
                _append_unique(
                    issues,
                    _issue(
                        "ASSET_DIRECTIVE_OWNERSHIP_DUPLICATED",
                        location="page_brief_set.asset_directives",
                        message="an asset directive ID must belong to exactly one page",
                        directive_id=directive_id,
                    ),
                )

        if narrative_obj is not None and _scan_forbidden(
            _payload(narrative_obj) or {}
        ):
            _append_unique(
                issues,
                _issue(
                    "FORBIDDEN_VISIBLE_COPY",
                    location="narrative",
                    message="authoring contracts cannot carry forbidden system copy",
                ),
            )

    # Optional source-contract checks are intentionally last so page/fragment
    # ownership remains the primary deterministic evidence.
    if atom_set is not None and model is not None:
        if atom_set.canonical_sha256 != model.content_atom_set_sha256:
            _append_unique(
                issues,
                _issue(
                    "HASH_BINDING_MISMATCH",
                    location="semantic_content_model.content_atom_set_sha256",
                    message="semantic model is bound to a different atom set",
                ),
            )
    if lock is not None:
        if model is not None and lock.content_atom_set_sha256 != model.content_atom_set_sha256:
            _append_unique(
                issues,
                _issue(
                    "HASH_BINDING_MISMATCH",
                    location="content_lock.content_atom_set_sha256",
                    message="content lock is bound to a different atom set",
                ),
            )

    return _result(
        issues,
        semantic_model=model,
        narrative=narrative_obj,
        page_brief_set=page_set,
        plan=plan,
        content_lock=lock,
        content_atom_set=atom_set,
        candidate=candidate,
    )


def evaluate_authoring_qa(
    *args: Any,
    **kwargs: Any,
) -> AuthoringQAResultV4 | AuthoringCandidatePreflightV4:
    return evaluate_authoring(*args, **kwargs)


__all__ = [
    "AuthoringIssueV4",
    "AuthoringCandidatePreflightV4",
    "AuthoringQAResultV4",
    "evaluate_authoring",
    "evaluate_authoring_qa",
]
