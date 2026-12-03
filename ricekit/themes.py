"""The five kit themes and their CSS variable contract.

Every theme defines the same `kit-*` variables, plus explicit scrollbar and
text-selection colors (Textual derives both from `primary` otherwise, which
makes them identical murky blue). App stylesheets should use:

    border: round $kit-border;            /* resting chrome            */
    border: round $kit-border-focus;      /* focused panel             */
    border: round $kit-border-alt;        /* secondary emphasis        */
    background: $kit-modal-bg;            /* modal boxes               */
    background: $kit-cursor;              /* list-cursor rows          */
    background: $kit-overlay;             /* modal screen dim layer    */

`clear` and `system` use ansi_default backgrounds: pair them with
`KitApp`, which flips `App.ansi_color` so the terminal's own background
(and palette, for `system`) shows through.
"""

from __future__ import annotations

import os
import tomllib
from textual.theme import Theme

_ACCENTS = dict(success="#a6e3a1", warning="#f9e2af", error="#f38ba8", dark=True)

def load_omarchy_theme() -> Theme | None:
    """Load active Omarchy palette from ~/.config/omarchy/current/theme/colors.toml."""
    path = os.path.expanduser("~/.config/omarchy/current/theme/colors.toml")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as f:
            c = tomllib.load(f)

        bg = c.get("background", "#1a1b26")
        panel_bg = c.get("dark_background", "#13141c")
        modal_bg = c.get("darker_background", "#0e0e14")
        surface = c.get("lighter_background", "#24283b")
        fg = c.get("foreground", "#a9b1d6")
        accent = c.get("accent", "#7aa2f7")
        muted = c.get("muted", "#414868")
        selection = c.get("selection", "#292e42")

        return Theme(
            name="omarchy",
            primary=accent,
            secondary=c.get("magenta", "#ad8ee6"),
            accent=c.get("cyan", "#449dab"),
            background=bg,
            surface=surface,
            panel=panel_bg,
            foreground=fg,
            success=c.get("green", "#9ece6a"),
            warning=c.get("yellow", "#e0af68"),
            error=c.get("red", "#f7768e"),
            dark=(c.get("mode", "dark") == "dark"),
            variables={
                "kit-border": muted,
                "kit-border-focus": accent,
                "kit-border-alt": c.get("blue", accent),
                "kit-modal-bg": modal_bg,
                "kit-cursor": selection,
                "kit-overlay": "transparent",
                "scrollbar": surface,
                "scrollbar-hover": muted,
                "scrollbar-active": accent,
                "scrollbar-background": panel_bg,
                "screen-selection-background": f"{accent} 30%",
                "input-selection-background": f"{accent} 30%",
            },
        )
    except Exception:
        return None

_omarchy_theme = load_omarchy_theme()

KIT_THEMES: list[Theme] = [
    Theme(
        name="mocha",
        primary="#89b4fa", secondary="#cba6f7", accent="#f5c2e7",
        background="#1e1e2e", surface="#313244", panel="#181825",
        foreground="#cdd6f4", **_ACCENTS,
        variables={
            "kit-border": "#45475a",
            "kit-border-focus": "#89b4fa",
            "kit-border-alt": "#b4befe",
            "kit-modal-bg": "#181825",
            "kit-cursor": "#3e4869",
            "kit-overlay": "transparent",
            "scrollbar": "#313244",
            "scrollbar-hover": "#45475a",
            "scrollbar-active": "#585b70",
            "scrollbar-background": "#181825",
            "screen-selection-background": "#b4befe 35%",
            "input-selection-background": "#b4befe 35%",
        },
    ),
    # the terminal's own ANSI palette + no background: a custom kitty /
    # alacritty / ghostty theme becomes the app theme
    Theme(
        name="system",
        primary="ansi_blue", secondary="ansi_magenta", accent="ansi_cyan",
        background="ansi_default", surface="ansi_default", panel="ansi_default",
        foreground="ansi_default",
        success="ansi_green", warning="ansi_yellow", error="ansi_red", dark=True,
        variables={
            "kit-border": "ansi_bright_black",
            "kit-border-focus": "ansi_blue",
            "kit-border-alt": "ansi_bright_blue",
            "kit-modal-bg": "ansi_black",
            "kit-cursor": "ansi_bright_black",
            "kit-overlay": "transparent",
            "scrollbar": "ansi_bright_black",
            "scrollbar-hover": "ansi_bright_black",
            "scrollbar-active": "ansi_blue",
            "scrollbar-background": "ansi_default",
            "screen-selection-background": "ansi_cyan",
            "screen-selection-foreground": "ansi_black",
            "input-selection-background": "ansi_cyan",
        },
    ),
] + ([_omarchy_theme] if _omarchy_theme else [])

KIT_THEME_NAMES = [t.name for t in KIT_THEMES]
