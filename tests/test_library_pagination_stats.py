"""Regresión: estadísticas y vistas completas no deben truncarse en 5.000 canciones ni 500 álbumes."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from theiaplayer.api import SubsonicClient
from theiaplayer.app import TheIAPlayerApp
from theiaplayer.models import Album, Song
from theiaplayer.roon_actions import RoonActionsMixin


@pytest.mark.asyncio
async def test_get_all_songs_paginates_past_5000_handles_malformed_json_and_stops_on_dupes(tmp_path) -> None:
    client = SubsonicClient("http://localhost:4533", "u", "tok", "salt", tmp_path)
    total = 6200

    async def fake_get(_endpoint: str, **params):
        offset = int(params.get("songOffset", 0))
        size = int(params.get("songCount", 500))
        chunk = [
            {"id": f"s-{i}", "title": f"T{i}", "artist": "A", "album": "Al"}
            for i in range(offset, min(total, offset + size))
        ]
        return {"searchResult3": {"song": chunk}}

    client._get = fake_get  # type: ignore[method-assign]
    songs = await client.get_all_songs()
    assert len(songs) == total
    assert songs[0].id == "s-0" and songs[-1].id == f"s-{total - 1}"

    # Respuestas malformadas (searchResult3=None, song no-lista) no lanzan AttributeError/TypeError
    client._get = AsyncMock(return_value={"searchResult3": None})  # type: ignore[method-assign]
    assert await client.get_all_songs() == []
    client._get = AsyncMock(return_value={"searchResult3": {"song": {"id": "not-a-list"}}})  # type: ignore[method-assign]
    assert await client.get_all_songs() == []

    # Servidor buggy que repite páginas con ítems sin id -> corta tras 1 página sin bucle de 200 requests
    calls = 0

    async def fake_no_id_repeat(_ep: str, **_p):
        nonlocal calls
        calls += 1
        return {"searchResult3": {"song": [{"id": "", "title": f"T{i}", "artist": "A", "album": "Al", "track": i} for i in range(500)]}}

    client._get = fake_no_id_repeat  # type: ignore[method-assign]
    deduped = await client.get_all_songs()
    assert len(deduped) == 500 and calls == 2


@pytest.mark.asyncio
async def test_cached_loaders_refresh_legacy_caps_handle_corrupt_empty_partial_timeout_and_complete_flag() -> None:
    class _Host(RoonActionsMixin):
        def __init__(self) -> None:
            self.dirs = MagicMock()
            self.client = MagicMock()

    host = _Host()
    # 1. Legacy cap sin flag complete -> refresca desde API y guarda complete=True
    host.dirs.read_cache.side_effect = lambda key: (
        {"albums": [{"id": f"a-{i}", "name": f"A{i}"} for i in range(500)]}
        if key == "albums-albums-all"
        else {"songs": [{"id": f"s-{i}", "title": f"S{i}"} for i in range(5000)]}
    )
    host.client.get_all_albums = AsyncMock(return_value=[Album(id=f"a-{i}", name=f"A{i}") for i in range(773)])
    host.client.get_all_songs = AsyncMock(return_value=[Song(id=f"s-{i}", title=f"S{i}") for i in range(9432)])
    assert len(await host._load_all_albums_cached()) == 773
    assert len(await host._load_all_songs_cached()) == 9432
    assert host.dirs.write_cache.call_args_list[0].args[1]["complete"] is True
    assert host.dirs.write_cache.call_args_list[1].args[1]["complete"] is True

    # 2. Caché con complete=True (incluso con 500/5000 exactos) -> cache hit sin ir a red
    host.client.get_all_albums.reset_mock()
    host.client.get_all_songs.reset_mock()
    host.dirs.read_cache.side_effect = lambda key: (
        {"albums": [{"id": f"a-{i}", "name": f"A{i}"} for i in range(500)], "complete": True}
        if key == "albums-albums-all"
        else {"songs": [{"id": f"s-{i}", "title": f"S{i}"} for i in range(5000)], "complete": True}
    )
    assert len(await host._load_all_albums_cached()) == 500
    assert len(await host._load_all_songs_cached()) == 5000
    host.client.get_all_albums.assert_not_called()
    host.client.get_all_songs.assert_not_called()

    # 3. Caché corrupto (tipos inválidos) -> se descarta y cae a red sin crashear
    host.dirs.read_cache.side_effect = lambda key: {"albums": 123} if key == "albums-albums-all" else {"songs": "bad"}
    assert len(await host._load_all_albums_cached()) == 773
    assert len(await host._load_all_songs_cached()) == 9432

    # 4. Éxito vacío ([]) o timeout parcial en página intermedia -> conserva caché previo
    host.dirs.read_cache.side_effect = lambda key: (
        {"albums": [{"id": f"a-{i}", "name": f"A{i}"} for i in range(500)]}
        if key == "albums-albums-all"
        else {"songs": [{"id": f"s-{i}", "title": f"S{i}"} for i in range(5000)]}
    )
    host.client.get_all_albums = AsyncMock(return_value=[])
    host.client.get_all_songs = AsyncMock(side_effect=TimeoutError("page 3 timeout"))
    assert len(await host._load_all_albums_cached()) == 500
    assert len(await host._load_all_songs_cached()) == 5000


@pytest.mark.asyncio
async def test_load_albums_view_uses_get_all_albums_and_handles_network_error() -> None:
    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.view = "albums-all"
    app.dirs = MagicMock()
    app.dirs.read_cache.return_value = None
    app.client = MagicMock()
    app.client.get_all_albums = AsyncMock(return_value=[Album(id=f"a-{i}", name=f"A{i}") for i in range(773)])
    app.client.get_album_list = AsyncMock(return_value=[Album(id="r-1", name="R1")])
    app._tracks_title = MagicMock(return_value="álbumes")
    app._show_albums = MagicMock()
    app._connection_trouble = MagicMock()

    await app._load_albums_view("albums-all")
    app.client.get_all_albums.assert_awaited_once_with("alphabeticalByName", page=500)
    app.client.get_album_list.assert_not_called()

    app.view = "albums-recent"
    await app._load_albums_view("albums-recent")
    app.client.get_album_list.assert_awaited_once()

    # Error de red en get_all_albums llama _connection_trouble sin corromper la vista
    app.view = "albums-all"
    app._show_albums.reset_mock()
    app.client.get_all_albums = AsyncMock(side_effect=TimeoutError("net down"))
    await app._load_albums_view("albums-all")
    app._connection_trouble.assert_called_once()
    app._show_albums.assert_not_called()
