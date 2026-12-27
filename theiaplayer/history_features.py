"""Listening history persistence, day grouping, and resume-from-track helpers."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
import fcntl
import json
import logging
import os
from pathlib import Path
import tempfile
from typing import Any

from rich.text import Text
from textual.widgets.option_list import Option

from ricekit import palette
from theiaplayer.models import Album, Song

DEFAULT_HISTORY_FILE = Path.home() / ".local/share/theia-player/listening_history.json"
MAX_HISTORY_ENTRIES = 5000

_LOG = logging.getLogger(__name__)
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_VALID_SOURCES = frozenset({"local", "navidrome"})

__all__ = [
    "DEFAULT_HISTORY_FILE",
    "MAX_HISTORY_ENTRIES",
    "HistoryEntry",
    "ListeningHistoryStore",
    "merge_with_navidrome_recent",
    "group_history_by_day",
    "find_resume_index",
    "build_history_row_map",
    "build_history_options",
]


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_str(value: Any, default: str = "") -> str:
    return str(value) if value is not None else default


def _normalize_source(value: Any) -> str:
    clean = _safe_str(value).strip().lower()
    return clean if clean in _VALID_SOURCES else "local"


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_iso_utc(dt: datetime) -> str:
    return _ensure_utc(dt).isoformat()


def _parse_iso_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = f"{raw[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        try:
            day = date.fromisoformat(raw[:10])
        except ValueError:
            return None
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return _ensure_utc(parsed)


def _sort_entries_newest_first(entries: Sequence[HistoryEntry]) -> list[HistoryEntry]:
    return sorted(
        entries,
        key=lambda item: _parse_iso_utc(item.played_at) or _EPOCH_UTC,
        reverse=True,
    )


def _has_exact_time(iso_str: str) -> bool:
    if not iso_str or ("T" not in iso_str and " " not in iso_str):
        return False
    dt = _parse_iso_utc(iso_str)
    if dt is None:
        return False
    return any((dt.hour, dt.minute, dt.second, dt.microsecond))


@dataclass
class HistoryEntry:
    """Single listening history record (local play or Navidrome recent album)."""

    song_id: str
    title: str
    artist: str
    album: str
    album_id: str
    track: int
    duration: int
    played_at: str
    source: str = "local"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> HistoryEntry:
        return cls(
            song_id=_safe_str(d.get("song_id")),
            title=_safe_str(d.get("title")),
            artist=_safe_str(d.get("artist")),
            album=_safe_str(d.get("album")),
            album_id=_safe_str(d.get("album_id")),
            track=_safe_int(d.get("track"), default=0),
            duration=_safe_int(d.get("duration"), default=0),
            played_at=_safe_str(d.get("played_at")),
            source=_normalize_source(d.get("source", "local")),
        )


class ListeningHistoryStore:
    """Atomic local JSON store for listening history entries (newest-first)."""

    def __init__(
        self,
        path: Path | None = None,
        max_entries: int = MAX_HISTORY_ENTRIES,
    ) -> None:
        self.path = Path(path) if path is not None else DEFAULT_HISTORY_FILE
        self.max_entries = max(0, int(max_entries))
        self._entries: list[HistoryEntry] = self._load()

    def _load(self, *, strict: bool = False) -> list[HistoryEntry]:
        if not self.path.exists():
            return []
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            _LOG.warning("listening_history.json error I/O (%s): %s", self.path, exc)
            if strict:
                raise
            return []
        except UnicodeDecodeError as exc:
            _LOG.warning("listening_history.json bytes no-UTF-8 (%s): %s", self.path, exc)
            if strict:
                raise RuntimeError(
                    f"listening_history.json corrupto no-UTF-8 ({self.path}): {exc}"
                ) from exc
            return []
        try:
            raw = json.loads(text)
        except (ValueError, TypeError) as exc:
            _LOG.warning("listening_history.json corrupto (%s): %s", self.path, exc)
            if strict:
                raise RuntimeError(
                    f"listening_history.json corrupto ({self.path}): {exc}"
                ) from exc
            return []
        if not isinstance(raw, list):
            _LOG.warning("listening_history.json debe ser una lista JSON (%s)", self.path)
            if strict:
                raise RuntimeError(f"listening_history.json debe ser una lista JSON ({self.path})")
            return []
        entries = [HistoryEntry.from_dict(item) for item in raw if isinstance(item, Mapping)]
        return _sort_entries_newest_first(entries)[: self.max_entries]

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

    def _save(self, entries: Sequence[HistoryEntry] | None = None) -> None:
        payload = [e.to_dict() for e in (self._entries if entries is None else entries)]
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
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            replaced = True
        finally:
            if not replaced:
                tmp_path.unlink(missing_ok=True)

    def _load_for_write(self) -> list[HistoryEntry]:
        try:
            return self._load(strict=True)
        except RuntimeError as exc:
            _LOG.warning("Recuperando historial corrupto al escribir (%s): %s", self.path, exc)
            return []

    def record_play(
        self,
        song: Song,
        *,
        played_at: datetime | None = None,
        dedup_window_s: float = 60.0,
    ) -> HistoryEntry:
        """Record a song play atomically, deduplicating rapid repeats of the latest track."""
        ts = _ensure_utc(played_at if played_at is not None else datetime.now(timezone.utc))
        entry = HistoryEntry(
            song_id=_safe_str(song.id),
            title=_safe_str(song.title),
            artist=_safe_str(song.artist),
            album=_safe_str(song.album),
            album_id=_safe_str(song.album_id),
            track=_safe_int(song.track, default=0),
            duration=_safe_int(song.duration, default=0),
            played_at=_format_iso_utc(ts),
            source="local",
        )
        with self._file_lock():
            current = self._load_for_write()
            deduped = self._try_dedup(current, entry, ts, dedup_window_s)
            if deduped is not None:
                merged, updated = deduped
                self._save(updated)
                self._entries = updated
                return merged
            updated = _sort_entries_newest_first([entry, *current])[: self.max_entries]
            self._save(updated)
            self._entries = updated
            return entry

    def _try_dedup(
        self,
        current: list[HistoryEntry],
        entry: HistoryEntry,
        ts: datetime,
        dedup_window_s: float,
    ) -> tuple[HistoryEntry, list[HistoryEntry]] | None:
        if not current or dedup_window_s <= 0 or not entry.song_id:
            return None
        latest = current[0]
        if latest.song_id != entry.song_id:
            return None
        prev_dt = _parse_iso_utc(latest.played_at)
        if prev_dt is None or abs((ts - prev_dt).total_seconds()) > dedup_window_s:
            return None
        merged = HistoryEntry(
            song_id=entry.song_id,
            title=entry.title or latest.title,
            artist=entry.artist or latest.artist,
            album=entry.album or latest.album,
            album_id=entry.album_id or latest.album_id,
            track=entry.track or latest.track,
            duration=entry.duration or latest.duration,
            played_at=_format_iso_utc(max(ts, prev_dt)),
            source="local",
        )
        return merged, [merged, *current[1:]][: self.max_entries]

    def list_entries(self, limit: int | None = None) -> list[HistoryEntry]:
        """Return stored entries ordered newest-first."""
        if limit is None:
            return list(self._entries)
        if limit <= 0:
            return []
        return list(self._entries[:limit])

    def clear(self) -> None:
        """Clear all stored entries atomically."""
        with self._file_lock():
            self._save([])
            self._entries = []


def merge_with_navidrome_recent(
    local_entries: Sequence[HistoryEntry],
    recent_albums: Sequence[Album],
    *,
    now: datetime | None = None,
) -> list[HistoryEntry]:
    """Merge local plays with Navidrome recent albums without duplicating known albums."""
    fallback_dt = _ensure_utc(now if now is not None else datetime.now(timezone.utc))
    fallback_iso = _format_iso_utc(fallback_dt)
    seen_album_ids = {entry.album_id for entry in local_entries if entry.album_id}
    combined = list(local_entries)

    for album in recent_albums:
        album_id = _safe_str(album.id)
        if not album_id or album_id in seen_album_ids:
            continue
        seen_album_ids.add(album_id)
        raw_ts = getattr(album, "played", None) or getattr(album, "created", None)
        parsed_ts = _parse_iso_utc(raw_ts) if raw_ts else None
        combined.append(
            HistoryEntry(
                song_id="",
                title=_safe_str(album.name),
                artist=_safe_str(album.artist),
                album=_safe_str(album.name),
                album_id=album_id,
                track=0,
                duration=_safe_int(album.duration, default=0),
                played_at=_format_iso_utc(parsed_ts) if parsed_ts is not None else fallback_iso,
                source="navidrome",
            )
        )

    return _sort_entries_newest_first(combined)


def group_history_by_day(
    entries: Sequence[HistoryEntry],
    *,
    today: date | None = None,
    tz: tzinfo | None = None,
) -> list[dict[str, Any]]:
    """Group listening history entries newest-first by calendar day with resume metadata."""
    target_tz = tz if tz is not None else (datetime.now().astimezone().tzinfo or timezone.utc)
    ref_today = today if today is not None else datetime.now(target_tz).date()
    yesterday = ref_today - timedelta(days=1)

    buckets: dict[date, list[HistoryEntry]] = {}
    for entry in _sort_entries_newest_first(entries):
        parsed = _parse_iso_utc(entry.played_at) or _EPOCH_UTC
        day = parsed.astimezone(target_tz).date()
        buckets.setdefault(day, []).append(entry)

    grouped: list[dict[str, Any]] = []
    for day in sorted(buckets.keys(), reverse=True):
        day_entries = buckets[day]
        date_key = day.isoformat()
        if day == ref_today:
            label = f"Hoy — {date_key}"
        elif day == yesterday:
            label = f"Ayer — {date_key}"
        else:
            label = date_key
        grouped.append(
            {
                "date_key": date_key,
                "label": label,
                "entries": day_entries,
                "count": len(day_entries),
                "albums": _extract_day_albums(day_entries),
            }
        )
    return grouped


def _extract_day_albums(day_entries: Sequence[HistoryEntry]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    albums: list[dict[str, Any]] = []
    for entry in day_entries:
        if not entry.album_id or entry.album_id in seen:
            continue
        seen.add(entry.album_id)
        albums.append(
            {
                "album_id": entry.album_id,
                "album": entry.album,
                "artist": entry.artist,
                "song_id": entry.song_id,
                "title": entry.title,
                "track": entry.track,
                "played_at": entry.played_at,
            }
        )
    return albums


def find_resume_index(album_songs: Sequence[Song], target_song_id: str) -> int:
    """Return 0-based index of target_song_id within album_songs, or 0 if not found."""
    if not target_song_id or not album_songs:
        return 0
    needle = str(target_song_id)
    for idx, song in enumerate(album_songs):
        if str(song.id) == needle:
            return idx
    return 0


def _format_entry_time(entry: HistoryEntry, tz: tzinfo | None = None) -> str:
    if entry.source == "navidrome" and not _has_exact_time(entry.played_at):
        return "Navidrome"
    parsed = _parse_iso_utc(entry.played_at)
    if parsed is None:
        return "Navidrome" if entry.source == "navidrome" else "--:--"
    target_tz = tz if tz is not None else (datetime.now().astimezone().tzinfo or timezone.utc)
    return parsed.astimezone(target_tz).strftime("%H:%M")


def build_history_row_map(
    grouped_days: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[str, str]]:
    """Map unique option IDs (`hist:<row_index>`) to `(album_id, song_id)` pairs."""
    row_map: dict[str, tuple[str, str]] = {}
    idx = 0
    for day in grouped_days:
        for entry in day.get("entries") or ():
            row_map[f"hist:{idx}"] = (entry.album_id, entry.song_id)
            idx += 1
    return row_map


def build_history_options(
    grouped_days: Sequence[Mapping[str, Any]],
    width: int,
    *,
    tz: tzinfo | None = None,
) -> list[Option]:
    """Build OptionList items for the History view grouped by calendar day."""
    _ = width
    if not grouped_days:
        return [
            Option(
                Text(
                    "  Sin historial de reproducción todavía — reproduce un tema para comenzar.",
                    style=palette.dim,
                ),
                disabled=True,
            )
        ]

    options: list[Option] = []
    row_idx = 0
    for day in grouped_days:
        label = _safe_str(day.get("label") or day.get("date_key"))
        entries = list(day.get("entries") or ())
        count = _safe_int(day.get("count"), default=len(entries))
        options.append(
            Option(
                Text(
                    f"  📅 {label}  ({count} reproducciones)",
                    style=f"bold {palette.peach}",
                ),
                disabled=True,
            )
        )
        for entry in entries:
            options.append(_build_entry_option(entry, row_idx, tz=tz))
            row_idx += 1
    return options


def _build_entry_option(entry: HistoryEntry, row_idx: int, *, tz: tzinfo | None = None) -> Option:
    stamp = _format_entry_time(entry, tz=tz)
    row = Text(no_wrap=True, overflow="ellipsis")
    row.append(f"    {stamp}  ", style=palette.faint)
    row.append(entry.title or entry.album or "?", style=palette.text)
    if entry.artist:
        row.append(f" — {entry.artist}", style=palette.dim)
    if entry.album and entry.album != entry.title:
        row.append(f" · {entry.album}", style=palette.sub)
    if entry.track > 0 and entry.album_id:
        row.append(f"  [retomar pista {entry.track}]", style=palette.lav)
    return Option(row, id=f"hist:{row_idx}")
