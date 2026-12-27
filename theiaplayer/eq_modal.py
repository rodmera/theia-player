"""Headphone parametric EQ profile selector modal.

Matches the visual style of `theiaplayer.roon_modals_info` using ricekit
theme tokens, `NavList`, and `settle_pop_in`.
"""

from __future__ import annotations

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList
from textual.widgets.option_list import Option
from textual.widgets import Static

from ricekit import palette
from ricekit.widgets import NavList, pop_in

from theiaplayer.eq_features import (
    EQ_PROFILE_ORDER,
    EqProfile,
    get_eq_profile,
    next_eq_profile_id,
)
from theiaplayer.screens import settle_pop_in

__all__ = ["HeadphoneEqModal"]


class HeadphoneEqModal(ModalScreen[str | None]):
    """Modal selector for headphone AutoEq parametric profiles."""

    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("q", "cancel", show=False),
        Binding("c", "cycle", show=False),
    ]

    DEFAULT_CSS = """
    HeadphoneEqModal { align: center middle; background: $kit-overlay; }
    #eq-hp-box {
        width: 78; height: auto; max-height: 22;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    #eq-hp-title, #eq-hp-footer { text-align: center; background: $kit-modal-bg; }
    #eq-hp-title { margin-bottom: 1; }
    #eq-hp-list {
        height: auto; max-height: 12; margin-bottom: 1;
        background: $kit-modal-bg; border: round $kit-border;
    }
    #eq-hp-list:focus { border: round $kit-border-focus; }
    #eq-hp-footer { height: 1; }
    """

    def __init__(self, active_profile_id: str | None = "off") -> None:
        super().__init__()
        self._active_id = get_eq_profile(active_profile_id).id

    def _format_option(self, profile: EqProfile) -> Text:
        is_active = profile.id == self._active_id
        preamp_s = f"{profile.preamp_db:+.1f} dB" if profile.preamp_db != 0.0 else "0.0 dB"
        bands_n = len(profile.bands)
        bands_s = f"{bands_n} banda" if bands_n == 1 else f"{bands_n} bandas"

        label = Text()
        if is_active:
            label.append("[ACTIVO] ", style=f"bold {palette.green}")
        else:
            label.append("         ", style=palette.dim)
        label.append(f"{profile.name}", style=f"bold {palette.text}")
        label.append(f"  ·  preamp {preamp_s}  ·  {bands_s}\n", style=palette.sub)
        label.append(f"         {profile.source}", style=palette.dim)
        return label

    def _build_options(self) -> list[Option]:
        return [
            Option(self._format_option(get_eq_profile(pid)), id=pid)
            for pid in EQ_PROFILE_ORDER
        ]

    def compose(self) -> ComposeResult:
        with Vertical(id="eq-hp-box"):
            yield Static(
                Text("ECUALIZADOR POR AUDÍFONO (AutoEq)", style=f"bold {palette.peach}"),
                id="eq-hp-title",
            )
            yield NavList(*self._build_options(), id="eq-hp-list")
            yield Static(
                Text(
                    "Enter seleccionar  ·  c ciclar  ·  j/k/↑/↓ navegar  ·  Esc / q cerrar",
                    style=palette.dim,
                ),
                id="eq-hp-footer",
            )

    def on_mount(self) -> None:
        pop_in(self.query_one("#eq-hp-box"))
        settle_pop_in(self, "#eq-hp-box")
        ol = self.query_one("#eq-hp-list", NavList)
        ol.focus()
        if self._active_id in EQ_PROFILE_ORDER:
            ol.highlighted = EQ_PROFILE_ORDER.index(self._active_id)

    @on(OptionList.OptionSelected, "#eq-hp-list")
    def _option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id in EQ_PROFILE_ORDER:
            self.dismiss(event.option.id)

    def action_cycle(self) -> None:
        self.dismiss(next_eq_profile_id(self._active_id))

    def action_cancel(self) -> None:
        self.dismiss(None)
