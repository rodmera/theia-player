"""Snapshot de atajos de 57ce2ed + verificación de no-colisión en Input/Select + 3 minors."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from theiaplayer.api import SubsonicClient
from theiaplayer.app import TheIAPlayerApp
from theiaplayer.library_features import categorize_artist_discography
from theiaplayer.models import Album, Song
from theiaplayer.roon_modals import AlbumTagsModal, CreditsExplorerModal, FocusModal
from theiaplayer.screens import SearchModal

# Snapshot exacto de los 36 bindings activos en `57ce2ed` (theiaplayer/config.py build_bindings).
SNAPSHOT_57CE2ED_BINDINGS: dict[str, str] = {
    "space": "play_pause",
    "n": "next_track",
    "b": "prev_track",
    "slash": "search",
    "s": "toggle_shuffle",
    "r": "cycle_repeat",
    "left": "seek(-5)",
    "right": "seek(5)",
    "shift+left": "seek(-30)",
    "shift+right": "seek(30)",
    "minus": "volume(-5)",
    "plus,equals_sign": "volume(5)",
    "m": "mute",
    "a": "enqueue(False)",
    "A": "enqueue(True)",
    "x": "queue_remove",
    "X": "queue_clear",
    "ctrl+up": "queue_move(-1)",
    "ctrl+down": "queue_move(1)",
    "f": "star",
    "S": "share",
    "L": "show_lyrics",
    "e": "go_to_album",
    "E": "go_to_artist",
    "v": "toggle_selection",
    "p": "playlist_add",
    "N": "toggle_notifications",
    "h": "focus_panel(-1)",
    "l": "focus_panel(1)",
    "R": "refresh",
    "t": "cycle_kit_theme",
    "T": "change_theme",
    "i": "toggle_pin",
    "backspace,escape,alt+left": "go_back",
    "question_mark": "help",
    "q": "quit",
}


def test_all_57ce2ed_bindings_preserved_and_new_roon_keys_distinct():
    app = TheIAPlayerApp(client=None)
    actual = {b.key: b.action for b in app.BINDINGS}
    for key, action in SNAPSHOT_57CE2ED_BINDINGS.items():
        assert actual.get(key) == action, f"Regresión en binding {key}: {actual.get(key)} != {action}"
    new_keys = {
        "C": "show_spotlight_modal",
        "I": "show_stats",
        "Y": "show_signal_path",
        "F": "show_focus",
        "K": "show_credits_explorer",
        "o": "start_radio",
        "M": "edit_album_tags",
        "D": "show_eq_modal",
        "U": "show_new_releases",
        "H": "show_listening_history",
    }
    for key, action in new_keys.items():
        assert actual.get(key) == action
    assert len(set(new_keys)) == len(new_keys)
    # Ninguna tecla nueva debe pisar su par de distinta caja en BINDINGS.
    for key in ("C", "K", "o", "F", "I", "Y", "M", "D", "U", "H"):
        swapped = key.swapcase()
        assert actual.get(swapped) != new_keys[key]


def test_inputs_in_modals_accept_roon_letters_without_firing_bindings():
    async def _run():
        app = TheIAPlayerApp(client=None)
        async with app.run_test(size=(120, 36)) as pilot:
            # CreditsExplorerModal
            app.push_screen(CreditsExplorerModal({"p1": {"name": "Paul", "roles": ["producer"], "albums": []}}))
            await pilot.pause(0.05)
            for ch in "aACKoFIYMk":
                await pilot.press(ch)
            assert app.screen.query_one("#credits-search").value == "aACKoFIYMk"
            await pilot.press("escape")
            await pilot.pause(0.05)

            # AlbumTagsModal
            app.push_screen(AlbumTagsModal("Disco", [], ["rock"]))
            await pilot.pause(0.05)
            inp = app.screen.query_one("#tags-input")
            inp.focus()
            await pilot.pause(0.05)
            for ch in "CKoFIYM":
                await pilot.press(ch)
            assert inp.value == "CKoFIYM"
            await pilot.press("escape")
            await pilot.pause(0.05)

            # SearchModal
            app.push_screen(SearchModal())
            await pilot.pause(0.05)
            sinp = app.screen.query_one("#search-input")
            sinp.focus()
            await pilot.pause(0.05)
            for ch in "aACKoFIYMq":
                await pilot.press(ch)
            assert sinp.value == "aACKoFIYMq"
            await pilot.press("escape")
            await pilot.pause(0.05)

            # FocusModal con Select cerrado: letras de app no filtran acciones
            app.push_screen(FocusModal(["Rock", "Jazz"], ["1980s"], ["noche"]))
            await pilot.pause(0.05)
            sel = app.screen.query_one("#focus-decade")
            sel.focus()
            await pilot.pause(0.05)
            for ch in "CKoFIYM":
                await pilot.press(ch)
            assert isinstance(app.screen, FocusModal)

    asyncio.run(_run())


def test_get_all_albums_edge_cases():
    # page <= 0 -> ValueError
    async def _bad_page():
        client = SubsonicClient("http://localhost:4533", "u", "t", "s", art_dir=MagicMock())
        try:
            await client.get_all_albums(page=0)
        finally:
            await client.close()

    with pytest.raises(ValueError):
        asyncio.run(_bad_page())

    # Servidor ignora offset: corta sin bucle infinito ni duplicados
    calls = 0

    def stuck_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        batch = [{"id": f"a{i}", "name": f"A{i}", "artist": "Art"} for i in range(5)]
        return httpx.Response(200, json={"subsonic-response": {"status": "ok", "albumList2": {"album": batch}}})

    async def _stuck():
        client = SubsonicClient("http://localhost:4533", "u", "t", "s", art_dir=MagicMock())
        await client._http.aclose()
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(stuck_handler))
        try:
            return await client.get_all_albums(page=5)
        finally:
            await client.close()

    out = asyncio.run(_stuck())
    assert calls == 2
    assert len(out) == 5

    # Fallo parcial en página 2 conserva los álbumes de página 1
    def partial_fail(req: httpx.Request) -> httpx.Response:
        if int(req.url.params.get("offset", "0")) == 0:
            batch = [{"id": f"a{i}", "name": f"A{i}", "artist": "Art"} for i in range(3)]
            return httpx.Response(200, json={"subsonic-response": {"status": "ok", "albumList2": {"album": batch}}})
        raise httpx.ReadTimeout("timeout", request=req)

    async def _partial():
        client = SubsonicClient("http://localhost:4533", "u", "t", "s", art_dir=MagicMock())
        await client._http.aclose()
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(partial_fail))
        try:
            return await client.get_all_albums(page=3)
        finally:
            await client.close()

    assert len(asyncio.run(_partial())) == 3


def test_get_all_albums_paginates_past_500():
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        offset = int(req.url.params.get("offset", "0"))
        calls.append(offset)
        if offset == 0:
            batch = [{"id": f"a{i}", "name": f"A{i}", "artist": "Art"} for i in range(500)]
        else:
            batch = [{"id": f"a{500 + i}", "name": f"A{500 + i}", "artist": "Art"} for i in range(120)]
        return httpx.Response(200, json={"subsonic-response": {"status": "ok", "albumList2": {"album": batch}}})

    async def _run():
        client = SubsonicClient("http://localhost:4533", "u", "t", "s", art_dir=MagicMock())
        await client._http.aclose()
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            albums = await client.get_all_albums("alphabeticalByName", page=500)
        finally:
            await client.close()
        return albums

    albums = asyncio.run(_run())
    assert calls == [0, 500]
    assert len(albums) == 620


def test_categorize_discography_no_false_positive_ep_in_release_type():
    albums = [
        Album(id="1", name="Concept Work", artist="Band", year=2020, release_type="concept"),
        Album(id="2", name="Deep Cuts", artist="Band", year=2021, release_type="deep"),
        Album(id="3", name="Early Days E.P.", artist="Band", year=2019, release_type="album"),
        Album(id="4", name="Live at Home", artist="Band", year=2022, release_type="live"),
        Album(id="5", name="R.E.P. Anthem", artist="Band", year=2018, release_type="album"),
        Album(id="6", name="E.P.I.C.", artist="Band", year=2017, release_type="album"),
        Album(id="7", name="Archive", artist="Band", year=2016, release_type="singles"),
        Album(id="8", name="Box", artist="Band", year=2015, release_type="compilations"),
    ]
    res = categorize_artist_discography(albums, "Band")
    assert [a.id for a in res["albums"]] == ["2", "1", "5", "6"]
    assert [a.id for a in res["eps"]] == ["3", "7"]
    assert [a.id for a in res["compilations"]] == ["4", "8"]


def test_action_start_radio_handles_punctuation_only_genre_and_network_error():
    seed = Song(id="s1", title="Tema 1", artist="A", album="Alb", album_id="a1", genre=" / , ")
    all_songs = [
        seed,
        Song(id="s2", title="Tema 2", artist="B", album="Alb2", album_id="a2", genre="!!!"),
        Song(id="s3", title="Tema 3", artist="C", album="Alb3", album_id="a3", genre="Jazz"),
    ]
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.client.get_similar_songs = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
    app._load_all_songs_cached = AsyncMock(return_value=all_songs)
    app._highlighted_song = MagicMock(return_value=seed)
    app.queue = MagicMock(current=seed)
    app._show_songs = MagicMock()
    app._play_songs = MagicMock()
    app.notify = MagicMock()
    app._apply_filters = lambda songs: songs

    raw = TheIAPlayerApp.action_start_radio
    while hasattr(raw, "__wrapped__"):
        raw = raw.__wrapped__
    asyncio.run(raw(app))

    played_ids = {s.id for s in app._play_songs.call_args.args[0]}
    assert played_ids == {"s1", "s2", "s3"}


def test_action_start_radio_normalizes_diacritics_and_multi_genres():
    seed = Song(id="s1", title="Tema 1", artist="A", album="Alb", album_id="a1", genre="Electrónica / Ambient")
    all_songs = [
        seed,
        Song(id="s2", title="Tema 2", artist="B", album="Alb2", album_id="a2", genre="Electronica"),
        Song(id="s3", title="Tema 3", artist="C", album="Alb3", album_id="a3", genre="Jazz"),
        Song(id="s4", title="Tema 4", artist="D", album="Alb4", album_id="a4", genre="Ambient"),
    ]
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.client.get_similar_songs = AsyncMock(return_value=[])
    app._load_all_songs_cached = AsyncMock(return_value=all_songs)
    app._highlighted_song = MagicMock(return_value=seed)
    app.queue = MagicMock(current=seed)
    app._show_songs = MagicMock()
    app._play_songs = MagicMock()
    app.notify = MagicMock()
    app._apply_filters = lambda songs: songs

    raw = TheIAPlayerApp.action_start_radio
    while hasattr(raw, "__wrapped__"):
        raw = raw.__wrapped__
    asyncio.run(raw(app))

    played_ids = {s.id for s in app._play_songs.call_args.args[0]}
    assert played_ids == {"s1", "s2", "s4"}
