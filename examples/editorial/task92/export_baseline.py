"""Extract layout review PNGs in the original HTML review order."""

import argparse
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
import re


class ReviewImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.pages = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.pages.append(dict(attrs)["src"])


def export(index, out):
    reader = ReviewImages()
    reader.feed(index.read_text(encoding="utf-8"))
    if len(reader.pages) != 9:
        raise ValueError("Expected the nine revision 4 review pages")
    verified = []
    for name in reader.pages:
        match = re.fullmatch(r"layout-page-([0-9a-f]{64})\.png", name)
        if not match:
            raise ValueError("Unexpected baseline image name")
        raw = (index.parent / name).read_bytes()
        if sha256(raw).hexdigest() != match[1]:
            raise ValueError("Baseline PNG differs from its original hash")
        verified.append(raw)
    out.mkdir(parents=True, exist_ok=True)
    for i, raw in enumerate(verified, 1):
        dest = out / f"{i:02d}.png"
        if dest.exists() and dest.read_bytes() != raw:
            raise ValueError(f"Existing baseline differs: {dest}")
        if not dest.exists():
            dest.write_bytes(raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    export(args.index, args.out)
