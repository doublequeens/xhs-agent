from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from src.schemas.v4.content import sha256_text_v4
from src.visual_design.v4.typography import (
    CANONICAL_FONT_FILES_V4,
    resolve_font_file_v4,
    measure_text_v4,
    reconstruct_source_lines_v4,
)


def test_measurement_preserves_unicode_and_grapheme_boundaries() -> None:
    text = "中文 ABC 👩‍🔬\n第二行"

    first = measure_text_v4(
        text,
        family="pink_red",
        role="body",
        font_size_px=32,
        max_width_px=180,
        line_height=1.25,
    )
    second = measure_text_v4(
        text,
        family="pink_red",
        role="body",
        font_size_px=32,
        max_width_px=180,
        line_height=1.25,
    )

    assert first.text == text
    assert first.lines == second.lines
    assert first.width_px == second.width_px
    assert first.height_px == second.height_px
    assert first.exact_text_sha256 == sha256_text_v4(text)
    assert len(first.line_grapheme_counts) == first.line_count
    assert any("👩‍🔬" in line for line in first.lines)
    assert all("👩" not in line.replace("👩‍🔬", "") for line in first.lines)
    assert first.explicit_newline_count == 1


def test_font_resolution_is_checked_in_and_hash_bound() -> None:
    resolved = resolve_font_file_v4("pink_red", "body")
    assert resolved.path.is_relative_to(Path("assets/fonts").resolve())
    assert resolved.path == CANONICAL_FONT_FILES_V4["HarmonyOS Sans"]
    assert len(resolved.sha256) == 64
    assert resolved.sha256 == hashlib.sha256(resolved.path.read_bytes()).hexdigest()


def test_unknown_font_role_fails_closed_without_host_fallback() -> None:
    with pytest.raises(ValueError, match="font role|font file"):
        resolve_font_file_v4("pink_red", "unknown")


def test_unbreakable_grapheme_cluster_wider_than_box_fails() -> None:
    with pytest.raises(ValueError, match="cluster|width"):
        measure_text_v4(
            "👩‍🔬",
            family="pink_red",
            role="body",
            font_size_px=64,
            max_width_px=1,
            line_height=1.2,
        )


@pytest.mark.parametrize(
    ("font_size_px", "max_width_px", "line_height"),
    ((0, 100, 1.2), (32, 0, 1.2), (32, 100, 0)),
)
def test_measurement_rejects_non_positive_geometry(
    font_size_px: float, max_width_px: float, line_height: float
) -> None:
    with pytest.raises(ValueError):
        measure_text_v4(
            "text",
            family="pink_red",
            role="body",
            font_size_px=font_size_px,
            max_width_px=max_width_px,
            line_height=line_height,
        )


def test_measurement_records_codepoint_newline_spans_separately_from_inserted_breaks() -> None:
    lf = measure_text_v4(
        "A\nBC",
        family="pink_red",
        role="body",
        font_size_px=32,
        max_width_px=920,
        line_height=1.25,
    )
    crlf = measure_text_v4(
        "A\r\nBC",
        family="pink_red",
        role="body",
        font_size_px=32,
        max_width_px=920,
        line_height=1.25,
    )
    wrapped = measure_text_v4(
        "ABCD",
        family="pink_red",
        role="body",
        font_size_px=32,
        max_width_px=70,
        line_height=1.25,
    )
    assert lf.offset_unit == "unicode_codepoint_v1"
    assert lf.explicit_break_spans == ((1, 2),)
    assert lf.inserted_break_offsets == ()
    assert crlf.explicit_break_spans == ((1, 3),)
    assert crlf.inserted_break_offsets == ()
    assert wrapped.explicit_break_spans == ()
    assert wrapped.inserted_break_offsets
    assert wrapped.text == "ABCD"


def test_source_line_reconstruction_is_exact_and_grapheme_derived() -> None:
    text = "A\r\nB👩‍🔬C"
    lines = reconstruct_source_lines_v4(
        text,
        explicit_break_spans=((1, 3),),
        inserted_break_offsets=(7,),
    )

    assert lines.lines == ("A", "B👩‍🔬", "C")
    assert lines.codepoint_counts == (1, 4, 1)
    assert lines.grapheme_counts == (1, 2, 1)


def test_source_line_reconstruction_rejects_non_source_breaks() -> None:
    with pytest.raises(ValueError, match="newline|grapheme|segment"):
        reconstruct_source_lines_v4(
            "A\r\nB👩‍🔬C",
            explicit_break_spans=((1, 2),),
            inserted_break_offsets=(5,),
        )


@pytest.mark.parametrize("newline", ("\n", "\r\n", "\r"))
def test_source_line_reconstruction_consumes_each_segment_internal_offset_once(
    newline: str,
) -> None:
    text = f"美美{newline}美美"
    newline_start = 2
    newline_end = newline_start + len(newline)

    lines = reconstruct_source_lines_v4(
        text,
        explicit_break_spans=((newline_start, newline_end),),
        inserted_break_offsets=(1, newline_end + 1),
    )

    assert lines.lines == ("美", "美", "美", "美")
    assert lines.codepoint_counts == (1, 1, 1, 1)
    assert lines.grapheme_counts == (1, 1, 1, 1)


@pytest.mark.parametrize("newline", ("\n", "\r\n", "\r"))
def test_source_line_reconstruction_rejects_unconsumed_offset_at_segment_start(
    newline: str,
) -> None:
    visible_text = f"VisibleCopySentinel{newline}美美"
    newline_start = len("VisibleCopySentinel")
    newline_end = newline_start + len(newline)

    with pytest.raises(ValueError) as exc_info:
        reconstruct_source_lines_v4(
            visible_text,
            explicit_break_spans=((newline_start, newline_end),),
            inserted_break_offsets=(newline_end,),
        )

    assert visible_text not in str(exc_info.value)
    assert "VisibleCopySentinel" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("newline", "offsets"),
    (
        ("\n", (0,)),
        ("\n", (5,)),
        ("\n", (2,)),
        ("\r\n", (2,)),
        ("\r\n", (3,)),
        ("\r", (2,)),
        ("\n", (1, 1)),
        ("\n", (4, 1)),
    ),
)
def test_source_line_reconstruction_rejects_boundary_newline_and_order_errors(
    newline: str,
    offsets: tuple[int, ...],
) -> None:
    text = f"美美{newline}美美"
    newline_start = 2
    newline_end = newline_start + len(newline)

    with pytest.raises(ValueError, match="offset|newline|segment|ordered"):
        reconstruct_source_lines_v4(
            text,
            explicit_break_spans=((newline_start, newline_end),),
            inserted_break_offsets=offsets,
        )


def test_measurement_records_ink_bearings_and_font_metrics() -> None:
    measurement = measure_text_v4(
        "j\nÅg",
        family="pink_red",
        role="display",
        font_size_px=88,
        max_width_px=920,
        line_height=1.15,
    )
    assert measurement.ink_left_px <= measurement.ink_right_px
    assert measurement.ink_top_px <= measurement.ink_bottom_px
    assert measurement.ascent_px > 0
    assert measurement.descent_px >= 0


def test_wrapping_caps_graphemes_per_line_at_policy_lane_bound() -> None:
    """Run 2026-09-21T1328 (page_8): ink-width wrapping packs pure-CJK lines
    to ~880/0.86em graphemes, but Q2's line-length metric bounds a line at
    graphemes x font_size <= lane — a combination pure CJK can never satisfy,
    so a 58-char closing CTA was unplaceable at every font size and exhausted
    the revision budget. The wrapper must cap graphemes per line at
    floor(lane / font_size) so every line satisfies BOTH the ink lane and
    the source-derived policy bound by construction."""
    text = (
        "截图保存这张3步卡，下次起床看到压痕，直接按“第0分钟发现→第5分钟完成三步"
        "→第6分钟检查”走一遍，不用现场想顺序。"
    )
    measurement = measure_text_v4(
        text,
        family="pink_red",
        role="body",
        font_size_px=24,
        max_width_px=880.0,
        line_height=1.25,
    )
    cap = int(880.0 // 24)
    assert cap == 36
    assert all(count <= cap for count in measurement.line_grapheme_counts), (
        measurement.line_grapheme_counts
    )
    # The policy bound now holds for every line by construction.
    assert max(measurement.line_grapheme_counts) * 24 <= 880.0
    # And the ink lane still holds.
    assert max(measurement.line_widths_px) <= 880.0
