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
    """Home muestra encabezado compacto arriba, canciones inmediatamente después, y reseña compacta debajo."""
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
    app._song_row = lambda s: MagicMock(prompt=s.title, id=s.id, disabled=False)

    header_opts = app._home_album_header_options()
    assert len(header_opts) == 2  # 1 línea título/meta + 1 línea créditos (no 9 filas)

    opts = app._get_tracks_options()
    lines = [str(o.prompt) for o in opts]
    joined = "\n".join(lines)
    assert "Yes — Pet Shop Boys (2009 · Parlophone · Synth-Pop)" in lines[0]
    assert "Xenomania" in lines[1]
    assert "Tennant / Lowe" in lines[1]
    assert "Johnny Marr" in lines[1]
    assert "ALBUM SPOTLIGHT" in joined
    assert "Love etc." in joined
    # Una línea en blanco separa el encabezado del álbum de la primera canción
    assert lines[2] == ""
    assert lines.index("Love etc.") == 3
    assert lines.index("Love etc.") < next(i for i, ln in enumerate(lines) if "ALBUM SPOTLIGHT" in ln)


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
    assert "📌 Alb — Art (1984 · Synth-Pop)" in rendered
    assert "Track home" in rendered
    assert rendered.index("Alb — Art") < rendered.index("Track home")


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


def _home_render_app(
    songs: list[Song],
    *,
    album_id: str | None = "alb-hol",
    spotlight: dict | None = None,
    spotlight_text: str = "",
    current: Song | None = None,
) -> TheIAPlayerApp:
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.view = "home"
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(return_value=None)
    app.dirs.write_cache = MagicMock()
    app._spotlight_memory_cache = {album_id: spotlight} if (album_id and spotlight is not None) else {}
    app._current_spotlight_album_id = album_id
    app._current_spotlight_text = spotlight_text
    app._selection = set()
    app._pcfg = {"columns": {"artist": True, "duration": True}}
    app._songs = songs
    app.queue = MagicMock(current=current)
    return app


def test_home_layout_order_compaction_and_spacing():
    """Home pone tracks arriba antes que reseña, selección diaria y novedades, sin espacios extra."""
    from theiaplayer.new_releases import NewRelease

    s1 = Song(id="s1", title="Running Up That Hill", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=300, track=1)
    s2 = Song(id="s2", title="Jig Of Life (2018 Remaster)", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=244, track=7)
    app = _home_render_app(
        [s1, s2],
        spotlight={
            "album": "Hounds of Love",
            "artist": "Kate Bush",
            "year": "1985",
            "label": "EMI Records",
            "genre": "Art Pop",
            "producer": "Kate Bush",
            "trivia": "Quinto álbum de estudio de Kate Bush, con dos suites diferenciadas.",
        },
        spotlight_text="Quinto álbum de estudio de Kate Bush, con dos suites diferenciadas.",
        current=s2,
    )
    app._daily_selection = [
        {"album": Album(id="d1", name="Discovery", artist="Daft Punk", year=2001), "category": "clásico", "reason": "Motivo largo que no debe duplicar filas"},
        {"album": Album(id="d2", name="Dummy", artist="Portishead", year=1994), "category": "joya", "reason": "Otro motivo"},
    ]
    app._new_releases = [NewRelease("Artist A", f"Release {i}", "Album", f"2026-01-0{i}") for i in range(1, 8)]
    app._new_releases_loading = False

    opts = app._get_tracks_options()
    lines = [str(o.prompt) for o in opts]
    assert lines[0].strip() != "" and lines[-1].strip() != ""
    assert all(not (a.strip() == "" and b.strip() == "") for a, b in zip(lines, lines[1:]))

    idx = lambda needle: next(i for i, ln in enumerate(lines) if needle in ln)
    assert idx("Hounds of Love — Kate Bush") == 0
    assert lines[2] == ""
    assert idx("Running Up That Hill") == 3
    assert idx("Running Up That Hill") < idx("Jig Of Life (2018 Remaster)") < idx("ALBUM SPOTLIGHT") < idx("SELECCIÓN DIARIA") < idx("NOVEDADES DE TUS ARTISTAS")
    assert "Motivo largo" not in "\n".join(lines)
    assert len([o for o in opts if o.id and o.id.startswith("newrel:")]) == 5
    assert "5/7" in lines[idx("NOVEDADES DE TUS ARTISTAS")] and "U" in lines[idx("NOVEDADES DE TUS ARTISTAS")]


def test_home_highlights_current_song_and_refreshes_on_track_change():
    """La canción sonando en home se resalta con ▶ + estilo propio y se actualiza al cambiar de track."""
    s1 = Song(id="s1", title="Running Up That Hill", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=300)
    s2 = Song(id="s2", title="Jig Of Life (2018 Remaster)", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=244)
    app = _home_render_app([s1, s2], spotlight={"album": "Hounds of Love", "artist": "Kate Bush", "year": "1985"}, current=s1)
    captured: list[list] = []
    app._fill = MagicMock(side_effect=lambda _sel, opts, _sub=None: captured.append(opts))

    app._refresh_song_markers()
    rows = {o.id: o.prompt for o in captured[-1] if o.id in ("s1", "s2")}
    assert "▶" in rows["s1"].plain and "▶" not in rows["s2"].plain
    assert any("bold" in str(sp.style) for sp in rows["s1"].spans)
    assert not any("bold" in str(sp.style) for sp in rows["s2"].spans)

    app.queue.current = s2
    app._refresh_song_markers()
    rows = {o.id: o.prompt for o in captured[-1] if o.id in ("s1", "s2")}
    assert "▶" not in rows["s1"].plain and "▶" in rows["s2"].plain
    assert any("bold" in str(sp.style) for sp in rows["s2"].spans)
    assert not any("bold" in str(sp.style) for sp in rows["s1"].spans)


def test_home_interactive_callbacks_preserved():
    """Click/Enter en track, selección diaria y novedades mantienen sus acciones en home."""
    s1 = Song(id="s1", title="Running Up That Hill", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=300)
    s2 = Song(id="s2", title="Hounds of Love", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=182)
    daily_alb = Album(id="d1", name="Discovery", artist="Daft Punk", year=2001)
    app = _home_render_app([s1, s2])
    app._albums, app._daily_albums, app._current_artist_albums = [], [daily_alb], []
    app._play_songs, app._play_album, app.action_show_new_releases = MagicMock(), MagicMock(), MagicMock()

    app._track_selected(MagicMock(option=MagicMock(id="s2")))
    app._play_songs.assert_called_once_with([s1, s2], 1)
    assert app._playback_source == "album"

    app._track_selected(MagicMock(option=MagicMock(id="alb:d1")))
    app._play_album.assert_called_once_with(daily_alb)

    app._track_selected(MagicMock(option=MagicMock(id="newrel:0")))
    app.action_show_new_releases.assert_called_once_with()


def test_highlighted_song_resolves_home_offset_and_rejects_non_song_options():
    """_highlighted_song usa option.id con offset de home, no cae al índice crudo con id=None y maneja OptionDoesNotExist."""
    from types import SimpleNamespace
    from unittest.mock import PropertyMock, patch
    from textual.widgets.option_list import Option, OptionDoesNotExist

    s1, s2 = _song(album_id="a1", title="Uno"), Song(id="s2", title="Dos", artist="Art", album="Alb", album_id="a1", duration=120)
    opts = [
        Option("📌 Alb — Art", disabled=True),
        Option("   Mezcla: Prod", disabled=True),
        Option("Uno", id="s1"),
        Option("Dos", id="s2"),
        Option("💿 Daily", id="alb:d1"),
        Option("💿 NewRel", id="newrel:0"),
    ]

    class _FakeOL:
        highlighted = 0

        def get_option_at_index(self, index: int):
            if not (0 <= index < len(opts)):
                raise OptionDoesNotExist(f"no option at {index}")
            return opts[index]

    ol = _FakeOL()
    app = _home_render_app([s1, s2])
    app.query_one = MagicMock(return_value=ol)
    with patch.object(TheIAPlayerApp, "focused", new_callable=PropertyMock, return_value=SimpleNamespace(id="tracks-list")):
        for idx, expected in [(0, None), (1, None), (2, s1), (3, s2), (4, None), (5, None), (99, None)]:
            ol.highlighted = idx
            assert app._highlighted_song() is expected
        app.query_one = MagicMock(return_value=SimpleNamespace(highlighted=1))
        assert app._highlighted_song() is s2


def test_current_playing_song_clears_play_marker_on_clear_queue_and_matches_without_id():
    """Al limpiar cola, _current_playing_song retorna None (sin stale fallback) y ▶ desaparece; _is_current_song cae a (title, artist, album) sin id."""
    from theiaplayer.playqueue import PlayQueue

    s1 = Song(id="s1", title="Running Up That Hill", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=300)
    s2 = Song(id="s2", title="Hounds of Love", artist="Kate Bush", album="Hounds of Love", album_id="alb-hol", duration=182)
    app = _home_render_app([s1, s2], album_id=None)
    app.queue = PlayQueue()
    app.queue.set_songs([s1, s2], 0)
    app.player, app._now_song, app.mpris = MagicMock(current=s1), s1, None
    app.notify, app._render_queue, app._persist_queue = MagicMock(), MagicMock(), MagicMock()
    app.query_one = MagicMock(return_value=MagicMock())
    captured: list[list] = []
    app._fill = MagicMock(side_effect=lambda _sel, opts, _sub=None: captured.append(opts))

    app._refresh_song_markers()
    assert "▶" in next(o.prompt.plain for o in captured[-1] if o.id == "s1")

    app.action_queue_clear()
    assert app._current_playing_song() is None
    assert all("▶" not in o.prompt.plain for o in captured[-1] if o.id in ("s1", "s2"))

    a = Song(id="", title="Cloudbusting", artist="Kate Bush", album="Hounds of Love", duration=310)
    b = Song(id="", title="Cloudbusting", artist="Kate Bush", album="Hounds of Love", duration=310)
    c = Song(id="", title="The Big Sky", artist="Kate Bush", album="Hounds of Love", duration=281)
    assert app._is_current_song(a, b) is True
    assert app._is_current_song(a, c) is False
    assert app._is_current_song(a, None) is False


def test_spotlight_parsing_edge_cases_and_single_cache_read():
    """_fmt_spotlight_value limpia N/A/None/newlines; context soporta trivia lista y fallback spotlight_text; daily sin álbumes retorna []."""
    from theiaplayer.roon_actions import build_daily_selection_options

    assert TheIAPlayerApp._fmt_spotlight_value("N/A") == ""
    assert TheIAPlayerApp._fmt_spotlight_value("  n/a \n") == ""
    assert TheIAPlayerApp._fmt_spotlight_value(None) == ""
    assert TheIAPlayerApp._fmt_spotlight_value(["  Johnny\nMarr ", None, "", "N/A", "Owen\t\tParker"]) == "Johnny Marr, Owen Parker"
    assert TheIAPlayerApp._fmt_spotlight_value("Hounds\nof\r\nLove   (2018)") == "Hounds of Love (2018)"
    assert build_daily_selection_options([{"album": None, "category": "joya"}], width=80) == []

    app = _home_render_app([_song(album_id="alb-list", title="Tema 1")], album_id="alb-list")
    app._read_spotlight = MagicMock(return_value={
        "album": "Hounds\nof Love",
        "artist": "Kate Bush",
        "trivia": ["Primera parte.", None, "", "Segunda parte."],
    })
    opts = app._get_tracks_options()
    assert "Hounds of Love — Kate Bush" in str(opts[0].prompt)
    assert "Primera parte. Segunda parte." in "\n".join(str(o.prompt) for o in opts)
    assert app._read_spotlight.call_count == 1

    app2 = _home_render_app([], album_id="alb-text-only", spotlight_text="Reseña heredada sin caché.")
    app2._read_spotlight = MagicMock(return_value=None)
    ctx_joined = "\n".join(str(o.prompt) for o in app2._home_spotlight_context_options())
    assert "ALBUM SPOTLIGHT" in ctx_joined and "Reseña heredada sin caché." in ctx_joined


def test_fill_skips_disabled_options_handles_all_disabled_and_sets_home_subtitle():
    """_fill salta encabezados disabled hacia la primera opción habilitada, soporta todo disabled y centraliza border_subtitle en home."""
    from types import SimpleNamespace
    from textual.widgets.option_list import Option

    class _FakeNavList:
        has_focus, highlighted = False, 0

        def __init__(self):
            self.options: list[Option] = []

        def clear_options(self):
            self.options.clear()

        def add_options(self, opts):
            self.options.extend(opts)

        def focus(self):
            pass

    ol, panel = _FakeNavList(), SimpleNamespace(border_subtitle=None)
    app = _home_render_app([_song(album_id="a1", title="Uno"), Song(id="s2", title="Dos", artist="Art", album="Alb", album_id="a1", duration=100)], album_id="a1")
    app._read_spotlight = MagicMock(return_value={"album": "Alb", "artist": "Art", "producer": "Prod"})
    app.query_one = MagicMock(side_effect=lambda sel, *_args: ol if sel == "#tracks-list" else panel)

    app._refresh_song_markers()
    assert ol.highlighted == 3 and ol.options[ol.highlighted].disabled is False
    assert panel.border_subtitle == "2"

    ol.highlighted = None
    app._fill("#tracks-list", [Option("Header", disabled=True), Option("Loading...", disabled=True)], "#tracks-panel")
    assert ol.highlighted == 0



