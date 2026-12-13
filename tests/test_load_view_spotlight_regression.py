"""Regresión: la poda v2.7.0 (624a4b8) eliminó el pipeline de spotlight
(_read_spotlight/_write_spotlight) pero dejó dos llamadas huérfanas en
_load_view y al cambiar de track → AttributeError al iniciar en la vista
home con un álbum en la cola.

Acá se reproduce el crash llamando al coroutine crudo de _load_view
(desenvuelto del worker @work) con el home branch activo.
"""

from __future__ import annotations

import asyncio
import inspect
from unittest.mock import AsyncMock, MagicMock

from theiaplayer.app import TheIAPlayerApp


def _home_app(album_id: str = "68TD6ySy8TnALZNZVNHYOp"):
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(return_value=None)
    app.dirs.write_cache = MagicMock()
    app.notify = MagicMock()
    app._connection_trouble = MagicMock()
    app._show_songs = MagicMock()
    app._load_art = MagicMock()
    app._songs = []
    app._playlists = []
    app._albums = []
    app.view = "home"
    app.queue = MagicMock()
    app.queue.current = MagicMock(album_id=album_id)
    app.queue.songs = []
    app._fetch_songs_for_view = AsyncMock(return_value=[])
    app._pcfg = {"filters": {}}
    return app


def _raw_load_view():
    fn = TheIAPlayerApp._load_view
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    assert inspect.iscoroutinefunction(fn), "_load_view envuelto en worker inesperado"
    return fn


def test_load_view_home_with_album_does_not_crash():
    app = _home_app()
    asyncio.run(_raw_load_view()(app, "home"))
    app._fetch_songs_for_view.assert_awaited_once_with("home")
