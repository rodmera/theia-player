"""Regresión del Home / Album Spotlight (restauración completa tras poda 624a4b8)."""

from __future__ import annotations

import asyncio
import inspect
from unittest.mock import AsyncMock, MagicMock

from theiaplayer.app import TheIAPlayerApp, _normalize_spotlight_data, _parse_env_key_value
from theiaplayer.models import Album, Song


def _song(album_id: str = "alb-1", title: str = "Tema") -> Song:
    return Song(
        id="s1",
        title=title,
        artist="Art",
        album="Alb",
        album_id=album_id,
        duration=100,
        year=1984,
        genre="Synth-Pop",
    )


def _home_app(album_id: str = "68TD6ySy8TnALZNZVNHYOp") -> TheIAPlayerApp:
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(return_value=None)
    app.dirs.write_cache = MagicMock()
    app.notify = MagicMock()
    app._connection_trouble = MagicMock()
    app._load_art = MagicMock()
    app._fetch_spotlight_trivia_async = MagicMock()
    app._spotlight_memory_cache = {}
    app._spotlight_in_flight = set()
    app._songs = []
    app._playlists = []
    app._albums = []
    app.view = "home"
    app.queue = MagicMock()
    app.queue.current = MagicMock(album_id=album_id, album="Alb", artist="Art")
    app.queue.songs = []
    app._fetch_songs_for_view = AsyncMock(return_value=[])
    app._pcfg = {"filters": {}}
    return app


def _fetch_app(current=None, albums=None, album_songs=None, spotlight_cache=None) -> TheIAPlayerApp:
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.client.get_album_songs = AsyncMock(return_value=album_songs or [])
    app.client.get_album_list = AsyncMock(return_value=albums or [])
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(side_effect=lambda k: spotlight_cache if k.startswith("spotlight-") else None)
    app.dirs.write_cache = MagicMock()
    app._spotlight_memory_cache = {}
    app._spotlight_in_flight = set()
    app._fetch_spotlight_trivia_async = MagicMock()
    app.queue = MagicMock()
    app.queue.current = current
    return app


def _raw_load_view():
    fn = TheIAPlayerApp._load_view
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    assert inspect.iscoroutinefunction(fn), "_load_view envuelto en worker inesperado"
    return fn


def _raw_fetch():
    fn = TheIAPlayerApp._fetch_songs_for_view
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    assert inspect.iscoroutinefunction(fn)
    return fn


def test_load_view_home_with_album_does_not_crash():
    app = _home_app()
    app._show_songs = MagicMock()
    asyncio.run(_raw_load_view()(app, "home"))
    app._fetch_songs_for_view.assert_awaited_once_with("home")


def test_fetch_home_uses_current_song_album_and_reads_spotlight():
    song = _song(album_id="alb-actual")
    tracks = [_song(album_id="alb-actual", title="Uno")]
    cached = {
        "album": "Yes",
        "artist": "Pet Shop Boys",
        "year": "2009",
        "label": "Parlophone",
        "genre": "Synth-Pop",
        "producer": "Xenomania",
        "composers": "Tennant / Lowe",
        "key_musicians": "Johnny Marr (guitarra)",
        "trivia": "Grabado con el colectivo británico Xenomania.",
    }
    app = _fetch_app(current=song, album_songs=tracks, spotlight_cache=cached)
    out = asyncio.run(_raw_fetch()(app, "home"))
    assert out == tracks
    app.client.get_album_songs.assert_awaited_once_with("alb-actual")
    app.client.get_album_list.assert_not_awaited()
    assert app._current_spotlight_album_id == "alb-actual"
    assert app._current_spotlight_text == cached["trivia"]
    app._fetch_spotlight_trivia_async.assert_not_called()


def test_fetch_home_album_of_day_when_nothing_playing(monkeypatch):
    monkeypatch.setattr("theiaplayer.app.get_gemini_api_key", lambda: None)
    albums = [Album(id="a1", name="Disco", artist="X"), Album(id="a2", name="Otro", artist="Y")]
    tracks = [_song(album_id="a2", title="Solo del elegido")]
    app = _fetch_app(current=None, albums=albums, album_songs=tracks)
    out = asyncio.run(_raw_fetch()(app, "home"))
    assert out == tracks
    app.client.get_album_list.assert_awaited_once_with("recent", size=30)
    called_with = app.client.get_album_songs.await_args.args[0]
    assert called_with in ("a1", "a2")
    assert app._read_spotlight(called_with) is not None


def test_home_renders_full_spotlight_credits_trivia_and_tracks():
    """Home muestra la ficha completa de Album Spotlight (sello, mezcla, autor, músicos, trivia) y las canciones debajo."""
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.view = "home"
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(return_value=None)
    app._spotlight_memory_cache = {
        "alb-yes": {
            "album": "Yes",
            "artist": "Pet Shop Boys",
            "year": "2009",
            "label": "Parlophone",
            "genre": "Synth-Pop",
            "producer": "Xenomania",
            "composers": "Tennant / Lowe",
            "key_musicians": "Johnny Marr (guitarra)",
            "trivia": "Décimo álbum de estudio, coescrito con el equipo de Xenomania.",
        }
    }
    app._current_spotlight_album_id = "alb-yes"
    app._current_spotlight_text = "Décimo álbum de estudio, coescrito con el equipo de Xenomania."
    app._songs = [_song(album_id="alb-yes", title="Love etc.")]
    app.queue = MagicMock()
    app.queue.current = None
    app._song_row = lambda s: MagicMock(prompt=s.title)

    opts = app._get_tracks_options()
    joined = "\n".join(str(o.prompt) for o in opts)
    assert "ALBUM SPOTLIGHT" in joined
    assert "Parlophone" in joined
    assert "Xenomania" in joined
    assert "Tennant / Lowe" in joined
    assert "Johnny Marr" in joined
    assert "Love etc." in joined


def test_fetch_home_empty_library_returns_empty():
    app = _fetch_app(current=None, albums=[])
    assert asyncio.run(_raw_fetch()(app, "home")) == []


def test_load_view_home_populates_tracks_list():
    song = _song(album_id="alb-home")
    tracks = [_song(album_id="alb-home", title="Track home")]
    app = _home_app(album_id="alb-home")
    app.__dict__.pop("_fetch_songs_for_view", None)
    app.queue.current = song
    app.client.get_album_songs = AsyncMock(return_value=tracks)
    app.query_one = MagicMock(return_value=MagicMock(size=MagicMock(width=80)))
    app._fill = MagicMock()
    app._song_row = lambda s: MagicMock(prompt=s.title)

    asyncio.run(_raw_load_view()(app, "home"))
    assert app._songs == tracks
    assert app._fill.called
    rendered = "\n".join(str(o.prompt) for o in app._fill.call_args.args[1])
    assert "ALBUM SPOTLIGHT" in rendered
    assert "Track home" in rendered


def test_home_without_context_renders_only_tracks():
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.view = "home"
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(return_value=None)
    app._songs = []
    assert app._get_tracks_options() == []


def test_load_view_clears_stale_spotlight_text_on_cache_miss():
    """Blocker 1: cambiar a un álbum sin caché no debe arrastrar la trivia del álbum previo."""
    app = _home_app(album_id="alb-new")
    app._current_spotlight_text = "Trivia vieja del álbum anterior"
    app._show_songs = MagicMock()
    asyncio.run(_raw_load_view()(app, "home"))
    assert app._current_spotlight_text == ""


def test_normalize_spotlight_data_handles_lists_and_invalid_types():
    """Blocker 2: payload no-dict devuelve None; listas se normalizan a str sin crashear textwrap."""
    assert _normalize_spotlight_data(["not", "a", "dict"]) is None
    norm = _normalize_spotlight_data({
        "album": "Yes",
        "trivia": ["Dato 1.", "Dato 2."],
        "key_musicians": ["Johnny Marr", "Owen Parker"],
        "year": 2009,
    })
    assert norm == {
        "album": "Yes",
        "trivia": "Dato 1. Dato 2.",
        "key_musicians": "Johnny Marr, Owen Parker",
        "year": "2009",
    }


def test_should_fetch_spotlight_respects_cached_and_failure_cooldown():
    """Blocker 3: no reintenta en bucle si ya está cached o dentro del cooldown de fallo."""
    import time as _time

    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    assert app._should_fetch_spotlight(None) is True
    assert app._should_fetch_spotlight({"status": "cached", "trivia": "ok", "producer": ""}) is False
    assert app._should_fetch_spotlight({"status": "failed", "failed_at": _time.time()}) is False
    assert app._should_fetch_spotlight({"status": "failed", "failed_at": _time.time() - 400}) is True


def test_parse_env_key_value_strips_inline_comments_and_shell_vars():
    assert _parse_env_key_value('"abc123" # comment') == "abc123"
    assert _parse_env_key_value("abc123 # comment") == "abc123"
    assert _parse_env_key_value("$OTHER_VAR") == ""


def test_prefetch_failure_records_cooldown_and_hides_empty_stub(monkeypatch):
    """Gate 2 Blocker: un fallo en prefetch persiste failed_at para frenar reintentos y no muestra ficha N/A."""
    monkeypatch.setattr("theiaplayer.app._run_gemini_spotlight_query", lambda *a, **k: None)
    app = _fetch_app()
    app.view = "home"
    app._current_spotlight_album_id = "alb-fail"
    raw_prefetch = TheIAPlayerApp._prefetch_single_spotlight_async
    while hasattr(raw_prefetch, "__wrapped__"):
        raw_prefetch = raw_prefetch.__wrapped__
    asyncio.run(raw_prefetch(app, "alb-fail", "Disco", "Artista"))
    cached = app._read_spotlight("alb-fail")
    assert cached and cached["status"] == "failed" and cached["failed_at"] > 0
    assert app._should_fetch_spotlight(cached) is False
    assert app._home_spotlight_options() == []


def test_read_spotlight_ignores_corrupt_non_dict_cache():
    app = _fetch_app()
    app.dirs.read_cache = MagicMock(return_value=["corrupt", "list"])
    assert app._read_spotlight("alb-corrupt") is None


