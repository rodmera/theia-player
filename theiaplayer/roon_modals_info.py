"""Informational Roon-style modals: Spotlight, Listening Stats, and Signal Path.

Uses ricekit theme tokens and `settle_pop_in` from `theiaplayer.screens`.
"""

from __future__ import annotations

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from ricekit import palette
from ricekit.widgets import pop_in

from theiaplayer.screens import settle_pop_in


def _fmt(val: object, sep: str = ", ") -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (list, tuple)):
        return sep.join(str(x).strip() for x in val if str(x).strip())
    if isinstance(val, dict):
        return sep.join(f"{k}: {_fmt(v)}" for k, v in val.items() if _fmt(v))
    return str(val).strip()


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in items:
        s = str(raw).strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out


def _norm_stat(item: object, keys: tuple[str, ...]) -> tuple[str, int]:
    if isinstance(item, dict):
        label = next((str(item[k]) for k in keys if item.get(k)), "?")
        raw = item.get("plays", item.get("count", 0))
    elif isinstance(item, (list, tuple)) and len(item) >= 2:
        label, raw = str(item[0]), item[1]
    else:
        return str(item), 0
    try:
        return label, int(raw or 0)
    except (TypeError, ValueError):
        return label, 0


def _bar(val: int, max_val: int, width: int = 16) -> str:
    return "█" * max(1, int((val / max_val) * width)) if val > 0 and max_val > 0 else ""


_SCROLL_BINDINGS = [
    Binding("j", "scroll_down", show=False),
    Binding("k", "scroll_up", show=False),
    Binding("down", "scroll_down", show=False),
    Binding("up", "scroll_up", show=False),
    Binding("pageup", "scroll_page_up", show=False),
    Binding("pagedown", "scroll_page_down", show=False),
]


class _ScrollableMixin:
    _scroll_id: str = ""

    def _scroll(self) -> VerticalScroll:
        return self.query_one(self._scroll_id, VerticalScroll)  # type: ignore[attr-defined]

    def action_scroll_down(self) -> None:
        self._scroll().scroll_down()

    def action_scroll_up(self) -> None:
        self._scroll().scroll_up()

    def action_scroll_page_down(self) -> None:
        self._scroll().scroll_page_down()

    def action_scroll_page_up(self) -> None:
        self._scroll().scroll_page_up()


class SpotlightModal(_ScrollableMixin, ModalScreen[dict | None]):
    """Album Spotlight modal with credits, trivia, booklet notes, and collaborators."""

    _scroll_id = "#spotlight-scroll"
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("q", "cancel", show=False),
        Binding("C", "cancel", show=False),
        *_SCROLL_BINDINGS,
        *[Binding(str(i), f"goto_collaborator({i})", show=False) for i in range(1, 10)],
    ]
    DEFAULT_CSS = """
    SpotlightModal { align: center middle; background: $kit-overlay; }
    #spotlight-box {
        width: 78; height: 85%; max-height: 40;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    #spotlight-title, #spotlight-collab-heading, #spotlight-footer { background: $kit-modal-bg; }
    #spotlight-title { margin-bottom: 1; }
    #spotlight-scroll { height: 1fr; margin-bottom: 1; }
    #spotlight-scroll Static { background: $kit-modal-bg; color: $text; }
    #spotlight-collaborators {
        height: auto; max-height: 7; margin-bottom: 1;
        background: $kit-modal-bg; border: round $kit-border;
    }
    #spotlight-collaborators:focus { border: round $kit-border-focus; }
    #spotlight-footer { height: 1; text-align: center; }
    """

    def __init__(
        self,
        album_info: dict,
        spotlight_data: dict,
        collaborators: list[dict] | None = None,
    ) -> None:
        super().__init__()
        self._album = album_info or {}
        self._sp = spotlight_data or {}
        self._collaborators = [
            c
            for c in (collaborators or [])
            if isinstance(c, dict) and c.get("artist_id") and str(c.get("name") or "").strip()
        ][:9]

    def compose(self) -> ComposeResult:
        a = self._album
        title = a.get("name") or a.get("title") or a.get("album") or "Spotlight"
        head = Text.assemble(("✦ ", f"bold {palette.peach}"), (str(title), f"bold {palette.text}"))
        if a.get("artist"):
            head.append(f"  —  {a['artist']}", style=palette.sub)
        with Vertical(id="spotlight-box"):
            yield Static(head, id="spotlight-title")
            with VerticalScroll(id="spotlight-scroll"):
                yield Static(self._build_content(), id="spotlight-content")
            if self._collaborators:
                yield Static(
                    Text("Colaboradores en biblioteca (1-9 o Enter):", style=f"bold {palette.peach}"),
                    id="spotlight-collab-heading",
                )
                yield OptionList(*self._collab_options(), id="spotlight-collaborators")
            hint = f"[1-{len(self._collaborators)}] ir a artista  ·  " if self._collaborators else ""
            yield Static(
                Text(f"{hint}j/k/↑/↓/PgUp/PgDn scroll  ·  Esc / q / C cerrar", style=palette.dim),
                id="spotlight-footer",
            )

    def on_mount(self) -> None:
        pop_in(self.query_one("#spotlight-box"))
        settle_pop_in(self, "#spotlight-box")
        self._scroll().focus()

    def _build_content(self) -> Text:
        a, sp, t = self._album, self._sp, Text()
        t.append("Ficha del álbum\n", style=f"bold {palette.blue}")
        for label, val in (
            ("Título", a.get("name") or a.get("title") or a.get("album") or "N/A"),
            ("Artista", a.get("artist") or "N/A"),
            ("Año", a.get("year") or sp.get("year") or "N/A"),
            ("Sello", a.get("label") or sp.get("label") or "N/A"),
            ("Género", _fmt(a.get("genre") or sp.get("genre")) or "N/A"),
        ):
            style = palette.text if label in ("Título", "Artista") else palette.dim
            t.append(f"  • {label:<12} {val}\n", style=style)
        t.append("\nCréditos\n", style=f"bold {palette.peach}")
        for label, key in (
            ("Compositores", "composers"),
            ("Productor", "producer"),
            ("Músicos", "key_musicians"),
        ):
            t.append(f"  • {label:<12} {_fmt(sp.get(key)) or 'N/A'}\n", style=palette.text)
        trivia = _fmt(sp.get("trivia"), "\n\n")
        if trivia:
            t.append("\nTrivia\n", style=f"bold {palette.lav}")
            t.append(f"{trivia}\n", style=palette.text)
        booklet = _fmt(sp.get("booklet_notes"), "\n\n")
        if booklet:
            t.append("\nCuadernillo / Booklet Notes\n", style=f"bold {palette.green}")
            t.append(f"{booklet}\n", style=palette.text)
        elif not trivia:
            t.append("\nSin notas extendidas disponibles.\n", style=palette.dim)
        return t

    def _collab_options(self) -> list[Option]:
        opts: list[Option] = []
        for idx, c in enumerate(self._collaborators, 1):
            row = Text.assemble((f"[{idx}] ", f"bold {palette.peach}"), (str(c["name"]), palette.text))
            if c.get("role"):
                row.append(f"  ·  {c['role']}", style=palette.dim)
            opts.append(Option(row, id=f"collab:{idx}"))
        return opts

    def _goto(self, idx: int) -> None:
        if 0 <= idx < len(self._collaborators):
            c = self._collaborators[idx]
            self.dismiss({"action": "goto_artist", "artist_id": c["artist_id"], "artist_name": c["name"]})

    @on(OptionList.OptionSelected, "#spotlight-collaborators")
    def _collab_selected(self, event: OptionList.OptionSelected) -> None:
        oid = event.option.id or ""
        if oid.startswith("collab:"):
            self._goto(int(oid.split(":", 1)[1]) - 1)

    def action_goto_collaborator(self, num: int) -> None:
        self._goto(num - 1)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ListeningStatsModal(_ScrollableMixin, ModalScreen[None]):
    """Listening statistics summary and top charts modal."""

    _scroll_id = "#stats-scroll"
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("q", "cancel", show=False),
        Binding("I", "cancel", show=False),
        *_SCROLL_BINDINGS,
    ]
    DEFAULT_CSS = """
    ListeningStatsModal { align: center middle; background: $kit-overlay; }
    #stats-box {
        width: 74; height: auto; max-height: 85%;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    #stats-title, #stats-footer { text-align: center; background: $kit-modal-bg; }
    #stats-title { margin-bottom: 1; }
    #stats-scroll { height: auto; max-height: 24; }
    #stats-scroll Static { background: $kit-modal-bg; color: $text; }
    #stats-footer { margin-top: 1; }
    """

    def __init__(self, stats: dict) -> None:
        super().__init__()
        self._stats = stats or {}

    def compose(self) -> ComposeResult:
        with Vertical(id="stats-box"):
            yield Static(Text("ESTADÍSTICAS DE ESCUCHA", style=f"bold {palette.peach}"), id="stats-title")
            with VerticalScroll(id="stats-scroll"):
                yield Static(self._build_content(), id="stats-content")
            yield Static(
                Text("j/k/↑/↓/PgUp/PgDn scroll  ·  Esc / q / I cerrar", style=palette.dim),
                id="stats-footer",
            )

    def on_mount(self) -> None:
        pop_in(self.query_one("#stats-box"))
        settle_pop_in(self, "#stats-box")
        self._scroll().focus()

    def _build_content(self) -> Text:
        s, t = self._stats, Text()
        t.append("Resumen de biblioteca\n", style=f"bold {palette.lav}")
        for label, key, style in (
            ("Canciones", "total_songs", palette.text),
            ("Álbumes", "total_albums", palette.text),
            ("Artistas", "total_artists", palette.text),
            ("Reproducciones", "total_plays", palette.text),
            ("Favoritos", "starred_count", palette.peach),
            ("Sin escuchar", "unplayed_count", palette.dim),
        ):
            t.append(f"  • {label:<16} {int(s.get(key) or 0):,}\n", style=style)
        for heading, key, nkeys, color in (
            ("Top Artistas", "top_artists", ("name", "artist"), palette.peach),
            ("Top Géneros", "top_genres", ("name", "genre"), palette.green),
        ):
            rows = [_norm_stat(x, nkeys) for x in s.get(key, [])][:10]
            if rows:
                mx = max((v for _, v in rows), default=1) or 1
                t.append(f"\n{heading}\n", style=f"bold {color}")
                for i, (name, val) in enumerate(rows, 1):
                    t.append(f"  {i:>2}. {name:<26} ", style=f"bold {palette.text}")
                    if bar := _bar(val, mx):
                        t.append(f"{bar} ", style=color)
                    t.append(f"{val}\n", style=palette.dim)
        albums = s.get("top_albums", [])[:10]
        if albums:
            t.append("\nTop Álbumes\n", style=f"bold {palette.blue}")
            for i, alb in enumerate(albums, 1):
                name, plays = _norm_stat(alb, ("name", "album", "title"))
                artist = alb.get("artist", "") if isinstance(alb, dict) else ""
                t.append(f"  {i:>2}. {name}", style=f"bold {palette.text}")
                if artist:
                    t.append(f" — {artist}", style=palette.sub)
                t.append(f" ({plays})\n", style=palette.dim)
        return t

    def action_cancel(self) -> None:
        self.dismiss(None)


class SignalPathModal(_ScrollableMixin, ModalScreen[None]):
    """Visual step-by-step signal path inspector modal."""

    _scroll_id = "#signal-scroll"
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("q", "cancel", show=False),
        Binding("Y", "cancel", show=False),
        *_SCROLL_BINDINGS,
    ]
    DEFAULT_CSS = """
    SignalPathModal { align: center middle; background: $kit-overlay; }
    #signal-box {
        width: 70; height: auto; max-height: 85%;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    #signal-title, #signal-footer { text-align: center; background: $kit-modal-bg; }
    #signal-title { margin-bottom: 1; }
    #signal-scroll { height: auto; max-height: 24; }
    #signal-scroll Static { background: $kit-modal-bg; color: $text; }
    #signal-footer { margin-top: 1; }
    """

    def __init__(self, path_info: dict) -> None:
        super().__init__()
        self._info = path_info or {}

    def compose(self) -> ComposeResult:
        with Vertical(id="signal-box"):
            yield Static(Text("RUTA DE SEÑAL / SIGNAL PATH", style=f"bold {palette.peach}"), id="signal-title")
            with VerticalScroll(id="signal-scroll"):
                yield Static(self._build_content(), id="signal-content")
            yield Static(Text("Esc / q / Y cerrar", style=palette.dim), id="signal-footer")

    def on_mount(self) -> None:
        pop_in(self.query_one("#signal-box"))
        settle_pop_in(self, "#signal-box")
        self._scroll().focus()

    def _build_content(self) -> Text:
        p, t = self._info, Text()
        sr = p.get("sample_rate")
        sr_s = f"{sr / 1000:.1f} kHz" if isinstance(sr, (int, float)) and sr >= 1000 else (f"{sr} Hz" if sr else "N/A")
        bd = p.get("bit_depth")
        bd_s = f"{bd}-bit" if isinstance(bd, int) and bd > 0 else (str(bd) if bd else "N/A")
        pre = p.get("replaygain_preamp")
        pre_s = f"{pre:+.1f} dB" if isinstance(pre, (int, float)) else str(pre if pre is not None else "0.0 dB")
        fb = p.get("replaygain_fallback")
        fb_s = f"{fb:+.1f} dB" if isinstance(fb, (int, float)) else (str(fb) if fb is not None else "N/A")
        ap = p.get("replaygain_applied")
        ap_s = ("Sí" if ap else "No") if isinstance(ap, bool) else (str(ap) if ap not in (None, "") else "N/A")
        gp = p.get("gapless")
        gp_s = ("Activo" if gp else "Inactivo") if isinstance(gp, bool) else (str(gp) if gp not in (None, "") else "N/A")
        excl = bool(p.get("audio_exclusive", False))
        note = str(p.get("audio_exclusive_note") or p.get("status_note") or "").strip()

        eq_active = bool(p.get("eq_active", False))
        eq_prof = str(p.get("eq_profile") or "Apagado")
        eq_pre = p.get("eq_preamp_db")
        eq_pre_s = f"{float(eq_pre):+.1f} dB" if isinstance(eq_pre, (int, float)) else "0.0 dB"
        eq_src = str(p.get("eq_source") or "").strip()
        eq_lines = [("Perfil", eq_prof)]
        if eq_active:
            eq_lines.append(("Preamp EQ", eq_pre_s))
            if eq_src:
                eq_lines.append(("Fuente", eq_src))

        steps = [
            ("1. ORIGEN", palette.blue, [
                ("Formato", str(p.get("format") or p.get("source_format") or "DESCONOCIDO").upper()),
                ("Bitrate", f"{p['bitrate']} kbps" if p.get("bitrate") else "N/A"),
                ("Frecuencia", f"{sr_s}  ·  Profundidad: {bd_s}"),
            ]),
            ("2. REPLAYGAIN", palette.peach, [
                ("Modo", str(p.get("replaygain_mode") or "off")),
                ("Preamp", f"{pre_s}  ·  Fallback: {fb_s}"),
                ("Aplicado", ap_s),
            ]),
            ("2b. ECUALIZADOR (EQ)", palette.blue if eq_active else palette.dim, eq_lines),
            ("3. DRIVER / GAPLESS", palette.lav, [
                ("Driver", str(p.get("audio_driver") or "auto")),
                ("Gapless", gp_s),
            ]),
            ("4. SALIDA", palette.green, [
                ("Dispositivo", str(p.get("audio_device") or "default")),
                ("Modo salida", "Exclusivo" if excl else "Compartido"),
                *([("Estado", note)] if note else []),
            ]),
        ]
        for idx, (title, color, lines) in enumerate(steps):
            t.append(f"┌─ {title}\n", style=f"bold {color}")
            for k, v in lines:
                st = palette.yellow if k == "Estado" else (palette.green if k == "Modo salida" and excl else palette.text)
                t.append(f"│  {k:<13} {v}\n", style=st)
            t.append("└──────────────\n", style=color)
            if idx < len(steps) - 1:
                t.append("       ↓\n", style=f"bold {palette.sub}")
        return t

    def action_cancel(self) -> None:
        self.dismiss(None)
