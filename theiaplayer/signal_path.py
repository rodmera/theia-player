"""Signal Path inspection helper (format, ReplayGain, EQ, gapless, output)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from .credits_features import _attr
from .models import Song
from .player import choose_audio_driver, resolve_audio_exclusive


def build_signal_path_info(
    song: Song | None,
    player: Any,
    pcfg: Mapping[str, Any] | None,
    *,
    album_rg_db: str = "",
    eq_profile: Any = None,
) -> dict[str, Any]:
    """Build structured playback Signal Path info for the active track."""
    cfg = pcfg or {}
    raw_sr = _attr(song, "sampling_rate", None) if song is not None else None
    if raw_sr is None and song is not None:
        raw_sr = _attr(song, "sample_rate", None)
    raw_bd = _attr(song, "bit_depth", None) if song is not None else None

    rg_mode = str(cfg.get("replaygain", "album") or "no").strip().casefold()
    try:
        rg_preamp = float(cfg.get("replaygain_preamp", 0.0) or 0.0)
    except (TypeError, ValueError):
        rg_preamp = 0.0
    try:
        rg_fallback = float(cfg.get("replaygain_fallback", -6.0) or -6.0)
    except (TypeError, ValueError):
        rg_fallback = -6.0

    rg_db = (album_rg_db or "").strip()
    if rg_mode in ("no", "off", "false", "none", ""):
        rg_applied = "off"
    else:
        rg_applied = rg_db if rg_db else f"fallback {rg_fallback:+.1f} dB"

    audio_driver = choose_audio_driver(cfg.get("audio_driver") or cfg.get("ao")) or "auto"
    audio_device = "auto"
    if callable(getter := getattr(player, "get_current_audio_device", None)):
        try:
            if isinstance(dev := getter(), str) and dev.strip():
                audio_device = dev.strip()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).debug("[signal_path] no se pudo leer audio_device: %s", exc)

    req_exclusive = bool(cfg.get("audio_exclusive", False))
    eff_exclusive = resolve_audio_exclusive(req_exclusive, audio_driver)
    exclusive_note = (
        f"Desactivado por {audio_driver}: PipeWire/Pulse es un mezclador compartido "
        "(audio_exclusive requiere ALSA directo)."
        if (req_exclusive and not eff_exclusive)
        else ""
    )

    eq_active = bool(eq_profile is not None and getattr(eq_profile, "id", "off") != "off")
    eq_name = str(getattr(eq_profile, "name", "") or "Apagado") if eq_active else "Apagado"
    try:
        eq_preamp = float(getattr(eq_profile, "preamp_db", 0.0) or 0.0) if eq_active else 0.0
    except (TypeError, ValueError):
        eq_preamp = 0.0
    eq_source = str(getattr(eq_profile, "source", "") or "") if eq_active else ""

    return {
        "format": (song.suffix or "").strip().upper() if song is not None else "",
        "sample_rate": raw_sr if isinstance(raw_sr, (int, float)) and raw_sr > 0 else None,
        "bit_depth": raw_bd if isinstance(raw_bd, int) and raw_bd > 0 else None,
        "bitrate": song.bit_rate if song is not None else None,
        "replaygain_mode": rg_mode,
        "replaygain_preamp": rg_preamp,
        "replaygain_fallback": rg_fallback,
        "replaygain_applied": rg_applied,
        "replaygain_album_db": rg_db,
        "eq_active": eq_active,
        "eq_profile": eq_name,
        "eq_preamp_db": eq_preamp,
        "eq_source": eq_source,
        "gapless": str(cfg.get("gapless", "yes") or "no").strip(),
        "audio_driver": audio_driver,
        "audio_device": audio_device,
        "audio_exclusive": eff_exclusive,
        "audio_exclusive_requested": req_exclusive,
        "audio_exclusive_note": exclusive_note,
    }
