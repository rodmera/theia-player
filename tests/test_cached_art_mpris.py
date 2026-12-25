"""Regresión: cached_art encuentra portadas en 512 (con fallback a 1200) y MPRIS no se pisa al navegar."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from theiaplayer.api import SubsonicClient
from theiaplayer.app import TheIAPlayerApp
from theiaplayer.models import Song


def test_cached_art_finds_512_default_and_falls_back_to_1200(tmp_path: Path) -> None:
    cli = SubsonicClient.__new__(SubsonicClient)
    cli._art_dir = tmp_path

    # Sin archivo -> None
    assert cli.cached_art("al-abc") is None

    # Archivo 512 (el tamaño real que descarga cover_art()) -> encontrado por default
    p512 = tmp_path / "al-abc-512"
    p512.write_bytes(b"\xff\xd8\xff\xe0jpg")
    assert cli.cached_art("al-abc") == p512

    # Archivo vacío se ignora y cae a legado 1200 si existe
    p512.write_bytes(b"")
    p1200 = tmp_path / "al-abc-1200"
    p1200.write_bytes(b"\xff\xd8\xff\xe0legacy")
    assert cli.cached_art("al-abc") == p1200


def test_load_art_updates_mpris_only_for_current_song_cover(tmp_path: Path) -> None:
    art_file = tmp_path / "al-curr-512"
    art_file.write_bytes(b"\xff\xd8\xff\xe0jpg")

    app = TheIAPlayerApp.__new__(TheIAPlayerApp)
    app.client = MagicMock()
    app.client.cover_art = AsyncMock(return_value=art_file)
    app.mpris = MagicMock()
    app.queue = MagicMock()
    app.queue.current = Song(id="s1", title="High Fidelity", artist="Daft Punk", album="Homework", cover_art="al-curr")
    panel = MagicMock()
    app.query_one = MagicMock(return_value=panel)

    load_coro = TheIAPlayerApp._load_art.__wrapped__
    # Navegar otro álbum NO pisa la portada en MPRIS
    asyncio.run(load_coro(app, "al-other", "album-other"))
    app.mpris.set_song.assert_not_called()

    # La carátula de la canción actual SÍ actualiza MPRIS
    asyncio.run(load_coro(app, "al-curr", "song-s1"))
    app.mpris.set_song.assert_called_once_with(app.queue.current, str(art_file))
