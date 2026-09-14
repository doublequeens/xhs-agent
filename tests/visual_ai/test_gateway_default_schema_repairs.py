"""Default invocation policy must tolerate two consecutive schema failures.

Run 25 (2026-09-09 07:26) interrupted with ``SCHEMA_INVALID (worker)
attempt=7``: the visual_authoring provider response failed contract validation,
the single default schema-repair retry failed the same way, and the invoke
aborted — while the very next repair attempt (07:29, attempts 8->9) succeeded.
The default policy therefore needs two schema-repair rounds inside the
existing three-attempt cap.
"""

from __future__ import annotations

from pathlib import Path

from src.visual_ai.gateway import VisualLLMGateway
from src.visual_ai.protocols import InvocationPolicy, ProviderConfig
from src.visual_ai.v4_worker import WorkerSuccess
from src.visual_runtime.attempt_ledger import AttemptLedger

from tests.visual_ai.test_gateway import make_gateway, make_request, success


def test_default_policy_allows_two_schema_repair_rounds() -> None:
    assert InvocationPolicy(deadline_seconds=90.0).max_schema_repairs == 2


def test_default_gateway_survives_two_consecutive_schema_invalid_responses(tmp_path: Path) -> None:
    # First response: schema-invalid (value must be a string).  Second
    # response: still schema-invalid.  Third: valid.  With the default policy
    # this must succeed without any caller-provided policy.
    worker_responses = [
        success('{"value": 1}'),
        success('{"value": 2}'),
        success('{"value": "ok"}'),
    ]
    calls: list[object] = []

    class QueueWorker:
        def invoke_once(self, provider_config, request, timeout_seconds):
            calls.append(request)
            return worker_responses.pop(0)

    gateway, ledger = make_gateway(tmp_path, worker=QueueWorker())
    try:
        result = gateway.invoke_structured(make_request(), __import__(
            "tests.visual_ai.test_gateway", fromlist=["Answer"]
        ).Answer)
        assert result.value == "ok"
        assert len(calls) == 3
        # Both repair re-asks must carry the strict-JSON guidance.
        assert calls[1].payload["repair"] is True
        assert calls[2].payload["repair"] is True
    finally:
        ledger.close()


def test_schema_repair_carries_field_level_diagnostics(tmp_path: Path) -> None:
    """The repair re-ask must tell the provider WHICH fields failed (run 38:
    a generic 'match the schema' line reproduced the same violation)."""

    worker_responses = [
        success('{"value": 123456}'),  # value must be a string
        success('{"value": "fixed"}'),
    ]
    prompts: list[str] = []

    class QueueWorker:
        def invoke_once(self, provider_config, request, timeout_seconds):
            prompts.append(request.payload["prompt"])
            return worker_responses.pop(0)

    gateway, ledger = make_gateway(tmp_path, worker=QueueWorker())
    try:
        from tests.visual_ai.test_gateway import Answer

        result = gateway.invoke_structured(make_request(), Answer)
        assert result.value == "fixed"
        assert len(prompts) == 2
        assert "Return only JSON matching the supplied schema." in prompts[1]
        assert "value" in prompts[1]
        assert "string_type" in prompts[1]
        # First-pass prompt stays untouched.
        assert "Return only JSON" not in prompts[0]
    finally:
        ledger.close()
