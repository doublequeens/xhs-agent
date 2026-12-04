"""Deterministic, self-contained editorial page rendering and browser QA."""

from __future__ import annotations

import base64
import html
import io
import json
from functools import lru_cache
from pathlib import Path

from PIL import Image
from fontTools import subset
from fontTools.ttLib import TTFont
from playwright.sync_api import sync_playwright

_ROOT = Path(__file__).resolve().parents[2]
# Static faces are declared at their native weights. CSS matches 600 to 700
# and 800 to 900; serif and bold each have one native face. Synthetic weights
# are disabled so a requested weight never pretends a static font is variable.
_FONTS = {
    "sans": {
        400: _ROOT / "assets/fonts/beauty-editorial-v1/SourceHanSansSC-Regular.otf",
        500: _ROOT / "assets/fonts/beauty-editorial-v1/SourceHanSansSC-Medium.otf",
        700: _ROOT / "assets/fonts/templates/HarmonyOS_Sans_SC_Bold.ttf",
        900: _ROOT / "assets/fonts/templates/HarmonyOS_Sans_SC_Black.ttf",
    },
    "serif": {
        600: _ROOT / "assets/fonts/beauty-editorial-v1/SourceHanSerifSC-SemiBold.otf"
    },
    "bold": {900: _ROOT / "assets/fonts/templates/Alibaba-PuHuiTi-Heavy.ttf"},
}


def _face(font_id, weight):
    if font_id == "sans":
        return {400: 400, 500: 500, 600: 700, 700: 700, 800: 900, 900: 900}[weight]
    return next(iter(_FONTS[font_id]))


def _dict(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _issue(page_id, element_id, message, layer="layout"):
    return dict(layer=layer, page_id=page_id, element_id=element_id, message=message)


@lru_cache(maxsize=128)
def _font(font_id, weight, characters):
    path = _FONTS[font_id][weight]
    font = TTFont(path)
    cmap = font.getBestCmap()
    missing = sorted({c for c in characters if not c.isspace() and ord(c) not in cmap})
    options = subset.Options()
    options.flavor = "woff"
    options.recalc_timestamp = False
    sub = subset.Subsetter(options=options)
    sub.populate(text=characters)
    sub.subset(font)
    font.flavor = "woff"
    result = io.BytesIO()
    font.save(result)
    font.close()
    return base64.b64encode(result.getvalue()).decode("ascii"), missing


def _num(value, low, high):
    value = float(value)
    if not low <= value <= high:
        raise ValueError(f"Numeric CSS value out of range: {value}")
    return f"{value:g}"


def _color(value):
    import re

    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError("Colors must be six-digit hexadecimal")
    return value


def _page_html(page, assets):
    page = _dict(page)
    pid = page["id"]
    issues = []
    groups = [_dict(g) for g in page["groups"]]
    elements = [_dict(e) for g in groups for e in g["elements"]]
    faces = {}
    for element in elements:
        if element["kind"] == "image":
            continue
        key = element.get("font_id", "sans")
        if key not in _FONTS:
            raise ValueError("Unknown font")
        weight = _face(key, int(element.get("weight", 400)))
        faces.setdefault((key, weight), []).append(element)
    rules = []
    for (key, weight), face_elements in faces.items():
        text = "".join(str(e.get("text") or "") for e in face_elements)
        data, missing = _font(key, weight, "".join(sorted(set(text))))
        rules.append(
            f"@font-face{{font-family:ed-{key};src:url(data:font/woff;base64,{data}) format('woff');font-weight:{weight};font-display:block}}"
        )
        for e in face_elements:
            absent = "".join(c for c in missing if c in (e.get("text") or ""))
            if absent:
                issues.append(
                    _issue(pid, e["id"], f"Font missing glyphs: {absent}", "layout")
                )
    body = []
    for g in groups:
        gs = f"left:{_num(g['x'],0,1080)}px;top:{_num(g['y'],0,1440)}px;width:{_num(g['width'],1,1080)}px;gap:{_num(g['gap'],0,1440)}px"
        gs += f";padding:{_num(g.get('padding', 0),0,100)}px;border-radius:{_num(g.get('radius',0),0,100)}px"
        if g.get("background") is not None:
            gs += f";background:{_color(g['background'])}"
        if g.get("accent") is not None:
            gs += f";border-left:6px solid {_color(g['accent'])}"
        body.append(
            f'<section class="group" data-group="{html.escape(str(g["id"]), quote=True)}" data-kind="{html.escape(str(g["kind"]), quote=True)}" style="{gs}">'
        )
        for raw in g["elements"]:
            e = _dict(raw)
            eid = html.escape(str(e["id"]), quote=True)
            kind = e["kind"]
            space = _num(e.get("space_before", 0), 0, 1440)
            if kind == "image":
                aid = e.get("asset_id")
                try:
                    path = Path(assets[aid])
                    data = path.read_bytes()
                    with Image.open(io.BytesIO(data)) as img:
                        img.load()
                        mime = Image.MIME.get(img.format)
                    if mime not in ("image/png", "image/jpeg", "image/webp"):
                        raise ValueError("unsupported image format")
                    uri = f'data:{mime};base64,{base64.b64encode(data).decode("ascii")}'
                    height = _num(e["height"], 1, 1440)
                    body.append(
                        f'<img data-element="{eid}" data-kind="image" alt="" src="{uri}" style="margin-top:{space}px;height:{height}px;width:100%;object-fit:cover;position:relative;z-index:{_num(e.get('layer', 0), 0, 10)}">'
                    )
                except (KeyError, OSError, ValueError, TypeError) as exc:
                    issues.append(
                        _issue(
                            pid,
                            e["id"],
                            f"Image unavailable or undecodable: {exc}",
                            "asset",
                        )
                    )
                continue
            font = e.get("font_id", "sans")
            if font not in _FONTS:
                raise ValueError("Unknown font")
            align = e.get("align", "left")
            if align not in ("left", "center", "right", "justify"):
                raise ValueError("Unknown alignment")
            css = (
                f"margin-top:{space}px;font-family:ed-{font};font-size:{_num(e['size'],1,500)}px;"
                f"font-weight:{_num(e['weight'],100,900)};line-height:{_num(e['line_height'],0.5,4)};"
                f"text-align:{align};color:{_color(e['color'])};position:relative;z-index:{_num(e.get('layer', 0), 0, 10)}"
            )
            body.append(
                f'<div class="element" data-element="{eid}" data-kind="{html.escape(str(kind), quote=True)}" data-font="ed-{font}" style="{css}">{html.escape(str(e.get("text") or ""))}</div>'
            )
        body.append("</section>")
    markup = "".join(body)
    document = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(str(pid))}</title><style>{''.join(rules)}
*{{box-sizing:border-box}}html,body{{margin:0;padding:0}}body{{width:1080px;height:1440px;background:{_color(page['background'])}}}
.group{{position:absolute;display:flex;flex-direction:column}}.element{{font-synthesis:none;white-space:pre-wrap;overflow-wrap:anywhere;min-width:0}}img{{display:block;flex:none}}
</style></head><body>{markup}</body></html>"""
    return document, issues


_PROBE = r"""() => {
const groups = [...document.querySelectorAll('.group')];
const rect = r => ({left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height});
const entries = [...document.querySelectorAll('[data-element]')].map(el => {
 const r=el.getBoundingClientRect(); const range=document.createRange(); range.selectNodeContents(el);
 const fragments=[...range.getClientRects()].map(rect);
 return {id:el.dataset.element, text:el.textContent, kind:el.dataset.kind, font:el.dataset.font, group:el.parentElement.dataset.group,
 rect:rect(r), fragments, scrollWidth:el.scrollWidth, clientWidth:el.clientWidth,
 scrollHeight:el.scrollHeight, clientHeight:el.clientHeight, overflow:getComputedStyle(el).overflow,
 background:getComputedStyle(el.parentElement).backgroundColor, decoded:el.tagName !== 'IMG' || (el.complete && el.naturalWidth > 0 && el.naturalHeight > 0)};
});
const walker=document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
const unowned_text=[];
while (walker.nextNode()) {
 const node=walker.currentNode, parent=node.parentElement;
 if (!node.textContent.trim() || parent.closest('[data-element]')) continue;
 const style=getComputedStyle(parent); const range=document.createRange(); range.selectNodeContents(node);
 if (style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity) > 0 && range.getClientRects().length)
   unowned_text.push({text:node.textContent, rect:rect(range.getBoundingClientRect())});
}
return {entries, unowned_text, groups:groups.map(g=>({id:g.dataset.group,kind:g.dataset.kind,rect:rect(g.getBoundingClientRect())}))};
}"""


def _probe_issues(pid, result):
    issues = []
    entries = result["entries"]
    for e in entries:
        r = e["rect"]
        bounds = [r] + e["fragments"]
        if any(
            b["left"] < -0.5
            or b["top"] < -0.5
            or b["right"] > 1080.5
            or b["bottom"] > 1440.5
            for b in bounds
        ):
            issues.append(
                _issue(pid, e["id"], "Element or text extends beyond the page")
            )
        if e["overflow"] != "visible" and (
            e["scrollWidth"] > e["clientWidth"] + 1
            or e["scrollHeight"] > e["clientHeight"] + 1
        ):
            issues.append(
                _issue(pid, e["id"], "Text is clipped or overflows its element")
            )
        if not e["decoded"]:
            issues.append(_issue(pid, e["id"], "Image failed browser decode", "asset"))
    for index, a in enumerate(entries):
        for b in entries[index + 1 :]:
            if a["group"] == b["group"]:
                continue
            x, y = a["rect"], b["rect"]
            if (
                min(x["right"], y["right"]) - max(x["left"], y["left"]) > 1
                and min(x["bottom"], y["bottom"]) - max(x["top"], y["top"]) > 1
            ):
                issues.append(_issue(pid, b["id"], f"Element overlaps {a['id']}"))
    for a, b in zip(entries, entries[1:]):
        if a["group"] == b["group"] and b["rect"]["top"] + 1 < a["rect"]["top"]:
            issues.append(
                _issue(pid, b["id"], "Visual order differs from reading order")
            )
    groups = result["groups"]
    for a, b in zip(groups, groups[1:]):
        x, y = a["rect"], b["rect"]
        if y["bottom"] < x["top"] - 1 or (
            abs(y["top"] - x["top"]) < 1 and y["right"] < x["left"] - 1
        ):
            issues.append(
                _issue(pid, b["id"], "Visual group order differs from reading order")
            )
    return issues


def _compare_dom(item, probes):
    pid = item["id"]
    expected = [
        {
            "group": _dict(g)["id"],
            "id": _dict(e)["id"],
            "kind": _dict(e)["kind"],
            "text": _dict(e).get("text") or "",
        }
        for g in item["groups"]
        for e in _dict(g)["elements"]
    ]
    actual = [
        {key: entry.get(key) for key in ("group", "id", "kind", "text")}
        for entry in probes["entries"]
    ]
    issues = []
    expected_groups = [_dict(g)["id"] for g in item["groups"]]
    actual_groups = [g["id"] for g in probes["groups"]]
    if actual_groups != expected_groups:
        issues.append(
            _issue(
                pid, None, "DOM group IDs or reading order differ from approved layout"
            )
        )
    if [(e["group"], e["id"], e["kind"]) for e in actual] != [
        (e["group"], e["id"], e["kind"]) for e in expected
    ]:
        issues.append(
            _issue(
                pid,
                None,
                "DOM element IDs, kinds, or reading order differ from approved layout",
            )
        )
    for index in range(min(len(expected), len(actual))):
        e, a = expected[index], actual[index]
        if e["text"] != a["text"]:
            issues.append(_issue(pid, e["id"], "DOM text differs from approved text"))
    for extra in probes["unowned_text"]:
        issues.append(_issue(pid, None, f"Unowned visible DOM text: {extra['text']}"))
    return expected, issues


def render(spec, assets: dict[str, Path], out: Path, scale: int = 1) -> list[dict]:
    if scale not in (1, 2):
        raise ValueError("scale must be 1 or 2")
    spec = _dict(spec)
    out = Path(out)
    (out / "pages").mkdir(parents=True, exist_ok=True)
    (out / "mobile").mkdir(parents=True, exist_ok=True)
    issues, thumbnails, evidence = [], [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(
                viewport={"width": 1080, "height": 1440}, device_scale_factor=scale
            )
            page = context.new_page()
            cdp = context.new_cdp_session(page)
            cdp.send("DOM.enable")
            cdp.send("CSS.enable")
            for raw in spec["pages"]:
                item = _dict(raw)
                pid = item["id"]
                import re

                for group in item["groups"]:
                    for element in _dict(group)["elements"]:
                        if not re.fullmatch(
                            r"[A-Za-z0-9][A-Za-z0-9_.-]*", _dict(element)["id"]
                        ):
                            raise ValueError("Invalid element id")
                # Refuse path traversal even when callers bypass the schema.
                if (
                    not isinstance(pid, str)
                    or not pid
                    or Path(pid).name != pid
                    or pid in (".", "..")
                ):
                    raise ValueError("Invalid page id")
                issue_start = len(issues)
                doc, page_issues = _page_html(item, assets)
                issues.extend(page_issues)
                (out / "pages" / f"{pid}.html").write_text(doc, encoding="utf-8")
                page.set_content(doc, wait_until="load")
                page.evaluate(
                    "async () => { await document.fonts.ready; await Promise.all([...document.images].map(i => i.decode().catch(() => {}))); }"
                )
                probes = page.evaluate(_PROBE)
                issues.extend(_probe_issues(pid, probes))
                approved, text_issues = _compare_dom(item, probes)
                issues.extend(text_issues)
                font_evidence = {}
                for e in page.locator("[data-font]").all():
                    if not page.evaluate(
                        "(el) => document.fonts.check(getComputedStyle(el).font, el.textContent)",
                        e.element_handle(),
                    ):
                        issues.append(
                            _issue(
                                pid,
                                e.get_attribute("data-element"),
                                "Font failed to load",
                                "layout",
                            )
                        )
                root = cdp.send("DOM.getDocument")["root"]["nodeId"]
                for e in page.locator("[data-font]").all():
                    eid = e.get_attribute("data-element")
                    node = cdp.send(
                        "DOM.querySelector",
                        {"nodeId": root, "selector": '[data-element="' + eid + '"]'},
                    )["nodeId"]
                    fonts = cdp.send("CSS.getPlatformFontsForNode", {"nodeId": node})[
                        "fonts"
                    ]
                    font_evidence[eid] = fonts
                    if not fonts or any(not f.get("isCustomFont") for f in fonts):
                        issues.append(
                            _issue(
                                pid,
                                eid,
                                "Browser used a fallback font or did not render glyphs",
                                "layout",
                            )
                        )
                target = out / "pages" / f"{pid}.png"
                page.screenshot(path=str(target), animations="disabled")
                with Image.open(target) as im:
                    rgb = im.convert("RGB")
                    background = tuple(bytes.fromhex(item["background"][1:]))
                    for entry in probes["entries"]:
                        if entry["kind"] == "image":
                            continue
                        rect = entry["rect"]
                        import re

                        channels = [
                            int(x) for x in re.findall(r"\d+", entry["background"])
                        ]
                        pixel_background = (
                            tuple(channels[:3])
                            if len(channels) >= 3 and (len(channels) < 4 or channels[3])
                            else background
                        )
                        box = (
                            max(0, int(rect["left"] * scale)),
                            max(0, int(rect["top"] * scale)),
                            min(rgb.width, int(rect["right"] * scale)),
                            min(rgb.height, int(rect["bottom"] * scale)),
                        )
                        if box[2] > box[0] and box[3] > box[1]:
                            crop = rgb.crop(box)
                            extrema = crop.getextrema()
                            if all(
                                max(abs(lo - bg), abs(hi - bg)) < 4
                                for (lo, hi), bg in zip(extrema, pixel_background)
                            ):
                                issues.append(
                                    _issue(
                                        pid,
                                        entry["id"],
                                        "Text is not visible in screenshot pixels",
                                        "layout",
                                    )
                                )
                    thumb = im.convert("RGB").resize(
                        (360, 480), Image.Resampling.LANCZOS
                    )
                    thumb.save(out / "mobile" / f"{pid}.png")
                    thumbnails.append(thumb.copy())
                evidence.append(
                    {
                        "page_id": pid,
                        "approved": approved,
                        "dom": probes,
                        "fonts": font_evidence,
                        "issues": issues[issue_start:],
                    }
                )
            context.close()
        finally:
            browser.close()
    if thumbnails:
        sheet = Image.new("RGB", (360 * len(thumbnails), 480), "white")
        for i, thumb in enumerate(thumbnails):
            sheet.paste(thumb, (i * 360, 0))
        sheet.save(out / "contact-sheet.png")
    (out / "dom.json").write_text(
        json.dumps({"pages": evidence}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return issues
