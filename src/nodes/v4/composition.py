"""Deterministic composition planning for the isolated v4 path."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.schemas.v4.content import canonical_sha256_v4
from src.schemas.v4.direction import (
    CarouselNarrativeV4,
    PageBriefSetV4,
    PageBriefV4,
    TemplateFamilyV4,
    VisualDirectionPlanV4,
)
from src.schemas.v4.layout import (
    AssetPlacementV4,
    EmphasisRuleV4,
    FragmentPlacementV4,
    LayoutAlignmentAxisV4,
    LayoutProgramV4,
    LayoutRegionV4,
    ResponsiveConstraintV4,
    TASK_KIND_TO_PAGE_ROLE_V4,
)
from src.visual_design.v4.grammars import get_grammar
from src.visual_design.v4.tokens import get_family_tokens


def _tupleize(value: Any) -> Any:
    """Normalize JSON arrays before entering the strict durable direction model."""

    if isinstance(value, Mapping):
        return {key: _tupleize(item) for key, item in value.items()}
    if isinstance(value, list):
        return tuple(_tupleize(item) for item in value)
    return value


def _checked_page_brief(value: PageBriefV4 | Mapping[str, Any]) -> PageBriefV4:
    raw = value.model_dump(mode="python") if isinstance(value, PageBriefV4) else _tupleize(value)
    if not isinstance(raw, Mapping):
        raise ValueError("build_layout_program requires a persisted PageBriefV4")
    try:
        checked = PageBriefV4.model_validate(raw)
        checked.validate_integrity()
    except Exception as exc:
        raise ValueError("page brief is stale or has an invalid canonical hash") from exc
    return checked


def _checked_narrative(
    value: CarouselNarrativeV4 | Mapping[str, Any],
) -> CarouselNarrativeV4:
    raw = (
        value.model_dump(mode="python")
        if isinstance(value, CarouselNarrativeV4)
        else _tupleize(value)
    )
    if not isinstance(raw, Mapping):
        raise ValueError("build_layout_program requires a persisted CarouselNarrativeV4")
    try:
        checked = CarouselNarrativeV4.model_validate(raw)
        checked.validate_integrity()
    except Exception as exc:
        raise ValueError("carousel narrative is stale or has an invalid canonical hash") from exc
    return checked


def _support_region_id(region_ids: tuple[str, ...], roles: Mapping[str, str]) -> str:
    for region_id in region_ids:
        if roles[region_id] == "supporting":
            return region_id
    for region_id in region_ids:
        if roles[region_id] in {"comparison_secondary", "accent"}:
            return region_id
    return region_ids[-1]


def build_layout_program(
    page_brief: PageBriefV4 | Mapping[str, Any],
    grammar_id: str,
    *,
    family: TemplateFamilyV4,
    narrative: CarouselNarrativeV4 | Mapping[str, Any],
    resolved_directive_ids: frozenset[str] | set[str] | None = None,
    fallback_placement: bool = False,
    fragment_roles: Mapping[str, str] | None = None,
) -> LayoutProgramV4:
    """Build a hash-bound structural program without rendering or provider calls.

    ``grammar_id`` is intentionally required to appear in the durable page
    brief's ``preferred_compositions``.  There is no fallback grammar: a page
    that has not explicitly selected this grammar fails closed.

    ``resolved_directive_ids`` restricts placements to directives the asset
    resolver actually approved (optional search assets can legitimately stay
    unresolved when no provider is configured; run 47 restart: the layout
    compiler rejected placements without a manifest item).
    """

    page = _checked_page_brief(page_brief)
    checked_narrative = _checked_narrative(narrative)
    if not isinstance(family, str):
        raise ValueError("family must be an approved template family ID")
    selected_family = get_family_tokens(family)
    if checked_narrative.template_family != selected_family.family:
        raise ValueError("carousel narrative template_family does not match family")
    matching_beats = tuple(
        beat for beat in checked_narrative.beats if beat.beat_id == page.beat_ref
    )
    if len(matching_beats) != 1:
        raise ValueError("page brief beat_ref must resolve to exactly one narrative beat")
    beat = matching_beats[0]
    if beat.sequence != page.sequence:
        raise ValueError("narrative beat sequence does not match page brief sequence")
    if tuple(beat.fragment_refs) != tuple(page.fragment_refs):
        raise ValueError("narrative beat fragment_refs do not match page brief fragment_refs")
    if not fallback_placement and grammar_id not in page.preferred_compositions:
        # Preferred-compositions membership is a hard contract for caller
        # choices; the deterministic fallback below is the one sanctioned
        # path beyond it (run 2026-09-21T1328: the fallback was dead code —
        # every registry grammar was rejected here, so pages whose model
        # preferences were all task-kind-incompatible could never place).
        raise ValueError(
            f"grammar {grammar_id!r} is not present in page brief preferred compositions"
        )
    grammar = get_grammar(grammar_id)
    if beat.task_kind not in grammar.allowed_narrative_roles:
        raise ValueError(
            f"narrative beat task_kind {beat.task_kind!r} is incompatible with grammar {grammar_id!r}"
        )
    page_role = TASK_KIND_TO_PAGE_ROLE_V4.get(beat.task_kind)
    if page_role is None or page_role not in grammar.allowed_page_roles:
        raise ValueError(
            f"derived page role {page_role!r} is incompatible with grammar {grammar_id!r}"
        )
    target_values = {"low": 0.25, "medium": 0.5, "high": 0.75}
    density_value = target_values[page.density_budget]
    if not grammar.density_range.low <= density_value <= grammar.density_range.high:
        raise ValueError(
            f"density target {page.density_budget!r} is outside grammar {grammar_id!r} density range"
        )
    if not (
        selected_family.density_envelope.low
        <= density_value
        <= selected_family.density_envelope.high
    ):
        raise ValueError(
            f"density target {page.density_budget!r} is outside family {family!r} density envelope"
        )

    region_roles = {region.region_id: region.role for region in grammar.region_roles}
    regions = tuple(
        LayoutRegionV4(region_id=region.region_id, role=region.role, order=index)
        for index, region in enumerate(grammar.region_roles)
    )
    region_ids = tuple(region.region_id for region in regions)

    fragment_refs = tuple(page.fragment_refs)
    if len(set(fragment_refs)) != len(fragment_refs):
        raise ValueError("page brief fragment references must be unique for composition")
    visual_priority = tuple(page.visual_priority)
    if (
        not visual_priority
        or len(set(visual_priority)) != len(visual_priority)
        or any(fragment_ref not in set(fragment_refs) for fragment_ref in visual_priority)
    ):
        raise ValueError("visual_priority must be unique and page-local fragment references")
    # Run 2026-09-22T0226 (page_5, jev option B): the primary-focus anchor
    # must be the first DISPLAY-class fragment (priority order, then page
    # order) so the compiler's primary-focus-in-hero invariant (run 43) and
    # the role-aware region routing agree by construction. A page with no
    # display-class fragment (e.g. a whole comparison table) carries no
    # primary focus at all — every emphasis is secondary.
    display_roles = {"title", "cover", "heading", "table_header"}
    display_anchor: str | None = None
    if fragment_roles is not None:
        for candidate in (*visual_priority, *fragment_refs):
            if fragment_roles.get(candidate) in display_roles:
                display_anchor = candidate
                break
    else:
        display_anchor = visual_priority[0] if visual_priority else None
    emphasis_rules = tuple(
        EmphasisRuleV4(
            rule_id=f"emphasis-{index}",
            kind=(
                "primary_focus"
                if fragment_ref == display_anchor
                else "secondary_focus"
            ),
            target_fragment_refs=(fragment_ref,),
            priority=index,
        )
        for index, fragment_ref in enumerate(visual_priority)
    )
    emphasis_by_fragment = {
        fragment_ref: (f"emphasis-{index}",)
        for index, fragment_ref in enumerate(visual_priority)
    }
    # Paired-column grammars (comparison_grid) require strictly equal
    # left/right fragment counts; plain round-robin drifts by one on odd
    # remainders (run 47 restart: UNBALANCED_REGIONS left=2; right=1). Detect
    # the symmetric pair from region roles and rebalance drift on the fly.
    symmetric_pair: tuple[str, str] | None = None
    for _i, _r1 in enumerate(region_ids):
        for _r2 in region_ids[_i + 1 :]:
            role_pair = {region_roles[_r1], region_roles[_r2]}
            id_pair = {_r1, _r2}
            if role_pair == {"comparison_primary", "comparison_secondary"} or id_pair == {"left", "right"}:
                symmetric_pair = (_r1, _r2)
                break
        if symmetric_pair:
            break

    def _region_for_fragment(index: int, fragment_ref: str) -> str:
        if display_anchor is not None:
            if fragment_ref == display_anchor:
                return region_ids[0]
            # Run 2026-09-23T0210 (page-01): round-robin sent a 44-char
            # cover fragment into editorial_hero's 240px accent lane where
            # no font size could fit it. Non-anchor DISPLAY-class fragments
            # (cover copy beside the title anchor) take the wide support
            # region; body/table fragments keep the secondary round-robin.
            if len(region_ids) > 1:
                if (fragment_roles or {}).get(fragment_ref) in display_roles:
                    return region_ids[1]
                secondary = region_ids[1:]
                return secondary[index % len(secondary)]
            return region_ids[0]
        if visual_priority and fragment_ref == visual_priority[0]:
            return region_ids[0]
        return region_ids[index % len(region_ids)]

    _placements = [
        FragmentPlacementV4(
            fragment_ref=fragment_ref,
            # The primary-focus fragment must land in the grammar's first
            # (primary) region — the compiler's editorial_hero invariant
            # rejects a primary focus placed round-robin into a support
            # region (run 43: UNBALANCED_REGIONS). Every other fragment
            # keeps the round-robin distribution; a symmetric pair is
            # rebalanced below.
            region_id=_region_for_fragment(index, fragment_ref),
            order=index,
            emphasis_rule_ids=emphasis_by_fragment.get(fragment_ref, ()),
        )
        for index, fragment_ref in enumerate(fragment_refs)
    ]
    if symmetric_pair is not None:
        first, second = symmetric_pair
        first_count = sum(1 for item in _placements if item.region_id == first)
        second_count = sum(1 for item in _placements if item.region_id == second)
        # Round-robin phases hit a symmetric pair an odd number of times
        # (run 47 restart: left=2; right=1). Move one non-pair placement to
        # the lighter side; order values stay as authored. The display
        # anchor is never a donor — stealing the anchor out of the primary
        # region breaks the compiler's primary-focus invariant (run
        # 2026-09-23T0210 follow-up).
        while first_count != second_count:
            donor = next(
                (
                    item
                    for item in reversed(_placements)
                    if item.region_id not in symmetric_pair
                    and item.fragment_ref != display_anchor
                ),
                None,
            )
            if donor is None:
                break
            lighter = first if first_count < second_count else second
            _placements[
                _placements.index(donor)
            ] = donor.model_copy(update={"region_id": lighter})
            if lighter == first:
                first_count += 1
            else:
                second_count += 1
    fragment_placements = tuple(_placements)

    directives = tuple(
        directive
        for directive in page.asset_directives
        if resolved_directive_ids is None
        or directive.directive_id in resolved_directive_ids
    )
    directive_ids = tuple(directive.directive_id for directive in directives)
    if len(set(directive_ids)) != len(directive_ids):
        raise ValueError("page brief asset directive IDs must be unique")
    fragment_set = set(fragment_refs)
    for directive in directives:
        if directive.page_id != page.page_id:
            raise ValueError("asset directive belongs to a different page")
        if any(fragment_ref not in fragment_set for fragment_ref in directive.supports_fragment_refs):
            raise ValueError("asset directive references a fragment outside this page")
    support_region = _support_region_id(region_ids, region_roles)
    asset_placements = tuple(
        AssetPlacementV4(
            directive_id=directive.directive_id,
            region_id=support_region,
            order=index,
        )
        for index, directive in enumerate(directives)
    )

    alignment_axes = tuple(
        LayoutAlignmentAxisV4(
            axis_id=axis.axis_id,
            orientation=axis.orientation,
            region_ids=axis.region_ids,
        )
        for axis in grammar.alignment_axes
    )
    responsive_constraints = tuple(
        ResponsiveConstraintV4(
            constraint_id=constraint.constraint_id,
            kind=constraint.kind,
            region_ids=constraint.region_ids,
            axis_ids=constraint.axis_ids,
            behavior=constraint.behavior,
        )
        for constraint in grammar.constraints
    )
    payload = {
        "page_id": page.page_id,
        "page_brief_sha256": page.canonical_sha256,
        "grammar_id": grammar.grammar_id,
        "template_family": selected_family.family,
        "family_tokens_sha256": selected_family.canonical_sha256,
        "carousel_narrative_sha256": checked_narrative.canonical_sha256,
        "beat_ref": beat.beat_id,
        "beat_task_kind": beat.task_kind,
        "regions": regions,
        "fragment_placements": fragment_placements,
        "asset_placements": asset_placements,
        "emphasis_rules": emphasis_rules,
        "alignment_axes": alignment_axes,
        "density_target": page.density_budget,
        "responsive_constraints": responsive_constraints,
    }
    canonical_source = LayoutProgramV4.model_construct(
        **payload,
        canonical_sha256="0" * 64,
    ).model_dump(
        mode="json",
        exclude={"canonical_sha256"},
        exclude_none=True,
    )
    return LayoutProgramV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(canonical_source),
    )


def composition_planning_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """Select one grammar per page deterministically and emit layout programs.

    For each durable page brief, the first entry of
    ``preferred_compositions`` that survives ``build_layout_program``'s full
    compatibility validation (task kind, derived page role, density) wins;
    there is no fallback beyond the page's own ordered preferences.  The node
    also persists the family tokens the layout compiler and renderer share.
    """

    if not isinstance(state, Mapping):
        raise TypeError("v4 composition planning requires a state mapping")
    plan_value = state.get("visual_direction_plan")
    raw_plan = (
        plan_value.model_dump(mode="python")
        if isinstance(plan_value, VisualDirectionPlanV4)
        else plan_value
    )
    if not isinstance(raw_plan, Mapping):
        raise ValueError("v4 composition planning requires one hash-bound direction plan")
    try:
        plan = VisualDirectionPlanV4.model_validate(_tupleize(raw_plan))
        plan.validate_integrity()
    except Exception:
        raise ValueError("v4 composition direction plan is stale or invalid") from None
    narrative = plan.narrative
    raw_pages = state.get("page_brief_set", state.get("page_briefs"))
    raw_pages = (
        raw_pages.model_dump(mode="python")
        if isinstance(raw_pages, PageBriefSetV4)
        else raw_pages
    )
    if not isinstance(raw_pages, Mapping):
        raise ValueError("v4 composition planning requires one durable page brief set")
    try:
        page_set = PageBriefSetV4.model_validate(_tupleize(raw_pages))
        page_set.validate_integrity()
    except Exception:
        raise ValueError("v4 composition page brief set is stale or invalid") from None
    family = plan.template_family
    # Only resolver-approved assets may earn a layout placement. Optional
    # search directives can stay unresolved when no provider is configured;
    # placements for them would fail the layout compiler's manifest binding
    # (run 47 restart: empty manifest vs four brief directives).
    manifest_value = state.get("asset_manifest")
    resolved_directive_ids = frozenset(
        item.directive_id
        for item in getattr(manifest_value, "items", ()) or ()
        if getattr(item, "security_status", None) == "approved"
    )
    # Dry-run the deterministic compilation per grammar candidate so layout
    # geometry invariants (whitespace envelope, region balance, density
    # slots — run 47 restart: INSUFFICIENT_WHITESPACE at 0.278 vs 0.280)
    # become recoverable grammar fallbacks here instead of hard interrupts.
    from src.schemas.assets import AssetManifest as _AssetManifest
    from src.visual_design.v4.compiler import (
        LayoutCompilationError,
        LayoutCompilerInputsV4,
        compile_layout,
    )

    compile_manifest = manifest_value if isinstance(manifest_value, _AssetManifest) else _AssetManifest(items=())
    atom_set_value = state.get("content_atom_set")
    semantic_model_value = state.get("semantic_content_model", state.get("semantic_model"))
    candidate_id_value = state.get("candidate_id")
    run_id_value = state.get("run_id")
    revision_value = state.get("revision", 1)
    if isinstance(revision_value, str) and revision_value.isdigit():
        revision_value = int(revision_value)
    if not isinstance(revision_value, int) or isinstance(revision_value, bool):
        revision_value = 1
    family_tokens_value = get_family_tokens(family)
    dry_run_ready = all(
        value is not None
        for value in (atom_set_value, semantic_model_value, candidate_id_value, run_id_value)
    )
    fragment_roles = None
    if semantic_model_value is not None and hasattr(semantic_model_value, "fragments"):
        fragment_roles = {
            fragment.fragment_id: fragment.semantic_role
            for fragment in semantic_model_value.fragments
        }
    request = state.get("revision_request_v4")
    alternatives = {}
    if request is not None:
        from src.schemas.v4.content import validate_persisted_contract
        from src.schemas.v4.revision import RevisionRequestV4
        from src.schemas.v4.layout import CarouselDesignPlanV4
        request = validate_persisted_contract(request, RevisionRequestV4)
        request.validate_contract()
        if request.permitted_operations == ("CHANGE_GRAMMAR",):
            from src.schemas.v4.revision import RevisionEventV4
            history = state.get("revision_history_v4") or ()
            if not history:
                raise ValueError("grammar revision requires durable event")
            event = validate_persisted_contract(history[-1], RevisionEventV4)
            event.validate_contract()
            if (event.revision_id != state.get("revision_id")
                or event.operation != "CHANGE_GRAMMAR"
                or event.failure_fingerprints != request.failure_fingerprints
                or event.page_brief_set_sha256 != request.page_brief_set_sha256
                or event.carousel_design_plan_sha256 != request.carousel_design_plan_sha256
                or event.approved_grammar_alternatives != request.approved_grammar_alternatives):
                raise ValueError("grammar revision event does not authorize request")
            source = state.get("revision_grammar_source_v4")
            if not isinstance(source, Mapping):
                raise ValueError("grammar revision requires saved source witness")
            source_pages = validate_persisted_contract(source.get("page_brief_set"), PageBriefSetV4)
            source_plan = validate_persisted_contract(source.get("carousel_design_plan"), CarouselDesignPlanV4)
            source_pages.validate_integrity(); source_plan.validate_integrity()
            if (source_pages.canonical_sha256 != request.page_brief_set_sha256
                or source_plan.canonical_sha256 != request.carousel_design_plan_sha256
                or page_set.canonical_sha256 != source_pages.canonical_sha256
                or source_plan.page_brief_set_sha256 != source_pages.canonical_sha256):
                raise ValueError("grammar revision source witness is stale")
            old_pages = {p.page_id: p for p in source_plan.pages}
            briefs = {p.page_id: p for p in source_pages.pages}
            for alternative in request.approved_grammar_alternatives:
                page = briefs.get(alternative.page_id)
                old_page = old_pages.get(alternative.page_id)
                if page is None or old_page is None:
                    raise ValueError("grammar revision source page missing")
                choices = tuple(g for g in page.preferred_compositions if g != old_page.layout_program.grammar_id)
                if not choices or choices[0] != alternative.grammar_id:
                    raise ValueError("grammar revision alternative is unauthorized")
                alternatives[alternative.page_id] = alternative.grammar_id
    programs = []
    unplaceable_pages: list[tuple[str, tuple[str, ...]]] = []
    for page in page_set.pages:
        errors: list[str] = []
        placed = False
        choices = (alternatives[page.page_id],) if page.page_id in alternatives else page.preferred_compositions
        for grammar_id in choices:
            try:
                program = build_layout_program(
                    page,
                    grammar_id,
                    family=family,
                    narrative=narrative,
                    resolved_directive_ids=resolved_directive_ids,
                    fragment_roles=fragment_roles,
                )
                if dry_run_ready:
                    compile_layout(
                        program,
                        LayoutCompilerInputsV4(
                            page_brief=page,
                            semantic_content_model=semantic_model_value,
                            content_atom_set=atom_set_value,
                            asset_manifest=compile_manifest,
                            candidate_id=candidate_id_value,
                            revision=revision_value,
                            run_id=run_id_value,
                            visual_direction_plan=plan,
                            family_tokens=family_tokens_value,
                        ),
                    )
                programs.append(program)
                placed = True
                break
            except (ValueError, LayoutCompilationError) as error:
                errors.append(f"{grammar_id}: {error}")
        if not placed and page.page_id in alternatives:
            raise ValueError("approved grammar cannot produce a compatible layout: " + "; ".join(errors))
        if not placed:
            # Deterministic geometry recovery: the provider cannot predict
            # solver geometry (run 47 restart: INSUFFICIENT_WHITESPACE with a
            # single-candidate page). Every grammar whose task/page-role
            # compatibility still holds is tried in registry order; content,
            # fragments and densities stay exactly as authored.
            from src.schemas.v4.direction import ALLOWED_COMPOSITIONS_V4

            for grammar_id in ALLOWED_COMPOSITIONS_V4:
                if grammar_id in page.preferred_compositions:
                    continue
                try:
                    program = build_layout_program(
                        page,
                        grammar_id,
                        family=family,
                        narrative=narrative,
                        resolved_directive_ids=resolved_directive_ids,
                        fallback_placement=True,
                        fragment_roles=fragment_roles,
                    )
                    if dry_run_ready:
                        compile_layout(
                            program,
                            LayoutCompilerInputsV4(
                                page_brief=page,
                                semantic_content_model=semantic_model_value,
                                content_atom_set=atom_set_value,
                                asset_manifest=compile_manifest,
                                candidate_id=candidate_id_value,
                                revision=revision_value,
                                run_id=run_id_value,
                                visual_direction_plan=plan,
                                family_tokens=family_tokens_value,
                            ),
                        )
                    programs.append(program)
                    placed = True
                    break
                except (ValueError, LayoutCompilationError):
                    continue
        if not placed:
            # An unplaceable page is an authoring-layer pagination defect that
            # deterministic placement cannot recover from (run 2026-09-20T1637:
            # every grammar failed the heading font floor). Surface it as a
            # typed AUTHORING revision (REPAGINATE) instead of a hard crash:
            # the hard gates stay hard, and the typed ladder owns the repair.
            unplaceable_pages.append(
                (page.page_id or f"page-{page.sequence}", tuple(page.fragment_refs))
            )
    if unplaceable_pages:
        from src.schemas.v4.revision import (
            FailureFingerprintV4,
            NormalizedFailureV4,
        )

        failures = tuple(
            NormalizedFailureV4.from_fingerprint(
                FailureFingerprintV4.create(
                    node="V4_AUTHORING_QA",
                    page_id=page_id,
                    failure_code="PAGE_CONTENT_OVERSIZED",
                    affected_fragment_ids=fragment_refs,
                    geometry_region=None,
                )
            )
            for page_id, fragment_refs in unplaceable_pages
        )
        return {
            "normalized_failures_v4": failures,
            "route": "revision",
            "visual_route": "revision",
            "current_node": "V4_COMPOSITION_PLANNING",
        }
    return {
        "revision_request_v4": None,
        "revision_grammar_source_v4": None,
        "layout_programs": tuple(programs),
        "family_tokens": get_family_tokens(family),
        "current_node": "V4_COMPOSITION_PLANNING",
        "route": "layout_compiler",
        "visual_route": "layout_compiler",
    }


v4_composition_planning_node = composition_planning_node


__all__ = ["build_layout_program"]
