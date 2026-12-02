"""Offline unit tests for the TypeSafe client (no network)."""
from __future__ import annotations

import requests

from src.tools.typesafe_client import (
    TypeSafeClient,
    TypeSafeError,
    get_typesafe_api_key,
    maybe_typesafe_client,
)


class _StubResponse:
    def __init__(self, body: dict, status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._body


class _StubSession:
    def __init__(self, body: dict | None = None, exc: Exception | None = None) -> None:
        self.response = _StubResponse(body or {})
        self.exc = exc
        self.calls: list[dict] = []
        self.headers: dict[str, str] = {}

    def post(self, url: str, json=None, timeout=None):  # noqa: ANN001,ANN202
        self.calls.append({"url": url, "payload": json, "timeout": timeout})
        if self.exc is not None:
            raise self.exc
        return self.response


def _client(session: _StubSession) -> TypeSafeClient:
    return TypeSafeClient("test-key", session=session)


def test_evaluate_posts_expected_payload_and_returns_answers() -> None:
    session = _StubSession(
        body={"model": "jev-latest", "answers": {"q": {"type": "noul", "noul": 0.9}}}
    )
    answers = _client(session).evaluate(
        {"focus_keyword": "毛孔粗大"},
        {"q": {"type": "noul", "instructions": "Is this skincare?"}},
    )

    assert answers == {"q": {"type": "noul", "noul": 0.9}}
    (call,) = session.calls
    assert call["url"] == "https://api.typesafe.ai/v1/systemone"
    assert call["payload"]["model"] == "jev-latest"
    assert call["payload"]["state"] == {"focus_keyword": "毛孔粗大"}
    assert call["payload"]["questions"] == {
        "q": {"type": "noul", "instructions": "Is this skincare?"}
    }
    assert session.headers["Authorization"] == "Bearer test-key"


def test_evaluate_raises_typesafe_error_on_transport_failure() -> None:
    session = _StubSession(exc=requests.ConnectionError("boom"))
    try:
        _client(session).evaluate("state", {"q": {"type": "noul", "instructions": "x"}})
        raise AssertionError("expected TypeSafeError")
    except TypeSafeError:
        pass


def test_evaluate_raises_typesafe_error_when_answers_missing() -> None:
    session = _StubSession(body={"model": "jev-latest"})
    try:
        _client(session).evaluate("state", {"q": {"type": "noul", "instructions": "x"}})
        raise AssertionError("expected TypeSafeError")
    except TypeSafeError:
        pass


def test_client_rejects_empty_api_key() -> None:
    try:
        TypeSafeClient("")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_client_rejects_empty_questions() -> None:
    try:
        _client(_StubSession()).evaluate("state", {})
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_maybe_client_returns_none_without_key(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("TYPE_SAFE_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setenv("TYPE_SAFE_SEMANTIC", "1")
    monkeypatch.chdir(tmp_path)

    assert maybe_typesafe_client() is None


def test_maybe_client_returns_client_with_env_key(monkeypatch) -> None:
    monkeypatch.setenv("TYPE_SAFE_API_KEY", "env-key")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setenv("TYPE_SAFE_SEMANTIC", "1")

    client = maybe_typesafe_client()

    assert isinstance(client, TypeSafeClient)


def test_maybe_client_kill_switch_overrides_key(monkeypatch) -> None:
    monkeypatch.setenv("TYPE_SAFE_API_KEY", "env-key")
    monkeypatch.setenv("TYPE_SAFE_SEMANTIC", "0")

    assert maybe_typesafe_client() is None


def test_get_key_reads_both_spellings_from_env_file(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("TYPE_SAFE_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    (tmp_path / ".env").write_text(
        "GEMINI_API_KEY=x\nTYPE_SAFE_API_KEY=file-key\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    assert get_typesafe_api_key() == "file-key"


def test_malformed_responses_fall_back_in_real_domain_routing() -> None:
    from src.domain.router import resolve_domain
    import pytest

    expected = resolve_domain(None, '护肤', interactive=False)
    for body in (None, [], 'invalid', {'answers': None}, {'answers': []}, {'answers': 'bad'}):
        session = _StubSession()
        session.response = _StubResponse(body)
        client = _client(session)
        with pytest.raises(TypeSafeError):
            client.evaluate('state', {'q': {'type': 'noul'}})
        assert resolve_domain(None, '护肤', interactive=False, typesafe_client=client) == expected
