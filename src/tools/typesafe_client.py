"""Thin HTTP client for the TypeSafe System One API (jev).

Design contract (see experiments/typesafe/PROPOSAL.md):

- No SDK dependency: stdlib + ``requests`` only.
- ``evaluate`` returns the raw ``answers`` map; on any transport, HTTP, or
  schema failure it raises :class:`TypeSafeError` so callers can fall back to
  their deterministic heuristic in one ``except`` clause.
- ``maybe_typesafe_client()`` is the single production entry point: it returns
  ``None`` when no API key is configured or when semantic assists are disabled
  via ``TYPE_SAFE_SEMANTIC=0`` (also used by tests to guarantee offline runs).
- The key is read from ``TYPE_SAFE_API_KEY`` or ``TYPESAFE_API_KEY`` (either
  spelling), with a fallback to a ``.env`` file in the working directory,
  matching how the repo stores local credentials.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping

import requests

DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-latest"
DEFAULT_TIMEOUT_SECONDS = 15.0

_KEY_ENV_NAMES = ("TYPE_SAFE_API_KEY", "TYPESAFE_API_KEY")
_KEY_ENV_FILE_PATTERN = re.compile(
    r"\s*(TYPE_SAFE_API_KEY|TYPESAFE_API_KEY)\s*=\s*(\S+)\s*$"
)


class TypeSafeError(RuntimeError):
    """The TypeSafe API call failed or returned an unusable response."""


class TypeSafeClient:
    """Minimal client for ``POST /v1/systemone``."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        session: requests.Session | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key must be a non-empty string")
        self._model = model
        self._timeout = timeout
        self._session = session if session is not None else requests.Session()
        self._session.headers.update(
            {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        )
        self._url = f"{base_url.rstrip('/')}/v1/systemone"

    def evaluate(
        self,
        state: Any,
        questions: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Evaluate ``state`` against ``questions``; return the answers map.

        Raises :class:`TypeSafeError` on any failure so seams can fall back.
        """
        if not questions:
            raise ValueError("questions must be non-empty")
        payload = {
            "state": state,
            "model": self._model,
            "questions": dict(questions),
        }
        try:
            response = self._session.post(
                self._url, json=payload, timeout=self._timeout
            )
            response.raise_for_status()
            body = response.json()
        except Exception as exc:  # noqa: BLE001 - normalized into TypeSafeError
            raise TypeSafeError(f"TypeSafe request failed: {exc}") from exc

        if not isinstance(body, dict):
            raise TypeSafeError("TypeSafe response must be an object")
        answers = body.get("answers")
        if not isinstance(answers, dict):
            raise TypeSafeError("TypeSafe response is missing the 'answers' object")
        return answers


def _key_from_env_file(env_file: Path) -> str | None:
    if not env_file.is_file():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        match = _KEY_ENV_FILE_PATTERN.match(line)
        if match:
            return match.group(2)
    return None


def get_typesafe_api_key() -> str | None:
    """Return the configured API key, or ``None`` when not configured."""
    for name in _KEY_ENV_NAMES:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return _key_from_env_file(Path.cwd() / ".env")


def maybe_typesafe_client() -> TypeSafeClient | None:
    """Return a client when semantic assists are enabled, else ``None``.

    Disabled (returns ``None``) when no key is configured or when the
    environment sets ``TYPE_SAFE_SEMANTIC=0``.
    """
    if os.environ.get("TYPE_SAFE_SEMANTIC") == "0":
        return None
    api_key = get_typesafe_api_key()
    if api_key is None:
        return None
    return TypeSafeClient(api_key)
