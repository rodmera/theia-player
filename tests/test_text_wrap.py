"""Unit tests for cell-aware wrapping and truncation helpers (theiaplayer.text_wrap)."""

from __future__ import annotations

from rich.cells import cell_len

from theiaplayer.text_wrap import truncate_cells, wrap_styled_text


def test_truncate_cells_cjk_and_double_width_emojis():
    # CJK chars are 2 display cells each
    out_cjk = truncate_cells("日本語テスト", 5, ellipsis="…")
    assert out_cjk == "日本…"
    assert cell_len(out_cjk) <= 5

    # Odd budget where next wide char would overflow budget (3 cells -> 1 CJK + ellipsis = 3)
    out_cjk_odd = truncate_cells("日本語テスト", 4, ellipsis="…")
    assert out_cjk_odd == "日…"
    assert cell_len(out_cjk_odd) <= 4

    # Double-width emojis
    out_emoji = truncate_cells("🎵🎸🥁🎹", 5, ellipsis="…")
    assert out_emoji == "🎵🎸…"
    assert cell_len(out_emoji) <= 5


def test_truncate_cells_edge_budgets():
    assert truncate_cells("hello", 0) == ""
    assert truncate_cells("hello", -3) == ""
    assert truncate_cells("hello", 1, ellipsis="…") == "…"
    assert cell_len(truncate_cells("hello", 1, ellipsis="…")) == 1
    assert truncate_cells("a", 1, ellipsis="…") == "a"
    assert truncate_cells("hello", 2, ellipsis="...") == ""


def test_wrap_styled_text_cjk_and_emojis_respect_cell_width():
    width = 24
    text = wrap_styled_text(
        ("  📌 ", "bold magenta"),
        [("東京サウンドトラック ", "bold white"), ("🎵🎸🥁 日本語テスト", "dim")],
        width,
        indent="     ",
    )
    lines = text.plain.split("\n")
    assert len(lines) >= 2
    assert all(cell_len(ln) <= width for ln in lines)
    assert all(ln.startswith("     ") for ln in lines[1:])
    assert "東京サウンドトラック" in "".join(ln.strip() for ln in lines)
    assert "日本語テスト" in "".join(ln.strip() for ln in lines)
    assert text.spans


def test_wrap_styled_text_indivisible_long_token():
    width = 20
    token = "https://musicbrainz.org/release-group/0123456789abcdef"
    text = wrap_styled_text(("  ", "white"), [(token, "cyan")], width, indent="  ")
    lines = text.plain.split("\n")
    assert len(lines) >= 3
    assert all(cell_len(ln) <= width for ln in lines)
    assert "".join(ln[2:] for ln in lines) == token


def test_wrap_styled_text_sanitizes_control_chars_in_segments():
    text = wrap_styled_text(
        ("  💿 ", "white"),
        [("Line1\r\nLine2\tTab\nLine3", "bold white")],
        width=60,
        indent="     ",
    )
    assert "\r" not in text.plain
    assert "\t" not in text.plain
    assert "\n" not in text.plain
    assert text.plain == "  💿 Line1 Line2 Tab Line3"


def test_wrap_styled_text_width_smaller_than_prefix_does_not_crash():
    # prefix_cells == 5 ("  📌 "), width == 3 (< prefix_cells) -> clamps budget to 4 cells per line
    text = wrap_styled_text(
        ("  📌 ", "bold"),
        [("Alpha Beta Gamma", "white")],
        width=3,
        indent="     ",
    )
    lines = text.plain.split("\n")
    assert lines[0].startswith("  📌 ")
    assert all(cell_len(ln) <= 9 for ln in lines)
    reconstructed = "".join(ln[4:] if i == 0 else ln[5:] for i, ln in enumerate(lines))
    assert "Alpha" in reconstructed and "Beta" in reconstructed and "Gamma" in reconstructed


def test_wrap_styled_text_whitespace_only_preserves_prefix_consistently():
    short_ws = wrap_styled_text(("  📌 ", "bold"), [("   ", "white")], width=20, indent="     ")
    long_ws = wrap_styled_text(("  📌 ", "bold"), [(" " * 80, "white")], width=20, indent="     ")
    empty = wrap_styled_text(("  📌 ", "bold"), [("", "white")], width=20, indent="     ")

    assert short_ws.plain == "  📌 "
    assert long_ws.plain == "  📌 "
    assert empty.plain == "  📌 "
    assert short_ws.spans and long_ws.spans and empty.spans
