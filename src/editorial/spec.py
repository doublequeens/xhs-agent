"""Pure, validated input contract for the editorial carousel renderer.

Coordinates and font sizes are CSS pixels on a 1080 x 1440 canvas. Text is
kept verbatim: wrapping and overflow detection are the renderer's responsibility.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

NonEmpty = Annotated[str, Field(min_length=1, max_length=500, pattern=r".*\S.*")]
Identifier = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Style(ContractModel):
    reference_id: Identifier
    hierarchy: NonEmpty
    alignment: NonEmpty
    focus: NonEmpty
    whitespace: NonEmpty
    image_ratio: NonEmpty
    rhythm: NonEmpty


class Element(ContractModel):
    id: Identifier
    kind: Literal["title", "heading", "text", "item", "image"]
    text: str = Field(default="", max_length=4000)
    source_refs: list[Identifier] = Field(default_factory=list, max_length=32)
    asset_id: Identifier | None = None
    height: int | None = Field(
        default=None,
        ge=1,
        le=1440,
        description="Image height in CSS pixels; required for image elements.",
    )
    font_id: Literal["sans", "serif", "bold"] = "sans"
    size: int = Field(default=40, ge=30, le=240)
    weight: Literal[400, 500, 600, 700, 800, 900] = 400
    line_height: float = Field(default=1.3, ge=1.0, le=2.5)
    align: Literal["left", "center", "right"] = "left"
    color: Color = "#111111"
    space_before: int = Field(default=0, ge=0, le=500)
    layer: int = Field(default=0, ge=0, le=10)

    @model_validator(mode="after")
    def validate_content(self):
        if self.kind == "image":
            if self.asset_id is None or self.height is None:
                raise ValueError("image requires asset_id and height")
            if self.text or self.source_refs:
                raise ValueError("image cannot contain text or source_refs")
        else:
            if not self.text.strip() or not self.source_refs:
                raise ValueError("text elements require display text and source_refs")
            if self.asset_id is not None or self.height is not None:
                raise ValueError("text elements cannot have asset_id or image height")
        return self


class Group(ContractModel):
    id: Identifier
    kind: Literal["stack", "step", "checklist"]
    x: int = Field(ge=0, lt=1080)
    y: int = Field(ge=0, lt=1440)
    width: int = Field(gt=0, le=1080)
    gap: int = Field(ge=0, le=500)
    padding: int = Field(default=0, ge=0, le=100)
    background: Color | None = None
    radius: int = Field(default=0, ge=0, le=100)
    accent: Color | None = None
    elements: list[Element] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.x + self.width > 1080:
            raise ValueError("group exceeds canvas width")
        return self


class Page(ContractModel):
    id: Identifier
    task: NonEmpty
    background: Color
    groups: list[Group] = Field(min_length=1, max_length=40)


class CarouselLayoutSpec(ContractModel):
    style: Style
    publish_title: NonEmpty
    pages: list[Page] = Field(min_length=1, max_length=18)

    @model_validator(mode="after")
    def unique_ids(self):
        for name, ids in (
            ("page", [p.id for p in self.pages]),
            ("group", [g.id for p in self.pages for g in p.groups]),
            (
                "element",
                [e.id for p in self.pages for g in p.groups for e in g.elements],
            ),
        ):
            if len(ids) != len(set(ids)):
                raise ValueError(f"duplicate {name} id")
        return self

    def check_inputs(self, source_ids, reference_ids, asset_ids) -> None:
        """Reject references not present in the caller's approved input sets."""
        if self.style.reference_id not in reference_ids:
            raise ValueError(f"unknown reference_id: {self.style.reference_id}")
        for page in self.pages:
            for group in page.groups:
                for element in group.elements:
                    unknown = set(element.source_refs) - set(source_ids)
                    if unknown:
                        raise ValueError(f"unknown source_refs: {sorted(unknown)}")
                    if (
                        element.asset_id is not None
                        and element.asset_id not in asset_ids
                    ):
                        raise ValueError(f"unknown asset_id: {element.asset_id}")

    def edited_copy(self) -> dict:
        """Return editable JSON-compatible data, including each text source."""
        return self.model_dump(mode="json")
