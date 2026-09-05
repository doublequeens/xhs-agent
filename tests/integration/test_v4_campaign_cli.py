"""Campaign CLI remains explicit and cannot activate during offline review."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


SCRIPT_PATH = Path(__file__).with_name("render_v4_shadow_review.py")


def _load_script():
    spec = importlib.util.spec_from_file_location("v4_campaign_cli", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_campaign_cli_without_flag_never_constructs_live_runner(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setattr(script, "CampaignRunner", lambda *args, **kwargs: pytest.fail("live runner constructed"))
    assert script.main(["--output", str(tmp_path)]) == 0


def test_campaign_cli_requires_manifest_before_creating_output(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    with pytest.raises(SystemExit):
        script.main(["--campaign", "--output", str(tmp_path / "not-created")])
    assert not (tmp_path / "not-created").exists()


def test_campaign_cli_rejects_a_publish_root_before_constructing_runner(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(script, "load_campaign_manifest", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(script.CampaignRunner, "production", lambda *_args, **_kwargs: pytest.fail("runner constructed"))

    with pytest.raises(ValueError, match="forbidden"):
        script.main(["--campaign", "--manifest", str(tmp_path / "campaign.json"), "--output", "outputs/publish/nested"])


def test_campaign_cli_resumes_exact_case_through_runner(monkeypatch, tmp_path):
    script = _load_script()
    intent = tmp_path / "intent.json"
    intent.write_text('{"action":"APPROVE"}', encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(script, "load_campaign_manifest", lambda *_args, **_kwargs: object())
    calls = []

    class Runner:
        _validated_output_root = staticmethod(lambda root: root)

        @classmethod
        def production(cls, manifest, *, output_root):
            assert manifest is not None
            assert output_root == tmp_path / "campaign"
            return cls()

        def resume_case(self, case_id, review_intent):
            calls.append((case_id, review_intent))
            return type("Progress", (), {"failed": 0, "to_json": lambda self: "{}"})()

    monkeypatch.setattr(script, "CampaignRunner", Runner)
    assert script.main([
        "--campaign", "--manifest", str(tmp_path / "campaign.json"),
        "--output", str(tmp_path / "campaign"), "--resume-case", "case-01", "--intent", str(intent),
    ]) == 0
    assert calls == [("case-01", {"action": "APPROVE"})]
