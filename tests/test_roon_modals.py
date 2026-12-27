"""Unit and Textual pilot tests for the 6 Roon-inspired modals."""

from __future__ import annotations

import pytest
from ricekit.app import KitApp
from textual.widgets import Checkbox, Input, OptionList, Select, Static

from theiaplayer.roon_modals import (
    AlbumTagsModal,
    CreditsExplorerModal,
    FocusModal,
    ListeningStatsModal,
    SignalPathModal,
    SpotlightModal,
    _bar,
    _dedupe,
    _fmt,
    _norm_stat,
)


class _HostApp(KitApp):
    """Minimal KitApp host registering ricekit theme tokens."""

    def on_mount(self) -> None:
        self.init_kit()


def _render_plain(widget: Static) -> str:
    return str(widget.render())


def test_shared_helpers():
    assert _fmt(["A", " ", "B"]) == "A, B"
    assert _fmt({"k": "v"}) == "k: v"
    assert _fmt(None) == ""
    assert _dedupe(["Jazz", "jazz", "  Rock ", "", "ROCK"]) == ["Jazz", "Rock"]
    assert _norm_stat({"name": "Miles", "plays": 42}, ("name",)) == ("Miles", 42)
    assert _norm_stat(("Coltrane", "10"), ("name",)) == ("Coltrane", 10)
    assert _norm_stat("Solo", ("name",)) == ("Solo", 0)
    assert _norm_stat({"name": "Bad", "plays": "abc"}, ("name",)) == ("Bad", 0)
    assert _norm_stat({"name": "Nil", "plays": None}, ("name",)) == ("Nil", 0)
    assert _norm_stat(("Pair", "nope"), ("name",)) == ("Pair", 0)
    assert _norm_stat(("PairNil", None), ("name",)) == ("PairNil", 0)
    assert _norm_stat(None, ("name",)) == ("None", 0)
    assert len(_bar(10, 10, 16)) == 16
    assert _bar(0, 10, 16) == ""
    assert _bar(0, 0, 16) == ""


@pytest.mark.asyncio
async def test_spotlight_renders_credits_booklet_and_goto_artist():
    results: list[dict | None] = []
    collabs = [{"artist_id": f"ar-{i}", "name": f"Collab {i}", "role": "bass"} for i in range(1, 12)]
    collabs.insert(0, {"artist_id": "", "name": "Invalid"})
    album = {"name": "Kind of Blue", "artist": "Miles Davis", "year": 1959, "label": "Columbia", "genre": "Jazz"}
    sp = {
        "composers": ["Miles Davis", "Bill Evans"],
        "producer": "Teo Macero",
        "key_musicians": ["John Coltrane", "Cannonball Adderley"],
        "trivia": "Recorded in two sessions at 30th Street Studio.",
        "booklet_notes": "\n".join(f"Liner paragraph line {i}" for i in range(1, 45)),
    }
    app = _HostApp()
    async with app.run_test(size=(90, 26)) as pilot:
        modal = SpotlightModal(album, sp, collaborators=collabs)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()

        text = _render_plain(modal.query_one("#spotlight-content", Static))
        for expected in ("Kind of Blue", "Miles Davis", "1959", "Columbia", "Jazz", "Bill Evans", "Teo Macero", "John Coltrane", "30th Street Studio", "Liner paragraph line 44"):
            assert expected in text
        assert modal.query_one("#spotlight-collaborators", OptionList).option_count == 9

        await pilot.press("j", "j", "pagedown")
        await pilot.pause()
        await pilot.press("1")
        await pilot.pause()

    assert results == [{"action": "goto_artist", "artist_id": "ar-1", "artist_name": "Collab 1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["escape", "q", "C"])
async def test_spotlight_close_keys(key: str):
    results: list = []
    app = _HostApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.push_screen(SpotlightModal({"name": "Test"}, {}), callback=results.append)
        await pilot.pause()
        await pilot.press(key)
        await pilot.pause()
    assert results == [None]


@pytest.mark.asyncio
async def test_spotlight_collaborator_option_select():
    results: list = []
    collabs = [{"artist_id": "a1", "name": "Bill Evans"}, {"artist_id": "a2", "name": "Paul Chambers"}]
    app = _HostApp()
    async with app.run_test(size=(80, 24)) as pilot:
        modal = SpotlightModal({"name": "Album"}, {}, collaborators=collabs)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()
        ol = modal.query_one("#spotlight-collaborators", OptionList)
        ol.focus()
        await pilot.press("down", "enter")
        await pilot.pause()
    assert results == [{"action": "goto_artist", "artist_id": "a2", "artist_name": "Paul Chambers"}]


@pytest.mark.asyncio
async def test_spotlight_out_of_range_digit_and_empty_collaborators():
    results: list = []
    app = _HostApp()
    async with app.run_test(size=(80, 24)) as pilot:
        modal = SpotlightModal({"name": "Solo"}, {}, collaborators=[])
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()
        await pilot.press("1", "9")
        await pilot.pause()
        assert results == []
        await pilot.press("escape")
        await pilot.pause()
    assert results == [None]

    results.clear()
    app2 = _HostApp()
    async with app2.run_test(size=(80, 24)) as pilot:
        modal = SpotlightModal({"name": "Duo"}, {}, collaborators=[{"artist_id": "a1", "name": "Bill"}])
        await app2.push_screen(modal, callback=results.append)
        await pilot.pause()
        await pilot.press("2", "9")
        await pilot.pause()
        assert results == []
        await pilot.press("escape")
        await pilot.pause()
    assert results == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize("close_key", ["escape", "q", "I"])
async def test_listening_stats_renders_and_closes(close_key: str):
    results: list = []
    stats = {
        "total_songs": 1234,
        "total_albums": 99,
        "total_artists": 42,
        "total_plays": 5678,
        "starred_count": 77,
        "unplayed_count": 15,
        "top_artists": [{"name": "Miles Davis", "plays": 120}, ("Bill Evans", 80)],
        "top_albums": [{"name": "Bitches Brew", "artist": "Miles Davis", "plays": 40}],
        "top_genres": [{"genre": "Jazz", "count": 500}],
    }
    app = _HostApp()
    async with app.run_test(size=(80, 26)) as pilot:
        modal = ListeningStatsModal(stats)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()
        text = _render_plain(modal.query_one("#stats-content", Static))
        for expected in ("1,234", "99", "42", "5,678", "77", "15", "Miles Davis", "Bill Evans", "Bitches Brew", "Jazz"):
            assert expected in text
        await pilot.press(close_key)
        await pilot.pause()
    assert results == [None]


@pytest.mark.asyncio
async def test_listening_stats_empty_library():
    stats = {
        "total_songs": 0,
        "total_albums": 0,
        "total_artists": 0,
        "total_plays": 0,
        "starred_count": 0,
        "unplayed_count": 0,
        "top_artists": [],
        "top_albums": [],
        "top_genres": [],
    }
    app = _HostApp()
    async with app.run_test(size=(80, 26)) as pilot:
        modal = ListeningStatsModal(stats)
        await app.push_screen(modal)
        await pilot.pause()
        text = _render_plain(modal.query_one("#stats-content", Static))
        assert "Canciones" in text
        assert "0" in text
        assert "Top Artistas" not in text
        assert "Top Álbumes" not in text
        assert "Top Géneros" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("close_key", ["escape", "q", "Y"])
async def test_signal_path_renders_chain_and_closes(close_key: str):
    results: list = []
    info = {
        "format": "flac",
        "bitrate": 980,
        "sample_rate": 96000,
        "bit_depth": 24,
        "replaygain_mode": "album",
        "replaygain_preamp": -1.5,
        "replaygain_fallback": -3.0,
        "replaygain_applied": True,
        "gapless": True,
        "audio_driver": "pipewire",
        "audio_device": "DAC USB",
        "audio_exclusive": True,
        "audio_exclusive_note": "Directo al hardware",
    }
    app = _HostApp()
    async with app.run_test(size=(80, 26)) as pilot:
        modal = SignalPathModal(info)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()
        text = _render_plain(modal.query_one("#signal-content", Static))
        for expected in ("1. ORIGEN", "2. REPLAYGAIN", "3. DRIVER / GAPLESS", "4. SALIDA", "FLAC", "980 kbps", "96.0 kHz", "24-bit", "album", "-1.5 dB", "-3.0 dB", "Sí", "pipewire", "Activo", "DAC USB", "Exclusivo", "Directo al hardware", "↓"):
            assert expected in text
        assert "Esc / q / Y cerrar" in _render_plain(modal.query_one("#signal-footer", Static))
        await pilot.press(close_key)
        await pilot.pause()
    assert results == [None]


@pytest.mark.asyncio
async def test_signal_path_none_fields_and_ignores_G():
    results: list = []
    info = {
        "format": None,
        "source_format": None,
        "bitrate": None,
        "sample_rate": None,
        "bit_depth": None,
        "replaygain_preamp": None,
        "replaygain_fallback": None,
        "replaygain_applied": None,
        "gapless": None,
        "audio_exclusive_note": None,
        "status_note": None,
    }
    app = _HostApp()
    async with app.run_test(size=(80, 26)) as pilot:
        modal = SignalPathModal(info)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()
        text = _render_plain(modal.query_one("#signal-content", Static))
        assert "DESCONOCIDO" in text
        assert "Estado" not in text
        await pilot.press("G")
        await pilot.pause()
        assert results == []
        await pilot.press("Y")
        await pilot.pause()
    assert results == [None]


@pytest.mark.asyncio
async def test_focus_modal_no_hires_apply_clear_and_cancel():
    results: list = []
    app = _HostApp()
    async with app.run_test(size=(80, 28)) as pilot:
        modal = FocusModal(
            genres=["Jazz", "Rock"],
            decades=["1960s", "1970s"],
            available_tags=["Favorito-Noche", "Vinilo"],
            current={"decade": "1960s", "genre": "Jazz", "min_plays": 3, "starred_only": True, "tag": "Vinilo"},
        )
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()

        all_text = " ".join(_render_plain(s) for s in modal.query(Static)).lower()
        assert "hi-res" not in all_text
        assert "lossless" not in all_text
        assert "bitrate" not in all_text

        await pilot.press("ctrl+s")
        await pilot.pause()
        assert results[-1] == {"decade": "1960s", "genre": "Jazz", "min_plays": 3, "starred_only": True, "tag": "Vinilo"}

        # Toggle unplayed_only -> clears min_plays, then min_plays > 0 -> clears unplayed_only
        modal2 = FocusModal(["Jazz"], ["1970s"], ["Vinilo"], current={"min_plays": 5})
        await app.push_screen(modal2, callback=results.append)
        await pilot.pause()
        modal2.query_one("#focus-unplayed", Checkbox).value = True
        await pilot.pause()
        assert modal2.query_one("#focus-min-plays", Select).value == 0
        modal2.query_one("#focus-min-plays", Select).value = 10
        await pilot.pause()
        assert modal2.query_one("#focus-unplayed", Checkbox).value is False
        await pilot.press("enter")
        await pilot.pause()
        assert results[-1] == {"min_plays": 10}

        # Clear with 'c': must ask confirmation first (Esc / n cancel keep filters & modal open; s / Enter confirm)
        modal3 = FocusModal(["Jazz"], ["1970s"], ["Vinilo"], current={"genre": "Jazz", "decade": "1970s"})
        await app.push_screen(modal3, callback=results.append)
        await pilot.pause()
        prev_len = len(results)
        await pilot.press("c")
        await pilot.pause()
        assert app.screen.__class__.__name__ == "ConfirmClearFiltersModal"
        await pilot.press("n")
        await pilot.pause()
        assert app.screen is modal3
        assert len(results) == prev_len
        assert modal3.query_one("#focus-genre").value == "Jazz"
        assert modal3.query_one("#focus-decade").value == "1970s"

        await pilot.press("c")
        await pilot.pause()
        assert app.screen.__class__.__name__ == "ConfirmClearFiltersModal"
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is modal3
        assert len(results) == prev_len
        assert modal3.query_one("#focus-genre").value == "Jazz"

        await pilot.press("c")
        await pilot.pause()
        await pilot.press("s")
        await pilot.pause()
        assert results[-1] == {}

        # Also confirm with Enter (initial focus on #confirm-clear-yes) and verify list length + modal closed
        modal3b = FocusModal(["Jazz"], ["1970s"], ["Vinilo"], current={"genre": "Jazz"})
        await app.push_screen(modal3b, callback=results.append)
        await pilot.pause()
        prev_len_b = len(results)
        await pilot.press("c")
        await pilot.pause()
        assert app.screen.__class__.__name__ == "ConfirmClearFiltersModal"
        await pilot.press("enter")
        await pilot.pause()
        assert len(results) == prev_len_b + 1
        assert results[-1] == {}
        assert app.screen is not modal3b

        # Verify uppercase N cancels and button clicks work
        modal3c = FocusModal(["Jazz"], ["1970s"], ["Vinilo"], current={"genre": "Jazz"})
        await app.push_screen(modal3c, callback=results.append)
        await pilot.pause()
        prev_len_c = len(results)
        await pilot.press("c")
        await pilot.pause()
        await pilot.press("N")
        await pilot.pause()
        assert app.screen is modal3c
        assert len(results) == prev_len_c
        await pilot.press("c")
        await pilot.pause()
        await pilot.click("#confirm-clear-no")
        await pilot.pause()
        assert app.screen is modal3c
        assert len(results) == prev_len_c
        await pilot.press("c")
        await pilot.pause()
        await pilot.click("#confirm-clear-yes")
        await pilot.pause()
        assert len(results) == prev_len_c + 1
        assert results[-1] == {}
        assert app.screen is not modal3c

        # Cancel with escape
        modal4 = FocusModal(["Jazz"], [], [])
        await app.push_screen(modal4, callback=results.append)
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert results[-1] is None


@pytest.mark.asyncio
async def test_credits_explorer_filter_back_and_select_album():
    results: list = []
    index = {
        "Teo Macero": {
            "roles": ["productor"],
            "albums": [
                {"album_id": "al-1", "album": "Bitches Brew", "artist": "Miles Davis", "year": 1970},
                {"album_id": "al-2", "album": "Kind of Blue", "artist": "Miles Davis", "year": 1959},
            ],
        },
        "Nigel Godrich": {
            "roles": ["productor", "ingeniero"],
            "albums": [{"album_id": "al-3", "album": "OK Computer", "artist": "Radiohead", "year": 1997}],
        },
    }
    app = _HostApp()
    async with app.run_test(size=(84, 26)) as pilot:
        modal = CreditsExplorerModal(index)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()

        ol = modal.query_one("#credits-list", OptionList)
        assert ol.option_count == 2

        search = modal.query_one("#credits-search", Input)
        search.value = "macero"
        await pilot.pause()
        assert ol.option_count == 1

        # Open albums of Teo Macero
        await pilot.press("enter")
        await pilot.pause()
        assert ol.option_count == 2

        # Esc goes back to people list preserving query
        await pilot.press("escape")
        await pilot.pause()
        assert search.value == "macero"
        assert ol.option_count == 1

        # Open Teo Macero again and select second album (Kind of Blue, 1959)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        assert results == [{"action": "open_album", "album_id": "al-2", "album": "Kind of Blue"}]

        # Esc on people mode closes with None
        modal2 = CreditsExplorerModal(index)
        await app.push_screen(modal2, callback=results.append)
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert results[-1] is None


@pytest.mark.asyncio
async def test_credits_explorer_diacritics_real_name_and_empty_index():
    results: list = []
    index = {
        "tomas perez": {
            "name": "Tomás Pérez",
            "roles": ["músico"],
            "albums": [{"album_id": "al-9", "album": "Canción Nocturna", "artist": "Trío", "year": 2021}],
        }
    }
    app = _HostApp()
    async with app.run_test(size=(84, 26)) as pilot:
        modal = CreditsExplorerModal(index)
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()

        search = modal.query_one("#credits-search", Input)
        ol = modal.query_one("#credits-list", OptionList)
        search.value = "Tomás"
        await pilot.pause()
        assert ol.option_count == 1
        assert "Tomás Pérez" in str(ol.get_option_at_index(0).prompt)
        assert "tomas perez" not in str(ol.get_option_at_index(0).prompt)

        await pilot.press("enter")
        await pilot.pause()
        assert "Tomás Pérez" in _render_plain(modal.query_one("#credits-title", Static))

        # Empty index + Enter does not error or dismiss
        modal_empty = CreditsExplorerModal({})
        await app.push_screen(modal_empty, callback=results.append)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert results == []
        await pilot.press("escape")
        await pilot.pause()
        assert results == [None]


@pytest.mark.asyncio
async def test_album_tags_add_toggle_save_and_cancel():
    results: list = []
    app = _HostApp()
    async with app.run_test(size=(80, 26)) as pilot:
        modal = AlbumTagsModal("In Rainbows", ["Favorito"], ["Favorito", "Noche", "Vinilo"])
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()

        # Add a new tag and attempt duplicate with different casing
        inp = modal.query_one("#tags-input", Input)
        inp.value = "Atmosfera"
        await pilot.press("enter")
        await pilot.pause()
        inp.value = "favorito"
        await pilot.press("enter")
        await pilot.pause()

        # Toggle 'Favorito' off and 'Noche' on via OptionList
        ol = modal.query_one("#tags-list", OptionList)
        ol.focus()
        await pilot.press("space")
        await pilot.press("down", "space")
        await pilot.pause()

        await pilot.press("ctrl+s")
        await pilot.pause()
        assert results[-1] == ["Atmosfera", "Noche"]

        # Cancel returns None
        modal2 = AlbumTagsModal("Kid A", ["Noche"], ["Noche"])
        await app.push_screen(modal2, callback=results.append)
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert results[-1] is None


@pytest.mark.asyncio
async def test_focus_modal_handles_case_and_whitespace_mismatch_in_current():
    results: list[dict | None] = []
    app = _HostApp()
    async with app.run_test(size=(84, 30)) as pilot:
        modal = FocusModal(
            genres=["Rock", "Jazz"],
            decades=["1980s", "1990s"],
            available_tags=["Chill", "Noche"],
            current={"genre": " rock ", "decade": "1980S", "tag": " chill "},
        )
        await app.push_screen(modal, callback=results.append)
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()
    assert results == [{"decade": "1980s", "genre": "Rock", "tag": "Chill"}]
