"""Production bridge for approved copy, inspectable layout, and final images."""

from __future__ import annotations

import hashlib
import math
from html import escape
import re
import json
import os
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw
from google import genai
from pydantic import Field

from src.editorial.gallery import gallery
from src.editorial.layout import design_pages
from src.editorial.model import Gemini, write_json
from src.editorial.render import render, _FONTS, _face
from src.editorial.review import inspect
from src.editorial.spec import CarouselLayoutSpec, Identifier
from src.editorial.workflow import CopyDraft, Data, references
from src.visual_ai.gemini import GEMINI_VISUAL_MODEL, GeminiImageGenerationProvider
from src.visual_ai.protocols import ImageGenerationRequest


class ArtBrief(Data):
    id: Identifier
    prompt: str = Field(min_length=1, max_length=4000)


class ArtPlan(Data):
    briefs: list[ArtBrief] = Field(max_length=18)


class ArtFinding(Data):
    layer: Literal["asset"] = "asset"
    page_id: str
    element_id: str
    message: str = Field(min_length=1)
    repair: str = Field(min_length=1)


class ArtReview(Data):
    issues: list[ArtFinding]


def _digest(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def _model(out):
    return Gemini(
        os.environ.get("GEMINI_AUTHORING_MODEL") or "gemini-flash-latest",
        out / "requests",
    )


def _inputs(bundle):
    source = bundle["source"]
    if not isinstance(source, dict) or not source:
        raise ValueError("source must be a nonempty paragraph ID mapping")
    draft = CopyDraft.model_validate(bundle["draft"])
    return source, draft


def _public_feedback(value):
    if isinstance(value, dict):
        return {
            k: _public_feedback(v)
            for k, v in value.items()
            if k not in ("images", "path", "paths")
        }
    if isinstance(value, list):
        return [_public_feedback(v) for v in value]
    if isinstance(value, str):
        return re.sub(
            r"(?<![\w:])/(?:Users|private|tmp|var)/[^\s,;]+", "[local path]", value
        )
    return value


def _pictures(feedback):
    return [
        (_public_feedback(v["label"]), Path(v["path"]))
        for v in (feedback or {}).get("images", [])
    ]


def _art_review(model, spec, out, assets):
    ids = {
        p.id: {e.id for g in p.groups for e in g.elements if e.kind == "image"}
        for p in spec.pages
    }
    if not any(ids.values()):
        return []
    asset_elements = {}
    for p in spec.pages:
        for g in p.groups:
            for e in g.elements:
                if e.kind == "image":
                    asset_elements.setdefault(e.asset_id, []).append(
                        {"page_id": p.id, "element_id": e.id}
                    )
    images = [(f"asset/{aid}", assets[aid]) for aid in sorted(asset_elements)]
    images += [
        (f"{p.id}/actual PNG", out / "pages" / f"{p.id}.png")
        for p in spec.pages
        if ids[p.id]
    ]
    context = {
        "layouts": spec.model_dump(mode="json"),
        "valid_image_ids": {k: sorted(v) for k, v in ids.items()},
        "asset_elements": asset_elements,
    }
    result = model.ask("art_review", "art_review.txt", context, images, ArtReview)
    for issue in result.issues:
        if issue.element_id not in ids.get(issue.page_id, set()):
            raise ValueError("Art review references an unknown image")
    return [issue.model_dump() for issue in result.issues]


def _dependencies(spec, refs):
    font_keys = {
        (e.font_id, _face(e.font_id, e.weight))
        for p in spec.pages
        for g in p.groups
        for e in g.elements
        if e.kind != "image"
    }
    return {
        "reference": hashlib.sha256(
            Path(refs[spec.style.reference_id]).read_bytes()
        ).hexdigest(),
        "fonts": {
            f"{key}/{weight}": hashlib.sha256(
                _FONTS[key][weight].read_bytes()
            ).hexdigest()
            for key, weight in sorted(font_keys)
        },
    }


def _finish(out, spec, issues, notes, phase, assets=None):
    qa = {"issues": issues, "observations": notes}
    status = "needs_revision" if issues else "ready"
    write_json(out / "qa.json", {"status": status, **qa})
    gallery(
        out,
        [],
        (
            "待修订"
            if issues
            else (
                "排版预览，素材为占位图"
                if phase == "layout"
                else "自动检查通过，待人工审核"
            )
        ),
    )
    return {
        "status": status,
        "qa": qa,
        "pages": [f"pages/{p.id}.png" for p in spec.pages],
        "contact_sheet": "contact-sheet.png",
        "assets": assets or {},
    }


def prepare_layout(copy_bundle, out: Path, feedback=None) -> dict:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    source, draft = _inputs(copy_bundle)
    refs = references()
    model = _model(out)
    plan = model.ask(
        "art",
        "art_briefs.txt",
        {
            "article": source,
            "approved_copy": draft.model_dump(),
            "feedback": _public_feedback(feedback),
        },
        [
            ("reference/" + draft.reference_id, refs[draft.reference_id]),
            *_pictures(feedback),
        ],
        ArtPlan,
    )
    plan = ArtPlan(
        briefs=[
            b.model_copy(update={"prompt": _public_feedback(b.prompt)})
            for b in plan.briefs
        ]
    )
    ids = [b.id for b in plan.briefs]
    if not ids:
        raise ValueError("At least one illustration is required")
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate art IDs")
    placeholders = {}
    (out / "placeholders").mkdir(exist_ok=True)
    for brief in plan.briefs:
        path = out / "placeholders" / (brief.id + ".png")
        image = Image.new("RGB", (800, 800), "#e5e5e5")
        draw = ImageDraw.Draw(image)
        draw.line((0, 0, 800, 800), fill="#bbbbbb", width=5)
        draw.line((800, 0, 0, 800), fill="#bbbbbb", width=5)
        image.save(path)
        placeholders[brief.id] = path
    direction = {
        "revision": _public_feedback(feedback),
        "art_briefs": [b.model_dump() for b in plan.briefs],
        "note": "Images are draft placeholders, not final artwork. Use at least one art ID.",
    }
    spec = design_pages(
        model, draft, source, refs, placeholders, direction, _pictures(feedback)
    )
    used = {
        e.asset_id
        for p in spec.pages
        for g in p.groups
        for e in g.elements
        if e.asset_id
    }
    placement_issues = []
    if not used:
        placement_issues.append(
            {
                "layer": "layout",
                "page_id": spec.pages[0].id,
                "element_id": None,
                "message": "Required illustration is not placed.",
                "repair": "Place at least one approved illustration ID: "
                + ", ".join(ids),
            }
        )
    seen = set()
    for page in spec.pages:
        for group in page.groups:
            for element in group.elements:
                if element.asset_id:
                    if (
                        element.asset_id in seen
                        or group.width - 2 * group.padding - (6 if group.accent else 0)
                        <= 0
                    ):
                        placement_issues.append(
                            {
                                "layer": "layout",
                                "page_id": page.id,
                                "element_id": element.id,
                                "message": "Illustration placement is not usable.",
                                "repair": "Use a unique illustration ID and a positive inner width.",
                            }
                        )
                    seen.add(element.asset_id)
    write_json(out / "spec.json", spec.model_dump(mode="json"))
    issues = render(spec, placeholders, out)
    notes, findings = inspect(
        model,
        spec,
        out,
        source,
        refs,
        draft,
        "图片为排版占位图，非最终插画。依据素材说明评估预留空间，不要因占位图不是最终素材而报错。素材说明："
        + json.dumps([b.model_dump() for b in plan.briefs], ensure_ascii=False),
    )
    result = _finish(
        out, spec, [*placement_issues, *issues, *findings], notes, "layout"
    )
    index = out / "index.html"
    section = (
        "<h2>待生成插画说明</h2><p>当前图片为占位图，审核通过后按以下说明生成正式插画。</p><ul>"
        + "".join(
            "<li><strong>" + escape(b.id) + "</strong>: " + escape(b.prompt) + "</li>"
            for b in plan.briefs
            if b.id in used
        )
        + "</ul>"
    )
    index.write_text(
        index.read_text(encoding="utf-8").replace("</body>", section + "</body>"),
        encoding="utf-8",
    )
    result.update(
        spec=spec.model_dump(mode="json"),
        art_briefs=[b.model_dump() for b in plan.briefs],
        copy_sha256=_digest(copy_bundle),
        dependencies=_dependencies(spec, refs),
    )
    result["layout_sha256"] = _digest(
        {
            "spec": result["spec"],
            "art_briefs": result["art_briefs"],
            "copy_sha256": result["copy_sha256"],
            "dependencies": result["dependencies"],
        }
    )
    return result


def _art_prompt(brief, feedback):
    prompt = (
        "Standalone illustration only. No text, lettering, numbers, logos, watermarks or page layout. "
        + brief.prompt
    )
    if feedback:
        prompt += "\nRevision feedback: " + json.dumps(
            _public_feedback(feedback), ensure_ascii=False
        )
    return prompt


def _generate_art(brief, out, feedback, width, height):
    prompt = _art_prompt(brief, feedback)
    ratios = {
        "1:1": 1,
        "2:3": 2 / 3,
        "3:2": 3 / 2,
        "3:4": 3 / 4,
        "4:3": 4 / 3,
        "9:16": 9 / 16,
        "16:9": 16 / 9,
        "21:9": 21 / 9,
    }
    ratio = min(ratios, key=lambda key: abs(math.log(ratios[key] / (width / height))))
    request = ImageGenerationRequest(
        prompt=prompt,
        negative_constraints=("text", "lettering", "watermark", "logo"),
        width=width,
        height=height,
        aspect_ratio=ratio,
        prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
    )
    provider = GeminiImageGenerationProvider(
        client=genai.Client(api_key=os.environ["GEMINI_API_KEY"]),
        model=os.environ.get("GEMINI_VISUAL_MODEL") or GEMINI_VISUAL_MODEL,
    )
    return provider.generate(request, out)


def render_final(copy_bundle, layout_bundle, out: Path, feedback=None) -> dict:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    source, draft = _inputs(copy_bundle)
    if _digest(copy_bundle) != layout_bundle.get("copy_sha256"):
        raise ValueError("Approved copy changed since layout")
    seal = {
        k: layout_bundle[k]
        for k in ("spec", "art_briefs", "copy_sha256", "dependencies")
    }
    if _digest(seal) != layout_bundle.get("layout_sha256"):
        raise ValueError("Approved layout changed")
    if layout_bundle.get("status") != "ready" or layout_bundle.get("qa", {}).get(
        "issues"
    ):
        raise ValueError("Layout has unresolved QA issues")
    spec = CarouselLayoutSpec.model_validate(layout_bundle["spec"])
    briefs = [ArtBrief.model_validate(b) for b in layout_bundle["art_briefs"]]
    ids = [b.id for b in briefs]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate art IDs")
    refs = references()
    spec.check_inputs(source, refs, ids)
    if _dependencies(spec, refs) != layout_bundle["dependencies"]:
        raise ValueError("Approved reference or font bytes changed")
    # Rebind to the approved copy so a modified spec can never change its words.
    from src.editorial.layout import Design, bind

    design = Design.model_validate(
        {
            "pages": [
                {
                    "id": p.id,
                    "background": p.background,
                    "groups": [
                        g.model_dump(exclude={"elements"})
                        | {
                            "elements": [
                                e.model_dump(
                                    include={
                                        "id",
                                        "font_id",
                                        "size",
                                        "weight",
                                        "line_height",
                                        "align",
                                        "color",
                                        "space_before",
                                        "layer",
                                        "asset_id",
                                        "height",
                                    }
                                )
                                for e in g.elements
                            ]
                        }
                        for g in p.groups
                    ],
                }
                for p in spec.pages
            ]
        }
    )
    if bind(draft, design, source, refs, ids) != spec:
        raise ValueError("Layout does not match approved copy")
    geometry = {}
    for page in spec.pages:
        for group in page.groups:
            for element in group.elements:
                if element.asset_id:
                    if element.asset_id in geometry:
                        raise ValueError(
                            "Each illustration must have an independent asset ID"
                        )
                    width = group.width - 2 * group.padding - (6 if group.accent else 0)
                    if width <= 0:
                        raise ValueError("Illustration has no usable width")
                    geometry[element.asset_id] = (width, element.height)
    used = set(geometry)
    if not used:
        raise ValueError("At least one illustration must be placed")
    assets, provenance = {}, {}
    for brief in briefs:
        if brief.id not in used:
            continue
        generated = _generate_art(brief, out / "assets", feedback, *geometry[brief.id])
        data = Path(generated.path).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != generated.sha256 or digest != generated.response_sha256:
            raise ValueError("Generated asset hash mismatch")
        assets[brief.id] = Path(generated.path)
        provenance[brief.id] = {
            **generated.internal_provenance,
            "sha256": digest,
            "path": str(Path(generated.path).relative_to(out)),
            "brief": brief.prompt,
            "prompt": _art_prompt(brief, feedback),
            "negative_constraints": ["text", "lettering", "watermark", "logo"],
            "geometry": list(geometry[brief.id]),
            "feedback": _public_feedback(feedback),
        }
    write_json(out / "spec.json", spec.model_dump(mode="json"))
    issues = render(spec, assets, out)
    model = _model(out)
    notes, findings = inspect(model, spec, out, source, refs, draft, "")
    findings.extend(_art_review(model, spec, out, assets))
    result = _finish(out, spec, [*issues, *findings], notes, "final", provenance)
    result["dependencies"] = layout_bundle["dependencies"]
    result["copy_sha256"] = layout_bundle["copy_sha256"]
    result["layout_sha256"] = layout_bundle["layout_sha256"]
    result["file_sha256"] = {
        path: hashlib.sha256((out / path).read_bytes()).hexdigest()
        for path in [*result["pages"], result["contact_sheet"]]
    }
    write_json(out / "manifest.json", result)
    return result
