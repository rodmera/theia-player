"""Acciones Roon/biblioteca integradas en TheIAPlayerApp (modales, radio, etiquetas, bio)."""

from __future__ import annotations

from collections import Counter
import logging
import textwrap
from typing import Any

from rich.text import Text
from textual import work
from textual.widgets.option_list import Option

from ricekit import palette
from theiaplayer import library_features as libfeat
from theiaplayer.models import Album, Artist, Song
from theiaplayer.roon_modals import (
    AlbumTagsModal,
    CreditsExplorerModal,
    FocusModal,
    ListeningStatsModal,
    SignalPathModal,
    SpotlightModal,
)
from theiaplayer.v29_actions import V29ActionsMixin

_LOG = logging.getLogger(__name__)


_SPOTLIGHT_PLACEHOLDERS = frozenset({"", "n/a", "desconocido", "unknown"})
_VARIOUS_ARTIST_HINTS = frozenset({"varios artistas", "various artists", "varios", "various"})


def _is_spotlight_placeholder(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, (list, tuple, set)):
        return all(_is_spotlight_placeholder(x) for x in val)
    return str(val).strip().lower() in _SPOTLIGHT_PLACEHOLDERS


def merge_spotlight_preserving_existing(existing: dict | None, data: dict) -> dict:
    """Preserva año/sello/género/créditos buenos de `existing` si Gemini devuelve vacío o placeholder."""
    base = existing or {}
    merged = dict(data)
    for key in ("album", "artist", "year", "label", "genre", "producer", "composers", "key_musicians"):
        val = merged.get(key)
        if _is_spotlight_placeholder(val):
            prev = base.get(key)
            merged[key] = prev if not _is_spotlight_placeholder(prev) else "N/A"
    merged["status"] = "cached"
    return merged


def resolve_album_artist(album_artist_hint: str | None, songs: list[Song]) -> str:
    """Determina el artista del álbum (nunca el de una pista en compilaciones como Flashdance)."""
    for s in songs:
        aa = getattr(s, "album_artist", "") or ""
        if aa.strip():
            return aa.strip()
    artists = [s.artist.strip() for s in songs if s.artist and s.artist.strip()]
    counts = Counter(a.lower() for a in artists)
    hint = (album_artist_hint or "").strip()
    hint_lower = hint.lower()
    if hint:
        if len(counts) >= 2:
            if hint_lower in _VARIOUS_ARTIST_HINTS:
                return "Varios Artistas"
            total = sum(counts.values())
            top_artist, top_count = counts.most_common(1)[0]
            if top_count / total >= 0.6 and hint_lower == top_artist:
                return hint
            if top_count / total < 0.6:
                return "Varios Artistas"
        return hint
    if len(counts) >= 2:
        return "Varios Artistas"
    return artists[0] if artists else "N/A"


def build_artist_header_options(
    artist_name: str,
    bio: str,
    discography: dict[str, list[Album]],
    similar: list[dict[str, Any]],
    width: int,
) -> list[Option]:
    """Renderiza cabecera Roon para la página de artista: bio, discografía por año y similares."""
    opts: list[Option] = []
    if bio:
        opts.append(Option(Text("  📖 BIO", style=f"bold {palette.lav}"), disabled=True))
        for line in textwrap.wrap(bio[:700], width=max(20, width)):
            opts.append(Option(Text(f"  {line}", style=palette.text), disabled=True))
        opts.append(Option(Text(""), disabled=True))

    sections = (
        ("albums", "💿 ÁLBUMES"),
        ("eps", "📀 EPs & SINGLES"),
        ("compilations", "📚 COMPILACIONES"),
        ("appearances", "🤝 APARICIONES"),
    )
    for key, label in sections:
        items = discography.get(key) or []
        if not items:
            continue
        opts.append(Option(Text(f"  {label}", style=f"bold {palette.dim}"), disabled=True))
        for alb in items:
            row = Text(no_wrap=True, overflow="ellipsis")
            row.append("    ")
            row.append(alb.name, style=palette.text)
            if alb.year:
                row.append(f"  ({alb.year})", style=palette.faint)
            if alb.song_count:
                row.append(f" · {alb.song_count}♪", style=palette.vfaint)
            opts.append(Option(row, id=f"alb:{alb.id}"))
        opts.append(Option(Text(""), disabled=True))

    if similar:
        opts.append(Option(Text("  🔗 ARTISTAS SIMILARES", style=f"bold {palette.dim}"), disabled=True))
        for sim in similar[:10]:
            sid = str(sim.get("id") or "")
            sname = str(sim.get("name") or "")
            if not sname:
                continue
            row = Text(no_wrap=True, overflow="ellipsis")
            row.append("    → ", style=palette.blue)
            row.append(sname, style=palette.text)
            opts.append(Option(row, id=f"sim:{sid}:{sname}"))
        opts.append(Option(Text(""), disabled=True))
    return opts


def build_daily_selection_options(daily_items: list[dict[str, Any]], width: int) -> list[Option]:
    """Renderiza bloque de selección diaria (3–5 álbumes con reseña) en Home."""
    if not daily_items:
        return []
    opts: list[Option] = [
        Option(Text(""), disabled=True),
        Option(Text("  🌅 SELECCIÓN DIARIA", style=f"bold {palette.peach}"), disabled=True),
    ]
    for item in daily_items:
        alb = item.get("album")
        if alb is None:
            continue
        cat = str(item.get("category") or "").strip()
        reason = str(item.get("reason") or "").strip()
        row = Text(no_wrap=True, overflow="ellipsis")
        row.append(f"  💿 {alb.name}", style=palette.text)
        if alb.artist:
            row.append(f" — {alb.artist}", style=palette.dim)
        if alb.year:
            row.append(f" ({alb.year})", style=palette.faint)
        if cat:
            row.append(f"  [{cat}]", style=palette.lav)
        opts.append(Option(row, id=f"alb:{alb.id}"))
        if reason:
            short = reason[: max(40, width - 6)]
            opts.append(Option(Text(f"     {short}", style=palette.faint), disabled=True))
    opts.append(Option(Text(""), disabled=True))
    return opts


class RoonActionsMixin(V29ActionsMixin):
    """Mixin de acciones Roon para TheIAPlayerApp (evita inflar app.py)."""

    def _get_album_tags_store(self) -> libfeat.AlbumTagsStore:
        store = getattr(self, "_album_tags_store", None)
        if store is None:
            store = libfeat.AlbumTagsStore()
            self._album_tags_store = store
        return store

    @staticmethod
    def _parse_cached_items(cached: object, field: str, builder) -> list:
        if not isinstance(cached, dict):
            return []
        rows = cached.get(field)
        if not isinstance(rows, list):
            return []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                out.append(builder(row))
            except (KeyError, TypeError, ValueError):
                continue
        return out

    async def _load_all_albums_cached(self) -> list[Album]:
        cached = self.dirs.read_cache("albums-albums-all") if hasattr(self, "dirs") else None
        cached_albums = self._parse_cached_items(cached, "albums", Album.from_dict)
        is_legacy_cap = isinstance(cached, dict) and not cached.get("complete") and len(cached_albums) == 500
        if cached_albums and not (self.client is not None and is_legacy_cap):
            return cached_albums
        if self.client is None:
            return cached_albums
        try:
            if hasattr(self.client, "get_all_albums"):
                albums = await self.client.get_all_albums("alphabeticalByName", page=500)
            else:
                albums = await self.client.get_album_list("alphabeticalByName", size=500)
        except Exception as exc:
            _LOG.debug("[roon] get_album_list falló: %s", exc)
            return cached_albums
        if not albums:
            return cached_albums
        if hasattr(self, "dirs"):
            self.dirs.write_cache("albums-albums-all", {"albums": [a.to_dict() for a in albums], "complete": True})
        return albums

    async def _load_all_songs_cached(self) -> list[Song]:
        cached = self.dirs.read_cache("all-songs") if hasattr(self, "dirs") else None
        cached_songs = self._parse_cached_items(cached, "songs", Song.from_dict)
        is_legacy_cap = isinstance(cached, dict) and not cached.get("complete") and len(cached_songs) == 5000
        if cached_songs and not (self.client is not None and is_legacy_cap):
            return cached_songs
        if self.client is None:
            return cached_songs
        try:
            songs = await self.client.get_all_songs()
        except Exception as exc:
            _LOG.debug("[roon] get_all_songs falló: %s", exc)
            return cached_songs
        if not songs:
            return cached_songs
        if hasattr(self, "dirs"):
            self.dirs.write_cache("all-songs", {"songs": [s.to_dict() for s in songs], "complete": True})
        return songs

    async def _load_all_artists_safe(self) -> list[Artist]:
        if self.client is None:
            return []
        try:
            return await self.client.get_artists()
        except Exception as exc:
            _LOG.debug("[roon] get_artists falló: %s", exc)
            return []

    @work(exclusive=True, group="roon_modal")
    async def action_show_spotlight_modal(self) -> None:
        song = self._highlighted_song() or self.queue.current
        album_id = (
            (song.album_id if (song and song.album_id) else None)
            or getattr(self, "_current_spotlight_album_id", None)
        )
        if not album_id:
            self.notify("Sin álbum activo para mostrar reseña", timeout=3)
            return
        cached = self._read_spotlight(album_id) or {}
        album_info = {
            "album_id": album_id,
            "album": (cached.get("album") or (song.album if song else "") or "N/A"),
            "artist": (cached.get("artist") or (getattr(song, "album_artist", "") if song else "") or (song.artist if song else "") or "N/A"),
            "year": cached.get("year") or (str(song.year) if (song and song.year) else "N/A"),
            "label": cached.get("label") or "N/A",
            "genre": cached.get("genre") or (song.genre if song else "") or "N/A",
        }
        artists = await self._load_all_artists_safe()
        collabs = libfeat.find_library_collaborators(
            cached, artists, exclude_artist=str(album_info["artist"]), limit=9,
        )
        self.push_screen(
            SpotlightModal(album_info, cached, collaborators=collabs),
            self._on_spotlight_modal_result,
        )

    def _on_spotlight_modal_result(self, result: dict | None) -> None:
        if isinstance(result, dict) and result.get("action") == "goto_artist":
            aid = str(result.get("artist_id") or "")
            name = str(result.get("artist_name") or "")
            if aid:
                self._load_artist_songs(Artist(id=aid, name=name))

    @work(exclusive=True, group="roon_modal")
    async def action_show_stats(self) -> None:
        songs = await self._load_all_songs_cached()
        albums = await self._load_all_albums_cached()
        stats = libfeat.compute_listening_stats(songs, albums)
        self.push_screen(ListeningStatsModal(stats))

    def action_show_signal_path(self) -> None:
        song = self.queue.current or self._highlighted_song()
        if song is None:
            self.notify("Sin pista seleccionada para Signal Path", timeout=3)
            return
        eq_prof = self._get_eq_store().get_profile()
        info = libfeat.build_signal_path_info(song, self.player, self._pcfg, eq_profile=eq_prof)
        self.push_screen(SignalPathModal(info))

    @work(exclusive=True, group="roon_modal")
    async def action_show_focus(self) -> None:
        albums = await self._load_all_albums_cached()
        songs = await self._load_all_songs_cached()
        tags_store = self._get_album_tags_store()
        songs_by_album: dict[str, list[Song]] = {}
        for s in songs:
            if s.album_id:
                songs_by_album.setdefault(s.album_id, []).append(s)
        facets = libfeat.extract_focus_facets(albums, tags_store, songs_by_album=songs_by_album)
        current = getattr(self, "_focus_criteria", None)
        self._focus_context = (albums, songs_by_album)
        self.push_screen(
            FocusModal(
                facets.get("genres", []),
                facets.get("decades", []),
                facets.get("tags", []),
                current=current.to_dict() if current else None,
            ),
            self._on_focus_result,
        )

    def _on_focus_result(self, result: dict | None) -> None:
        if result is None:
            return
        criteria = libfeat.FocusCriteria.from_dict(result)
        self._focus_criteria = criteria if criteria.is_active() else None
        albums, songs_by_album = getattr(self, "_focus_context", ([], {}))
        filtered = libfeat.apply_focus_filters(albums, songs_by_album, criteria, self._get_album_tags_store())
        self._record_view_history(self.view)
        self.view = "albums-focus"
        self._highlight_view(None)
        self._show_albums(filtered, f"focus · {len(filtered)} álbumes")
        self.notify(f"Focus: {len(filtered)} álbumes", timeout=2)

    @work(exclusive=True, group="roon_modal")
    async def action_show_credits_explorer(self) -> None:
        albums = await self._load_all_albums_cached()
        albums_by_id = {a.id: a for a in albums}
        index = libfeat.build_credits_index(self.dirs.cache_dir, albums_by_id)
        if not index:
            self.notify("Sin créditos cacheados en Spotlight todavía", timeout=3)
            return
        self.push_screen(CreditsExplorerModal(index), self._on_credits_result)

    def _on_credits_result(self, result: dict | None) -> None:
        if isinstance(result, dict) and result.get("action") == "open_album":
            aid = str(result.get("album_id") or "")
            name = str(result.get("album") or "")
            if aid:
                self._load_album(aid, name)

    @work(exclusive=True, group="radio")
    async def action_start_radio(self) -> None:
        if self.client is None:
            return
        song = self._highlighted_song() or self.queue.current
        if song is None:
            self.notify("Elige un tema, álbum o artista para iniciar la radio", timeout=3)
            return
        seed_label = song.title or song.album or song.artist
        tracks: list[Song] = []
        try:
            tracks = await self.client.get_similar_songs(song.id, size=40)
        except Exception as exc:
            _LOG.debug("[radio] get_similar_songs falló: %s", exc)
        if not tracks:
            from theiaplayer.credits_features import _normalize_text, _split_genres

            all_songs = await self._load_all_songs_cached()
            seed_genres = {norm for g in _split_genres(song.genre) if (norm := _normalize_text(g))}
            if seed_genres:
                tracks = [
                    s for s in all_songs
                    if seed_genres & {norm for g in _split_genres(s.genre) if (norm := _normalize_text(g))}
                ]
            if not tracks:
                tracks = list(all_songs)
        if not tracks:
            self.notify("No se encontraron temas similares en tu biblioteca", timeout=3)
            return
        mixed = self._reorder_for_artist_diversity([song, *[t for t in tracks if t.id != song.id]])
        apply_filters = getattr(self, "_apply_filters", None)
        if callable(apply_filters):
            mixed = apply_filters(mixed)
        mixed = mixed[:40]
        if not mixed:
            self.notify("No se encontraron temas similares en tu biblioteca", timeout=3)
            return
        self._playback_source = "radio"
        self._show_songs(mixed, f"radio · {seed_label}")
        self._play_songs(mixed, 0)
        self.notify(f"Radio biblioteca desde “{seed_label}” ({len(mixed)} temas)", timeout=3)

    def action_edit_album_tags(self) -> None:
        song = self._highlighted_song() or self.queue.current
        album_id = (
            (song.album_id if (song and song.album_id) else None)
            or getattr(self, "_current_spotlight_album_id", None)
        )
        if not album_id:
            self.notify("Sin álbum activo para etiquetar", timeout=3)
            return
        album_title = (song.album if song else "") or getattr(self, "_current_album_name", "") or album_id
        store = self._get_album_tags_store()
        self._editing_tags_album_id = album_id
        self.push_screen(
            AlbumTagsModal(album_title, store.get_tags(album_id), store.all_tags()),
            self._on_album_tags_saved,
        )

    def _on_album_tags_saved(self, result: list[str] | None) -> None:
        album_id = getattr(self, "_editing_tags_album_id", None)
        self._editing_tags_album_id = None
        if result is None or not album_id:
            return
        saved = self._get_album_tags_store().set_tags(album_id, result)
        self.notify(f"Etiquetas guardadas ({len(saved)}) en JSON local", timeout=2)
