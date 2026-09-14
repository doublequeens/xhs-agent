"""Semantic revision re-entry must carry prior failure feedback.

Run 27: after the first Q0 failure the revision loop re-entered
``semantic_modeling`` with a byte-identical request, so the gateway either
reused the rejected draft or re-invoked the provider without any corrective
guidance — reproducing the same failure and exhausting the budget.  The
authoring boundary already carries revision feedback; the semantic boundary
must do the same.
"""

from __future__ import annotations

from typing import Any

from src.nodes.v4.semantic import semantic_modeling_node
from src.schemas.v4.revision import FailureFingerprintV4, NormalizedFailureV4
from src.visual_design.v4.revisions import append_revision_event, route_revision

from tests.nodes.v4.test_semantic import FakeGateway, atom_set, draft_for, lock_for, state_for


def _semantic_history() -> tuple[Any, ...]:
    failure = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_SEMANTIC_QA",
            page_id="all",
            failure_code="SEQUENCE_INVALID",
            affected_fragment_ids=(),
            geometry_region=None,
        )
    )
    request = route_revision(
        failure, history=(), candidate_id="candidate-1", prior_revision_id=None
    )
    event = append_revision_event(
        request, failure, candidate_id="candidate-1", revision_id="revision-1"
    )
    return (event,)


def test_semantic_reentry_payload_carries_prior_failure_feedback() -> None:
    state = state_for()
    state["revision_history_v4"] = _semantic_history()
    gateway = FakeGateway(draft_for(), [])

    semantic_modeling_node(state, gateway=gateway)

    payload = gateway.calls[0][0].payload
    assert payload["revision_feedback"]["prior_revisions"] == 1
    assert "SEQUENCE_INVALID" in payload["revision_feedback"]["failed_checks"][0]["failure_codes"]
    assert "SEQUENCE_INVALID" in payload["prompt"]
    assert "previous semantic modeling attempt" in payload["prompt"]


def test_semantic_reentry_feedback_tolerates_checkpoint_rebuilt_events() -> None:
    state = state_for()
    state["revision_history_v4"] = tuple(
        event.model_dump(mode="python") for event in _semantic_history()
    )
    gateway = FakeGateway(draft_for(), [])

    semantic_modeling_node(state, gateway=gateway)

    payload = gateway.calls[0][0].payload
    assert payload["revision_feedback"]["prior_revisions"] == 1


def test_semantic_first_pass_payload_has_no_revision_feedback() -> None:
    gateway = FakeGateway(draft_for(), [])

    semantic_modeling_node(state_for(), gateway=gateway)

    payload = gateway.calls[0][0].payload
    assert "revision_feedback" not in payload
    assert "Revision feedback" not in payload["prompt"]
