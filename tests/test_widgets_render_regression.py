"""Regresión: el transporte (`NowPlaying`) debe renderizar un track real.

El prune de v2.7.0 borró `import math` de `widgets.py` mientras
`NowPlaying._line_bottom` seguía usando `math.sin` para el pulso del cabezal
de la barra de progreso. El `NameError` quedaba silenciado por el
``except Exception: return`` del heartbeat, así que el transporte dejaba de
repintarse (progreso, volumen y barras de EQ congelados) sin error visible.
"""

from __future__ import annotations

import pytest

from ricekit import KitApp

from theiaplayer import widgets as widgets_mod
from theiaplayer.models import Song
from theiaplayer.widgets import NowPlaying


class _Harness(KitApp):
    def compose(self):
        yield NowPlaying(id="now")


@pytest.mark.asyncio
async def test_nowplaying_renders_a_playing_track():
    app = _Harness()
    async with app.run_test(size=(120, 10)) as pilot:
        await pilot.pause()
        app.init_kit(theme="omarchy")
        await pilot.pause()
        now = app.query_one("#now", NowPlaying)
        now.set_song(
            Song(id="1", title="Capumcap", artist="Now", album="Carboot", duration=310, suffix="flac", bit_rate=1411)
        )
        now.set_progress(228.1, 310.0)
        now.set_playing(True)
        await pilot.pause()
        text = now._render_lines().plain
        assert "Capumcap" in text
        assert "3:48" in text


def test_widgets_module_imports_the_math_helpers_it_uses():
    """`_line_bottom` usa `math.sin` para el pulso: el import no puede faltar."""
    assert hasattr(widgets_mod, "math"), "widgets.py debe importar `math` (usado por el pulso de la barra)"


def test_no_undefined_names_in_theiaplayer_package():
    """Ningún módulo de `theiaplayer/` puede tener nombres indefinidos (pyflakes)."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    res = subprocess.run(
        [sys.executable, "-m", "pyflakes", "theiaplayer"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=15,
    )
    undef = [l for l in (res.stdout + res.stderr).splitlines() if "undefined name" in l]
    assert not undef, f"Nombres indefinidos en theiaplayer/: {undef}"
