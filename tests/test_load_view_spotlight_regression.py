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
    app._show_songs = MagicMock()  # bare app sin DOM: mockeamos el render
    asyncio.run(_raw_load_view()(app, "home"))
    app._fetch_songs_for_view.assert_awaited_once_with("home")


# ── home debe traer canciones de verdad (la poda 624a4b8 dejó
# _fetch_songs_for_view sin rama "home" → devolvía [] → home vacío) ──


def _song(album_id: str = "alb-1", title: str = "Tema"):
    from theiaplayer.models import Song
    return Song(id="s1", title=title, artist="Art", album="Alb",
                album_id=album_id, duration=100)


def _fetch_app(current=None, albums=None, album_songs=None):
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.client.get_album_songs = AsyncMock(return_value=album_songs or [])
    app.client.get_album_list = AsyncMock(return_value=albums or [])
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(return_value=None)
    app.dirs.write_cache = MagicMock()
    app.queue = MagicMock()
    app.queue.current = current
    return app


def _raw_fetch():
    fn = TheIAPlayerApp._fetch_songs_for_view
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    assert inspect.iscoroutinefunction(fn)
    return fn


def test_fetch_home_uses_current_song_album():
    song = _song(album_id="alb-actual")
    tracks = [_song(album_id="alb-actual", title="Uno")]
    app = _fetch_app(current=song, album_songs=tracks)
    out = asyncio.run(_raw_fetch()(app, "home"))
    assert out == tracks
    app.client.get_album_songs.assert_awaited_once_with("alb-actual")
    app.client.get_album_list.assert_not_awaited()
    # El contexto del álbum debe quedar disponible para el panel home
    info = getattr(app, "_current_spotlight_info", None)
    assert info and info["album"] == "Alb" and info["artist"] == "Art"
    assert info["songs"] == 1


def test_fetch_home_album_of_day_when_nothing_playing():
    from theiaplayer.models import Album
    albums = [Album(id="a1", name=" Disco ", artist="X"), Album(id="a2", name="Otro", artist="Y")]
    tracks = [_song(album_id="a2", title="Solo del elegido")]
    app = _fetch_app(current=None, albums=albums, album_songs=tracks)
    # get_album_songs se llama con el id elegido de forma determinista
    out = asyncio.run(_raw_fetch()(app, "home"))
    assert out == tracks
    app.client.get_album_list.assert_awaited_once_with("recent", size=30)
    called_with = app.client.get_album_songs.await_args.args[0]
    assert called_with in ("a1", "a2")
    info = getattr(app, "_current_spotlight_info", None)
    assert info and info["album"] and info["songs"] == 1


def test_home_renders_album_context_not_track_list():
    """Home muestra el contexto del álbum, NO el listado de temas."""
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.view = "home"
    app._songs = [_song(title="Tema oculto")]
    app._current_spotlight_info = {
        "album": "Álbum Prueba", "artist": "Artista Prueba",
        "year": 1994, "genre": "Indie", "songs": 12,
    }
    opts = app._get_tracks_options()
    texts = [str(o.prompt) for o in opts]
    joined = "\n".join(texts)
    assert "Álbum Prueba" in joined and "Artista Prueba" in joined
    assert "1994" in joined and "Indie" in joined
    assert "Tema oculto" not in joined  # sin listado de temas


def test_home_without_context_renders_nothing():
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.view = "home"
    app._songs = [_song()]
    assert app._get_tracks_options() == []


def test_fetch_home_empty_library_returns_empty():
    app = _fetch_app(current=None, albums=[])
    assert asyncio.run(_raw_fetch()(app, "home")) == []


def test_load_view_home_populates_tracks_list():
    """Home no debe quedar vacío: el fetch real (no mockeado) llena el panel."""
    song = _song(album_id="alb-home")
    tracks = [_song(album_id="alb-home", title="Track home")]
    app = _home_app(album_id="alb-home")
    app.__dict__.pop("_fetch_songs_for_view", None)  # método real, no el mock
    app.queue.current = song
    app._selection = set()
    app.view = "home"
    app.query_one = MagicMock()
    app._fill = MagicMock()
    app.client.get_album_songs = AsyncMock(return_value=tracks)
    app.client.get_album_list = AsyncMock(return_value=[])
    asyncio.run(_raw_load_view()(app, "home"))
    assert app._songs, "home quedó vacío: _show_songs nunca recibió canciones"
    assert [s.title for s in app._songs] == ["Track home"]
