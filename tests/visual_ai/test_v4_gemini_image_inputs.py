"""v5 image-call conditioning: reference images and prior thumbnails on the wire.

The v5 generation path (llm_scene_v5) sends reference images (photo-page
retrieved assets) and prior verified-page thumbnails as image inputs. The
worker's image call must forward them in contents order after the prompt.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any

import pytest

from src.visual_ai.protocols import InvocationRequest, ProviderConfig
from src.visual_ai import v4_gemini


def _png_bytes(seed: int) -> bytes:
    # Minimal deterministic PNG header block; the worker never decodes it.
    return bytes([0x89, 0x50, 0x4E, 0x47, seed % 256]) * 8


class _RecordingClient:
    def __init__(self, *, with_image_output: bool) -> None:
        self.calls: list[dict[str, Any]] = []
        self._with_image_output = with_image_output

    @property
    def models(self):
        return self

    def generate_content(self, *, model: str, contents: list[Any], config: Any) -> Any:
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        if not self._with_image_output:
            return SimpleNamespace(candidates=[], usage_metadata=None)
        inline = SimpleNamespace(
            data=_png_bytes(1), mime_type="image/png"
        )
        part = SimpleNamespace(inline_data=inline)
        candidate = SimpleNamespace(content=SimpleNamespace(parts=[part]))
        return SimpleNamespace(candidates=[candidate], usage_metadata=None)


def _image_request(image_inputs: tuple[bytes, ...]) -> InvocationRequest:
    return InvocationRequest(
        run_id="run-1",
        run_mode="shadow",
        candidate_id="candidate-1",
        revision_id="revision-1",
        node="page_generator",
        page_ids=("page-2",),
        operation_kind="image_generation",
        payload={"prompt": "生成一页小红书图文", "width": 1080, "height": 1440},
        image_inputs=image_inputs,
    )


def _run(client: _RecordingClient, request: InvocationRequest):
    config = ProviderConfig(provider="gemini", model="gemini-3.1-flash-image", api_key="k")
    original = v4_gemini._client
    v4_gemini._client = lambda _config: client
    try:
        return v4_gemini._image_call(config, request)
    finally:
        v4_gemini._client = original


def test_image_call_forwards_reference_images_after_prompt() -> None:
    client = _RecordingClient(with_image_output=True)
    refs = (_png_bytes(11), _png_bytes(22))
    data, mime, _rid, _usage = _run(client, _image_request(refs))

    assert mime == "image/png"
    (call,) = client.calls
    contents = call["contents"]
    assert len(contents) == 1 + len(refs)
    assert contents[0] == "生成一页小红书图文"
    forwarded = contents[1:]
    assert all(hasattr(part, "inline_data") for part in forwarded)
    assert [part.inline_data.data for part in forwarded] == list(refs)


def test_image_call_without_reference_images_keeps_prompt_only() -> None:
    client = _RecordingClient(with_image_output=False)
    result = _run(client, _image_request(()))
    # Provider failure path stays intact for empty/malformed outputs.
    assert getattr(result, "error_code", None) == "INVALID_IMAGE_OUTPUT"
    (call,) = client.calls
    assert len(call["contents"]) == 1


def test_text_call_uses_split_authoring_model(monkeypatch):
    """Run 2026-09-22T1637: structured text calls route to the authoring
    model when configured; image calls keep the visual model."""
    from src.visual_ai.protocols import ProviderConfig
    from src.visual_ai import v4_gemini

    captured = {}

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            captured["model"] = model
            class FakeResponse:
                text = '{"ok": true}'
                usage_metadata = None
            return FakeResponse()

    class FakeClient:
        models = FakeModels()

    monkeypatch.setattr(v4_gemini, "_client", lambda config: FakeClient())

    from src.visual_ai.gateway import InvocationRequest
    request = InvocationRequest(
        run_id="run-a", candidate_id="c1", revision_id="r1", parent_revision_id=None,
        node="visual_authoring", page_ids=("carousel",), operation_kind="visual_authoring",
        run_mode="production",
        payload={"prompt": "Return exactly one JSON object: {\"ok\": true}"},
    )
    config = ProviderConfig(provider="gemini", model="gemini-3.1-flash-image", api_key="k",
                            text_model="gemini-flash-latest")
    result = v4_gemini.execute(config, request)
    assert result["kind"] == "success"
    assert captured["model"] == "gemini-flash-latest"
    assert result["model"] == "gemini-flash-latest"

    config_no_split = ProviderConfig(provider="gemini", model="gemini-3.1-flash-image", api_key="k")
    result2 = v4_gemini.execute(config_no_split, request)
    assert result2["kind"] == "success"
    assert captured["model"] == "gemini-3.1-flash-image"
