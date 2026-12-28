"""Tests de regresión para NewReleasesModal en vivo, caché con fallos parciales y priorización de artistas."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from textual.css.query import NoMatches

from theiaplayer.models import Album, Artist, Song
from theiaplayer.new_releases import NewRelease, NewReleasesCache, fetch_new_releases_for_library
from theiaplayer.new_releases_modal import NewReleasesModal
from theiaplayer.v29_actions import V29ActionsMixin


def test_new_releases_modal_updates_content_in_place_and_handles_unmounted() -> None:
    modal = NewReleasesModal([], loading=True)
    assert "Buscando novedades" in str(modal._build_content())

    widget = MagicMock()
    modal.query_one = MagicMock(return_value=widget)  # type: ignore[method-assign]
    rel = NewRelease(artist="Depeche Mode", title="Memento Mori", release_date="2026-01-10", release_type="Album")
    modal.update_releases([rel], loading=False)
    widget.update.assert_called_once()
    rendered = str(widget.update.call_args.args[0])
    assert "Memento Mori" in rendered and "Depeche Mode" in rendered

    # Modal aún no montado / desmontado (NoMatches) actualiza estado sin lanzar excepción
    modal.query_one = MagicMock(side_effect=NoMatches("not mounted"))  # type: ignore[method-assign]
    modal.update_releases([], loading=False)
    assert modal._releases == [] and modal._loading is False


@pytest.mark.asyncio
async def test_fetch_new_releases_saves_cache_only_on_strict_majority_success(tmp_path: Path) -> None:
    cache = NewReleasesCache(path=tmp_path / "nr.json")
    mb = MagicMock()
    mb.resolve_artist_mbid = AsyncMock(side_effect=["mb-1", "mb-2", httpx.ConnectTimeout("timeout")])
    mb.fetch_artist_release_groups = AsyncMock(side_effect=[
        [{"id": "rg-1", "title": "Nuevo", "first-release-date": "2026-05-01", "primary-type": "Album"}],
        [],
    ])
    res = await fetch_new_releases_for_library(
        ["Artista 1", "Artista 2", "Artista 3"],
        [],
        cache=cache,
        mb_client=mb,
        today=date(2026, 12, 27),
    )
    assert len(res) == 1
    fresh = cache.load_fresh()
    assert fresh is not None and len(fresh) == 1

    # Fallo mayoritario con succeeded > 0 (1 OK vs 2 fallos) NO pisa caché previo válido
    mb_maj = MagicMock()
    mb_maj.resolve_artist_mbid = AsyncMock(side_effect=["mb-x", httpx.ConnectTimeout("t1"), httpx.ConnectTimeout("t2")])
    mb_maj.fetch_artist_release_groups = AsyncMock(return_value=[])
    await fetch_new_releases_for_library(
        ["Artista X", "Artista Y", "Artista Z"],
        [],
        cache=cache,
        mb_client=mb_maj,
        force_refresh=True,
        today=date(2026, 12, 27),
    )
    still_fresh = cache.load_fresh()
    assert still_fresh is not None and len(still_fresh) == 1 and still_fresh[0].title == "Nuevo"

    # Empate 50/50 (1 OK vs 1 fallo) tampoco guarda caché parcial
    cache_tie = NewReleasesCache(path=tmp_path / "nr_tie.json")
    mb_tie = MagicMock()
    mb_tie.resolve_artist_mbid = AsyncMock(side_effect=["mb-1", httpx.ConnectTimeout("t1")])
    mb_tie.fetch_artist_release_groups = AsyncMock(return_value=[])
    await fetch_new_releases_for_library(["A", "B"], [], cache=cache_tie, mb_client=mb_tie, today=date(2026, 12, 27))
    assert cache_tie.load_fresh() is None


@pytest.mark.asyncio
async def test_load_new_releases_prioritizes_sanitizes_degrades_on_songs_error_and_guards_concurrency(tmp_path: Path) -> None:
    class _Host(V29ActionsMixin):
        def __init__(self) -> None:
            self.client = MagicMock()
            self.view = "home"
            self.is_running = True
            self._new_releases_cache = NewReleasesCache(path=tmp_path / "nr.json")
            self._render_home_spotlight = MagicMock()
            self._modal = MagicMock(spec=NewReleasesModal)
            self.screen = self._modal
            self.fail_songs = False

        async def _load_all_albums_cached(self) -> list[Album]:
            return [
                Album(id="a1", name="Violator", artist="Depeche Mode"),
                Album(id="a2", name="Sade 1", artist="Sade"),
                Album(id="a3", name="Sade 2", artist="Sade"),
                Album(id="a4", name="Bad", artist=None),  # type: ignore[arg-type]
            ]

        async def _load_all_artists_safe(self) -> list[Artist]:
            return [
                Artist(id="0", name=None),  # type: ignore[arg-type]
                Artist(id="1", name="A-ha"),
                Artist(id="2", name="  Depeche Mode  "),
                Artist(id="2b", name="depeche mode"),
                Artist(id="3", name="Sade"),
            ]

        async def _load_all_songs_cached(self) -> list[object]:
            if self.fail_songs:
                raise TimeoutError("songs down")
            return [
                Song(id="s1", title="Enjoy", artist="Depeche Mode", album="Violator", play_count=900),
                SimpleNamespace(artist="A-ha", play_count="not-an-int"),
                SimpleNamespace(artist=None, play_count=-5),
            ]

    host = _Host()
    seen_order: list[str] = []
    fake_rel = [NewRelease(artist="Depeche Mode", title="Live", release_date="2026-06-01", release_type="Album")]

    async def fake_fetch(artists, _albums, **_kw):
        seen_order.extend(artists)
        return fake_rel

    # 1. Prioriza por play_count, desempata por cantidad de álbumes (Sade > A-ha), deduplica y tolera None/malformado
    with patch("theiaplayer.v29_actions.relfeat.fetch_new_releases_for_library", side_effect=fake_fetch):
        await V29ActionsMixin._load_new_releases_async.__wrapped__(host, force_refresh=True)
    assert seen_order == ["Depeche Mode", "Sade", "A-ha"]
    assert host._modal.update_releases.call_args.args[0] == fake_rel
    assert host._modal.update_releases.call_args.kwargs["loading"] is False
    assert host._modal.update_releases.call_args.kwargs["progress_text"] == ""

    # 2. Fallo en _load_all_songs_cached degrada al orden por cantidad de álbumes sin abortar
    host.fail_songs = True
    seen_order.clear()
    with patch("theiaplayer.v29_actions.relfeat.fetch_new_releases_for_library", side_effect=fake_fetch):
        await V29ActionsMixin._load_new_releases_async.__wrapped__(host, force_refresh=True)
    assert seen_order[0] == "Sade"

    # 3. Concurrencia: si una nueva corrida reemplaza _new_releases_gen, el finally viejo NO apaga loading ni pisa modal
    host.fail_songs = False
    host._modal.update_releases.reset_mock()

    async def fake_superseded(_artists, _albums, **_kw):
        host._new_releases_gen += 1  # simula que arrancó una corrida más nueva
        return []

    with patch("theiaplayer.v29_actions.relfeat.fetch_new_releases_for_library", side_effect=fake_superseded):
        await V29ActionsMixin._load_new_releases_async.__wrapped__(host, force_refresh=True)
    assert host._new_releases_loading is True

    # 4. Shutdown (is_running=False) no sincroniza modal ni renderiza home
    host.is_running = False
    host._modal.update_releases.reset_mock()
    host._render_home_spotlight.reset_mock()
    with patch("theiaplayer.v29_actions.relfeat.fetch_new_releases_for_library", side_effect=fake_fetch):
        await V29ActionsMixin._load_new_releases_async.__wrapped__(host, force_refresh=True)
    host._modal.update_releases.assert_not_called()
    host._render_home_spotlight.assert_not_called()


@pytest.mark.asyncio
async def test_fetch_new_releases_emits_live_progress_and_respects_max_duration(tmp_path: Path) -> None:
    modal = NewReleasesModal([], loading=True, progress_text="2/15 · Sade")
    txt_empty = str(modal._build_content())
    assert "2/15 · Sade" in txt_empty

    rel = NewRelease(artist="Pet Shop Boys", title="Future", release_date="2026-10-09", release_type="Album")
    modal.update_releases([rel], loading=True, progress_text="3/15 · Roxy Music")
    txt_partial = str(modal._build_content())
    assert "3/15 · Roxy Music" in txt_partial and "Future" in txt_partial

    cache = NewReleasesCache(path=tmp_path / "nr_prog.json")
    mb = MagicMock()
    mb.resolve_artist_mbid = AsyncMock(side_effect=["m1", "m2", "m3"])
    mb.fetch_artist_release_groups = AsyncMock(side_effect=[
        [{"id": "rg-1", "title": "Nuevo 1", "first-release-date": "2026-09-01", "primary-type": "Album"}],
        [{"id": "rg-2", "title": "Nuevo 2", "first-release-date": "2026-08-01", "primary-type": "Album"}],
        [],
    ])
    ticks = iter([0.0, 10.0, 60.0])
    seen: list[tuple[int, int, str, int]] = []
    res = await fetch_new_releases_for_library(
        ["A1", "A2", "A3"],
        [],
        cache=cache,
        mb_client=mb,
        max_duration_s=45.0,
        clock=lambda: next(ticks, 60.0),
        on_progress=lambda i, t, name, partial: seen.append((i, t, name, len(partial))),
        today=date(2026, 12, 27),
    )
    assert len(res) == 2 and any(x[0] == 1 and x[3] == 1 for x in seen)
    assert not any(x[2] == "A3" for x in seen)
    # Cortado por max_duration_s -> no marca caché parcial como completo/fresco, pero sí persiste MBIDs
    assert cache.load_fresh() is None
    assert cache.load_mbids() == {"a1": "m1", "a2": "m2"}

    # Callback on_progress que lanza error no aborta la carga
    cache2 = NewReleasesCache(path=tmp_path / "nr_cb.json")
    mb2 = MagicMock()
    mb2.resolve_artist_mbid = AsyncMock(return_value="m1")
    mb2.fetch_artist_release_groups = AsyncMock(return_value=[])
    await fetch_new_releases_for_library(
        ["A1"], [], cache=cache2, mb_client=mb2,
        on_progress=lambda *_a: (_ for _ in ()).throw(RuntimeError("ui gone")),
        today=date(2026, 12, 27),
    )
    assert cache2.load_fresh() == []


@pytest.mark.asyncio
async def test_v29_on_progress_callback_updates_modal_ignores_stale_gen_and_respects_shutdown(tmp_path: Path) -> None:
    class _Host(V29ActionsMixin):
        def __init__(self) -> None:
            self.client = MagicMock()
            self.view = "home"
            self.is_running = True
            self._new_releases_cache = NewReleasesCache(path=tmp_path / "nr_cb_v29.json")
            self._render_home_spotlight = MagicMock()
            self._modal = MagicMock(spec=NewReleasesModal)
            self.screen = self._modal

        async def _load_all_albums_cached(self) -> list[Album]:
            return [Album(id="a1", name="Violator", artist="Depeche Mode")]

        async def _load_all_artists_safe(self) -> list[Artist]:
            return [Artist(id="1", name="Depeche Mode")]

    host = _Host()
    partial = [NewRelease(artist="Depeche Mode", title="Live 2026", release_date="2026-11-01", release_type="Album")]

    async def fake_fetch(_artists, _albums, *, on_progress=None, **_kw):
        assert on_progress is not None
        # (a) Actualización en vivo con generación vigente
        on_progress(1, 15, "Depeche Mode", partial)
        assert host._new_releases_progress == "1/15 · Depeche Mode"
        assert host._new_releases == partial
        host._modal.update_releases.assert_called_with(partial, loading=True, progress_text="1/15 · Depeche Mode")
        # (c) Shutdown: is_running=False no llama update_releases
        host._modal.update_releases.reset_mock()
        host.is_running = False
        on_progress(2, 15, "Sade", partial)
        host._modal.update_releases.assert_not_called()
        # (b) Generación vencida: no pisa progreso ni lista ni refresca modal
        host.is_running = True
        host._new_releases_gen += 1
        on_progress(3, 15, "Stale Artist", [])
        assert host._new_releases_progress == "2/15 · Sade"
        assert host._new_releases == partial
        host._modal.update_releases.assert_not_called()
        return partial

    with patch("theiaplayer.v29_actions.relfeat.fetch_new_releases_for_library", side_effect=fake_fetch):
        await V29ActionsMixin._load_new_releases_async.__wrapped__(host, force_refresh=True)
    # Verifica que en (a) sí se invocó update_releases antes de reset_mock
    assert host._new_releases == partial
