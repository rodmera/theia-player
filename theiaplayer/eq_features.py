"""Headphone parametric EQ profiles, mpv lavfi builder, and atomic state store.

Verified AutoEq parametric EQ profiles (10-band, fixed preamp for headroom):
- AKG K371: AutoEq / oratory1990 (over-ear) — https://github.com/jaakkopasanen/AutoEq
- Soundcore P40i: AutoEq / Rtings (Brüel & Kjær 5128 in-ear) — https://github.com/jaakkopasanen/AutoEq

Preamp gain is always clamped to ``<= 0.0 dB`` and placed first in the ffmpeg
``lavfi`` filter chain to avoid digital clipping alongside ReplayGain.
"""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_log = logging.getLogger(__name__)

VALID_BAND_KINDS: frozenset[str] = frozenset({"LSC", "PK", "HSC"})

_LAVFI_FILTER_MAP: dict[str, str] = {
    "LSC": "lowshelf",
    "PK": "equalizer",
    "HSC": "highshelf",
}

DEFAULT_EQ_STATE_FILE = Path.home() / ".local/share/theia-player/eq_state.json"

__all__ = [
    "DEFAULT_EQ_STATE_FILE",
    "EQ_PROFILES",
    "EQ_PROFILE_ORDER",
    "EqBand",
    "EqProfile",
    "EqStateStore",
    "VALID_BAND_KINDS",
    "build_mpv_lavfi_af",
    "get_eq_profile",
    "next_eq_profile_id",
]


@dataclass(frozen=True)
class EqBand:
    """Single parametric EQ filter band."""

    kind: str
    freq_hz: float
    gain_db: float
    q: float

    def __post_init__(self) -> None:
        if self.kind not in VALID_BAND_KINDS:
            raise ValueError(
                f"Invalid EQ band kind {self.kind!r}; expected one of {sorted(VALID_BAND_KINDS)}"
            )
        if not math.isfinite(self.freq_hz) or self.freq_hz <= 0:
            raise ValueError(f"EQ band frequency must be positive and finite, got {self.freq_hz}")
        if not math.isfinite(self.gain_db):
            raise ValueError(f"EQ band gain must be finite, got {self.gain_db}")
        if not math.isfinite(self.q) or self.q <= 0:
            raise ValueError(f"EQ band Q factor must be positive and finite, got {self.q}")


@dataclass(frozen=True)
class EqProfile:
    """Complete parametric EQ profile for a headphone model."""

    id: str
    name: str
    short_label: str
    source: str
    preamp_db: float
    bands: tuple[EqBand, ...]


EQ_PROFILES: dict[str, EqProfile] = {
    "off": EqProfile(
        id="off",
        name="Apagado",
        short_label="Off",
        source="Sin ecualización",
        preamp_db=0.0,
        bands=(),
    ),
    "akg-k371": EqProfile(
        id="akg-k371",
        name="AKG K371",
        short_label="AKG K371",
        source="AutoEq / oratory1990 (over-ear) — jaakkopasanen/AutoEq",
        preamp_db=-5.6,
        bands=(
            EqBand("LSC", 105.0, -2.7, 0.70),
            EqBand("PK", 182.0, -2.3, 1.23),
            EqBand("PK", 4038.0, 5.0, 3.60),
            EqBand("PK", 67.0, 3.1, 1.41),
            EqBand("PK", 1066.0, -0.8, 2.57),
            EqBand("HSC", 10000.0, 2.4, 0.70),
            EqBand("PK", 5564.0, -1.6, 3.89),
            EqBand("PK", 4232.0, 0.9, 5.03),
            EqBand("PK", 524.0, 0.3, 1.66),
            EqBand("PK", 2048.0, 0.5, 4.67),
        ),
    ),
    "soundcore-p40i": EqProfile(
        id="soundcore-p40i",
        name="Soundcore P40i",
        short_label="P40i",
        source="AutoEq / Rtings (Brüel & Kjær 5128 in-ear) — jaakkopasanen/AutoEq",
        preamp_db=-5.3,
        bands=(
            EqBand("LSC", 105.0, 4.2, 0.70),
            EqBand("PK", 550.0, 5.5, 0.94),
            EqBand("PK", 59.0, -15.3, 0.42),
            EqBand("PK", 7591.0, -6.8, 0.90),
            EqBand("PK", 202.0, 8.7, 1.17),
            EqBand("HSC", 10000.0, -5.3, 0.70),
            EqBand("PK", 2118.0, -2.5, 1.14),
            EqBand("PK", 3840.0, 3.0, 2.78),
            EqBand("PK", 957.0, 1.5, 2.43),
            EqBand("PK", 8308.0, 2.6, 3.73),
        ),
    ),
}

EQ_PROFILE_ORDER: tuple[str, ...] = ("off", "akg-k371", "soundcore-p40i")


def get_eq_profile(profile_id: str | None) -> EqProfile:
    """Return the matching EqProfile, falling back to ``off`` if unknown or None."""
    if isinstance(profile_id, str) and profile_id in EQ_PROFILES:
        return EQ_PROFILES[profile_id]
    return EQ_PROFILES["off"]


def next_eq_profile_id(current_id: str | None) -> str:
    """Return the next profile id in ``EQ_PROFILE_ORDER`` (wrapping around)."""
    resolved = get_eq_profile(current_id).id
    idx = EQ_PROFILE_ORDER.index(resolved)
    return EQ_PROFILE_ORDER[(idx + 1) % len(EQ_PROFILE_ORDER)]


def _fmt_freq(freq_hz: float) -> str:
    return str(int(freq_hz)) if float(freq_hz).is_integer() else f"{freq_hz:g}"


def build_mpv_lavfi_af(profile: EqProfile | None) -> str:
    """Build an mpv ``lavfi=[...]`` audio filter string for the given profile.

    Returns ``""`` when ``profile`` is ``None``, ``off``, or has no bands.
    The preamp is clamped to ``<= 0.0 dB`` and placed first to prevent clipping.
    """
    if profile is None or profile.id == "off" or not profile.bands:
        return ""
    preamp = min(0.0, float(profile.preamp_db))
    if preamp == 0.0:
        preamp = 0.0  # avoid "-0.0dB"
    filters = [f"volume={preamp:.1f}dB"]
    for band in profile.bands:
        fname = _LAVFI_FILTER_MAP[band.kind]
        filters.append(
            f"{fname}=f={_fmt_freq(band.freq_hz)}:t=q:w={band.q:.2f}:g={band.gain_db:.1f}"
        )
    return f"lavfi=[{','.join(filters)}]"


class EqStateStore:
    """Atomic local JSON store persisting the active headphone EQ profile id."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_EQ_STATE_FILE
        self._profile_id: str = self._load()

    def _load(self) -> str:
        if not self.path.exists():
            return "off"
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            _log.warning("eq_state.json ilegible o corrupto (%s): %s", self.path, exc)
            return "off"
        if not isinstance(raw, dict):
            _log.warning("eq_state.json debe ser un objeto JSON (%s)", self.path)
            return "off"
        return get_eq_profile(raw.get("profile_id")).id

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(f"{self.path.name}.lock")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _save(self, profile_id: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"profile_id": profile_id}
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        replaced = False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            replaced = True
        finally:
            if not replaced:
                tmp_path.unlink(missing_ok=True)

    def get_profile_id(self) -> str:
        return self._profile_id

    def get_profile(self) -> EqProfile:
        return get_eq_profile(self._profile_id)

    def set_profile_id(self, profile_id: str) -> EqProfile:
        profile = get_eq_profile(profile_id)
        with self._file_lock():
            self._save(profile.id)
            self._profile_id = profile.id
        return profile

    def cycle_profile(self) -> EqProfile:
        with self._file_lock():
            current = self._load()
            nxt = get_eq_profile(next_eq_profile_id(current))
            self._save(nxt.id)
            self._profile_id = nxt.id
        return nxt
