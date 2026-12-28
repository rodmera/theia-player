"""Mixins de acciones v2.9.0: EQ por audífono, Novedades MusicBrainz e Historial por día."""

from __future__ import annotations

import logging

from textual import work
from textual.app import ScreenStackError

from theiaplayer import (
    eq_features as eqfeat,
    history_features as histfeat,
    new_releases as relfeat,
)
from theiaplayer.eq_modal import HeadphoneEqModal
from theiaplayer.models import Album, Song
from theiaplayer.new_releases_modal import NewReleasesModal

_LOG = logging.getLogger(__name__)


class V29ActionsMixin:
    """Acciones de EQ por audífono, novedades de artistas e historial diario."""

    # ── Ecualizador por audífono ──────────────────────────────────────────────

    def _get_eq_store(self) -> eqfeat.EqStateStore:
        store = getattr(self, "_eq_state_store", None)
        if store is None:
            store = eqfeat.EqStateStore()
            self._eq_state_store = store
        return store

    def _apply_eq_profile(self, profile_id: str | None, *, persist: bool = True) -> eqfeat.EqProfile | None:
        store = self._get_eq_store()
        profile = eqfeat.get_eq_profile(profile_id)
        af = eqfeat.build_mpv_lavfi_af(profile)
        if self.player is not None and callable(getattr(self.player, "set_audio_filters", None)):
            applied = self.player.set_audio_filters(af)
            if applied is False:
                _LOG.warning("[eq] mpv rechazó filtro EQ para perfil %s", profile.id)
                return None
        if persist:
            profile = store.set_profile_id(profile.id)
        self._eq_profile_short = "" if profile.id == "off" else profile.short_label
        try:
            self.query_one("#now").refresh()
        except Exception as exc:
            _LOG.debug("[eq] no se pudo refrescar #now: %s", exc)
        return profile

    def action_show_eq_modal(self) -> None:
        current_id = self._get_eq_store().get_profile_id()
        self.push_screen(HeadphoneEqModal(current_id), self._on_eq_modal_result)

    def _on_eq_modal_result(self, profile_id: str | None) -> None:
        if profile_id is None:
            return
        profile = self._apply_eq_profile(profile_id, persist=True)
        if profile is None:
            self.notify("No se pudo aplicar el filtro EQ en mpv", severity="error", timeout=3)
            return
        if profile.id == "off":
            self.notify("EQ audífono: Apagado", timeout=2)
        else:
            self.notify(f"EQ audífono: {profile.name} (preamp {profile.preamp_db:+.1f} dB)", timeout=3)

    # ── Novedades de tus artistas (MusicBrainz) ───────────────────────────────

    def _get_new_releases_cache(self) -> relfeat.NewReleasesCache:
        cache = getattr(self, "_new_releases_cache", None)
        if cache is None:
            cache = relfeat.NewReleasesCache()
            self._new_releases_cache = cache
        return cache

    def _sync_open_new_releases_modal(self) -> None:
        """Si NewReleasesModal está abierto en pantalla, actualiza su contenido en vivo."""
        if not getattr(self, "is_running", False):
            return
        try:
            screen = getattr(self, "screen", None)
        except ScreenStackError:
            return
        if isinstance(screen, NewReleasesModal):
            screen.update_releases(
                list(getattr(self, "_new_releases", [])),
                loading=bool(getattr(self, "_new_releases_loading", False)),
                progress_text=str(getattr(self, "_new_releases_progress", "") or ""),
            )

    @staticmethod
    def _safe_play_count(val: object) -> int:
        try:
            return max(0, int(val or 0))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0

    @work(exclusive=True, group="new_releases")
    async def _load_new_releases_async(self, *, force_refresh: bool = False) -> None:
        cache = self._get_new_releases_cache()
        if not force_refresh:
            fresh = cache.load_fresh()
            if fresh is not None:
                self._new_releases = fresh
                self._new_releases_loaded = True
                self._new_releases_loading = False
                if self.view == "home":
                    self._render_home_spotlight()
                self._sync_open_new_releases_modal()
                return
        if self.client is None:
            return
        run_gen = int(getattr(self, "_new_releases_gen", 0)) + 1
        self._new_releases_gen = run_gen
        self._new_releases_loading = True
        self._new_releases_progress = "iniciando..."
        if getattr(self, "is_running", False) and self.view == "home":
            self._render_home_spotlight()
        self._sync_open_new_releases_modal()
        try:
            albums = await self._load_all_albums_cached()
            artists_objs = await self._load_all_artists_safe()
            plays_by_artist: dict[str, int] = {}
            load_songs = getattr(self, "_load_all_songs_cached", None)
            if callable(load_songs):
                try:
                    songs_list = await load_songs()
                except Exception as exc:
                    _LOG.debug("[new_releases] fallback sin songs para priorizar: %s", exc)
                    songs_list = []
                for s in songs_list:
                    name = str(getattr(s, "artist", None) or "").strip()
                    if name:
                        key = name.casefold()
                        plays_by_artist[key] = plays_by_artist.get(key, 0) + self._safe_play_count(getattr(s, "play_count", 0))
            albums_by_artist: dict[str, int] = {}
            for alb in albums:
                name = str(getattr(alb, "artist", None) or "").strip()
                if name:
                    key = name.casefold()
                    albums_by_artist[key] = albums_by_artist.get(key, 0) + 1
            seen_norm: set[str] = set()
            raw_names: list[str] = []
            for src in artists_objs:
                nm = str(getattr(src, "name", None) or "").strip()
                if nm and nm.casefold() not in seen_norm:
                    seen_norm.add(nm.casefold())
                    raw_names.append(nm)
            if not raw_names:
                for alb in albums:
                    nm = str(getattr(alb, "artist", None) or "").strip()
                    if nm and nm.casefold() not in seen_norm:
                        seen_norm.add(nm.casefold())
                        raw_names.append(nm)
            artist_names = sorted(
                raw_names,
                key=lambda n: (
                    -plays_by_artist.get(n.casefold(), 0),
                    -albums_by_artist.get(n.casefold(), 0),
                    n.casefold(),
                ),
            )
            def _on_progress(idx: int, total: int, artist_name: str, partial: list[relfeat.NewRelease]) -> None:
                if getattr(self, "_new_releases_gen", 0) != run_gen:
                    return
                self._new_releases_progress = f"{idx}/{total} · {artist_name}"
                if partial:
                    self._new_releases = partial
                if getattr(self, "is_running", False):
                    self._sync_open_new_releases_modal()

            releases = await relfeat.fetch_new_releases_for_library(
                artist_names,
                albums,
                cache=cache,
                force_refresh=force_refresh,
                on_progress=_on_progress,
            )
            if getattr(self, "_new_releases_gen", 0) == run_gen and (releases or cache.load_fresh() is not None):
                self._new_releases = releases
                self._new_releases_loaded = True
        except Exception as exc:
            _LOG.debug("[new_releases] error cargando novedades: %s", exc)
        finally:
            if getattr(self, "_new_releases_gen", 0) == run_gen:
                self._new_releases_loading = False
                self._new_releases_progress = ""
                if getattr(self, "is_running", False):
                    if self.view == "home":
                        self._render_home_spotlight()
                    self._sync_open_new_releases_modal()

    def action_show_new_releases(self) -> None:
        releases = list(getattr(self, "_new_releases", []))
        loading = bool(getattr(self, "_new_releases_loading", False))
        if not getattr(self, "_new_releases_loaded", False) and not loading:
            self._load_new_releases_async()
            loading = True
        self.push_screen(
            NewReleasesModal(
                releases,
                loading=loading,
                progress_text=str(getattr(self, "_new_releases_progress", "") or ""),
                on_refresh=self._refresh_new_releases_in_place,
            ),
            self._on_new_releases_modal_result,
        )

    def _refresh_new_releases_in_place(self) -> None:
        self.notify("Actualizando novedades desde MusicBrainz...", timeout=2)
        self._load_new_releases_async(force_refresh=True)

    def _on_new_releases_modal_result(self, result: str | None) -> None:
        if result == "refresh":
            self._refresh_new_releases_in_place()

    # ── Historial por día + retomar álbum ─────────────────────────────────────

    def _get_history_store(self) -> histfeat.ListeningHistoryStore:
        store = getattr(self, "_history_store", None)
        if store is None:
            store = histfeat.ListeningHistoryStore()
            self._history_store = store
        return store

    def _record_listening_history(self, song: Song) -> None:
        if getattr(self, "private_mode", False):
            return
        try:
            self._get_history_store().record_play(song)
        except Exception as exc:
            _LOG.debug("[history] no se pudo registrar reproducción: %s", exc)

    async def _load_history_view(self) -> None:
        local_entries = self._get_history_store().list_entries()
        recent_albums: list[Album] = []
        if self.client is not None:
            try:
                recent_albums = await self.client.get_album_list("recent", size=30)
            except Exception as exc:
                _LOG.debug("[history] get_album_list recent falló: %s", exc)
        merged = histfeat.merge_with_navidrome_recent(local_entries, recent_albums)
        self._history_grouped = histfeat.group_history_by_day(merged)
        self._history_row_map = histfeat.build_history_row_map(self._history_grouped)
        if self.view == "history":
            panel = self.query_one("#tracks-panel")
            panel.border_title = "historial por día"
            opts = histfeat.build_history_options(self._history_grouped, self._spotlight_panel_width())
            self._fill("#tracks-list", opts, "#tracks-panel")

    def action_show_listening_history(self) -> None:
        if self.view != "history":
            self._record_view_history(self.view)
            self.view = "history"
            self._highlight_view("history")
        self._load_view("history")

    @work(exclusive=True, group="songs")
    async def _resume_album_from_history(self, album_id: str, song_id: str) -> None:
        if not album_id or self.client is None:
            self.notify("No se pudo retomar este álbum desde el historial", timeout=2)
            return
        try:
            songs = await self.client.get_album(album_id)
        except Exception as exc:
            self._connection_trouble(exc)
            return
        if not songs:
            self.notify("Álbum sin pistas disponibles", timeout=2)
            return
        apply_filters = getattr(self, "_apply_filters", None)
        filtered = apply_filters(songs) if callable(apply_filters) else list(songs)
        if not filtered:
            self.notify("Álbum sin pistas tras aplicar filtros", timeout=2)
            return
        idx = histfeat.find_resume_index(filtered, song_id)
        album_name = filtered[0].album or "álbum"
        self._record_view_history(self.view)
        self.view = f"album:{album_id}"
        self._current_album_name = album_name
        self._highlight_view(None)
        self._playback_source = "album"
        self._show_songs(filtered, f"album · {album_name}")
        self._play_songs(filtered, idx)
        self.notify(
            f"Retomando “{filtered[idx].album}” en pista {filtered[idx].track or idx + 1}: {filtered[idx].title}",
            timeout=3,
        )
