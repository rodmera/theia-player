"""Comprehensive tests for theiaplayer.library_features & credits_features."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from theiaplayer import credits_features, library_features
from theiaplayer.library_features import (
    DEFAULT_TAGS_FILE,
    AlbumTagsStore,
    FocusCriteria,
    apply_focus_filters,
    build_credits_index,
    build_signal_path_info,
    categorize_artist_discography,
    compute_listening_stats,
    extract_focus_facets,
    fetch_wikipedia_es_bio,
    find_library_collaborators,
    parse_credit_names,
    select_daily_albums,
)
from theiaplayer.models import Album, Artist, Song


def _album(aid: str, name: str = "Alb", artist: str = "Art", year: int | None = 1985, **kw) -> Album:
    return Album(id=aid, name=name, artist=artist, year=year, **kw)


def _song(sid: str, aid: str, artist: str = "Art", genre: str = "Rock", plays: int = 0, **kw) -> Song:
    return Song(id=sid, title=f"T-{sid}", artist=artist, album_id=aid, genre=genre, play_count=plays, **kw)


# ── 0. Re-exports & defaults ──────────────────────────────────────────────────


def test_reexports_match_credits_features():
    assert build_credits_index is credits_features.build_credits_index
    assert find_library_collaborators is credits_features.find_library_collaborators
    assert parse_credit_names is credits_features.parse_credit_names
    assert select_daily_albums is credits_features.select_daily_albums
    assert DEFAULT_TAGS_FILE == Path.home() / ".local/share/theia-player/album_tags.json"


# ── 1. AlbumTagsStore ─────────────────────────────────────────────────────────


def test_album_tags_crud_normalize_and_dedupe(tmp_path: Path):
    store = AlbumTagsStore(tmp_path / "tags.json")
    assert store.get_tags("a1") == []

    saved = store.set_tags("a1", ["  Post-Punk ", "post-punk", "Synth", "", "  "])
    assert saved == ["Post-Punk", "Synth"]
    assert store.add_tag("a1", "SYNTH") == ["Post-Punk", "Synth"]
    assert store.add_tag("a1", "Favorito") == ["Post-Punk", "Synth", "Favorito"]
    assert store.remove_tag("a1", "synth") == ["Post-Punk", "Favorito"]

    store.set_tags("a2", ["favorito", "Ambient"])
    assert store.all_tags() == ["Ambient", "Favorito", "Post-Punk"]
    assert store.albums_with_tag("FAVORITO") == {"a1", "a2"}
    assert store.albums_with_tag("  ") == set()

    # Persisted reload & removal cleans empty album key
    reloaded = AlbumTagsStore(tmp_path / "tags.json")
    assert reloaded.get_tags("a1") == ["Post-Punk", "Favorito"]
    assert reloaded.set_tags("a1", []) == []
    raw = json.loads((tmp_path / "tags.json").read_text(encoding="utf-8"))
    assert "a1" not in raw and "a2" in raw


def test_album_tags_atomic_write(tmp_path: Path):
    target = tmp_path / "nested" / "album_tags.json"
    store = AlbumTagsStore(target)
    calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy_replace(src, dst):
        calls.append((str(src), str(dst)))
        return real_replace(src, dst)

    with patch("theiaplayer.library_features.os.replace", side_effect=spy_replace):
        store.set_tags("alb-1", ["Clásico"])

    assert len(calls) == 1
    assert Path(calls[0][1]) == target
    assert Path(calls[0][0]).parent == target.parent
    assert not list(target.parent.glob("*.tmp"))
    assert json.loads(target.read_text(encoding="utf-8")) == {"alb-1": ["Clásico"]}


@pytest.mark.parametrize("payload", ["{corrupt json", "[1, 2, 3]", '"string"', "42"])
def test_album_tags_corrupt_or_non_dict_degrades_cleanly(tmp_path: Path, payload: str):
    path = tmp_path / "album_tags.json"
    path.write_text(payload, encoding="utf-8")
    store = AlbumTagsStore(path)
    assert store.all_tags() == []
    assert store.get_tags("any") == []
    with pytest.raises(RuntimeError):
        store.set_tags("a1", ["OK"])
    assert path.read_text(encoding="utf-8") == payload


def test_album_tags_ignores_bad_entries_in_dict(tmp_path: Path):
    path = tmp_path / "album_tags.json"
    path.write_text(json.dumps({"good": ["Jazz", 123, "jazz"], "bad": "not-list", "": ["x"]}), encoding="utf-8")
    store = AlbumTagsStore(path)
    assert store.get_tags("good") == ["Jazz"]
    assert store.get_tags("bad") == []
    assert store.all_tags() == ["Jazz"]


def test_album_tags_save_error_rolls_back_and_cleans_tmp(tmp_path: Path):
    target = tmp_path / "album_tags.json"
    store = AlbumTagsStore(target)
    store.set_tags("a1", ["Original"])

    with patch("theiaplayer.library_features.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            store.set_tags("a1", ["Updated"])

    assert store.get_tags("a1") == ["Original"]
    assert not list(tmp_path.glob("*.tmp"))
    assert json.loads(target.read_text(encoding="utf-8")) == {"a1": ["Original"]}


def test_album_tags_two_instances_preserve_concurrent_updates(tmp_path: Path):
    target = tmp_path / "album_tags.json"
    store_a = AlbumTagsStore(target)
    store_b = AlbumTagsStore(target)

    store_a.set_tags("a1", ["Jazz"])
    store_b.set_tags("a2", ["Ambient"])
    store_a.add_tag("a1", "Nocturno")
    store_b.remove_tag("a2", "no-existe")

    disk = json.loads(target.read_text(encoding="utf-8"))
    assert disk == {"a1": ["Jazz", "Nocturno"], "a2": ["Ambient"]}
    assert AlbumTagsStore(target).get_tags("a1") == ["Jazz", "Nocturno"]
    assert AlbumTagsStore(target).get_tags("a2") == ["Ambient"]


# ── 2. Focus filters (no Hi-Res) ──────────────────────────────────────────────


def test_focus_criteria_roundtrip_and_no_hires_field():
    empty = FocusCriteria()
    assert not empty.is_active()
    assert "hi_res" not in empty.to_dict()
    assert "hires" not in empty.to_dict()

    c = FocusCriteria(decade="1980s", genre="Rock", starred_only=True, min_plays=3, tag="clásico")
    assert c.is_active()
    assert FocusCriteria.from_dict(c.to_dict()) == c
    assert FocusCriteria.from_dict(None) == FocusCriteria()
    assert FocusCriteria.from_dict({"min_plays": "oops"}).min_plays == 0


def test_apply_focus_filters_combines_and_and_facets(tmp_path: Path):
    store = AlbumTagsStore(tmp_path / "tags.json")
    store.set_tags("a1", ["Nocturno"])
    store.set_tags("a3", ["Nocturno"])

    albums = [
        _album("a1", "Neon", "A", year=1983, starred=True),
        _album("a2", "Dawn", "B", year=1987, starred=False),
        _album("a3", "Silence", "C", year=1994, starred=True),
        _album("a4", "Old", "D", year=1981, starred=False),
    ]
    songs_by_album = {
        "a1": [_song("s1", "a1", genre="New Wave / Synth-Pop", plays=5)],
        "a2": [_song("s2", "a2", genre="Synth-Pop", plays=2, starred=True)],
        "a3": [_song("s3", "a3", genre="Ambient", plays=0)],
        "a4": [_song("s4", "a4", genre="Jazz", plays=0)],
    }

    assert len(apply_focus_filters(albums, songs_by_album, FocusCriteria(), store)) == 4
    crit = FocusCriteria(decade="1980s", genre="synth-pop", starred_only=True, min_plays=4, tag="nocturno")
    assert [a.id for a in apply_focus_filters(albums, songs_by_album, crit, store)] == ["a1"]

    # Tag without store matches nothing
    assert apply_focus_filters(albums, songs_by_album, FocusCriteria(tag="nocturno"), None) == []

    # Unplayed only
    unplayed = apply_focus_filters(albums, songs_by_album, FocusCriteria(unplayed_only=True), store)
    assert {a.id for a in unplayed} == {"a3", "a4"}

    facets = extract_focus_facets(albums, store, songs_by_album=songs_by_album)
    assert facets["decades"] == ["1980s", "1990s"]
    assert facets["tags"] == ["Nocturno"]
    assert "Synth-Pop" in facets["genres"]


# ── 3. Credits index & collaborators ──────────────────────────────────────────


def test_parse_credit_names_strips_parens_and_generics():
    raw = "Ringo Starr (batería, coros), John Lennon / Paul McCartney; George Martin & Brian Eno y Varios, N/A, Jo"
    assert parse_credit_names(raw) == [
        "Ringo Starr", "John Lennon", "Paul McCartney", "George Martin", "Brian Eno",
    ]
    assert parse_credit_names(None) == []
    assert parse_credit_names("unknown; varios artistas") == []
    assert parse_credit_names("Brian Eno and Daniel Lanois") == ["Brian Eno", "Daniel Lanois"]


def test_build_credits_index_tolerates_corrupt_json(tmp_path: Path):
    (tmp_path / "spotlight-a1.json").write_text(json.dumps({
        "album": "Sgt Pepper",
        "artist": "The Beatles",
        "year": "1967",
        "producer": "George Martin",
        "composers": "John Lennon / Paul McCartney",
        "key_musicians": "Paul McCartney (bajo, voz), Tomás Pérez (percusión)",
    }), encoding="utf-8")
    (tmp_path / "spotlight-a2.json").write_text(json.dumps({
        "album": "Abbey Road",
        "producer": "George Martin",
        "composers": "Tomas Perez",
    }), encoding="utf-8")
    (tmp_path / "spotlight-bad.json").write_text("{not valid", encoding="utf-8")
    (tmp_path / "spotlight-list.json").write_text("[]", encoding="utf-8")

    idx = build_credits_index(tmp_path)
    assert idx["george martin"]["roles"] == ["producer"]
    assert {a["album_id"] for a in idx["george martin"]["albums"]} == {"a1", "a2"}
    assert idx["paul mccartney"]["roles"] == ["composers", "key_musicians"]
    assert len(idx["paul mccartney"]["albums"]) == 1  # deduped per album
    assert idx["tomas perez"]["roles"] == ["composers", "key_musicians"]


def test_find_library_collaborators_diacritics_and_exclude():
    artists = [
        Artist(id="1", name="Gustavo Cerati"),
        Artist(id="2", name="Tomás Méndez"),
        Artist(id="3", name="Fito Páez"),
        Artist(id="4", name="Charly García"),
    ]
    spot = {
        "producer": "Gustavo Cerati, Tomas Mendez",
        "composers": "Fito Paez / Charly Garcia",
        "key_musicians": "Desconocido, Fito Páez",
    }
    res = find_library_collaborators(spot, artists, exclude_artist="Gustavo Cerati", limit=2)
    assert res == [
        {"name": "Tomás Méndez", "artist_id": "2", "role": "producer"},
        {"name": "Fito Páez", "artist_id": "3", "role": "composers"},
    ]


# ── 4. Daily Home selection ───────────────────────────────────────────────────


def test_select_daily_albums_deterministic_and_categories():
    albums = [
        _album("a1", "New", "Fav", year=2025),
        _album("a2", "Forgot", "Old", year=1972),
        _album("a3", "Similar", "Other", year=2001),
        _album("a4", "NoReview", "Fav", year=2024),
        _album("a5", "Extra1", "Other", year=2010),
        _album("a6", "Extra2", "Other", year=2015),
    ]
    songs = [
        _song("s1", "a1", artist="Fav", genre="Rock", plays=10),
        _song("s2", "a2", artist="Old", genre="Folk", plays=0),
        _song("s3", "a3", artist="Other", genre="Rock", plays=4),
        _song("s5", "a5", artist="Other", genre="Jazz", plays=2),
    ]
    spots = {
        "a1": {"trivia": "Grabado en cinta.", "genre": "Rock"},
        "a2": {"booklet_notes": "Rescatado del archivo.", "genre": "Folk"},
        "a3": {"trivia": "Clásico del rock.", "genre": "Rock"},
        "a4": {"album": "NoReview"},  # no trivia/notes -> excluded
        "a5": {"trivia": "Sesión nocturna.", "genre": "Jazz"},
        "a6": {"trivia": "Mezcla analógica.", "genre": "Rock"},
    }

    run1 = select_daily_albums(albums, songs, spots, today_seed="2026-12-20", limit=5)
    run2 = select_daily_albums(albums, songs, lambda aid: spots.get(aid), today_seed="2026-12-20", limit=5)
    assert [x["album"].id for x in run1] == [x["album"].id for x in run2]
    assert len(run1) == 5
    assert "a4" not in {x["album"].id for x in run1}
    assert {"reciente", "olvidado", "similar"}.issubset({x["category"] for x in run1})
    assert all(x["trivia"] and x["reason"] for x in run1)

    # Empty reviews -> [] cleanly
    assert select_daily_albums(albums, songs, {}, today_seed="2026-12-20") == []


# ── 5. Artist page (discography & Wikipedia es) ───────────────────────────────


def test_categorize_artist_discography_sorted_desc():
    albums = [
        _album("1", "First LP", "Soda Stereo", year=1984),
        _album("2", "Later LP", "Soda Stereo", year=1995),
        _album("3", "Midnight EP", "Soda Stereo", year=1986),
        _album("4", "Greatest Hits", "Soda Stereo", year=2000),
        _album("5", "En Vivo", "Soda Stereo", year=1997, release_type="live"),
        _album("6", "Tributo", "Various Artists", year=2012),
    ]
    res = categorize_artist_discography(albums, "Soda Stereo")
    assert [a.id for a in res["albums"]] == ["2", "1"]
    assert [a.id for a in res["eps"]] == ["3"]
    assert [a.id for a in res["compilations"]] == ["4", "5"]
    assert [a.id for a in res["appearances"]] == ["6"]


def test_fetch_wikipedia_es_bio_mocked_and_errors():
    class _FakeResp:
        def __init__(self, status_code: int, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class _FakeClient:
        def __init__(self, resp=None, exc=None):
            self.resp = resp
            self.exc = exc
            self.calls: list[tuple[str, dict]] = []

        async def get(self, url, headers=None, timeout=None):
            self.calls.append((url, headers or {}))
            if self.exc:
                raise self.exc
            return self.resp

    ok_client = _FakeClient(_FakeResp(200, {"extract": "  Banda  de rock argentina. "}))
    bio = asyncio.run(fetch_wikipedia_es_bio("Soda Stereo", http_client=ok_client))
    assert bio == "Banda de rock argentina."
    assert "es.wikipedia.org/api/rest_v1/page/summary/Soda_Stereo" in ok_client.calls[0][0]
    assert "User-Agent" in ok_client.calls[0][1]

    disamb = _FakeClient(_FakeResp(200, {"type": "disambiguation", "extract": "Puede referirse a..."}))
    assert asyncio.run(fetch_wikipedia_es_bio("X", http_client=disamb)) == ""
    assert asyncio.run(fetch_wikipedia_es_bio("X", http_client=_FakeClient(_FakeResp(404, {})))) == ""
    assert asyncio.run(fetch_wikipedia_es_bio("X", http_client=_FakeClient(exc=RuntimeError("boom")))) == ""
    assert asyncio.run(fetch_wikipedia_es_bio("X", http_client=_FakeClient(exc=httpx.TimeoutException("timeout")))) == ""

    class _BadJsonResp(_FakeResp):
        def json(self):
            raise ValueError("invalid json")

    assert asyncio.run(fetch_wikipedia_es_bio("X", http_client=_FakeClient(_BadJsonResp(200, None)))) == ""
    assert asyncio.run(fetch_wikipedia_es_bio("   ", http_client=ok_client)) == ""


# ── 6. Listening stats ────────────────────────────────────────────────────────


def test_compute_listening_stats_totals_and_top10():
    albums = [_album(f"a{i}", f"Album {i}", f"Artist {i}", year=2000 + i) for i in range(12)]
    songs = [
        _song(f"s{i}", f"a{i}", artist=f"Artist {i}", genre=f"Genre {i}", plays=i * 2, starred=(i % 3 == 0))
        for i in range(12)
    ]
    stats = compute_listening_stats(songs, albums)
    assert stats["total_songs"] == 12
    assert stats["total_albums"] == 12
    assert stats["total_artists"] == 12
    assert stats["total_plays"] == sum(i * 2 for i in range(12))
    assert stats["starred_count"] == 4
    assert stats["unplayed_count"] == 1
    assert len(stats["top_artists"]) == 10
    assert stats["top_artists"][0]["name"] == "Artist 11"
    assert len(stats["top_albums"]) == 10
    assert stats["top_albums"][0]["album_id"] == "a11"
    assert len(stats["top_genres"]) == 10
    assert stats["top_genres"][0]["genre"] == "Genre 11"


# ── 7. Signal Path ────────────────────────────────────────────────────────────


def test_build_signal_path_info_pipewire_and_alsa():
    song = SimpleNamespace(suffix="flac", bit_rate=960, sampling_rate=96000, bit_depth=24)
    player = SimpleNamespace(get_current_audio_device=lambda: "pipewire/bluez_output.AA")

    pw_info = build_signal_path_info(
        song,
        player,
        {
            "replaygain": "album",
            "replaygain_preamp": 1.5,
            "replaygain_fallback": -6,
            "gapless": "yes",
            "audio_driver": "pipewire",
            "audio_exclusive": True,
        },
        album_rg_db="-4.2 dB",
    )
    assert pw_info["format"] == "FLAC"
    assert pw_info["sample_rate"] == 96000
    assert pw_info["bit_depth"] == 24
    assert pw_info["bitrate"] == 960
    assert pw_info["replaygain_applied"] == "-4.2 dB"
    assert pw_info["audio_driver"] == "pipewire"
    assert pw_info["audio_device"] == "pipewire/bluez_output.AA"
    assert pw_info["audio_exclusive"] is False
    assert pw_info["audio_exclusive_requested"] is True
    assert "pipewire" in pw_info["audio_exclusive_note"].lower()

    alsa_info = build_signal_path_info(
        song,
        None,
        {"replaygain": "no", "audio_driver": "alsa", "audio_exclusive": True},
    )
    assert alsa_info["replaygain_applied"] == "off"
    assert alsa_info["audio_exclusive"] is True
    assert alsa_info["audio_exclusive_note"] == ""
    assert alsa_info["audio_device"] == "auto"


def test_album_tags_store_refuses_to_overwrite_corrupt_json(tmp_path: Path):
    """Un album_tags.json corrupto nunca se sobrescribe silenciosamente al escribir."""
    tags_file = tmp_path / "album_tags.json"
    tags_file.write_text("{json corrupto", encoding="utf-8")
    store = AlbumTagsStore(tags_file)
    assert store.get_tags("a1") == []
    with pytest.raises(RuntimeError, match="corrupto"):
        store.set_tags("a1", ["noche"])
    with pytest.raises(RuntimeError, match="corrupto"):
        store.add_tag("a2", "jazz")
    assert tags_file.read_text(encoding="utf-8") == "{json corrupto"
