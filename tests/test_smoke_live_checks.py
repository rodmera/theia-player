"""Tests unitarios sin red para helpers de scripts/smoke_live.py y retry 429/503 en MusicBrainzClient."""
from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from ricekit.storage import AppDirs
from scripts import smoke_live
from theiaplayer.new_releases import MusicBrainzClient


def test_smoke_live_version_mismatch_counts_and_xdg_isolation(tmp_path: Path, monkeypatch) -> None:
    ok, msg = smoke_live.check_version_consistency()
    assert ok is True and "version=" in msg

    fake_root = tmp_path / "repo"
    fake_root.mkdir()
    (fake_root / "pyproject.toml").write_text('[project]\nversion = "0.0.1-mismatch"\n', encoding="utf-8")
    ok_bad, msg_bad = smoke_live.check_version_consistency(fake_root)
    assert ok_bad is False and "version mismatch" in msg_bad

    assert smoke_live.evaluate_library_counts(9402, 772, {"total_songs": 9402, "total_albums": 772}) == []
    errs = smoke_live.evaluate_library_counts(9402, 772, {"total_songs": 5000, "total_albums": 500})
    assert len(errs) == 2 and "5000" in errs[0] and "500" in errs[1]
    assert len(smoke_live.evaluate_library_counts(0, 0, {"total_songs": 0, "total_albums": 0})) == 2

    # Aislamiento XDG: AppDirs apunta 100% dentro de tmp_path (cero escritura en HOME real)
    xdg = smoke_live.build_isolated_xdg_env(tmp_path)
    for k, v in xdg.items():
        monkeypatch.setenv(k, v)
    dirs = AppDirs("theia-player")
    assert tmp_path in dirs.config_file.parents
    assert tmp_path in dirs.cache_dir.parents
    assert tmp_path in dirs.state_file.parents
    assert xdg["DBUS_SESSION_BUS_ADDRESS"] == ""


@pytest.mark.asyncio
async def test_musicbrainz_retries_429_503_parses_retry_after_and_caps_attempts() -> None:
    # 1. Parsing de Retry-After: clamp (<0.5 y >5.0), texto inválido, NaN/Inf
    assert MusicBrainzClient._parse_retry_after("0.1", 0) == 0.5
    assert MusicBrainzClient._parse_retry_after("99", 0) == 5.0
    assert MusicBrainzClient._parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT", 0) == 1.5
    assert MusicBrainzClient._parse_retry_after("nan", 1) == 3.0
    assert MusicBrainzClient._parse_retry_after("inf", 1) == 3.0

    # 2. HTTP 503 + HTTP 429 con Retry-After -> recupera en intento 3
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, headers={"Retry-After": "0.5"}, request=request)
        if calls == 2:
            return httpx.Response(429, headers={"Retry-After": "2.0"}, request=request)
        return httpx.Response(200, json={"artists": [{"id": "mb-dm", "name": "Depeche Mode"}]}, request=request)

    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    mb = MusicBrainzClient(min_interval=0.0, transport=httpx.MockTransport(handler), sleep=fake_sleep)
    try:
        mbid = await mb.resolve_artist_mbid("Depeche Mode")
        assert mbid == "mb-dm" and calls == 3 and sleeps == [0.5, 2.0]
    finally:
        await mb.aclose()

    # 3. 3 respuestas 503 sin Retry-After -> exactamente 3 llamadas, backoffs [1.5, 3.0] y HTTPStatusError
    fail_calls = 0
    fail_sleeps: list[float] = []

    def always_503(req: httpx.Request) -> httpx.Response:
        nonlocal fail_calls
        fail_calls += 1
        return httpx.Response(503, request=req)

    async def fake_fail_sleep(s: float) -> None:
        fail_sleeps.append(s)

    mb_fail = MusicBrainzClient(min_interval=0.0, transport=httpx.MockTransport(always_503), sleep=fake_fail_sleep)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await mb_fail.resolve_artist_mbid("Depeche Mode")
        assert fail_calls == 3 and fail_sleeps == [1.5, 3.0]
    finally:
        await mb_fail.aclose()

    # 4. Concurrencia: segunda corrutina NO golpea MusicBrainz mientras la primera espera Retry-After
    events: list[str] = []
    first_hit = True

    def conc_handler(request: httpx.Request) -> httpx.Response:
        nonlocal first_hit
        q = str(request.url)
        if "First" in q and first_hit:
            first_hit = False
            events.append("req1_429")
            return httpx.Response(429, headers={"Retry-After": "0.5"}, request=request)
        events.append("req1_ok" if "First" in q else "req2_ok")
        return httpx.Response(200, json={"artists": [{"id": "mb-x", "name": "First" if "First" in q else "Second"}]}, request=request)

    async def tracked_sleep(_s: float) -> None:
        events.append("sleep_start")
        await asyncio.sleep(0.02)
        events.append("sleep_end")

    mb_conc = MusicBrainzClient(min_interval=0.0, transport=httpx.MockTransport(conc_handler), sleep=tracked_sleep)
    try:
        r1, r2 = await asyncio.gather(
            mb_conc.resolve_artist_mbid("First"),
            mb_conc.resolve_artist_mbid("Second"),
        )
        assert r1 == "mb-x" and r2 == "mb-x"
        assert events.index("req1_429") < events.index("sleep_start") < events.index("sleep_end") < events.index("req2_ok")
    finally:
        await mb_conc.aclose()
