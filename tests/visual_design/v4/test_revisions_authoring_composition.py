"""Q1-reported COMPOSITION_REPEATED must repair at the AUTHORING layer.

Run 25 (2026-09-09) interrupted with ``v4 visual candidate revision budget
exhausted`` on its first Q1 failure: ``COMPOSITION_REPEATED`` routed to the
COMPOSITION layer whose only first operation is ``CHANGE_GRAMMAR``, which
requires the ``carousel_design_plan`` contract — a contract that cannot exist
at the visual_authoring boundary.  The repair therefore never ran (consumed
budget: zero) and the misleading exhaustion message fired.

These tests pin the fix: the Q1 failure belongs to the AUTHORING layer
(first operation ``REPAGINATE`` — rewrite page briefs, no design plan
required), and the revision re-entry carries explicit failure feedback so the
gateway issues a genuinely different provider request instead of reusing the
rejected draft.
"""

from __future__ import annotations

import pytest

from src.schemas.v4.revision import FailureFingerprintV4, NormalizedFailureV4
from src.visual_design.v4.revisions import layer_for_failure_code, route_revision


def _q1_failure(code: str = "COMPOSITION_REPEATED", page_id: str = "page-2") -> NormalizedFailureV4:
    return NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_AUTHORING_QA",
            page_id=page_id,
            failure_code=code,
            affected_fragment_ids=(),
            geometry_region=None,
        )
    )


def test_q1_composition_repeated_belongs_to_the_authoring_layer() -> None:
    assert layer_for_failure_code("COMPOSITION_REPEATED", node="V4_AUTHORING_QA") == "AUTHORING"


def test_first_composition_repeated_failure_repaginates_without_a_design_plan() -> None:
    """The exact run 25 scenario: first Q1 failure, empty history, no layout contracts."""

    request = route_revision(
        _q1_failure(),
        history=(),
        candidate_id="candidate-1",
        prior_revision_id=None,
        page_brief_set=None,
        carousel_design_plan=None,
    )

    assert request.target_layer == "AUTHORING"
    assert request.permitted_operations == ("REPAGINATE",)
    assert request.affected_pages == ("page-2",)
    assert "page_brief_set" in request.invalidation.downstream_contracts
    # The repair re-enters visual_authoring and rewrites page briefs; the
    # authoring invalidation must also clear everything downstream of them.
    assert "carousel_design_plan" in request.invalidation.downstream_contracts


def test_composition_repeated_failure_gets_two_rounds_then_exhausts() -> None:
    """Budget contract (2026-09-22, user-approved): two repair rounds per
    fingerprint, third occurrence interrupts (was: second exhausted)."""
    failure = _q1_failure()
    first = route_revision(
        failure,
        history=(),
        candidate_id="candidate-1",
        prior_revision_id=None,
    )
    from src.visual_design.v4.revisions import append_revision_event

    event = append_revision_event(
        first, failure, candidate_id="candidate-1", revision_id="revision-1"
    )

    second = route_revision(
        failure,
        history=(event,),
        candidate_id="candidate-1",
        prior_revision_id="revision-1",
    )
    assert second.permitted_operations == first.permitted_operations

    second_event = append_revision_event(
        second, failure, candidate_id="candidate-1", revision_id="revision-2"
    )
    from src.schemas.v4.revision import VisualExecutionInterrupted

    with pytest.raises(VisualExecutionInterrupted):
        route_revision(
            failure,
            history=(event, second_event),
            candidate_id="candidate-1",
            prior_revision_id="revision-2",
        )
