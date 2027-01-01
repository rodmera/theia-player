"""Tests de integración Roon en TheIAPlayerApp + arreglos (a)/(b)/(e) + smoke test headless."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from theiaplayer.app import VIEWS, TheIAPlayerApp
from theiaplayer.models import Album, Song
from theiaplayer.roon_actions import (
    build_artist_header_options,
    build_daily_selection_options,
    merge_spotlight_preserving_existing,
    resolve_album_artist,
)


def test_resolve_album_artist_handles_compilation_flashdance():
    songs = [
        Song(id="1", title="What a Feeling", artist="Irene Cara", album="Flashdance", album_id="fl"),
        Song(id="2", title="Romeo", artist="Donna Summer", album="Flashdance", album_id="fl"),
    ]
    # Sin album_artist explícito y con varios artistas, nunca debe quedar como "Donna Summer".
    assert resolve_album_artist("Donna Summer", songs) == "Varios Artistas"

    # Con album_artist explícito gana siempre album_artist.
    songs[0].album_artist = "Various Artists"
    assert resolve_album_artist("Donna Summer", songs) == "Various Artists"

    # Álbum de un solo artista mantiene su artista.
    solo = [Song(id="3", title="A", artist="New Order", album="PCL", album_id="p")]
    assert resolve_album_artist("New Order", solo) == "New Order"


def test_resolve_album_artist_edge_cases():
    # Lista vacía con y sin hint.
    assert resolve_album_artist("New Order", []) == "New Order"
    assert resolve_album_artist("", []) == "N/A"
    assert resolve_album_artist(None, []) == "N/A"

    # Tracks con artist="".
    empty_artists = [
        Song(id="1", title="T1", artist="", album="A", album_id="a"),
        Song(id="2", title="T2", artist="   ", album="A", album_id="a"),
    ]
    assert resolve_album_artist("Pet Shop Boys", empty_artists) == "Pet Shop Boys"
    assert resolve_album_artist("", empty_artists) == "N/A"

    # Un solo track con featuring minoritario (>= 60% del artista principal) no se convierte en Varios Artistas.
    mostly_psb = [
        Song(id="1", title="T1", artist="Pet Shop Boys", album="Actually", album_id="act"),
        Song(id="2", title="T2", artist="Pet Shop Boys", album="Actually", album_id="act"),
        Song(id="3", title="T3", artist="Pet Shop Boys", album="Actually", album_id="act"),
        Song(id="4", title="T4", artist="Pet Shop Boys", album="Actually", album_id="act"),
        Song(id="5", title="T5", artist="Pet Shop Boys feat. Dusty Springfield", album="Actually", album_id="act"),
    ]
    assert resolve_album_artist("Pet Shop Boys", mostly_psb) == "Pet Shop Boys"
    assert resolve_album_artist("", mostly_psb) == "Varios Artistas"
    assert resolve_album_artist("Varios Artistas", mostly_psb) == "Varios Artistas"


def test_merge_spotlight_preserving_existing_does_not_overwrite_with_na():
    existing = {
        "album": "Yes",
        "artist": "Pet Shop Boys",
        "year": "2009",
        "label": "Parlophone",
        "genre": "Synth-Pop",
        "producer": "Xenomania",
        "composers": "Tennant / Lowe",
        "key_musicians": "Johnny Marr",
    }
    gemini_partial = {
        "album": "Yes",
        "artist": "Pet Shop Boys",
        "year": "N/A",
        "label": "",
        "genre": "N/A",
        "producer": "Xenomania",
        "composers": "N/A",
        "key_musicians": "",
        "trivia": "Nueva trivia.",
        "booklet_notes": "Notas extendidas.",
    }
    merged = merge_spotlight_preserving_existing(existing, gemini_partial)
    assert merged["year"] == "2009"
    assert merged["label"] == "Parlophone"
    assert merged["genre"] == "Synth-Pop"
    assert merged["composers"] == "Tennant / Lowe"
    assert merged["key_musicians"] == "Johnny Marr"
    assert merged["trivia"] == "Nueva trivia."
    assert merged["status"] == "cached"


def test_merge_spotlight_preserving_existing_placeholders():
    existing = {
        "album": "Yes",
        "artist": "Pet Shop Boys",
        "year": "2009",
        "label": "Parlophone",
        "genre": "Synth-Pop",
        "producer": "Xenomania",
        "composers": "Tennant / Lowe",
        "key_musicians": "Johnny Marr",
    }
    gemini_placeholders = {
        "album": "n/a",
        "artist": "Desconocido",
        "year": "Unknown",
        "label": "   ",
        "genre": None,
        "producer": [],
        "composers": "  n/a  ",
        "key_musicians": "DESCONOCIDO",
    }
    merged = merge_spotlight_preserving_existing(existing, gemini_placeholders)
    assert merged["album"] == "Yes"
    assert merged["artist"] == "Pet Shop Boys"
    assert merged["year"] == "2009"
    assert merged["label"] == "Parlophone"
    assert merged["genre"] == "Synth-Pop"
    assert merged["producer"] == "Xenomania"
    assert merged["composers"] == "Tennant / Lowe"
    assert merged["key_musicians"] == "Johnny Marr"

    # Si existing también tiene placeholders, normaliza a "N/A".
    merged_empty = merge_spotlight_preserving_existing(
        {"year": "Unknown", "label": "   ", "genre": None, "producer": []},
        {"year": "n/a", "label": "Desconocido", "genre": [], "producer": None},
    )
    assert merged_empty["year"] == "N/A"
    assert merged_empty["label"] == "N/A"
    assert merged_empty["genre"] == "N/A"
    assert merged_empty["producer"] == "N/A"


def test_prefetch_single_spotlight_preserves_existing_metadata(monkeypatch):
    monkeypatch.setattr(
        "theiaplayer.app._run_gemini_spotlight_query",
        lambda *_a, **_kw: {
            "album": "Flashdance",
            "artist": "Varios Artistas",
            "year": "N/A",
            "label": "",
            "genre": "N/A",
            "trivia": "Soundtrack de 1983.",
        },
    )
    store: dict[str, dict] = {
        "spotlight-fl": {
            "album": "Flashdance",
            "artist": "Varios Artistas",
            "year": "1983",
            "label": "Casablanca",
            "genre": "Synth-Pop",
            "status": "pending",
        }
    }
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.view = "all-songs"
    app.dirs = MagicMock()
    app.dirs.read_cache = MagicMock(side_effect=lambda k: store.get(k))
    app.dirs.write_cache = MagicMock(side_effect=lambda k, v: store.__setitem__(k, v))
    app._spotlight_memory_cache = {}
    app._spotlight_in_flight = set()
    app._current_spotlight_album_id = None

    raw = TheIAPlayerApp._prefetch_single_spotlight_async
    while hasattr(raw, "__wrapped__"):
        raw = raw.__wrapped__
    asyncio.run(raw(app, "fl", "Flashdance", "Varios Artistas"))

    saved = store["spotlight-fl"]
    assert saved["year"] == "1983"
    assert saved["label"] == "Casablanca"
    assert saved["genre"] == "Synth-Pop"
    assert saved["status"] == "cached"


def test_prefetch_single_spotlight_dedup_and_cleanup_on_failure(monkeypatch):
    def _make_app():
        app = TheIAPlayerApp.__new__(TheIAPlayerApp)
        app.view = "all-songs"
        app.dirs = MagicMock()
        app.dirs.read_cache = MagicMock(return_value=None)
        app.dirs.write_cache = MagicMock()
        app._spotlight_memory_cache = {}
        app._spotlight_in_flight = set()
        app._current_spotlight_album_id = None
        return app

    raw = TheIAPlayerApp._prefetch_single_spotlight_async
    while hasattr(raw, "__wrapped__"):
        raw = raw.__wrapped__

    # Deduplicación: si album_id ya está en _spotlight_in_flight no llama a Gemini.
    mock_query = MagicMock(return_value={"trivia": "No debería llamarse"})
    monkeypatch.setattr("theiaplayer.app._run_gemini_spotlight_query", mock_query)
    app = _make_app()
    app._spotlight_in_flight.add("alb-dup")
    asyncio.run(raw(app, "alb-dup", "Dup", "Artist"))
    mock_query.assert_not_called()
    assert "alb-dup" in app._spotlight_in_flight

    # Limpieza cuando Gemini devuelve None.
    monkeypatch.setattr("theiaplayer.app._run_gemini_spotlight_query", lambda *_a, **_kw: None)
    app_none = _make_app()
    asyncio.run(raw(app_none, "alb-none", "NoneAlb", "Artist"))
    assert "alb-none" not in app_none._spotlight_in_flight

    # Limpieza cuando Gemini lanza excepción.
    def _boom(*_a, **_kw):
        raise RuntimeError("gemini error")

    monkeypatch.setattr("theiaplayer.app._run_gemini_spotlight_query", _boom)
    app_err = _make_app()
    asyncio.run(raw(app_err, "alb-err", "ErrAlb", "Artist"))
    assert "alb-err" not in app_err._spotlight_in_flight


def test_radio_view_is_present_in_sidebar_views():
    view_ids = [vid for vid, _label in VIEWS]
    assert "radio" in view_ids


def test_build_artist_header_and_daily_selection_options():
    discography = {
        "albums": [Album(id="a1", name="Power, Corruption & Lies", artist="New Order", year=1983, song_count=8)],
        "eps": [Album(id="e1", name="Peel Sessions", artist="New Order", year=1982, song_count=4)],
        "compilations": [],
        "appearances": [],
    }
    similar = [{"id": "art-jd", "name": "Joy Division"}]
    opts = build_artist_header_options("New Order", "Banda británica de Mánchester.", discography, similar, width=60)
    ids = [o.id for o in opts if o.id]
    text = "\n".join(str(o.prompt) for o in opts)
    assert "BIO" in text
    assert "ÁLBUMES" in text
    assert "EPs & SINGLES" in text
    assert "ARTISTAS SIMILARES" in text
    assert "alb:a1" in ids
    assert "alb:e1" in ids
    assert "sim:art-jd:Joy Division" in ids

    daily = [
        {"album": discography["albums"][0], "category": "reciente", "reason": "Clásico synth-pop"},
        {"album": discography["eps"][0], "category": "joya", "reason": "Sesión en vivo"},
    ]
    dopts = build_daily_selection_options(daily, width=60)
    # 1 encabezado + 1 línea por álbum (sin línea de motivo extra ni líneas en blanco)
    assert len(dopts) == 3
    assert [o.id for o in dopts if not o.disabled] == ["alb:a1", "alb:e1"]
    assert all("Clásico synth-pop" not in str(o.prompt) for o in dopts)


def test_build_daily_selection_options_wraps_cleanly_at_narrow_width():
    from rich.cells import cell_len

    daily = [
        {
            "album": Album(
                id="d1",
                name="All For You (A Dedication To The Nat King Cole Trio)",
                artist="Diana Krall",
                year=1996,
            ),
            "category": "similar",
        },
        {
            "album": Album(id="d2", name="Los Tres MTV Unplugged", artist="Los Tres", year=1996),
            "category": "reciente",
        },
    ]

    for width in (48, 52):
        opts = build_daily_selection_options(daily, width=width)
        action_opts = [o for o in opts if not o.disabled]
        assert len(opts) == 3
        assert [o.id for o in action_opts] == ["alb:d1", "alb:d2"]

        p0 = action_opts[0].prompt.plain
        p1 = action_opts[1].prompt.plain
        p0_flat = " ".join(p0.split())
        p1_flat = " ".join(p1.split())
        assert "All For You (A Dedication To The Nat King Cole Trio) — Diana Krall (1996) [similar]" in p0_flat
        assert "Los Tres MTV Unplugged — Los Tres (1996) [reciente]" in p1_flat
        assert "…" not in p0 and "…" not in p1

        for opt in opts:
            lines = opt.prompt.plain.split("\n")
            assert all(cell_len(ln) <= width for ln in lines)
            assert all(not ln.startswith("  ") for ln in lines[1:])

    wide_opts = build_daily_selection_options(daily, width=100)
    assert "\n" not in wide_opts[1].prompt.plain
    assert "\n" not in wide_opts[2].prompt.plain


def test_action_start_radio_uses_similar_songs_and_diversity():
    seed = Song(id="s1", title="Blue Monday", artist="New Order", album="PCL", album_id="a1", genre="Synth-Pop")
    sim = [
        Song(id="s2", title="T2", artist="New Order", album="Low-Life", album_id="a2", genre="Synth-Pop"),
        Song(id="s3", title="T3", artist="Pet Shop Boys", album="Please", album_id="a3", genre="Synth-Pop"),
        Song(id="s4", title="T4", artist="Depeche Mode", album="Violator", album_id="a4", genre="Synth-Pop"),
    ]
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.client.get_similar_songs = AsyncMock(return_value=sim)
    app._highlighted_song = MagicMock(return_value=seed)
    app.queue = MagicMock(current=seed)
    app._show_songs = MagicMock()
    app._play_songs = MagicMock()
    app._apply_filters = MagicMock(side_effect=lambda songs: songs)
    app.notify = MagicMock()

    raw = TheIAPlayerApp.action_start_radio
    while hasattr(raw, "__wrapped__"):
        raw = raw.__wrapped__
    asyncio.run(raw(app))

    app.client.get_similar_songs.assert_awaited_once_with("s1", size=40)
    app._apply_filters.assert_called_once()
    played = app._play_songs.call_args.args[0]
    assert played[0].id == "s1"
    assert played[1].artist != "New Order"
    assert len(played) == 4


def test_action_start_radio_edge_cases():
    raw = TheIAPlayerApp.action_start_radio
    while hasattr(raw, "__wrapped__"):
        raw = raw.__wrapped__

    # client is None.
    app_no_client = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app_no_client.client = None
    app_no_client._play_songs = MagicMock()
    app_no_client.notify = MagicMock()
    asyncio.run(raw(app_no_client))
    app_no_client._play_songs.assert_not_called()

    # Sin semilla.
    app_no_seed = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app_no_seed.client = MagicMock()
    app_no_seed.client.get_similar_songs = AsyncMock()
    app_no_seed._highlighted_song = MagicMock(return_value=None)
    app_no_seed.queue = MagicMock(current=None)
    app_no_seed._play_songs = MagicMock()
    app_no_seed.notify = MagicMock()
    asyncio.run(raw(app_no_seed))
    app_no_seed.client.get_similar_songs.assert_not_called()
    app_no_seed._play_songs.assert_not_called()
    app_no_seed.notify.assert_called_once()

    seed = Song(id="s1", title="Blue Monday", artist="New Order", album="PCL", album_id="a1", genre="Synth-Pop")
    fallback = [
        Song(id="s2", title="West End Girls", artist="Pet Shop Boys", album="Please", album_id="a2", genre="Synth-Pop"),
    ]

    # Excepción/timeout en get_similar_songs -> fallback a biblioteca por género.
    app_timeout = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app_timeout.client = MagicMock()
    app_timeout.client.get_similar_songs = AsyncMock(side_effect=asyncio.TimeoutError("timeout"))
    app_timeout._load_all_songs_cached = AsyncMock(return_value=fallback)
    app_timeout._highlighted_song = MagicMock(return_value=seed)
    app_timeout.queue = MagicMock(current=seed)
    app_timeout._pcfg = {}
    app_timeout._show_songs = MagicMock()
    app_timeout._play_songs = MagicMock()
    app_timeout.notify = MagicMock()
    asyncio.run(raw(app_timeout))
    app_timeout._load_all_songs_cached.assert_awaited_once()
    assert [s.id for s in app_timeout._play_songs.call_args.args[0]] == ["s1", "s2"]

    # get_similar_songs devuelve [] y biblioteca también vacía -> notifica sin reproducir.
    app_empty = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app_empty.client = MagicMock()
    app_empty.client.get_similar_songs = AsyncMock(return_value=[])
    app_empty._load_all_songs_cached = AsyncMock(return_value=[])
    app_empty._highlighted_song = MagicMock(return_value=seed)
    app_empty.queue = MagicMock(current=seed)
    app_empty._show_songs = MagicMock()
    app_empty._play_songs = MagicMock()
    app_empty.notify = MagicMock()
    asyncio.run(raw(app_empty))
    app_empty._play_songs.assert_not_called()
    assert "No se encontraron" in app_empty.notify.call_args.args[0]


def test_action_show_focus_passes_genres_decades_tags_in_order(monkeypatch):
    captured: dict = {}

    class _FakeFocusModal:
        def __init__(self, genres, decades, available_tags, current=None):
            captured["genres"] = genres
            captured["decades"] = decades
            captured["tags"] = available_tags
            captured["current"] = current

    monkeypatch.setattr("theiaplayer.roon_actions.FocusModal", _FakeFocusModal)
    monkeypatch.setattr(
        "theiaplayer.roon_actions.libfeat.extract_focus_facets",
        lambda *_a, **_kw: {
            "genres": ["Synth-Pop", "Post-Punk"],
            "decades": ["1980s", "1990s"],
            "tags": ["noche", "favorito"],
        },
    )

    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app._load_all_albums_cached = AsyncMock(return_value=[])
    app._load_all_songs_cached = AsyncMock(return_value=[])
    app._get_album_tags_store = MagicMock(return_value=MagicMock())
    app._focus_criteria = None
    app.push_screen = MagicMock()

    raw = TheIAPlayerApp.action_show_focus
    while hasattr(raw, "__wrapped__"):
        raw = raw.__wrapped__
    asyncio.run(raw(app))

    assert captured["genres"] == ["Synth-Pop", "Post-Punk"]
    assert captured["decades"] == ["1980s", "1990s"]
    assert captured["tags"] == ["noche", "favorito"]
    assert captured["current"] is None
    app.push_screen.assert_called_once()


def test_track_selected_ignores_missing_similar_artist_id():
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app._load_artist_songs = MagicMock()
    app.notify = MagicMock()

    event = MagicMock()
    event.option.id = "sim:-1:Externo"
    app._track_selected(event)
    app._load_artist_songs.assert_not_called()
    assert "Externo" in app.notify.call_args.args[0]

    app.notify.reset_mock()
    event.option.id = "sim::SinId"
    app._track_selected(event)
    app._load_artist_songs.assert_not_called()
    assert "SinId" in app.notify.call_args.args[0]


def test_album_tags_modal_callback_writes_only_local_json(tmp_path: Path):
    from theiaplayer.library_features import AlbumTagsStore

    store_path = tmp_path / "album_tags.json"
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app._album_tags_store = AlbumTagsStore(store_path)
    app._editing_tags_album_id = "alb-42"
    app.notify = MagicMock()
    app._on_album_tags_saved(["noche", "favorito"])

    assert store_path.is_file()
    assert app._album_tags_store.get_tags("alb-42") == ["noche", "favorito"]
    assert app._editing_tags_album_id is None


def test_on_album_tags_saved_none_clears_editing_id_without_writing(tmp_path: Path):
    from theiaplayer.library_features import AlbumTagsStore

    store_path = tmp_path / "album_tags.json"
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app._album_tags_store = AlbumTagsStore(store_path)
    app._editing_tags_album_id = "alb-99"
    app.notify = MagicMock()
    app._on_album_tags_saved(None)

    assert app._editing_tags_album_id is None
    assert not store_path.exists()
    app.notify.assert_not_called()


def test_headless_app_startup_and_roon_keybinds_registered():
    async def _run():
        app = TheIAPlayerApp(client=None)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.1)
            actions = {b.action for b in app.BINDINGS if b.action}
            for expected in (
                "show_spotlight_modal",
                "show_stats",
                "show_signal_path",
                "show_focus",
                "show_credits_explorer",
                "start_radio",
                "edit_album_tags",
            ):
                assert expected in actions

    asyncio.run(_run())
