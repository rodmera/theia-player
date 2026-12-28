"""Caché atómico en disco con lock de archivo para novedades de MusicBrainz."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

_LOG = logging.getLogger(__name__)
DEFAULT_CACHE_TTL_S = 7 * 24 * 3600.0
DEFAULT_RELEASES_CACHE = Path.home() / ".cache" / "theia-player" / "new_releases_cache.json"


def _merge_mbids(existing: Mapping[str, Any], incoming: Mapping[str, str]) -> dict[str, str]:
    merged: dict[str, str] = {}
    if isinstance(existing.get("artist_mbids"), dict):
        merged.update(
            {str(k): str(v) for k, v in existing["artist_mbids"].items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
        )
    merged.update(
        {str(k): v for k, v in incoming.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
    )
    return merged


class NewReleasesCache:
    """Thread/process-safe JSON cache for artist MBIDs and discovered releases."""

    def __init__(
        self,
        path: Path | None = None,
        ttl_seconds: float | None = None,
    ) -> None:
        nr_mod = sys.modules.get("theiaplayer.new_releases")
        default_path = getattr(nr_mod, "DEFAULT_RELEASES_CACHE", DEFAULT_RELEASES_CACHE)
        default_ttl = getattr(nr_mod, "DEFAULT_CACHE_TTL_S", DEFAULT_CACHE_TTL_S)
        self.path = Path(path) if path is not None else Path(default_path)
        self.ttl_seconds = float(default_ttl if ttl_seconds is None else ttl_seconds)

    def _read_raw(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            _LOG.warning("[new_releases] cache corrupto o ilegible (%s): %s", self.path, exc)
            return None
        return payload if isinstance(payload, dict) else None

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

    def _write_atomic(self, payload: Mapping[str, Any]) -> None:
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

    def load_fresh(self, now: float | None = None) -> list[Any] | None:
        from theiaplayer.new_releases import NewRelease

        payload = self._read_raw()
        if payload is None:
            return None
        try:
            fetched_at = float(payload["fetched_at"])
        except (KeyError, TypeError, ValueError):
            return None
        if not math.isfinite(fetched_at):
            return None
        current = time.time() if now is None else float(now)
        if not math.isfinite(current):
            return None
        age = current - fetched_at
        if age < 0 or age >= self.ttl_seconds:
            return None
        raw_releases = payload.get("releases")
        if not isinstance(raw_releases, list):
            return None
        return [NewRelease.from_dict(item) for item in raw_releases if isinstance(item, Mapping)]

    def load_mbids(self) -> dict[str, str]:
        payload = self._read_raw()
        if payload is None:
            return {}
        raw_mbids = payload.get("artist_mbids")
        if not isinstance(raw_mbids, dict):
            return {}
        return {
            str(k): str(v)
            for k, v in raw_mbids.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        }

    def save(
        self,
        releases: Sequence[Any],
        artist_mbids: Mapping[str, str],
        now: float | None = None,
    ) -> None:
        with self._file_lock():
            existing = self._read_raw() or {}
            payload = {
                "fetched_at": time.time() if now is None else float(now),
                "artist_mbids": _merge_mbids(existing, artist_mbids),
                "releases": [rel.to_dict() for rel in releases],
            }
            self._write_atomic(payload)

    def save_mbids_checkpoint(self, artist_mbids: Mapping[str, str]) -> None:
        """Persist resolved artist MBIDs without marking releases cache as fresh."""
        if not artist_mbids:
            return
        with self._file_lock():
            existing = self._read_raw() or {}
            payload: dict[str, Any] = {
                "artist_mbids": _merge_mbids(existing, artist_mbids),
                "releases": existing.get("releases") if isinstance(existing.get("releases"), list) else [],
            }
            if "fetched_at" in existing:
                payload["fetched_at"] = existing["fetched_at"]
            self._write_atomic(payload)
