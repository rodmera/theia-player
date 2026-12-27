"""Resilience, concurrency, malformed response, and edge-case tests for new_releases."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from theiaplayer.new_releases import (
    MusicBrainzClient,
    NewRelease,
    NewReleasesCache,
    fetch_new_releases_for_library,
    filter_new_releases,
    normalize_release_title,
)


def _rg(
    title: str,
    first_release_date: str,
    primary_type: str = "Album",
    secondary: list[str] | None = None,
    mbid: str = "rg-1",
) -> dict[str, Any]:
    return {
        "id": mbid,
        "title": title,
        "primary-type": primary_type,
        "secondary-types": secondary or [],
        "first-release-date": first_release_date,
    }


def test_studio_titles_with_word_live_and_parenthetical_titles_preserved():
    assert normalize_release_title("( )") != ""
    rgs = [
        _rg("Live Through This", "2025-05-01", "Album", mbid="rg-ltt"),
        _rg("Live Forever", "2025-06-01", "EP", mbid="rg-lf"),
        _rg("( )", "2025-07-01", "Album", mbid="rg-paren"),
        _rg("Live at Wembley", "2025-08-01", "Album", mbid="rg-live-at"),
    ]
    kept = filter_new_releases("Sigur Ros", rgs, [], today=date(2026, 4, 1))
    titles = [r.title for r in kept]
    assert "Live Through This" in titles
    assert "Live Forever" in titles
    assert "( )" in titles
    assert "Live at Wembley" not in titles


def test_cache_rejects_nan_fetched_at_and_supports_concurrent_saves(tmp_path: Path):
    cache_file = tmp_path / "cache.json"
    cache = NewReleasesCache(path=cache_file, ttl_seconds=3600.0)
    cache_file.write_text('{"fetched_at": NaN, "artist_mbids": {}, "releases": []}', encoding="utf-8")
    assert cache.load_fresh() is None

    def _save_one(i: int) -> None:
        cache.save([NewRelease(f"A{i}", f"LP{i}", "Album", "2025-10-01")], {f"artist{i}": f"mbid-{i}"})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_save_one, range(12)))
    mbids = cache.load_mbids()
    assert len(mbids) == 12
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.asyncio
async def test_total_network_failure_does_not_poison_cache_and_partial_saves_mbids(tmp_path: Path):
    def fail_all(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out", request=request)

    cache = NewReleasesCache(path=tmp_path / "cache.json", ttl_seconds=3600.0)
    async with MusicBrainzClient(transport=httpx.MockTransport(fail_all), min_interval=0.0) as client:
        res = await fetch_new_releases_for_library(
            ["Artist A", "Artist B"], [], cache=cache, mb_client=client, today=date(2026, 4, 1)
        )
    assert res == []
    assert cache.load_fresh() is None

    def partial(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/artist") and "First" in request.url.params.get("query", ""):
            return httpx.Response(200, json={"artists": [{"id": "mbid-first", "name": "First", "score": 100}]})
        raise httpx.TimeoutException("timeout", request=request)

    async with MusicBrainzClient(transport=httpx.MockTransport(partial), min_interval=0.0) as client:
        await fetch_new_releases_for_library(
            ["First", "Second"], [], cache=cache, mb_client=client, today=date(2026, 4, 1)
        )
    assert cache.load_mbids().get("first") == "mbid-first"
    assert cache.load_fresh() is None


@pytest.mark.asyncio
async def test_musicbrainz_concurrent_rate_limit_malformed_json_and_cancel():
    now = [100.0]
    sleeps: list[float] = []

    async def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        now[0] += dt

    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/artist"):
            return httpx.Response(200, json={"artists": [{"id": "m1", "name": "X", "score": 100}]})
        return httpx.Response(200, json={"release-groups": []})

    async with MusicBrainzClient(
        transport=httpx.MockTransport(ok_handler),
        min_interval=1.05,
        clock=lambda: now[0],
        sleep=fake_sleep,
    ) as client:
        await asyncio.gather(
            client.resolve_artist_mbid("X"),
            client.resolve_artist_mbid("X"),
            client.resolve_artist_mbid("X"),
        )
    assert len(sleeps) == 2
    assert all(s >= 1.05 for s in sleeps)

    responses = iter([
        httpx.Response(200, text="<html>502 Bad Gateway</html>"),
        httpx.Response(200, json={"artists": None}),
        httpx.Response(200, json={"artists": [{"id": "m2", "name": "Other", "score": "bad"}]}),
        httpx.Response(200, json={"release-groups": "bad"}),
        httpx.Response(
            200,
            json={
                "release-groups": [
                    {
                        "title": "X",
                        "primary-type": "Album",
                        "secondary-types": [None, 123],
                        "first-release-date": 2025,
                    }
                ]
            },
        ),
    ])

    async with MusicBrainzClient(transport=httpx.MockTransport(lambda _: next(responses)), min_interval=0.0) as client:
        with pytest.raises(ValueError):
            await client.resolve_artist_mbid("Html")
        assert await client.resolve_artist_mbid("NullArtists") is None
        assert await client.resolve_artist_mbid("BadScore") is None
        assert await client.fetch_artist_release_groups("m2") == []
        rgs = await client.fetch_artist_release_groups("m2")
        assert len(rgs) == 1

    closed = {"flag": False}

    class _SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            return httpx.Response(200, json={})

        async def aclose(self) -> None:
            closed["flag"] = True

    client = MusicBrainzClient(transport=_SlowTransport(), min_interval=0.0)
    task = asyncio.create_task(client.resolve_artist_mbid("Slow"))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await client.aclose()
    assert closed["flag"] is True


@pytest.mark.asyncio
async def test_partial_failure_does_not_poison_fresh_cache_and_batch_cancel_checkpoints(tmp_path: Path):
    # 1 artist succeeds, 1 artist fails (50%) -> must NOT mark cache fresh for 24h
    cache = NewReleasesCache(path=tmp_path / "partial.json", ttl_seconds=3600.0)

    def half_fail(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("query", "")
        if "BadArtist" in q:
            return httpx.Response(503)
        if request.url.path.endswith("/artist"):
            return httpx.Response(200, json={"artists": [{"id": "mbid-good", "name": "GoodArtist", "score": 100}]})
        return httpx.Response(200, json={"release-groups": [_rg("Good LP", "2025-11-01", "Album", mbid="rg-g")]})

    async with MusicBrainzClient(transport=httpx.MockTransport(half_fail), min_interval=0.0) as client:
        res = await fetch_new_releases_for_library(
            ["GoodArtist", "BadArtist"], [], cache=cache, mb_client=client, today=date(2026, 4, 1)
        )
    assert [r.title for r in res] == ["Good LP"]
    assert cache.load_mbids().get("goodartist") == "mbid-good"
    assert cache.load_fresh() is None

    # Cancelling fetch_new_releases_for_library mid-loop still checkpoints resolved MBIDs
    cache2 = NewReleasesCache(path=tmp_path / "cancel.json", ttl_seconds=3600.0)

    class _CancelTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            q = request.url.params.get("query", "")
            if "SlowTwo" in q:
                await asyncio.sleep(5)
            if request.url.path.endswith("/artist"):
                return httpx.Response(200, json={"artists": [{"id": "mbid-one", "name": "FastOne", "score": 100}]})
            return httpx.Response(200, json={"release-groups": []})

    async with MusicBrainzClient(transport=_CancelTransport(), min_interval=0.0) as client:
        task = asyncio.create_task(
            fetch_new_releases_for_library(
                ["FastOne", "SlowTwo"], [], cache=cache2, mb_client=client, today=date(2026, 4, 1)
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cache2.load_mbids().get("fastone") == "mbid-one"
    assert cache2.load_fresh() is None
