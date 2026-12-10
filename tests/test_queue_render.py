"""Regresión de visualización del panel Queue (#queue-list / #queue-panel).

Cubre el bug donde _fill() reseteaba highlighted=0 y el scroll volvía al inicio
de la cola dejando la canción actual fuera de pantalla (mostrando solo pistas ya
reproducidas arriba), además del estilo atenuado de pistas pasadas y el subtítulo.
"""
from __future__ import annotations

import pytest
from textual.widgets import OptionList

from ricekit import palette
from theiaplayer.app import TheIAPlayerApp
from theiaplayer.models import Song
from theiaplayer.widgets import ClickList


def _make_songs(n: int) -> list[Song]:
    return [
        Song(
            id=f"s{i}",
            title=f"Track {i + 1}",
            artist=f"Artist {i + 1}",
            album="Album",
            duration=200,
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_render_queue_pins_current_track_and_does_not_reset_to_zero() -> None:
    app = TheIAPlayerApp(client=None, player=None)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.queue.set_songs(_make_songs(50), start=34)
        app._render_queue()
        await pilot.pause()

        ol = app.query_one("#queue-list", ClickList)
        panel = app.query_one("#queue-panel")

        assert ol.highlighted == 34
        assert int(ol.scroll_y) > 0
        assert panel.border_subtitle == "15 up next · 50:00"

        # Re-renderizar con el mismo índice (ej. pausa/play o refresh) no debe
        # devolver la cola al ítem 0.
        app._render_queue()
        await pilot.pause()
        assert ol.highlighted == 34
        assert int(ol.scroll_y) > 0


@pytest.mark.asyncio
async def test_render_queue_preserves_manual_highlight_when_queue_focused() -> None:
    app = TheIAPlayerApp(client=None, player=None)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.queue.set_songs(_make_songs(50), start=34)
        app._render_queue()
        await pilot.pause()

        ol = app.query_one("#queue-list", ClickList)
        ol.focus()
        ol.highlighted = 10
        await pilot.pause()

        app._render_queue()
        await pilot.pause()
        assert ol.highlighted == 10


@pytest.mark.asyncio
async def test_render_queue_dims_played_tracks() -> None:
    app = TheIAPlayerApp(client=None, player=None)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.queue.set_songs(_make_songs(5), start=2)
        app._render_queue()
        await pilot.pause()

        ol = app.query_one("#queue-list", OptionList)
        played_prompt = ol.get_option_at_index(0).prompt
        styles = [span.style for span in played_prompt.spans]
        assert styles
        assert all(s == palette.dim for s in styles)
