"""Render a frozen local design; optionally repeat the visual review on those exact images."""

import argparse
import json
from pathlib import Path
from src.editorial.amend import amend
from src.editorial.cli import media_files
from src.editorial.gallery import gallery
from src.editorial.model import Gemini, write_json
from src.editorial.review import inspect
from dotenv import load_dotenv
from src.editorial.render import render
from src.editorial.spec import CarouselLayoutSpec
from src.editorial.workflow import CopyDraft, copy_errors, references
from hashlib import sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--asset", action="append", default=[], metavar="ID=PNG")
    parser.add_argument("--scale", type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--review",
        action="store_true",
        help="Submit the actual new PNGs for visual and factual review",
    )
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument(
        "--copy-feedback",
        type=Path,
        help="JSON mapping of text element IDs to review comments. Creates a new model-edited candidate and runs the visual review.",
    )
    args = parser.parse_args()
    base = args.package
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("--out must be a new or empty directory")
    source = json.loads((base / "input.json").read_text())
    spec = CarouselLayoutSpec.model_validate_json((base / "spec.json").read_bytes())
    copy = CopyDraft.model_validate_json((base / "copy.json").read_bytes())
    assets = media_files(args)
    for k, path in assets.items():
        if sha256(path.read_bytes()).hexdigest() != source["assets"].get(k):
            parser.error(f"Asset bytes differ for {k}")
    spec.check_inputs(source["source"], source["references"], assets)
    page_text = [
        (
            p.id,
            [
                (e.id, e.kind, e.text, e.source_refs)
                for g in p.groups
                for e in g.elements
                if e.kind != "image"
            ],
        )
        for p in spec.pages
    ]
    expected = [
        (p.id, [(e.id, e.kind, e.text, e.source_refs) for e in p.items])
        for p in copy.pages
    ]
    if (
        page_text != expected
        or spec.style.model_dump()
        != {k: getattr(copy, k) for k in type(spec.style).model_fields}
        or spec.publish_title != copy.publish_title
        or copy_errors(copy, source["source"], source["references"])
    ):
        parser.error("Spec differs from the accepted editorial copy or references")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.copy_feedback:
        args.review = True
        load_dotenv(args.env_file)
        requested = json.loads(args.copy_feedback.read_text(encoding="utf-8"))
        editor = Gemini(source["model"], args.out / "requests")
        spec, copy = amend(
            editor, base, spec, copy, source["source"], source["references"], requested
        )
        spec.check_inputs(source["source"], source["references"], assets)
        write_json(
            args.out / "review-feedback.json",
            {
                "requested": requested,
                "parent_spec_sha256": sha256(
                    (base / "spec.json").read_bytes()
                ).hexdigest(),
            },
        )
    issues = render(spec, assets, args.out, args.scale)
    used = {
        e.asset_id
        for p in spec.pages
        for g in p.groups
        for e in g.elements
        if e.asset_id
    }
    draft = bool(used.intersection(source.get("draft_assets", [])))
    status = "草稿 · 含占位素材" if draft else "离线重绘 · 待人工审稿"
    write_json(args.out / "spec.json", spec.model_dump())
    write_json(args.out / "copy.json", copy.model_dump())
    write_json(args.out / "input.json", {**source, "scale": args.scale})
    write_json(args.out / "style.json", spec.style.model_dump())
    report = {
        "status": status,
        "browser_findings": issues,
        "issues": list(issues),
        "live_visual_review": False,
    }
    old = sorted(args.compare.glob("*.png")) if args.compare else []
    write_json(args.out / "qa.json", report)
    gallery(args.out, old, status)
    if args.review:
        refs = references()
        ref_id = spec.style.reference_id
        if (
            sha256(refs[ref_id].read_bytes()).hexdigest()
            != source["references"][ref_id]
        ):
            parser.error("Reference sheet changed since editorial approval")
        load_dotenv(args.env_file)
        model = Gemini(source["model"], args.out / "requests")
        observations, findings = inspect(
            model, spec, args.out, source["source"], refs, copy, source["brief"]
        )
        issues = [*issues, *findings]
        if not draft:
            status = (
                "待人工审稿 · 见逐项意见"
                if issues
                else "自动检查与视觉评审通过 · 待人工确认"
            )
        report.update(
            status=status,
            issues=issues,
            observations=observations,
            live_visual_review=True,
            model=source["model"],
        )
        write_json(args.out / "qa.json", report)
        gallery(args.out, old, status)
    print(args.out / "index.html")
    return 2 if issues or draft else 0


if __name__ == "__main__":
    raise SystemExit(main())
