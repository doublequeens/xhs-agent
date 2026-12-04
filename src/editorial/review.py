"""Review actual page PNGs, phone views and the set, plus editorial entailment."""

from typing import Literal
from pydantic import Field
from src.editorial.workflow import Data


class Finding(Data):
    layer: Literal["copy", "layout"]
    page_id: str
    element_id: str
    message: str = Field(min_length=1)
    repair: str = Field(min_length=1)


class Observation(Data):
    page_id: str
    element_id: str
    observation: str = Field(min_length=2)


class Verdict(Data):
    observations: list[Observation] = Field(min_length=1)
    issues: list[Finding]


def inspect(model, spec, out, source, refs, draft, brief):
    issues = []
    notes = []
    for start in range(0, len(spec.pages), 3):
        batch = spec.pages[start : start + 3]
        pics = [
            ("reference/" + spec.style.reference_id, refs[spec.style.reference_id]),
            ("whole carousel", out / "contact-sheet.png"),
        ]
        for p in batch:
            pics.extend(
                [
                    (f"{p.id}/actual PNG", out / "pages" / f"{p.id}.png"),
                    (f"{p.id}/360px", out / "mobile" / f"{p.id}.png"),
                ]
            )
        ctx = {
            "article": source,
            "approved_copy": draft.model_dump(),
            "brief": brief,
            "inspect_page_ids": [p.id for p in batch],
            "layouts": [p.model_dump() for p in batch],
            "scope": "Return observations for EVERY inspect_page_id. Use actual element IDs on that page. For missing content name the nearest affected element. Judge missing critical facts across the whole approved copy, not merely this batch.",
        }
        ids = {
            p.id: {key for g in p.groups for key in (g.id, *(e.id for e in g.elements))}
            for p in batch
        }
        ctx["valid_dom_ids"] = {k: sorted(v) for k, v in ids.items()}
        for attempt in range(3):
            verdict = model.ask("review", "review.txt", ctx, pics, Verdict)
            checks = [*verdict.issues, *verdict.observations]
            missing = set(ids) - {o.page_id for o in verdict.observations}
            invalid = [
                (c.page_id, c.element_id)
                for c in checks
                if c.element_id not in ids.get(c.page_id, ())
            ]
            if not missing and not invalid:
                break
            ctx = {
                **ctx,
                "fix_report": {
                    "missing_pages": sorted(missing),
                    "invalid_anchors": invalid,
                    "instruction": "Replace each invalid anchor with one DOM ID on that page. Multiple IDs in one field are invalid.",
                },
            }
        else:
            raise ValueError(
                f"Unverified review anchors: missing {sorted(missing)}, invalid {invalid}"
            )
        notes.extend(o.model_dump() for o in verdict.observations)
        issues.extend(i.model_dump() for i in verdict.issues)
    return notes, issues
