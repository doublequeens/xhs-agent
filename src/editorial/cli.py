"""Run an isolated, local-only editorial carousel job and review its evidence."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
from dotenv import load_dotenv
from PIL import Image
from src.editorial.gallery import gallery
from src.editorial.layout import design_pages
from src.editorial.model import Gemini, write_json
from src.editorial.render import render
from src.editorial.review import inspect
from src.editorial.spec import Style
from src.editorial.workflow import (
    CopyDraft,
    choose_style,
    copy_errors,
    edit,
    initial_kind,
    paragraphs,
    references,
)


def media_files(args):
    assets = {}
    for pair in [*args.asset, *getattr(args, "draft_asset", [])]:
        key, sep, path = pair.partition("=")
        if not sep or not key or key in assets:
            raise ValueError("--asset requires a unique id=local-image path")
        p = Path(path).resolve(strict=True)
        with Image.open(p) as im:
            if im.format not in ("PNG", "JPEG", "WEBP"):
                raise ValueError(f"{key}: supply a finished raster illustration")
            im.verify()
        assets[key] = p
    return assets


def show_images(directory, spec, issues):
    affected = {i.get("page_id") for i in issues}
    return [
        ("previous/contact", directory / "contact-sheet.png"),
        *(
            (f"previous/{p.id}/actual PNG", directory / "pages" / f"{p.id}.png")
            for p in spec.pages
            if p.id in affected
        ),
        *(
            (f"previous/{p.id}/360px", directory / "mobile" / f"{p.id}.png")
            for p in spec.pages
        ),
    ]


def run(args):
    load_dotenv(args.env_file)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = paragraphs(args.article.read_text(encoding="utf-8"))
    if not source:
        raise ValueError("Empty article")
    refs = references()
    assets = media_files(args)
    placeholders = {pair.partition("=")[0] for pair in getattr(args, "draft_asset", [])}
    placeholders.update(k for k, p in assets.items() if "placeholder" in p.stem.lower())
    model_name = (
        args.model or os.environ.get("GEMINI_AUTHORING_MODEL") or "gemini-flash-latest"
    )

    def digest(p):
        return sha256(p.read_bytes()).hexdigest()

    identity = {
        "source": source,
        "references": {k: digest(p) for k, p in refs.items()},
        "assets": {k: digest(p) for k, p in assets.items()},
        "scale": args.scale,
        "draft_assets": sorted(placeholders),
        "brief": args.brief,
        "model": model_name,
        "max_revisions": args.max_revisions,
        "approved_copy": digest(args.approved_copy) if args.approved_copy else None,
        "prompts": {
            p.name: digest(p)
            for p in sorted((Path(__file__).parent / "prompts/v1").glob("*.txt"))
        },
    }
    identity_file = out / "input.json"
    if identity_file.exists() and json.loads(identity_file.read_text()) != identity:
        raise ValueError(
            "Output directory belongs to different inputs. Choose a new --out."
        )
    write_json(identity_file, identity)
    model = Gemini(model_name, out / "requests")
    feedback = None
    screenshots = []
    target = "copy"
    draft = None
    previous = None
    result = None
    status = "待人工审稿"
    complete_rounds = []
    baseline = list(sorted(args.compare.glob("*.png"))) if args.compare else []
    if args.approved_copy:
        draft = CopyDraft.model_validate_json(args.approved_copy.read_bytes())
        problems = copy_errors(draft, source, refs)
        if problems:
            raise ValueError(str(problems))
        target = "layout"
    try:
        style = (
            Style.model_validate({k: getattr(draft, k) for k in Style.model_fields})
            if draft
            else choose_style(model, source, refs, assets, args.brief)
        )
        write_json(out / "style.json", style.model_dump())
        if getattr(args, "edit_only", False):
            if draft is None:
                draft = edit(model, source, refs, assets, args.brief, style=style)
            write_json(out / "copy.json", draft.model_dump())
            print("待审文案", out / "copy.json")
            return 0
        for i in range(args.max_revisions + 1):
            current = out / "rounds" / f"{i+1:02d}"
            current.mkdir(parents=True, exist_ok=True)
            print(f"Round {i+1}: {target}", flush=True)
            if target == "copy":
                draft = edit(
                    model,
                    source,
                    refs,
                    assets,
                    args.brief,
                    feedback,
                    screenshots,
                    style=style,
                )
            write_json(current / "copy.json", draft.model_dump())
            spec = design_pages(
                model, draft, source, refs, assets, feedback, screenshots
            )
            write_json(current / "spec.json", spec.model_dump(mode="json"))
            issues = render(spec, assets, current, args.scale)
            previous = current
            used = {
                e.asset_id
                for p in spec.pages
                for g in p.groups
                for e in g.elements
                if e.asset_id
            }
            draft_images = sorted(used & placeholders)
            write_json(
                current / "browser-qa.json",
                {"issues": issues, "draft_assets": draft_images},
            )
            notes, findings = inspect(
                model, spec, current, source, refs, draft, args.brief
            )
            issues = [*issues, *findings]
            result = {
                "round": i + 1,
                "observations": notes,
                "issues": issues,
                "model": model_name,
                "actual_page_count": len(spec.pages),
            }
            write_json(current / "qa.json", result)
            complete_rounds.append(
                {"round": i + 1, "issue_count": len(issues), "layer": target}
            )
            if draft_images or any(v["layer"] == "asset" for v in issues):
                status = "草稿 · 素材需替换后重新渲染"
                result["issues"].append(
                    {"layer": "asset", "message": "正式素材未就绪", "ids": draft_images}
                )
                break
            if not issues:
                status = "自动检查与视觉评审通过 · 待人工确认"
                break
            target = initial_kind(issues)
            if target == "copy" and args.approved_copy:
                status = "待人工审稿 · 已批准的文案需要重新确认"
                break
            feedback = {
                "findings": issues,
                "prior_layout": spec.model_dump(),
                "prior_copy": draft.model_dump(),
            }
            if (current / "dom.json").exists():
                feedback["actual_dom"] = json.loads((current / "dom.json").read_text())
            screenshots = show_images(current, spec, issues)
    except Exception as exc:
        # Keep the last actually rendered candidate reviewable after a failed revision or model call.
        status = "待人工审稿 · 本轮执行中断"
        result = {
            "error_type": type(exc).__name__,
            "detail": str(exc)[:1600],
            "completed_rounds": complete_rounds,
        }
        if isinstance(exc, KeyError):
            result["detail"] = "Missing input or model configuration"
        write_json(out / "qa.json", result)
        if previous is None:
            gallery(out, baseline, status)
            raise
        finalize(out, previous, baseline, status, result, complete_rounds)
        raise
    finalize(out, previous, baseline, status, result, complete_rounds)
    print(out / "index.html", status, flush=True)
    return 0 if not result["issues"] else 2


def finalize(out, current, baseline, status, result, rounds):
    for name in (
        "copy.json",
        "spec.json",
        "dom.json",
        "browser-qa.json",
        "contact-sheet.png",
    ):
        if (current / name).is_file():
            shutil.copyfile(current / name, out / name)
    for folder in ("pages", "mobile"):
        destination = out / folder
        # These are generated mirrors of a retained immutable round.
        destination.mkdir(exist_ok=True)
        for file in (current / folder).iterdir():
            if file.is_file():
                shutil.copyfile(file, destination / file.name)
    write_json(
        out / "qa.json",
        {
            **result,
            "status": status,
            "rounds": rounds,
            "selected": str(current.relative_to(out)),
        },
    )
    gallery(out, baseline, status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--article", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--edit-only",
        action="store_true",
        help="Stop after writing the editable copy and selected style",
    )
    parser.add_argument(
        "--draft-asset",
        action="append",
        default=[],
        metavar="ID=PNG",
        help="Placeholder; any page set using it stays a draft",
    )
    parser.add_argument("--asset", action="append", default=[], metavar="ID=PNG")
    parser.add_argument(
        "--compare", type=Path, help="Directory of old PNGs in filename reading order"
    )
    parser.add_argument("--scale", choices=[1, 2], type=int, default=1)
    parser.add_argument("--max-revisions", type=int, choices=range(5), default=2)
    parser.add_argument("--model")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument(
        "--approved-copy",
        type=Path,
        help="Human-approved copy.json; corrections to words require new approval",
    )
    parser.add_argument("--brief", default="")
    return run(parser.parse_args())


if __name__ == "__main__":
    sys.exit(main())
