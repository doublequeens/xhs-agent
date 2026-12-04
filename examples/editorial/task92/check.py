"""Case-specific structural review; semantic equivalence requires human review.

Usage: python examples/editorial/task92/check.py OUTPUT_DIRECTORY
Reads spec.json and rendered pages/<id>.html. Never changes the output.
"""

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import re


class DOM(HTMLParser):
    def __init__(self):
        super().__init__()
        self.group = None
        self.current = None
        self.items = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "section" and "data-group" in attrs:
            self.group = attrs["data-group"]
        if "data-element" in attrs and tag != "img":
            self.current = {
                "id": attrs["data-element"],
                "group": self.group,
                "text": "",
            }
            self.items.append(self.current)

    def handle_data(self, data):
        if self.current is not None:
            self.current["text"] += data

    def handle_endtag(self, tag):
        if tag == "div" and self.current is not None:
            self.current = None
        if tag == "section":
            self.group = None


def check(out: Path):
    spec = json.loads((out / "spec.json").read_text(encoding="utf-8"))
    errors = []
    pages = spec["pages"]
    entries = []
    for page in pages:
        pid = page["id"]
        if Path(pid).name != pid or pid in ("", ".", ".."):
            raise ValueError("invalid page ID")
        dom = DOM()
        dom.feed((out / "pages" / f"{pid}.html").read_text(encoding="utf-8"))
        expected = [
            (group["id"], e)
            for group in page["groups"]
            for e in group["elements"]
            if e["kind"] != "image"
        ]
        if [(group, e["id"], e["text"]) for group, e in expected] != [
            (e["group"], e["id"], e["text"]) for e in dom.items
        ]:
            errors.append(f"{pid}: DOM text, order or group differs from spec")
        for group, e in expected:
            entries.append({"page": pid, "group": group, **e})

    cover = [e for e in entries if e["page"] == pages[0]["id"]]
    titles = [e["text"].strip() for e in cover if e["kind"] == "title"]
    if len(titles) != 1 or re.search(
        r"(?:→|[-—:：，、]|以及|或者|然后|从|到|和|与|及|转)$",
        titles[0] if titles else "",
    ):
        errors.append("cover needs one complete title without a hanging connective")
    normalized = [
        re.sub(r"[\s\W_]+", "", e["text"]) for e in cover if e["text"].strip()
    ]
    title_normalized = re.sub(r"[\s\W_]+", "", titles[0]) if len(titles) == 1 else ""
    if len(normalized) != len(set(normalized)) or (
        title_normalized
        and sum(text.count(title_normalized) for text in normalized) > 1
    ):
        errors.append("cover repeats text")

    for number, action, detail in ((3, "s11", "s12"), (4, "s13", "s14")):
        groups = {}
        for e in entries:
            groups.setdefault((e["page"], e["group"]), set()).update(
                e.get("source_refs", [])
            )
        if not any({action, detail} <= refs for refs in groups.values()):
            errors.append(f"step {number} action and explanation must share a group")

    numerals = "①②③④⑤"
    candidates = []
    for page in pages:
        items = [e for e in entries if e["page"] == page["id"]]
        numbered = [e for e in items if e["text"].lstrip()[:1] in list(numerals)]
        if [e["text"].lstrip()[0] for e in numbered] != list(numerals):
            continue
        # A checklist may cite the original action or its recap. Its title may
        # also cite the five-minute qualification, independently of list order.
        if all(
            set(e["source_refs"]).intersection({f"s{18+i}", f"s{7+2*i}", f"s{8+2*i}"})
            for i, e in enumerate(numbered)
        ):
            prose = [
                e
                for e in items
                if e not in numbered and e["kind"] not in ("heading", "title")
            ]
            if all(set(e["source_refs"]) <= {"s6", "s17", "s23", "s24"} for e in prose):
                candidates.append(page["id"])
    if len(candidates) != 1:
        errors.append(
            "need one standalone checklist page with the five source entries in order"
        )
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    errors = check(args.out)
    for error in errors:
        print("FAIL:", error)
    if not errors:
        print(
            "Structural checks passed; human review required for cover meaning, accurate step associations, checklist wording and legibility."
        )
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
