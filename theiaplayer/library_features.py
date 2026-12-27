"""Pure library helpers and async utilities for Roon-like features."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .credits_features import (
    _WS_RE,
    _attr,
    _normalize_text,
    _split_genres,
    build_credits_index,
    find_library_collaborators,
    parse_credit_names,
    select_daily_albums,
)
from .models import Album, Song
from .player import choose_audio_driver, resolve_audio_exclusive

DEFAULT_TAGS_FILE = Path.home() / ".local/share/theia-player/album_tags.json"

_EP_TITLE_RE = re.compile(r"\b(?:ep|single)\b|(?<![\w.])e\.p\.(?![\w.])", re.IGNORECASE)
_EP_TYPE_RE = re.compile(r"\b(?:eps?|singles?)\b|(?<![\w.])e\.p\.(?![\w.])", re.IGNORECASE)
_COMPILATION_TITLE_RE = re.compile(
    r"\b(?:greatest\s+hits|best\s+of|anthology|soundtrack|ost|live|en\s+vivo|"
    r"compilation|compilado|collection|essentials)\b",
    re.IGNORECASE,
)
_COMPILATION_TYPE_RE = re.compile(
    r"\b(?:compilations?|greatest|best|anthology|soundtracks?|live)\b",
    re.IGNORECASE,
)
_WIKI_USER_AGENT = "theia-player/2.7 (https://github.com/rodmera/theia-player)"

__all__ = [
    "DEFAULT_TAGS_FILE",
    "AlbumTagsStore",
    "FocusCriteria",
    "apply_focus_filters",
    "extract_focus_facets",
    "parse_credit_names",
    "build_credits_index",
    "find_library_collaborators",
    "select_daily_albums",
    "categorize_artist_discography",
    "fetch_wikipedia_es_bio",
    "compute_listening_stats",
    "build_signal_path_info",
]


def _normalize_tag(tag: Any) -> str:
    return _WS_RE.sub(" ", tag).strip() if isinstance(tag, str) else ""


def _dedupe_tags(tags: Sequence[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags:
        clean = _normalize_tag(raw)
        if clean and (key := clean.casefold()) not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _album_decade(year: Any) -> str:
    try:
        y = int(year)
    except (TypeError, ValueError):
        return ""
    return f"{(y // 10) * 10}s" if y > 0 else ""


def _bump_stat(table: dict[str, dict[str, Any]], key: str, base: dict[str, Any], plays: int) -> None:
    entry = table.setdefault(key, base)
    entry["plays"] += plays
    entry["songs"] += 1


# ── 1. Etiquetas propias por álbum (JSON local, nunca FLAC) ───────────────────


class AlbumTagsStore:
    """Atomic local JSON store for custom per-album tags."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_TAGS_FILE
        self._data: dict[str, list[str]] = self._load()

    def _load(self, *, strict: bool = False) -> dict[str, list[str]]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            if strict:
                raise RuntimeError(f"album_tags.json ilegible o corrupto ({self.path}): {exc}") from exc
            return {}
        if not isinstance(raw, dict):
            if strict:
                raise RuntimeError(f"album_tags.json debe ser un objeto JSON ({self.path})")
            return {}
        cleaned: dict[str, list[str]] = {}
        for album_id, tags in raw.items():
            if isinstance(album_id, str) and album_id.strip() and isinstance(tags, list):
                if deduped := _dedupe_tags(tags):
                    cleaned[album_id] = deduped
        return cleaned

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(f"{self.path.name}.lock")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _save(self, data: dict[str, list[str]] | None = None) -> None:
        payload = self._data if data is None else data
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        replaced = False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            replaced = True
        finally:
            if not replaced:
                tmp_path.unlink(missing_ok=True)

    def get_tags(self, album_id: str) -> list[str]:
        return list(self._data.get(str(album_id), ()))

    def set_tags(self, album_id: str, tags: list[str]) -> list[str]:
        key = str(album_id)
        deduped = _dedupe_tags(tags)
        with self._file_lock():
            updated = dict(self._load(strict=True))
            if deduped:
                updated[key] = deduped
            else:
                updated.pop(key, None)
            self._save(updated)
            self._data = updated
        return list(deduped)

    def add_tag(self, album_id: str, tag: str) -> list[str]:
        key = str(album_id)
        clean = _normalize_tag(tag)
        if not clean:
            return self.get_tags(album_id)
        with self._file_lock():
            updated = dict(self._load(strict=True))
            current = list(updated.get(key, ()))
            if any(t.casefold() == clean.casefold() for t in current):
                self._data = updated
                return current
            deduped = _dedupe_tags([*current, clean])
            updated[key] = deduped
            self._save(updated)
            self._data = updated
            return list(deduped)

    def remove_tag(self, album_id: str, tag: str) -> list[str]:
        key = str(album_id)
        clean = _normalize_tag(tag)
        if not clean:
            return self.get_tags(album_id)
        with self._file_lock():
            updated = dict(self._load(strict=True))
            current = list(updated.get(key, ()))
            remaining = [t for t in current if t.casefold() != clean.casefold()]
            if len(remaining) == len(current):
                self._data = updated
                return current
            if remaining:
                updated[key] = remaining
            else:
                updated.pop(key, None)
            self._save(updated)
            self._data = updated
            return list(remaining)

    def all_tags(self) -> list[str]:
        seen: dict[str, str] = {}
        for tags in self._data.values():
            for tag in tags:
                seen.setdefault(tag.casefold(), tag)
        return sorted(seen.values(), key=str.casefold)

    def albums_with_tag(self, tag: str) -> set[str]:
        target = _normalize_tag(tag).casefold()
        if not target:
            return set()
        return {
            album_id
            for album_id, tags in self._data.items()
            if any(t.casefold() == target for t in tags)
        }


# ── 2. Focus (filtros combinables, sin Hi-Res) ────────────────────────────────


@dataclass
class FocusCriteria:
    """Combinable Focus filter criteria (AND semantics)."""

    decade: str = ""
    genre: str = ""
    starred_only: bool = False
    unplayed_only: bool = False
    min_plays: int = 0
    tag: str = ""

    def is_active(self) -> bool:
        return bool(
            self.decade.strip()
            or self.genre.strip()
            or self.starred_only
            or self.unplayed_only
            or self.min_plays > 0
            or self.tag.strip()
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "decade": self.decade,
            "genre": self.genre,
            "starred_only": bool(self.starred_only),
            "unplayed_only": bool(self.unplayed_only),
            "min_plays": int(self.min_plays),
            "tag": self.tag,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "FocusCriteria":
        if not isinstance(d, Mapping):
            return cls()
        try:
            min_plays = max(0, int(d.get("min_plays", 0) or 0))
        except (TypeError, ValueError):
            min_plays = 0
        return cls(
            decade=str(d.get("decade") or "").strip(),
            genre=str(d.get("genre") or "").strip(),
            starred_only=bool(d.get("starred_only", False)),
            unplayed_only=bool(d.get("unplayed_only", False)),
            min_plays=min_plays,
            tag=str(d.get("tag") or "").strip(),
        )


def apply_focus_filters(
    albums: Sequence[Album],
    songs_by_album: Mapping[str, Sequence[Song]],
    criteria: FocusCriteria,
    tags_store: AlbumTagsStore | None = None,
) -> list[Album]:
    """Filter albums combining all active Focus criteria with AND."""
    if not criteria.is_active():
        return list(albums)

    decade_filter = criteria.decade.strip().casefold()
    if len(decade_filter) == 4 and decade_filter.isdigit():
        decade_filter += "s"
    genre_filter = _normalize_text(criteria.genre)
    tag_filter = _normalize_tag(criteria.tag)
    tagged_ids = tags_store.albums_with_tag(tag_filter) if (tag_filter and tags_store is not None) else set()

    result: list[Album] = []
    for album in albums:
        songs = songs_by_album.get(album.id, ())
        if decade_filter and _album_decade(album.year).casefold() != decade_filter:
            continue
        if genre_filter:
            album_genres: set[str] = set()
            for raw in (_attr(album, "genre", ""), *(s.genre for s in songs)):
                if raw:
                    album_genres.add(_normalize_text(str(raw)))
                    album_genres.update(_normalize_text(p) for p in _split_genres(str(raw)))
            if genre_filter not in album_genres:
                continue
        if criteria.starred_only and not (album.starred or any(s.starred for s in songs)):
            continue
        if criteria.unplayed_only or criteria.min_plays > 0:
            plays = (
                sum(max(0, int(s.play_count or 0)) for s in songs)
                if songs
                else max(0, int(_attr(album, "play_count", 0) or 0))
            )
            if (criteria.unplayed_only and plays != 0) or plays < criteria.min_plays:
                continue
        if tag_filter and album.id not in tagged_ids:
            continue
        result.append(album)
    return result


def extract_focus_facets(
    albums: Sequence[Album],
    tags_store: AlbumTagsStore | None = None,
    *,
    songs_by_album: Mapping[str, Sequence[Song]] | None = None,
) -> dict[str, list[str]]:
    """Extract sorted unique ``decades``, ``genres``, and ``tags`` facets."""
    decades: set[str] = set()
    genres: dict[str, str] = {}
    for album in albums:
        if decade := _album_decade(album.year):
            decades.add(decade)
        sources = [_attr(album, "genre", "")]
        if songs_by_album:
            sources.extend(s.genre for s in songs_by_album.get(album.id, ()))
        for raw in sources:
            for part in _split_genres(raw):
                genres.setdefault(part.casefold(), part)
    return {
        "decades": sorted(decades),
        "genres": sorted(genres.values(), key=str.casefold),
        "tags": tags_store.all_tags() if tags_store is not None else [],
    }


# ── 5. Página de artista estilo Roon ──────────────────────────────────────────


def categorize_artist_discography(
    albums: Sequence[Album],
    artist_name: str,
    *,
    all_songs: Sequence[Song] | None = None,
) -> dict[str, list[Album]]:
    """Categorize discography into albums/eps/compilations/appearances by year desc."""
    buckets: dict[str, list[Album]] = {
        "albums": [],
        "eps": [],
        "compilations": [],
        "appearances": [],
    }
    target = _normalize_text(artist_name)
    song_artists: dict[str, set[str]] = defaultdict(set)
    for song in all_songs or ():
        if song.album_id and (norm_sa := _normalize_text(song.artist)):
            song_artists[song.album_id].add(norm_sa)

    seen_ids: set[str] = set()
    for album in albums:
        if album.id in seen_ids:
            continue
        seen_ids.add(album.id)
        album_artist = _normalize_text(album.artist)
        rel_type = (album.release_type or "").strip().casefold()
        title = album.name or ""

        if (album_artist and target and album_artist != target) or (
            not album_artist and target and album.id in song_artists and target not in song_artists[album.id]
        ):
            buckets["appearances"].append(album)
        elif _EP_TYPE_RE.search(rel_type) or _EP_TITLE_RE.search(title):
            buckets["eps"].append(album)
        elif _COMPILATION_TYPE_RE.search(rel_type) or _COMPILATION_TITLE_RE.search(title):
            buckets["compilations"].append(album)
        else:
            buckets["albums"].append(album)

    for items in buckets.values():
        items.sort(key=lambda a: (-(int(a.year or 0)), (a.name or "").casefold()))
    return buckets


async def fetch_wikipedia_es_bio(
    artist_name: str,
    http_client: Any = None,
    timeout: float = 5.0,
) -> str:
    """Fetch a clean artist summary from the Spanish Wikipedia REST API."""
    clean = (artist_name or "").strip()
    if not clean:
        return ""
    url = f"https://es.wikipedia.org/api/rest_v1/page/summary/{quote(clean.replace(' ', '_'), safe='')}"
    headers = {"User-Agent": _WIKI_USER_AGENT, "Accept": "application/json"}
    try:
        if http_client is not None:
            resp = await http_client.get(url, headers=headers, timeout=timeout)
        else:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                resp = await client.get(url, headers=headers)
        if getattr(resp, "status_code", 0) != 200:
            return ""
        data = resp.json()
        if not isinstance(data, dict) or data.get("type") == "disambiguation":
            return ""
        return _WS_RE.sub(" ", str(data.get("extract") or "").strip())
    except Exception:
        return ""


# ── 6. Estadísticas de escucha ────────────────────────────────────────────────


def compute_listening_stats(songs: Sequence[Song], albums: Sequence[Album]) -> dict[str, Any]:
    """Compute library totals and top-10 artists, albums, and genres."""
    album_map = {a.id: a for a in albums}
    artists_set = {na for a in albums if (na := _normalize_text(a.artist))}
    artist_stats: dict[str, dict[str, Any]] = {}
    album_stats: dict[str, dict[str, Any]] = {}
    genre_stats: dict[str, dict[str, Any]] = {}
    total_plays = starred_count = unplayed_count = 0

    for song in songs:
        plays = max(0, int(song.play_count or 0))
        total_plays += plays
        starred_count += int(bool(song.starred))
        unplayed_count += int(plays == 0)

        if norm_a := _normalize_text(song.artist):
            artists_set.add(norm_a)
            _bump_stat(artist_stats, norm_a, {"name": song.artist.strip(), "plays": 0, "songs": 0}, plays)

        if album_key := (song.album_id or _normalize_text(song.album)):
            ref = album_map.get(song.album_id or "")
            _bump_stat(album_stats, album_key, {
                "album_id": song.album_id or "",
                "name": (ref.name if ref else song.album) or "",
                "artist": (ref.artist if ref else song.artist) or "",
                "plays": 0,
                "songs": 0,
            }, plays)

        for genre in _split_genres(song.genre):
            if norm_g := _normalize_text(genre):
                _bump_stat(genre_stats, norm_g, {"genre": genre, "plays": 0, "songs": 0}, plays)

    return {
        "total_songs": len(songs),
        "total_albums": len(albums),
        "total_artists": len(artists_set),
        "total_plays": total_plays,
        "starred_count": starred_count,
        "unplayed_count": unplayed_count,
        "top_artists": sorted(artist_stats.values(), key=lambda x: (-x["plays"], -x["songs"], x["name"].casefold()))[:10],
        "top_albums": sorted(album_stats.values(), key=lambda x: (-x["plays"], -x["songs"], x["name"].casefold()))[:10],
        "top_genres": sorted(genre_stats.values(), key=lambda x: (-x["plays"], -x["songs"], x["genre"].casefold()))[:10],
    }


# ── 7. Signal Path ────────────────────────────────────────────────────────────


def build_signal_path_info(
    song: Song | None,
    player: Any,
    pcfg: Mapping[str, Any] | None,
    *,
    album_rg_db: str = "",
) -> dict[str, Any]:
    """Build structured playback Signal Path info for the active track."""
    cfg = pcfg or {}
    raw_sr = _attr(song, "sampling_rate", None) if song is not None else None
    if raw_sr is None and song is not None:
        raw_sr = _attr(song, "sample_rate", None)
    raw_bd = _attr(song, "bit_depth", None) if song is not None else None

    rg_mode = str(cfg.get("replaygain", "album") or "no").strip().casefold()
    try:
        rg_preamp = float(cfg.get("replaygain_preamp", 0.0) or 0.0)
    except (TypeError, ValueError):
        rg_preamp = 0.0
    try:
        rg_fallback = float(cfg.get("replaygain_fallback", -6.0) or -6.0)
    except (TypeError, ValueError):
        rg_fallback = -6.0

    rg_db = (album_rg_db or "").strip()
    if rg_mode in ("no", "off", "false", "none", ""):
        rg_applied = "off"
    else:
        rg_applied = rg_db if rg_db else f"fallback {rg_fallback:+.1f} dB"

    audio_driver = choose_audio_driver(cfg.get("audio_driver") or cfg.get("ao")) or "auto"
    audio_device = "auto"
    if callable(getter := getattr(player, "get_current_audio_device", None)):
        try:
            if isinstance(dev := getter(), str) and dev.strip():
                audio_device = dev.strip()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).debug("[signal_path] no se pudo leer audio_device: %s", exc)

    req_exclusive = bool(cfg.get("audio_exclusive", False))
    eff_exclusive = resolve_audio_exclusive(req_exclusive, audio_driver)
    exclusive_note = (
        f"Desactivado por {audio_driver}: PipeWire/Pulse es un mezclador compartido "
        "(audio_exclusive requiere ALSA directo)."
        if (req_exclusive and not eff_exclusive)
        else ""
    )

    return {
        "format": (song.suffix or "").strip().upper() if song is not None else "",
        "sample_rate": raw_sr if isinstance(raw_sr, (int, float)) and raw_sr > 0 else None,
        "bit_depth": raw_bd if isinstance(raw_bd, int) and raw_bd > 0 else None,
        "bitrate": song.bit_rate if song is not None else None,
        "replaygain_mode": rg_mode,
        "replaygain_preamp": rg_preamp,
        "replaygain_fallback": rg_fallback,
        "replaygain_applied": rg_applied,
        "replaygain_album_db": rg_db,
        "gapless": str(cfg.get("gapless", "yes") or "no").strip(),
        "audio_driver": audio_driver,
        "audio_device": audio_device,
        "audio_exclusive": eff_exclusive,
        "audio_exclusive_requested": req_exclusive,
        "audio_exclusive_note": exclusive_note,
    }
