"""Create a new review candidate from specific editorial feedback and existing pixel evidence."""

from pydantic import Field
from src.editorial.workflow import Data, copy_errors


class Correction(Data):
    id: str
    text: str
    source_refs: list[str] = Field(min_length=1)


class Corrections(Data):
    edits: list[Correction] = Field(min_length=1)


def apply_corrections(draft, edits, requested, source, refs):
    fixed = draft.model_copy(deep=True)
    items = {e.id: e for page in fixed.pages for e in page.items}
    if (
        len(edits) != len(requested)
        or {e.id for e in edits} != set(requested)
        or set(requested) - items.keys()
    ):
        raise ValueError(
            "Copy corrections must match the requested element IDs exactly"
        )
    for change in edits:
        if change.text == items[change.id].text:
            raise ValueError("An editorial correction left the flagged text unchanged")
        items[change.id].text = change.text
        items[change.id].source_refs = change.source_refs
    problems = copy_errors(fixed, source, refs)
    if problems:
        raise ValueError(str(problems))
    return fixed


def amend(model, base, spec, draft, source, refs, notes):
    if (
        not isinstance(notes, dict)
        or not notes
        or any(not isinstance(v, str) or not v.strip() for v in notes.values())
    ):
        raise ValueError(
            "Feedback must map existing text element IDs to nonempty review comments."
        )
    pages = [p.id for p in draft.pages if any(e.id in notes for e in p.items)]
    known = {e.id for p in draft.pages for e in p.items}
    if set(notes) - known:
        raise ValueError("Feedback referenced unknown text")
    images = [("previous/contact", base / "contact-sheet.png")]
    for pid in pages:
        images.extend(
            [
                (pid + "/actual PNG", base / "pages" / f"{pid}.png"),
                (pid + "/mobile", base / "mobile" / f"{pid}.png"),
            ]
        )
    ctx = {
        "source": source,
        "copy": draft.model_dump(),
        "layout": spec.model_dump(),
        "feedback": notes,
    }
    for _ in range(2):
        corrections = model.ask("copy-amend", "amend.txt", ctx, images, Corrections)
        try:
            fixed = apply_corrections(draft, corrections.edits, notes, source, refs)
            break
        except ValueError as error:
            ctx["correction_error"] = str(error)
    else:
        raise ValueError("Could not bind editorial corrections to their source.")
    edited = {e.id: e for p in fixed.pages for e in p.items}
    raw = spec.model_dump()
    for page in raw["pages"]:
        for group in page["groups"]:
            for element in group["elements"]:
                if element["id"] in notes:
                    item = edited[element["id"]]
                    element.update(text=item.text, source_refs=item.source_refs)
    return type(spec).model_validate(raw), fixed
