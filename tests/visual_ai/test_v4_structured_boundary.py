"""Run 30 regressions at the real node / SDK / JSON validation seams.

Only the external SDK call and process launch are replaced. Node payloads,
provider adaptation, strict contracts, Q0/Q1 and the attempt ledger are real.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.nodes.v4.authoring import visual_authoring_node
from src.nodes.v4.semantic import semantic_modeling_node
from src.schemas.v4.semantic import SemanticModelingDraftV4
from src.visual_ai import v4_gemini
from src.visual_ai.gateway import VisualInvocationError, _strict_parse
from src.visual_ai.protocols import InvocationPolicy, ProviderConfig
from src.visual_ai.v4_worker import WorkerSuccess
from tests.nodes.v4.test_authoring import _draft, _state
from tests.nodes.v4.test_semantic import FakeGateway, draft_for, state_for
from tests.visual_ai.test_gateway import Answer, QueueWorker, make_gateway, make_request, success


@pytest.mark.parametrize("draft_factory", [draft_for, _draft])
def test_real_v4_drafts_accept_provider_json_arrays(draft_factory):
    draft = draft_factory()
    parsed = _strict_parse(draft.model_dump_json(), type(draft))
    assert parsed == draft


@pytest.mark.parametrize(
    "field,value",
    [("start", "0"), ("end", True), ("semantic_role", "invented_role"), ("exact_text", "rewritten")],
)
def test_json_boundary_keeps_scalar_enum_and_extra_field_guards(field, value):
    payload = json.loads(draft_for().model_dump_json())
    payload["fragments"][0][field] = value
    parsed = _strict_parse(json.dumps(payload), SemanticModelingDraftV4)
    assert parsed.status == "SCHEMA_INVALID"


@pytest.mark.parametrize(
    "raw",
    [
        '{"fragments":[],"fragments":[],"groups":[]}',
        '{"fragments":[],"groups":[],"extra":NaN}',
        '{"fragments":[],"groups":[],"extra":Infinity}',
    ],
)
def test_json_preflight_still_rejects_ambiguous_or_incomplete_input(raw):
    assert _strict_parse(raw, SemanticModelingDraftV4).status == "INVALID_JSON"


@pytest.mark.parametrize(
    "raw",
    [
        # Run 27: large fenced provider JSON carries trailing commas and
        # truncated delimiters; the bounded repair seam must recover them
        # (see test_gateway_strict_tuple_parse.py) while duplicate keys and
        # non-standard constants stay hard INVALID_JSON failures above.
        '{"fragments":[],"groups":[],}',
        '{"fragments":[',
    ],
)
def test_json_preflight_repairs_mechanical_defects(raw):
    parsed = _strict_parse(raw, SemanticModelingDraftV4)
    assert isinstance(parsed, SemanticModelingDraftV4)
    assert parsed.fragments == ()
    assert parsed.groups == ()


def test_json_preflight_rejects_structureless_text():
    assert _strict_parse("not json at all", SemanticModelingDraftV4).status == "INVALID_JSON"


@pytest.mark.parametrize(
    "node,state_factory,draft_factory,expected_values",
    [
        (semantic_modeling_node, state_for, draft_for, ('"atom-0"', "午后补涂防晒")),
        (visual_authoring_node, _state, _draft, ('"fragment-0"', '"fragment-4"')),
    ],
)
def test_node_input_reaches_sdk_not_just_gateway(
    monkeypatch, node, state_factory, draft_factory, expected_values
):
    state = state_factory()
    state["unrelated_private_state"] = "DO_NOT_SEND_PRIVATE_STATE"
    draft = draft_factory()
    capture = FakeGateway(draft, [])
    node(state, gateway=capture)
    request, response_model, _ = capture.calls[0]
    request = request.with_payload(
        {**request.payload, "response_schema": response_model.model_json_schema()}
    )
    sdk_prompts = []

    def generate_content(**kwargs):
        sdk_prompts.append(kwargs["contents"][0])
        return SimpleNamespace(text=draft.model_dump_json())

    monkeypatch.setattr(
        v4_gemini, "_client",
        lambda _: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
    )
    result = v4_gemini.execute(ProviderConfig(provider="fake", model="fake"), request)
    assert result["kind"] == "success"
    assert len(sdk_prompts) == 1
    for value in expected_values:
        assert value in sdk_prompts[0]
    assert "DO_NOT_SEND_PRIVATE_STATE" not in sdk_prompts[0]
    assert "JSON schema:" in sdk_prompts[0]


@pytest.mark.parametrize(
    "node,state_factory,draft_factory,qa_key",
    [
        (semantic_modeling_node, state_for, draft_for, "semantic_qa_result"),
        (visual_authoring_node, _state, _draft, "authoring_qa_result"),
    ],
)
@pytest.mark.parametrize("repair_first", [False, True])
def test_real_node_gateway_adapter_roundtrip_and_reuse(
    tmp_path, monkeypatch, node, state_factory, draft_factory, qa_key, repair_first
):
    draft = draft_factory()
    sdk_calls = []

    def generate_content(**kwargs):
        sdk_calls.append(kwargs)
        if repair_first and len(sdk_calls) == 1:
            return SimpleNamespace(text='{"unexpected":1}')
        return SimpleNamespace(text=draft.model_dump_json())

    monkeypatch.setattr(
        v4_gemini, "_client",
        lambda _: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
    )

    class AdapterWorker:
        def invoke_once(self, config, request, timeout_seconds):
            result = v4_gemini.execute(config, request)
            assert result.pop("kind") == "success"
            return WorkerSuccess(**result)

    gateway, ledger = make_gateway(tmp_path, worker=AdapterWorker())
    try:
        first = node(state_factory(), gateway=gateway)
        assert first[qa_key].passed is True
        if not repair_first:
            second = node(state_factory(), gateway=gateway)
            assert second == first
        expected_attempts = 2 if repair_first else 1
        assert len(sdk_calls) == expected_attempts
        assert ledger.consumed_attempts("run-1", "candidate-1") == expected_attempts
        if repair_first:
            # The schema-repair re-ask must retain the original source input.
            for call in sdk_calls:
                assert '"atom-0"' in call["contents"][0]
    finally:
        ledger.close()


def test_schema_failure_retains_safe_local_classification(tmp_path):
    gateway, ledger = make_gateway(tmp_path, worker=QueueWorker(success('{"value":1}')))
    try:
        with pytest.raises(VisualInvocationError) as caught:
            gateway.invoke_structured(
                make_request(), Answer, InvocationPolicy(deadline_seconds=2, max_attempts=1)
            )
        assert caught.value.error_class == "schema_validation"
        assert "schema_validation" in str(caught.value)
        assert ledger.latest().error_class == "schema_validation"
    finally:
        ledger.close()


def test_untrusted_error_class_is_still_redacted():
    error = VisualInvocationError("SCHEMA_INVALID", error_class="secret raw response /private/path")
    assert error.error_class == "worker"
    assert "secret" not in str(error)
