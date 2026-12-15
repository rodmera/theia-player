from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from theiaplayer.api import SubsonicClient
from theiaplayer.app import TheIAPlayerApp as TheiaPlayer
from theiaplayer.models import Playlist, Song


@pytest.mark.asyncio
async def test_api_remove_from_playlist_and_delete_playlist() -> None:
    client = SubsonicClient.__new__(SubsonicClient)
    client._get = AsyncMock(return_value={})
    await client.remove_from_playlist("pl-1", [3, 1])
    client._get.assert_awaited_with("updatePlaylist", playlistId="pl-1", songIndexToRemove=["3", "1"])

    await client.delete_playlist("pl-1")
    client._get.assert_awaited_with("deletePlaylist", id="pl-1")

    client._get.reset_mock()
    await client.remove_from_playlist("pl-1", [])
    client._get.assert_not_awaited()


@pytest.mark.asyncio
async def test_playlist_append_partial_failure_preserves_selection(tmp_path) -> None:
    app = TheiaPlayer.__new__(TheiaPlayer)
    s1 = Song(id="s1", title="Uno", artist="A", album="Al", duration=100)
    app._selection = {"s1"}
    app._playlists = [Playlist(id="pl-1", name="Rock", song_count=1), Playlist(id="pl-2", name="Jazz", song_count=0)]
    app._mutations = 0
    app.dirs = SimpleNamespace(cache_dir=tmp_path)
    app.client = SimpleNamespace(add_to_playlist=AsyncMock(side_effect=[None, RuntimeError("boom")]))
    app.notify = MagicMock()
    app._render_tracks = MagicMock()
    app._load_playlists = MagicMock()

    (tmp_path / "playlist-songs-pl-1.json").write_text("[]", encoding="utf-8")
    (tmp_path / "playlist-songs-pl-2.json").write_text("[]", encoding="utf-8")
    await TheiaPlayer._playlist_append_many.__wrapped__(app, ["pl-1", "pl-2"], [s1])
    assert app._selection == {"s1"}
    assert not (tmp_path / "playlist-songs-pl-1.json").exists()
    assert (tmp_path / "playlist-songs-pl-2.json").exists()


def test_action_queue_remove_tracks_y_sidebar_playlist(monkeypatch) -> None:
    app = TheiaPlayer.__new__(TheiaPlayer)
    s1 = Song(id="s1", title="Uno", artist="A", album="Al", duration=100)
    app._songs = [s1]
    app._selection = set()
    app._playlists = [Playlist(id="pl-1", name="Rock", song_count=1)]
    app.view = "pl:pl-1"
    app._playlist_remove_tracks = MagicMock()
    app._playlist_delete = MagicMock()
    app.push_screen = MagicMock()

    ol_t = SimpleNamespace(highlighted=0)
    ol_s = SimpleNamespace(highlighted=0, get_option_at_index=lambda _i: SimpleNamespace(id="pin:pl:pl-1"))
    app.query_one = lambda sel, *_a: ol_t if sel == "#tracks-list" else ol_s

    monkeypatch.setattr(TheiaPlayer, "focused", property(lambda _self: SimpleNamespace(id="tracks-list")))
    TheiaPlayer.action_queue_remove(app)
    app._playlist_remove_tracks.assert_called_once_with("pl-1", ["s1"])

    monkeypatch.setattr(TheiaPlayer, "focused", property(lambda _self: SimpleNamespace(id="sidebar-list")))
    TheiaPlayer.action_queue_remove(app)
    _modal, cb = app.push_screen.call_args.args
    cb("no")
    app._playlist_delete.assert_not_called()
    cb("yes")
    app._playlist_delete.assert_called_once_with("pl-1")


@pytest.mark.asyncio
async def test_playlist_multiselect_add_remove_and_delete(tmp_path, monkeypatch) -> None:
    app = TheiaPlayer.__new__(TheiaPlayer)
    s0 = Song(id="s0", title="Cero", artist="A", album="Al", duration=100)
    s1 = Song(id="s1", title="Uno", artist="A", album="Al", duration=100)
    s2 = Song(id="s2", title="Dos", artist="A", album="Al", duration=100)
    s_q = Song(id="sq", title="En Cola", artist="B", album="Bl", duration=90)
    app._songs = [s1, s2]
    app._selection = {"s1", "s2"}
    app._playlists = [Playlist(id="pl-1", name="Rock", song_count=3), Playlist(id="pl-2", name="Jazz", song_count=0)]
    app._mutations = 0
    app.view = "pl:pl-1"
    app.dirs = SimpleNamespace(
        cache_dir=tmp_path,
        load_state=MagicMock(return_value={"pins": [{"id": "pl:pl-1", "name": "Rock"}]}),
        save_state=MagicMock(),
    )
    app.client = SimpleNamespace(
        create_playlist=AsyncMock(),
        add_to_playlist=AsyncMock(),
        get_playlist_songs=AsyncMock(return_value=[s0, s1, s2]),
        remove_from_playlist=AsyncMock(),
        delete_playlist=AsyncMock(),
    )
    app.notify = MagicMock()
    app._render_tracks = MagicMock()
    app._load_playlists = MagicMock()
    app._load_view = MagicMock()
    app.push_screen = MagicMock()
    app._highlighted_song = MagicMock(return_value=s_q)
    app._playlist_append_many = MagicMock()

    # 1a. En #tracks-list, action_playlist_add usa multi-selección y llama _playlist_append_many
    monkeypatch.setattr(TheiaPlayer, "focused", property(lambda _self: SimpleNamespace(id="tracks-list")))
    TheiaPlayer.action_playlist_add(app)
    modal, picked = app.push_screen.call_args.args
    assert "2 tracks" in modal._title
    picked({"action": "add", "playlist_ids": ["pl-1", "pl-2"]})
    app._playlist_append_many.assert_called_once_with(["pl-1", "pl-2"], [s1, s2])

    # 1b. En #queue-list, action_playlist_add ignora _selection de tracks y usa el track de la cola
    monkeypatch.setattr(TheiaPlayer, "focused", property(lambda _self: SimpleNamespace(id="queue-list")))
    TheiaPlayer.action_playlist_add(app)
    modal_q, _ = app.push_screen.call_args.args
    assert "En Cola" in modal_q._title

    # 1c. En #tracks-list si _selection trae IDs de otra vista, cae a _highlighted_song
    app._selection = {"id_de_otra_vista"}
    monkeypatch.setattr(TheiaPlayer, "focused", property(lambda _self: SimpleNamespace(id="tracks-list")))
    TheiaPlayer.action_playlist_add(app)
    modal_fb, _ = app.push_screen.call_args.args
    assert "En Cola" in modal_fb._title
    app._selection = {"s1", "s2"}

    # 2. _playlist_append_many con 2 playlists limpia _selection una vez
    await TheiaPlayer._playlist_append_many.__wrapped__(app, ["pl-1", "pl-2"], [s1, s2])
    assert app.client.add_to_playlist.await_count == 2
    assert app._selection == set()

    # 3. _playlist_remove_tracks resuelve índices reales en servidor (s1=1, s2=2) e invalida caché
    (tmp_path / "playlist-songs-pl-1.json").write_text("[]", encoding="utf-8")
    await TheiaPlayer._playlist_remove_tracks.__wrapped__(app, "pl-1", ["s1", "s2"])
    app.client.remove_from_playlist.assert_awaited_with("pl-1", [2, 1])
    assert not (tmp_path / "playlist-songs-pl-1.json").exists()
    app._load_view.assert_called_with("pl:pl-1")

    # 3b. Si el servidor ya no tiene esos tracks (ordered vacío), limpia selección y resincroniza vista
    app._selection = {"s1"}
    app.client.get_playlist_songs = AsyncMock(return_value=[s0])
    app.client.remove_from_playlist.reset_mock()
    await TheiaPlayer._playlist_remove_tracks.__wrapped__(app, "pl-1", ["s1"])
    app.client.remove_from_playlist.assert_not_awaited()
    assert app._selection == set()
    app._load_view.assert_called_with("pl:pl-1")

    # 4. _playlist_delete quita pin huérfano y recarga a all-songs si estaba viendo esa playlist
    await TheiaPlayer._playlist_delete.__wrapped__(app, "pl-1")
    app.client.delete_playlist.assert_awaited_with("pl-1")
    app.dirs.save_state.assert_called_once_with({"pins": []})
    app._load_view.assert_called_with("all-songs")

    # 5. Guards de ruta insegura, duplicados, concurrencia (_playlist_busy) y state malformado
    outside = tmp_path.parent / "evil.json"
    outside.write_text("keep", encoding="utf-8")
    TheiaPlayer._unlink_playlist_cache(app, "x/../../evil")
    assert outside.exists()
    outside.unlink()

    # Si s1 está duplicada en la playlist y solo se pidió borrar ["s1"], borra 1 sola ocurrencia
    app.client.get_playlist_songs = AsyncMock(return_value=[s0, s1, s1])
    app.client.remove_from_playlist.reset_mock()
    await TheiaPlayer._playlist_remove_tracks.__wrapped__(app, "pl-1", ["s1"])
    app.client.remove_from_playlist.assert_awaited_with("pl-1", [1])

    app._playlist_busy = True
    app.client.delete_playlist.reset_mock()
    app.client.add_to_playlist.reset_mock()
    app.client.remove_from_playlist.reset_mock()
    await TheiaPlayer._playlist_delete.__wrapped__(app, "pl-1")
    await TheiaPlayer._playlist_append_many.__wrapped__(app, ["pl-1"], [s1])
    await TheiaPlayer._playlist_remove_tracks.__wrapped__(app, "pl-1", ["s1"])
    app.client.delete_playlist.assert_not_awaited()
    app.client.add_to_playlist.assert_not_awaited()
    app.client.remove_from_playlist.assert_not_awaited()
    app._playlist_busy = False

    app._selection = {"s1", "s_new"}
    await TheiaPlayer._playlist_create.__wrapped__(app, "Nueva", [s1])
    app.client.create_playlist.assert_awaited_with("Nueva", ["s1"])
    assert app._selection == {"s_new"}

    app.dirs.load_state = MagicMock(return_value={"pins": "corrupt"})
    await TheiaPlayer._playlist_delete.__wrapped__(app, "pl-1")

    # 6. Error de red/API en create/remove/delete siempre libera _playlist_busy y _mutations
    app.client.create_playlist = AsyncMock(side_effect=TimeoutError("timeout"))
    await TheiaPlayer._playlist_create.__wrapped__(app, "Fail", [s1])
    assert app._playlist_busy is False and app._mutations == 0
    app.client.remove_from_playlist = AsyncMock(side_effect=RuntimeError("err"))
    app.client.get_playlist_songs = AsyncMock(return_value=[s1])
    await TheiaPlayer._playlist_remove_tracks.__wrapped__(app, "pl-1", ["s1"])
    assert app._playlist_busy is False and app._mutations == 0
    app.client.delete_playlist = AsyncMock(side_effect=RuntimeError("err"))
    await TheiaPlayer._playlist_delete.__wrapped__(app, "pl-1")
    assert app._playlist_busy is False and app._mutations == 0
