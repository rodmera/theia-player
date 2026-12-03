"""Screens and modals: first-run onboarding and global search.

Onboarding follows the kit doctrine — never dump a new user into an empty
screen with an error toast. Credentials are validated live against the
server and only stored (chmod 600) once a ping succeeds.
"""

from __future__ import annotations

import asyncio
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ricekit import icons, palette
from ricekit.widgets import NavList, pop_in

from theiaplayer import anim
from theiaplayer.api import SubsonicError, make_token, normalize_server
from theiaplayer.models import SearchResults
from theiaplayer.widgets import Logo, Visualizer

def settle_pop_in(screen, box_selector: str) -> None:
    """textual 8 sharp edge: `Widget.visual_style` caches the blended text
    background while an ancestor's opacity is still animating (the cache key
    ignores ancestor opacity), so text inside a pop_in'd box keeps a smudged
    background forever. Bust the cache once the fade has finished."""

    def bust() -> None:
        for widget in screen.query(f"{box_selector}, {box_selector} *"):
            widget._visual_style = None
            widget.refresh()

    screen.set_timer(0.25, bust)

class OnboardingScreen(Screen):
    """Server + credentials, validated live. Dismisses with the config dict."""

    BINDINGS = [Binding("escape", "quit_app", "quit", show=True)]

    DEFAULT_CSS = """
    OnboardingScreen { align: center middle; }
    OnboardingScreen #onboard-box {
        width: 58; height: auto;
        border: round $kit-border-focus;
        background: $kit-modal-bg;
        padding: 1 3;
    }
    OnboardingScreen #onboard-head { height: 1; margin-bottom: 1; }
    OnboardingScreen Visualizer { margin: 0 2 0 0; }
    OnboardingScreen Input {
        background: transparent;
        border: round $kit-border;
        margin-bottom: 0;
    }
    OnboardingScreen Input:focus { border: round $kit-border-focus; }
    OnboardingScreen #onboard-status { height: 2; padding: 0 1; }
    """

    def __init__(self, server: str = "", username: str = "") -> None:
        super().__init__()
        self._server = server
        self._username = username

    def compose(self) -> ComposeResult:
        with Vertical(id="onboard-box"):
            with Horizontal(id="onboard-head"):
                yield Visualizer(bars=4)
                yield Logo()
                yield Static(
                    Text("connect to your navidrome", style=palette.dim),
                )
            yield Input(
                value=self._server,
                placeholder="server · https://music.example.com",
                id="in-server",
            )
            yield Input(value=self._username, placeholder="username", id="in-user")
            yield Input(placeholder="password", password=True, id="in-pass")
            yield Static(self._hint(), id="onboard-status")

    def _hint(self) -> Text:
        t = Text()
        t.append("enter", style=palette.blue)
        t.append(" connect  ·  ", style=palette.vfaint)
        t.append("tab", style=palette.blue)
        t.append(" next field  ·  stored locally, chmod 600", style=palette.vfaint)
        return t

    def on_mount(self) -> None:
        pop_in(self.query_one("#onboard-box"))
        settle_pop_in(self, "#onboard-box")
        target = "#in-server" if not self._server else "#in-user"
        self.query_one(target, Input).focus()
        self.set_interval(1 / 8, self._tick)
        viz = self.query_one(Visualizer)
        viz.model.energy = 0.6

    def _tick(self) -> None:
        self.query_one(Logo).tick()
        self.query_one(Visualizer).tick()

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        order = ["in-server", "in-user", "in-pass"]
        values = {i: self.query_one(f"#{i}", Input).value.strip() for i in order}
        for field in order:
            if not values[field]:
                self.query_one(f"#{field}", Input).focus()
                return
        self._connect(values["in-server"], values["in-user"], values["in-pass"])

    def _status(self, text: Text) -> None:
        status = self.query_one("#onboard-status", Static)
        status.update(text)
        pop_in(status)

    @work(exclusive=True, group="onboard")
    async def _connect(self, server: str, username: str, password: str) -> None:
        import httpx

        from theiaplayer.api import SubsonicClient

        server = normalize_server(server)
        token, salt = make_token(password)
        spin = Text()
        spin.append(f"{anim.spinner(0)} ", style=palette.blue)
        spin.append(f"pinging {server} …", style=palette.sub)
        self._status(spin)
        client = SubsonicClient(server, username, token, salt, art_dir=self.app.dirs.cache_dir / "art")
        try:
            body = await client.ping()
        except SubsonicError as e:
            fail = Text()
            fail.append(f"{icons.CROSS_CIRCLE} ", style=palette.red)
            fail.append(str(e), style=palette.red)
            self._status(fail)
            self.query_one("#in-pass", Input).focus()
            return
        except (httpx.HTTPError, OSError) as e:
            fail = Text()
            fail.append(f"{icons.CROSS_CIRCLE} ", style=palette.red)
            fail.append(f"can't reach server: {e}", style=palette.red)
            self._status(fail)
            return
        finally:
            await client.close()

        okay = Text()
        okay.append(f"{icons.CHECK_CIRCLE} ", style=palette.green)
        server_kind = body.get("type", "subsonic")
        okay.append(f"connected — {server_kind} {body.get('serverVersion', '')}", style=palette.green)
        self._status(okay)
        self.dismiss({"server": server, "username": username, "token": token, "salt": salt})

    def action_quit_app(self) -> None:
        self.app.exit()

class InputModal(ModalScreen):
    """One-line text prompt (e.g. a new playlist name). Dismisses with the
    entered string, or None on escape."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    DEFAULT_CSS = """
    InputModal { align: center middle; background: $kit-overlay; }
    InputModal #input-box {
        width: 52; height: auto;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    InputModal Static { background: $kit-modal-bg; }
    InputModal Input { background: transparent; border: round $kit-border; }
    InputModal Input:focus { border: round $kit-border-focus; }
    """

    def __init__(self, title: str, placeholder: str = "") -> None:
        super().__init__()
        self._title = title
        self._placeholder = placeholder

    def compose(self) -> ComposeResult:
        with Vertical(id="input-box"):
            yield Static(Text(self._title, style=f"bold {palette.sub}"))
            yield Input(placeholder=self._placeholder, id="input-value")

    def on_mount(self) -> None:
        pop_in(self.query_one("#input-box"))
        settle_pop_in(self, "#input-box")
        self.query_one("#input-value", Input).focus()

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        value = event.value.strip()
        self.dismiss(value or None)

    def action_cancel(self) -> None:
        self.dismiss(None)

class LyricsModal(ModalScreen):
    """Scrollable lyrics overlay. Dismiss with Escape, q, L, l, or Enter."""

    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("q", "cancel", show=False),
        Binding("L,l", "cancel", show=False),
        Binding("enter", "cancel", show=False),
        Binding("j,down", "scroll_down", show=False),
        Binding("k,up", "scroll_up", show=False),
        Binding("space", "app_play_pause", show=False),
        Binding("n", "app_next_track", show=False),
        Binding("b", "app_prev_track", show=False),
        Binding("left", "app_seek_back", show=False),
        Binding("right", "app_seek_fwd", show=False),
        Binding("shift+left", "app_seek_back_big", show=False),
        Binding("shift+right", "app_seek_fwd_big", show=False),
    ]

    DEFAULT_CSS = """
    LyricsModal { align: center middle; background: $kit-overlay; }
    LyricsModal #lyrics-box {
        width: 72; height: 80%; max-height: 40;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    LyricsModal #lyrics-title { margin-bottom: 1; }
    LyricsModal VerticalScroll { height: 1fr; }
    LyricsModal VerticalScroll Static { background: $kit-modal-bg; }
    LyricsModal #lyrics-footer { height: 1; color: $text-muted; text-align: center; margin-top: 1; }
    LyricsModal .lyrics-line {
        height: auto;
        content-align: center middle;
        text-align: center;
        padding: 0 1;
        color: $text-disabled;
        transition: color 150ms;
    }
    LyricsModal .lyrics-line.active {
        color: #00ffcc;
        text-style: bold;
    }
    """

    def __init__(self, song_title: str, artist: str, lines: list[dict]) -> None:
        super().__init__()
        self._song_title = song_title
        self._artist = artist
        self._lines = lines
        self._is_synced = any(l.get("start") is not None for l in self._lines)
        self._line_widgets: list[Static] = []
        self._current_active_idx = -1

    def compose(self) -> ComposeResult:
        with Vertical(id="lyrics-box"):
            header = Text(no_wrap=True, overflow="ellipsis")
            header.append(self._song_title, style=f"bold {palette.sub}")
            header.append(f"  {self._artist}", style=palette.dim)
            yield Static(header, id="lyrics-title")
            with VerticalScroll(id="lyrics-scroll"):
                self._line_widgets = []
                for line in self._lines:
                    text = line.get("value", "")
                    widget = Static(text or " ", classes="lyrics-line")
                    self._line_widgets.append(widget)
                    yield widget
            yield Static(Text("  [L / Esc / q / Enter] Cerrar letras  ·  [j / k] Desplazar", style=palette.dim), id="lyrics-footer")

    def on_mount(self) -> None:
        pop_in(self.query_one("#lyrics-box"))
        settle_pop_in(self, "#lyrics-box")

    def on_key(self, event) -> None:
        key = event.key.lower()
        if key in ("escape", "q", "l", "enter"):
            self.action_cancel()
            event.stop()
            event.prevent_default()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_app_play_pause(self) -> None:
        if hasattr(self.app, "action_play_pause"):
            self.app.action_play_pause()

    def action_app_next_track(self) -> None:
        if hasattr(self.app, "action_next_track"):
            self.app.action_next_track()

    def action_app_prev_track(self) -> None:
        if hasattr(self.app, "action_prev_track"):
            self.app.action_prev_track()

    def action_app_seek_back(self) -> None:
        if hasattr(self.app, "action_seek"):
            self.app.action_seek(-5)

    def action_app_seek_fwd(self) -> None:
        if hasattr(self.app, "action_seek"):
            self.app.action_seek(5)

    def action_app_seek_back_big(self) -> None:
        if hasattr(self.app, "action_seek"):
            self.app.action_seek(-30)

    def action_app_seek_fwd_big(self) -> None:
        if hasattr(self.app, "action_seek"):
            self.app.action_seek(30)

    def action_scroll_down(self) -> None:
        try:
            self.query_one("#lyrics-scroll", VerticalScroll).scroll_down()
        except Exception:
            pass

    def action_scroll_up(self) -> None:
        try:
            self.query_one("#lyrics-scroll", VerticalScroll).scroll_up()
        except Exception:
            pass

    def update_time(self, time_sec: float) -> None:
        """Update synchronized lyrics scroll position based on player time (seconds)."""
        if not self._is_synced or not self._line_widgets:
            return
        
        time_ms = time_sec * 1000
        active_idx = -1
        for i, line in enumerate(self._lines):
            start = line.get("start")
            if start is not None and start <= time_ms:
                active_idx = i
            else:
                break
        
        if active_idx != self._current_active_idx and active_idx >= 0:
            # Desmarcar anterior
            if self._current_active_idx >= 0 and self._current_active_idx < len(self._line_widgets):
                self._line_widgets[self._current_active_idx].remove_class("active")
            
            # Destacar nuevo
            self._line_widgets[active_idx].add_class("active")
            self._current_active_idx = active_idx
            
            # Scroll suave para centrar
            try:
                scroll = self.query_one("#lyrics-scroll", VerticalScroll)
                scroll.scroll_to_widget(self._line_widgets[active_idx], animate=True)
            except Exception:
                pass


class SearchModal(ModalScreen):
    """Global search over artists, albums and songs — debounced, grouped with category tabs.

    Dismisses with ("song", songs, index) | ("song-queue", song, play_next)
    | ("album-queue", album, play_next) | ("album", album) | ("artist", artist) | None.
    """

    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("down", "to_list", show=False),
        Binding("a", "queue_item(False)", show=False),
        Binding("A", "queue_item(True)", show=False),
        Binding("left", "prev_tab", show=False),
        Binding("right", "next_tab", show=False),
        Binding("h", "prev_tab", show=False),
        Binding("l", "next_tab", show=False),
        Binding("ctrl+left", "prev_tab", show=False),
        Binding("ctrl+right", "next_tab", show=False),
        Binding("ctrl+one", "set_tab('all')", show=False),
        Binding("ctrl+two", "set_tab('songs')", show=False),
        Binding("ctrl+three", "set_tab('albums')", show=False),
        Binding("ctrl+four", "set_tab('artists')", show=False),
    ]

    DEFAULT_CSS = """
    SearchModal { align: center middle; background: $kit-overlay; }
    SearchModal #search-box {
        width: 72; height: 80%; max-height: 26; min-height: 12;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 1;
        overflow-y: hidden;
    }
    SearchModal Input { background: transparent; border: round $kit-border; }
    SearchModal Input:focus { border: round $kit-border-focus; }
    SearchModal #search-tabs { height: 1; margin: 0 1; }
    SearchModal #search-results {
        height: 1fr;
        text-wrap: nowrap; text-overflow: ellipsis;
    }
    SearchModal #search-hint { padding: 1 1 0 1; }
    """

    def __init__(self, initial_query: str = "") -> None:
        super().__init__()
        self._initial_query = initial_query
        self._results = SearchResults()
        self._active_tab = "all"

    def compose(self) -> ComposeResult:
        with Vertical(id="search-box"):
            yield Input(placeholder="search the library", id="search-input")
            yield Static(self._render_tabs(), id="search-tabs")
            yield NavList(id="search-results")
            yield Static(self._hint(), id="search-hint")

    def _render_tabs(self) -> Text:
        t = Text()
        counts = {
            "all": len(self._results.songs) + len(self._results.albums) + len(self._results.artists),
            "songs": len(self._results.songs),
            "albums": len(self._results.albums),
            "artists": len(self._results.artists),
        }
        labels = [
            ("all", f"todas ({counts['all']})"),
            ("songs", f"canciones ({counts['songs']})"),
            ("albums", f"álbumes ({counts['albums']})"),
            ("artists", f"artistas ({counts['artists']})"),
        ]
        for idx, (cid, label) in enumerate(labels):
            if idx > 0:
                t.append("  ·  ", style=palette.vfaint)
            if self._active_tab == cid:
                t.append(f"[{label}]", style=f"bold {palette.blue}")
            else:
                t.append(f" {label} ", style=palette.dim)
        return t

    def _hint(self) -> Text:
        t = Text()
        hints = (
            ("enter", "play"),
            ("a", "queue"),
            ("A", "play next"),
            ("←/→", "tab"),
            ("esc", "close"),
        )
        for i, (key, desc) in enumerate(hints):
            if i > 0:
                t.append("  ·  ", style=palette.vfaint)
            t.append(key, style=palette.blue)
            t.append(f" {desc}", style=palette.dim)
        return t

    def action_next_tab(self) -> None:
        tab_ids = ["all", "songs", "albums", "artists"]
        idx = tab_ids.index(self._active_tab)
        self._active_tab = tab_ids[(idx + 1) % len(tab_ids)]
        self._render_results()

    def action_prev_tab(self) -> None:
        tab_ids = ["all", "songs", "albums", "artists"]
        idx = tab_ids.index(self._active_tab)
        self._active_tab = tab_ids[(idx - 1) % len(tab_ids)]
        self._render_results()

    def action_set_tab(self, tab: str) -> None:
        if tab in ("all", "songs", "albums", "artists") and tab != self._active_tab:
            self._active_tab = tab
            self._render_results()

    @on(events.Click, "#search-tabs")
    def _tabs_clicked(self, event: events.Click) -> None:
        self.action_next_tab()

    def _highlighted_song(self):
        """The Song under the results cursor, or None."""
        ol = self.query_one("#search-results", NavList)
        if ol.highlighted is None:
            return None
        option = ol.get_option_at_index(ol.highlighted)
        if option.id and option.id.startswith("song:"):
            return self._results.songs[int(option.id.split(":", 1)[1])]
        return None

    def action_queue_item(self, play_next: bool) -> None:
        ol = self.query_one("#search-results", NavList)
        if ol.highlighted is None:
            return
        option = ol.get_option_at_index(ol.highlighted)
        if not option.id:
            return
        kind, _, idx_str = option.id.partition(":")
        idx = int(idx_str)
        if kind == "song":
            song = self._results.songs[idx]
            self.dismiss(("song-queue", song, play_next))
        elif kind == "album":
            album = self._results.albums[idx]
            self.dismiss(("album-queue", album, play_next))

    def action_queue_song(self, play_next: bool) -> None:
        self.action_queue_item(play_next)

    def on_mount(self) -> None:
        pop_in(self.query_one("#search-box"))
        settle_pop_in(self, "#search-box")
        inp = self.query_one("#search-input", Input)
        inp.focus()
        if self._initial_query:
            inp.value = self._initial_query
            inp.cursor_position = len(self._initial_query)
            self._search(self._initial_query, debounce=False)

    @on(Input.Changed, "#search-input")
    def _changed(self, event: Input.Changed) -> None:
        query = event.value.strip()
        if len(query) >= 2:
            self._search(query, debounce=True)
        else:
            self.workers.cancel_group(self, "search")
            self._results = SearchResults()
            self._render_results()

    @on(Input.Submitted, "#search-input")
    def _submitted(self, event: Input.Submitted) -> None:
        ol = self.query_one("#search-results", NavList)
        if ol.highlighted is not None and ol.option_count > 0:
            option = ol.get_option_at_index(ol.highlighted)
            if not option.disabled:
                self._select_option(option.id)
                return
        query = event.value.strip()
        if len(query) >= 2:
            self._search(query, debounce=False)

    @work(exclusive=True, group="search")
    async def _search(self, query: str, debounce: bool = True) -> None:
        if debounce:
            await asyncio.sleep(0.20)
        try:
            results = await self.app.client.search(query)
        except Exception:
            return
        inp = self.query_one("#search-input", Input)
        if inp.value.strip() != query:
            return
        self._results = results
        self._render_results()

    def _render_results(self) -> None:
        ol = self.query_one("#search-results", NavList)
        ol.clear_options()
        res = self._results
        opts: list[Option] = []

        try:
            tabs_widget = self.query_one("#search-tabs", Static)
            tabs_widget.update(self._render_tabs())
        except Exception:
            pass

        def header(label: str) -> None:
            opts.append(Option(Text(f" {label}", style=f"bold {palette.dim}"), disabled=True))

        show_songs = self._active_tab in ("all", "songs")
        show_albums = self._active_tab in ("all", "albums")
        show_artists = self._active_tab in ("all", "artists")

        if show_songs and res.songs:
            if self._active_tab == "all":
                header("canciones")
            for i, s in enumerate(res.songs):
                row = Text("  ", no_wrap=True, overflow="ellipsis")
                row.append(anim.NOTE_FRAMES[0] + " ", style=palette.blue)
                row.append(s.title, style=palette.text)
                row.append(f"  {s.artist}", style=palette.dim)
                opts.append(Option(row, id=f"song:{i}"))

        if show_albums and res.albums:
            if self._active_tab == "all":
                header("álbumes")
            for i, a in enumerate(res.albums):
                row = Text("  ", no_wrap=True, overflow="ellipsis")
                row.append("◉ ", style=palette.mauve)
                row.append(a.name, style=palette.text)
                row.append(f"  {a.artist}", style=palette.dim)
                if a.year:
                    row.append(f" · {a.year}", style=palette.faint)
                opts.append(Option(row, id=f"album:{i}"))

        if show_artists and res.artists:
            if self._active_tab == "all":
                header("artistas")
            for i, a in enumerate(res.artists):
                row = Text("  ", no_wrap=True, overflow="ellipsis")
                row.append(f"{icons.USER} ", style=palette.peach)
                row.append(a.name, style=palette.text)
                row.append(f"  {a.album_count} albums", style=palette.dim)
                opts.append(Option(row, id=f"artist:{i}"))

        if not opts:
            opts.append(Option(Text("  no matches", style=palette.dim), disabled=True))
        ol.add_options(opts)
        first = next((i for i, o in enumerate(opts) if not o.disabled), None)
        if first is not None:
            ol.highlighted = first

    def action_to_list(self) -> None:
        ol = self.query_one("#search-results", NavList)
        if ol.option_count:
            ol.focus()

    def _select_option(self, oid: str | None) -> None:
        if not oid:
            return
        kind, _, idx = oid.partition(":")
        i = int(idx)
        if kind == "song":
            self.dismiss(("song", self._results.songs, i))
        elif kind == "album":
            self.dismiss(("album", self._results.albums[i]))
        elif kind == "artist":
            self.dismiss(("artist", self._results.artists[i]))

    @on(OptionList.OptionSelected, "#search-results")
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self._select_option(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)

class AudioDeviceSwitcherModal(ModalScreen):
    """Modal to switch between different audio output devices."""

    DEFAULT_CSS = """
    AudioDeviceSwitcherModal { align: center middle; background: $kit-overlay; }
    AudioDeviceSwitcherModal #device-box {
        width: 52; height: auto; max-height: 18;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    AudioDeviceSwitcherModal #device-title { margin-bottom: 1; }
    AudioDeviceSwitcherModal OptionList { height: auto; max-height: 10; border: none; }
    """

    def __init__(self, devices: list[dict], active_device: str) -> None:
        super().__init__()
        self._devices = devices
        self._active_device = active_device

    def compose(self) -> ComposeResult:
        with Vertical(id="device-box"):
            yield Static(Text("Select Audio Output Device:", style=f"bold {palette.sub}"), id="device-title")
            options = []
            for d in self._devices:
                name = d.get("name", "auto")
                desc = d.get("description", name)
                label = f"● {desc}" if name == self._active_device else f"  {desc}"
                options.append(Option(label, id=name))
            yield OptionList(*options, id="device-list")

    def on_mount(self) -> None:
        pop_in(self.query_one("#device-box"))
        settle_pop_in(self, "#device-box")
        ol = self.query_one("#device-list", OptionList)
        ol.focus()
        try:
            idx = next((i for i, d in enumerate(self._devices) if d.get("name") == self._active_device), 0)
            ol.highlighted = idx
        except Exception:
            pass

    @on(OptionList.OptionSelected)
    def on_select(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)

    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("q", "cancel", show=False),
    ]

# ── Equalizer ─────────────────────────────────────────────────────────────────

PRESETS: dict[str, list[float]] = {
    "flat":       [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "bass":       [6.0, 5.0, 4.0, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "rock":       [4.0, 3.0, -1.0, -2.0, -1.0, 0.0, 1.0, 2.0, 3.0, 4.0],
    "pop":        [-2.0, -1.0, 0.0, 2.0, 4.0, 4.0, 2.0, 0.0, -1.0, -2.0],
    "vocal":      [-4.0, -3.0, -2.0, 0.0, 3.0, 4.0, 3.0, 1.0, -1.0, -3.0],
    "electronic": [5.0, 4.0, 1.0, 0.0, -1.0, 2.0, 1.0, 3.0, 4.0, 5.0],
    "classical":  [4.0, 3.0, 2.0, 2.0, -1.0, -1.0, 0.0, 2.0, 3.0, 4.0],
    "jazz":       [3.0, 2.0, 1.0, 2.0, -1.0, -1.0, 0.0, 1.0, 2.0, 3.0],
    "acoustic":   [3.0, 2.0, 0.0, 1.0, 2.0, 2.0, 1.0, 2.0, 3.0, 2.0],
}


def resolve_genre_preset(genre: str | None) -> str:
    """Map a song genre string to the optimal equalizer preset curve."""
    if not genre:
        return "flat"
    g = genre.lower()
    if any(k in g for k in ("electronic", "synth", "techno", "house", "electro", "ambient", "trip-hop", "downtempo", "dance")):
        return "electronic"
    if any(k in g for k in ("rock", "metal", "grunge", "punk", "alternative")):
        return "rock"
    if any(k in g for k in ("jazz", "bossa", "blues", "soul", "sophisti")):
        return "jazz"
    if any(k in g for k in ("classical", "orchestral", "soundtrack", "modern classical")):
        return "classical"
    if any(k in g for k in ("acoustic", "folk", "singer", "country")):
        return "acoustic"
    if any(k in g for k in ("vocal", "chanson", "cabaret")):
        return "vocal"
    if any(k in g for k in ("hip hop", "rap", "r&b", "trap", "reggae")):
        return "bass"
    if any(k in g for k in ("pop", "disco")):
        return "pop"
    return "flat"

class PlaylistPickerModal(ModalScreen):
    """Interactive multi-select playlist picker."""

    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("space", "toggle_highlighted", show=False),
        Binding("ctrl+s", "confirm", show=False),
    ]

    DEFAULT_CSS = """
    PlaylistPickerModal { align: center middle; background: $kit-overlay; }
    PlaylistPickerModal #playlist-picker-box {
        width: 46; height: auto; max-height: 85%;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 1;
    }
    PlaylistPickerModal #playlist-picker-title { padding: 0 1 1 1; text-style: bold; }
    PlaylistPickerModal #playlist-picker-list { height: auto; max-height: 18; }
    """

    def __init__(self, title: str, playlists: list) -> None:
        super().__init__()
        self._title = title
        self._playlists = playlists
        self.selected_ids: set[str] = set()

    def compose(self) -> ComposeResult:
        with Vertical(id="playlist-picker-box"):
            yield Static(Text(self._title, style=f"bold {palette.sub}"), id="playlist-picker-title")
            yield NavList(id="playlist-picker-list")

    def on_mount(self) -> None:
        pop_in(self.query_one("#playlist-picker-box"))
        self._render_options()
        self.query_one("#playlist-picker-list").focus()

    def _render_options(self, highlight_idx: int | None = None) -> None:
        ol = self.query_one("#playlist-picker-list", NavList)
        
        options = []
        for p in self._playlists:
            is_sel = p.id in self.selected_ids
            box = "[\u2714]" if is_sel else "[ ]"  # ✔ or empty
            style = palette.green if is_sel else palette.dim
            row = Text()
            row.append(f" {box} ", style=style)
            row.append(p.name, style=palette.text)
            options.append(Option(row, id=f"pl:{p.id}"))
            
        options.append(Option(Text(f"  {icons.PLUS} new playlist…", style=palette.sub), id="pl-new"))
        options.append(Option(Text(f"  {icons.LIST} Add to selected ({len(self.selected_ids)})", style=palette.mauve), id="pl-done"))
        
        ol.clear_options()
        ol.add_options(options)
            
        if highlight_idx is not None and highlight_idx < len(options):
            ol.highlighted = highlight_idx

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        choice = event.option.id
        if not choice:
            return
            
        if choice == "pl-new":
            self.dismiss({"action": "new", "playlist_ids": []})
        elif choice == "pl-done":
            self.dismiss({"action": "add", "playlist_ids": list(self.selected_ids)})
        else:
            pid = choice.split(":", 1)[1]
            if pid in self.selected_ids:
                self.selected_ids.remove(pid)
            else:
                self.selected_ids.add(pid)
            self._render_options(highlight_idx=self.query_one("#playlist-picker-list", NavList).highlighted)

    def action_toggle_highlighted(self) -> None:
        ol = self.query_one("#playlist-picker-list", NavList)
        idx = ol.highlighted
        if idx is None:
            return
        opt = ol.get_option_at_index(idx)
        if opt and opt.id and opt.id.startswith("pl:"):
            pid = opt.id.split(":", 1)[1]
            if pid in self.selected_ids:
                self.selected_ids.remove(pid)
            else:
                self.selected_ids.add(pid)
            self._render_options(highlight_idx=idx)

    def action_confirm(self) -> None:
        self.dismiss({"action": "add", "playlist_ids": list(self.selected_ids)})

    def action_cancel(self) -> None:
        self.dismiss(None)


