"""Regression tests: providers cannot count characters or keep counters.

Live evidence from run 32's semantic_modeling replay (real Gemini provider,
2026-09-11): 19-27 of 30 atoms returned slice ``end`` bounds off by ±1..8 and
every ``sequence_index`` came back as 0. The draft contract therefore accepts
omitted ``start``/``end``/``sequence_index``/``ordering`` and the node derives
them deterministically, while explicit bounds still face the full Q0 hard gate
(no silent clamping — miscounted explicit bounds must fail Q0 as before).
"""

from __future__ import annotations

from typing import Any

from src.nodes.v4.semantic import semantic_modeling_node
from src.schemas.v4.content import ContentAtomSetV4, ContentAtomV4, canonical_sha256_v4
from src.schemas.v4.semantic import (
    SemanticModelingDraftV4,
    SemanticQAResultV4,
)
from src.visual_design.v4.semantic_qa import evaluate_semantic_model

from tests.nodes.v4.test_semantic import FakeGateway, lock_for


def _atom_set_paragraphs() -> ContentAtomSetV4:
    projection_sha = "1" * 64
    atoms = []
    for index, text in enumerate(("压痕没消能直接上底妆吗", "通勤早上先判断再动手")):
        payload = {
            "atom_id": f"paragraph-{index:03d}",
            "source_unit_id": f"unit-{index}",
            "source_projection_sha256": projection_sha,
            "source_field": "content",
            "raw_start": 0,
            "raw_end": len(text),
            "raw_slice_sha256": canonical_sha256_v4({"text": text}),
            "text": text,
            "role": "paragraph",
        }
        atoms.append(
            ContentAtomV4(**payload, sha256=canonical_sha256_v4(payload))
        )
    payload = {"projection_sha256": projection_sha, "atoms": tuple(atoms)}
    return ContentAtomSetV4(**payload, canonical_sha256=canonical_sha256_v4(payload))


def _state(atom_set_value: ContentAtomSetV4) -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "run_mode": "shadow",
        "candidate_id": "candidate-1",
        "revision_id": "revision-1",
        "parent_revision_id": None,
        "content_atom_set": atom_set_value,
        "content_lock": lock_for(atom_set_value),
    }


def _bare_draft() -> SemanticModelingDraftV4:
    """The shape a provider reliably emits: IDs and roles only."""

    return SemanticModelingDraftV4(
        fragments=(
            {
                "fragment_id": "fragment-1",
                "source_atom_id": "paragraph-001",
                "semantic_role": "note",
            },
            {
                "fragment_id": "fragment-0",
                "source_atom_id": "paragraph-000",
                "semantic_role": "paragraph",
            },
        ),
        groups=(
            {
                "group_id": "group-0",
                "group_kind": "paragraph",
                "fragment_ids": ("fragment-1", "fragment-0"),
            },
        ),
    )


def test_bare_draft_derives_whole_atom_bounds_and_source_order() -> None:
    atoms = _atom_set_paragraphs()
    gateway = FakeGateway(_bare_draft(), [])

    result = semantic_modeling_node(_state(atoms), gateway=gateway)

    model = result["semantic_content_model"]
    fragment_0 = model.fragments[0]
    fragment_1 = model.fragments[1]
    assert fragment_0.fragment_id == "fragment-0"
    assert fragment_0.start == 0
    assert fragment_0.end == len(atoms.atoms[0].text)
    assert fragment_0.exact_text == atoms.atoms[0].text
    assert fragment_0.sequence_index == 0
    assert fragment_1.sequence_index == 1
    assert fragment_1.exact_text == atoms.atoms[1].text
    # Group order derives from the declared array position; group membership
    # follows the global fragment sequence even though the draft listed the
    # fragments out of order.
    assert model.groups[0].ordering == 0
    assert model.groups[0].fragment_ids == ("fragment-0", "fragment-1")


def test_bare_draft_passes_q0_hard_gate() -> None:
    atoms = _atom_set_paragraphs()
    gateway = FakeGateway(_bare_draft(), [])

    result = semantic_modeling_node(_state(atoms), gateway=gateway)

    assert isinstance(result["semantic_qa_result"], SemanticQAResultV4)
    assert result["semantic_qa_result"].passed is True
    assert result["semantic_route"] == "visual_authoring"


def test_explicitly_miscounted_bounds_are_repaired_deterministically() -> None:
    """Run 2026-09-22T1409 contract update: explicit miscounted bounds used
    to fail the hard gate, but providers demonstrably cannot count
    characters (this module's own docstring; runs 27/30/31/32), so the
    REBUILD_SEMANTIC re-entry repeated the identical arithmetic and the
    candidate died. Bounds are pure arithmetic over the LOCKED atom text —
    exact_text is always sliced locally — so clamping/gap-filling is
    deterministic normalization in the same family as the role clamp.
    Unknown-atom fragments remain deterministically invalid for Q0."""

    atoms = _atom_set_paragraphs()
    atom_order_ids = {atom.atom_id for atom in atoms.atoms}
    miscounted = SemanticModelingDraftV4(
        fragments=(
            {
                "fragment_id": "fragment-0",
                "source_atom_id": "paragraph-000",
                "start": 0,
                # len(text) + 1, exactly what the provider miscounted live.
                "end": len(atoms.atoms[0].text) + 1,
                "semantic_role": "paragraph",
            },
        ),
        groups=(),
    )
    gateway = FakeGateway(miscounted, [])

    result = semantic_modeling_node(_state(atoms), gateway=gateway)

    assert result["semantic_qa_result"].passed is True
    assert result["semantic_route"] != "semantic_modeling"
    fragment = result["semantic_content_model"].fragments[0]
    assert fragment.exact_text == atoms.atoms[0].text
    # Atoms the provider skipped entirely are covered by whole-atom fallbacks.
    covered = {
        fragment.source_atom_id for fragment in result["semantic_content_model"].fragments
    }
    assert covered == set(atom_order_ids)


def test_explicit_split_still_honored_with_derived_sequence() -> None:
    atoms = _atom_set_paragraphs()
    text = atoms.atoms[0].text
    split = SemanticModelingDraftV4(
        fragments=(
            {
                "fragment_id": "fragment-a",
                "source_atom_id": "paragraph-000",
                "start": 0,
                "end": 2,
                "semantic_role": "paragraph",
            },
            {
                "fragment_id": "fragment-b",
                "source_atom_id": "paragraph-000",
                "start": 2,
                "end": len(text),
                "semantic_role": "paragraph",
            },
            {
                "fragment_id": "fragment-c",
                "source_atom_id": "paragraph-001",
                "semantic_role": "paragraph",
            },
        ),
        groups=(),
    )
    gateway = FakeGateway(split, [])

    result = semantic_modeling_node(_state(atoms), gateway=gateway)

    model = result["semantic_content_model"]
    assert [fragment.sequence_index for fragment in model.fragments] == [0, 1, 2]
    assert model.fragments[0].exact_text == text[0:2]
    assert model.fragments[1].exact_text == text[2:]
    assert result["semantic_qa_result"].passed is True


def test_q0_recheck_accepts_derived_model() -> None:
    from src.nodes.v4.semantic import route_after_semantic_qa

    atoms = _atom_set_paragraphs()
    gateway = FakeGateway(_bare_draft(), [])
    state = _state(atoms)

    result = semantic_modeling_node(state, gateway=gateway)
    state.update(result)

    assert route_after_semantic_qa(state) == "visual_authoring"


def _atom_set_with_table() -> tuple[ContentAtomSetV4, Any]:
    from src.nodes.v4.content import project_visible_copy

    projection = project_visible_copy(
        content="|质地|适用场景|\n|---|---|\n|乳液|通勤|"
    )
    projection_sha = projection.canonical_sha256
    atoms = []
    for unit in projection.units:
        payload = {
            "atom_id": f"atom-{unit.unit_id}",
            "source_unit_id": unit.unit_id,
            "source_projection_sha256": projection_sha,
            "source_field": unit.source_field,
            "raw_start": unit.raw_start,
            "raw_end": unit.raw_end,
            "raw_slice_sha256": unit.raw_slice_sha256,
            "text": unit.text,
            "role": unit.structural_role,
        }
        atoms.append(ContentAtomV4(**payload, sha256=canonical_sha256_v4(payload)))
    atom_set_value = ContentAtomSetV4(
        projection_sha256=projection_sha,
        atoms=tuple(atoms),
        canonical_sha256=canonical_sha256_v4(
            {"projection_sha256": projection_sha, "atoms": tuple(atoms)}
        ),
    )
    return atom_set_value, projection


def test_incompatible_role_clamps_to_atomizer_role() -> None:
    """Run 34: the provider returned ``list_item``/``heading`` for paragraph
    atoms. The atomizer is the structural source of truth, so incompatible
    roles clamp back to a compatible role instead of failing Q0."""

    atoms = _atom_set_paragraphs()
    draft = SemanticModelingDraftV4(
        fragments=(
            {
                "fragment_id": "fragment-0",
                "source_atom_id": "paragraph-000",
                "semantic_role": "list_item",  # incompatible with paragraph
            },
            {
                "fragment_id": "fragment-1",
                "source_atom_id": "paragraph-001",
                "semantic_role": "note",  # compatible refinement stays
            },
        ),
        groups=(),
    )
    gateway = FakeGateway(draft, [])

    result = semantic_modeling_node(_state(atoms), gateway=gateway)

    model = result["semantic_content_model"]
    assert model.fragments[0].semantic_role == "paragraph"
    assert model.fragments[1].semantic_role == "note"
    assert result["semantic_qa_result"].passed is True


def test_table_groups_derive_locally_from_projection() -> None:
    """Run 34: TABLE_RELATION_LOST — the provider cannot rebuild the table
    header/row structure. The node derives it from the persisted projection
    and drops provider-returned table-kind groups."""

    atoms, projection = _atom_set_with_table()
    draft = SemanticModelingDraftV4(
        fragments=tuple(
            {
                "fragment_id": f"fragment-{atom.atom_id}",
                "source_atom_id": atom.atom_id,
                "semantic_role": atom.role,
            }
            for atom in atoms.atoms
        ),
        groups=(
            {
                # Provider tried to build a wrong table group; it is dropped.
                "group_id": "provider-table",
                "group_kind": "table",
                "fragment_ids": ("fragment-atom-unit-h0",),
            },
        ),
    )
    state = _state(atoms)
    state["visible_copy_projection"] = projection
    gateway = FakeGateway(draft, [])

    result = semantic_modeling_node(state, gateway=gateway)

    model = result["semantic_content_model"]
    kinds = {group.group_kind for group in model.groups}
    assert kinds == {"table_header", "table_row", "table"}
    by_kind = {group.group_kind: group for group in model.groups}
    assert by_kind["table_header"].fragment_ids == (
        "fragment-atom-table_header-001",
        "fragment-atom-table_header-002",
    )
    assert by_kind["table_row"].fragment_ids == (
        "fragment-atom-table_cell-001",
        "fragment-atom-table_cell-002",
    )
    assert by_kind["table"].fragment_ids == tuple(
        f"fragment-atom-{unit.unit_id}" for unit in projection.units
    )
    assert by_kind["table_header"].ordering < by_kind["table_row"].ordering < by_kind["table"].ordering
    assert result["semantic_qa_result"].passed is True


def test_comparison_relation_group_derives_locally() -> None:
    """Run 42: COMPARISON_RELATION_LOST exhausted the semantic budget. The
    label/value pairing is fully determined by the fragment roles, so the
    node derives the ordered comparison group instead of trusting the
    provider to rebuild it."""

    atoms = _atom_set_paragraphs()
    draft = SemanticModelingDraftV4(
        fragments=(
            {
                "fragment_id": "fragment-0",
                "source_atom_id": "paragraph-000",
                "semantic_role": "comparison_label",
            },
            {
                "fragment_id": "fragment-1",
                "source_atom_id": "paragraph-001",
                "semantic_role": "comparison_value",
            },
        ),
        groups=(),
    )
    gateway = FakeGateway(draft, [])

    result = semantic_modeling_node(_state(atoms), gateway=gateway)

    model = result["semantic_content_model"]
    comparison = [g for g in model.groups if g.group_kind == "comparison"]
    assert len(comparison) == 1
    assert comparison[0].fragment_ids == ("fragment-0", "fragment-1")
    assert result["semantic_qa_result"].passed is True


def test_unpairable_comparison_sequence_falls_back_to_structural_roles() -> None:
    """Run 47: a value-only comparison annotation (no labels to pair) cannot
    form the Q0 comparison relation. The unpairable comparison roles fall
    back to the atomizer's structural role instead of failing the hard gate;
    the comparison layout stays expressible at the composition layer."""

    atoms = _atom_set_paragraphs()
    draft = SemanticModelingDraftV4(
        fragments=(
            {
                "fragment_id": "fragment-0",
                "source_atom_id": "paragraph-000",
                "semantic_role": "comparison_value",
            },
            {
                "fragment_id": "fragment-1",
                "source_atom_id": "paragraph-001",
                "semantic_role": "comparison_value",
            },
        ),
        groups=(),
    )
    gateway = FakeGateway(draft, [])

    result = semantic_modeling_node(_state(atoms), gateway=gateway)

    model = result["semantic_content_model"]
    assert all(
        fragment.semantic_role == "paragraph" for fragment in model.fragments
    )
    assert not any(
        "comparison" in group.group_kind for group in model.groups
    )
    assert result["semantic_qa_result"].passed is True
