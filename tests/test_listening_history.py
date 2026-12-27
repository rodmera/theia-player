"""Unit and Textual pilot tests for theiaplayer.history_features."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from ricekit.app import KitApp
from ricekit.widgets import NavList
from theiaplayer.history_features import (
    DEFAULT_HISTORY_FILE,
    MAX_HISTORY_ENTRIES,
    HistoryEntry,
    ListeningHistoryStore,
    build_history_options,
    find_resume_index,
    group_history_by_day,
    merge_with_navidrome_recent,
)
from theiaplayer.models import Album, Song


def _song(
    sid: str,
    *,
    title: str | None = None,
    artist: str = "Artist",
    album: str = "Album",
    album_id: str | None = "alb1",
    track: int | None = 1,
    duration: int = 210,
) -> Song:
    return Song(
        id=sid,
        title=title or f"Song {sid}",
        artist=artist,
        album=album,
        album_id=album_id,
        track=track,
        duration=duration,
    )


def _album(aid: str, name: str = "Album", artist: str = "Artist", duration: int = 1800) -> Album:
    return Album(id=aid, name=name, artist=artist, duration=duration)


# ── HistoryEntry & defaults ───────────────────────────────────────────────────


def test_defaults_and_entry_roundtrip_resilient():
    assert DEFAULT_HISTORY_FILE == Path.home() / ".local/share/theia-player/listening_history.json"
    assert MAX_HISTORY_ENTRIES == 5000

    entry = HistoryEntry(
        song_id="s1",
        title="Blue Monday",
        artist="New Order",
        album="Power, Corruption & Lies",
        album_id="a1",
        track=3,
        duration=450,
        played_at="2026-08-12T15:30:00+00:00",
        source="local",
    )
    assert HistoryEntry.from_dict(entry.to_dict()) == entry

    sparse = HistoryEntry.from_dict({"song_id": 42, "track": None, "duration": "195", "source": "NAVIDROME"})
    assert sparse.song_id == "42"
    assert sparse.title == ""
    assert sparse.album_id == ""
    assert sparse.track == 0
    assert sparse.duration == 195
    assert sparse.source == "navidrome"

    bad_source = HistoryEntry.from_dict({"song_id": "x", "source": "spotify"})
    assert bad_source.source == "local"


# ── ListeningHistoryStore ─────────────────────────────────────────────────────


def test_store_record_reload_and_newest_first_order(tmp_path: Path):
    path = tmp_path / "nested" / "listening_history.json"
    store = ListeningHistoryStore(path)
    t0 = datetime(2026, 8, 12, 10, 0, 0, tzinfo=timezone.utc)

    store.record_play(_song("s1", track=1), played_at=t0)
    store.record_play(_song("s2", track=2), played_at=t0 + timedelta(minutes=5))
    store.record_play(_song("s0", track=3), played_at=t0 - timedelta(minutes=5))

    entries = store.list_entries()
    assert [e.song_id for e in entries] == ["s2", "s1", "s0"]
    assert [e.song_id for e in store.list_entries(limit=2)] == ["s2", "s1"]
    assert store.list_entries(limit=0) == []

    reloaded = ListeningHistoryStore(path)
    assert [e.song_id for e in reloaded.list_entries()] == ["s2", "s1", "s0"]
    assert reloaded.list_entries()[0].source == "local"

    reloaded.clear()
    assert reloaded.list_entries() == []
    assert json.loads(path.read_text(encoding="utf-8")) == []


def test_store_dedup_within_window(tmp_path: Path):
    store = ListeningHistoryStore(tmp_path / "history.json")
    t0 = datetime(2026, 8, 12, 12, 0, 0, tzinfo=timezone.utc)

    store.record_play(_song("s1", title="Track One"), played_at=t0, dedup_window_s=60.0)
    updated = store.record_play(_song("s1", title="Track One"), played_at=t0 + timedelta(seconds=30), dedup_window_s=60.0)

    entries = store.list_entries()
    assert len(entries) == 1
    assert updated.played_at == (t0 + timedelta(seconds=30)).isoformat()
    assert entries[0].played_at == updated.played_at

    # Outside window -> new entry
    store.record_play(_song("s1"), played_at=t0 + timedelta(seconds=120), dedup_window_s=60.0)
    assert len(store.list_entries()) == 2

    # Different song within window -> new entry
    store.record_play(_song("s2"), played_at=t0 + timedelta(seconds=125), dedup_window_s=60.0)
    assert [e.song_id for e in store.list_entries()] == ["s2", "s1", "s1"]


def test_store_caps_at_max_entries(tmp_path: Path):
    store = ListeningHistoryStore(tmp_path / "history.json", max_entries=5)
    t0 = datetime(2026, 8, 12, 8, 0, 0, tzinfo=timezone.utc)

    for idx in range(8):
        store.record_play(_song(f"s{idx}"), played_at=t0 + timedelta(minutes=idx * 2))

    entries = store.list_entries()
    assert len(entries) == 5
    assert [e.song_id for e in entries] == ["s7", "s6", "s5", "s4", "s3"]

    reloaded = ListeningHistoryStore(tmp_path / "history.json", max_entries=5)
    assert [e.song_id for e in reloaded.list_entries()] == ["s7", "s6", "s5", "s4", "s3"]


def test_store_corrupt_json_fallback_and_recovery(tmp_path: Path):
    path = tmp_path / "history.json"
    path.write_text("{not valid json", encoding="utf-8")

    store = ListeningHistoryStore(path)
    assert store.list_entries() == []
    with pytest.raises(RuntimeError):
        store._load(strict=True)

    # Write recovers cleanly and replaces corrupt file atomically
    t0 = datetime(2026, 8, 12, 18, 0, 0, tzinfo=timezone.utc)
    store.record_play(_song("recovered"), played_at=t0)
    reloaded = ListeningHistoryStore(path)
    assert [e.song_id for e in reloaded.list_entries()] == ["recovered"]

    # Wrong JSON root type (dict instead of list) also tolerated and recovered
    path.write_text('{"unexpected": true}', encoding="utf-8")
    assert ListeningHistoryStore(path).list_entries() == []
    ListeningHistoryStore(path).record_play(_song("after-dict"), played_at=t0 + timedelta(minutes=2))
    assert [e.song_id for e in ListeningHistoryStore(path).list_entries()] == ["after-dict"]


def test_store_concurrent_atomic_writes(tmp_path: Path):
    path = tmp_path / "history.json"
    t0 = datetime(2026, 8, 12, 9, 0, 0, tzinfo=timezone.utc)

    def writer(i: int) -> None:
        local_store = ListeningHistoryStore(path)
        local_store.record_play(_song(f"s{i}"), played_at=t0 + timedelta(minutes=i * 2))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(writer, range(20)))

    reloaded = ListeningHistoryStore(path)
    ids = {e.song_id for e in reloaded.list_entries()}
    assert ids == {f"s{i}" for i in range(20)}
    assert not list(tmp_path.glob("*.tmp"))


# ── merge_with_navidrome_recent ───────────────────────────────────────────────


def test_merge_with_navidrome_recent_dedupes_and_uses_timestamps():
    now = datetime(2026, 8, 12, 20, 0, 0, tzinfo=timezone.utc)
    local = [
        HistoryEntry(
            song_id="s1",
            title="Track 1",
            artist="Art A",
            album="Alb A",
            album_id="a1",
            track=1,
            duration=200,
            played_at="2026-08-12T19:00:00+00:00",
            source="local",
        )
    ]
    recent_with_played = SimpleNamespace(
        id="a2",
        name="Alb B",
        artist="Art B",
        duration=1500,
        played="2026-08-12T19:30:00Z",
    )
    recent_with_created = SimpleNamespace(
        id="a3",
        name="Alb C",
        artist="Art C",
        duration=1200,
        played=None,
        created="2026-08-11T10:00:00+00:00",
    )
    recent_plain = _album("a4", name="Alb D", artist="Art D", duration=900)
    recent_dup_local = _album("a1", name="Alb A", artist="Art A")
    recent_dup_nav = _album("a4", name="Alb D Duplicate", artist="Art D")

    merged = merge_with_navidrome_recent(
        local,
        [recent_dup_local, recent_with_played, recent_with_created, recent_plain, recent_dup_nav],
        now=now,
    )

    assert [e.album_id for e in merged] == ["a4", "a2", "a1", "a3"]
    assert merged[0].source == "navidrome"
    assert merged[0].played_at == now.isoformat()
    assert merged[1].source == "navidrome"
    assert merged[1].played_at == "2026-08-12T19:30:00+00:00"
    assert merged[2].source == "local"
    assert merged[2].song_id == "s1"
    assert merged[3].source == "navidrome"
    assert merged[3].played_at == "2026-08-11T10:00:00+00:00"


# ── group_history_by_day ──────────────────────────────────────────────────────


def test_group_history_by_day_labels_tz_and_resume_albums():
    entries = [
        HistoryEntry("s1", "First", "Art1", "Alb1", "a1", 1, 200, "2026-08-12T10:00:00+00:00"),
        HistoryEntry("s2", "Third", "Art1", "Alb1", "a1", 3, 210, "2026-08-12T10:15:00+00:00"),
        HistoryEntry("s3", "Yesterday Track", "Art2", "Alb2", "a2", 2, 180, "2026-08-11T22:00:00+00:00"),
        HistoryEntry("s4", "Older Track", "Art3", "Alb3", "a3", 5, 240, "2026-08-05T14:00:00+00:00"),
    ]

    grouped = group_history_by_day(entries, today=date(2026, 8, 12), tz=timezone.utc)
    assert [g["date_key"] for g in grouped] == ["2026-08-12", "2026-08-11", "2026-08-05"]
    assert [g["label"] for g in grouped] == [
        "Hoy — 2026-08-12",
        "Ayer — 2026-08-11",
        "2026-08-05",
    ]
    assert [g["count"] for g in grouped] == [2, 1, 1]

    # Resume metadata keeps the newest played track per album on that day
    today_albums = grouped[0]["albums"]
    assert len(today_albums) == 1
    assert today_albums[0]["album_id"] == "a1"
    assert today_albums[0]["song_id"] == "s2"
    assert today_albums[0]["track"] == 3
    assert today_albums[0]["title"] == "Third"

    # Timezone shift moves 2026-08-12T01:00Z into 2026-08-11 for UTC-4
    utc_minus_4 = timezone(timedelta(hours=-4))
    shifted = [HistoryEntry("sx", "Night", "Art", "Alb", "a9", 4, 200, "2026-08-12T01:00:00+00:00")]
    g_shift = group_history_by_day(shifted, today=date(2026, 8, 12), tz=utc_minus_4)
    assert g_shift[0]["date_key"] == "2026-08-11"
    assert g_shift[0]["label"] == "Ayer — 2026-08-11"


# ── find_resume_index ─────────────────────────────────────────────────────────


def test_find_resume_index():
    songs = [_song("s1", track=1), _song("s2", track=2), _song("s3", track=3)]
    assert find_resume_index(songs, "s1") == 0
    assert find_resume_index(songs, "s3") == 2
    assert find_resume_index(songs, "missing") == 0
    assert find_resume_index(songs, "") == 0
    assert find_resume_index([], "s2") == 0


# ── build_history_options ─────────────────────────────────────────────────────


def test_build_history_options_empty_and_populated():
    empty_opts = build_history_options([], width=80)
    assert len(empty_opts) == 1
    assert empty_opts[0].disabled is True
    assert "Sin historial de reproducción todavía — reproduce un tema para comenzar." in str(empty_opts[0].prompt)

    entries = [
        HistoryEntry(
            song_id="s7",
            title="Ceremony",
            artist="New Order",
            album="Singles",
            album_id="a1",
            track=4,
            duration=270,
            played_at="2026-08-12T15:42:00+00:00",
            source="local",
        ),
        HistoryEntry(
            song_id="",
            title="Unknown Pleasures",
            artist="Joy Division",
            album="Unknown Pleasures",
            album_id="a2",
            track=0,
            duration=2360,
            played_at="2026-08-12",
            source="navidrome",
        ),
        HistoryEntry(
            song_id="s9",
            title="Loose Track",
            artist="Indie",
            album="",
            album_id="",
            track=2,
            duration=180,
            played_at="2026-08-12T11:05:00+00:00",
            source="local",
        ),
    ]
    from theiaplayer.history_features import build_history_row_map

    grouped = group_history_by_day(entries, today=date(2026, 8, 12), tz=timezone.utc)
    opts = build_history_options(grouped, width=100, tz=timezone.utc)
    row_map = build_history_row_map(grouped)

    assert len(opts) == 4
    header = opts[0]
    assert header.disabled is True
    assert "📅 Hoy — 2026-08-12  (3 reproducciones)" in str(header.prompt)

    local_opt = opts[1]
    assert local_opt.disabled is False
    assert local_opt.id == "hist:0"
    assert row_map[local_opt.id] == ("a1", "s7")
    local_text = str(local_opt.prompt)
    assert "15:42" in local_text
    assert "Ceremony" in local_text
    assert "New Order" in local_text
    assert "Singles" in local_text
    assert "[retomar pista 4]" in local_text

    nav_opt = opts[3]
    assert nav_opt.disabled is False
    assert nav_opt.id == "hist:2"
    assert row_map[nav_opt.id] == ("a2", "")
    nav_text = str(nav_opt.prompt)
    assert "Navidrome" in nav_text
    assert "Unknown Pleasures" in nav_text
    assert "[retomar pista" not in nav_text

    no_album_opt = opts[2]
    assert no_album_opt.id == "hist:1"
    assert row_map[no_album_opt.id] == ("", "s9")
    assert "[retomar pista" not in str(no_album_opt.prompt)


# ── Textual pilot integration test ────────────────────────────────────────────


class _HistoryTestApp(KitApp):
    def __init__(self, options) -> None:
        super().__init__()
        self._options = options
        self.selected_ids: list[str] = []

    def on_mount(self) -> None:
        self.init_kit()

    def compose(self):
        yield NavList(*self._options, id="history-list")

    def on_option_list_option_selected(self, event) -> None:
        if event.option_id is not None:
            self.selected_ids.append(event.option_id)


def test_textual_pilot_navlist_history_navigation_and_resume_selection():
    from theiaplayer.history_features import build_history_row_map

    # Same song played twice (different timestamps) + album_id containing ':' must NOT raise DuplicateID
    entries = [
        HistoryEntry(
            song_id="s2",
            title="Track Two",
            artist="The Band",
            album="Greatest",
            album_id="alb:42",
            track=2,
            duration=200,
            played_at="2026-08-12T16:10:00+00:00",
            source="local",
        ),
        HistoryEntry(
            song_id="s2",
            title="Track Two",
            artist="The Band",
            album="Greatest",
            album_id="alb:42",
            track=2,
            duration=200,
            played_at="2026-08-12T15:00:00+00:00",
            source="local",
        ),
        HistoryEntry(
            song_id="s1",
            title="Track One",
            artist="The Band",
            album="Greatest",
            album_id="alb:42",
            track=1,
            duration=190,
            played_at="2026-08-12T14:05:00+00:00",
            source="local",
        ),
    ]
    grouped = group_history_by_day(entries, today=date(2026, 8, 12), tz=timezone.utc)
    options = build_history_options(grouped, width=100, tz=timezone.utc)
    row_map = build_history_row_map(grouped)

    async def _run() -> list[str]:
        app = _HistoryTestApp(options)
        async with app.run_test(size=(100, 20)) as pilot:
            nav = app.query_one("#history-list", NavList)
            nav.focus()
            await pilot.pause()
            nav.highlighted = 1
            await pilot.pause()
            await pilot.press("enter")
            await pilot.press("down", "down", "enter")
            await pilot.pause()
            return list(app.selected_ids)

    selected = asyncio.run(_run())
    assert selected == ["hist:0", "hist:2"]

    album_id, song_id = row_map[selected[0]]
    assert album_id == "alb:42"
    album_songs = [_song("s1", track=1, album_id="alb:42"), _song("s2", track=2, album_id="alb:42")]
    assert find_resume_index(album_songs, song_id) == 1


def test_history_store_recovers_from_invalid_utf8_bytes(tmp_path: Path):
    hist_file = tmp_path / "listening_history.json"
    hist_file.write_bytes(b"\xff\xfe\x00\x80not-utf8")
    store = ListeningHistoryStore(hist_file)
    assert store.list_entries() == []
    recorded = store.record_play(_song("s10", track=1, album_id="a10"))
    assert recorded.song_id == "s10"
    assert [e.song_id for e in ListeningHistoryStore(hist_file).list_entries()] == ["s10"]
