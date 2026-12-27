"""Tests for MultiRowFooter, HelpModal (?), and CommandPalette (^p) discoverability."""

from __future__ import annotations

import asyncio

import pytest
from textual.command import CommandPalette
from textual.widgets import Footer, Static

from ricekit.modals import HelpModal
from theiaplayer.app import TheIAPlayerApp
from theiaplayer.widgets import FooterItem, MultiRowFooter, pack_footer_rows

NEW_ROON_KEYS: dict[str, str] = {
    "o": "radio",
    "C": "reseña",
    "K": "créditos",
    "F": "focus",
    "I": "stats",
    "Y": "signal path",
    "M": "etiquetas",
}

CORE_EXISTING_KEYS: set[str] = {
    "space",
    "n",
    "slash",
    "s",
    "r",
    "t",
    "i",
    "question_mark",
    "N",
    "P",
    "L",
    "ctrl+p",
}


def _make_item(key: str, desc: str, action: str, priority: int) -> FooterItem:
    return FooterItem(
        key=key,
        key_display=key,
        description=desc,
        action=action,
        disabled=False,
        tooltip=desc,
        width=len(key) + 1 + len(desc) + 1,
        priority=priority,
    )


def test_pack_footer_rows_empty_and_zero_width():
    item = _make_item("o", "radio", "start_radio", 0)
    assert pack_footer_rows([], 120) == []
    assert pack_footer_rows([item], 0) == []
    assert pack_footer_rows([item], -10) == []
    assert pack_footer_rows([item], 120, max_rows=0) == []


def test_pack_footer_rows_preserves_row0_budget_when_item_exceeds_row0_with_palette():
    # item width = 17, palette_width = 12, available_width = 24.
    # Row 0 budget is 24 - 12 = 12 (< 17), so item must land on row 1 while
    # row 0 stays empty for the palette key (never promoted to row 0).
    item = _make_item("space", "play/pause", "play_pause", 0)
    rows = pack_footer_rows([item], available_width=24, palette_width=12, max_rows=2)
    assert len(rows) == 2
    assert rows[0] == []
    assert [it.key for it in rows[1]] == ["space"]
    assert sum(it.width for it in rows[0]) + 12 <= 24
    assert sum(it.width for it in rows[1]) <= 24


def test_pack_footer_rows_drops_low_priority_first_preserving_order():
    items = [
        _make_item("space", "play/pause", "play_pause", 0),
        _make_item("s", "shuffle", "toggle_shuffle", 1),
        _make_item("o", "radio", "start_radio", 0),
        _make_item("q", "salir", "quit", 2),
    ]
    # Total width = 17 + 10 + 8 + 8 = 43. With 1 row of width 30 and palette 0,
    # secondary ("q") and standard ("s") must be dropped so essentials survive in order.
    rows = pack_footer_rows(items, available_width=30, palette_width=0, max_rows=1)
    assert len(rows) == 1
    assert [it.key for it in rows[0]] == ["space", "o"]


@pytest.mark.parametrize("width", [160, 120, 90])
def test_footer_shows_new_shortcuts_without_clipping_or_overlap(width: int):
    async def _run():
        app = TheIAPlayerApp(client=None)
        async with app.run_test(size=(width, 36)) as pilot:
            await pilot.pause()
            await pilot.pause()
            footer = app.query_one(Footer)
            assert isinstance(footer, MultiRowFooter)
            assert 1 <= footer.size.height <= 2

            keys = list(footer.query("FooterKey"))
            assert keys, "Footer rendered no FooterKey widgets"

            by_key = {k.key: k for k in keys}
            # All 7 new Roon shortcuts must be visible at every tested width.
            for key, expected_desc in NEW_ROON_KEYS.items():
                assert key in by_key, f"Missing new key {key!r} at width {width}"
                assert by_key[key].description == expected_desc

            # Core playback + help + command palette always visible.
            for key in ("space", "n", "slash", "question_mark", "ctrl+p"):
                assert key in by_key, f"Missing core key {key!r} at width {width}"

            # At typical widths (120 and 160), all existing visible shortcuts also fit.
            if width >= 120:
                for key in CORE_EXISTING_KEYS:
                    assert key in by_key, f"Missing existing key {key!r} at width {width}"

            # Geometry invariants: inside footer bounds, positive width, zero overlap.
            by_row: dict[int, list] = {}
            for k in keys:
                assert k.region.width > 0, f"Zero-width FooterKey {k.key!r} at width {width}"
                assert k.region.x >= footer.region.x
                assert k.region.right <= footer.region.right, (
                    f"FooterKey {k.key!r} overflows right edge at width {width}: "
                    f"{k.region} vs {footer.region}"
                )
                assert k.region.y >= footer.region.y
                assert k.region.bottom <= footer.region.bottom
                by_row.setdefault(k.region.y, []).append(k)

            for y, row_keys in by_row.items():
                row_keys.sort(key=lambda w: w.region.x)
                for a, b in zip(row_keys, row_keys[1:]):
                    assert a.region.right <= b.region.x, (
                        f"Overlap on row {y} at width {width}: "
                        f"{a.key} ({a.region}) overlaps {b.key} ({b.region})"
                    )

    asyncio.run(_run())


def test_footer_reflows_on_terminal_resize():
    async def _run():
        app = TheIAPlayerApp(client=None)
        async with app.run_test(size=(160, 36)) as pilot:
            await pilot.pause()
            await pilot.pause()
            await pilot.resize_terminal(120, 36)
            await pilot.pause()
            await pilot.pause()
            footer = app.query_one(Footer)
            keys = list(footer.query("FooterKey"))
            by_key = {k.key: k for k in keys}
            for key in NEW_ROON_KEYS:
                assert key in by_key
                assert by_key[key].region.right <= footer.region.right

            await pilot.resize_terminal(90, 36)
            await pilot.pause()
            await pilot.pause()
            keys_90 = list(footer.query("FooterKey"))
            assert keys_90
            for k in keys_90:
                assert k.region.right <= footer.region.right

    asyncio.run(_run())


def test_help_modal_lists_all_new_shortcuts():
    async def _run():
        app = TheIAPlayerApp(client=None)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            if len(app.screen_stack) > 1:
                app.pop_screen()
                await pilot.pause()
            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(app.screen, HelpModal)
            rendered = app.screen.query_one("#kit-help-text", Static).render()
            plain = rendered.plain if hasattr(rendered, "plain") else str(rendered)
            lines = [line.strip() for line in plain.splitlines() if line.strip()]
            expected_pairs = [
                ("o", "radio"),
                ("C", "reseña"),
                ("K", "créditos"),
                ("F", "Focus"),
                ("I", "stats"),
                ("Y", "Signal Path"),
                ("M", "etiquetas"),
                ("ctrl+p", "paleta de comandos"),
            ]
            for key_tok, desc_tok in expected_pairs:
                assert any(
                    line.startswith(f"{key_tok} ") and desc_tok in line for line in lines
                ), f"HelpModal missing line for ({key_tok!r}, {desc_tok!r})"

    asyncio.run(_run())


def test_command_palette_exposes_all_new_actions():
    async def _run():
        app = TheIAPlayerApp(client=None)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            # OnboardingScreen should not expose library actions.
            if len(app.screen_stack) > 1:
                onboarding_titles = [c.title for c in app.get_system_commands(app.screen)]
                assert not any("(o)" in t for t in onboarding_titles)
                app.pop_screen()
                await pilot.pause()

            cmds = list(app.get_system_commands(app.screen))
            titles = [c.title for c in cmds]
            expected_markers = ["(o)", "(C)", "(K)", "(F)", "(I)", "(Y)", "(M)"]
            for marker in expected_markers:
                assert any(marker in t for t in titles), f"Missing command palette entry for {marker}"

            # Open the live CommandPalette with ctrl+p and verify it mounts cleanly.
            await pilot.press("ctrl+p")
            await pilot.pause()
            assert isinstance(app.screen, CommandPalette)

    asyncio.run(_run())
