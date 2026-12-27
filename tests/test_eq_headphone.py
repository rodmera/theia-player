"""Unit and Textual pilot tests for headphone parametric EQ features."""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from ricekit.app import KitApp
from textual.widgets import OptionList

from theiaplayer import player as player_mod
from theiaplayer.eq_features import (
    EQ_PROFILES,
    EQ_PROFILE_ORDER,
    EqBand,
    EqProfile,
    EqStateStore,
    build_mpv_lavfi_af,
    get_eq_profile,
    next_eq_profile_id,
)
from theiaplayer.eq_modal import HeadphoneEqModal
from theiaplayer.player import NullPlayer, Player


class _HostApp(KitApp):
    """Minimal KitApp host registering ricekit theme tokens."""

    def on_mount(self) -> None:
        self.init_kit()


def _make_player_with_fake_mpv(monkeypatch, fake_mpv) -> Player:
    class _FakeMPVClass:
        def __init__(self, **_opts) -> None:
            self._inner = fake_mpv

        def property_observer(self, _name: str):
            def _dec(fn):
                return fn

            return _dec

        def event_callback(self, _name: str):
            def _dec(fn):
                return fn

            return _dec

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def __setattr__(self, name: str, value) -> None:
            if name == "_inner":
                object.__setattr__(self, name, value)
            else:
                setattr(self._inner, name, value)

    fake_mod = types.SimpleNamespace(
        MPV=_FakeMPVClass,
        MpvEventEndFile=types.SimpleNamespace(EOF=0, ERROR=1),
    )
    monkeypatch.setattr(player_mod, "_mpv", fake_mod, raising=False)
    return Player(on_position=lambda *_: None, on_track_end=lambda *_: None)


# ── EqBand & profiles ────────────────────────────────────────────────────────


def test_eq_band_validation():
    band = EqBand("PK", 1000.0, 2.5, 1.41)
    assert band.kind == "PK"
    with pytest.raises(ValueError):
        EqBand("INVALID", 1000.0, 0.0, 1.0)
    with pytest.raises(ValueError):
        EqBand("LSC", 0.0, 0.0, 0.70)
    with pytest.raises(ValueError):
        EqBand("HSC", 10000.0, 0.0, -1.0)


def test_profiles_definition_and_order():
    assert EQ_PROFILE_ORDER == ("off", "akg-k371", "soundcore-p40i")
    assert set(EQ_PROFILES.keys()) == set(EQ_PROFILE_ORDER)

    off = EQ_PROFILES["off"]
    assert off.short_label == "Off"
    assert off.preamp_db == 0.0
    assert off.bands == ()

    k371 = EQ_PROFILES["akg-k371"]
    assert k371.name == "AKG K371"
    assert k371.short_label == "AKG K371"
    assert k371.preamp_db == -5.6
    assert len(k371.bands) == 10
    assert "oratory1990" in k371.source
    assert k371.bands[0] == EqBand("LSC", 105.0, -2.7, 0.70)
    assert k371.bands[5] == EqBand("HSC", 10000.0, 2.4, 0.70)
    assert k371.bands[-1] == EqBand("PK", 2048.0, 0.5, 4.67)

    p40i = EQ_PROFILES["soundcore-p40i"]
    assert p40i.name == "Soundcore P40i"
    assert p40i.short_label == "P40i"
    assert p40i.preamp_db == -5.3
    assert len(p40i.bands) == 10
    assert "Rtings" in p40i.source
    assert p40i.bands[0] == EqBand("LSC", 105.0, 4.2, 0.70)
    assert p40i.bands[2] == EqBand("PK", 59.0, -15.3, 0.42)
    assert p40i.bands[5] == EqBand("HSC", 10000.0, -5.3, 0.70)
    assert p40i.bands[-1] == EqBand("PK", 8308.0, 2.6, 3.73)


def test_get_eq_profile_and_fallback():
    assert get_eq_profile("akg-k371").id == "akg-k371"
    assert get_eq_profile("soundcore-p40i").id == "soundcore-p40i"
    assert get_eq_profile("off").id == "off"
    assert get_eq_profile(None).id == "off"
    assert get_eq_profile("unknown-hp").id == "off"


def test_next_eq_profile_id_cycles():
    assert next_eq_profile_id("off") == "akg-k371"
    assert next_eq_profile_id("akg-k371") == "soundcore-p40i"
    assert next_eq_profile_id("soundcore-p40i") == "off"
    assert next_eq_profile_id(None) == "akg-k371"
    assert next_eq_profile_id("invalid") == "akg-k371"


# ── build_mpv_lavfi_af ───────────────────────────────────────────────────────


def test_build_mpv_lavfi_af_off_and_empty():
    assert build_mpv_lavfi_af(None) == ""
    assert build_mpv_lavfi_af(EQ_PROFILES["off"]) == ""
    empty = EqProfile(
        id="custom",
        name="Empty",
        short_label="Empty",
        source="test",
        preamp_db=-3.0,
        bands=(),
    )
    assert build_mpv_lavfi_af(empty) == ""


def test_build_mpv_lavfi_af_akg_k371():
    af = build_mpv_lavfi_af(EQ_PROFILES["akg-k371"])
    assert af.startswith("lavfi=[volume=-5.6dB,")
    assert af.endswith("]")
    stages = af[len("lavfi=[") : -1].split(",")
    assert len(stages) == 11
    assert stages[0] == "volume=-5.6dB"
    assert stages[1] == "lowshelf=f=105:t=q:w=0.70:g=-2.7"
    assert stages[2] == "equalizer=f=182:t=q:w=1.23:g=-2.3"
    assert stages[6] == "highshelf=f=10000:t=q:w=0.70:g=2.4"
    assert stages[-1] == "equalizer=f=2048:t=q:w=4.67:g=0.5"


def test_build_mpv_lavfi_af_soundcore_p40i():
    af = build_mpv_lavfi_af(EQ_PROFILES["soundcore-p40i"])
    assert af.startswith("lavfi=[volume=-5.3dB,")
    assert af.endswith("]")
    stages = af[len("lavfi=[") : -1].split(",")
    assert len(stages) == 11
    assert stages[0] == "volume=-5.3dB"
    assert stages[1] == "lowshelf=f=105:t=q:w=0.70:g=4.2"
    assert stages[3] == "equalizer=f=59:t=q:w=0.42:g=-15.3"
    assert stages[6] == "highshelf=f=10000:t=q:w=0.70:g=-5.3"
    assert stages[-1] == "equalizer=f=8308:t=q:w=3.73:g=2.6"


def test_build_mpv_lavfi_af_clamps_positive_preamp_first():
    prof = EqProfile(
        id="custom",
        name="Custom",
        short_label="Custom",
        source="test",
        preamp_db=4.5,
        bands=(EqBand("PK", 123.5, 2.0, 1.5),),
    )
    af = build_mpv_lavfi_af(prof)
    assert af == "lavfi=[volume=0.0dB,equalizer=f=123.5:t=q:w=1.50:g=2.0]"


# ── EqStateStore ─────────────────────────────────────────────────────────────


def test_eq_state_store_default_and_persist(tmp_path: Path):
    state_file = tmp_path / "eq_state.json"
    store = EqStateStore(state_file)
    assert store.get_profile_id() == "off"
    assert store.get_profile().id == "off"

    saved = store.set_profile_id("akg-k371")
    assert saved.id == "akg-k371"
    assert json.loads(state_file.read_text(encoding="utf-8")) == {"profile_id": "akg-k371"}
    assert not list(tmp_path.glob("*.tmp"))

    reloaded = EqStateStore(state_file)
    assert reloaded.get_profile_id() == "akg-k371"


def test_eq_state_store_corrupt_and_invalid(tmp_path: Path):
    state_file = tmp_path / "eq_state.json"

    state_file.write_text("{not valid json", encoding="utf-8")
    assert EqStateStore(state_file).get_profile_id() == "off"

    state_file.write_text('["not", "a", "dict"]', encoding="utf-8")
    assert EqStateStore(state_file).get_profile_id() == "off"

    state_file.write_text(json.dumps({"profile_id": "nonexistent"}), encoding="utf-8")
    assert EqStateStore(state_file).get_profile_id() == "off"

    store = EqStateStore(state_file)
    assert store.set_profile_id("bogus").id == "off"
    assert json.loads(state_file.read_text(encoding="utf-8")) == {"profile_id": "off"}


def test_eq_state_store_cycle(tmp_path: Path):
    state_file = tmp_path / "eq_state.json"
    store = EqStateStore(state_file)
    assert store.cycle_profile().id == "akg-k371"
    assert store.cycle_profile().id == "soundcore-p40i"
    assert store.cycle_profile().id == "off"
    assert EqStateStore(state_file).get_profile_id() == "off"


# ── Player & NullPlayer audio filters ────────────────────────────────────────


def test_null_player_audio_filters():
    p = NullPlayer()
    assert p.get_audio_filters() == ""
    af = build_mpv_lavfi_af(EQ_PROFILES["akg-k371"])
    assert p.set_audio_filters(af) is True
    assert p.get_audio_filters() == af
    assert p.set_audio_filters("") is True
    assert p.get_audio_filters() == ""


def test_player_audio_filters_success_and_error(monkeypatch):
    class _FakeMPV:
        def __init__(self) -> None:
            self.fail = False
            self.af = ""

        @property
        def af(self) -> str:
            return self._af

        @af.setter
        def af(self, value: str) -> None:
            if self.fail:
                raise RuntimeError("mpv rejected af")
            self._af = value

    fake = _FakeMPV()
    p = _make_player_with_fake_mpv(monkeypatch, fake)
    assert p.get_audio_filters() == ""

    af = build_mpv_lavfi_af(EQ_PROFILES["soundcore-p40i"])
    assert p.set_audio_filters(af) is True
    assert p.get_audio_filters() == af
    assert fake.af == af

    fake.fail = True
    assert p.set_audio_filters("lavfi=[bad]") is False
    assert p.get_audio_filters() == af


# ── HeadphoneEqModal pilot tests ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_headphone_eq_modal_renders_profiles_and_active_badge():
    app = _HostApp()
    async with app.run_test(size=(90, 24)) as pilot:
        modal = HeadphoneEqModal(active_profile_id="akg-k371")
        await app.push_screen(modal)
        await pilot.pause()

        ol = modal.query_one("#eq-hp-list", OptionList)
        assert ol.option_count == 3
        assert ol.highlighted == 1

        rendered = [str(ol.get_option_at_index(i).prompt) for i in range(3)]
        assert "[ACTIVO]" not in rendered[0]
        assert "[ACTIVO]" in rendered[1]
        assert "-5.6 dB" in rendered[1]
        assert "10 bandas" in rendered[1]
        assert "oratory1990" in rendered[1]
        assert "[ACTIVO]" not in rendered[2]
        assert "-5.3 dB" in rendered[2]
        assert "Rtings" in rendered[2]


@pytest.mark.asyncio
async def test_headphone_eq_modal_select_akg_k371():
    results: list[str | None] = []
    app = _HostApp()
    async with app.run_test(size=(90, 24)) as pilot:
        await app.push_screen(HeadphoneEqModal("off"), callback=results.append)
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
    assert results == ["akg-k371"]


@pytest.mark.asyncio
async def test_headphone_eq_modal_select_soundcore_p40i():
    results: list[str | None] = []
    app = _HostApp()
    async with app.run_test(size=(90, 24)) as pilot:
        await app.push_screen(HeadphoneEqModal("off"), callback=results.append)
        await pilot.pause()
        await pilot.press("down", "down", "enter")
        await pilot.pause()
    assert results == ["soundcore-p40i"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("current", "expected"),
    [("off", "akg-k371"), ("akg-k371", "soundcore-p40i"), ("soundcore-p40i", "off")],
)
async def test_headphone_eq_modal_cycle_key(current: str, expected: str):
    results: list[str | None] = []
    app = _HostApp()
    async with app.run_test(size=(90, 24)) as pilot:
        await app.push_screen(HeadphoneEqModal(current), callback=results.append)
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
    assert results == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["escape", "q"])
async def test_headphone_eq_modal_cancel_keys(key: str):
    results: list[str | None] = []
    app = _HostApp()
    async with app.run_test(size=(90, 24)) as pilot:
        await app.push_screen(HeadphoneEqModal("akg-k371"), callback=results.append)
        await pilot.pause()
        await pilot.press(key)
        await pilot.pause()
    assert results == [None]


def test_eq_band_rejects_non_finite_values():
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            EqBand("PK", bad, 0.0, 1.0)
        with pytest.raises(ValueError):
            EqBand("PK", 1000.0, bad, 1.0)
        with pytest.raises(ValueError):
            EqBand("PK", 1000.0, 0.0, bad)


def test_eq_state_store_concurrent_writes(tmp_path: Path):
    from concurrent.futures import ThreadPoolExecutor

    state_file = tmp_path / "eq_state.json"
    profiles = ["off", "akg-k371", "soundcore-p40i"] * 12

    def _worker(pid: str) -> str:
        return EqStateStore(state_file).set_profile_id(pid).id

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, profiles))
    assert len(results) == len(profiles)
    final_id = EqStateStore(state_file).get_profile_id()
    assert final_id in {"off", "akg-k371", "soundcore-p40i"}
    assert not list(tmp_path.glob("*.tmp"))
