#!/usr/bin/env python3
"""Smoke test real (solo lectura) contra Navidrome local + UI headless (Textual pilot).

No reproduce audio ni pisa estado/cachés/IPC del usuario: aísla todas las rutas XDG en un
directorio temporal y usa un player nulo. Opcionalmente valida 1 artista real en MusicBrainz
con `--with-mb`.

Uso:
    .venv/bin/python3 scripts/smoke_live.py
    .venv/bin/python3 scripts/smoke_live.py --with-mb
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ricekit.storage import AppDirs  # noqa: E402
from theiaplayer import __version__, eq_features as eqfeat, history_features as histfeat, library_features as libfeat  # noqa: E402
from theiaplayer.api import SubsonicClient  # noqa: E402
from theiaplayer.app import TheIAPlayerApp  # noqa: E402
from theiaplayer.eq_modal import HeadphoneEqModal  # noqa: E402
from theiaplayer.new_releases import MusicBrainzClient, NewRelease, NewReleasesCache  # noqa: E402
from theiaplayer.new_releases_modal import NewReleasesModal  # noqa: E402
from theiaplayer.roon_modals import FocusModal, ListeningStatsModal  # noqa: E402


class _SilentPlayer:
    """Player nulo para no emitir audio ni tocar mpv/PipeWire durante el smoke."""

    active = False
    volume = 0
    position = 0.0
    duration = 0.0
    paused = True
    audio_device = "smoke-null"
    sample_rate = 0
    bit_depth = 0

    def get_audio_devices(self) -> list[dict[str, str]]:
        return []

    def list_audio_devices(self) -> list[dict[str, str]]:
        return []

    def set_audio_filters(self, _af: str) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        def _noop(*_args: Any, **_kwargs: Any) -> Any:
            return None
        return _noop


def check_version_consistency(root: Path = ROOT) -> tuple[bool, str]:
    pyproj = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    proj_ver = str(pyproj.get("project", {}).get("version") or "").strip()
    if not proj_ver or proj_ver != __version__:
        return False, f"version mismatch: pyproject={proj_ver!r} != __init__={__version__!r}"
    return True, f"version={__version__}"


def evaluate_library_counts(songs_n: int, albums_n: int, stats: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if songs_n <= 0:
        errors.append("Navidrome devolvió 0 canciones")
    if albums_n <= 0:
        errors.append("Navidrome devolvió 0 álbumes")
    if stats.get("total_songs") != songs_n:
        errors.append(f"stats.total_songs={stats.get('total_songs')} != {songs_n}")
    if stats.get("total_albums") != albums_n:
        errors.append(f"stats.total_albums={stats.get('total_albums')} != {albums_n}")
    return errors


def build_isolated_xdg_env(tmp: Path) -> dict[str, str]:
    """Rutas XDG aisladas en `tmp` y D-Bus neutralizado para no tocar estado/IPC/MPRIS real."""
    mapping = {
        "XDG_CONFIG_HOME": str(tmp / "xdg-config"),
        "XDG_CACHE_HOME": str(tmp / "xdg-cache"),
        "XDG_DATA_HOME": str(tmp / "xdg-data"),
        "XDG_STATE_HOME": str(tmp / "xdg-state"),
        "XDG_RUNTIME_DIR": str(tmp / "xdg-runtime"),
    }
    for d in mapping.values():
        Path(d).mkdir(parents=True, exist_ok=True)
    mapping["DBUS_SESSION_BUS_ADDRESS"] = ""
    return mapping


async def _wait_for(pilot: Any, predicate, *, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        await pilot.pause(0.05)
    return bool(predicate())


async def _run_smoke(with_mb: bool) -> int:
    failures: list[str] = []
    ok_ver, ver_msg = check_version_consistency()
    print(f"[{'OK' if ok_ver else 'FAIL'}] {ver_msg}")
    if not ok_ver:
        failures.append(ver_msg)

    real_dirs = AppDirs("theia-player")
    cfg = real_dirs.load_config()
    if not all(cfg.get(k) for k in ("server", "username", "token", "salt")):
        print("[FAIL] Sin credenciales Subsonic en AppDirs('theia-player')")
        return 1

    with tempfile.TemporaryDirectory(prefix="tp-smoke-") as td:
        tmp = Path(td)
        xdg_patch = build_isolated_xdg_env(tmp)
        prev_env = {k: os.environ.get(k) for k in xdg_patch}
        os.environ.update(xdg_patch)
        client: SubsonicClient | None = None
        try:
            client = SubsonicClient(
                cfg["server"], cfg["username"], cfg["token"], cfg["salt"], art_dir=tmp / "art"
            )
            t0 = time.monotonic()
            albums = await client.get_all_albums("alphabeticalByName", page=500)
            songs = await client.get_all_songs()
            stats = libfeat.compute_listening_stats(songs, albums)
            dt = time.monotonic() - t0
            lib_errs = evaluate_library_counts(len(songs), len(albums), stats)
            if lib_errs:
                failures.extend(lib_errs)
                print(f"[FAIL] biblioteca ({dt:.2f}s): {'; '.join(lib_errs)}")
            else:
                print(
                    f"[OK] biblioteca real ({dt:.2f}s): {len(songs):,} canciones | "
                    f"{len(albums):,} álbumes | {stats['total_artists']:,} artistas | "
                    f"{stats['total_plays']:,} plays | {stats['unplayed_count']:,} sin escuchar"
                )

            app = TheIAPlayerApp(client=client, player=_SilentPlayer())
            app.dirs.write_cache("albums-albums-all", {"albums": [a.to_dict() for a in albums], "complete": True})
            app.dirs.write_cache("all-songs", {"songs": [s.to_dict() for s in songs], "complete": True})
            app._eq_state_store = eqfeat.EqStateStore(path=tmp / "eq.json")
            app._history_store = histfeat.ListeningHistoryStore(path=tmp / "history.json")
            app._album_tags_store = libfeat.AlbumTagsStore(path=tmp / "tags.json")
            app._new_releases_cache = NewReleasesCache(path=tmp / "nr.json")
            app._new_releases = []
            app._new_releases_loaded = True
            app._new_releases_loading = False

            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause(0.15)

                app.action_show_stats()
                if not await _wait_for(pilot, lambda: isinstance(app.screen, ListeningStatsModal) and app.screen.is_mounted):
                    failures.append(f"I no abrió ListeningStatsModal (screen={type(app.screen).__name__})")
                else:
                    got_s = app.screen._stats.get("total_songs")
                    got_a = app.screen._stats.get("total_albums")
                    if got_s != len(songs) or got_a != len(albums):
                        failures.append(f"StatsModal truncado: {got_s}/{got_a} vs {len(songs)}/{len(albums)}")
                    else:
                        print(f"[OK] modal I (Stats): {got_s:,} canciones / {got_a:,} álbumes")
                    app.screen.dismiss(None)
                    await pilot.pause(0.1)

                app.action_show_eq_modal()
                if not await _wait_for(pilot, lambda: isinstance(app.screen, HeadphoneEqModal) and app.screen.is_mounted):
                    failures.append(f"D no abrió HeadphoneEqModal (screen={type(app.screen).__name__})")
                else:
                    print("[OK] modal D (EQ audífono)")
                    app.screen.dismiss(None)
                    await pilot.pause(0.1)

                app.action_show_focus()
                if not await _wait_for(pilot, lambda: isinstance(app.screen, FocusModal) and app.screen.is_mounted):
                    failures.append(f"F no abrió FocusModal (screen={type(app.screen).__name__})")
                else:
                    print("[OK] modal F (Focus)")
                    app.screen.dismiss(None)
                    await pilot.pause(0.1)

                app.action_show_listening_history()
                if not await _wait_for(pilot, lambda: app.view == "history"):
                    failures.append(f"H no cambió vista a history (view={app.view})")
                else:
                    print("[OK] vista H (Historial)")

                app.action_show_new_releases()
                if not await _wait_for(pilot, lambda: isinstance(app.screen, NewReleasesModal) and app.screen.is_mounted):
                    failures.append(f"U no abrió NewReleasesModal (screen={type(app.screen).__name__})")
                else:
                    modal = app.screen
                    sample = NewRelease(artist="Smoke Test", title="Live Update OK", release_date="2026-12-01", release_type="Album")
                    modal.update_releases([sample], loading=False)
                    await pilot.pause(0.1)
                    if "Live Update OK" not in str(modal._build_content()):
                        failures.append("U no actualizó contenido en vivo")
                    else:
                        print("[OK] modal U (Novedades en vivo)")
                    app.screen.dismiss(None)
                    await pilot.pause(0.1)

            if with_mb and stats.get("top_artists"):
                top_name = str(stats["top_artists"][0]["name"])
                mb = MusicBrainzClient()
                t_mb = time.monotonic()
                try:
                    mbid = await mb.resolve_artist_mbid(top_name)
                    if not mbid:
                        failures.append(f"MusicBrainz no resolvió MBID para top #1 '{top_name}'")
                    else:
                        groups = await mb.fetch_artist_release_groups(mbid)
                        print(
                            f"[OK] MusicBrainz real ({time.monotonic() - t_mb:.2f}s): "
                            f"'{top_name}' -> mbid={mbid[:8]}… ({len(groups)} release-groups)"
                        )
                except Exception as exc:
                    failures.append(f"MusicBrainz falló para '{top_name}': {exc}")
                finally:
                    await mb.aclose()
        finally:
            if client is not None and hasattr(client, "aclose"):
                await client.aclose()
            for k, old in prev_env.items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old

    if failures:
        print("\nSMOKE FAIL:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("\nSMOKE_LIVE: OK")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Smoke test real solo-lectura de theia-player.")
    ap.add_argument("--with-mb", action="store_true", help="Valida 1 artista real contra MusicBrainz.")
    args = ap.parse_args()
    return asyncio.run(_run_smoke(with_mb=args.with_mb))


if __name__ == "__main__":
    raise SystemExit(main())
