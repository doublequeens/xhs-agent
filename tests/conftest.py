"""Shared test configuration for the xhs-agent test suite."""
from __future__ import annotations

import os

# Disable tracing before test modules import graph/model code, regardless of
# credentials inherited from the caller. Live provider opt-ins remain separate.
os.environ["LANGCHAIN_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["ANONYMIZED_TELEMETRY"] = "false"
os.environ["OTEL_SDK_DISABLED"] = "true"

import pytest


@pytest.fixture(autouse=True)
def _typesafe_offline_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the default test run offline and deterministic for TypeSafe seams.

    Unit tests must not call the live TypeSafe API just because a key happens
    to be present in the environment or the repo `.env`. Live smoke tests opt
    in with RUN_LIVE_TYPESAFE_TESTS=1 (see tests/tools/test_live_typesafe.py);
    in that mode this fixture does nothing.
    """
    if os.getenv("RUN_LIVE_TYPESAFE_TESTS") != "1":
        monkeypatch.delenv("TYPE_SAFE_API_KEY", raising=False)
        monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
        monkeypatch.setenv("TYPE_SAFE_SEMANTIC", "0")
