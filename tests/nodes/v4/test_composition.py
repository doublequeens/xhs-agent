from __future__ import annotations

from collections.abc import Mapping, Sequence
import inspect

import pytest

from src.nodes.v4.composition import build_layout_program
from src.schemas.v4.content import canonical_sha256_v4
from src.schemas.assets import AssetManifest
from src.schemas.v4.direction import (
    AssetDirectiveV4,
    CarouselNarrativeV4,
    NarrativeBeatV4,
    PageBriefV4,
)
from src.visual_design.v4.tokens import FAMILY_TOKENS


def _assert_no_render_payload(value: object) -> None:
    """Inspect every nested program field without rejecting valid IDs/fonts."""

    banned_keys = {
        "x", "y", "w", "h", "width", "height", "coordinates", "coordinate",
        "box", "scene_box", "html", "css", "dom", "script", "provider",
        "url", "path", "local_path", "provenance", "visible_copy", "visible_text",
    }
    if isinstance(value, Mapping):
        for key, item in value.items():
            assert str(key).lower() not in banned_keys
            _assert_no_render_payload(item)
        return
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for item in value:
            _assert_no_render_payload(item)
        return
    if isinstance(value, str):
        lowered = value.lower()
        for marker in (
            "<html", "<script", "javascript:", "http://", "https://",
            "file://", "../",
        ):
            assert marker not in lowered


def _page_brief(
    *,
    preferred: tuple[str, ...] = ("editorial_hero",),
    with_asset: bool = True,
    density: str = "medium",
    visual_priority: tuple[str, ...] = ("fragment-1",),
    fragment_refs: tuple[str, ...] = ("fragment-1", "fragment-2"),
) -> PageBriefV4:
    directives = ()
    if with_asset:
        directive = AssetDirectiveV4(
            directive_id="asset-1",
            page_id="page-1",
            role="evidence_example",
            purpose="evidence",
            supports_fragment_refs=("fragment-1",),
            required=True,
            preferred_source="search",
            query_or_prompt="text-free skincare evidence photo",
        )
        directives = (directive,)
    payload = {
        "page_id": "page-1",
        "sequence": 1,
        "narrative_role": "free-form role that must not drive grammar compatibility",
        "beat_ref": "beat-1",
        "fragment_refs": fragment_refs,
        "visual_priority": visual_priority,
        "density_budget": density,
        "preferred_compositions": preferred,
        "forbidden_patterns": (),
        "asset_directives": directives,
        "continuity_with_previous": "none",
    }
    return PageBriefV4(**payload, canonical_sha256=canonical_sha256_v4(payload))


def _narrative(
    page: PageBriefV4,
    *,
    family: str = "pink_red",
    task_kind: str = "context",
    target_index: int | None = None,
    target_beat_id: str | None = None,
    target_fragment_refs: tuple[str, ...] | None = None,
) -> CarouselNarrativeV4:
    target_index = page.sequence - 1 if target_index is None else target_index
    target_beat_id = page.beat_ref if target_beat_id is None else target_beat_id
    beats = []
    for index in range(5):
        beat_id = target_beat_id if index == target_index else f"beat-{index + 1}"
        if index != target_index and beat_id == target_beat_id:
            beat_id = f"other-{index + 1}"
        beats.append(
            NarrativeBeatV4(
                beat_id=beat_id,
                sequence=index + 1,
                task_kind=task_kind if index == target_index else "context",
                fragment_refs=(
                    target_fragment_refs
                    if index == target_index and target_fragment_refs is not None
                    else page.fragment_refs
                ),
                task="typed semantic duty",
            )
        )
    payload = {
        "template_family": family,
        "page_count": 5,
        "beats": tuple(beats),
        "density_curve": ("medium",) * 5,
        "variation_strategy": "alternate structures",
        "continuity_strategy": "carry one cue",
        "art_direction": "clean editorial",
    }
    return CarouselNarrativeV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(payload),
    )


def _recanonicalize_narrative(
    narrative: CarouselNarrativeV4,
    **updates: object,
) -> CarouselNarrativeV4:
    payload = narrative.model_dump(mode="python")
    payload.update(updates)
    payload.pop("canonical_sha256", None)
    canonical_payload = {
        key: value for key, value in payload.items() if value is not None
    }
    return CarouselNarrativeV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(canonical_payload),
    )


def test_composition_rejects_grammar_not_allowed_by_page_brief() -> None:
    page = _page_brief(preferred=("step_flow",))
    with pytest.raises(ValueError, match="preferred compositions"):
        build_layout_program(
            page,
            grammar_id="comparison_grid",
            family="pink_red",
            narrative=_narrative(page),
        )


def test_composition_rejects_unknown_grammar_ids() -> None:
    """All five Task 19 grammars are implemented; unknown ids still fail."""
    page = _page_brief(preferred=("diagnostic_matrix",))
    with pytest.raises(ValueError, match="preferred compositions"):
        build_layout_program(
            page,
            grammar_id="not_a_registered_grammar",
            family="pink_red",
            narrative=_narrative(page, task_kind="diagnosis"),
        )


def test_composition_owns_each_fragment_and_page_asset_once() -> None:
    page = _page_brief()
    narrative = _narrative(page)
    program = build_layout_program(
        page,
        grammar_id="editorial_hero",
        family="pink_red",
        narrative=narrative,
    )
    assert tuple(item.fragment_ref for item in program.fragment_placements) == (
        "fragment-1",
        "fragment-2",
    )
    assert tuple(item.directive_id for item in program.asset_placements) == ("asset-1",)
    assert program.page_brief_sha256 == page.canonical_sha256
    assert program.family_tokens_sha256 == FAMILY_TOKENS["pink_red"].canonical_sha256
    assert program.carousel_narrative_sha256 == narrative.canonical_sha256
    assert program.beat_ref == page.beat_ref
    assert program.beat_task_kind == "context"
    _assert_no_render_payload(program.model_dump(mode="json"))


def test_composition_is_deterministic_and_binds_exact_brief_hash() -> None:
    page = _page_brief(with_asset=False)
    narrative = _narrative(page)
    first = build_layout_program(
        page,
        grammar_id="editorial_hero",
        family="pink_red",
        narrative=narrative,
    )
    second = build_layout_program(
        page,
        grammar_id="editorial_hero",
        family="pink_red",
        narrative=narrative,
    )
    assert first.model_dump_json() == second.model_dump_json()
    assert first.canonical_sha256 == second.canonical_sha256

    tampered = page.model_copy(update={"narrative_role": "changed"})
    with pytest.raises(ValueError, match="page brief|canonical"):
        build_layout_program(
            tampered,
            grammar_id="editorial_hero",
            family="pink_red",
            narrative=narrative,
        )


def test_composition_revalidates_json_persisted_page_brief() -> None:
    page = _page_brief(with_asset=False)
    program = build_layout_program(
        page.model_dump(mode="json"),
        grammar_id="editorial_hero",
        family="pink_red",
        narrative=_narrative(page).model_dump(mode="json"),
    )
    assert program.page_brief_sha256 == page.canonical_sha256


def test_composition_rejects_dangling_or_duplicate_asset_ownership() -> None:
    page = _page_brief()
    raw = page.model_dump(mode="python")
    raw["asset_directives"] = (
        page.asset_directives[0].model_copy(update={"directive_id": "asset-1"}),
        page.asset_directives[0].model_copy(update={"directive_id": "asset-1"}),
    )
    raw.pop("canonical_sha256")
    with pytest.raises(ValueError, match="asset|directive|canonical"):
        build_layout_program(
            PageBriefV4(**raw, canonical_sha256=canonical_sha256_v4(raw)),
            grammar_id="editorial_hero",
            family="pink_red",
            narrative=_narrative(page),
        )


def test_family_and_beat_are_required_and_external_token_payload_is_not_an_api() -> None:
    page = _page_brief()
    narrative = _narrative(page)
    assert "family_tokens" not in inspect.signature(build_layout_program).parameters
    assert "narrative_beat" not in inspect.signature(build_layout_program).parameters
    with pytest.raises(TypeError):
        build_layout_program(page, grammar_id="editorial_hero", narrative=narrative)
    with pytest.raises(TypeError):
        build_layout_program(page, grammar_id="editorial_hero", family="pink_red")
    with pytest.raises(TypeError):
        build_layout_program(
            page,
            grammar_id="editorial_hero",
            family="pink_red",
            narrative=narrative,
            family_tokens=FAMILY_TOKENS["pink_red"],
        )
    with pytest.raises(TypeError):
        build_layout_program(
            page,
            grammar_id="editorial_hero",
            family="pink_red",
            narrative_beat=narrative.beats[0],
        )


def test_family_density_is_a_hard_boundary() -> None:
    page = _page_brief(preferred=("comparison_grid",), density="medium")
    with pytest.raises(ValueError, match="density|envelope"):
        build_layout_program(
            page,
            grammar_id="comparison_grid",
            family="white_quote",
            narrative=_narrative(page, task_kind="comparison", family="white_quote"),
        )


@pytest.mark.parametrize(
    ("grammar_id", "family", "density", "task_kind"),
    (
        ("editorial_hero", "pink_red", "medium", "cover_hook"),
        ("comparison_grid", "deep_teal", "medium", "comparison"),
        ("step_flow", "white_quote", "low", "step"),
    ),
)
def test_three_typed_grammar_paths_are_deterministic(
    grammar_id: str,
    family: str,
    density: str,
    task_kind: str,
) -> None:
    page = _page_brief(preferred=(grammar_id,), density=density)
    narrative = _narrative(page, family=family, task_kind=task_kind)
    first = build_layout_program(
        page,
        grammar_id=grammar_id,
        family=family,
        narrative=narrative,
    )
    second = build_layout_program(
        page,
        grammar_id=grammar_id,
        family=family,
        narrative=narrative,
    )
    assert first.model_dump_json() == second.model_dump_json()


def test_free_form_page_role_does_not_override_typed_beat_role() -> None:
    page = _page_brief()
    program = build_layout_program(
        page,
        grammar_id="editorial_hero",
        family="pink_red",
        narrative=_narrative(page, task_kind="cover_hook"),
    )
    assert program.grammar_id == "editorial_hero"


def test_narrative_tampering_is_revalidated_before_selecting_a_beat() -> None:
    page = _page_brief()
    narrative = _narrative(page)
    tampered_beat = narrative.beats[0].model_copy(update={"task_kind": "cover_hook"})
    tampered = narrative.model_copy(
        update={"beats": (tampered_beat, *narrative.beats[1:])}
    )
    with pytest.raises(ValueError, match="narrative|canonical"):
        build_layout_program(
            page,
            grammar_id="editorial_hero",
            family="pink_red",
            narrative=tampered,
        )


def test_rehashed_narrative_candidate_is_bound_and_auditable() -> None:
    page = _page_brief()
    original = _narrative(page)
    changed_beat = original.beats[0].model_copy(update={"task_kind": "cover_hook"})
    candidate = _recanonicalize_narrative(
        original,
        beats=(changed_beat, *original.beats[1:]),
    )
    program = build_layout_program(
        page,
        grammar_id="editorial_hero",
        family="pink_red",
        narrative=candidate,
    )
    assert candidate.canonical_sha256 != original.canonical_sha256
    assert program.carousel_narrative_sha256 == candidate.canonical_sha256
    assert program.beat_ref == page.beat_ref
    assert program.beat_task_kind == "cover_hook"


@pytest.mark.parametrize("mismatch", ("family", "beat_ref", "sequence", "fragments"))
def test_narrative_and_page_bindings_are_checked(
    mismatch: str,
) -> None:
    page = _page_brief()
    narrative = _narrative(page)
    if mismatch == "family":
        with pytest.raises(ValueError, match="family"):
            build_layout_program(
                page,
                grammar_id="editorial_hero",
                family="pink_red",
                narrative=_recanonicalize_narrative(narrative, template_family="deep_teal"),
            )
    elif mismatch == "beat_ref":
        raw = page.model_dump(mode="python")
        raw["beat_ref"] = "missing-beat"
        changed_page = PageBriefV4(
            **{key: value for key, value in raw.items() if key != "canonical_sha256"},
            canonical_sha256=canonical_sha256_v4(
                {key: value for key, value in raw.items() if key != "canonical_sha256"}
            ),
        )
        with pytest.raises(ValueError, match="beat_ref|beat"):
            build_layout_program(
                changed_page,
                grammar_id="editorial_hero",
                family="pink_red",
                narrative=narrative,
            )
    elif mismatch == "sequence":
        with pytest.raises(ValueError, match="sequence"):
            build_layout_program(
                page,
                grammar_id="editorial_hero",
                family="pink_red",
                narrative=_narrative(page, target_index=1),
            )
    else:
        with pytest.raises(ValueError, match="fragment"):
            build_layout_program(
                page,
                grammar_id="editorial_hero",
                family="pink_red",
                narrative=_narrative(
                    page,
                    target_fragment_refs=("fragment-2",),
                ),
            )


def test_visual_priority_controls_emphasis_and_reverse_bindings() -> None:
    page = _page_brief(
        fragment_refs=("fragment-1", "fragment-2", "fragment-3"),
        visual_priority=("fragment-2", "fragment-1"),
    )
    narrative = _narrative(page)
    program = build_layout_program(
        page,
        grammar_id="editorial_hero",
        family="pink_red",
        narrative=narrative,
    )
    assert tuple(rule.target_fragment_refs for rule in program.emphasis_rules) == (
        ("fragment-2",),
        ("fragment-1",),
    )
    assert tuple(rule.kind for rule in program.emphasis_rules) == (
        "primary_focus",
        "secondary_focus",
    )
    by_fragment = {item.fragment_ref: item.emphasis_rule_ids for item in program.fragment_placements}
    assert by_fragment["fragment-2"] == ("emphasis-0",)
    assert by_fragment["fragment-1"] == ("emphasis-1",)
    assert by_fragment["fragment-3"] == ()


def test_visual_priority_must_be_page_local_and_unique() -> None:
    page = _page_brief(visual_priority=("unknown",))
    with pytest.raises(ValueError, match="visual_priority"):
        build_layout_program(
            page,
            grammar_id="editorial_hero",
            family="pink_red",
            narrative=_narrative(page),
        )
    page = _page_brief(visual_priority=("fragment-1", "fragment-1"))
    with pytest.raises(ValueError, match="visual_priority"):
        build_layout_program(
            page,
            grammar_id="editorial_hero",
            family="pink_red",
            narrative=_narrative(page),
        )


def test_primary_focus_lands_in_first_region_regardless_of_order() -> None:
    """Run 43: UNBALANCED_REGIONS — round-robin placement put the primary
    focus into a support region when it was not the first fragment. The
    primary focus must always land in the grammar's first region."""

    page = _page_brief(
        fragment_refs=("fragment-1", "fragment-2", "fragment-3"),
        visual_priority=("fragment-2", "fragment-1"),
    )
    narrative = _narrative(
        page,
        target_fragment_refs=("fragment-1", "fragment-2", "fragment-3"),
    )
    program = build_layout_program(page, "editorial_hero", family="pink_red", narrative=narrative)
    placement_by_ref = {p.fragment_ref: p for p in program.fragment_placements}
    first_region = program.regions[0].region_id
    assert placement_by_ref["fragment-2"].region_id == first_region


def test_composition_fallback_places_pages_beyond_model_preferences():
    """Run 2026-09-21T1328: the deterministic fallback was dead code — every
    registry grammar it tried was rejected by the preferred-compositions
    membership check inside build_layout_program, so pages whose model
    preferences were all task-kind-incompatible (page_3/page_8) could never
    place and exhausted the revision budget. The fallback must be able to
    place a compatible grammar outside the model's preference list."""
    from src.nodes.v4.composition import build_layout_program, composition_planning_node
    from src.schemas.v4.direction import PageBriefSetV4

    # Reuse an existing fixture world, then break one page's preferences so
    # only the fallback can save it.
    from tests.review.test_v4_workspace import _inputs

    import tempfile, pathlib
    tmp = tempfile.mkdtemp()
    inputs = _inputs(pathlib.Path(tmp), run_id="thread-fb")
    page_set = inputs.page_brief_set
    first = page_set.pages[0]
    beat = next(b for b in inputs.visual_direction_plan.narrative.beats if b.beat_id == first.beat_ref)

    # Find a grammar compatible with the beat but absent from preferences.
    from src.visual_design.v4.grammars import GRAMMARS
    from src.schemas.v4.direction import ALLOWED_COMPOSITIONS_V4
    incompatible_only = [
        g for g in ALLOWED_COMPOSITIONS_V4
        if beat.task_kind not in GRAMMARS[g].allowed_narrative_roles
    ]
    assert incompatible_only, "fixture needs an incompatible preference to force fallback"
    broken_preferences = tuple(incompatible_only[:1])
    compatible = [
        g for g in ALLOWED_COMPOSITIONS_V4
        if g not in broken_preferences
        and beat.task_kind in GRAMMARS[g].allowed_narrative_roles
    ]
    assert compatible, "fixture has no fallback candidate"

    import pytest as _pytest
    from src.schemas.v4.content import canonical_sha256_v4

    raw = first.model_dump(mode="python")
    raw["preferred_compositions"] = broken_preferences
    raw.pop("canonical_sha256", None)
    broken = type(first)(**raw, canonical_sha256=canonical_sha256_v4(raw))
    pages = (broken, *page_set.pages[1:])
    set_payload = page_set.model_dump(mode="python")
    set_payload["pages"] = pages
    set_payload.pop("canonical_sha256", None)
    broken_set = PageBriefSetV4(**set_payload, canonical_sha256=canonical_sha256_v4(set_payload))

    state = {
        "visual_direction_plan": inputs.visual_direction_plan,
        "page_brief_set": broken_set,
    }
    patch = composition_planning_node(state)

    assert patch.get("route") == "layout_compiler", (
        f"fallback failed to place beyond preferences: {patch.get('normalized_failures_v4')}"
    )
    placed = {p.page_id: p for p in patch["layout_programs"]}
    assert broken.page_id in placed
    assert placed[broken.page_id].grammar_id in compatible

    # And the membership contract still holds for non-fallback callers.
    with _pytest.raises(ValueError, match="not present in page brief preferred"):
        build_layout_program(
            broken,
            compatible[0],
            family=broken_set.template_family,
            narrative=inputs.visual_direction_plan.narrative,
        )


def test_priority_fragment_placement_is_role_aware():
    """Run 2026-09-22T0226 (page_5): the model set a table CELL as the page's
    visual priority, and the unconditional priority->primary-region rule
    pushed it into the heading display slot, where no font size could fit
    the whole table. jev judged the whole-table-in-body layout acceptable
    (option B, p=0.86): only display-class roles (title/cover/heading) may
    take the primary slot; table-class priorities round-robin into the
    grid."""
    from src.nodes.v4.composition import build_layout_program
    from src.schemas.v4.direction import (
        CarouselNarrativeV4,
        NarrativeBeatV4,
        PageBriefV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticFragmentV4
    from src.schemas.v4.content import ContentAtomSetV4, ContentAtomV4, canonical_sha256_v4

    body = "短文本"
    atoms = []
    for index in range(4):
        atom_payload = {
            "atom_id": f"atom-{index}",
            "source_unit_id": f"unit-{index}",
            "source_projection_sha256": "1" * 64,
            "source_field": "content",
            "raw_start": 0,
            "raw_end": len(body),
            "raw_slice_sha256": "2" * 64,
            "text": body,
            "role": "paragraph",
        }
        atoms.append(ContentAtomV4(**atom_payload, sha256=canonical_sha256_v4(atom_payload)))
    atom_payload = {"projection_sha256": "1" * 64, "atoms": tuple(atoms)}
    atom_set = ContentAtomSetV4(**atom_payload, canonical_sha256=canonical_sha256_v4(atom_payload))

    roles = ("table_cell", "table_header", "table_cell", "table_cell")
    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"fragment-{index}",
            source_atom_id=f"atom-{index}",
            start=0,
            end=len(body),
            exact_text=body,
            semantic_role=roles[index],
            sequence_index=index,
        )
        for index in range(4)
    )
    semantic_payload = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "fragments": fragments,
        "groups": (),
    }
    semantic = SemanticContentModelV4(
        **semantic_payload, canonical_sha256=canonical_sha256_v4(semantic_payload)
    )

    refs = tuple(f"fragment-{index}" for index in range(4))
    page_payload = {
        "page_id": "page-table",
        "sequence": 1,
        "narrative_role": "对比",
        "beat_ref": "beat-table",
        "fragment_refs": refs,
        "visual_priority": (refs[0],),  # a table CELL as priority
        "density_budget": "high",
        "preferred_compositions": ("comparison_grid",),
        "forbidden_patterns": (),
        "asset_directives": (),
        "continuity_with_previous": "none",
    }
    page = PageBriefV4(**page_payload, canonical_sha256=canonical_sha256_v4(page_payload))

    beat = NarrativeBeatV4(
        beat_id="beat-table", sequence=1, task_kind="comparison",
        fragment_refs=refs, task="table test",
    )
    narrative_payload = {
        "template_family": "pink_red",
        "page_count": 5,
        "beats": (
            beat.model_dump(mode="python"),
            *(
                NarrativeBeatV4(
                    beat_id=f"beat-f-{index}", sequence=index + 2, task_kind="comparison",
                    fragment_refs=("fragment-0",), task="f",
                ).model_dump(mode="python")
                for index in range(4)
            ),
        ),
        "density_curve": ("high", "medium", "high", "medium", "high"),
        "variation_strategy": "v",
        "continuity_strategy": "c",
        "art_direction": "a",
        "content_atom_set_sha256": atom_set.canonical_sha256,
    }
    narrative_payload.pop("canonical_sha256", None)
    narrative = CarouselNarrativeV4(
        **narrative_payload, canonical_sha256=canonical_sha256_v4(narrative_payload)
    )

    fragment_roles = {f.fragment_id: f.semantic_role for f in semantic.fragments}

    program = build_layout_program(
        page, "comparison_grid", family="pink_red",
        narrative=narrative, fragment_roles=fragment_roles,
    )
    placements = {p.fragment_ref: p.region_id for p in program.fragment_placements}
    # The table-cell priority did NOT take the primary slot; a header did
    # (round-robin index 1... whichever lands, the cell must not be primary).
    assert placements["fragment-0"] != "heading"

    # A display-class priority still takes the primary slot.
    title_semantic = semantic.model_copy(
        update={"fragments": (fragments[0].model_copy(update={"semantic_role": "title"}), *fragments[1:])}
    )
    title_roles = {f.fragment_id: f.semantic_role for f in title_semantic.fragments}
    program_title = build_layout_program(
        page, "comparison_grid", family="pink_red",
        narrative=narrative, fragment_roles=title_roles,
    )
    placements_title = {p.fragment_ref: p.region_id for p in program_title.fragment_placements}
    assert placements_title["fragment-0"] == "heading"


def test_comparison_grid_support_stack_respects_registered_region():
    """Run 2026-09-22T0226 (page_5): the no-asset support branch measured
    its content bottom WITHOUT the 24px lane gap while the region was
    registered WITH it, so the last stacked support element overshot its
    bound region by up to 24px and the compiled page failed validation
    (same class as run 47's editorial-hero lane gap)."""
    from src.schemas.v4.direction import (
        CarouselNarrativeV4,
        NarrativeBeatV4,
        PageBriefV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticFragmentV4
    from src.schemas.v4.content import ContentAtomSetV4, ContentAtomV4, canonical_sha256_v4
    from src.nodes.v4.composition import build_layout_program
    from src.visual_design.v4.compiler import LayoutCompilerInputsV4, compile_layout
    from tests.visual_design.v4.test_compiler import _direction_plan_for as import_direction_plan_for

    body = "纸巾轻按出油处只按不擦即可完成"
    atoms = []
    for index in range(7):
        atom_payload = {
            "atom_id": f"atom-{index}",
            "source_unit_id": f"unit-{index}",
            "source_projection_sha256": "1" * 64,
            "source_field": "content",
            "raw_start": 0,
            "raw_end": len(body),
            "raw_slice_sha256": "2" * 64,
            "text": body,
            "role": "paragraph",
        }
        atoms.append(ContentAtomV4(**atom_payload, sha256=canonical_sha256_v4(atom_payload)))
    atom_payload = {"projection_sha256": "1" * 64, "atoms": tuple(atoms)}
    atom_set = ContentAtomSetV4(**atom_payload, canonical_sha256=canonical_sha256_v4(atom_payload))

    # One header (anchor) + six cells: 1 heading, 3 left, 3 right... with
    # secondary round-robin over (left, right, support) the support lane
    # receives >=2 fragments and exercises the stacked bottom.
    role_list = ("table_header",) + ("table_cell",) * 6
    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"fragment-{index}",
            source_atom_id=f"atom-{index}",
            start=0,
            end=len(body),
            exact_text=body,
            semantic_role=role_list[index],
            sequence_index=index,
        )
        for index in range(7)
    )
    semantic_payload = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "fragments": fragments,
        "groups": (),
    }
    semantic = SemanticContentModelV4(
        **semantic_payload, canonical_sha256=canonical_sha256_v4(semantic_payload)
    )

    refs = tuple(f"fragment-{index}" for index in range(7))
    page_payload = {
        "page_id": "page-support",
        "sequence": 1,
        "narrative_role": "对比",
        "beat_ref": "beat-support",
        "fragment_refs": refs,
        "visual_priority": (refs[1],),
        "density_budget": "high",
        "preferred_compositions": ("comparison_grid",),
        "forbidden_patterns": (),
        "asset_directives": (),
        "continuity_with_previous": "none",
    }
    page = PageBriefV4(**page_payload, canonical_sha256=canonical_sha256_v4(page_payload))

    beat = NarrativeBeatV4(
        beat_id="beat-support", sequence=1, task_kind="comparison",
        fragment_refs=refs, task="support stack test",
    )
    filler = tuple(
        NarrativeBeatV4(
            beat_id=f"beat-s-{index}", sequence=index + 2, task_kind="comparison",
            fragment_refs=("fragment-0",), task="f",
        ).model_dump(mode="python")
        for index in range(4)
    )
    narrative_payload = {
        "template_family": "pink_red",
        "page_count": 5,
        "beats": (beat.model_dump(mode="python"), *filler),
        "density_curve": ("high", "medium", "high", "medium", "high"),
        "variation_strategy": "v",
        "continuity_strategy": "c",
        "art_direction": "a",
        "content_atom_set_sha256": atom_set.canonical_sha256,
    }
    narrative_payload.pop("canonical_sha256", None)
    narrative = CarouselNarrativeV4(
        **narrative_payload, canonical_sha256=canonical_sha256_v4(narrative_payload)
    )

    roles = {f.fragment_id: f.semantic_role for f in semantic.fragments}
    program = build_layout_program(
        page, "comparison_grid", family="pink_red",
        narrative=narrative, fragment_roles=roles,
    )
    support = [p for p in program.fragment_placements if p.region_id == "support"]
    assert len(support) >= 2, "fixture must stack the support lane"

    compiled = compile_layout(
        program,
        LayoutCompilerInputsV4(
            page_brief=page,
            semantic_content_model=semantic,
            content_atom_set=atom_set,
            asset_manifest=AssetManifest(items=()),
            candidate_id="candidate-a",
            revision=1,
            run_id="run-a",
            visual_direction_plan=import_direction_plan_for(page, semantic, atom_set, narrative, "pink_red"),
        ),
    )
    assert compiled.scene.elements


def test_non_anchor_display_fragments_prefer_wide_support_region():
    """Run 2026-09-23T0210 (page-01): round-robin sent the 44-char cover
    fragment into editorial_hero's 240px accent lane where no font size
    could fit it. Non-anchor display-class fragments (cover copy beside the
    title anchor) belong in the wide support region, not the narrow accent."""
    from src.schemas.v4.direction import (
        CarouselNarrativeV4,
        NarrativeBeatV4,
        PageBriefV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticFragmentV4
    from src.schemas.v4.content import ContentAtomSetV4, ContentAtomV4, canonical_sha256_v4
    from src.nodes.v4.composition import build_layout_program
    from src.visual_design.v4.compiler import LayoutCompilerInputsV4, compile_layout
    from tests.visual_design.v4.test_compiler import _direction_plan_for as plan_for

    roles = ("title", "cover")
    texts = ("早起脸颊枕头压痕？", "离出门只剩20分钟，脸颊一道枕头压痕？时间线排好了：五分钟三步平复再上妆，通勤不慌张。")
    atoms = []
    for index in range(2):
        payload = {
            "atom_id": f"atom-{index}",
            "source_unit_id": f"unit-{index}",
            "source_projection_sha256": "1" * 64,
            "source_field": "content",
            "raw_start": 0,
            "raw_end": len(texts[index]),
            "raw_slice_sha256": "2" * 64,
            "text": texts[index],
            "role": roles[index],
        }
        atoms.append(ContentAtomV4(**payload, sha256=canonical_sha256_v4(payload)))
    atom_payload = {"projection_sha256": "1" * 64, "atoms": tuple(atoms)}
    atom_set = ContentAtomSetV4(**atom_payload, canonical_sha256=canonical_sha256_v4(atom_payload))

    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"fragment-{index}",
            source_atom_id=f"atom-{index}",
            start=0,
            end=len(texts[index]),
            exact_text=texts[index],
            semantic_role=roles[index],
            sequence_index=index,
        )
        for index in range(2)
    )
    semantic_payload = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "fragments": fragments,
        "groups": (),
    }
    semantic = SemanticContentModelV4(
        **semantic_payload, canonical_sha256=canonical_sha256_v4(semantic_payload)
    )

    refs = ("fragment-0", "fragment-1")
    page_payload = {
        "page_id": "page-cover",
        "sequence": 1,
        "narrative_role": "封面",
        "beat_ref": "beat-cover",
        "fragment_refs": refs,
        "visual_priority": (refs[0],),
        "density_budget": "medium",
        "preferred_compositions": ("editorial_hero",),
        "forbidden_patterns": (),
        "asset_directives": (),
        "continuity_with_previous": "none",
    }
    page = PageBriefV4(**page_payload, canonical_sha256=canonical_sha256_v4(page_payload))
    beat = NarrativeBeatV4(
        beat_id="beat-cover", sequence=1, task_kind="cover_hook",
        fragment_refs=refs, task="cover",
    )
    filler = tuple(
        NarrativeBeatV4(
            beat_id=f"beat-c-{index}", sequence=index + 2, task_kind="context",
            fragment_refs=("fragment-0",), task="f",
        ).model_dump(mode="python")
        for index in range(4)
    )
    narrative_payload = {
        "template_family": "pink_red",
        "page_count": 5,
        "beats": (beat.model_dump(mode="python"), *filler),
        "density_curve": ("medium",) * 5,
        "variation_strategy": "v",
        "continuity_strategy": "c",
        "art_direction": "a",
        "content_atom_set_sha256": atom_set.canonical_sha256,
    }
    narrative_payload.pop("canonical_sha256", None)
    narrative = CarouselNarrativeV4(
        **narrative_payload, canonical_sha256=canonical_sha256_v4(narrative_payload)
    )

    fragment_roles = {f.fragment_id: f.semantic_role for f in semantic.fragments}
    program = build_layout_program(
        page, "editorial_hero", family="pink_red",
        narrative=narrative, fragment_roles=fragment_roles,
    )
    placements = {p.fragment_ref: p.region_id for p in program.fragment_placements}
    assert placements["fragment-0"] == "hero"
    assert placements["fragment-1"] == "support", placements

    compiled = compile_layout(
        program,
        LayoutCompilerInputsV4(
            page_brief=page,
            semantic_content_model=semantic,
            content_atom_set=atom_set,
            asset_manifest=AssetManifest(items=()),
            candidate_id="candidate-a",
            revision=1,
            run_id="run-a",
            visual_direction_plan=plan_for(page, semantic, atom_set, narrative, "pink_red"),
        ),
    )
    assert compiled.scene.elements
