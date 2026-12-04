from pathlib import Path

from src.editorial.gallery import gallery


def test_gallery_lists_independent_page_counts_and_available_artifacts(tmp_path: Path):
    out = tmp_path / "case"
    for folder in ("pages", "mobile"):
        (out / folder).mkdir(parents=True)
    for name in ("01.png", "02.png", "03.png"):
        (out / "pages" / name).write_bytes(b"png")
    (out / "mobile" / "01.png").write_bytes(b"png")
    (out / "qa.json").write_text("{}")
    old = tmp_path / "old pages" / "one.png"
    old.parent.mkdir()
    old.write_bytes(b"png")
    index = gallery(out, [old], "<pending>")
    html = index.read_text()
    assert "新版本（3 页）" in html and "旧版本（1 页）" in html
    assert "../old%20pages/one.png" in html
    assert "mobile/01.png" in html and "pages/03.png" in html
    assert "qa.json" in html and "copy.json" not in html
    assert "&lt;pending&gt;" in html


def test_gallery_handles_no_pages(tmp_path: Path):
    html = gallery(tmp_path / "empty", [], "waiting").read_text()
    assert "成图（0 页）" in html and "新旧对比" not in html
    assert "暂无页面" in html


def test_spec_order_and_mobile_links_to_matching_full_size(tmp_path: Path):
    import json

    out = tmp_path / "case"
    for folder in ("pages", "mobile"):
        (out / folder).mkdir(parents=True)
        for name in ("z.png", "a.png"):
            (out / folder / name).write_bytes(b"png")
    (out / "spec.json").write_text(json.dumps({"pages": [{"id": "z"}, {"id": "a"}]}))
    html = gallery(out, [], "ready").read_text()
    assert html.index("mobile/z.png") < html.index("mobile/a.png")
    assert html.index('alt="新版本 1"') < html.index('alt="新版本 2"')
    assert '<a href="pages/z.png"><img src="mobile/z.png"' in html
    assert '<a href="pages/a.png"><img src="mobile/a.png"' in html
