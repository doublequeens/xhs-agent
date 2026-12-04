import importlib.util
import json
from pathlib import Path

path = Path(__file__).resolve().parents[2] / "examples/editorial/task92/check.py"
spec = importlib.util.spec_from_file_location("task92_check", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture(out):
    def e(id, text, refs, kind="text"):
        return {"id": id, "text": text, "source_refs": refs, "kind": kind}

    def g(id, elements):
        return {"id": id, "elements": elements}

    pages = [
        {
            "id": "cover",
            "groups": [g("c", [e("title", "下班约会妆，5分钟完成", ["s1"], "title")])],
        },
        {
            "id": "steps",
            "groups": [
                g("three", [e("a", "按压恢复", ["s11"]), e("b", "按压底妆", ["s12"])]),
                g("four", [e("c", "重点转移", ["s13"]), e("d", "调整唇色", ["s14"])]),
            ],
        },
        {
            "id": "check",
            "groups": [
                g(
                    "list",
                    [e("h", "五步核对清单", ["s17", "s6"], "heading")]
                    + [
                        e(f"i{i}", "①②③④⑤"[i - 1] + f" 项目{i}", [f"s{17+i}"])
                        for i in range(1, 6)
                    ],
                )
            ],
        },
    ]
    write(out, pages)
    return pages


def write(out, pages):
    (out / "pages").mkdir(parents=True, exist_ok=True)
    (out / "spec.json").write_text(json.dumps({"pages": pages}, ensure_ascii=False))
    for page in pages:
        html = "".join(
            '<section data-group="{}">{}</section>'.format(
                g["id"],
                "".join(
                    '<div data-element="{}">{}</div>'.format(e["id"], e["text"])
                    for e in g["elements"]
                ),
            )
            for g in page["groups"]
        )
        (out / "pages" / f"{page['id']}.html").write_text(html)


def test_checks_grouping_order_cover_and_dom(tmp_path):
    pages = fixture(tmp_path)
    assert module.check(tmp_path) == []
    pages[1]["groups"][0]["elements"][1]["source_refs"] = ["s14"]
    pages[2]["groups"][0]["elements"][1:3] = reversed(
        pages[2]["groups"][0]["elements"][1:3]
    )
    pages[0]["groups"][0]["elements"][0]["text"] += "→"
    write(tmp_path, pages)
    errors = module.check(tmp_path)
    assert any("step 3" in e for e in errors)
    assert any("checklist" in e for e in errors)
    assert any("cover" in e for e in errors)
    (tmp_path / "pages" / "cover.html").write_text("tampered")
    assert any("DOM" in e for e in module.check(tmp_path))
