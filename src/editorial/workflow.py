"""Local editorial workflow. Original line IDs are citations, never a layout mechanism."""

from __future__ import annotations
import json
import re
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from src.editorial.spec import Style


class Data(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CopyItem(Data):
    id: str
    kind: Literal["title", "heading", "text", "item"]
    text: str
    source_refs: list[str] = Field(min_length=1)


class CopyPage(Data):
    id: str
    task: str
    items: list[CopyItem] = Field(min_length=1)


class CopyDraft(Style):
    publish_title: str
    title_refs: list[str] = Field(min_length=1)
    pages: list[CopyPage] = Field(min_length=1)


def paragraphs(article):
    return {
        f"s{i}": s
        for i, s in enumerate((v.strip() for v in article.splitlines() if v.strip()), 1)
    }


def copy_errors(draft, source, refs):
    errors = []
    if draft.reference_id not in refs or not set(draft.title_refs) <= source.keys():
        errors.append("Use known style reference and publication title citations.")
    if not draft.publish_title.strip() or len(draft.publish_title) > 20:
        errors.append(
            "Rewrite publication title as a complete title of <=20 characters."
        )
    ids = set()
    for page in draft.pages:
        for ident in [page.id, *(e.id for e in page.items)]:
            if (
                not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}", ident)
                or ident in ids
            ):
                errors.append(f"Use unique safe ID for {ident!r}.")
            ids.add(ident)
        for e in page.items:
            if not e.text.strip() or not set(e.source_refs) <= source.keys():
                errors.append(f"{e.id}: blank copy or invalid original citation.")
    titles = [e for e in draft.pages[0].items if e.kind == "title"]
    if len(titles) != 1 or titles[0].text.rstrip().endswith(
        ("→", "：", ":", "、", "，")
    ):
        errors.append("Rewrite one complete cover title; no hanging punctuation.")
    if titles and re.sub(r"\s+", "", titles[0].text) == re.sub(
        r"\s+", "", draft.publish_title
    ):
        errors.append(
            "Write the publication title independently of the cover headline."
        )
    if len({e.text.strip() for e in draft.pages[0].items}) != len(draft.pages[0].items):
        errors.append("Remove duplicate cover text.")
    return errors


def changes(first, second):
    return first.model_dump() != second.model_dump()


def initial_kind(issues):
    return "copy" if any(i["layer"] == "copy" for i in issues) else "layout"


def references():
    root = Path(__file__).resolve().parents[2]
    items = json.loads((root / "assets/visual-families/manifest.json").read_text())[
        "families"
    ]
    return {v["family"]: root / v["reference_image_paths"][0] for v in items}


def choose_style(model, source, refs, assets, brief):
    images = [("reference/" + key, path) for key, path in refs.items()]
    images.extend(("asset/" + key, path) for key, path in assets.items())
    ctx = {
        "article": source,
        "references": list(refs),
        "assets": list(assets),
        "brief": brief,
    }
    for _ in range(2):
        style = model.ask("style", "style.txt", ctx, images, Style)
        if style.reference_id in refs:
            return style
        ctx["correct"] = "Select exactly one of the supplied reference IDs."
    raise ValueError("Style selection referenced an unknown image.")


def edit(model, source, refs, assets, brief, feedback=None, images=(), *, style):
    inputs = {
        "article": source,
        "references": list(refs),
        "available_art": list(assets),
        "editorial_brief": brief,
        "revision": feedback,
        "style": style.model_dump(),
    }
    pics = [
        *(("reference/" + k, p) for k, p in refs.items()),
        *(("asset/" + k, p) for k, p in assets.items()),
        *images,
    ]
    for _ in range(3):
        draft = model.ask("editor", "editor.txt", inputs, pics, CopyDraft)
        # Style is already approved by the preceding art direction step.
        draft = draft.model_copy(update=style.model_dump())
        errors = copy_errors(draft, source, refs)
        if not errors:
            return draft
        inputs = {**inputs, "rejected_copy": draft.model_dump(), "correct": errors}
    raise ValueError(f"Unresolved editorial contract: {errors}")
