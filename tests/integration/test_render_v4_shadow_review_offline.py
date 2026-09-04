"""Regression coverage for the offline complete-carousel blind review command."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path


SCRIPT_PATH = Path(__file__).with_name("render_v4_shadow_review.py")


def _load_offline_review_script():
    spec = importlib.util.spec_from_file_location("offline_shadow_review", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_offline_shadow_review_builds_complete_contact_sheets_in_output_tree(tmp_path):
    from PIL import Image, ImageChops

    review_script = _load_offline_review_script()
    output = tmp_path / "review"

    assert review_script.main(["--output", str(output)]) == 0

    expected = {
        "beauty-20260805": ((3240, 5760), 10),
        "beauty-20260806": ((3240, 4320), 9),
    }
    manifest = review_script.load_quality_manifest(review_script.MANIFEST_PATH)
    cases = {case["case_id"]: case for case in manifest["cases"]}
    for case_id, (expected_size, page_count) in expected.items():
        package_root = output / case_id / "sheets"
        public_payload = json.loads((package_root / "blind-payload.json").read_text("utf-8"))
        assert set(public_payload) == {"variants"}
        assert set(public_payload["variants"]) == {"A", "B"}
        for label in ("A", "B"):
            assert len(tuple((package_root / label / "pages").glob("*.png"))) == page_count
            with Image.open(package_root / label / "contact-sheet.png") as contact_sheet:
                assert contact_sheet.size == expected_size
                for ordinal, page in enumerate(cases[case_id]["pages"]):
                    source_path = review_script.MANIFEST_PATH.parent / case_id / page["path"]
                    with Image.open(source_path) as source:
                        x = (ordinal % 3) * 1080
                        y = (ordinal // 3) * 1440
                        tile = contact_sheet.crop((x, y, x + 1080, y + 1440)).convert("RGB")
                        assert ImageChops.difference(tile, source.convert("RGB")).getbbox() is None

