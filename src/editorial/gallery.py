"""Build a local, read-only gallery for a rendered editorial case."""

from html import escape
import os
import json
from pathlib import Path
from urllib.parse import quote


def gallery(out: Path, old_pages: list[Path], status: str) -> Path:
    """Write an index for rendered pages, mobile previews and optional baselines."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    def url(path: Path) -> str:
        return quote(os.path.relpath(path.resolve(), out.resolve()), safe="/")

    def figures(
        paths: list[Path], label: str, targets: list[Path] | None = None
    ) -> str:
        if not paths:
            return '<p class="empty">暂无页面</p>'
        return "".join(
            f'<figure><a href="{url(targets[i - 1] if targets else path)}"><img src="{url(path)}" '
            f'alt="{escape(label)} {i}" loading="lazy"></a>'
            f"<figcaption>{escape(label)} {i}</figcaption></figure>"
            for i, path in enumerate(paths, 1)
        )

    spec_path = out / "spec.json"
    if spec_path.exists():
        page_ids = [
            page["id"]
            for page in json.loads(spec_path.read_text(encoding="utf-8"))["pages"]
        ]
        if any(
            not isinstance(pid, str) or Path(pid).name != pid or pid in ("", ".", "..")
            for pid in page_ids
        ):
            raise ValueError("Invalid page id in spec.json")
        pages = [
            out / "pages" / f"{pid}.png"
            for pid in page_ids
            if (out / "pages" / f"{pid}.png").is_file()
        ]
        mobile = [
            out / "mobile" / f"{pid}.png"
            for pid in page_ids
            if (out / "mobile" / f"{pid}.png").is_file()
            and (out / "pages" / f"{pid}.png").is_file()
        ]
    else:
        pages = sorted((out / "pages").glob("*.png"))
        mobile = [
            p
            for p in sorted((out / "mobile").glob("*.png"))
            if (out / "pages" / p.name).is_file()
        ]
    mobile_targets = [out / "pages" / p.name for p in mobile]
    previous = [Path(path) for path in old_pages if Path(path).is_file()]
    artifacts = [
        "article.txt",
        "copy.md",
        "copy.json",
        "spec.json",
        "style.json",
        "contact-sheet.png",
        "dom.json",
        "qa.json",
    ]
    links = "".join(
        f'<li><a href="{quote(name)}">{escape(name)}</a></li>'
        for name in artifacts
        if (out / name).is_file()
    )
    comparison = (
        f'<h2>新旧对比</h2><div class="comparison"><section><h3>新版本（{len(pages)} 页）</h3><div class="grid">{figures(pages, "新版本")}</div></section>'
        f'<section><h3>旧版本（{len(previous)} 页）</h3><div class="grid">{figures(previous, "旧版本")}</div></section></div>'
        if previous
        else f'<h2>成图（{len(pages)} 页）</h2><div class="grid">{figures(pages, "新版本")}</div>'
    )
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>图文排版预览</title><style>
*{{box-sizing:border-box}}body{{margin:0 auto;max-width:1400px;padding:24px;font:16px/1.5 system-ui,sans-serif;color:#24211f;background:#f6f4f1}}
h1,h2,h3{{line-height:1.2}}.status{{padding:12px;background:#fff}}.mobile{{display:flex;gap:16px;overflow-x:auto;align-items:start}}
.mobile figure{{width:360px;max-width:100%;flex:0 0 min(360px,100%)}}figure{{margin:0}}img{{display:block;width:100%;height:auto}}figcaption{{padding:8px 0}}
.comparison{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:16px}}
.empty{{color:#666}}@media(max-width:700px){{body{{padding:16px}}.comparison{{grid-template-columns:1fr}}}}
</style></head><body><h1>图文排版预览</h1><p class="status">状态：{escape(status)}</p>
<h2>360px 阅读预览</h2><div class="mobile">{figures(mobile, '移动预览', mobile_targets)}</div>
{comparison}
<h2>产物</h2><ul>{links}</ul></body></html>"""
    index = out / "index.html"
    index.write_text(html, encoding="utf-8")
    return index
