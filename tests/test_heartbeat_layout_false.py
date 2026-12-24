"""Regresión: ticks 8 FPS usan layout=False real en Textual y #tracks-panel cacheado se invalida al desmontarse."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from ricekit import KitApp
from textual.containers import Container

from theiaplayer.app import TheIAPlayerApp
from theiaplayer.widgets import Logo, NowPlaying, Visualizer


def test_animated_widgets_tick_without_relayout() -> None:
    async def _run() -> None:
        class _Host(KitApp):
            def compose(self):
                yield Logo(id="logo")
                yield Visualizer(id="viz")
                yield NowPlaying(id="now")

        async with _Host().run_test() as pilot:
            await pilot.pause()
            logo_w = pilot.app.query_one("#logo", Logo)
            assert logo_w.size.width > 0 and "theia-player" in str(logo_w.render())
            for cls_id in ("#logo", "#viz", "#now"):
                w = pilot.app.query_one(cls_id)
                spy = MagicMock(wraps=w.update)
                w.update = spy
                w.tick()
                assert spy.call_args.kwargs.get("layout") is False

    asyncio.run(_run())


def test_heartbeat_invalidates_unmounted_tracks_panel_cache() -> None:
    async def _run() -> None:
        class _Host(KitApp):
            def compose(self):
                yield NowPlaying(id="now")
                yield Container(id="tracks-panel")

        async with _Host().run_test() as pilot:
            await pilot.pause()
            host = pilot.app
            host.player = None
            host._cached_now = host.query_one("#now", NowPlaying)
            host._cached_now._idle_settled = True
            stale_panel = MagicMock(is_mounted=False, border_subtitle=None)
            fresh_panel = host.query_one("#tracks-panel")
            assert fresh_panel.is_mounted is True
            host._cached_tracks_panel = stale_panel
            spy_q = MagicMock(wraps=host.query_one)
            host.query_one = spy_q

            TheIAPlayerApp._heartbeat(host)  # type: ignore[arg-type]
            assert host._cached_tracks_panel is fresh_panel
            spy_q.assert_called_with("#tracks-panel")

            spy_q.reset_mock()
            TheIAPlayerApp._heartbeat(host)  # type: ignore[arg-type]
            spy_q.assert_not_called()

    asyncio.run(_run())
