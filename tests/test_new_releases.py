"""Offline unit and Textual pilot tests for MusicBrainz new releases discovery."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import httpx
import pytest
from ricekit.app import KitApp
from textual.widgets import Static

from theiaplayer.models import Album
from theiaplayer.new_releases import (
    DEFAULT_MIN_INTERVAL_S,
    MUSICBRAINZ_USER_AGENT,
    MusicBrainzClient,
    NewRelease,
    NewReleasesCache,
    build_home_new_releases_options,
    fetch_new_releases_for_library,
    filter_new_releases,
    is_excluded_release_group,
    normalize_release_title,
    parse_release_date,
)
from theiaplayer.new_releases_modal import NewReleasesModal


class _HostApp(KitApp):
    """Minimal KitApp host registering ricekit theme tokens."""

    def on_mount(self) -> None:
        self.init_kit()


def _rg(
    title: str,
    release_date: str = "2025-06-15",
    primary: str = "Album",
    secondary: list[str] | None = None,
    mbid: str = "rg-1",
) -> dict:
    return {
        "id": mbid,
        "title": title,
        "primary-type": primary,
        "secondary-types": secondary or [],
        "first-release-date": release_date,
    }


def _render_plain(widget: Static) -> str:
    return str(widget.render())


def test_new_release_round_trip():
    rel = NewRelease(
        artist="Radiohead",
        title="New Horizon",
        release_type="Album",
        release_date="2025-05-01",
        mbid="abc-123",
        url="https://musicbrainz.org/release-group/abc-123",
    )
    assert NewRelease.from_dict(rel.to_dict()) == rel


def test_normalize_release_title():
    assert normalize_release_title("Ok Computer (Deluxe Edition)") == "ok computer"
    assert normalize_release_title("Kid A [Remastered 2024]") == "kid a"
    assert normalize_release_title("  Foo: Bar — Baz!  ") == "foo bar baz"
    assert normalize_release_title("In Rainbows (Disk 2) [Bonus]") == "in rainbows"


def test_parse_release_date():
    assert parse_release_date("2025-06-15") == date(2025, 6, 15)
    assert parse_release_date("2025-06") == date(2025, 6, 1)
    assert parse_release_date("2025") == date(2025, 1, 1)
    assert parse_release_date("") is None
    assert parse_release_date("2025-13-01") is None
    assert parse_release_date("2025-02-30") is None
    assert parse_release_date("not-a-date") is None


@pytest.mark.parametrize(
    "rg",
    [
        _rg("Hit Single", primary="Single"),
        _rg("Radio Broadcast", primary="Broadcast"),
        _rg("Other Stuff", primary="Other"),
        _rg("Greatest", secondary=["Compilation"]),
        _rg("Night at Red Rocks", secondary=["Live"]),
        _rg("Club Mix", secondary=["Remix"]),
        _rg("OST", secondary=["Soundtrack"]),
        _rg("Poems", secondary=["Spokenword"]),
        _rg("Chat", secondary=["Interview"]),
        _rg("Book", secondary=["Audiobook"]),
        _rg("Mix", secondary=["DJ-mix"]),
        _rg("Street Tape", secondary=["Mixtape/Street"]),
        _rg("Early Cuts", secondary=["Demo"]),
        _rg("At Wembley Live"),
        _rg("Concierto En Vivo"),
        _rg("Greatest Hits"),
        _rg("Best of the 90s"),
        _rg("Complete Anthology"),
        _rg("Summer Compilation"),
        _rg("Mi Compilado"),
        _rg("2025 Reissue"),
        _rg("Reedición Especial"),
        _rg("Classic Album Remastered"),
        _rg("Master Remaster"),
        _rg("20th Anniversary Edition"),
        _rg("Super Box Set"),
    ],
)
def test_is_excluded_release_group_excludes_noise(rg: dict):
    assert is_excluded_release_group(rg) is True


def test_is_excluded_release_group_allows_studio_album_and_ep():
    assert is_excluded_release_group(_rg("Echoes of Glass", primary="Album")) is False
    assert is_excluded_release_group(_rg("Night Sketches", primary="EP", secondary=[" "])) is False


def test_filter_new_releases_filters_dedupes_and_sorts():
    today = date(2026, 4, 1)
    groups = [
        _rg("Recent Album", "2025-11-10", "Album", mbid="m-recent"),
        _rg("Recent Album (Deluxe)", "2025-11-15", "Album", mbid="m-dup"),
        _rg("Fresh EP", "2026-02-20", "EP", mbid="m-ep"),
        _rg("Already Owned", "2025-09-01", "Album", mbid="m-owned"),
        _rg("Too Old", "2023-12-31", "Album", mbid="m-old"),
        _rg("Unreleased Future", "2026-05-01", "Album", mbid="m-future"),
        _rg("Tour Live", "2026-01-01", "Album", secondary=["Live"], mbid="m-live"),
        _rg("Bad Date", "invalid", "Album", mbid="m-bad"),
        _rg("A Single", "2026-03-01", "Single", mbid="m-single"),
    ]
    existing = [Album(id="1", name="Already Owned [Remastered]", artist="Khruangbin")]

    result = filter_new_releases("Khruangbin", groups, existing, today=today, lookback_days=730)

    assert [r.title for r in result] == ["Fresh EP", "Recent Album"]
    assert [r.release_type for r in result] == ["EP", "Album"]
    assert result[0].mbid == "m-ep"
    assert result[0].url == "https://musicbrainz.org/release-group/m-ep"


@pytest.mark.asyncio
async def test_client_sends_user_agent_and_enforces_rate_limit():
    seen_headers: list[str] = []
    sleeps: list[float] = []
    now = [100.0]

    def fake_clock() -> float:
        return now[0]

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers["user-agent"])
        if request.url.path.endswith("/artist"):
            return httpx.Response(
                200,
                json={"artists": [{"id": "artist-mbid-1", "name": "Daft Punk", "score": 100}]},
            )
        return httpx.Response(200, json={"release-groups": [_rg("New LP", "2025-10-01")]})

    transport = httpx.MockTransport(handler)
    async with MusicBrainzClient(
        transport=transport,
        min_interval=DEFAULT_MIN_INTERVAL_S,
        clock=fake_clock,
        sleep=fake_sleep,
    ) as client:
        mbid = await client.resolve_artist_mbid("Daft Punk")
        assert mbid == "artist-mbid-1"
        now[0] += 0.25  # simulate 0.25s elapsed before next request
        groups = await client.fetch_artist_release_groups(mbid)
        assert len(groups) == 1

    assert seen_headers == [MUSICBRAINZ_USER_AGENT, MUSICBRAINZ_USER_AGENT]
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(DEFAULT_MIN_INTERVAL_S - 0.25, abs=1e-6)


@pytest.mark.asyncio
async def test_client_resolve_artist_mbid_scoring():
    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("query", "")
        if "HighScore" in query:
            return httpx.Response(
                200,
                json={"artists": [{"id": "mbid-hi", "name": "High Score Band", "score": 95}]},
            )
        if "LowScore" in query:
            return httpx.Response(
                200,
                json={"artists": [{"id": "mbid-lo", "name": "Unrelated", "score": 60}]},
            )
        return httpx.Response(200, json={"artists": []})

    async with MusicBrainzClient(transport=httpx.MockTransport(handler), min_interval=0.0) as client:
        assert await client.resolve_artist_mbid("HighScore") == "mbid-hi"
        assert await client.resolve_artist_mbid("LowScore") is None
        assert await client.resolve_artist_mbid("Missing") is None
        assert await client.resolve_artist_mbid("   ") is None


def test_cache_save_fresh_expiry_and_corrupt_recovery(tmp_path: Path):
    cache_path = tmp_path / "new_releases_cache.json"
    cache = NewReleasesCache(path=cache_path, ttl_seconds=60.0)
    assert cache.load_fresh(now=1000.0) is None
    assert cache.load_mbids() == {}

    sample = [NewRelease(artist="Air", title="Moon 2", release_type="Album", release_date="2025-10-01")]
    cache.save(sample, {"air": "mbid-air"}, now=1000.0)

    assert cache.load_fresh(now=1059.0) == sample
    assert cache.load_fresh(now=1060.0) is None
    assert cache.load_mbids() == {"air": "mbid-air"}

    cache_path.write_text("{broken json", encoding="utf-8")
    assert cache.load_fresh(now=1000.0) is None
    assert cache.load_mbids() == {}

    cache_path.write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
    assert cache.load_fresh(now=1000.0) is None


@pytest.mark.asyncio
async def test_fetch_new_releases_cache_hit_and_force_refresh(tmp_path: Path):
    requests_made = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests_made
        requests_made += 1
        if request.url.path.endswith("/artist"):
            return httpx.Response(
                200,
                json={"artists": [{"id": "mbid-a", "name": "Portishead", "score": 100}]},
            )
        return httpx.Response(
            200,
            json={
                "release-groups": [
                    _rg("Fourth", "2025-08-01", "Album", mbid="rg-fourth"),
                    _rg("Dummy", "2025-07-01", "Album", mbid="rg-dummy"),
                    _rg("Fourth Live", "2025-09-01", "Album", secondary=["Live"], mbid="rg-live"),
                ]
            },
        )

    cache = NewReleasesCache(path=tmp_path / "cache.json", ttl_seconds=3600.0)
    existing = [Album(id="1", name="Dummy", artist="Portishead")]
    today = date(2026, 4, 1)

    async with MusicBrainzClient(transport=httpx.MockTransport(handler), min_interval=0.0) as client:
        first = await fetch_new_releases_for_library(
            ["Various Artists", "Varios Artistas", "", "Portishead", "portishead"],
            existing,
            cache=cache,
            mb_client=client,
            today=today,
        )
        assert [r.title for r in first] == ["Fourth"]
        assert requests_made == 2  # 1 artist search + 1 release-group fetch

        second = await fetch_new_releases_for_library(
            ["Portishead"],
            existing,
            cache=cache,
            mb_client=client,
            today=today,
        )
        assert second == first
        assert requests_made == 2  # cache hit -> 0 extra HTTP requests

        refreshed = await fetch_new_releases_for_library(
            ["Portishead"],
            existing,
            cache=cache,
            mb_client=client,
            force_refresh=True,
            today=today,
        )
        assert refreshed == first
        assert requests_made == 3  # reused cached MBID, only fetched release-groups


@pytest.mark.asyncio
async def test_fetch_new_releases_tolerates_per_artist_errors(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("query", "")
        if "Flaky" in query:
            return httpx.Response(503)
        if request.url.path.endswith("/artist"):
            return httpx.Response(
                200,
                json={"artists": [{"id": "mbid-ok", "name": "Good Band", "score": 100}]},
            )
        return httpx.Response(
            200,
            json={"release-groups": [_rg("Solid LP", "2025-12-01", "Album", mbid="rg-ok")]},
        )

    cache = NewReleasesCache(path=tmp_path / "cache.json", ttl_seconds=3600.0)
    async with MusicBrainzClient(transport=httpx.MockTransport(handler), min_interval=0.0) as client:
        result = await fetch_new_releases_for_library(
            ["Flaky Band", "Good Band"],
            [],
            cache=cache,
            mb_client=client,
            today=date(2026, 4, 1),
        )

    assert [r.title for r in result] == ["Solid LP"]


def test_build_home_new_releases_options_states():
    assert build_home_new_releases_options([], width=80, loading=False) == []

    loading_opts = build_home_new_releases_options([], width=80, loading=True)
    loading_text = "\n".join(str(opt.prompt) for opt in loading_opts)
    assert "NOVEDADES DE TUS ARTISTAS" in loading_text
    assert "Buscando novedades en MusicBrainz" in loading_text

    releases = [
        NewRelease("Khruangbin", "A LA SALA", "Album", "2024-04-05", mbid="1"),
        NewRelease("Four Tet", "Three EP", "EP", "2025-02-10", mbid="2"),
    ]
    opts = build_home_new_releases_options(releases, width=80, loading=False)
    action_opts = [opt for opt in opts if not opt.disabled]
    assert [opt.id for opt in action_opts] == ["newrel:0", "newrel:1"]
    assert "A LA SALA — Khruangbin (2024-04-05) [Album]" in str(action_opts[0].prompt)
    assert "Three EP — Four Tet (2025-02-10) [EP]" in str(action_opts[1].prompt)
    # Compacto: 1 encabezado + 1 línea por lanzamiento, sin líneas en blanco
    assert len(opts) == 3

    # Tope limpio cuando hay muchos lanzamientos, con indicación para abrir modal (U)
    many = [
        NewRelease(f"Artist {i}", f"Album {i}", "Album", f"2026-01-{i:02d}", mbid=str(i))
        for i in range(1, 10)
    ]
    capped = build_home_new_releases_options(many, width=80, loading=False)
    capped_actions = [opt for opt in capped if not opt.disabled]
    assert len(capped_actions) == 5
    assert len(capped) == 6
    assert "(5/9 · U más)" in str(capped[0].prompt)


def test_build_home_new_releases_options_wraps_cleanly_at_narrow_width():
    from rich.cells import cell_len

    releases = [
        NewRelease("Pet Shop Boys", "A Man From the Future", "Album", "2026-05-01", mbid="1"),
        NewRelease("Morrissey", "Make-Up Is a Lie", "Album", "2026-03-06", mbid="2"),
        NewRelease("Radiohead", "Extra Studio Album", "EP", "2026-02-01", mbid="3"),
        NewRelease("Portishead", "New Dawn", "Album", "2026-01-15", mbid="4"),
        NewRelease("Air", "Moon Safari Revisited", "Album", "2026-01-02", mbid="5"),
        NewRelease("Burial", "Untrue Companion", "EP", "2025-12-10", mbid="6"),
    ]

    for width in (44, 48, 52):
        opts = build_home_new_releases_options(releases, width=width, loading=False)
        action_opts = [opt for opt in opts if not opt.disabled]
        assert len(opts) == 6  # 1 header + 5 items
        assert [opt.id for opt in action_opts] == [f"newrel:{i}" for i in range(5)]

        header_plain = opts[0].prompt.plain
        header_flat = " ".join(header_plain.split())
        assert "NOVEDADES DE TUS ARTISTAS (5/6 · U más)" in header_flat
        assert "…" not in header_plain

        p0 = action_opts[0].prompt.plain
        p1 = action_opts[1].prompt.plain
        assert "A Man From the Future — Pet Shop Boys (2026-05-01) [Album]" in " ".join(p0.split())
        assert "Make-Up Is a Lie — Morrissey (2026-03-06) [Album]" in " ".join(p1.split())
        assert "…" not in p0 and "…" not in p1

        for opt in opts:
            lines = opt.prompt.plain.split("\n")
            assert all(cell_len(ln) <= width for ln in lines)
            assert all(not ln.startswith("  ") for ln in lines[1:])


@pytest.mark.asyncio
async def test_new_releases_modal_populated_and_refresh():
    results: list[str | None] = []
    releases = [
        NewRelease("Radiohead", "Smile LP", "Album", "2025-10-04"),
        NewRelease("Burial", "Dreamfear", "EP", "2026-01-12"),
    ]
    app = _HostApp()
    async with app.run_test(size=(84, 24)) as pilot:
        modal = NewReleasesModal(releases)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()

        rendered = _render_plain(modal.query_one("#new-releases-content", Static))
        assert "Smile LP" in rendered
        assert "Radiohead" in rendered
        assert "2025-10-04" in rendered
        assert "[Album]" in rendered
        assert "Dreamfear" in rendered
        assert "[EP]" in rendered

        await pilot.press("r")
        await pilot.pause()

    assert results == ["refresh"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["escape", "q"])
async def test_new_releases_modal_empty_and_close_keys(key: str):
    results: list[str | None] = []
    app = _HostApp()
    async with app.run_test(size=(84, 24)) as pilot:
        modal = NewReleasesModal([])
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()

        rendered = _render_plain(modal.query_one("#new-releases-content", Static))
        assert "No se encontraron nuevos lanzamientos" in rendered

        await pilot.press(key)
        await pilot.pause()

    assert results == [None]


@pytest.mark.asyncio
async def test_new_releases_modal_loading_state():
    app = _HostApp()
    async with app.run_test(size=(84, 24)) as pilot:
        modal = NewReleasesModal([], loading=True)
        await app.push_screen(modal)
        await pilot.pause()

        rendered = _render_plain(modal.query_one("#new-releases-content", Static))
        assert "Buscando novedades en MusicBrainz" in rendered
