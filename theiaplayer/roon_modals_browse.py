"""Browsing and curation Roon-style modals: Focus, Credits Explorer, and Album Tags."""

from __future__ import annotations

from typing import Any
import unicodedata

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from ricekit import palette
from ricekit.widgets import pop_in

from theiaplayer.roon_modals_info import _dedupe, _fmt
from theiaplayer.screens import settle_pop_in

_DECADES = ["1950s", "1960s", "1970s", "1980s", "1990s", "2000s", "2010s", "2020s"]
_MIN_PLAYS = [0, 1, 5, 10, 25]


def _fold(text: object) -> str:
    decomposed = unicodedata.normalize("NFD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


class ConfirmClearFiltersModal(ModalScreen[bool]):
    """Diálogo de confirmación antes de borrar todos los filtros en FocusModal."""

    BINDINGS = [
        Binding("escape,n,N", "deny", show=False),
        Binding("enter,s,S", "confirm", show=False),
    ]
    DEFAULT_CSS = """
    ConfirmClearFiltersModal { align: center middle; background: $kit-overlay; }
    #confirm-clear-box { width: 48; max-width: 90%; height: auto; background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2; }
    #confirm-clear-title, #confirm-clear-hint { text-align: center; background: $kit-modal-bg; }
    #confirm-clear-title { margin-bottom: 1; }
    #confirm-clear-buttons { height: auto; align: center middle; background: $kit-modal-bg; margin-bottom: 1; }
    ConfirmClearFiltersModal Button { margin: 0 1; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-clear-box"):
            yield Static(Text("¿Borrar todos los filtros? (s/n)", style=f"bold {palette.peach}"), id="confirm-clear-title")
            with Horizontal(id="confirm-clear-buttons"):
                yield Button("Sí", variant="warning", id="confirm-clear-yes")
                yield Button("No", id="confirm-clear-no")
            yield Static(Text("Enter / s confirmar  ·  Esc / n cancelar", style=palette.dim), id="confirm-clear-hint")

    def on_mount(self) -> None:
        self.query_one("#confirm-clear-yes", Button).focus()

    @on(Button.Pressed, "#confirm-clear-yes")
    def _btn_yes(self) -> None:
        self.action_confirm()

    @on(Button.Pressed, "#confirm-clear-no")
    def _btn_no(self) -> None:
        self.action_deny()

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_deny(self) -> None:
        self.dismiss(False)


class FocusModal(ModalScreen[dict | None]):
    """Combinable Focus filter modal (decade, genre, plays, favorites, local tag)."""

    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("c", "clear_filters", show=False),
        Binding("enter", "apply", show=False),
        Binding("ctrl+s", "apply", show=False),
    ]
    DEFAULT_CSS = """
    FocusModal { align: center middle; background: $kit-overlay; }
    #focus-box { width: 64; height: auto; max-height: 90%; background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2; }
    #focus-title, #focus-footer { text-align: center; background: $kit-modal-bg; }
    #focus-title { margin-bottom: 1; }
    .focus-row { height: auto; align: left middle; margin-bottom: 1; background: $kit-modal-bg; }
    .focus-label { width: 20; padding-top: 1; background: $kit-modal-bg; color: $text; }
    FocusModal Select { width: 1fr; }
    #focus-checks, #focus-buttons { height: auto; background: $kit-modal-bg; margin-bottom: 1; }
    FocusModal Checkbox { background: $kit-modal-bg; margin-right: 2; }
    #focus-buttons { align: center middle; margin-top: 1; }
    FocusModal Button { margin: 0 1; }
    """

    def __init__(self, genres: list[str], decades: list[str], available_tags: list[str], current: dict | None = None) -> None:
        super().__init__()
        self._current = dict(current or {})
        cur = self._current
        self._decades = _dedupe(list(decades or _DECADES) + ([str(cur["decade"])] if cur.get("decade") else []))
        self._genres = _dedupe(sorted(genres or [], key=str.casefold) + ([str(cur["genre"])] if cur.get("genre") else []))
        self._tags = _dedupe(sorted(available_tags or [], key=str.casefold) + ([str(cur["tag"])] if cur.get("tag") else []))
        cur_min = cur.get("min_plays")
        extra = [cur_min] if isinstance(cur_min, int) and cur_min > 0 and cur_min not in _MIN_PLAYS else []
        self._min_plays = sorted([*_MIN_PLAYS, *extra])

    @staticmethod
    def _match_option(raw: Any, options: list[str]) -> str:
        target = str(raw or "").strip().casefold()
        if not target:
            return ""
        for opt in options:
            if opt.strip().casefold() == target:
                return opt
        return ""

    def compose(self) -> ComposeResult:
        c = self._current
        cur_min = (
            int(c["min_plays"])
            if isinstance(c.get("min_plays"), int) and not isinstance(c.get("min_plays"), bool) and c["min_plays"] > 0
            else 0
        )
        cur_unplayed = bool(c.get("unplayed_only")) and cur_min == 0
        sel_decade = self._match_option(c.get("decade"), self._decades)
        sel_genre = self._match_option(c.get("genre"), self._genres)
        sel_tag = self._match_option(c.get("tag"), self._tags)
        with Vertical(id="focus-box"):
            yield Static(Text("FOCUS / FILTROS COMBINABLES", style=f"bold {palette.peach}"), id="focus-title")
            with Horizontal(classes="focus-row"):
                yield Static("Década", classes="focus-label")
                yield Select([("Todas", ""), *((d, d) for d in self._decades)], value=sel_decade, allow_blank=False, id="focus-decade")
            with Horizontal(classes="focus-row"):
                yield Static("Género", classes="focus-label")
                yield Select([("Todos", ""), *((g, g) for g in self._genres)], value=sel_genre, allow_blank=False, id="focus-genre")
            with Horizontal(classes="focus-row"):
                yield Static("Reproducciones mín.", classes="focus-label")
                yield Select([("Cualquiera", 0), *((f"{n}+", n) for n in self._min_plays if n > 0)], value=cur_min, allow_blank=False, id="focus-min-plays")
            with Horizontal(classes="focus-row"):
                yield Static("Etiqueta propia", classes="focus-label")
                yield Select([("Todas", ""), *((t, t) for t in self._tags)], value=sel_tag, allow_blank=False, id="focus-tag")
            with Horizontal(id="focus-checks"):
                yield Checkbox("Solo sin escuchar", value=cur_unplayed, id="focus-unplayed")
                yield Checkbox("Solo favoritos", value=bool(c.get("starred_only")), id="focus-starred")
            with Horizontal(id="focus-buttons"):
                yield Button("Aplicar", variant="primary", id="focus-apply")
                yield Button("Limpiar", variant="warning", id="focus-clear")
                yield Button("Cancelar", id="focus-cancel")
            yield Static(Text("Enter / Ctrl+S aplicar  ·  c limpiar (confirma)  ·  Esc cancelar", style=palette.dim), id="focus-footer")

    def on_mount(self) -> None:
        pop_in(self.query_one("#focus-box"))
        settle_pop_in(self, "#focus-box")
        self.query_one("#focus-apply", Button).focus()

    @on(Checkbox.Changed, "#focus-unplayed")
    def _unplayed_changed(self, event: Checkbox.Changed) -> None:
        if event.value:
            self.query_one("#focus-min-plays", Select).value = 0

    @on(Select.Changed, "#focus-min-plays")
    def _min_plays_changed(self, event: Select.Changed) -> None:
        if isinstance(event.value, int) and not isinstance(event.value, bool) and event.value > 0:
            self.query_one("#focus-unplayed", Checkbox).value = False

    @on(Button.Pressed, "#focus-apply")
    def _btn_apply(self) -> None:
        self.action_apply()

    @on(Button.Pressed, "#focus-clear")
    def _btn_clear(self) -> None:
        self.action_clear_filters()

    @on(Button.Pressed, "#focus-cancel")
    def _btn_cancel(self) -> None:
        self.action_cancel()

    def action_apply(self) -> None:
        out: dict = {}
        for key, sel_id in (("decade", "#focus-decade"), ("genre", "#focus-genre"), ("tag", "#focus-tag")):
            val = self.query_one(sel_id, Select).value
            if isinstance(val, str) and val:
                out[key] = val
        if self.query_one("#focus-unplayed", Checkbox).value:
            out["unplayed_only"] = True
        else:
            mp = self.query_one("#focus-min-plays", Select).value
            if isinstance(mp, int) and not isinstance(mp, bool) and mp > 0:
                out["min_plays"] = mp
        if self.query_one("#focus-starred", Checkbox).value:
            out["starred_only"] = True
        self.dismiss(out)

    def action_clear_filters(self) -> None:
        self.app.push_screen(ConfirmClearFiltersModal(), self._on_confirm_clear)

    def _on_confirm_clear(self, confirmed: bool | None) -> None:
        if confirmed is True:
            self.dismiss({})

    def action_cancel(self) -> None:
        self.dismiss(None)


class CreditsExplorerModal(ModalScreen[dict | None]):
    """Live-searchable explorer for producers, composers, musicians, and albums."""

    BINDINGS = [Binding("escape", "back_or_cancel", show=False)]
    DEFAULT_CSS = """
    CreditsExplorerModal { align: center middle; background: $kit-overlay; }
    #credits-box { width: 76; height: 80%; max-height: 36; background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2; }
    #credits-title, #credits-footer { background: $kit-modal-bg; }
    #credits-title { margin-bottom: 1; }
    #credits-search { background: transparent; border: round $kit-border; margin-bottom: 1; }
    #credits-search:focus { border: round $kit-border-focus; }
    #credits-list { height: 1fr; background: $kit-modal-bg; border: round $kit-border; }
    #credits-list:focus { border: round $kit-border-focus; }
    #credits-footer { margin-top: 1; text-align: center; }
    """

    def __init__(self, credits_index: dict[str, dict]) -> None:
        super().__init__()
        self._credits = credits_index or {}
        self._mode = "people"
        self._person: str | None = None
        self._people_query = ""
        self._vis_people: list[str] = []
        self._vis_albums: list[dict] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="credits-box"):
            yield Static(self._header(), id="credits-title")
            yield Input(placeholder="Buscar productor, compositor, músico o álbum…", id="credits-search")
            yield OptionList(id="credits-list")
            yield Static(self._footer(), id="credits-footer")

    def on_mount(self) -> None:
        pop_in(self.query_one("#credits-box"))
        settle_pop_in(self, "#credits-box")
        self._render_list("")
        self.query_one("#credits-search", Input).focus()

    def _display_name(self, person: str) -> str:
        entry = self._credits.get(person) or {}
        return str(entry.get("name") or "").strip() or person

    def _header(self) -> Text:
        if self._mode == "people" or not self._person:
            return Text.assemble(("EXPLORADOR DE CRÉDITOS", f"bold {palette.peach}"), (f"  ·  {len(self._credits)} personas", palette.dim))
        roles = _fmt(self._credits.get(self._person, {}).get("roles"))
        t = Text(self._display_name(self._person), style=f"bold {palette.peach}")
        if roles:
            t.append(f"  ·  {roles}", style=palette.sub)
        return t

    def _footer(self) -> Text:
        msg = "Enter ver álbumes  ·  ↑/↓ navegar  ·  Esc cerrar" if self._mode == "people" else "Enter abrir álbum  ·  ↑/↓ navegar  ·  Esc volver"
        return Text(msg, style=palette.dim)

    def _render_list(self, query: str) -> None:
        ol = self.query_one("#credits-list", OptionList)
        q = _fold(query.strip())
        ol.clear_options()
        opts: list[Option] = []
        if self._mode == "people":
            self._vis_people = []
            for person in sorted(self._credits, key=lambda p: _fold(self._display_name(p))):
                entry = self._credits.get(person) or {}
                display = str(entry.get("name") or "").strip() or person
                roles = _fmt(entry.get("roles"))
                albs = [a for a in (entry.get("albums") or []) if isinstance(a, dict)]
                hay = f"{display} {person} {roles} " + " ".join(
                    f"{a.get('album', '')} {a.get('name', '')} {a.get('artist', '')}" for a in albs
                )
                if q and q not in _fold(hay):
                    continue
                self._vis_people.append(person)
                lbl = "1 álbum" if len(albs) == 1 else f"{len(albs)} álbumes"
                row = Text(display, style=f"bold {palette.text}")
                if roles:
                    row.append(f"  ·  {roles}", style=palette.sub)
                row.append(f"  ({lbl})", style=palette.dim)
                opts.append(Option(row, id=f"person:{len(self._vis_people) - 1}"))
        else:
            self._vis_albums = []
            albs = [a for a in (self._credits.get(self._person or "", {}).get("albums") or []) if isinstance(a, dict)]
            albs.sort(key=lambda a: (-(int(a["year"]) if str(a.get("year") or "").isdigit() else 0), _fold(a.get("album") or a.get("name") or "")))
            for alb in albs:
                name, artist, year = str(alb.get("album") or alb.get("name") or "?"), str(alb.get("artist") or ""), alb.get("year")
                if q and q not in _fold(f"{name} {artist} {year or ''}"):
                    continue
                self._vis_albums.append(alb)
                row = Text()
                if year:
                    row.append(f"[{year}] ", style=palette.peach)
                row.append(name, style=f"bold {palette.text}")
                if artist:
                    row.append(f"  —  {artist}", style=palette.sub)
                opts.append(Option(row, id=f"album:{len(self._vis_albums) - 1}"))
        if opts:
            ol.add_options(opts)
            ol.highlighted = 0
        else:
            ol.add_option(Option(Text("Sin coincidencias", style=palette.dim), disabled=True))
            ol.highlighted = None

    @on(Input.Changed, "#credits-search")
    def _search_changed(self, event: Input.Changed) -> None:
        self._render_list(event.value)

    @on(Input.Submitted, "#credits-search")
    def _search_submitted(self) -> None:
        ol = self.query_one("#credits-list", OptionList)
        if ol.option_count == 0 or ol.highlighted is None or not (0 <= ol.highlighted < ol.option_count):
            return
        opt = ol.get_option_at_index(ol.highlighted)
        if opt.disabled:
            return
        self._activate(opt.id)

    def on_key(self, event) -> None:
        if self.focused is self.query_one("#credits-search", Input) and event.key in ("down", "up"):
            ol = self.query_one("#credits-list", OptionList)
            (ol.action_cursor_down if event.key == "down" else ol.action_cursor_up)()
            event.stop()
            event.prevent_default()

    @on(OptionList.OptionSelected, "#credits-list")
    def _option_selected(self, event: OptionList.OptionSelected) -> None:
        self._activate(event.option.id)

    def _activate(self, oid: str | None) -> None:
        if not oid or ":" not in oid:
            return
        kind, raw_idx = oid.split(":", 1)
        if not raw_idx.isdigit():
            return
        idx = int(raw_idx)
        if self._mode == "people" and kind == "person" and idx < len(self._vis_people):
            s = self.query_one("#credits-search", Input)
            self._people_query, self._person, self._mode = s.value, self._vis_people[idx], "albums"
            self.query_one("#credits-title", Static).update(self._header())
            self.query_one("#credits-footer", Static).update(self._footer())
            s.placeholder, s.value = "Filtrar álbumes…", ""
            self._render_list("")
            self.query_one("#credits-list", OptionList).focus()
        elif self._mode == "albums" and kind == "album" and idx < len(self._vis_albums):
            alb = self._vis_albums[idx]
            self.dismiss({"action": "open_album", "album_id": alb.get("album_id"), "album": alb.get("album") or alb.get("name") or ""})

    def action_back_or_cancel(self) -> None:
        if self._mode == "albums":
            self._mode, self._person = "people", None
            s = self.query_one("#credits-search", Input)
            s.placeholder = "Buscar productor, compositor, músico o álbum…"
            self.query_one("#credits-title", Static).update(self._header())
            self.query_one("#credits-footer", Static).update(self._footer())
            s.value = self._people_query
            self._render_list(self._people_query)
            s.focus()
            return
        self.dismiss(None)


class AlbumTagsModal(ModalScreen[list[str] | None]):
    """Manage local album tags: add new tags or toggle existing ones."""

    BINDINGS = [Binding("escape", "cancel", show=False), Binding("ctrl+s", "save", show=False), Binding("enter", "save", show=False)]
    DEFAULT_CSS = """
    AlbumTagsModal { align: center middle; background: $kit-overlay; }
    #tags-box { width: 62; height: auto; max-height: 85%; background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2; }
    #tags-title, #tags-current, #tags-footer { background: $kit-modal-bg; }
    #tags-title, #tags-current { margin-bottom: 1; }
    #tags-input { background: transparent; border: round $kit-border; margin-bottom: 1; }
    #tags-input:focus { border: round $kit-border-focus; }
    #tags-list { height: auto; max-height: 12; background: $kit-modal-bg; border: round $kit-border; }
    #tags-list:focus { border: round $kit-border-focus; }
    #tags-buttons { height: auto; align: center middle; margin-top: 1; background: $kit-modal-bg; }
    AlbumTagsModal Button { margin: 0 1; }
    #tags-footer { margin-top: 1; text-align: center; }
    """

    def __init__(self, album_title: str, current_tags: list[str], all_known_tags: list[str]) -> None:
        super().__init__()
        self._album_title = album_title
        self._selected = _dedupe(list(current_tags or []))
        self._known = _dedupe(list(all_known_tags or []) + self._selected)

    def compose(self) -> ComposeResult:
        with Vertical(id="tags-box"):
            yield Static(Text.assemble(("ETIQUETAS  ", f"bold {palette.peach}"), (self._album_title, f"bold {palette.text}")), id="tags-title")
            yield Static(self._summary(), id="tags-current")
            yield Input(placeholder="Nueva etiqueta… (Enter agrega; vacío guarda)", id="tags-input")
            yield OptionList(id="tags-list")
            with Horizontal(id="tags-buttons"):
                yield Button("Guardar", variant="primary", id="tags-save")
                yield Button("Cancelar", id="tags-cancel")
            yield Static(Text("Enter / Ctrl+S guardar  ·  Espacio/click conmutar  ·  Esc cancelar", style=palette.dim), id="tags-footer")

    def on_mount(self) -> None:
        pop_in(self.query_one("#tags-box"))
        settle_pop_in(self, "#tags-box")
        self._render_tags()
        self.query_one("#tags-input", Input).focus()

    def _summary(self) -> Text:
        t = Text("Actuales: ", style=f"bold {palette.sub}")
        if not self._selected:
            t.append("Sin etiquetas", style=palette.dim)
        else:
            for i, tag in enumerate(self._selected):
                if i:
                    t.append(" · ", style=palette.dim)
                t.append(f"#{tag}", style=palette.green)
        return t

    def _render_tags(self, highlight: int | None = None) -> None:
        self.query_one("#tags-current", Static).update(self._summary())
        ol = self.query_one("#tags-list", OptionList)
        ol.clear_options()
        keys = {t.casefold() for t in self._selected}
        if not self._known:
            ol.add_option(Option(Text("Sin etiquetas creadas", style=palette.dim), disabled=True))
            return
        opts = [
            Option(
                Text.assemble((f" {'[✔]' if t.casefold() in keys else '[ ]'} ", palette.green if t.casefold() in keys else palette.dim), (t, palette.text if t.casefold() in keys else palette.sub)),
                id=f"tag:{i}",
            )
            for i, t in enumerate(self._known)
        ]
        ol.add_options(opts)
        target = 0 if highlight is None else highlight
        if 0 <= target < len(opts):
            ol.highlighted = target

    def _toggle(self, idx: int) -> None:
        if 0 <= idx < len(self._known):
            tag = self._known[idx]
            key = tag.casefold()
            if key in {t.casefold() for t in self._selected}:
                self._selected = [t for t in self._selected if t.casefold() != key]
            else:
                self._selected.append(tag)
            self._render_tags(highlight=idx)

    @on(Input.Submitted, "#tags-input")
    def _submitted(self, event: Input.Submitted) -> None:
        val = event.value.strip()
        if not val:
            self.action_save()
            return
        key = val.casefold()
        canon = next((t for t in self._known if t.casefold() == key), val)
        if not any(t.casefold() == key for t in self._known):
            self._known.append(canon)
        if key not in {t.casefold() for t in self._selected}:
            self._selected.append(canon)
        event.input.value = ""
        self._render_tags()

    @on(OptionList.OptionSelected, "#tags-list")
    def _selected_opt(self, event: OptionList.OptionSelected) -> None:
        oid = event.option.id or ""
        if oid.startswith("tag:"):
            self._toggle(int(oid.split(":", 1)[1]))

    def on_key(self, event) -> None:
        if event.key == "space" and self.focused is self.query_one("#tags-list", OptionList):
            ol = self.query_one("#tags-list", OptionList)
            if ol.highlighted is not None and ol.option_count:
                oid = ol.get_option_at_index(ol.highlighted).id or ""
                if oid.startswith("tag:"):
                    self._toggle(int(oid.split(":", 1)[1]))
                    event.stop()
                    event.prevent_default()

    @on(Button.Pressed, "#tags-save")
    def _btn_save(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#tags-cancel")
    def _btn_cancel(self) -> None:
        self.action_cancel()

    def action_save(self) -> None:
        self.dismiss(list(self._selected))

    def action_cancel(self) -> None:
        self.dismiss(None)
