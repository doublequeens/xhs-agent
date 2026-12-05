import copy
from pathlib import Path

import pytest
from PIL import Image

from src.editorial import production_visual as pv


@pytest.fixture
def setup_visual(tmp_path, monkeypatch):
    ref = tmp_path / "ref.png"
    Image.new("RGB", (40, 40), "white").save(ref)
    monkeypatch.setattr(pv, "references", lambda: {"ref": ref})

    class Model:
        model = "test"

        def ask(self, stage, prompt, context, images, schema):
            if stage == "art":
                return schema.model_validate(
                    {"briefs": [{"id": "art1", "prompt": "A botanical illustration"}]}
                )
            if stage == "design":
                return schema.model_validate(
                    {
                        "pages": [
                            {
                                "id": "p1",
                                "background": "#ffffff",
                                "groups": [
                                    {
                                        "id": "g1",
                                        "kind": "stack",
                                        "x": 50,
                                        "y": 50,
                                        "width": 800,
                                        "gap": 20,
                                        "elements": [
                                            {"id": "t1"},
                                            {
                                                "id": "image1",
                                                "asset_id": "art1",
                                                "height": 300,
                                            },
                                        ],
                                    }
                                ],
                            }
                        ]
                    }
                )
            raise AssertionError(stage)

    monkeypatch.setattr(pv, "_model", lambda out: Model())
    monkeypatch.setattr(
        pv,
        "inspect",
        lambda *args: (
            [{"page_id": "p1", "element_id": "t1", "observation": "readable"}],
            [],
        ),
    )
    bundle = {
        "source": {"s1": "Source"},
        "draft": {
            "reference_id": "ref",
            "hierarchy": "clear",
            "alignment": "left",
            "focus": "title",
            "whitespace": "ample",
            "image_ratio": "balanced",
            "rhythm": "steady",
            "publish_title": "Title",
            "title_refs": ["s1"],
            "pages": [
                {
                    "id": "p1",
                    "task": "cover",
                    "items": [
                        {
                            "id": "t1",
                            "kind": "title",
                            "text": "Headline",
                            "source_refs": ["s1"],
                        }
                    ],
                }
            ],
        },
    }
    return bundle


def test_layout_preview_renders_before_image_generation(tmp_path, setup_visual):
    result = pv.prepare_layout(setup_visual, tmp_path / "preview")
    assert result["status"] == "ready"
    assert result["art_briefs"][0]["id"] == "art1"
    assert (tmp_path / "preview" / "pages/p1.png").is_file()
    assert (tmp_path / "preview" / "index.html").is_file()
    assert (tmp_path / "preview" / "qa.json").is_file()


def test_final_rejects_changed_copy_before_generating_art(
    tmp_path, setup_visual, monkeypatch
):
    layout = pv.prepare_layout(setup_visual, tmp_path / "preview")
    changed = copy.deepcopy(setup_visual)
    changed["draft"]["pages"][0]["items"][0]["text"] = "Changed"
    monkeypatch.setattr(
        pv, "_generate_art", lambda *a: pytest.fail("must not generate")
    )
    with pytest.raises(ValueError, match="copy"):
        pv.render_final(changed, layout, tmp_path / "final")


def test_final_real_render_preserves_copy_and_hashes(
    tmp_path, setup_visual, monkeypatch
):
    import hashlib
    from src.visual_ai.protocols import GeneratedImage

    layout = pv.prepare_layout(setup_visual, tmp_path / "preview")

    def generate(brief, out, feedback, width, height):
        assert (width, height) == (800, 300)
        out.mkdir(parents=True, exist_ok=True)
        path = out / "art.png"
        Image.new("RGB", (800, 300), "pink").save(path)
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        return GeneratedImage(
            path,
            "image/png",
            sha,
            "test",
            "test-model",
            "prompt-hash",
            sha,
            "2026-01-01T00:00:00Z",
        )

    monkeypatch.setattr(pv, "_generate_art", generate)
    monkeypatch.setattr(pv, "_art_review", lambda *a: [])
    final = pv.render_final(setup_visual, layout, tmp_path / "final")
    assert final["status"] == "ready"
    assert final["assets"]["art1"]["geometry"] == [800, 300]
    assert (
        final["file_sha256"]["pages/p1.png"]
        == hashlib.sha256((tmp_path / "final/pages/p1.png").read_bytes()).hexdigest()
    )
    assert (tmp_path / "final/index.html").exists()


def test_final_asset_finding_blocks_ready(tmp_path, setup_visual, monkeypatch):
    import hashlib
    from src.visual_ai.protocols import GeneratedImage

    layout = pv.prepare_layout(setup_visual, tmp_path / "preview")

    def generate(brief, out, feedback, width, height):
        out.mkdir(parents=True, exist_ok=True)
        path = out / "art.png"
        Image.new("RGB", (800, 300), "pink").save(path)
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        return GeneratedImage(
            path,
            "image/png",
            sha,
            "test",
            "test-model",
            "prompt-hash",
            sha,
            "2026-01-01T00:00:00Z",
        )

    monkeypatch.setattr(pv, "_generate_art", generate)
    monkeypatch.setattr(
        pv,
        "_art_review",
        lambda *a: [
            {
                "layer": "asset",
                "page_id": "p1",
                "element_id": "image1",
                "message": "Visible text",
                "repair": "Regenerate without text",
            }
        ],
    )
    final = pv.render_final(setup_visual, layout, tmp_path / "final")
    assert final["status"] == "needs_revision"
    assert final["qa"]["issues"][0]["layer"] == "asset"


def test_layout_requires_used_art_and_shows_brief_for_approval(tmp_path, setup_visual):
    result = pv.prepare_layout(set_visual := setup_visual, tmp_path / "preview")
    html = (tmp_path / "preview/index.html").read_text()
    assert "A botanical illustration" in html
    assert "占位" in html
    assert result["status"] == "ready"


def test_layout_rejects_no_art_briefs(tmp_path, setup_visual, monkeypatch):
    class EmptyModel:
        def ask(self, stage, prompt, context, images, schema):
            return schema.model_validate({"briefs": []})

    monkeypatch.setattr(pv, "_model", lambda out: EmptyModel())
    with pytest.raises(ValueError, match="illustration"):
        pv.prepare_layout(setup_visual, tmp_path / "preview")


def test_final_rejects_changed_reference_before_generating(
    tmp_path, setup_visual, monkeypatch
):
    layout = pv.prepare_layout(setup_visual, tmp_path / "preview")
    Image.new("RGB", (40, 40), "black").save(tmp_path / "ref.png")
    monkeypatch.setattr(
        pv, "_generate_art", lambda *args: pytest.fail("must not generate")
    )
    with pytest.raises(ValueError, match="reference or font"):
        pv.render_final(setup_visual, layout, tmp_path / "final")


def test_image_generation_uses_supported_project_model_offline(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    monkeypatch.delenv("GEMINI_VISUAL_MODEL", raising=False)
    monkeypatch.setattr(pv.genai, "Client", lambda **kwargs: object())

    def generate(self, request, out):
        seen["model"] = self.model
        return request

    monkeypatch.setattr(pv.GeminiImageGenerationProvider, "generate", generate)
    request = pv._generate_art(
        pv.ArtBrief(id="art1", prompt="Flowers"), tmp_path, None, 800, 300
    )
    assert seen["model"] == "gemini-3.1-flash-image"
    assert request.aspect_ratio == "21:9"


def test_art_review_includes_isolated_asset_and_allows_approved_page_text(
    tmp_path, setup_visual
):
    layout = pv.prepare_layout(setup_visual, tmp_path / "preview")
    spec = pv.CarouselLayoutSpec.model_validate(layout["spec"])
    asset = tmp_path / "art.png"
    Image.new("RGB", (40, 40), "pink").save(asset)

    class Reviewer:
        def ask(self, stage, prompt, context, images, schema):
            assert ("asset/art1", asset) in images
            assert any(label == "p1/actual PNG" for label, path in images)
            assert context["asset_elements"]["art1"] == [
                {"page_id": "p1", "element_id": "image1"}
            ]
            instructions = (
                Path(pv.__file__).parent / "prompts/v1" / prompt
            ).read_text()
            assert "页面中经批准的排版文字" in instructions
            return schema.model_validate({"issues": []})

    assert pv._art_review(Reviewer(), spec, tmp_path / "preview", {"art1": asset}) == []


def test_layout_without_placed_art_returns_actionable_revision(
    tmp_path, setup_visual, monkeypatch
):
    class NoImageModel:
        def ask(self, stage, prompt, context, images, schema):
            if stage == "art":
                return schema.model_validate(
                    {"briefs": [{"id": "art1", "prompt": "Flowers"}]}
                )
            return schema.model_validate(
                {
                    "pages": [
                        {
                            "id": "p1",
                            "background": "#ffffff",
                            "groups": [
                                {
                                    "id": "g1",
                                    "kind": "stack",
                                    "x": 50,
                                    "y": 50,
                                    "width": 800,
                                    "gap": 20,
                                    "elements": [{"id": "t1"}],
                                }
                            ],
                        }
                    ]
                }
            )

    monkeypatch.setattr(pv, "_model", lambda out: NoImageModel())
    result = pv.prepare_layout(setup_visual, tmp_path / "preview")
    assert result["status"] == "needs_revision"
    assert any(
        issue["layer"] == "layout" and "art1" in issue["repair"]
        for issue in result["qa"]["issues"]
    )
    assert (tmp_path / "preview/index.html").exists()
