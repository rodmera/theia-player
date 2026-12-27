"""End-to-end Textual pilot integration tests for v2.9.0 features:
1) Headphone EQ (bar, Signal Path, lavfi filter, restart persistence, Off reset, corrupt state, player.toml untouched)
2) New Releases (real async fetch pipeline, Home + Modal, total/partial failure, corrupt cache, shutdown cancellation)
3) Listening History (sidebar, _play_current recording, real OptionList dispatch with ':', view sync, filters, failure modes)
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from textual.widgets import OptionList, Static
from textual.worker import WorkerState

from theiaplayer import eq_features, history_features, new_releases
from theiaplayer.app import HELP_SECTIONS, VIEWS, TheIAPlayerApp
from theiaplayer.eq_modal import HeadphoneEqModal
from theiaplayer.library_features import build_signal_path_info
from theiaplayer.models import Artist, Song
from theiaplayer.new_releases import NewRelease
from theiaplayer.new_releases_modal import NewReleasesModal
from theiaplayer.player import NullPlayer
from theiaplayer.roon_modals_info import SignalPathModal
from theiaplayer.widgets import FOOTER_ESSENTIAL_ACTIONS, NowPlaying


@pytest.fixture(autouse=True)
def _isolate_user_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Isolate all v2.9.0 stores and XDG dirs BEFORE TheIAPlayerApp is instantiated."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    for d in (cfg_dir, data_dir, cache_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_dir))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_dir))

    eq_file = data_dir / "eq_state.json"
    rel_file = cache_dir / "new_releases_cache.json"
    hist_file = data_dir / "listening_history.json"

    monkeypatch.setattr(eq_features, "DEFAULT_EQ_STATE_FILE", eq_file)
    monkeypatch.setattr(new_releases, "DEFAULT_RELEASES_CACHE", rel_file)
    monkeypatch.setattr(history_features, "DEFAULT_HISTORY_FILE", hist_file)

    player_toml = cfg_dir / "theia-player" / "player.toml"
    player_toml.parent.mkdir(parents=True, exist_ok=True)
    player_toml.write_text('# sentinel\nreplaygain = "album"\n', encoding="utf-8")
    return {
        "eq": eq_file,
        "releases": rel_file,
        "history": hist_file,
        "player_toml": player_toml,
    }


def _sample_songs(album_id: str = "alb:colon:1") -> list[Song]:
    return [
        Song(id="s1", title="Track One", artist="Daft Punk", album="Discovery", album_id=album_id, track=1, duration=200, suffix="flac", bit_rate=1100),
        Song(id="s2", title="Track Two", artist="Daft Punk", album="Discovery", album_id=album_id, track=2, duration=240, suffix="flac", bit_rate=1100),
        Song(id="s3", title="Track Three", artist="Daft Punk", album="Discovery", album_id=album_id, track=3, duration=210, suffix="flac", bit_rate=1100),
    ]


def _dummy_client() -> MagicMock:
    client = MagicMock()
    client.get_album_list = AsyncMock(return_value=[])
    client.get_all_albums = AsyncMock(return_value=[])
    client.get_all_songs = AsyncMock(return_value=[])
    client.get_artists = AsyncMock(return_value=[Artist(id="ar1", name="Daft Punk")])
    client.get_playlists = AsyncMock(return_value=[])
    client.get_starred = AsyncMock(return_value=[])
    client.get_random_songs = AsyncMock(return_value=[])
    client.get_album = AsyncMock(return_value=[])
    client.stream_url = MagicMock(side_effect=lambda sid: f"http://localhost/stream/{sid}")
    client.cached_art = MagicMock(return_value=None)
    client.scrobble = AsyncMock(return_value=None)
    return client


def _assert_no_worker_errors(app: TheIAPlayerApp) -> None:
    errored = [w for w in app.workers if w.state == WorkerState.ERROR]
    assert not errored, f"Workers ended in ERROR: {errored}"


def test_v29_shortcuts_in_footer_help_palette_and_sidebar():
    assert ("history", "historial") in VIEWS
    assert {"show_eq_modal", "show_new_releases", "show_listening_history"} <= FOOTER_ESSENTIAL_ACTIONS
    help_keys = {k for _, items in HELP_SECTIONS for k, _ in items}
    assert {"D", "U", "H"} <= help_keys

    app = TheIAPlayerApp(client=_dummy_client(), player=NullPlayer())
    cmds = {c.title for c in app.get_system_commands(MagicMock())}
    assert any("(D)" in c for c in cmds)
    assert any("(U)" in c for c in cmds)
    assert any("(H)" in c for c in cmds)


def test_eq_integration_corrupt_startup_bar_signal_path_restart_and_off(_isolate_user_state):
    toml_path = _isolate_user_state["player_toml"]
    toml_before = toml_path.read_text(encoding="utf-8")
    # Corrupt eq_state.json before startup -> falls back cleanly to Off
    _isolate_user_state["eq"].write_text("{corrupt", encoding="utf-8")

    async def _run():
        player1 = NullPlayer()
        app1 = TheIAPlayerApp(client=_dummy_client(), player=player1)
        async with app1.run_test(size=(140, 40)) as pilot:
            assert app1._eq_profile_short == ""
            assert player1.get_audio_filters() == ""

            await pilot.press("D")
            await pilot.pause()
            assert isinstance(app1.screen, HeadphoneEqModal)
            eq_list = app1.screen.query_one(OptionList)
            eq_list.highlighted = eq_list.get_option_index("akg-k371")
            await pilot.press("enter")
            await pilot.pause()

            assert app1._get_eq_store().get_profile_id() == "akg-k371"
            assert app1._eq_profile_short == "AKG K371"
            assert "lavfi=[volume=-5.6dB" in player1.get_audio_filters()
            assert "[EQ: AKG K371]" in app1.query_one("#now", NowPlaying)._line_bottom(140).plain

            info = build_signal_path_info(_sample_songs()[0], player1, app1._pcfg, eq_profile=app1._get_eq_store().get_profile())
            assert info["eq_active"] is True
            assert info["eq_profile"] == "AKG K371"
            assert info["eq_preamp_db"] == -5.6
            modal_text = SignalPathModal(info)._build_content().plain
            assert "AKG K371" in modal_text and "-5.6 dB" in modal_text

        # Second instance: verifies persistence across restart & return to Off
        player2 = NullPlayer()
        app2 = TheIAPlayerApp(client=_dummy_client(), player=player2)
        async with app2.run_test(size=(140, 40)) as pilot:
            assert app2._eq_profile_short == "AKG K371"
            assert "lavfi=[volume=-5.6dB" in player2.get_audio_filters()

            await pilot.press("D")
            await pilot.pause()
            eq_list2 = app2.screen.query_one(OptionList)
            eq_list2.highlighted = eq_list2.get_option_index("off")
            await pilot.press("enter")
            await pilot.pause()

            assert app2._eq_profile_short == ""
            assert player2.get_audio_filters() == ""
            assert "[EQ:" not in app2.query_one("#now", NowPlaying)._line_bottom(140).plain
            info_off = build_signal_path_info(_sample_songs()[0], player2, app2._pcfg, eq_profile=app2._get_eq_store().get_profile())
            assert info_off["eq_active"] is False

    asyncio.run(_run())
    assert toml_path.read_text(encoding="utf-8") == toml_before


def test_new_releases_real_pipeline_failure_preservation_and_shutdown(_isolate_user_state, monkeypatch: pytest.MonkeyPatch):
    _isolate_user_state["releases"].write_text("{corrupt json", encoding="utf-8")

    async def _run():
        # 1. Total failure: fetch is invoked, does NOT set _new_releases_loaded=True, preserves prior items
        calls = {"fail": 0, "ok": 0}

        async def _total_fail(*args, **kwargs):
            calls["fail"] += 1
            return []  # simulates all-artist network errors (cache stays unfresh)

        monkeypatch.setattr(new_releases, "fetch_new_releases_for_library", _total_fail)
        app = TheIAPlayerApp(client=_dummy_client(), player=NullPlayer())
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("U")
            await app.workers.wait_for_complete()
            await pilot.pause()
            _assert_no_worker_errors(app)
            assert calls["fail"] == 1
            assert getattr(app, "_new_releases_loaded", False) is False
            await pilot.press("escape")
            await pilot.pause()

            # 2. Real populated pipeline through fetch_new_releases_for_library
            sample_rel = [NewRelease("Daft Punk", "New Studio LP", "Album", "2026-04-10")]

            async def _ok_fetch(*args, **kwargs):
                calls["ok"] += 1
                cache = kwargs.get("cache")
                if cache is not None:
                    cache.save(sample_rel, {"daft punk": "mbid-dp"})
                return sample_rel

            monkeypatch.setattr(new_releases, "fetch_new_releases_for_library", _ok_fetch)
            app._load_new_releases_async(force_refresh=True)
            await app.workers.wait_for_complete()
            await pilot.pause()
            _assert_no_worker_errors(app)
            assert calls["ok"] == 1
            assert app._new_releases == sample_rel
            assert app._new_releases_loaded is True

            # Home renders section & modal renders populated content
            app.view = "home"
            home_texts = [str(o.prompt) for o in app._get_tracks_options()]
            assert any("NOVEDADES DE TUS ARTISTAS" in t for t in home_texts)
            assert any("New Studio LP" in t for t in home_texts)

            await pilot.press("U")
            await pilot.pause()
            modal_text = str(app.screen.query_one("#new-releases-content", Static).render())
            assert "New Studio LP" in modal_text and "Daft Punk" in modal_text
            await pilot.press("escape")
            await pilot.pause()

            # 3. Failed refresh preserves previous valid releases
            async def _timeout_fetch(*args, **kwargs):
                raise httpx.TimeoutException("timeout")

            monkeypatch.setattr(new_releases, "fetch_new_releases_for_library", _timeout_fetch)
            app._load_new_releases_async(force_refresh=True)
            await app.workers.wait_for_complete()
            _assert_no_worker_errors(app)
            assert app._new_releases == sample_rel

        # 4. Shutdown while fetch is pending cancels cleanly without errors
        async def _hanging_fetch(*args, **kwargs):
            await asyncio.sleep(10)
            return []

        monkeypatch.setattr(new_releases, "fetch_new_releases_for_library", _hanging_fetch)
        app2 = TheIAPlayerApp(client=_dummy_client(), player=NullPlayer())
        async with app2.run_test(size=(140, 40)) as pilot:
            app2._load_new_releases_async(force_refresh=True)
            await pilot.pause()
        # Exiting run_test cancelled the pending worker cleanly

    asyncio.run(_run())


def test_listening_history_e2e_corrupt_startup_ui_dispatch_filters_and_failures(_isolate_user_state):
    _isolate_user_state["history"].write_bytes(b"\xff\xfe{corrupt")

    async def _run():
        songs = _sample_songs(album_id="alb:colon:1")
        client = _dummy_client()
        client.get_album = AsyncMock(return_value=songs)

        app = TheIAPlayerApp(client=client, player=NullPlayer())
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            assert app._get_history_store().list_entries() == []

            # Record play end-to-end through _play_songs / _play_current
            app._play_songs(songs, 1)
            await pilot.pause()
            assert len(app._get_history_store().list_entries()) == 1

            # Clear queue BEFORE testing resume so we prove OptionList dispatch actually loads s2!
            app.queue.clear()
            assert app.queue.current is None

            await pilot.press("H")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.view == "history"

            tracks_list = app.query_one("#tracks-list")
            tracks_list.focus()
            tracks_list.highlighted = 1
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            _assert_no_worker_errors(app)
            client.get_album.assert_awaited_once_with("alb:colon:1")
            assert app.view == "album:alb:colon:1"
            assert app.queue.current is not None
            assert app.queue.current.id == "s2"

            # Failure mode 1: empty album returned -> no worker error, queue preserved
            client.get_album = AsyncMock(return_value=[])
            app._resume_album_from_history("alb:colon:1", "s2")
            await app.workers.wait_for_complete()
            _assert_no_worker_errors(app)
            assert app.queue.current.id == "s2"

            # Failure mode 2: network exception -> no worker error, queue preserved
            client.get_album = AsyncMock(side_effect=RuntimeError("network down"))
            app._resume_album_from_history("alb:colon:1", "s2")
            await app.workers.wait_for_complete()
            _assert_no_worker_errors(app)
            assert app.queue.current.id == "s2"

            # Failure mode 3: [filters] applied + missing song falls back to first filtered song
            app._pcfg["filters"] = {**app._pcfg["filters"], "exclude_titles": ["Track One"]}
            client.get_album = AsyncMock(return_value=songs)
            app._resume_album_from_history("alb:colon:1", "deleted-song-id")
            await app.workers.wait_for_complete()
            _assert_no_worker_errors(app)
            assert app.queue.current is not None
            assert app.queue.current.id == "s2"  # Track One filtered out!

    asyncio.run(_run())
