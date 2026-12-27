"""Credits index, library collaborator matching, and daily Home picks."""

from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from .models import Album, Song

_CREDIT_ROLES = ("producer", "composers", "key_musicians")
_GENERIC_CREDITS = frozenset({
    "",
    "varios",
    "varios artistas",
    "various",
    "various artists",
    "unknown",
    "desconocido",
    "n/a",
    "na",
    "none",
    "ninguno",
    "sin datos",
    "tbd",
})
_CREDIT_SPLIT_RE = re.compile(r"\s*(?:,|/|;|&|\by\b|\band\b)\s*", re.IGNORECASE)
_PAREN_RE = re.compile(r"\([^()]*\)")
_WS_RE = re.compile(r"\s+")
_GENRE_SPLIT_RE = re.compile(r"\s*(?:/|,|;)\s*")


def _normalize_text(text: str | None) -> str:
    """Normalize text for case- and diacritic-insensitive matching."""
    if not text or not isinstance(text, str):
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WS_RE.sub(" ", stripped).strip().casefold()


def _attr(obj: Any, key: str, default: Any = "") -> Any:
    """Read a field safely from either a mapping or an object."""
    if isinstance(obj, Mapping):
        val = obj.get(key, default)
    else:
        val = getattr(obj, key, default)
    return default if val is None else val


def _split_genres(raw: Any) -> list[str]:
    if not raw or not isinstance(raw, str):
        return []
    return [g.strip() for g in _GENRE_SPLIT_RE.split(raw) if g.strip()]


def _credit_text(raw: Any) -> str:
    if isinstance(raw, list):
        return ", ".join(str(x) for x in raw if x is not None)
    return raw if isinstance(raw, str) else ""


def _spotlight_has_review(data: Any) -> bool:
    """Return True if a spotlight payload includes review text."""
    if not isinstance(data, Mapping):
        return False
    trivia = str(data.get("trivia") or "").strip()
    notes = str(data.get("booklet_notes") or "").strip()
    return bool(trivia or notes)


def parse_credit_names(raw: str | None) -> list[str]:
    """Split a credit string into cleaned individual names.

    Strips parenthetical descriptions before splitting so commas inside
    instrument notes like ``"Ringo Starr (batería, coros)"`` stay intact.
    """
    if not raw or not isinstance(raw, str):
        return []

    cleaned = raw
    while _PAREN_RE.search(cleaned):
        cleaned = _PAREN_RE.sub(" ", cleaned)

    seen: set[str] = set()
    names: list[str] = []
    for part in _CREDIT_SPLIT_RE.split(cleaned):
        candidate = _WS_RE.sub(" ", part).strip(" .:-–—\"'()[]")
        if len(candidate) < 3:
            continue
        key = _normalize_text(candidate)
        if key in _GENERIC_CREDITS or key in seen:
            continue
        seen.add(key)
        names.append(candidate)
    return names


def build_credits_index(
    cache_dir: Path,
    albums_by_id: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Index producer, composers, and key_musicians from ``spotlight-*.json``."""
    cache_path = Path(cache_dir)
    if not cache_path.is_dir():
        return {}

    lookup = albums_by_id or {}
    index: dict[str, dict[str, Any]] = {}
    role_sets: dict[str, set[str]] = defaultdict(set)
    seen_albums: dict[str, set[str]] = defaultdict(set)

    for json_file in sorted(cache_path.glob("spotlight-*.json")):
        try:
            data = json.loads(json_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue

        album_id = json_file.stem.removeprefix("spotlight-")
        ref = lookup.get(album_id)
        raw_year = data.get("year")
        meta = {
            "album_id": album_id,
            "album": str(data.get("album") or _attr(ref, "name", "") or ""),
            "artist": str(data.get("artist") or _attr(ref, "artist", "") or ""),
            "year": raw_year if raw_year not in (None, "") else _attr(ref, "year", None),
        }

        for role in _CREDIT_ROLES:
            for name in parse_credit_names(_credit_text(data.get(role))):
                canonical = _normalize_text(name)
                if not canonical:
                    continue
                index.setdefault(canonical, {"name": name, "roles": [], "albums": []})
                role_sets[canonical].add(role)
                if album_id not in seen_albums[canonical]:
                    seen_albums[canonical].add(album_id)
                    index[canonical]["albums"].append(meta)

    for canonical, entry in index.items():
        entry["roles"] = sorted(role_sets[canonical])
    return index


def find_library_collaborators(
    spotlight_data: dict,
    artists: Sequence[Any],
    *,
    exclude_artist: str = "",
    limit: int = 9,
) -> list[dict[str, str]]:
    """Cross-reference spotlight credits against library artists."""
    if not isinstance(spotlight_data, Mapping) or not artists or limit <= 0:
        return []

    artist_lookup: dict[str, Any] = {}
    for artist in artists:
        key = _normalize_text(str(_attr(artist, "name", "")))
        if key:
            artist_lookup.setdefault(key, artist)

    excluded = _normalize_text(exclude_artist)
    seen_ids: set[str] = set()
    matches: list[dict[str, str]] = []

    for role in _CREDIT_ROLES:
        for name in parse_credit_names(_credit_text(spotlight_data.get(role))):
            key = _normalize_text(name)
            if not key or (excluded and key == excluded):
                continue
            matched = artist_lookup.get(key)
            if matched is None:
                continue
            artist_id = str(_attr(matched, "id", ""))
            if artist_id in seen_ids:
                continue
            seen_ids.add(artist_id)
            matches.append({
                "name": str(_attr(matched, "name", name)),
                "artist_id": artist_id,
                "role": role,
            })
            if len(matches) >= limit:
                return matches
    return matches


def select_daily_albums(
    albums: Sequence[Album],
    songs: Sequence[Song],
    spotlight_lookup: Callable[[str], dict | None] | Mapping[str, dict],
    *,
    today_seed: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Deterministically select 3–5 reviewed albums for Home across categories."""
    if not albums or limit <= 0:
        return []

    seed_str = today_seed or date.today().isoformat()
    rng = random.Random(hashlib.sha256(seed_str.encode("utf-8")).hexdigest())

    def _lookup(album_id: str) -> dict | None:
        try:
            res = spotlight_lookup(album_id) if callable(spotlight_lookup) else spotlight_lookup.get(album_id)
        except Exception:
            return None
        return res if isinstance(res, dict) else None

    reviewed = [
        (album, spot)
        for album in albums
        if (spot := _lookup(album.id)) is not None and _spotlight_has_review(spot)
    ]
    if not reviewed:
        return []

    plays_by_album: dict[str, int] = defaultdict(int)
    genres_by_album: dict[str, set[str]] = defaultdict(set)
    genre_plays: dict[str, int] = defaultdict(int)
    artist_plays: dict[str, int] = defaultdict(int)
    last_played_by_album: dict[str, str] = {}

    for song in songs:
        plays = max(0, int(song.play_count or 0))
        if song.album_id:
            plays_by_album[song.album_id] += plays
            genres_by_album[song.album_id].update(_normalize_text(g) for g in _split_genres(song.genre))
            lp = str(_attr(song, "last_played", "") or _attr(song, "played", "") or "")
            if lp and lp > last_played_by_album.get(song.album_id, ""):
                last_played_by_album[song.album_id] = lp
        for g in _split_genres(song.genre):
            if norm_g := _normalize_text(g):
                genre_plays[norm_g] += plays
        if norm_a := _normalize_text(song.artist):
            artist_plays[norm_a] += plays

    for album, spot in reviewed:
        genres_by_album[album.id].update(_normalize_text(g) for g in _split_genres(spot.get("genre")))

    top_genres = {
        g for g, p in sorted(genre_plays.items(), key=lambda kv: (-kv[1], kv[0]))[:5] if p > 0
    }
    top_artists = {
        a for a, p in sorted(artist_plays.items(), key=lambda kv: (-kv[1], kv[0]))[:5] if p > 0
    }

    by_recent = sorted(
        reviewed,
        key=lambda item: (str(_attr(item[0], "created", "")), int(item[0].year or 0), item[0].id),
        reverse=True,
    )
    by_forgotten = sorted(
        reviewed,
        key=lambda item: (
            plays_by_album[item[0].id],
            last_played_by_album.get(item[0].id, ""),
            int(item[0].year or 0),
            item[0].id,
        ),
    )
    similar_pool = [
        item for item in reviewed
        if (genres_by_album[item[0].id] & top_genres) or (_normalize_text(item[0].artist) in top_artists)
    ]

    used_ids: set[str] = set()
    selected: list[dict[str, Any]] = []

    def _add(
        pool: list[tuple[Album, dict]],
        category: str,
        reason: str | Callable[[Album], str],
    ) -> bool:
        avail = [item for item in pool if item[0].id not in used_ids]
        if not avail or len(selected) >= limit:
            return False
        album, spot = rng.choice(avail)
        used_ids.add(album.id)
        selected.append({
            "album": album,
            "category": category,
            "reason": reason(album) if callable(reason) else reason,
            "trivia": str(spot.get("trivia") or spot.get("booklet_notes") or "").strip(),
        })
        return True

    _add(
        by_recent[:5],
        "reciente",
        lambda a: f"Incorporación o lanzamiento reciente{f' ({a.year})' if a.year else ''}",
    )
    _add(
        by_forgotten[:5],
        "olvidado",
        lambda a: "Sin reproducir todavía" if plays_by_album[a.id] == 0 else f"Pocas reproducciones ({plays_by_album[a.id]})",
    )
    _add(
        similar_pool,
        "similar",
        lambda a: (
            f"Género afín ({sorted(genres_by_album[a.id] & top_genres)[0]})"
            if (genres_by_album[a.id] & top_genres)
            else f"Artista frecuente ({a.artist})"
        ),
    )

    while len(selected) < limit:
        progressed = any([
            _add(by_recent, "reciente", "Selección reciente con reseña"),
            _add(by_forgotten, "olvidado", "Joya poco escuchada para redescubrir"),
            _add(similar_pool, "similar", "Afín a tus gustos habituales"),
            _add(reviewed, "reciente", "Álbum destacado con reseña"),
        ])
        if not progressed:
            break
    return selected
