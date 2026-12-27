"""Tests for SubsonicClient.get_artist_info2 and pyproject google-genai dependency."""

from __future__ import annotations

import tomllib
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from theiaplayer.api import SubsonicClient, SubsonicError

_EMPTY_INFO = {
    "biography": "",
    "similar_artists": [],
    "last_fm_url": "",
    "large_image_url": "",
}


@pytest_asyncio.fixture
async def make_client(tmp_path):
    clients: list[SubsonicClient] = []

    def _build(handler) -> SubsonicClient:
        c = SubsonicClient(
            server="https://navidrome.test",
            username="rodmera",
            token="tok",
            salt="salt",
            art_dir=tmp_path / "art",
        )
        c._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(c)
        return c

    yield _build

    for c in clients:
        await c.close()


@pytest.mark.asyncio
async def test_get_artist_info2_full_cleans_html_and_extracts_fields(make_client):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "artistInfo2": {
                        "biography": (
                            "<b>Radiohead</b> are an English rock &amp; art band. "
                            '<a href="https://www.last.fm/music/Radiohead">'
                            "Read more on Last.fm</a>."
                        ),
                        "lastFmUrl": "https://www.last.fm/music/Radiohead",
                        "largeImageUrl": "https://img.test/radiohead.jpg",
                        "similarArtist": [
                            {"id": "a2", "name": "Atoms for Peace"},
                            {"id": "a3", "name": "The Smile"},
                        ],
                    },
                }
            },
        )

    client = make_client(handler)
    info = await client.get_artist_info2("a1", count=8)

    assert "/rest/getArtistInfo2" in str(captured[0].url)
    assert captured[0].url.params["id"] == "a1"
    assert captured[0].url.params["count"] == "8"
    assert info["biography"] == "Radiohead are an English rock & art band."
    assert "<a" not in info["biography"]
    assert "Read more on Last.fm" not in info["biography"]
    assert info["last_fm_url"] == "https://www.last.fm/music/Radiohead"
    assert info["large_image_url"] == "https://img.test/radiohead.jpg"
    assert info["similar_artists"] == [
        {"id": "a2", "name": "Atoms for Peace"},
        {"id": "a3", "name": "The Smile"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"artistInfo2": {}}])
async def test_get_artist_info2_empty_response(make_client, body):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"subsonic-response": {"status": "ok", **body}})

    client = make_client(handler)
    assert await client.get_artist_info2("a1") == _EMPTY_INFO


@pytest.mark.asyncio
async def test_get_artist_info2_subsonic_error_degrades_cleanly(make_client):
    client = make_client(lambda _req: httpx.Response(200, json={}))

    async def boom(*_args, **_kwargs):
        raise SubsonicError("not found")

    client._get = boom  # type: ignore[method-assign]
    assert await client.get_artist_info2("missing") == _EMPTY_INFO


@pytest.mark.asyncio
async def test_get_artist_info2_http_error_degrades_cleanly(make_client):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down", request=request)

    client = make_client(handler)
    assert await client.get_artist_info2("a1") == _EMPTY_INFO


@pytest.mark.asyncio
async def test_get_artist_info2_timeout_degrades_cleanly(make_client):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out", request=request)

    client = make_client(handler)
    assert await client.get_artist_info2("a1") == _EMPTY_INFO


@pytest.mark.asyncio
async def test_get_artist_info2_preserves_links_and_breaks_and_single_similar(make_client):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "artistInfo2": {
                        "biography": (
                            'Formed in <a href="https://en.test/oxford">Oxford</a> '
                            'in 1985.<br>Signed to <a href="https://en.test/emi">EMI</a>. '
                            "<p>First line</p><p>Second line</p> "
                            '<a href="https://www.last.fm/music/Radiohead">'
                            "Read more on Last.fm</a>."
                        ),
                        "similarArtist": {"id": "a2", "name": "Atoms for Peace"},
                        "lastFmUrl": "https://www.last.fm/music/Radiohead",
                        "largeImageUrl": "https://img.test/radiohead.jpg",
                    },
                }
            },
        )

    client = make_client(handler)
    info = await client.get_artist_info2("a1")

    assert info["biography"] == "Formed in Oxford in 1985. Signed to EMI. First line Second line"
    assert "Read more on Last.fm" not in info["biography"]
    assert "<br" not in info["biography"]
    assert "<a" not in info["biography"]
    assert info["similar_artists"] == [{"id": "a2", "name": "Atoms for Peace"}]


@pytest.mark.asyncio
async def test_get_artist_info2_non_string_fields_degrade_safely(make_client):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "artistInfo2": {
                        "biography": 123,
                        "similarArtist": ["bad", {"id": "a9", "name": "Valid"}],
                        "lastFmUrl": {"url": "nope"},
                        "largeImageUrl": 456,
                    },
                }
            },
        )

    client = make_client(handler)
    info = await client.get_artist_info2("a1")

    assert info == {
        "biography": "",
        "similar_artists": [{"id": "a9", "name": "Valid"}],
        "last_fm_url": "",
        "large_image_url": "",
    }


def test_pyproject_declares_google_genai_dependency():
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    assert "google-genai>=2.0" in deps
