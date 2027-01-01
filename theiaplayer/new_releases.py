"""New releases discovery from MusicBrainz for library artists."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, timedelta
import logging
import math
import re
import time
from typing import Any

import httpx
from rich.text import Text
from textual.widgets.option_list import Option

from ricekit import palette
from theiaplayer.models import Album
from theiaplayer.text_wrap import wrap_styled_text

_LOG = logging.getLogger(__name__)

MUSICBRAINZ_BASE_URL = "https://musicbrainz.org/ws/2"
MUSICBRAINZ_USER_AGENT = "theia-player/2.9.0 (https://github.com/rodmera/theia-player)"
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


from theiaplayer.new_releases_cache import DEFAULT_CACHE_TTL_S, DEFAULT_RELEASES_CACHE, NewReleasesCache  # noqa: E402, F401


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
    max_artists: int = 15,
    max_duration_s: float | None = 45.0,
    on_progress: Callable[[int, int, str, list[NewRelease]], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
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
    total_targets = len(targets)
    collected: list[NewRelease] = []
    succeeded = 0
    failed = 0
    timed_out = False
    started_at = clock()
    new_mbids: dict[str, str] = {}
    owns_client = mb_client is None
    client = mb_client or MusicBrainzClient()
    try:
        for idx, artist_name in enumerate(targets, 1):
            if idx > 1 and max_duration_s is not None and max_duration_s > 0:
                if (clock() - started_at) >= max_duration_s:
                    timed_out = True
                    _LOG.debug("[new_releases] corte por tope %.1fs tras %d/%d artistas", max_duration_s, idx - 1, total_targets)
                    break
            if on_progress is not None:
                try:
                    on_progress(idx, total_targets, artist_name, _dedupe_and_sort(collected))
                except (RuntimeError, ValueError, TypeError) as cb_exc:
                    _LOG.debug("[new_releases] error en on_progress: %s", cb_exc)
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
                new_items = filter_new_releases(artist_name, groups, existing_albums, today=today)
                if new_items:
                    collected.extend(new_items)
                    if on_progress is not None:
                        try:
                            on_progress(idx, total_targets, artist_name, _dedupe_and_sort(collected))
                        except (RuntimeError, ValueError, TypeError) as cb_exc:
                            _LOG.debug("[new_releases] error en on_progress: %s", cb_exc)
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
    if not timed_out and succeeded > 0 and (failed == 0 or succeeded > failed):
        store.save(result, mbids)
    return result


HOME_NEW_RELEASES_LIMIT = 5


def build_home_new_releases_options(
    releases: Sequence[NewRelease],
    width: int,
    *,
    loading: bool = False,
    limit: int = HOME_NEW_RELEASES_LIMIT,
) -> list[Option]:
    """Render the compact Home section listing newly released Albums/EPs."""
    if not releases and not loading:
        return []
    if loading and not releases:
        header = wrap_styled_text(
            ("  🆕 ", f"bold {palette.peach}"),
            [("NOVEDADES DE TUS ARTISTAS", f"bold {palette.peach}")],
            width,
            indent="     ",
        )
        loading_row = wrap_styled_text(
            ("     ", palette.faint),
            [("Buscando novedades en MusicBrainz...", palette.faint)],
            width,
            indent="     ",
        )
        return [
            Option(header, disabled=True),
            Option(loading_row, disabled=True),
        ]

    shown = list(releases[:limit]) if limit and limit > 0 else list(releases)
    header_segments: list[tuple[str, str]] = [
        ("NOVEDADES DE TUS ARTISTAS", f"bold {palette.peach}"),
    ]
    if len(releases) > len(shown):
        header_segments.append((f"  ({len(shown)}/{len(releases)} · U más)", palette.dim))
    header = wrap_styled_text(
        ("  🆕 ", f"bold {palette.peach}"),
        header_segments,
        width,
        indent="     ",
    )
    opts: list[Option] = [Option(header, disabled=True)]

    for idx, rel in enumerate(shown):
        segments: list[tuple[str, str]] = [(rel.title, palette.text)]
        if rel.artist:
            segments.append((f" — {rel.artist}", palette.dim))
        if rel.release_date:
            segments.append((f" ({rel.release_date})", palette.faint))
        if rel.release_type:
            segments.append((f" [{rel.release_type}]", palette.lav))
        row = wrap_styled_text(("  💿 ", palette.text), segments, width, indent="     ")
        opts.append(Option(row, id=f"newrel:{idx}"))
    return opts
