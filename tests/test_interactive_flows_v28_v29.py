"""Tests de integración para los flujos interactivos v2.8/v2.9 (D, U, H, I, Y, C, K, M, F)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from theiaplayer import eq_features as eqfeat, history_features as histfeat, library_features as libfeat
from theiaplayer.models import Album, Artist, Song
from theiaplayer.new_releases import NewRelease
from theiaplayer.new_releases_modal import NewReleasesModal
from theiaplayer.roon_actions import RoonActionsMixin
from theiaplayer.roon_modals import (
    AlbumTagsModal,
    CreditsExplorerModal,
    ListeningStatsModal,
    SignalPathModal,
)
from theiaplayer.v29_actions import V29ActionsMixin


def _make_v29_host(tmp_path: Path):
    class _Host(V29ActionsMixin):
        def __init__(self) -> None:
            self.client = MagicMock()
            self.player = MagicMock()
            self.player.set_audio_filters = MagicMock(return_value=True)
            self.view = "home"
            self.is_running = True
            self.private_mode = False
            self._eq_state_store = eqfeat.EqStateStore(path=tmp_path / "eq.json")
            self._history_store = histfeat.ListeningHistoryStore(path=tmp_path / "history.json")
            self.notify = MagicMock()
            self.push_screen = MagicMock()
            self.query_one = MagicMock()
            self._fill = MagicMock()
            self._record_view_history = MagicMock()
            self._highlight_view = MagicMock()
            self._load_view = MagicMock()
            self._spotlight_panel_width = MagicMock(return_value=60)
            self._load_new_releases_async = MagicMock()

    return _Host()


def _make_roon_host(tmp_path: Path):
    class _Host(RoonActionsMixin):
        def __init__(self) -> None:
            self.client = MagicMock()
            self.dirs = MagicMock()
            self.dirs.cache_dir = tmp_path / "cache"
            self.dirs.cache_dir.mkdir(parents=True, exist_ok=True)
            self.dirs.config_dir = tmp_path / "cfg"
            self.dirs.config_dir.mkdir(parents=True, exist_ok=True)
            self.player = MagicMock()
            self.player.active = True
            self.queue = SimpleNamespace(current=None)
            self.view = "home"
            self._pcfg = {}
            self._album_tags_store = libfeat.AlbumTagsStore(path=tmp_path / "tags.json")
            self._eq_state_store = eqfeat.EqStateStore(path=tmp_path / "eq.json")
            self.notify = MagicMock()
            self.push_screen = MagicMock()
            self._record_view_history = MagicMock()
            self._highlight_view = MagicMock()
            self._show_albums = MagicMock()
            self._load_album = MagicMock()
            self._load_artist_songs = MagicMock()
            self._highlighted_song = MagicMock(return_value=None)

    return _Host()


def test_eq_modal_apply_cancel_off_and_mpv_rejection(tmp_path: Path) -> None:
    host = _make_v29_host(tmp_path)
    host.action_show_eq_modal()
    host.push_screen.assert_called_once()

    # Cancelar (None) no modifica estado ni mpv
    host._on_eq_modal_result(None)
    host.player.set_audio_filters.assert_not_called()

    # mpv rechaza filtro -> error y NO persiste perfil en disco
    host.player.set_audio_filters.return_value = False
    first_id = next(pid for pid in eqfeat.EQ_PROFILE_ORDER if pid != "off")
    host._on_eq_modal_result(first_id)
    assert host._get_eq_store().get_profile_id() == "off"
    assert host.notify.call_args.kwargs.get("severity") == "error"

    # Éxito persiste y luego "off" limpia
    host.player.set_audio_filters.return_value = True
    host._on_eq_modal_result(first_id)
    assert host._get_eq_store().get_profile_id() == first_id
    host._on_eq_modal_result("off")
    assert host._get_eq_store().get_profile_id() == "off"
    assert host._eq_profile_short == ""


def test_new_releases_modal_refresh_stays_open_and_keeps_legacy_dismiss(tmp_path: Path) -> None:
    host = _make_v29_host(tmp_path)
    host._new_releases = []
    host._new_releases_loaded = False
    host._new_releases_loading = False
    host.action_show_new_releases()
    host._load_new_releases_async.assert_called_once_with()
    modal = host.push_screen.call_args.args[0]
    assert isinstance(modal, NewReleasesModal)

    # Mientras loading=True, presionar 'r' es no-op (no duplica fetch ni notificación)
    modal.dismiss = MagicMock()  # type: ignore[method-assign]
    modal.update_releases = MagicMock()  # type: ignore[method-assign]
    modal.action_refresh()
    modal.dismiss.assert_not_called()
    modal.update_releases.assert_not_called()
    host._load_new_releases_async.assert_called_once_with()

    # Una vez terminada la carga (loading=False), 'r' mantiene modal abierto y recarga con force_refresh=True
    modal._loading = False
    modal.action_refresh()
    modal.dismiss.assert_not_called()
    modal.update_releases.assert_called_once_with([], loading=True, progress_text="iniciando...")
    host._load_new_releases_async.assert_called_with(force_refresh=True)

    # Callback legacy dismiss("refresh") sigue funcionando si modal se construye sin on_refresh
    legacy = NewReleasesModal([NewRelease(artist="A", title="B", release_date="2026-01-01", release_type="Album")])
    legacy.dismiss = MagicMock()  # type: ignore[method-assign]
    legacy.action_refresh()
    legacy.dismiss.assert_called_once_with("refresh")


@pytest.mark.asyncio
async def test_history_private_mode_nav_and_network_fallback(tmp_path: Path) -> None:
    host = _make_v29_host(tmp_path)
    song = Song(id="s1", title="Smooth Operator", artist="Sade", album="Diamond Life", album_id="a1")

    host.private_mode = True
    host._record_listening_history(song)
    assert host._get_history_store().list_entries() == []

    host.private_mode = False
    host._record_listening_history(song)
    assert len(host._get_history_store().list_entries()) == 1

    host.action_show_listening_history()
    assert host.view == "history"
    host._load_view.assert_called_once_with("history")

    # _load_history_view tolera error de red en get_album_list("recent") sin perder el historial local
    host.client.get_album_list = AsyncMock(side_effect=TimeoutError("offline"))
    await host._load_history_view()
    host._fill.assert_called_once()


@pytest.mark.asyncio
async def test_roon_stats_signal_path_spotlight_credits_tags_and_focus_flows(tmp_path: Path) -> None:
    host = _make_roon_host(tmp_path)

    # 1. I (Stats): calcula sobre >500 álbumes y >5.000 canciones reales
    host._load_all_songs_cached = AsyncMock(return_value=[Song(id=f"s{i}", title=f"T{i}", artist="DM", album="Al", play_count=1) for i in range(5200)])
    host._load_all_albums_cached = AsyncMock(return_value=[Album(id=f"a{i}", name=f"A{i}", artist="DM") for i in range(520)])
    await RoonActionsMixin.action_show_stats.__wrapped__(host)
    stats_modal = host.push_screen.call_args.args[0]
    assert isinstance(stats_modal, ListeningStatsModal)
    assert stats_modal._stats["total_songs"] == 5200 and stats_modal._stats["total_albums"] == 520

    # 2. Y (Signal Path): sin pista avisa; con pista abre modal
    host.push_screen.reset_mock()
    host.action_show_signal_path()
    host.push_screen.assert_not_called()
    host.queue.current = Song(id="s1", title="T", artist="A", album="Al", album_id="a1", suffix="flac")
    host.action_show_signal_path()
    assert isinstance(host.push_screen.call_args.args[0], SignalPathModal)

    # 3. C (Spotlight): goto_artist navega al artista
    host._on_spotlight_modal_result(None)
    host._load_artist_songs.assert_not_called()
    host._on_spotlight_modal_result({"action": "goto_artist", "artist_id": "art-1", "artist_name": "Sade"})
    host._load_artist_songs.assert_called_once()
    assert isinstance(host._load_artist_songs.call_args.args[0], Artist)

    # 4. K (Credits): sin créditos avisa; con créditos abre modal y open_album carga álbum
    host.push_screen.reset_mock()
    with patch("theiaplayer.roon_actions.libfeat.build_credits_index", return_value=[]):
        await RoonActionsMixin.action_show_credits_explorer.__wrapped__(host)
    host.push_screen.assert_not_called()
    with patch("theiaplayer.roon_actions.libfeat.build_credits_index", return_value=[{"person": "Eno"}]):
        await RoonActionsMixin.action_show_credits_explorer.__wrapped__(host)
    assert isinstance(host.push_screen.call_args.args[0], CreditsExplorerModal)
    host._on_credits_result({"action": "open_album", "album_id": "a9", "album": "Before and After"})
    host._load_album.assert_called_once_with("a9", "Before and After")

    # 5. M (Tags): sin álbum avisa; con álbum guarda etiquetas y limpia estado
    host.queue.current = None
    host.push_screen.reset_mock()
    host.action_edit_album_tags()
    host.push_screen.assert_not_called()
    host.queue.current = Song(id="s1", title="T", artist="A", album="Violator", album_id="a-v")
    host.action_edit_album_tags()
    assert isinstance(host.push_screen.call_args.args[0], AlbumTagsModal)
    host._on_album_tags_saved(["favorito", "noche"])
    assert host._album_tags_store.get_tags("a-v") == ["favorito", "noche"]
    assert host._editing_tags_album_id is None

    # 6. F (Focus): None cancela; dict aplica filtro y cambia vista
    host._focus_context = ([Album(id="a1", name="Violator", artist="DM")], {})
    host._on_focus_result(None)
    assert host.view != "albums-focus"
    host._on_focus_result({"genres": [], "decades": [], "tags": []})
    assert host.view == "albums-focus"
    host._show_albums.assert_called_once()
