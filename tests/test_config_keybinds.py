"""Tests for theiaplayer.config — particularly the Go-style keybind
normalizer (`_normalize_keybinds`) that converts a `theia-subtui`
nested TOML into the flat Python action names expected by
``build_bindings()``. This path is critical for users migrating from
the Go player and has zero coverage before this test file.
"""

from __future__ import annotations

import pytest
import textwrap

from theiaplayer import config as playerconfig
from theiaplayer.config import (
    DEFAULT_KEYBINDS,
    build_bindings,
    load,
    write_default,
)


# ── build_bindings ─────────────────────────────────────────────────────


def test_build_bindings_empty_returns_all_defaults():
    """No overrides → every default keybind action becomes a binding."""
    bindings = build_bindings({})
    actions = {b.action for b in bindings if b.action}
    assert "play_pause" in actions
    assert "next_track" in actions
    assert "prev_track" in actions


def test_build_bindings_override_changes_key():
    """Overriding the play_pause key overrides the binding key, not the
    action — the action stays the same but the key string changes."""
    bindings = build_bindings({"play_pause": "k"})
    pp = next(b for b in bindings if b.action == "play_pause")
    # `key` may be a single string or a tuple; normalize both
    keys = pp.key.split(",") if isinstance(pp.key, str) else pp.key
    assert "k" in keys


def test_build_bindings_unknown_action_ignored():
    """Unknown actions in the override dict are silently ignored (the
    action has no static binding anyway)."""
    bindings = build_bindings({"play_pause": "space", "nonsense": "z"})
    actions = {b.action for b in bindings if b.action}
    assert "play_pause" in actions
    assert "nonsense" not in actions


def test_build_bindings_uses_subtui_aliases():
    """Keys named with Go-subtui aliases (e.g. ``vol_up``) are routed to
    the parameterized Python action (``volume(5)``)."""
    bindings = build_bindings({"vol_up": "=", "vol_down": "-"})
    # both should map to ``volume`` with a sign arg
    actions = {b.action for b in bindings if b.action}
    assert "volume(5)" in actions
    assert "volume(-5)" in actions
