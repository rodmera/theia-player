"""New releases discovery from MusicBrainz for library artists."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, timedelta
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

import httpx
from rich.text import Text
from textual.widgets.option_list import Option

from ricekit import palette
from theiaplayer.models import Album

_LOG = logging.getLogger(__name__)

MUSICBRAINZ_BASE_URL = "https://musicbrainz.org/ws/2"
MUSICBRAINZ_USER_AGENT = "theia-player/2.9.0 (https://github.com/rodmera/theia-player)"
DEFAULT_RELEASES_CACHE = Path.home() / ".cache/theia-player/new_releases_cache.json"
DEFAULT_CACHE_TTL_S = 24 * 3600
DEFAULT_MIN_INTERVAL_S = 1.05
DEFAULT_LOOKBACK_DAYS = 730
DEFAULT_TIMEOUT_S = 10.0

_ALLOWED_PRIMARY_TYPES = frozenset({"album", "ep"})
_SKIP_ARTIST_NAMES = frozenset({"", "various artists", "varios artistas", "various", "varios"})

_EDITION_TAG_RE = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")
_EXCLUDED_TITLE_RE = re.compile(
    r"(?:\((?:[^)]*\blive\b[^)]*)\)|\[(?:[^\]]*\blive\b[^\]]*)\]|\blive\s*$|\b("
    r"en vivo|live at|live in|live from|live album|unplugged|greatest hits|best of|anthology|"
    r"compilation|compilado|reissue|reedici[oó]n|remaster(?:ed)?|anniversary edition|box set"
    r")\b)",
    re.IGNORECASE,
)
_DATE_FULL_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATE_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_DATE_YEAR_RE = re.compile(r"^(\d{4})$")


@dataclass(frozen=True)
class NewRelease:
    """A recent studio Album or EP missing from the local Navidrome library."""

    artist: str
    title: str
    release_type: str
    release_date: str
    mbid: str = ""
    url: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "NewRelease":
        return cls(
            artist=str(data.get("artist") or ""),
            title=str(data.get("title") or ""),
            release_type=str(data.get("release_type") or "Album"),
            release_date=str(data.get("release_date") or ""),
            mbid=str(data.get("mbid") or ""),
            url=str(data.get("url") or ""),
        )


def _normalize_artist(name: str) -> str:
    cleaned = _PUNCT_RE.sub(" ", str(name or ""))
    return _SPACE_RE.sub(" ", cleaned).strip().casefold()


def normalize_release_title(title: str) -> str:
    """Strip edition tags, punctuation, and extra spaces for fuzzy matching."""
    raw = str(title or "").strip()
    without_tags = _EDITION_TAG_RE.sub(" ", raw)
    cleaned = _SPACE_RE.sub(" ", _PUNCT_RE.sub(" ", without_tags)).strip().casefold()
    if cleaned:
        return cleaned
    fallback = _SPACE_RE.sub(" ", _PUNCT_RE.sub(" ", raw)).strip().casefold()
    return fallback or _SPACE_RE.sub(" ", raw).strip().casefold()


def parse_release_date(raw: str) -> date | None:
    """Parse MusicBrainz partial dates (`YYYY-MM-DD`, `YYYY-MM`, `YYYY`)."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if match := _DATE_FULL_RE.match(text):
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if match := _DATE_MONTH_RE.match(text):
            return date(int(match.group(1)), int(match.group(2)), 1)
        if match := _DATE_YEAR_RE.match(text):
            return date(int(match.group(1)), 1, 1)
    except ValueError:
        return None
    return None


def is_excluded_release_group(rg: Mapping[str, Any]) -> bool:
    """Return True if a MusicBrainz release group should be ignored."""
    primary = str(rg.get("primary-type") or "").strip().casefold()
    if primary not in _ALLOWED_PRIMARY_TYPES:
        return True
    secondary_raw = rg.get("secondary-types") or ()
    if isinstance(secondary_raw, (list, tuple)):
        if any(str(item or "").strip() for item in secondary_raw):
            return True
    elif str(secondary_raw).strip():
        return True
    title = str(rg.get("title") or "")
    return bool(_EXCLUDED_TITLE_RE.search(title))


def _release_sort_key(release: NewRelease) -> tuple[int, str, str]:
    parsed = parse_release_date(release.release_date)
    ordinal = parsed.toordinal() if parsed is not None else 0
    return (-ordinal, release.artist.casefold(), release.title.casefold())


def _canonical_release_type(raw: str) -> str:
    return "EP" if str(raw or "").strip().casefold() == "ep" else "Album"


def filter_new_releases(
    artist_name: str,
    release_groups: Sequence[Mapping[str, Any]],
    existing_albums: Sequence[Album],
    *,
    today: date | None = None,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> list[NewRelease]:
    """Keep recent studio Albums/EPs not already present in `existing_albums`."""
    ref_today = today or date.today()
    cutoff = ref_today - timedelta(days=lookback_days)
    norm_artist = _normalize_artist(artist_name)

    existing_keys = {
        (_normalize_artist(alb.artist), normalize_release_title(alb.name))
        for alb in existing_albums
    }
    seen_keys: set[tuple[str, str]] = set()
    kept: list[NewRelease] = []

    for rg in release_groups:
        if is_excluded_release_group(rg):
            continue
        raw_date = str(rg.get("first-release-date") or "").strip()
        parsed_date = parse_release_date(raw_date)
        if parsed_date is None or parsed_date < cutoff or parsed_date > ref_today:
            continue
        title = str(rg.get("title") or "").strip()
        if not title:
            continue
        norm_title = normalize_release_title(title)
        key = (norm_artist, norm_title)
        if key in existing_keys or key in seen_keys:
            continue
        seen_keys.add(key)
        mbid = str(rg.get("id") or "").strip()
        url = f"https://musicbrainz.org/release-group/{mbid}" if mbid else ""
        kept.append(
            NewRelease(
                artist=artist_name,
                title=title,
                release_type=_canonical_release_type(str(rg.get("primary-type") or "")),
                release_date=raw_date,
                mbid=mbid,
                url=url,
            )
        )

    kept.sort(key=_release_sort_key)
    return kept


class NewReleasesCache:
    """Atomic JSON cache storing discovered releases and resolved artist MBIDs."""

    def __init__(
        self,
        path: Path | None = None,
        ttl_seconds: float = DEFAULT_CACHE_TTL_S,
    ) -> None:
        self.path = Path(path) if path is not None else DEFAULT_RELEASES_CACHE
        self.ttl_seconds = float(ttl_seconds)

    def _read_raw(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            _LOG.warning("[new_releases] cache corrupto o ilegible (%s): %s", self.path, exc)
            return None
        if not isinstance(payload, dict):
            return None
        return payload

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

    def load_fresh(self, now: float | None = None) -> list[NewRelease] | None:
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
        releases: Sequence[NewRelease],
        artist_mbids: Mapping[str, str],
        now: float | None = None,
    ) -> None:
        with self._file_lock():
            existing = self._read_raw() or {}
            merged_mbids: dict[str, str] = {}
            if isinstance(existing.get("artist_mbids"), dict):
                merged_mbids.update(
                    {str(k): str(v) for k, v in existing["artist_mbids"].items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
                )
            merged_mbids.update(
                {str(k): v for k, v in artist_mbids.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
            )
            payload = {
                "fetched_at": time.time() if now is None else float(now),
                "artist_mbids": merged_mbids,
                "releases": [rel.to_dict() for rel in releases],
            }
            self._write_atomic(payload)

    def save_mbids_checkpoint(self, artist_mbids: Mapping[str, str]) -> None:
        """Persist resolved artist MBIDs without marking releases cache as fresh."""
        if not artist_mbids:
            return
        with self._file_lock():
            existing = self._read_raw() or {}
            merged_mbids: dict[str, str] = {}
            if isinstance(existing.get("artist_mbids"), dict):
                merged_mbids.update(
                    {str(k): str(v) for k, v in existing["artist_mbids"].items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
                )
            merged_mbids.update(
                {str(k): v for k, v in artist_mbids.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
            )
            payload: dict[str, Any] = {
                "artist_mbids": merged_mbids,
                "releases": existing.get("releases") if isinstance(existing.get("releases"), list) else [],
            }
            if "fetched_at" in existing:
                payload["fetched_at"] = existing["fetched_at"]
            self._write_atomic(payload)


class MusicBrainzClient:
    """Rate-limited async MusicBrainz WS/2 client."""

    def __init__(
        self,
        *,
        base_url: str = MUSICBRAINZ_BASE_URL,
        user_agent: str = MUSICBRAINZ_USER_AGENT,
        min_interval: float = DEFAULT_MIN_INTERVAL_S,
        timeout: float = DEFAULT_TIMEOUT_S,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.min_interval = max(0.0, float(min_interval))
        self.user_agent = user_agent
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_request_at: float | None = None
        self._owns_client = client is None
        headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=timeout,
            transport=transport,
        )

    async def __aenter__(self) -> "MusicBrainzClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @staticmethod
    def _parse_retry_after(header_val: str, attempt: int) -> float:
        default_wait = 1.5 * (attempt + 1)
        cleaned = (header_val or "").strip()
        if not cleaned:
            return default_wait
        try:
            parsed = float(cleaned)
        except ValueError:
            return default_wait
        if not math.isfinite(parsed):
            return default_wait
        return min(5.0, max(0.5, parsed))

    async def _get_json(self, path: str, params: Mapping[str, Any]) -> dict[str, Any]:
        for attempt in range(3):
            async with self._lock:
                if self._last_request_at is not None and self.min_interval > 0:
                    elapsed = self._clock() - self._last_request_at
                    remaining = self.min_interval - elapsed
                    if remaining > 0:
                        await self._sleep(remaining)
                try:
                    response = await self._client.get(
                        path,
                        params=params,
                        headers={"User-Agent": self.user_agent, "Accept": "application/json"},
                    )
                finally:
                    self._last_request_at = self._clock()
                if response.status_code in (429, 503) and attempt < 2:
                    wait_s = self._parse_retry_after(response.headers.get("Retry-After", ""), attempt)
                    await self._sleep(wait_s)
                    self._last_request_at = self._clock()
                    continue
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else {}
        return {}

    async def resolve_artist_mbid(self, artist_name: str) -> str | None:
        cleaned = str(artist_name or "").strip()
        if not cleaned:
            return None
        escaped = cleaned.replace('"', '\\"')
        data = await self._get_json(
            "/artist",
            {"query": f'artist:"{escaped}"', "fmt": "json", "limit": 5},
        )
        candidates = data.get("artists")
        if not isinstance(candidates, list) or not candidates:
            return None
        target = _normalize_artist(cleaned)
        for item in candidates:
            if not isinstance(item, Mapping):
                continue
            cand_name = _normalize_artist(str(item.get("name") or ""))
            if cand_name == target and item.get("id"):
                return str(item["id"]).strip()
        top = candidates[0]
        if isinstance(top, Mapping) and top.get("id"):
            try:
                score = int(top.get("score") or 0)
            except (TypeError, ValueError):
                score = 0
            if score >= 90:
                return str(top["id"]).strip()
        return None

    async def fetch_artist_release_groups(self, mbid: str) -> list[dict[str, Any]]:
        cleaned = str(mbid or "").strip()
        if not cleaned:
            return []
        data = await self._get_json(
            "/release-group",
            {"artist": cleaned, "type": "album|ep", "fmt": "json", "limit": 100},
        )
        groups = data.get("release-groups")
        if not isinstance(groups, list):
            return []
        return [dict(item) for item in groups if isinstance(item, Mapping)]


def _select_library_artists(artists: Sequence[str], max_artists: int) -> list[str]:
    selected: list[str] = []
    seen: set[str] = set()
    for raw in artists:
        name = str(raw or "").strip()
        norm = _normalize_artist(name)
        if not norm or norm in _SKIP_ARTIST_NAMES or norm in seen:
            continue
        seen.add(norm)
        selected.append(name)
        if len(selected) >= max_artists:
            break
    return selected


def _dedupe_and_sort(releases: Sequence[NewRelease]) -> list[NewRelease]:
    unique: list[NewRelease] = []
    seen: set[tuple[str, str]] = set()
    for rel in releases:
        key = (_normalize_artist(rel.artist), normalize_release_title(rel.title))
        if key in seen:
            continue
        seen.add(key)
        unique.append(rel)
    unique.sort(key=_release_sort_key)
    return unique


async def fetch_new_releases_for_library(
    artists: Sequence[str],
    existing_albums: Sequence[Album],
    *,
    cache: NewReleasesCache | None = None,
    mb_client: MusicBrainzClient | None = None,
    max_artists: int = 25,
    force_refresh: bool = False,
    today: date | None = None,
) -> list[NewRelease]:
    """Fetch, filter, cache, and return new releases for up to `max_artists`."""
    store = cache or NewReleasesCache()
    if not force_refresh:
        cached = store.load_fresh()
        if cached is not None:
            return cached

    mbids = store.load_mbids()
    targets = _select_library_artists(artists, max(0, max_artists))
    collected: list[NewRelease] = []
    succeeded = 0
    failed = 0
    new_mbids: dict[str, str] = {}
    owns_client = mb_client is None
    client = mb_client or MusicBrainzClient()
    try:
        for artist_name in targets:
            norm = _normalize_artist(artist_name)
            try:
                mbid = mbids.get(norm)
                if not mbid:
                    mbid = await client.resolve_artist_mbid(artist_name)
                    if not mbid:
                        succeeded += 1
                        continue
                    mbids[norm] = mbid
                    new_mbids[norm] = mbid
                    if len(new_mbids) >= 5:
                        store.save_mbids_checkpoint(new_mbids)
                        new_mbids.clear()
                groups = await client.fetch_artist_release_groups(mbid)
                collected.extend(
                    filter_new_releases(artist_name, groups, existing_albums, today=today)
                )
                succeeded += 1
            except (httpx.HTTPError, ValueError, OSError) as exc:
                failed += 1
                _LOG.debug("[new_releases] error consultando '%s': %s", artist_name, exc)
    finally:
        if new_mbids:
            store.save_mbids_checkpoint(new_mbids)
        if owns_client:
            await client.aclose()

    result = _dedupe_and_sort(collected)
    if succeeded > 0 and (failed == 0 or succeeded > failed):
        store.save(result, mbids)
    return result


def build_home_new_releases_options(
    releases: Sequence[NewRelease],
    width: int,
    *,
    loading: bool = False,
) -> list[Option]:
    """Render the Home section listing newly released Albums/EPs."""
    if not releases and not loading:
        return []
    opts: list[Option] = [
        Option(Text(""), disabled=True),
        Option(Text("  🆕 NOVEDADES DE TUS ARTISTAS", style=f"bold {palette.peach}"), disabled=True),
    ]
    if loading and not releases:
        opts.append(
            Option(
                Text("     Buscando novedades en MusicBrainz...", style=palette.faint),
                disabled=True,
            )
        )
        opts.append(Option(Text(""), disabled=True))
        return opts

    for idx, rel in enumerate(releases):
        row = Text(no_wrap=True, overflow="ellipsis")
        row.append(f"  💿 {rel.title}", style=palette.text)
        if rel.artist:
            row.append(f" — {rel.artist}", style=palette.dim)
        if rel.release_date:
            row.append(f" ({rel.release_date})", style=palette.faint)
        if rel.release_type:
            row.append(f" [{rel.release_type}]", style=palette.lav)
        opts.append(Option(row, id=f"newrel:{idx}"))
    opts.append(Option(Text(""), disabled=True))
    return opts
