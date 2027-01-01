"""NaviTui's animated widgets.

One shared 8fps heartbeat in the app calls `.tick()` on each of these; every
widget only repaints its own few cells, so the constant motion costs almost
nothing. Colors are read from `ricekit.palette` at render time so a theme
switch restyles every animation live.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual.containers import Horizontal
from textual.widgets import Footer, Static
from textual.widgets._footer import FooterKey

from ricekit import icons, palette
from ricekit.widgets import NavList

from theiaplayer import anim
from theiaplayer.models import Song
from theiaplayer.playqueue import Repeat

SHUFFLE_ICON = "\uf074"  # nf-fa-random
REPEAT_ICON = "\uf01e"  # nf-fa-repeat
PLAY_GLYPH = "\uf04b"  # nf-fa-play
PAUSE_GLYPH = "\uf04c"  # nf-fa-pause

class ClickList(NavList):
    """Single click highlights (previews), double click selects (acts).
    Keyboard enter still selects instantly — only the mouse path changes."""

    async def _on_click(self, event) -> None:
        clicked = event.style.meta.get("option")
        if clicked is not None and not self._options[clicked].disabled:
            event.stop()
            event.prevent_default()
            self.highlighted = clicked
            if getattr(event, "chain", 1) >= 2:
                self.action_select()

    def on_resize(self, _event) -> None:
        if self.id == "tracks-list":
            cb = getattr(self.app, "_maybe_refresh_home_for_width", None)
            if callable(cb):
                if getattr(self.app, "is_running", False):
                    self.app.call_after_refresh(cb)
                else:
                    cb()


class Logo(Static):
    """The NaviTui wordmark with a constant shimmer sweeping across it."""

    DEFAULT_CSS = """
    Logo { width: auto; height: 1; padding: 0 1; }
    """

    def __init__(self, **kwargs) -> None:
        self._phase = 0.0
        super().__init__(self.logo_text(), **kwargs)

    def tick(self) -> None:
        self._phase += 0.55
        self.update(self.logo_text(), layout=False)

    def logo_text(self) -> Text:
        t = Text()
        t.append(anim.note(int(self._phase)) + " ", style=palette.mauve)
        t.append_text(anim.shimmer("theia-player", self._phase, palette.mauve, palette.text))
        return t

class Visualizer(Static):
    """Standalone EQ bars (used in the onboarding screen for flair)."""

    DEFAULT_CSS = """
    Visualizer { width: auto; height: 1; }
    """

    def __init__(self, bars: int = 5, **kwargs) -> None:
        super().__init__(**kwargs)
        self.model = anim.VizModel(bars)

    def tick(self) -> None:
        self.model.tick()
        self.update(self.model.render(), layout=False)

class NowPlaying(Static):
    """The two-line transport: viz + title marquee + star on top, smooth
    progress bar with times, volume gauge and mode toggles below.

    Click the bar to seek, click the gauge to set volume, click the
    shuffle/repeat glyphs to toggle them (they route through app actions).
    """

    DEFAULT_CSS = """
    NowPlaying {
        height: 4;
        border: round $kit-border;
        padding: 0 1;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.song: Song | None = None
        self.playing = False
        self.position = 0.0
        self.duration = 0.0
        self.volume = 100
        self.muted = False
        self.shuffle = False
        self.repeat = Repeat.OFF
        self.viz = anim.VizModel(5, seed=7)
        self._tick = 0
        self._title_flash = 0  # ticks of brightness after a track change
        self._vol_flash = 0
        self._bar_span: tuple[int, int] = (0, 0)  # x range of the seek bar
        self._gauge_span: tuple[int, int] = (0, 0)
        self._mode_spans: dict[str, tuple[int, int]] = {}
        self.border_title = "now playing"

    # ── state from the app ────────────────────────────────────────────
    def set_song(self, song: Song | None) -> None:
        if song is not None and (self.song is None or song.id != self.song.id):
            self._title_flash = 12
        self.song = song
        if song is None:
            self.position = 0.0
            self.duration = 0.0

    def set_progress(self, position: float, duration: float) -> None:
        self.position = position
        if duration > 0:
            self.duration = duration

    def set_playing(self, playing: bool) -> None:
        self.playing = playing

    def flash_volume(self) -> None:
        self._vol_flash = 10

    def tick(self) -> None:
        self._tick += 1
        self.viz.energy = 1.0 if self.playing else 0.0
        self.viz.tick()
        if self._title_flash > 0:
            self._title_flash -= 1
        if self._vol_flash > 0:
            self._vol_flash -= 1
        self.update(self._render_lines(), layout=False)

    # ── drawing ───────────────────────────────────────────────────────
    def _render_lines(self) -> Text:
        width = max(20, self.content_size.width)
        return Text("\n").join([self._line_top(width), self._line_bottom(width)])

    def _line_top(self, width: int) -> Text:
        line = Text()
        line.append_text(self.viz.render())
        line.append("  ")
        if self.song is None:
            line.append("nothing playing", style=palette.dim)
            line.append("  ·  press ", style=palette.vfaint)
            line.append("enter", style=palette.dim)
            line.append(" on a track", style=palette.vfaint)
            return line
        star = f" {icons.STAR}" if self.song.starred else ""
        state = PLAY_GLYPH if self.playing else PAUSE_GLYPH
        line.append(f"{state} ", style=palette.green if self.playing else palette.peach)
        # brighten the title briefly on track change, then settle
        flash = self._title_flash / 12
        title_color = anim.blend(palette.text, "#ffffff", 0.7 * flash)
        room = width - line.cell_len - len(star) - 1
        body = f"{self.song.title}  —  {self.song.artist} · {self.song.album}"
        line.append(anim.marquee(body, max(8, room), self._tick // 2), style=f"bold {title_color}")
        if star:
            line.append(star, style=palette.yellow)
        return line

    def _line_bottom(self, width: int) -> Text:
        elapsed = anim.fmt_time(self.position)
        total = anim.fmt_time(self.duration or (self.song.duration if self.song else 0))

        # Aprovechar el espacio muerto de la sangría bajo las barras de intensidad para colocar
        # el tiempo transcurrido actual en un bloque de ancho exacto de 7 caracteres.
        left_time = f"{elapsed:>5s}  "
        right_time = f"  {total} "

        # right side: volume + modes
        right = Text("  ")
        gauge_start = None
        vol_frac = 0.0 if self.muted else self.volume / 100
        right.append("vol ", style=palette.vfaint)
        gauge_start = right.cell_len
        gauge = anim.mini_gauge(vol_frac, 6)
        if self._vol_flash > 0 and anim.can_blend():
            gauge.stylize(anim.blend(palette.lav, "#ffffff", self._vol_flash / 14))
        right.append_text(gauge)
        gauge_end = right.cell_len
        vol_label = "mut" if self.muted else f"{self.volume:>3d}"
        right.append(f" {vol_label}", style=palette.red if self.muted else palette.dim)
        right.append("  ")
        shuf_start = right.cell_len
        right.append(
            f"{SHUFFLE_ICON} ",
            style=palette.peach if self.shuffle else palette.vfaint,
        )
        shuf_end = right.cell_len
        rep_start = right.cell_len
        rep_style = palette.peach if self.repeat is not Repeat.OFF else palette.vfaint
        right.append(REPEAT_ICON, style=rep_style)
        if self.repeat is Repeat.ONE:
            right.append("¹", style=palette.peach)
        rep_end = right.cell_len

        # Conditionally show the [Silent] indicator if notifications are muted
        if not getattr(self.app, "_notify_on", True):
            right.append("  [Silent]", style="bold " + palette.peach)

        eq_short = str(getattr(self.app, "_eq_profile_short", "") or "").strip()
        if eq_short:
            right.append(f"  [EQ: {eq_short}]", style=f"bold {palette.blue}")

        if self.song is not None:
            s = self.song
            suffix = (s.suffix or "").lower()
            br = s.bit_rate or 0
            if suffix == "flac" or br >= 1000:
                if br >= 2000:
                    right.append("  [FLAC 24/96]", style=f"bold {palette.green}")
                else:
                    right.append("  [FLAC Lossless]", style=f"bold {palette.green}")
            elif br > 0:
                right.append(f"  [{br}k]", style=palette.dim)
            elif suffix:
                right.append(f"  [{suffix.upper()}]", style=palette.dim)

        bar_width = max(4, width - len(left_time) - len(right_time) - right.cell_len)
        frac = self.position / self.duration if self.duration > 0 else 0.0
        pulse = (math.sin(self._tick * 0.55) + 1) / 2 if self.playing else 0.0
        line = Text()
        line.append(left_time, style=palette.dim)
        line.append_text(anim.smooth_bar(frac, bar_width, head_pulse=pulse))
        line.append(right_time, style=palette.dim)
        base = line.cell_len
        line.append_text(right)

        # remember hit-boxes for the mouse (content coordinates, line y=1)
        self._bar_span = (len(left_time), len(left_time) + bar_width)
        self._gauge_span = (base + gauge_start, base + gauge_end)
        self._mode_spans = {
            "shuffle": (base + shuf_start, base + shuf_end),
            "repeat": (base + rep_start, base + rep_end),
        }
        return line

    # ── mouse ─────────────────────────────────────────────────────────
    def on_click(self, event) -> None:
        content = event.get_content_offset(self)
        if content is None:
            return
        x, y = content
        if y != 1:
            return
        b0, b1 = self._bar_span
        if b0 <= x < b1 and b1 > b0:
            self.app.seek_fraction((x - b0 + 0.5) / (b1 - b0))
            return
        g0, g1 = self._gauge_span
        if g0 <= x < g1:
            self.app.set_volume_fraction((x - g0 + 0.5) / (g1 - g0))
            return
        for name, (m0, m1) in self._mode_spans.items():
            if m0 <= x < m1:
                if name == "shuffle":
                    self.app.action_toggle_shuffle()
                else:
                    self.app.action_cycle_repeat()
                return


FOOTER_ESSENTIAL_ACTIONS: frozenset[str] = frozenset(
    {
        "play_pause",
        "next_track",
        "search",
        "help",
        "start_radio",
        "show_spotlight_modal",
        "show_credits_explorer",
        "show_focus",
        "show_stats",
        "show_signal_path",
        "edit_album_tags",
        "show_eq_modal",
        "show_new_releases",
        "show_listening_history",
    }
)

FOOTER_SECONDARY_ACTIONS: frozenset[str] = frozenset(
    {
        "switch_audio_device",
        "go_back",
        "quit",
    }
)


@dataclass(frozen=True)
class FooterItem:
    key: str
    key_display: str
    description: str
    action: str
    disabled: bool
    tooltip: str
    width: int
    priority: int


def _footer_item_priority(action: str) -> int:
    if action in FOOTER_ESSENTIAL_ACTIONS:
        return 0
    if action in FOOTER_SECONDARY_ACTIONS:
        return 2
    return 1


def _footer_key_slot_width(key_display: str, description: str, compact: bool = True) -> int:
    desc_w = (1 + cell_len(description)) if description else 0
    pad = 0 if compact else 3
    return cell_len(key_display) + desc_w + pad + 1


def _greedy_pack_rows(
    items: list[FooterItem],
    available_width: int,
    palette_width: int,
    max_rows: int,
) -> tuple[list[list[FooterItem]], bool]:
    rows: list[list[FooterItem]] = [[]]
    used = 0
    for item in items:
        row_budget = max(0, available_width - palette_width) if len(rows) == 1 else available_width
        if used + item.width <= row_budget:
            rows[-1].append(item)
            used += item.width
        elif len(rows) < max_rows and item.width <= available_width:
            rows.append([item])
            used = item.width
        else:
            return rows, True
    # Preserve an empty row 0 when later rows exist so ^p stays alone on row 0
    # without promoting row 1 into row 0's reduced palette budget.
    return (rows if any(rows) else []), False


def pack_footer_rows(
    items: list[FooterItem],
    available_width: int,
    palette_width: int = 0,
    max_rows: int = 2,
) -> list[list[FooterItem]]:
    """Pack footer items into up to ``max_rows`` rows without clipping or overflow.

    When all items do not fit, drops the lowest-priority items first (from the
    end) while preserving the display order of the surviving items.
    """
    if not items or available_width <= 0 or max_rows <= 0:
        return []
    rows, overflowed = _greedy_pack_rows(items, available_width, palette_width, max_rows)
    if not overflowed:
        return rows
    remaining = list(items)
    while remaining:
        max_prio = max(it.priority for it in remaining)
        drop_idx = next(
            i for i in range(len(remaining) - 1, -1, -1) if remaining[i].priority == max_prio
        )
        remaining.pop(drop_idx)
        rows, overflowed = _greedy_pack_rows(remaining, available_width, palette_width, max_rows)
        if not overflowed:
            return rows
    return []


class MultiRowFooter(Footer):
    """Responsive 1-to-2-row compact footer that never clips or overlaps ^p."""

    DEFAULT_CSS = """
    MultiRowFooter {
        layout: vertical;
        height: auto;
        color: $footer-foreground;
        background: $footer-background;
        dock: bottom;
        scrollbar-size: 0 0;
    }
    MultiRowFooter .footer-row {
        layout: horizontal;
        width: 100%;
        height: 1;
    }
    MultiRowFooter .footer-spacer {
        width: 1fr;
        height: 1;
    }
    MultiRowFooter FooterKey {
        margin-right: 1;
    }
    MultiRowFooter FooterKey.-command-palette {
        dock: none;
        margin-right: 0;
        padding-left: 1;
        padding-right: 1;
        border-left: vkey $foreground 20%;
    }
    """

    def __init__(self, *args: Any, max_rows: int = 2, **kwargs: Any) -> None:
        kwargs.setdefault("compact", True)
        super().__init__(*args, **kwargs)
        self._max_rows = max_rows
        self._last_width = 0

    def _collect_items(self) -> tuple[list[FooterItem], FooterItem | None]:
        active_bindings = self.screen.active_bindings
        seen_actions: defaultdict[str, bool] = defaultdict(bool)
        items: list[FooterItem] = []
        for _, binding, enabled, tooltip in active_bindings.values():
            if not binding.show or seen_actions[binding.action]:
                continue
            seen_actions[binding.action] = True
            key_display = self.app.get_key_display(binding)
            items.append(
                FooterItem(
                    key=binding.key,
                    key_display=key_display,
                    description=binding.description,
                    action=binding.action,
                    disabled=not enabled,
                    tooltip=tooltip or binding.description,
                    width=_footer_key_slot_width(key_display, binding.description, compact=self.compact),
                    priority=_footer_item_priority(binding.action),
                )
            )
        palette_item: FooterItem | None = None
        if self.show_command_palette and self.app.ENABLE_COMMAND_PALETTE:
            entry = active_bindings.get(self.app.COMMAND_PALETTE_BINDING)
            if entry is not None:
                _, binding, enabled, tooltip = entry
                key_display = self.app.get_key_display(binding)
                desc = "paleta"
                palette_item = FooterItem(
                    key=binding.key,
                    key_display=key_display,
                    description=desc,
                    action=binding.action,
                    disabled=not enabled,
                    tooltip=tooltip or binding.tooltip or binding.description,
                    width=cell_len(key_display) + 1 + cell_len(desc) + 3,
                    priority=-1,
                )
        return items, palette_item

    def compose(self):
        if not self._bindings_ready:
            return
        available_width = self.size.width or (self.app.size.width if self.app else 0) or 120
        self._last_width = available_width
        items, palette_item = self._collect_items()
        palette_w = palette_item.width if palette_item is not None else 0
        rows = pack_footer_rows(items, available_width, palette_w, max_rows=self._max_rows)
        if not rows and palette_item is not None:
            rows = [[]]
        for idx, row_items in enumerate(rows):
            with Horizontal(classes="footer-row"):
                for item in row_items:
                    yield FooterKey(
                        item.key,
                        item.key_display,
                        item.description,
                        item.action,
                        disabled=item.disabled,
                        tooltip=item.tooltip,
                    ).data_bind(compact=Footer.compact)
                if idx == 0 and palette_item is not None:
                    yield Static("", classes="footer-spacer")
                    yield FooterKey(
                        palette_item.key,
                        palette_item.key_display,
                        palette_item.description,
                        palette_item.action,
                        classes="-command-palette",
                        disabled=palette_item.disabled,
                        tooltip=palette_item.tooltip,
                    ).data_bind(compact=Footer.compact)

    def on_resize(self, event) -> None:
        new_width = event.size.width
        if new_width > 0 and new_width != self._last_width and self._bindings_ready:
            self._last_width = new_width
            self.call_after_refresh(self.recompose)
