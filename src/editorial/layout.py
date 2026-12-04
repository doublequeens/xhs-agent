"""Model-authored geometry joined to reviewed words by explicit element ID."""

from typing import Literal
from pydantic import Field
from src.editorial.spec import CarouselLayoutSpec, Style
from src.editorial.workflow import Data


class Placement(Data):
    id: str
    font_id: Literal["sans", "serif", "bold"] = "sans"
    size: int = 40
    weight: int = 400
    line_height: float = 1.3
    align: Literal["left", "center", "right"] = "left"
    color: str = "#111111"
    space_before: int = 0
    layer: int = 0
    asset_id: str | None = None
    height: int | None = None


class DesignedGroup(Data):
    id: str
    kind: Literal["stack", "step", "checklist"]
    x: int
    y: int
    width: int
    gap: int
    padding: int = 0
    background: str | None = None
    accent: str | None = None
    radius: int = 0
    elements: list[Placement] = Field(min_length=1)


class DesignedPage(Data):
    id: str
    background: str
    groups: list[DesignedGroup] = Field(min_length=1)


class Design(Data):
    pages: list[DesignedPage] = Field(min_length=1)


def bind(draft, design, source, refs, assets):
    if [p.id for p in draft.pages] != [p.id for p in design.pages]:
        raise ValueError("Restore the approved page IDs in exact order.")
    pages = []
    copy = {p.id: p for p in draft.pages}
    for page in design.pages:
        approved = copy[page.id]
        items = {e.id: e for e in approved.items}
        placed = []
        groups = []
        for group in page.groups:
            elements = []
            for e in group.elements:
                if e.asset_id is not None:
                    if e.id in items:
                        raise ValueError(f"{e.id}: image must have its own element ID")
                    elements.append({**e.model_dump(), "kind": "image"})
                elif e.id in items:
                    elements.append({**e.model_dump(), **items[e.id].model_dump()})
                    placed.append(e.id)
                else:
                    raise ValueError(f"{page.id}: unknown text ID {e.id}")
            groups.append(
                {**group.model_dump(exclude={"elements"}), "elements": elements}
            )
        if placed != list(items):
            raise ValueError(f"{page.id}: ordered text elements must be {list(items)}")
        pages.append(
            {
                "id": page.id,
                "task": approved.task,
                "background": page.background,
                "groups": groups,
            }
        )
    spec = CarouselLayoutSpec.model_validate(
        {
            "style": {k: getattr(draft, k) for k in Style.model_fields},
            "publish_title": draft.publish_title,
            "pages": pages,
        }
    )
    spec.check_inputs(source, refs, assets)
    return spec


def design_pages(model, draft, source, refs, assets, feedback, images):
    ctx = {
        "article": source,
        "approved_copy": draft.model_dump(),
        "art_ids": list(assets),
        "geometry": "Place existing text using exact IDs; every image gets its own globally unique id, asset_id and height. x/y/width in CSS pixels. group padding shrinks usable text width. Use only #RRGGBB colors. Width+x <=1080. Allowed weights: 400,500,600,700,800,900. No text less than 30px.",
        "prior_review": feedback,
    }
    pics = [
        ("reference/" + draft.reference_id, refs[draft.reference_id]),
        *(("asset/" + k, p) for k, p in assets.items()),
        *images,
    ]
    for _ in range(3):
        value = model.ask("design", "design.txt", ctx, pics, Design)
        try:
            return bind(draft, value, source, refs, assets)
        except ValueError as exc:
            ctx = {
                **ctx,
                "rejected_design": value.model_dump(),
                "contract_error": str(exc)[:4000],
            }
    raise ValueError("Design failed validation: " + ctx["contract_error"])
