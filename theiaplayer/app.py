"""NaviTui — the app.

Songs-first: one sidebar of ways-to-list-tracks (views + playlists), one big
tracks pane, cover + queue on the right. No tabs, no album browsing — albums
and artists only exist inside search.

Cache-first everywhere: every pane renders from the last-known JSON cache
instantly, then a worker fetches fresh rows and swaps them in silently.
One 8fps heartbeat drives every animation (logo shimmer, visualizer,
progress pulse, marquee, spinners); each tick repaints only a few cells.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
import time
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from ricekit import KitApp, icons, palette
from ricekit.modals import HelpModal
from ricekit.storage import AppDirs
from ricekit.widgets import NavList, Splitter

import sys
from theiaplayer import anim, config as playerconfig, discord_rpc, player as playermod
if sys.platform == "darwin":
    from theiaplayer import nowplaying_mac as mprismod
else:
    from theiaplayer import mpris as mprismod
from theiaplayer.api import SubsonicClient, SubsonicError
from theiaplayer.art import CoverArt
from theiaplayer.models import Album, Artist, Playlist, Song
from theiaplayer.playqueue import PlayQueue
from theiaplayer.screens import InputModal, LyricsModal, OnboardingScreen, SearchModal, PlaylistPickerModal, SpotlightModal
from theiaplayer.widgets import ClickList, Logo, NowPlaying, PAUSE_GLYPH, PLAY_GLYPH, QueueList, SidebarList

VIEWS = [
    ("home", "home"),
    ("all-songs", "all tracks"),
    ("newest", "recently added"),
    ("recent", "recently played"),
    ("frequent", "most played"),
    ("starred", "starred"),
    ("radio", "radio en vivo"),
    ("shuffle-all", "shuffle everything"),
]
VIEW_LABELS = dict(VIEWS)

ALBUM_VIEWS = [
    ("albums-all", "todos"),
    ("albums-newest", "recientes"),
    ("albums-frequent", "más escuchados"),
    ("albums-random", "aleatorio"),
    ("albums-starred", "favoritos"),
]
ALBUM_VIEW_LABELS = dict(ALBUM_VIEWS)
ALBUM_LIST_TYPES = {
    "albums-all": "alphabeticalByName",
    "albums-newest": "newest",
    "albums-frequent": "frequent",
    "albums-random": "random",
    "albums-starred": "starred",
}


_CACHED_GEMINI_KEY: str | None = None

def get_gemini_api_key() -> str | None:
    """Resolve GEMINI_API_KEY from process environment or common .env files with in-memory caching."""
    global _CACHED_GEMINI_KEY
    if _CACHED_GEMINI_KEY:
        return _CACHED_GEMINI_KEY

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if api_key:
        _CACHED_GEMINI_KEY = api_key
        return api_key

    for env_file in (
        os.path.expanduser("~/.openclaw/.env"),
        os.path.expanduser("~/.openclaw/workspace/.env"),
        os.path.expanduser("~/.config/theia-player/.env"),
        os.path.expanduser("~/.bashrc"),
        os.path.expanduser("~/.zshrc"),
    ):
        if os.path.exists(env_file):
            try:
                with open(env_file, "r", encoding="utf-8", errors="ignore") as ef:
                    for line in ef:
                        line = line.strip()
                        if line.startswith("export "):
                            line = line[7:].strip()
                        if line.startswith("GEMINI_API_KEY="):
                            val = line.split("=", 1)[1].strip().strip("\"'")
                            if val:
                                os.environ["GEMINI_API_KEY"] = val
                                _CACHED_GEMINI_KEY = val
                                return val
                        elif line.startswith("GOOGLE_API_KEY="):
                            val = line.split("=", 1)[1].strip().strip("\"'")
                            if val:
                                os.environ["GOOGLE_API_KEY"] = val
                                _CACHED_GEMINI_KEY = val
                                return val
            except Exception:
                pass
    return None

HELP_SECTIONS = [
    (
        "playback",
        [
            ("space", "play / pause"),
            ("enter / double-click", "play (track, view, playlist)"),
            ("n / b", "next / previous track"),
            ("← / →", "seek 5s   (shift: 30s)"),
            ("- / +", "volume down / up"),
            ("m", "mute"),
            ("s", "toggle shuffle"),
            ("r", "cycle repeat  off → all → one"),
        ],
    ),
    (
        "queue",
        [
            ("a", "add track to queue"),
            ("A", "play track next"),
            ("x", "remove track (in queue panel)"),
            ("X", "clear queue"),
            ("ctrl+↑ / ctrl+↓", "move track up / down in queue"),
            ("", "played tracks dim out — scroll up for history"),
        ],
    ),
    (
        "library",
        [
            ("j / k / g / G", "move in lists"),
            ("h / l", "previous / next panel"),
            ("/", "search  (enter play · a queue · A play next)"),
            ("p", "add track to a playlist"),
            ("f", "star / unstar track"),
            ("1-5", "rate track (0 = remove rating)"),
            ("v", "toggle track selection  (a/A/f apply to all selected)"),
            ("e / E", "go to album / artist of highlighted track"),
            ("L", "show / scroll lyrics of current track"),
            ("S", "create share link (copies to clipboard)"),
            ("R", "refresh from server"),
        ],
    ),
    (
        "app",
        [
            ("N", "toggle desktop notifications"),
            ("t", "cycle kit themes"),
            ("T", "theme picker (live preview)"),
            ("?", "this help"),
            ("q", "quit"),
        ],
    ),
]

APP_STARTED: bool = False

def _run_gemini_spotlight_query(album_name: str, artist_name: str) -> dict | None:
    api_key = get_gemini_api_key()
    if not api_key:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        prompt = (
            f"Devuelve exclusivamente un objeto JSON plano con la siguiente estructura exacta, sin Markdown ni bloques de código, "
            f"sobre el álbum '{album_name}' del artista '{artist_name}':\n"
            f"{{\n"
            f"  \"album\": \"Nombre del álbum\",\n"
            f"  \"artist\": \"Nombre del artista\",\n"
            f"  \"year\": \"Año de lanzamiento (ej. 1983)\",\n"
            f"  \"label\": \"Sello discográfico (ej. Sire Records)\",\n"
            f"  \"genre\": \"Géneros musicales (ej. New Wave / Synth-Pop)\",\n"
            f"  \"producer\": \"Productor o ingenieros de mezcla (ej. George Martin)\",\n"
            f"  \"composers\": \"Compositores principales (ej. Lennon / McCartney)\",\n"
            f"  \"key_musicians\": \"Músicos destacados e instrumentos (ej. Ringo Starr (batería))\",\n"
            f"  \"trivia\": \"Dato curioso, anécdota de grabación o trivia interesante en un solo párrafo largo y fascinante (en español neutro) de no más de 3-4 líneas.\",\n"
            f"  \"booklet_notes\": \"Notas extendidas estilo cuadernillo digital (Liner Notes), incluyendo detalles musicales pista por pista o contexto histórico en 2-3 párrafos detallados.\"\n"
            f"}}\n"
            f"Sé sumamente preciso y verídico históricamente en los datos."
        )
        response = None
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash",
                contents=prompt
            )
        finally:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
        if not response or not response.text:
            return None
        cleaned_text = response.text.strip()
        if cleaned_text.startswith("```"):
            lines_text = cleaned_text.splitlines()
            if lines_text[0].startswith("```"):
                lines_text = lines_text[1:]
            if lines_text[-1].startswith("```"):
                lines_text = lines_text[:-1]
            cleaned_text = "\n".join(lines_text).strip()
        data = json.loads(cleaned_text)
        data["status"] = "cached"
        return data
    except Exception:
        return None


class TheIAPlayerApp(KitApp):
    TITLE = "theia-player"

    BINDINGS = [
        Binding("space", "play_pause", "play/pause"),
        Binding("n", "next_track", "next"),
        Binding("b", "prev_track", show=False),
        Binding("slash", "search", "search"),
        Binding("s", "toggle_shuffle", "shuffle"),
        Binding("r", "cycle_repeat", "repeat"),
        Binding("left", "seek(-5)", show=False),
        Binding("right", "seek(5)", show=False),
        Binding("shift+left", "seek(-30)", show=False),
        Binding("shift+right", "seek(30)", show=False),
        Binding("minus", "volume(-5)", show=False),
        Binding("plus,equals_sign", "volume(5)", show=False),
        Binding("m", "mute", show=False),
        Binding("a", "enqueue(False)", show=False),
        Binding("A", "enqueue(True)", show=False),
        Binding("x", "queue_remove", show=False),
        Binding("X", "queue_clear", show=False),
        Binding("ctrl+up", "queue_move(-1)", show=False),
        Binding("ctrl+down", "queue_move(1)", show=False),
        Binding("f", "star", show=False),
        Binding("p", "playlist_add", show=False),
        Binding("e", "go_to_album", show=False),
        Binding("E", "go_to_artist", show=False),
        Binding("v", "toggle_selection", show=False),
        Binding("S", "share", show=False),
        Binding("h", "focus_panel(-1)", show=False),
        Binding("l", "focus_panel(1)", show=False),
        Binding("R", "refresh", show=False),
        Binding("t", "cycle_kit_theme", "theme"),
        Binding("T", "change_theme", show=False),
        Binding("i", "toggle_pin", "pin to fav", show=True),
        Binding("question_mark", "help", "help"),
        Binding("N", "toggle_notifications", "silent", show=True),
        Binding("P", "toggle_private_mode", "private", show=True),
        Binding("L", "show_lyrics", "lyrics", show=True),
        Binding("C", "copy_text", "roon credits", show=True),
        Binding("ctrl+e,y", "show_equalizer", "eq", show=True),
        Binding("ctrl+g", "switch_server", "switch server", show=True),
        Binding("ctrl+d", "switch_audio_device", "audio device", show=True),
        Binding("ctrl+s", "show_signal_path", "signal path", show=True),
        Binding("ctrl+f", "show_focus_filter", "focus filter", show=True),
        Binding("ctrl+w", "show_moods", "ambientes", show=True),
        Binding("ctrl+v", "show_album_versions", "versions", show=True),
        Binding("Z,ctrl+t", "show_sleep_timer", "sleep timer", show=True),
        Binding("V", "cycle_visualizer_style", "visualizer", show=True),
        Binding("I", "show_listening_stats", "stats", show=True),
        Binding("backspace,escape,alt+left", "go_back", "volver", show=True),
        Binding("alt+a", "filter_albums", "albums", show=False),
        Binding("alt+s", "filter_singles", "singles/EPs", show=False),
        Binding("alt+o", "filter_all", "all releases", show=False),
        Binding("q", "quit", "quit"),
    ]
    STATIC_BINDINGS = tuple(BINDINGS)

    CSS = """
    #topbar { height: 1; padding: 0 1; }
    #topbar #status { width: 1fr; text-align: right; }

    #main { height: 1fr; }
    NavList { text-wrap: nowrap; text-overflow: ellipsis; }
    .panel { border: round $kit-border; }
    .panel:focus-within { border: round $kit-border-focus; }
    .panel NavList { height: 1fr; }
    #sidebar-panel { width: 26; }
    #tracks-panel { width: 1fr; }
    #side { width: 36; }
    #art-panel { height: 40%; min-height: 12; border: round $kit-border; }
    #queue-panel { height: 1fr; border: round $kit-border; }

    NowPlaying.playing { border: round $kit-border-alt; }
    #sidebar-list {
        scrollbar-size: 1 1;
        scrollbar-color: $kit-border;
        scrollbar-color-hover: $kit-border-focus;
        scrollbar-color-active: $kit-border-focus;
    }
    """

    def __init__(self, client: SubsonicClient | None = None, ao: str | None = None, player: Any | None = None) -> None:
        # Load config BEFORE super().__init__() so we can patch class BINDINGS
        self.dirs = AppDirs("theia-player")
        self._audio_cache_dir = self.dirs.cache_dir / "audio"
        self._audio_cache_dir.mkdir(parents=True, exist_ok=True)
        self._active_downloads: set[str] = set()
        _pcfg = playerconfig.load(self.dirs.config_file.parent)
        playerconfig.write_default(self.dirs.config_file.parent)
        TheIAPlayerApp.BINDINGS = playerconfig.build_bindings(_pcfg.get("keybinds", {}))

        super().__init__()
        self._pcfg = _pcfg
        self.client: SubsonicClient | None = client
        self._ao = ao
        self._initial_player = player
        self.queue = PlayQueue()
        self.player = None
        self.mpris: mprismod.MprisController | None = None
        self.discord: discord_rpc.DiscordController | None = None
        self._notify_on: bool = bool(_pcfg.get("desktop_notifications", True))
        self._selection: set[str] = set()  # selected song IDs
        self.view: str = "all-songs"  # sidebar view id (or "pl:<id>", or "artist:<id>")
        self._view_history: list[str] = []  # view navigation history stack for backspace/escape/back
        self._songs: list[Song] = []  # what the tracks pane shows
        self._albums: list[Album] = []  # album rows shown in albums-* views
        self._playlists: list[Playlist] = []
        # playback bookkeeping
        self._scrobbled = False
        self._end_failures = 0
        self._resume_position = 0.0
        self._mutations = 0
        self._last_persist = 0.0
        self._queue_scrolled_to = -2

        # new features bookkeeping
        self.private_mode: bool = False
        self.autoplay_enabled: bool = bool(_pcfg.get("autoplay", True))
        self._autoplay_loading: bool = False
        self._playback_source: str = "other"
        self.artist_release_filter: str = "all"
        self._current_artist_albums: list[Album] = []
        self._current_artist_songs: list[Song] = []
        self._current_artist_name: str = ""
        self._collapsed_folders: set[str] = set()
        self._spotlight_memory_cache: dict[str, dict] = {}
        self._spotlight_in_flight: set[str] = set()
        self._sleep_timer_end: float | None = None
        self._sleep_timer_mode: str | None = None
        self._sleep_timer_initial_vol: int = 80
        self._ipc_server = None

    def _read_spotlight(self, album_id: str | None) -> dict | None:
        """Read spotlight data with L1 in-memory cache (LRU cap 32) and L2 disk cache."""
        if not album_id:
            return None
        mem_cache = getattr(self, "_spotlight_memory_cache", None)
        if mem_cache is not None and album_id in mem_cache:
            val = mem_cache.pop(album_id)
            mem_cache[album_id] = val
            return val
        cached = self.dirs.read_cache(f"spotlight-{album_id}") if hasattr(self, "dirs") else None
        if cached:
            if mem_cache is not None:
                while len(mem_cache) >= 32:
                    mem_cache.pop(next(iter(mem_cache)))
                mem_cache[album_id] = cached
            return cached
        return None

    def _write_spotlight(self, album_id: str | None, data: dict | None) -> None:
        """Write spotlight data to L1 in-memory cache (LRU cap 32) and L2 persistent disk cache."""
        if not album_id or not data:
            return
        mem_cache = getattr(self, "_spotlight_memory_cache", None)
        if mem_cache is not None:
            if album_id in mem_cache:
                mem_cache.pop(album_id)
            while len(mem_cache) >= 32:
                mem_cache.pop(next(iter(mem_cache)))
            mem_cache[album_id] = data
        if hasattr(self, "dirs"):
            self.dirs.write_cache(f"spotlight-{album_id}", data)

    # ── layout ────────────────────────────────────────────────────────
    def compose(self):
        with Horizontal(id="topbar"):
            yield Logo(id="logo")
            yield Static(id="status")
        with Horizontal(id="main"):
            with Vertical(id="sidebar-panel", classes="panel"):
                yield SidebarList(id="sidebar-list")
            yield Splitter("#sidebar-panel", on_resized=self._persist_width, id="split1")
            with Vertical(id="tracks-panel", classes="panel"):
                yield ClickList(id="tracks-list")
            yield Splitter("#side", invert=True, on_resized=self._persist_width, id="split2")
            with Vertical(id="side"):
                yield CoverArt(id="art-panel")
                with Vertical(id="queue-panel", classes="panel"):
                    yield QueueList(id="queue-list")
        yield NowPlaying(id="now")
        yield Footer()

    def on_mount(self) -> None:
        get_gemini_api_key()
        self._loop = asyncio.get_running_loop()  # for mpv-thread callbacks
        from theiaplayer.ipc import IpcServer
        self._ipc_server = IpcServer(self)
        asyncio.create_task(self._ipc_server.start())
        state = self.dirs.load_state()
        self._notify_on = state.get("desktop_notifications", self._notify_on)
        self.init_kit(theme=state.get("theme"))

        for selector, width in (state.get("widths") or {}).items():
            try:
                self.query_one(selector).styles.width = width
            except Exception:
                pass

        self.query_one("#sidebar-panel").border_title = "tracks"
        self.query_one("#tracks-panel").border_title = "tracks"
        self.query_one("#art-panel", CoverArt).border_title = "cover"
        self.query_one("#queue-panel").border_title = "queue"
        saved_view = state.get("view", "all-songs")
        if saved_view in VIEW_LABELS or saved_view in ALBUM_VIEW_LABELS or saved_view.startswith(("pl:", "artist:", "album:")):
            self.view = saved_view

        pcfg = self._pcfg
        if self._initial_player is not None:
            self.player = self._initial_player
        else:
            self.player = playermod.create_player(
                self._mpv_position,
                self._mpv_track_end,
                ao=self._ao,
                replaygain=pcfg["replaygain"],
                gapless=pcfg["gapless"],
                replaygain_preamp=float(pcfg.get("replaygain_preamp", 0)),
                replaygain_fallback=float(pcfg.get("replaygain_fallback", -6)),
                audio_exclusive=bool(pcfg.get("audio_exclusive", False)),
            )
        default_vol = pcfg["default_volume"]
        saved_vol = int(state.get("volume", default_vol if default_vol >= 0 else 80))
        saved_vol = round(saved_vol / 5) * 5
        self.player.set_volume(saved_vol)
        
        # Apply equalizer on startup if enabled
        eq_cfg = pcfg.get("equalizer", {})
        if eq_cfg.get("enabled", False):
            self.player.set_equalizer(eq_cfg.get("bands", []))

        mpris_callbacks = {
            "play": lambda: self._loop.call_soon_threadsafe(self.action_play),
            "pause": lambda: self._loop.call_soon_threadsafe(self.action_pause),
            "play_pause": lambda: self._loop.call_soon_threadsafe(self.action_play_pause),
            "next": lambda: self._loop.call_soon_threadsafe(self.action_next_track),
            "prev": lambda: self._loop.call_soon_threadsafe(self.action_prev_track),
            "seek": lambda offset: self._loop.call_soon_threadsafe(self.action_seek, int(offset)),
            "set_position": lambda pos: self._loop.call_soon_threadsafe(self.seek_fraction, pos / (self.queue.current.duration if self.queue.current and self.queue.current.duration > 0 else 1.0)),
        }
        self.mpris = mprismod.create(mpris_callbacks)
        self.discord = discord_rpc.create(
            pcfg.get("discord_app_id", ""),
            enabled=bool(pcfg.get("discord_rich_presence", False)),
        )
        now = self.query_one("#now", NowPlaying)
        now.volume = self.player.volume

        if self.client is None:
            config = self.dirs.load_config()
            if all(config.get(k) for k in ("server", "username", "token", "salt")):
                self.client = SubsonicClient(
                    config["server"], config["username"], config["token"], config["salt"],
                    art_dir=self.dirs.cache_dir / "art",
                )

        # restore the queue exactly as it was left
        cached_queue = self.dirs.read_cache("queue")
        if cached_queue:
            self.queue = PlayQueue.from_dict(cached_queue)
            self._playback_source = str(cached_queue.get("playback_source", "other"))
            self._resume_position = float(cached_queue.get("position", 0.0))
            now.set_song(self.queue.current)
            now.set_progress(self._resume_position, self.queue.current.duration if self.queue.current else 0)
            now._title_flash = 0
            if self.mpris is not None and self.queue.current is not None:
                art_path = self.client.cached_art(self.queue.current.cover_art) if (self.client and self.queue.current.cover_art) else None
                self.mpris.set_song(self.queue.current, str(art_path) if art_path else "")
                self.mpris.set_stopped()
        now.shuffle = self.queue.shuffle
        now.repeat = self.queue.repeat
        self._render_queue()

        self.set_interval(1 / 8, self._heartbeat)
        self.set_interval(180, self._maybe_auto_refresh)

        if not playermod.MPV_AVAILABLE:
            self.notify(playermod.INSTALL_HINTS, severity="warning", timeout=15)

        if self.client is None:
            config = self.dirs.load_config()
            if not all(config.get(k) for k in ("server", "username", "token", "salt")):
                self.push_screen(
                    OnboardingScreen(config.get("server", ""), config.get("username", "")),
                    self._onboarded,
                )
                return
        self._start()
        
        # Indicar al watchdog que la app inicio correctamente
        global APP_STARTED
        APP_STARTED = True

    def _onboarded(self, config: dict | None) -> None:
        if not config:
            return
        self._save_secrets(config)
        self.client = SubsonicClient(
            config["server"], config["username"], config["token"], config["salt"],
            art_dir=self.dirs.cache_dir / "art",
        )
        self.notify("welcome to theia-player ♪", timeout=4)
        self._start()

    def _save_secrets(self, config: dict) -> None:
        path = self.dirs.config_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f'{k} = "{v}"\n' for k, v in config.items()))
        path.chmod(0o600)

    def _start(self) -> None:
        # Restore saved audio device if available
        saved_device = self.dirs.load_state().get("audio_device")
        if saved_device and self.player is not None:
            # Smart-match to handle driver switches (e.g. pipewire/ -> pulse/ or suffix changes)
            current_devices = self.player.get_audio_devices()
            target_device = saved_device
            
            distinctive = saved_device.split("/", 1)[-1] if "/" in saved_device else saved_device
            distinctive_base = distinctive.rsplit(".", 1)[0] if "." in distinctive else distinctive
            
            for dev in current_devices:
                dev_name = dev.get("name", "")
                if distinctive_base in dev_name:
                    target_device = dev_name
                    break
            
            self.player.set_audio_device(target_device)
        self._render_status()
        cached = self.dirs.read_cache("playlists")
        if cached:
            self._playlists = [Playlist.from_dict(p) for p in cached.get("playlists", [])]
        self._render_sidebar()
        sidebar = self.query_one("#sidebar-list", ClickList)
        sidebar.focus()
        self._highlight_view(self.view)
        self._load_playlists()
        
        # Load the cover art of the restored song on startup (now that client is ready)
        if self.queue.current and self.queue.current.cover_art:
            self._load_art(self.queue.current.cover_art, f"song-{self.queue.current.id}")
        self._prefetch_upcoming_spotlights()

    def _render_status(self) -> None:
        if self.client is None:
            return
        host = self.client.server.split("://", 1)[-1]
        text = Text()
        if getattr(self, "private_mode", False):
            text.append("[Private] ", style="bold #ff007f")
        if self._sleep_timer_end is not None:
            import time
            rem = max(0, int(self._sleep_timer_end - time.time()))
            mins = int(rem // 60)
            text.append(f"[💤 {mins}m] ", style="bold #a6e3a1")
        elif getattr(self, "_sleep_timer_mode", None) == "track":
            text.append("[💤 track] ", style="bold #a6e3a1")
        elif getattr(self, "_sleep_timer_mode", None) == "album":
            text.append("[💤 album] ", style="bold #a6e3a1")
        text.append(f"{self.client.username}@{host}", style=palette.dim)
        from theiaplayer import __version__
        text.append(f" · v{__version__}", style=palette.dim)
        self.query_one("#status", Static).update(text)

    # ── the heartbeat (all constant animation) ────────────────────────
    def _heartbeat(self) -> None:
        try:
            tick_n = getattr(self, "_hb_tick", 0) + 1
            self._hb_tick = tick_n
            now = getattr(self, "_cached_now", None)
            if now is None:
                now = self.query_one("#now", NowPlaying)
                self._cached_now = now
            is_playing = bool(self.player is not None and self.player.active and not self.player.paused)
            if self.player is not None:
                if getattr(self, "_last_hb_playing", None) != is_playing:
                    self._last_hb_playing = is_playing
                    now.set_playing(is_playing)
                active_flag = bool(self.player.active)
                if getattr(self, "_last_hb_active", None) != active_flag:
                    self._last_hb_active = active_flag
                    now.set_class(active_flag, "playing")
                if is_playing:
                    from theiaplayer.screens import LyricsModal
                    if isinstance(self.screen, LyricsModal):
                        self.screen.update_time(self.player.position)

            if is_playing and tick_n % 4 == 0:
                logo = getattr(self, "_cached_logo", None)
                if logo is None:
                    logo = self.query_one("#logo", Logo)
                    self._cached_logo = logo
                logo.tick()

            # Sleep timer check & fade out
            if self._sleep_timer_end is not None and self.player is not None and self.player.active:
                import time
                remaining = self._sleep_timer_end - time.time()
                if remaining <= 30.0 and remaining > 0:
                    fade_ratio = max(0.0, remaining / 30.0)
                    target_vol = int(self._sleep_timer_initial_vol * fade_ratio)
                    self.player.set_volume(max(0, target_vol))
                elif remaining <= 0:
                    self.player.set_paused(True)
                    self.player.set_volume(self._sleep_timer_initial_vol)
                    self._sleep_timer_end = None
                    self._sleep_timer_mode = None
                    self._render_status()
                    self.notify("💤 Temporizador: reproducción pausada", timeout=4)

            busy = any(
                not w.is_finished
                for w in self.workers
                if w.group in ("lib", "songs")
            )
            viz_settling = any(h > 0.01 or p > 0.01 for h, p in zip(now.viz.heights, now.viz.peaks))
            needs_now_tick = (
                is_playing
                or busy
                or viz_settling
                or now._title_flash > 0
                or now._vol_flash > 0
                or not getattr(now, "_idle_settled", False)
            )
            if needs_now_tick:
                now.tick()
                now._idle_settled = not (is_playing or viz_settling or now._title_flash > 0 or now._vol_flash > 0)

            panel = self.query_one("#tracks-panel")
            if busy:
                panel.border_subtitle = f"{anim.spinner(int(now._tick))} refreshing"
            elif panel.border_subtitle and "refreshing" in panel.border_subtitle:
                count = self.query_one("#tracks-list", NavList).option_count
                panel.border_subtitle = str(count) if count else None
        except Exception:
            return  # shutdown race: the timer can fire while widgets unmount

    # ── sidebar ───────────────────────────────────────────────────────
    def _render_sidebar(self) -> None:
        self._loading_playlists = True
        try:
            ol = self.query_one("#sidebar-list", ClickList)
            highlighted_id = None
            if ol.highlighted is not None:
                highlighted_id = ol.get_option_at_index(ol.highlighted).id
            options: list[Option] = []
            tooltip_map: dict[str, dict[str, str]] = {}

            view_descriptions = {
                "home": ("Inicio", "Vista principal", "Panel de inicio y álbum del día"),
                "all-tracks": ("Todas las canciones", "Biblioteca", "Catálogo completo de canciones"),
                "recently-added": ("Recientemente agregadas", "Biblioteca", "Últimas canciones añadidas al servidor"),
                "recently-played": ("Escuchadas recientemente", "Biblioteca", "Historial reciente de reproducción"),
                "most-played": ("Más escuchadas", "Biblioteca", "Canciones con mayor número de reproducciones"),
                "starred": ("Favoritas con estrella", "Biblioteca", "Canciones marcadas con estrella"),
                "shuffle-all": ("Mezclar todo", "Reproducción", "Mezcla aleatoria de toda la biblioteca"),
            }

            for view_id, label in VIEWS:
                row = Text(no_wrap=True, overflow="ellipsis")
                glyph, color = ("◍", palette.mauve)
                if view_id == "home":
                    glyph, color = "🏠", palette.peach
                elif view_id == "starred":
                    glyph, color = icons.STAR, palette.yellow
                elif view_id == "shuffle-all":
                    glyph, color = "◍", palette.peach
                row.append(f"{glyph} ", style=color)
                row.append(label, style=palette.text)
                options.append(Option(row, id=view_id))

                v_title, v_cat, v_desc = view_descriptions.get(view_id, (label, "Vista", ""))
                tooltip_map[view_id] = {
                    "title": v_title,
                    "category": v_cat,
                    "details": v_desc,
                    "border_title": "vista",
                }

            # Render Álbumes (album browsing section)
            options.append(Option(Text(" "), disabled=True))
            options.append(Option(Text(" álbumes", style=f"bold {palette.dim}"), disabled=True))
            album_glyphs = {
                "albums-all": "💿",
                "albums-newest": "✨",
                "albums-frequent": "🔥",
                "albums-random": "🎲",
                "albums-starred": icons.STAR,
            }
            for view_id, label in ALBUM_VIEWS:
                row = Text(no_wrap=True, overflow="ellipsis")
                glyph = album_glyphs.get(view_id, "💿")
                color = palette.mauve
                row.append(f" {glyph} ", style=color)
                row.append(label, style=palette.text)
                options.append(Option(row, id=view_id))

                tooltip_map[view_id] = {
                    "title": f"Álbumes · {label}",
                    "category": "Biblioteca",
                    "details": "Explora la biblioteca por álbumes",
                    "border_title": "álbumes",
                }

            # Render Pinned Favorites (Favorites Section)
            state = self.dirs.load_state()
            pins = state.get("pins", [])
            if pins:
                options.append(Option(Text(" "), disabled=True))
                options.append(Option(Text(" favorites", style=f"bold {palette.dim}"), disabled=True))
                for pin in pins:
                    row = Text(no_wrap=True, overflow="ellipsis")
                    glyph = "📌"
                    pin_type = "Playlist"
                    if pin["id"].startswith("artist:"):
                        glyph = "👤"
                        pin_type = "Artista"
                    elif pin["id"].startswith("album:"):
                        glyph = "💿"
                        pin_type = "Álbum"
                    elif pin["id"].startswith("pl:"):
                        glyph = icons.LIST
                    row.append(f" {glyph} ", style=palette.peach)
                    row.append(pin["name"], style=palette.text)
                    pin_option_id = f"pin:{pin['id']}"
                    options.append(Option(row, id=pin_option_id))

                    tooltip_map[pin_option_id] = {
                        "title": pin["name"],
                        "category": f"Favorito · {pin_type}",
                        "details": "Acceso rápido fijado en la barra lateral",
                        "border_title": "favorito",
                    }

            # Categorize playlists into Ambientes, Géneros, and Playlists
            mood_keywords = ["lectura", "suave", "nocturna", "work", "focus", "concentración", "chill", "relax", "ambient", "mezcla", "joyas", "80s", "top 50", "agregadas"]

            ambientes = []
            generos = []
            others = []

            for p in self._playlists:
                name_l = p.name.lower()
                if name_l.startswith(("género · ", "genre · ")):
                    generos.append(p)
                elif any(kw in name_l for kw in mood_keywords):
                    ambientes.append(p)
                else:
                    others.append(p)

            # Render Ambientes / Moods
            if ambientes:
                options.append(Option(Text(" "), disabled=True))
                options.append(Option(Text(" ambientes & modos", style=f"bold {palette.dim}"), disabled=True))
                icons_map = {
                    "lectura": "📖",
                    "suave": "☕",
                    "nocturna": "🌙",
                    "mezcla": "🔀",
                    "joyas": "💎",
                    "80s": "🎸",
                    "top 50": "🔥",
                    "agregadas": "✨",
                }
                for p in ambientes:
                    name_l = p.name.lower()
                    icon = "🎧"
                    for kw, ic in icons_map.items():
                        if kw in name_l:
                            icon = ic
                            break
                    row = Text(no_wrap=True, overflow="ellipsis")
                    row.append(f" {icon} ", style=palette.sub)
                    row.append(p.name, style=palette.text)
                    row.append(f" {p.song_count}♪", style=palette.vfaint)
                    pl_option_id = f"pl:{p.id}"
                    options.append(Option(row, id=pl_option_id))

                    dur_str = anim.fmt_time(p.duration) if getattr(p, "duration", 0) else ""
                    details_str = f"{p.song_count} canciones" + (f"  ·  {dur_str}" if dur_str else "")
                    tooltip_map[pl_option_id] = {
                        "title": p.name,
                        "category": "Ambiente / Modo",
                        "details": details_str,
                        "border_title": "ambiente",
                    }

            # Render Playlists
            if others:
                options.append(Option(Text(" "), disabled=True))
                options.append(Option(Text(" playlists", style=f"bold {palette.dim}"), disabled=True))
                current_folder = None
                for p in others:
                    row = Text(no_wrap=True, overflow="ellipsis")
                    if "/" in p.name:
                        folder, name = p.name.split("/", 1)
                        if folder != current_folder:
                            current_folder = folder
                            folder_row = Text(no_wrap=True, overflow="ellipsis")
                            is_collapsed = folder in self._collapsed_folders
                            icon = "📁" if is_collapsed else "📂"
                            folder_row.append(f" {icon} {folder}", style=f"bold {palette.peach}")
                            folder_option_id = f"folder:{folder}"
                            options.append(Option(folder_row, id=folder_option_id))

                            tooltip_map[folder_option_id] = {
                                "title": f"Carpeta: {folder}",
                                "category": "Agrupación de listas",
                                "details": "Click o enter para colapsar/expandir",
                                "border_title": "carpeta",
                            }

                        if folder in self._collapsed_folders:
                            continue
                        row.append("   ", style=palette.vfaint)
                        row.append(f"{icons.LIST} ", style=palette.lav)
                        row.append(name, style=palette.text)
                        row.append(f" {p.song_count}♪", style=palette.vfaint)
                    else:
                        current_folder = None
                        row.append(f"{icons.LIST} ", style=palette.lav)
                        row.append(p.name, style=palette.text)
                        row.append(f" {p.song_count}♪", style=palette.vfaint)

                    pl_option_id = f"pl:{p.id}"
                    options.append(Option(row, id=pl_option_id))

                    dur_str = anim.fmt_time(p.duration) if getattr(p, "duration", 0) else ""
                    details_str = f"{p.song_count} canciones" + (f"  ·  {dur_str}" if dur_str else "")
                    folder_prefix = f"Carpeta: {folder}" if "/" in p.name else "Playlist"
                    tooltip_map[pl_option_id] = {
                        "title": p.name,
                        "category": folder_prefix,
                        "details": details_str,
                        "border_title": "playlist",
                    }

            # Render Géneros
            if generos:
                options.append(Option(Text(" "), disabled=True))
                options.append(Option(Text(" géneros", style=f"bold {palette.dim}"), disabled=True))
                for p in generos:
                    clean_name = p.name.split("·", 1)[1].strip() if "·" in p.name else p.name
                    row = Text(no_wrap=True, overflow="ellipsis")
                    row.append("  🎷 ", style=palette.blue)
                    row.append(clean_name, style=palette.text)
                    row.append(f" {p.song_count}♪", style=palette.vfaint)
                    pl_option_id = f"pl:{p.id}"
                    options.append(Option(row, id=pl_option_id))

                    dur_str = anim.fmt_time(p.duration) if getattr(p, "duration", 0) else ""
                    details_str = f"{p.song_count} canciones" + (f"  ·  {dur_str}" if dur_str else "")
                    tooltip_map[pl_option_id] = {
                        "title": clean_name,
                        "category": "Género musical",
                        "details": details_str,
                        "border_title": "género",
                    }

            new_row = Text(no_wrap=True)
            new_row.append(f" {icons.PLUS} ", style=palette.green)
            new_row.append("new playlist", style=palette.sub)
            options.append(Option(new_row, id="pl-new"))
            tooltip_map["pl-new"] = {
                "title": "Crear nueva playlist",
                "category": "Acción",
                "details": "Añade una nueva lista de reproducción a tu servidor",
                "border_title": "acción",
            }

            had_focus = ol.has_focus
            ol.clear_options()
            ol.add_options(options)
            if hasattr(ol, "set_tooltip_data"):
                ol.set_tooltip_data(tooltip_map)
            self._highlight_view(highlighted_id or self.view)
            if had_focus:
                ol.focus()
        finally:
            self._loading_playlists = False

    def _highlight_view(self, view_id: str | None) -> None:
        if not view_id:
            return
        ol = self.query_one("#sidebar-list", ClickList)
        for i in range(ol.option_count):
            opt_id = ol.get_option_at_index(i).id
            if opt_id == view_id or (opt_id and opt_id.startswith("pin:") and opt_id.split(":", 1)[1] == view_id):
                ol.highlighted = i
                return

    def action_toggle_pin(self) -> None:
        focused = self.focused
        target_id = None
        target_name = None
        
        # If focus is on the sidebar, toggle the highlighted element
        if focused and focused.id == "sidebar-list":
            ol = self.query_one("#sidebar-list", ClickList)
            if ol.highlighted is not None:
                opt = ol.get_option_at_index(ol.highlighted)
                if opt and opt.id and not opt.id.startswith("folder:") and opt.id != "pl-new":
                    target_id = opt.id
                    if target_id.startswith("pin:"):
                        target_id = target_id.split(":", 1)[1]
                        
                    if target_id.startswith("pl:"):
                        pid = target_id.split(":", 1)[1]
                        playlist = next((p for p in self._playlists if p.id == pid), None)
                        target_name = playlist.name if playlist else "playlist"
                    elif target_id in ALBUM_VIEW_LABELS:
                        target_name = f"álbumes · {ALBUM_VIEW_LABELS[target_id]}"
                    else:
                        target_name = next((label for vid, label in VIEWS if vid == target_id), target_id)
        else:
            # If focus is elsewhere, toggle the current active view (e.g. artist:id, album:id)
            target_id = self.view
            if target_id.startswith("artist:"):
                target_name = getattr(self, "_current_artist_name", "artist") or "artist"
            elif target_id.startswith("album:"):
                panel = self.query_one("#tracks-panel")
                target_name = panel.border_title or "album"
                if " · " in target_name:
                    target_name = target_name.split(" · ", 1)[1]
            elif target_id in ALBUM_VIEW_LABELS:
                target_name = f"álbumes · {ALBUM_VIEW_LABELS[target_id]}"
            elif target_id.startswith("pl:"):
                pid = target_id.split(":", 1)[1]
                playlist = next((p for p in self._playlists if p.id == pid), None)
                target_name = playlist.name if playlist else "playlist"
            else:
                target_name = next((label for vid, label in VIEWS if vid == target_id), target_id)

        if not target_id:
            return

        # Ensure target_name is a clean string (TUI labels can sometimes be Text objects)
        target_name = str(target_name)

        state = self.dirs.load_state()
        pins = state.get("pins", [])
        
        existing_idx = next((i for i, p in enumerate(pins) if p["id"] == target_id), None)
        if existing_idx is not None:
            pins.pop(existing_idx)
            self.notify("unpinned from favorites", timeout=2)
        else:
            pins.append({"id": target_id, "name": target_name})
            self.notify(f"pinned “{target_name}” to favorites", timeout=2)
            
        self.dirs.save_state({"pins": pins})
        self._render_sidebar()

    def _record_view_history(self, current_view: str) -> None:
        if not hasattr(self, "_view_history"):
            self._view_history = []
        if current_view and (not self._view_history or self._view_history[-1] != current_view):
            self._view_history.append(current_view)
            if len(self._view_history) > 25:
                self._view_history.pop(0)

    @on(OptionList.OptionHighlighted, "#sidebar-list")
    def _sidebar_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if getattr(self, "_loading_playlists", False):
            return  # Ignore programmatic highlights during sidebar repopulation
        oid = event.option.id
        if not oid or oid == "pl-new":
            return
        if oid.startswith("folder:"):
            return
            
        real_id = oid.split(":", 1)[1] if oid.startswith("pin:") else oid
        
        if real_id == self.view and self._songs:
            return
        self._record_view_history(self.view)
        self.view = real_id
        self.dirs.save_state({"view": real_id})
        self._load_view(real_id)

    @on(OptionList.OptionSelected, "#sidebar-list")
    def _sidebar_selected(self, event: OptionList.OptionSelected) -> None:
        oid = event.option.id
        if not oid:
            return
        if oid.startswith("folder:"):
            folder_name = oid.split(":", 1)[1]
            if folder_name in self._collapsed_folders:
                self._collapsed_folders.remove(folder_name)
            else:
                self._collapsed_folders.add(folder_name)
            self._render_sidebar()
            return
            
        real_id = oid.split(":", 1)[1] if oid.startswith("pin:") else oid
        
        if real_id == "pl-new":
            self.push_screen(
                InputModal("new playlist", placeholder="name"), self._playlist_created_name
            )
        elif real_id == "shuffle-all":
            self._shuffle_everything()
        elif real_id in ALBUM_VIEW_LABELS:
            self._load_view(real_id)
        else:
            self._play_view_from_top(real_id)

    # ── loading songs into the tracks pane ────────────────────────────
    async def _fetch_songs_for_view(self, view_id: str) -> list[Song]:
        if view_id == "home":
            try:
                # 1. Determine which album to spotlight (prefer currently playing song's album)
                current_song = self.queue.current
                album_id = current_song.album_id if (current_song and current_song.album_id) else None
                album_name = current_song.album if (current_song and current_song.album) else None
                artist_name = current_song.artist if (current_song and current_song.artist) else None

                if not album_id:
                    # Fallback: pick a recent album as Album of the Day
                    album_list = await self.client.get_album_list("recent", size=30)
                    if not album_list:
                        return []
                    today_str = time.strftime("%Y-%m-%d")
                    rng = random.Random(today_str)
                    selected_album = rng.choice(album_list)
                    album_id = selected_album.id
                    album_name = selected_album.name
                    artist_name = selected_album.artist

                # Check if we already have this album's full tracklist cached in home-album-{album_id}
                cached_album = self.dirs.read_cache(f"home-album-{album_id}")
                if cached_album and cached_album.get("songs"):
                    songs = [Song.from_dict(s) for s in cached_album["songs"]]
                else:
                    # 2. Fetch songs of that selected album from Subsonic
                    songs = await self.client.get_album_songs(album_id)
                    if songs:
                        self.dirs.write_cache(f"home-album-{album_id}", {"songs": [s.to_dict() for s in songs]})

                # 3. Handle Album Spotlight trivia & local JSON cache
                self._current_spotlight_album_id = album_id
                cached = self._read_spotlight(album_id)

                if not cached:
                    # Populate initial instant cache from local track tags/Subsonic metadata
                    first_song = songs[0] if songs else None
                    cached = {
                        "album": album_name or (first_song.album if first_song else "N/A"),
                        "artist": artist_name or (first_song.artist if first_song else "N/A"),
                        "year": str(first_song.year) if (first_song and first_song.year) else "N/A",
                        "label": "N/A",
                        "genre": first_song.genre if (first_song and first_song.genre) else "N/A",
                        "trivia": "",
                        "status": "pending",
                    }
                    self._write_spotlight(album_id, cached)

                self._current_spotlight_text = cached.get("trivia", "")

                # Call Gemini if trivia OR credits are missing
                has_trivia = bool(cached.get("trivia"))
                has_credits = any(cached.get(k) and cached.get(k) != "N/A" for k in ("producer", "composers", "key_musicians"))
                if not has_trivia or not has_credits:
                    api_key = get_gemini_api_key()
                    if api_key:
                        self._fetch_spotlight_trivia_async(album_id, album_name or "N/A", artist_name or "N/A")

                return songs
            except Exception:
                return []
        elif view_id == "all-songs":
            return await self.client.get_all_songs()
        elif view_id == "shuffle-all":
            songs = await self.client.get_all_songs()
            if songs:
                self.dirs.write_cache("all-songs", {"songs": [s.to_dict() for s in songs]})
            random.shuffle(songs)
            return songs
        elif view_id in ("newest", "recent", "frequent"):
            return await self.client.get_songs_by_albums(view_id)
        elif view_id == "starred":
            return (await self.client.get_starred()).songs
        elif view_id == "radio":
            stations = await self.client.get_internet_radio_stations()
            songs = []
            for st in stations:
                songs.append(
                    Song(
                        id=f"radio:{st.get('id', '')}",
                        title=st.get("name", "Radio Station"),
                        artist="Radio en Vivo",
                        album="Internet Radio",
                        duration=0,
                        genre="Radio",
                        suffix="stream",
                        stream_url=st.get("streamUrl", st.get("homePageUrl", "")),
                    )
                )
            return songs
        elif view_id.startswith("pl:"):
            pid = view_id.split(":", 1)[1]
            return await self.client.get_playlist_songs(pid)
        elif view_id.startswith("album:"):
            aid = view_id.split(":", 1)[1]
            return await self.client.get_album_songs(aid)
        return []

    @work(exclusive=True, group="spotlight_gen")
    async def _fetch_spotlight_trivia_async(self, album_id: str, album_name: str, artist_name: str) -> None:
        if album_id in self._spotlight_in_flight:
            return
        self._spotlight_in_flight.add(album_id)
        existing = self._read_spotlight(album_id) or {}
        try:
            loop = asyncio.get_running_loop()
            data = await loop.run_in_executor(None, _run_gemini_spotlight_query, album_name, artist_name)
            if data:
                for k in ("album", "artist", "year", "label", "genre", "producer", "composers", "key_musicians"):
                    if not data.get(k) or data.get(k) == "N/A":
                        data[k] = existing.get(k, "N/A")

                data["status"] = "cached"
                self._write_spotlight(album_id, data)
                
                if getattr(self, "_current_spotlight_album_id", None) == album_id:
                    self._current_spotlight_text = data.get("trivia", "")
                    if self.view == "home":
                        self._render_home_spotlight()
            else:
                existing["status"] = "failed"
                self._write_spotlight(album_id, existing)
        except Exception as e:
            existing["status"] = "failed"
            existing["error"] = str(e)
            self._write_spotlight(album_id, existing)
        finally:
            self._spotlight_in_flight.discard(album_id)

    def _render_home_spotlight(self) -> None:
        self._show_songs(self._songs, "home · spotlight")

    def _prefetch_upcoming_spotlights(self) -> None:
        """Pro-actively prefetch and cache Spotlight reviews for upcoming albums in queue."""
        if not hasattr(self, "queue") or not self.queue or not self.queue.songs:
            return

        api_key = get_gemini_api_key()
        if not api_key:
            return

        curr_idx = getattr(self.queue, "index", 0)
        upcoming = self.queue.songs[curr_idx + 1 : curr_idx + 6]
        seen_albums = set()

        curr_album = self.queue.current.album_id if (self.queue and self.queue.current) else None
        if curr_album:
            seen_albums.add(curr_album)

        for s in upcoming:
            if s.album_id and s.album_id not in seen_albums:
                seen_albums.add(s.album_id)
                cached = self._read_spotlight(s.album_id)
                if not cached or not cached.get("trivia") or not cached.get("producer") or cached.get("status") == "failed":
                    self._prefetch_single_spotlight_async(s.album_id, s.album or "N/A", s.artist or "N/A")

    @work(group="spotlight_prefetch")
    async def _prefetch_single_spotlight_async(self, album_id: str, album_name: str, artist_name: str) -> None:
        if not hasattr(self, "_active_spotlight_prefetches"):
            self._active_spotlight_prefetches = set()
        if album_id in self._active_spotlight_prefetches:
            return
        self._active_spotlight_prefetches.add(album_id)
        try:
            loop = asyncio.get_running_loop()
            data = await loop.run_in_executor(None, _run_gemini_spotlight_query, album_name, artist_name)
            if data:
                self._write_spotlight(album_id, data)
                if getattr(self, "_current_spotlight_album_id", None) == album_id:
                    self._current_spotlight_text = data.get("trivia", "")
                    if self.view == "home":
                        self._render_home_spotlight()
        except Exception:
            pass
        finally:
            self._active_spotlight_prefetches.discard(album_id)

    @work(exclusive=True, group="songs")
    async def _play_view_from_top(self, view_id: str) -> None:
        self.notify("loading playlist…", timeout=2)
        if view_id.startswith("pl:"):
            self._playback_source = "playlist"
        elif view_id.startswith("album:") or view_id in ALBUM_VIEW_LABELS:
            self._playback_source = "album"
        else:
            self._playback_source = view_id
        try:
            songs = await self._fetch_songs_for_view(view_id)
            if songs:
                self._show_songs(songs, self._tracks_title(view_id))
                self._play_songs(songs, 0)
        except Exception as e:
            self._connection_trouble(e)

    def _tracks_title(self, view_id: str) -> str:
        if view_id.startswith("pl:"):
            pid = view_id.split(":", 1)[1]
            playlist = next((p for p in self._playlists if p.id == pid), None)
            return playlist.name if playlist else "playlist"
        if view_id in ALBUM_VIEW_LABELS:
            return f"álbumes · {ALBUM_VIEW_LABELS[view_id]}"
        if view_id.startswith("album:"):
            return f"album · {getattr(self, '_current_album_name', '') or 'álbum'}"
        return VIEW_LABELS.get(view_id, "tracks")

    def _apply_filters(self, songs: list[Song]) -> list[Song]:
        # Pure filter logic lives in ``playerconfig.filter_songs`` so the
        # Auto DJ / autoplay path shares the same source of truth (regression
        # caught in tests/test_filter_songs.py).
        return playerconfig.filter_songs(
            songs,
            self._pcfg.get("filters", playerconfig.DEFAULT_FILTERS),
        )

    def _get_tracks_options(self) -> list[Option]:
        if self.view in ALBUM_VIEW_LABELS:
            return self._get_album_options()
        options = []
        if self.view == "home" and getattr(self, "_current_spotlight_album_id", None):
            cached = self._read_spotlight(self._current_spotlight_album_id)
            spotlight_text = getattr(self, "_current_spotlight_text", "")

            # Only render the spotlight block when there is actual content to show
            has_content = bool(cached) or bool(spotlight_text)
            if has_content:
                # Dynamic width calculation based on central column (#tracks-panel) width
                target_width = 72
                try:
                    panel = self.query_one("#tracks-panel")
                    if panel and panel.size.width > 12:
                        # Account for panel border (2) + left indentation (2) + scrollbar/right margin (4)
                        target_width = max(35, panel.size.width - 8)
                except Exception:
                    pass

                options.append(Option(Text(""), disabled=True))
                options.append(Option(Text("  📌 ALBUM SPOTLIGHT   [C] roon credits  ·  [ctrl+s] signal path", style=f"bold {palette.lav}"), disabled=True))
                options.append(Option(Text(""), disabled=True))

                if cached:
                    album = cached.get("album", "N/A")
                    artist = cached.get("artist", "N/A")
                    year = cached.get("year", "N/A")
                    label = cached.get("label", "N/A")
                    genre = cached.get("genre", "N/A")
                    trivia = cached.get("trivia") or cached.get("text") or spotlight_text or ""

                    producer = cached.get("producer")
                    composers = cached.get("composers")
                    key_musicians = cached.get("key_musicians")

                    options.append(Option(Text(f"  💿 Álbum:   {album}", style=f"bold {palette.text}"), disabled=True))
                    options.append(Option(Text(f"  👤 Artista: {artist}", style=f"bold {palette.text}"), disabled=True))
                    options.append(Option(Text(f"  📅 Año:     {year}", style=palette.sub), disabled=True))
                    options.append(Option(Text(f"  🏷️ Sello:   {label}", style=palette.sub), disabled=True))
                    options.append(Option(Text(f"  🎸 Género:  {genre}", style=palette.sub), disabled=True))
                    if producer and producer != "N/A":
                        options.append(Option(Text(f"  🎛️ Mezcla:  {producer}", style=f"bold {palette.text}"), disabled=True))
                    if composers and composers != "N/A":
                        options.append(Option(Text(f"  ✍️ Autor:   {composers}", style=f"bold {palette.text}"), disabled=True))
                    if key_musicians and key_musicians != "N/A":
                        options.append(Option(Text(f"  🎷 Músicos: {key_musicians}", style=f"bold {palette.text}"), disabled=True))

                    if trivia:
                        options.append(Option(Text(""), disabled=True))
                        import textwrap
                        for line in textwrap.wrap(trivia, width=target_width):
                            options.append(Option(Text(f"  {line}", style=palette.text), disabled=True))
                elif spotlight_text:
                    options.append(Option(Text(""), disabled=True))
                    import textwrap
                    for line in textwrap.wrap(spotlight_text, width=target_width):
                        options.append(Option(Text(f"  {line}", style=palette.dim), disabled=True))

                options.append(Option(Text(""), disabled=True))
                options.append(Option(Text("  " + "─" * min(target_width, 140), style=palette.faint), disabled=True))
                options.append(Option(Text(""), disabled=True))

        for s in self._songs:
            options.append(self._song_row(s))
            
        return options

    def _show_songs(self, songs: list[Song], title: str) -> None:
        self._songs = self._apply_filters(songs)
        panel = self.query_one("#tracks-panel")
        panel.border_title = title
        self._fill("#tracks-list", self._get_tracks_options(), "#tracks-panel")

    @work(exclusive=True, group="songs")
    async def _load_view(self, view_id: str) -> None:
        # Only debounce when actively navigating across loaded rows, not on initial boot
        if self._songs:
            await asyncio.sleep(0.12)  # superseded while the cursor is moving
        title = self._tracks_title(view_id)

        if view_id in ALBUM_VIEW_LABELS:
            await self._load_albums_view(view_id)
            return

        cache_map = {
            "home": "home",
            "all-songs": "all-songs",
            "shuffle-all": "all-songs",
            "newest": "songview-newest",
            "recent": "songview-recent",
            "frequent": "songview-frequent",
            "starred": "starred-songs"
        }
        cache_key = cache_map.get(view_id)
        if view_id == "home":
            target_album_id = self.queue.current.album_id if (self.queue.current and self.queue.current.album_id) else getattr(self, "_current_spotlight_album_id", None)
            if target_album_id:
                self._current_spotlight_album_id = target_album_id
                cache_key = f"home-album-{target_album_id}"
                spot_cached = self._read_spotlight(target_album_id)
                if spot_cached:
                    self._current_spotlight_text = spot_cached.get("trivia", "")

                # Render immediately with cached album songs or current song in queue (0ms)
                cached = self.dirs.read_cache(cache_key)
                if cached and cached.get("songs"):
                    songs = [Song.from_dict(s) for s in cached["songs"]]
                    self._show_songs(songs, title)
                elif self.queue.current:
                    album_songs_in_queue = [s for s in getattr(self.queue, "_songs", []) if s.album_id == target_album_id]
                    initial_songs = album_songs_in_queue if album_songs_in_queue else [self.queue.current]
                    self._show_songs(initial_songs, title)
        elif not cache_key and view_id.startswith("pl:"):
            cache_key = f"playlist-songs-{view_id.split(':', 1)[1]}"

        if cache_key and view_id != "home":
            cached = self.dirs.read_cache(cache_key)
            if cached:
                songs = [Song.from_dict(s) for s in cached.get("songs", [])]
                if view_id == "shuffle-all":
                    random.shuffle(songs)
                self._show_songs(songs, title)

        try:
            songs = await self._fetch_songs_for_view(view_id)
        except Exception as e:
            self._connection_trouble(e)
            return

        if cache_key and view_id != "shuffle-all":
            cache_data = {"songs": [s.to_dict() for s in songs]}
            if view_id == "home":
                cache_data["spotlight_album_id"] = getattr(self, "_current_spotlight_album_id", None)
                cache_data["spotlight_text"] = getattr(self, "_current_spotlight_text", None)
            self.dirs.write_cache(cache_key, cache_data)

        if self.view == view_id:
            self._show_songs(songs, title)

    @work(exclusive=True, group="songs")
    async def _load_artist_songs(self, artist: Artist) -> None:
        """Ad-hoc view from search: every song by an artist, flattened."""
        self._record_view_history(self.view)
        self.view = f"artist:{artist.id}"
        self._highlight_view(None)
        self.artist_release_filter = "all"
        self._current_artist_name = artist.name
        self._current_artist_albums = []
        self._current_artist_songs = []
        cache_key = f"artist-songs-{artist.id}"
        cached = self.dirs.read_cache(cache_key)
        if cached:
            self._current_artist_songs = [Song.from_dict(s) for s in cached.get("songs", [])]
            self._current_artist_albums = [Album.from_dict(a) for a in cached.get("albums", [])]
            self._filter_and_show_artist_songs()
        try:
            albums = await self.client.get_artist_albums(artist.id)
            results = await asyncio.gather(
                *(self.client.get_album_songs(a.id) for a in albums),
                return_exceptions=True,
            )
        except Exception as e:
            self._connection_trouble(e)
            return
        songs: list[Song] = []
        for r in results:
            if isinstance(r, list):
                songs.extend(r)

        # Fallback: if get_artist_albums yielded 0 songs, search songs directly by artist name
        if not songs:
            try:
                s_res = await self.client.search(artist.name)
                songs = [s for s in s_res.songs if artist.name.lower() in s.artist.lower() or s.artist.lower() in artist.name.lower()]
            except Exception:
                pass

        self._current_artist_albums = albums
        self._current_artist_songs = songs
        self.dirs.write_cache(cache_key, {
            "songs": [s.to_dict() for s in songs],
            "albums": [a.to_dict() for a in albums]
        })
        self._filter_and_show_artist_songs()
        self.query_one("#tracks-list", ClickList).focus()

    # ── album browsing views (albums-*) ───────────────────────────────
    async def _load_albums_view(self, view_id: str) -> None:
        """Load an albums-* view: list albums in the tracks pane."""
        title = self._tracks_title(view_id)
        cache_key = f"albums-{view_id}"
        cached = self.dirs.read_cache(cache_key)
        if cached:
            albums = [Album.from_dict(a) for a in cached.get("albums", [])]
            self._show_albums(albums, title)
        try:
            list_type = ALBUM_LIST_TYPES.get(view_id, "alphabeticalByName")
            albums = await self.client.get_album_list(list_type, size=500)
        except Exception as e:
            self._connection_trouble(e)
            return
        self.dirs.write_cache(cache_key, {"albums": [a.to_dict() for a in albums]})
        if self.view == view_id:
            self._show_albums(albums, title)

    def _show_albums(self, albums: list[Album], title: str) -> None:
        self._albums = albums
        panel = self.query_one("#tracks-panel")
        panel.border_title = title
        self._fill("#tracks-list", self._get_album_options(), "#tracks-panel")

    def _get_album_options(self) -> list[Option]:
        options: list[Option] = []
        for a in self._albums:
            row = Text(no_wrap=True, overflow="ellipsis")
            row.append("  💿 ", style=palette.mauve)
            row.append(a.name, style=palette.text)
            if a.artist:
                row.append(f"  {a.artist}", style=palette.dim)
            if a.year:
                row.append(f" · {a.year}", style=palette.faint)
            if a.song_count:
                row.append(f" · {a.song_count}♪", style=palette.vfaint)
            options.append(Option(row, id=f"alb:{a.id}"))
        return options

    @work(exclusive=True, group="songs")
    async def _play_album(self, album: Album) -> None:
        """Reproduce un álbum completo desde el inicio (vista album:)."""
        self._record_view_history(self.view)
        try:
            songs = await self.client.get_album_songs(album.id)
        except Exception as e:
            self._connection_trouble(e)
            return
        if not songs:
            self.notify(f"álbum vacío: {album.name}", timeout=3)
            return
        self._playback_source = "album"
        self.view = f"album:{album.id}"
        self._current_album_name = album.name
        self._highlight_view(None)
        self._show_songs(songs, f"album · {album.name}")
        self._play_songs(songs, 0)
        self.query_one("#tracks-list", ClickList).focus()

    @work(exclusive=True, group="lib")
    async def _load_playlists(self) -> None:
        try:
            playlists = await self.client.get_playlists()
        except Exception as e:
            self._connection_trouble(e)
            return
        self.dirs.write_cache("playlists", {"playlists": [p.to_dict() for p in playlists]})
        self._playlists = playlists
        self._render_sidebar()

    # ── row rendering ─────────────────────────────────────────────────
    def _song_row(self, s: Song) -> Option:
        current = self.queue.current
        is_current = current is not None and s.id == current.id
        is_selected = s.id in self._selection
        cols = self._pcfg.get("columns", playerconfig.DEFAULT_COLUMNS)
        row = Text(no_wrap=True, overflow="ellipsis")

        # selection marker or play marker
        if is_selected:
            row.append(" ● ", style=palette.peach)
        else:
            marker = anim.NOTE_FRAMES[0] if is_current else "·"
            row.append(f" {marker} ", style=palette.blue if is_current else palette.vfaint)

        if cols.get("track_number") and s.track:
            row.append(f"{s.track:>2d} ", style=palette.vfaint)

        row.append(s.title, style=f"bold {palette.blue}" if is_current else palette.text)

        if s.starred:
            row.append(f" {icons.STAR}", style=palette.yellow)

        if s.rating and cols.get("rating"):
            row.append(f" {'★' * s.rating}", style=palette.yellow)

        if cols.get("artist", True):
            row.append(f"  {s.artist}", style=palette.dim)

        if cols.get("album") and s.album:
            row.append(f" · {s.album}", style=palette.faint)

        if cols.get("year") and s.year:
            row.append(f" · {s.year}", style=palette.vfaint)

        if cols.get("genre") and s.genre:
            row.append(f" · {s.genre}", style=palette.vfaint)

        if cols.get("bit_rate") and s.bit_rate:
            row.append(f" · {s.bit_rate}k", style=palette.vfaint)

        if cols.get("play_count") and s.play_count:
            row.append(f" · {s.play_count}×", style=palette.vfaint)

        if cols.get("duration", True):
            row.append(f" · {anim.fmt_time(s.duration)}", style=palette.vfaint)

        return Option(row, id=s.id)

    def _fill(self, selector: str, options: list[Option], subtitle_of: str | None = None) -> None:
        ol = self.query_one(selector, NavList)
        had_focus = ol.has_focus
        highlighted = ol.highlighted
        ol.clear_options()
        ol.add_options(options)
        if options:
            keep = highlighted if highlighted is not None and highlighted < len(options) else 0
            ol.highlighted = keep
        if subtitle_of:
            panel = self.query_one(subtitle_of)
            panel.border_subtitle = str(len(options)) if options else None
        if had_focus:
            ol.focus()

    # ── tracks pane ───────────────────────────────────────────────────
    @on(OptionList.OptionHighlighted, "#tracks-list")
    def _track_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self.player is not None and self.player.active:
            return  # while playing, the cover belongs to the current song
        # Only change cover art on highlight if the tracks list actually has focus
        if not self.query_one("#tracks-list").has_focus:
            return
        oid = event.option.id
        if oid and oid.startswith("alb:"):
            album = next((a for a in self._albums if a.id == oid.split(":", 1)[1]), None)
            if album is not None and album.cover_art:
                self._load_art(album.cover_art, f"album-{album.id}")
            return
        song = next((s for s in self._songs if s.id == event.option.id), None)
        if song is not None and song.cover_art:
            self._load_art(song.cover_art, f"song-{song.id}")

    @on(OptionList.OptionSelected, "#tracks-list")
    def _track_selected(self, event: OptionList.OptionSelected) -> None:
        oid = event.option.id
        if oid and oid.startswith("alb:"):
            album = next((a for a in self._albums if a.id == oid.split(":", 1)[1]), None)
            if album is not None:
                self._play_album(album)
            return
        idx = next((i for i, s in enumerate(self._songs) if s.id == event.option.id), None)
        if idx is not None:
            if self.view.startswith("pl:"):
                self._playback_source = "playlist"
            elif self.view.startswith("album:") or self.view in ALBUM_VIEW_LABELS or (self.view == "home" and getattr(self, "_current_spotlight_album_id", None)):
                self._playback_source = "album"
            else:
                self._playback_source = self.view
            self._play_songs(self._songs, idx)

    @on(OptionList.OptionSelected, "#queue-list")
    def _queue_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.highlighted is not None:
            self.queue.jump(event.option_list.highlighted)
            self._play_current()

    # ── playback ──────────────────────────────────────────────────────
    def _shuffle_everything(self) -> None:
        if not self._songs:
            self.notify("still fetching the library — try again in a second", timeout=3)
            return
        self._playback_source = "shuffle"
        if not self.queue.shuffle:
            self.queue.shuffle = True
            self.query_one("#now", NowPlaying).shuffle = True
            self.dirs.save_state({"shuffle": True})
        self._play_songs(self._songs, random.randrange(len(self._songs)))
        self.notify(f"shuffling all {len(self._songs)} tracks", timeout=3)

    def _play_songs(self, songs: list[Song], start: int) -> None:
        self.queue.set_songs(songs, start)
        if self.queue.shuffle and self.queue.songs:
            self._songs = list(self.queue.songs)
            self._show_songs(self._songs, self._tracks_title(self.view))
        self._play_current()

    def _play_current(self, resume_at: float = 0.0) -> None:
        song = self.queue.current
        now = self.query_one("#now", NowPlaying)
        if song is None:
            self.player.stop()
            now.set_song(None)
            self._render_queue()
            if self.mpris is not None:
                self.mpris.set_stopped()
            return

        # Close and pro-actively reload lyrics if currently viewing them
        from theiaplayer.screens import LyricsModal
        if isinstance(self.screen, LyricsModal):
            self.pop_screen()
            self.action_show_lyrics()
        
        # Audio cache implementation
        if getattr(song, "stream_url", None):
            self.player.play(song.stream_url, start=0.0)
        else:
            audio_path = self._get_cached_audio_path(song)
            if audio_path and audio_path.exists():
                self.player.play(str(audio_path), start=resume_at)
            else:
                self.player.play(self.client.stream_url(song.id), start=resume_at)
                self._cache_audio_async(song)

        # Auto-EQ: adjust parametric EQ bands to the matching curve for current track's genre
        eq_cfg = self._pcfg.get("equalizer", {})
        if eq_cfg.get("enabled", False) and eq_cfg.get("preset") == "auto" and self.player is not None:
            from theiaplayer.screens import PRESETS, resolve_genre_preset
            matched_preset = resolve_genre_preset(song.genre)
            gains = PRESETS.get(matched_preset, PRESETS["flat"])
            self.player.set_equalizer(gains)

        # Track playback start timestamp for rapid failure detection
        import time
        self._last_play_time = time.time()

        # Re-assert target audio device from state so stream stays locked to user's selected device
        saved_device = self.dirs.load_state().get("audio_device")
        if saved_device and self.player is not None:
            self.player.set_audio_device(saved_device)
            
        now.set_song(song)
        now.set_progress(resume_at, song.duration)
        self._scrobbled = False
        self._scrobble(song.id, False)
        if song.cover_art:
            self._load_art(song.cover_art, f"song-{song.id}")
        if song.album_id and song.album_id != getattr(self, "_current_spotlight_album_id", None):
            if self.view == "home":
                self._current_spotlight_album_id = song.album_id
                spot_cached = self._read_spotlight(song.album_id)
                if spot_cached:
                    self._current_spotlight_text = spot_cached.get("trivia", "")

                cached_album = self.dirs.read_cache(f"home-album-{song.album_id}")
                if cached_album and cached_album.get("songs"):
                    self._show_songs([Song.from_dict(s) for s in cached_album["songs"]], "home · spotlight")
                else:
                    album_songs_in_queue = [s for s in getattr(self.queue, "_songs", []) if s.album_id == song.album_id]
                    initial_songs = album_songs_in_queue if album_songs_in_queue else [song]
                    self._show_songs(initial_songs, "home · spotlight")

                self._load_view("home")
        self._render_queue()
        self._refresh_song_markers()
        self._persist_queue()
        if self.mpris is not None:
            art_path = self.client.cached_art(song.cover_art) if (self.client and song.cover_art) else None
            self.mpris.set_song(song, str(art_path) if art_path else "")
            self.mpris.set_playing(True)
        self._send_notification(song)
        self._update_discord(song)
        self._check_autoplay()
        self._prefetch_upcoming_spotlights()

    def _refresh_song_markers(self) -> None:
        """Re-render the tracks pane so the ♪ marker follows the player."""
        self._fill("#tracks-list", self._get_tracks_options())

    def action_play_pause(self) -> None:
        if self.player.active:
            self.player.toggle_pause()
            if self.mpris is not None:
                self.mpris.set_playing(not self.player.paused)
        elif self.queue.current is not None:
            # resume a restored queue exactly where it left off
            self._play_current(resume_at=self._resume_position)
            self._resume_position = 0.0

    def action_play(self) -> None:
        if self.player.active:
            if self.player.paused:
                self.player.set_paused(False)
                if self.mpris is not None:
                    self.mpris.set_playing(True)
        elif self.queue.current is not None:
            self._play_current(resume_at=self._resume_position)
            self._resume_position = 0.0

    def action_pause(self) -> None:
        if self.player.active:
            if not self.player.paused:
                self.player.set_paused(True)
                if self.mpris is not None:
                    self.mpris.set_playing(False)

    def action_next_track(self) -> None:
        song = self.queue.advance(natural=False)
        if song is not None:
            self._play_current()

    def action_prev_track(self) -> None:
        if self.player.position > 4:
            self.player.seek_to(0.0)
            return
        song = self.queue.prev()
        if song is not None:
            self._play_current()

    def action_seek(self, seconds: int) -> None:
        self.player.seek(seconds)

    def seek_fraction(self, fraction: float) -> None:
        self.player.seek_to(fraction)

    def action_volume(self, delta: int) -> None:
        cur_vol = self.player.volume
        if delta > 0:
            target_vol = ((cur_vol // 5) + 1) * 5
        elif delta < 0:
            target_vol = ((cur_vol - 1) // 5) * 5
        else:
            target_vol = cur_vol

        volume = self.player.set_volume(target_vol)
        now = self.query_one("#now", NowPlaying)
        now.volume = volume
        now.flash_volume()
        self.dirs.save_state({"volume": volume})

    def set_volume_fraction(self, fraction: float) -> None:
        target_vol = round((fraction * 100) / 5) * 5
        volume = self.player.set_volume(target_vol)
        now = self.query_one("#now", NowPlaying)
        now.volume = volume
        now.flash_volume()
        self.dirs.save_state({"volume": volume})

    def action_mute(self) -> None:
        now = self.query_one("#now", NowPlaying)
        now.muted = self.player.toggle_mute()
        now.flash_volume()

    def action_toggle_shuffle(self) -> None:
        on_now = self.queue.toggle_shuffle()
        self.query_one("#now", NowPlaying).shuffle = on_now
        if self.queue.songs:
            self._songs = list(self.queue.songs)
            self._show_songs(self._songs, self._tracks_title(self.view))
        self._render_queue()
        self.dirs.save_state({"shuffle": on_now})
        self.notify(f"shuffle {'on' if on_now else 'off'}", timeout=1.5)

    def action_cycle_repeat(self) -> None:
        mode = self.queue.cycle_repeat()
        self.query_one("#now", NowPlaying).repeat = mode
        self.dirs.save_state({"repeat": mode.value})
        self.notify(f"repeat {mode.value}", timeout=1.5)

    # ── notifications ─────────────────────────────────────────────────
    def _send_notification(self, song: Song | None) -> None:
        if not self._notify_on or song is None:
            return
        try:
            args = ["notify-send", "-t", "5000", song.title, f"{song.artist} — {song.album}"]
            art = self.client.cached_art(song.cover_art) if (self.client and song.cover_art) else None
            if art:
                args += ["-i", str(art)]
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            pass  # notify-send not installed

    def action_toggle_notifications(self) -> None:
        self._notify_on = not self._notify_on
        self.dirs.save_state({"desktop_notifications": self._notify_on})
        self.notify(f"notifications {'on' if self._notify_on else 'off'}", timeout=2)

    def action_toggle_private_mode(self) -> None:
        self.private_mode = not self.private_mode
        self._render_status()
        self.notify(f"private mode {'on' if self.private_mode else 'off'}", timeout=2)

    def action_switch_server(self) -> None:
        config = self.dirs.load_config()
        profiles = config.get("profiles", {})
        if not profiles:
            self.notify("No alternative server profiles found in config.toml", severity="warning", timeout=4)
            return
        active_profile = self.dirs.load_state().get("active_profile", "default")
        from theiaplayer.screens import ServerSwitcherModal
        self.push_screen(
            ServerSwitcherModal(list(profiles.keys()), active_profile),
            self._on_server_selected
        )

    def _on_server_selected(self, selected: str | None) -> None:
        if selected:
            config = self.dirs.load_config()
            profiles = config.get("profiles", {})
            if selected in profiles:
                self.dirs.save_state({"active_profile": selected})
                self.notify(f"Switching to profile: {selected}...", timeout=2)
                self._reconnect_client(profiles[selected])

    def _reconnect_client(self, creds: dict) -> None:
        try:
            from theiaplayer.api import SubsonicClient
            self.client = SubsonicClient(
                creds["server"], creds["username"], creds["token"], creds["salt"],
                art_dir=self.dirs.cache_dir / "art",
            )
            self._render_status()
            self.queue.clear()
            self._load_playlists()
            self._load_view("home")
            self.notify("Server connected successfully!", timeout=2)
        except Exception as e:
            self.notify(f"Connection failed: {e}", severity="error", timeout=4)

    def action_show_signal_path(self) -> None:
        from theiaplayer.screens import SignalPathModal
        current_song = self.queue.current
        audio_info = self.player.get_audio_info() if self.player else {}
        player_opts = {
            "replaygain": self._pcfg.get("replaygain", "album"),
            "replaygain_preamp": self._pcfg.get("replaygain_preamp", 0.0),
            "gapless": self._pcfg.get("gapless", "yes"),
            "eq_enabled": bool(self._pcfg.get("equalizer", {}).get("enabled", False)),
            "ao": getattr(self.player, "_ao", "pipewire") if self.player else "pipewire",
            "audio_exclusive": self._pcfg.get("audio_exclusive", False),
        }
        self.push_screen(SignalPathModal(current_song, audio_info, player_opts))

    def action_show_focus_filter(self) -> None:
        from theiaplayer.screens import FocusModal
        
        def _on_focus_done(result) -> None:
            if not result:
                return
            act = result.get("action")
            if act == "clear":
                self._pcfg["filters"] = dict(playerconfig.DEFAULT_FILTERS)
                self.notify("Focus mode cleared", timeout=2)
            elif act == "apply":
                new_f = dict(playerconfig.DEFAULT_FILTERS)
                new_f.update(result.get("filters", {}))
                self._pcfg["filters"] = new_f
                label = result.get("label", "custom")
                self.notify(f"Focus Mode: {label}", timeout=3)
            
            if self._songs:
                self._show_songs(self._songs, self._tracks_title(self.view))

        self.push_screen(FocusModal(), _on_focus_done)

    def action_go_back(self) -> None:
        """Navigate back to the previous view in history."""
        if not hasattr(self, "_view_history") or not self._view_history:
            self.notify("No hay vistas anteriores en el historial", timeout=2)
            return

        prev_view = self._view_history.pop()
        self.view = prev_view
        self.dirs.save_state({"view": prev_view})

        if prev_view.startswith("artist:"):
            artist_id = prev_view.split(":", 1)[1]
            artist_name = getattr(self, "_current_artist_name", "Artista")
            self._load_artist_songs(Artist(id=artist_id, name=artist_name))
        elif prev_view.startswith("album:"):
            album_id = prev_view.split(":", 1)[1]
            self._play_view_from_top(f"album:{album_id}")
        else:
            self._load_view(prev_view)
            self._highlight_view(prev_view)

        title = self._tracks_title(prev_view)
        self.notify(f"← Volviendo a: {title}", timeout=2)

    def action_show_moods(self) -> None:
        from theiaplayer.screens import MoodsModal
        
        def _on_mood_selected(result) -> None:
            if not result:
                return
            pid = result.get("playlist_id")
            name = result.get("name", "Ambiente")
            if pid:
                self._play_view_from_top(f"pl:{pid}")
                self.notify(f"Modo activado: {name}", timeout=3)

        self.push_screen(MoodsModal(self._playlists), _on_mood_selected)

    def action_switch_audio_device(self) -> None:
        if self.player is None:
            return
        devices = self.player.get_audio_devices()
        if not devices:
            self.notify("No audio output devices detected", severity="warning", timeout=4)
            return
        active_device = self.player.get_current_audio_device()
        from theiaplayer.screens import AudioDeviceSwitcherModal
        self.push_screen(
            AudioDeviceSwitcherModal(devices, active_device),
            self._on_audio_device_selected
        )

    def _on_audio_device_selected(self, selected: str | None) -> None:
        if selected and self.player is not None:
            self.player.set_audio_device(selected)
            self.dirs.save_state({"audio_device": selected})
            devices = self.player.get_audio_devices()
            desc = next((d.get("description", selected) for d in devices if d.get("name") == selected), selected)
            self.notify(f"Audio output: {desc}", timeout=3)

    def _is_playlist_playback(self) -> bool:
        """Determina si la cola actual proviene de una Playlist.

        Regla de negocio: La complementación de escucha (Auto DJ) SOLO debe operar
        cuando se reproduce una Playlist. Cuando se reproduce un Álbum (o cualquier
        otra vista que no sea playlist), NUNCA debe agregar canciones complementarias.
        """
        source = getattr(self, "_playback_source", "")
        if source == "playlist":
            return True
        if source == "album":
            return False
        # Si todos los temas de la cola pertenecen al mismo álbum, es un álbum
        if self.queue.songs:
            album_ids = {s.album_id for s in self.queue.songs if s.album_id}
            if len(album_ids) == 1:
                return False
        return self.view.startswith("pl:")

    def _check_autoplay(self) -> None:
        if not getattr(self, "autoplay_enabled", True):
            return
        if self.client is None:
            return
        # Auto DJ / complementación SOLO aplica cuando se reproduce una Playlist
        if not self._is_playlist_playback():
            return
        remaining = len(self.queue.songs) - (self.queue.index + 1)
        if remaining <= 3:
            if getattr(self, "_autoplay_loading", False):
                return
            self._autoplay_loading = True
            self._fetch_autoplay_songs()

    @work(exclusive=True, group="autodj")
    async def _fetch_autoplay_songs(self) -> None:
        try:
            if not self._is_playlist_playback():
                return
            seed = self.queue.current
            songs: list[Song] = []
            if seed is not None:
                songs = await self.client.get_similar_songs(seed.id, size=25)

            songs = self._apply_filters(songs)
            existing_ids = {s.id for s in self.queue.songs}
            songs = [s for s in songs if s.id not in existing_ids]

            # Limit artist repetition relative to current batch and queue
            songs = self._limit_artist_frequency(songs, max_per_artist=2, queue_songs=self.queue.songs)

            # If similar songs yielded fewer than 10 tracks, top up with random songs for artist variety
            if len(songs) < 10:
                rand_songs = await self.client.get_random_songs(size=50)
                rand_songs = self._apply_filters(rand_songs)
                current_ids = existing_ids | {s.id for s in songs}
                rand_songs = [s for s in rand_songs if s.id not in current_ids]

                # Filter random songs through artist frequency limits
                rand_filtered = self._limit_artist_frequency(
                    rand_songs,
                    max_per_artist=2,
                    queue_songs=list(self.queue.songs) + songs,
                )
                songs.extend(rand_filtered)
                songs = songs[:12]

            # Secondary fallback if queue ran out and library is small
            if not songs and getattr(self, "client", None):
                rand_songs = await self.client.get_random_songs(size=50)
                rand_songs = self._apply_filters(rand_songs)
                current_ids = existing_ids | {s.id for s in songs}
                rand_songs = [s for s in rand_songs if s.id not in current_ids]
                songs = rand_songs[:12]

            if not self._is_playlist_playback():
                return

            if songs and self.queue.songs:
                last_artist = self.queue.songs[-1].artist if self.queue.songs else (seed.artist if seed else None)
                songs = self._reorder_for_artist_diversity(songs, last_artist)
                self.queue.add(songs)
                self._render_queue()
                self._persist_queue()
                self.notify(f"Auto DJ: {len(songs)} similar songs enqueued", timeout=3)
        except Exception:
            pass
        finally:
            self._autoplay_loading = False

    def _limit_artist_frequency(
        self,
        songs: list[Song],
        max_per_artist: int = 2,
        queue_songs: list[Song] | None = None,
    ) -> list[Song]:
        """Filters candidate songs to limit artist repetition both within the batch and relative to the queue."""
        if not songs:
            return []

        # Count existing queue tracks per artist (case-insensitive)
        queue_counts: dict[str, int] = {}
        if queue_songs:
            for s in queue_songs:
                key = s.artist.lower().strip() if s.artist else ""
                if key:
                    queue_counts[key] = queue_counts.get(key, 0) + 1

        batch_counts: dict[str, int] = {}
        result: list[Song] = []

        for s in songs:
            key = s.artist.lower().strip() if s.artist else ""
            q_count = queue_counts.get(key, 0)
            b_count = batch_counts.get(key, 0)

            # Determine maximum additional tracks allowed for this artist in the batch
            if q_count >= 3:
                effective_cap = 0
            elif q_count >= 1:
                effective_cap = min(1, max_per_artist)
            else:
                effective_cap = max_per_artist

            if b_count < effective_cap:
                batch_counts[key] = b_count + 1
                result.append(s)

        # Fallback if strict filtering eliminated everything (e.g., small library / single artist queue)
        if not result and songs:
            batch_counts.clear()
            for s in songs:
                key = s.artist.lower().strip() if s.artist else ""
                b_count = batch_counts.get(key, 0)
                if b_count < max_per_artist:
                    batch_counts[key] = b_count + 1
                    result.append(s)

        return result

    def _reorder_for_artist_diversity(self, songs: list[Song], last_artist: str | None = None) -> list[Song]:
        if not songs:
            return []
        
        # Group songs by artist (case-insensitive & trimmed)
        by_artist: dict[str, list[Song]] = {}
        for s in songs:
            key = s.artist.lower().strip() if s.artist else ""
            by_artist.setdefault(key, []).append(s)
            
        # Sort artists by frequency (descending) so we process most frequent first
        sorted_artists = sorted(by_artist.keys(), key=lambda k: len(by_artist[k]), reverse=True)
        
        result: list[Song] = []
        prev_artist = last_artist.lower().strip() if last_artist else None
        
        while any(by_artist.values()):
            chosen_artist = None
            # Find an artist that has songs and is different from the previous one
            for art in sorted_artists:
                if by_artist[art] and art != prev_artist:
                    chosen_artist = art
                    break
            
            # Fallback: if no other artist has available songs, pick the first available
            if chosen_artist is None:
                for art in sorted_artists:
                    if by_artist[art]:
                        chosen_artist = art
                        break
            
            if chosen_artist is None:
                break
                
            song = by_artist[chosen_artist].pop(0)
            result.append(song)
            prev_artist = chosen_artist
            
        return result

    def _filter_and_show_artist_songs(self) -> None:
        if not self.view.startswith("artist:"):
            return
        filtr = getattr(self, "artist_release_filter", "all")
        if filtr == "album":
            allowed_albums = {a.id for a in self._current_artist_albums if a.release_type == "album"}
            title_suffix = " · albums"
        elif filtr == "single":
            allowed_albums = {a.id for a in self._current_artist_albums if a.release_type in ["single", "ep"]}
            title_suffix = " · singles & EPs"
        elif filtr == "compilation":
            allowed_albums = {a.id for a in self._current_artist_albums if a.release_type == "compilation"}
            title_suffix = " · compilations"
        else:
            allowed_albums = {a.id for a in self._current_artist_albums}
            title_suffix = " · all releases"
        filtered_songs = [s for s in self._current_artist_songs if s.album_id in allowed_albums]
        title = f"artist · {self._current_artist_name}{title_suffix}"
        self._show_songs(filtered_songs, title)

    def action_filter_albums(self) -> None:
        if self.view.startswith("artist:"):
            self.artist_release_filter = "album"
            self._filter_and_show_artist_songs()
            self.notify("Filter: Albums", timeout=1.5)

    def action_filter_singles(self) -> None:
        if self.view.startswith("artist:"):
            self.artist_release_filter = "single"
            self._filter_and_show_artist_songs()
            self.notify("Filter: Singles & EPs", timeout=1.5)

    def action_filter_all(self) -> None:
        if self.view.startswith("artist:"):
            self.artist_release_filter = "all"
            self._filter_and_show_artist_songs()
            self.notify("Filter: All Releases", timeout=1.5)

    # ── discord ───────────────────────────────────────────────────────
    def _update_discord(self, song: Song | None) -> None:
        if self.discord is None:
            return
        if song is None:
            self.discord.clear()
            return
        art_path = self.client.cached_art(song.cover_art) if (self.client and song.cover_art) else None
        self.discord.update(
            title=song.title,
            artist=song.artist,
            album=song.album,
            art_url=f"file://{art_path}" if art_path else "",
            position=self.player.position if self.player else 0.0,
            duration=float(song.duration),
        )

    # ── queue reorder ─────────────────────────────────────────────────
    def action_queue_move(self, direction: int) -> None:
        focused = self.focused
        if focused is None or focused.id != "queue-list":
            return
        ol = self.query_one("#queue-list")
        if ol.highlighted is None:
            return
        i = ol.highlighted
        moved = self.queue.move_up(i) if direction < 0 else self.queue.move_down(i)
        if moved:
            new_i = i - 1 if direction < 0 else i + 1
            self._render_queue()
            self.query_one("#queue-list").highlighted = new_i
            self._persist_queue()

    # ── share ─────────────────────────────────────────────────────────
    @work(group="mutate")
    async def action_share(self) -> None:
        if self.client is None:
            return
        song = self._highlighted_song() or self.queue.current
        if song is None:
            self.notify("highlight a track first", timeout=3)
            return
        try:
            url = await self.client.create_share(song.id)
        except Exception as e:
            self.notify(f"share failed: {e}", severity="error", timeout=5)
            return
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["pbcopy"]):
            try:
                subprocess.run(cmd, input=url.encode(), check=True, timeout=3,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.notify(f"link copied: {url}", timeout=8)
                return
            except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
                continue
        self.notify(f"share: {url}", timeout=12)

    def copy_to_clipboard(self, text: str) -> bool:
        """Copy text to system clipboard via wl-copy, xclip, or pbcopy."""
        if not text:
            return False
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["pbcopy"]):
            try:
                subprocess.run(
                    cmd,
                    input=text.encode(),
                    check=True,
                    timeout=3,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
                continue
        return False

    def refresh_cover_art(self, force: bool = False) -> None:
        """Force a re-render of the cover art to clear terminal graphics protocol tearing."""
        try:
            art = self.query_one("#art-panel", CoverArt)
            art.refresh_art(force=force)
        except Exception:
            pass

    def action_copy_text(self) -> None:
        """Open Roon-style Album Spotlight, Credits & Digital Booklet modal for current or highlighted song/album."""
        song = self._highlighted_song() or self.queue.current
        album_id = getattr(self, "_current_spotlight_album_id", None) if self.view == "home" else (song.album_id if song else None)

        if not album_id and song and song.album_id:
            album_id = song.album_id

        cached = self._read_spotlight(album_id) if album_id else None
        collaborators = []
        booklet_text = ""

        if cached:
            album = cached.get("album", song.album if song else "N/A")
            artist = cached.get("artist", song.artist if song else "N/A")
            year = cached.get("year", str(song.year) if (song and song.year) else "N/A")
            label = cached.get("label", "N/A")
            genre = cached.get("genre", song.genre if (song and song.genre) else "N/A")
            producer = cached.get("producer", "N/A")
            composers = cached.get("composers", "N/A")
            key_musicians = cached.get("key_musicians", "N/A")
            trivia = cached.get("trivia") or cached.get("text") or getattr(self, "_current_spotlight_text", "") or ""
            booklet_text = cached.get("booklet_notes", "")

            # Parse individual collaborators categorized by role for relational search
            import re
            INSTRUMENT_WORDS = {
                "voz", "voice", "vocals", "vocal", "guitarra", "guitar", "bajo", "bass",
                "batería", "drums", "teclados", "keyboards", "piano", "sintetizador", "synths",
                "synthesizer", "percusión", "percussion", "coros", "backing vocals",
                "programación", "programming", "mezcla", "mixing", "producción", "production",
                "productor", "producer", "remaster", "remastering", "n/a", "none", "unknown", "varios"
            }

            role_map = [
                ("🎛️ Mezcla", producer),
                ("✍️ Autor", composers),
                ("🎷 Músicos", key_musicians),
            ]

            collab_lines = []
            num = 1

            for role_label, raw_val in role_map:
                if raw_val and raw_val != "N/A":
                    clean_str = re.sub(r"[\(\[\{].*?[\)\]\}]", "", raw_val)
                    parts = re.split(r"[,/;]|(?:\s+&\s+)|(?:\s+and\s+)|(?:\s+y\s+)", clean_str, flags=re.IGNORECASE)
                    names_for_role = []
                    for p in parts:
                        name = p.strip()
                        if name and name.lower() not in INSTRUMENT_WORDS and len(name) >= 2 and name not in collaborators:
                            if num <= 9:
                                names_for_role.append(f"[{num}] {name}")
                                collaborators.append(name)
                                num += 1
                    if names_for_role:
                        collab_lines.append(f"  {role_label}:  " + "  ".join(names_for_role))

            collab_section = ""
            if collab_lines:
                collab_section = "\n\n🔎 BÚSQUEDA DE COLABORADORES EN BIBLIOTECA:\n" + "\n".join(collab_lines)

            audio_info = self.player.get_audio_info() if self.player else {}
            codec = (song.suffix if song else audio_info.get("codec", "FLAC")).upper()
            br = song.bit_rate if song else audio_info.get("bitrate", 0)

            formatted = (
                f"💿 Álbum:     {album}\n"
                f"👤 Artista:   {artist}\n"
                f"📅 Año:       {year}\n"
                f"🏷️ Sello:     {label}\n"
                f"🎸 Género:    {genre}\n"
                f"🎛️ Mezcla:    {producer}\n"
                f"✍️ Autor:     {composers}\n"
                f"🎷 Músicos:   {key_musicians}\n\n"
                f"📖 Reseña / Historia:\n{trivia}"
                f"{collab_section}\n\n"
                f"🔊 Cadena de Audio (Signal Path):\n"
                f"  Formato: {codec} ({br} kbps) · Driver: {audio_info.get('ao', 'pipewire')}"
            )
        elif song:
            formatted = (
                f"🎵 Tema:      {song.title}\n"
                f"👤 Artista:   {song.artist}\n"
                f"💿 Álbum:     {song.album} ({song.year or 'N/A'})\n"
                f"🎸 Género:    {song.genre or 'N/A'}\n"
                f"🔊 Formato:   {(song.suffix or 'audio').upper()} ({song.bit_rate or '?'} kbps)"
            )
        else:
            self.notify("No hay canción ni álbum seleccionado para ver créditos", timeout=3)
            return

        def do_copy(text: str):
            if self.copy_to_clipboard(text):
                self.notify("📌 Créditos y detalles copiados al portapapeles", timeout=3)

        def _on_spotlight_done(result):
            if isinstance(result, dict) and result.get("action") == "search":
                q = result.get("query")
                if q:
                    from theiaplayer.screens import SearchModal
                    self.push_screen(SearchModal(initial_query=q), self._search_done)

        self.push_screen(
            SpotlightModal(
                "📌 ALBUM SPOTLIGHT & CRÉDITOS ROON",
                formatted,
                copy_callback=do_copy,
                collaborators=collaborators,
                booklet_text=booklet_text,
            ),
            _on_spotlight_done,
        )
        self.set_timer(0.05, lambda: self.refresh_cover_art(force=True))

    @work(group="versions")
    async def action_show_album_versions(self) -> None:
        """Find and select alternative album versions/remasters (Roon Album Versions)."""
        song = self._highlighted_song() or self.queue.current
        if not song or not song.artist:
            self.notify("Highlight or play a track first", timeout=3)
            return

        artist_name = song.artist
        album_name = song.album or ""
        
        import re
        base_title = re.sub(r"[\(\[\{].*?[\)\]\}]", "", album_name).strip()
        if not base_title:
            base_title = album_name

        try:
            results = await self.client.search(artist_name)
            albums = [a for a in results.albums if base_title.lower() in a.name.lower() or a.name.lower() in base_title.lower()]
            if not albums or len(albums) <= 1:
                self.notify(f"No alternative versions found for '{base_title}'", timeout=3)
                return

            from theiaplayer.screens import AlbumVersionsModal
            
            def _on_version_selected(res):
                if res and "album_id" in res:
                    aid = res["album_id"]
                    self._play_view_from_top(f"album:{aid}")
                    self.notify("Playing selected album version", timeout=2)

            self.push_screen(AlbumVersionsModal(base_title, albums), _on_version_selected)
        except Exception as e:
            self.notify(f"Could not query album versions: {e}", severity="error", timeout=4)

    # ── sleep timer ───────────────────────────────────────────────────
    def action_show_sleep_timer(self) -> None:
        from theiaplayer.screens import SleepTimerModal
        import time
        sleep_end = getattr(self, "_sleep_timer_end", None)
        time_left = (sleep_end - time.time()) if sleep_end else None

        def on_sleep_done(choice: str | None) -> None:
            if choice is None:
                return
            if choice == "off":
                self._sleep_timer_end = None
                self._sleep_timer_mode = None
                self.notify("Temporizador de apagado desactivado", timeout=2)
            elif choice in ("15m", "30m", "45m", "60m", "90m"):
                mins = int(choice[:-1])
                self._sleep_timer_initial_vol = self.player.volume if self.player else 80
                self._sleep_timer_end = time.time() + (mins * 60)
                self._sleep_timer_mode = choice
                self.notify(f"💤 Apagado programado en {mins} minutos", timeout=3)
            elif choice in ("track", "album"):
                self._sleep_timer_mode = choice
                self._sleep_timer_end = None
                label = "la canción actual" if choice == "track" else "el álbum actual"
                self.notify(f"💤 Apagado programado al terminar {label}", timeout=3)
            self._render_status()

        self.push_screen(
            SleepTimerModal(
                current_mode=getattr(self, "_sleep_timer_mode", None),
                time_left_s=time_left
            ),
            on_sleep_done,
        )

    # ── visualizer style ──────────────────────────────────────────────
    def action_cycle_visualizer_style(self) -> None:
        now = self.query_one("#now", NowPlaying)
        style = now.viz.cycle_style()
        self.dirs.save_state({"visualizer_style": style})
        self.notify(f"Visualizador: {style.upper()}", timeout=1.5)

    # ── listening stats ───────────────────────────────────────────────
    @work(group="stats")
    async def action_show_listening_stats(self) -> None:
        from theiaplayer.screens import ListeningStatsModal
        self.notify("Cargando estadísticas…", timeout=1.5)
        try:
            all_songs = await self.client.get_all_songs() if self.client else []
            from collections import Counter
            artist_counts = Counter(s.artist for s in all_songs if s.artist)
            top_artists = [{"name": a, "plays": c} for a, c in artist_counts.most_common(7)]

            album_counts = Counter(s.album for s in all_songs if s.album)
            top_albums = []
            for alb_name, cnt in album_counts.most_common(5):
                sample_song = next((s for s in all_songs if s.album == alb_name), None)
                top_albums.append({"name": alb_name, "artist": sample_song.artist if sample_song else "", "plays": cnt})

            stats_data = {
                "total_songs": len(all_songs),
                "total_albums": len(album_counts),
                "top_artists": top_artists,
                "top_albums": top_albums,
                "audio_device": self.player.get_current_audio_device() if self.player else "PipeWire",
                "audio_quality": "FLAC Lossless (16/44.1k)",
            }
            self.push_screen(ListeningStatsModal(stats_data))
        except Exception as e:
            self._connection_trouble(e)

    # ── rating ────────────────────────────────────────────────────────
    def action_rate(self, n: int) -> None:
        song = self._highlighted_song()
        if song is None:
            return
        song.rating = n
        self._do_rate(song.id, n)
        self._refresh_song_markers()
        label = ("★" * n + "☆" * (5 - n)) if n > 0 else "rating removed"
        self.notify(f"{label}  {song.title}", timeout=2)

    @work(group="mutate")
    async def _do_rate(self, song_id: str, rating: int) -> None:
        self._mutations += 1
        try:
            await self.client.set_rating(song_id, rating)
        except Exception as e:
            self.notify(f"rating failed: {e}", severity="warning")
        finally:
            self._mutations -= 1

    # ── lyrics ────────────────────────────────────────────────────────
    @work(exclusive=True, group="lyrics")
    async def action_show_lyrics(self) -> None:
        if self.client is None:
            return
        song = self.queue.current
        if song is None:
            self.notify("nothing playing", timeout=3)
            return
        self.notify("fetching lyrics…", timeout=2)
        lines = await self.client.get_lyrics(
            song.id,
            artist=song.artist,
            title=song.title,
            album=song.album,
            duration=song.duration,
        )
        if not lines:
            self.notify("no lyrics found", timeout=3)
            return
        self.push_screen(LyricsModal(song.title, song.artist, lines))

    # ── equalizer ─────────────────────────────────────────────────────
    def action_show_equalizer(self) -> None:
        if self.player is None:
            return
        eq_cfg = self._pcfg.get("equalizer", {
            "enabled": False,
            "preset": "flat",
            "bands": [0.0] * 10
        })
        from theiaplayer.screens import EqualizerModal
        self.push_screen(
            EqualizerModal(
                enabled=bool(eq_cfg.get("enabled", False)),
                preset=str(eq_cfg.get("preset", "flat")),
                gains=eq_cfg.get("bands", [0.0] * 10)
            ),
            self._equalizer_done
        )

    def _equalizer_done(self, result: dict | None) -> None:
        if not result:
            return
        self._pcfg["equalizer"] = result
        self._save_equalizer_settings(result)

    def _save_equalizer_settings(self, result: dict) -> None:
        path = self.dirs.config_file
        if not path.exists():
            return
        try:
            import tomlkit
            doc = tomlkit.parse(path.read_text())
            if "equalizer" not in doc:
                doc["equalizer"] = tomlkit.table()
            
            doc["equalizer"]["enabled"] = result["enabled"]
            doc["equalizer"]["preset"] = result["preset"]
            
            # Format bands array beautifully as a single line
            bands_array = tomlkit.array()
            for b in result["bands"]:
                bands_array.append(float(b))
            doc["equalizer"]["bands"] = bands_array
            
            path.write_text(tomlkit.dumps(doc))
        except Exception:
            pass

    # ── go to album / artist ──────────────────────────────────────────
    def action_go_to_album(self) -> None:
        song = self._highlighted_song() or self.queue.current
        if song is None or song.album_id is None:
            return
        self._load_album(song.album_id, song.album)

    def action_go_to_artist(self) -> None:
        song = self._highlighted_song() or self.queue.current
        if song is None or song.artist_id is None:
            return
        self._load_artist_songs(Artist(id=song.artist_id, name=song.artist))

    @work(exclusive=True, group="songs")
    async def _load_album(self, album_id: str, album_name: str) -> None:
        title = f"album · {album_name}"
        self.view = f"album:{album_id}"
        self._current_album_name = album_name
        self._highlight_view(None)
        try:
            songs = await self.client.get_album_songs(album_id)
        except Exception as e:
            self._connection_trouble(e)
            return
        self._show_songs(songs, title)
        self.query_one("#tracks-list", ClickList).focus()

    # ── selection ─────────────────────────────────────────────────────
    def action_toggle_selection(self) -> None:
        focused = self.focused
        if focused is None or focused.id != "tracks-list":
            return
        ol = self.query_one("#tracks-list")
        if ol.highlighted is None or ol.highlighted >= len(self._songs):
            return
        song = self._songs[ol.highlighted]
        if song.id in self._selection:
            self._selection.discard(song.id)
        else:
            self._selection.add(song.id)
        self._refresh_song_markers()

    def _clear_selection(self) -> None:
        if self._selection:
            self._selection.clear()
            self._refresh_song_markers()

    # ── mpv thread callbacks ──────────────────────────────────────────
    # These arrive on mpv's event thread and must NEVER block: a blocking
    # call_from_thread here deadlocks against player.terminate() on quit
    # (the UI thread joins the event thread while the event thread waits
    # for the UI thread). call_soon_threadsafe just enqueues and returns.
    def _mpv_position(self, position: float, duration: float) -> None:
        try:
            self._loop.call_soon_threadsafe(self._on_position, position, duration)
        except Exception:
            pass  # loop gone — app shutting down

    def _mpv_track_end(self, failed: bool) -> None:
        try:
            self._loop.call_soon_threadsafe(self._on_track_end, failed)
        except Exception:
            pass

    def _on_position(self, position: float, duration: float) -> None:
        if not self.is_running:
            return
        now = self.query_one("#now", NowPlaying)
        now.set_progress(position, duration)
        last_mpris = getattr(self, "_last_mpris_pos", -10.0)
        if self.mpris is not None and (abs(position - last_mpris) >= 5.0 or position < last_mpris):
            self._last_mpris_pos = position
            self.mpris.set_position(position)
        if position > 3:
            self._end_failures = 0
        song = self.queue.current
        if song and not self._scrobbled and duration > 0:
            if position >= min(duration / 2, 240):
                self._scrobbled = True
                self._scrobble(song.id, True)
        # crash-safe resume point & autoplay check, at most every 10s
        if position - self._last_persist >= 10 or position < self._last_persist:
            self._last_persist = position
            self._check_autoplay()
            self._persist_queue(position)

    def _on_track_end(self, failed: bool) -> None:
        if not self.is_running:
            return
            
        import time
        now_ts = time.time()
        last_play = getattr(self, "_last_play_time", 0.0)
        is_rapid_end = (now_ts - last_play) < 1.5

        if failed or is_rapid_end:
            self._end_failures += 1
            song = self.queue.current
            if self._end_failures >= 3:
                self.notify("⚠️ Error en salida de audio - restableciendo a dispositivo por defecto", severity="error", timeout=5)
                self.player.stop()
                if self.player:
                    self.player.set_audio_device("auto")
                self.dirs.save_state({"audio_device": "auto"})
                self.query_one("#now", NowPlaying).set_playing(False)
                self._end_failures = 0
                return
            else:
                self.notify(
                    f"stream failed: {song.title if song else '?'}",
                    severity="warning",
                    timeout=3,
                )
        else:
            self._end_failures = 0

        if getattr(self, "_sleep_timer_mode", None) == "track":
            self.player.stop()
            self._sleep_timer_mode = None
            self._sleep_timer_end = None
            self.notify("💤 Temporizador: fin de canción alcanzado", timeout=4)
            self._render_status()
            now = self.query_one("#now", NowPlaying)
            now.set_playing(False)
            now.set_progress(0.0, 0.0)
            self._render_queue()
            if self.mpris is not None:
                self.mpris.set_stopped()
            return

        song = self.queue.advance(natural=not failed and not is_rapid_end)
        if song is not None:
            self._play_current()
        else:
            self.player.stop()
            now = self.query_one("#now", NowPlaying)
            now.set_playing(False)
            now.set_progress(0.0, 0.0)
            self._render_queue()
            if self.mpris is not None:
                self.mpris.set_stopped()

    # ── queue ─────────────────────────────────────────────────────────
    def _render_queue(self) -> None:
        panel = self.query_one("#queue-panel")
        options = []
        for i, song in enumerate(self.queue.songs):
            row = Text(no_wrap=True, overflow="ellipsis")
            if i < self.queue.index:
                # already played: dim it way down, scroll up to revisit
                row.append(f"{i + 1:>2d} ", style=palette.dim)
                row.append(song.title, style=f"bold {palette.sub}")
                row.append(f"  {song.artist}", style=palette.text)
            elif i == self.queue.index:
                glyph = PLAY_GLYPH if (self.player and self.player.active and not self.player.paused) else PAUSE_GLYPH
                row.append(f"{glyph} ", style=f"bold {palette.green}")
                row.append(song.title, style=f"bold {palette.peach}")
                row.append(f"  {song.artist}", style=f"bold {palette.text}")
            else:
                row.append(f"{i + 1:>2d} ", style=f"bold {palette.text}")
                row.append(song.title, style=f"bold {palette.peach}")
                row.append(f"  {song.artist}", style=f"bold {palette.text}")
            options.append(Option(row, id=f"q{i}"))
        self._fill("#queue-list", options)
        ol = self.query_one("#queue-list", QueueList)
        # Bind the song list to the queue widget so the hover tooltip
        # can resolve the row index back to a full Song object.
        ol.set_songs(self.queue.songs, current_index=self.queue.index)
        if options and 0 <= self.queue.index < len(options):
            if ol.highlighted is None:
                ol.highlighted = self.queue.index
            # pin the current track to the top so the panel reads "up next";
            # only when the track changes, so manual scrollback isn't fought
            if self.queue.index != self._queue_scrolled_to:
                self._queue_scrolled_to = self.queue.index
                index = self.queue.index
                self.call_after_refresh(
                    lambda: ol.scroll_to(y=index, animate=False)
                )
        upcoming = self.queue.songs[self.queue.index + 1 :] if self.queue.index >= 0 else self.queue.songs
        remaining = sum(s.duration for s in upcoming)
        panel.border_subtitle = (
            f"{len(upcoming)}♪ up next · {anim.fmt_time(remaining)}" if self.queue.songs else None
        )

    def action_enqueue(self, play_next: bool) -> None:
        focused = self.focused
        if focused is None or focused.id != "tracks-list":
            return
        ol = self.query_one("#tracks-list", NavList)
        if self.view in ALBUM_VIEW_LABELS:
            if ol.highlighted is not None and ol.highlighted < len(self._albums):
                album = self._albums[ol.highlighted]
                self._enqueue_album(album, play_next=play_next)
            return
        if ol.highlighted is None or ol.highlighted >= len(self._songs):
            return
        if self._selection:
            songs = [s for s in self._songs if s.id in self._selection]
            if play_next:
                self.queue.add_next(songs)
            else:
                self.queue.add(songs)
            self._render_queue()
            self._persist_queue()
            self.notify(f"queued {'next: ' if play_next else ''}{len(songs)} tracks", timeout=2)
            self._clear_selection()
        else:
            song = self._songs[ol.highlighted]
            if play_next:
                self.queue.add_next([song])
            else:
                self.queue.add([song])
            self._render_queue()
            self._persist_queue()
            self.notify(f"queued {'next: ' if play_next else ''}{song.title}", timeout=2)

    def action_queue_remove(self) -> None:
        focused = self.focused
        if focused is None or focused.id != "queue-list":
            return
        ol = self.query_one("#queue-list", NavList)
        if ol.highlighted is None:
            return
        was_current = ol.highlighted == self.queue.index
        self.queue.remove(ol.highlighted)
        if was_current:
            self._play_current()
        else:
            self._render_queue()
        self._persist_queue()

    def action_queue_clear(self) -> None:
        self.queue.clear()
        self.player.stop()
        now = self.query_one("#now", NowPlaying)
        now.set_song(None)
        now.set_playing(False)
        self._render_queue()
        self._persist_queue()
        self.notify("queue cleared", timeout=2)
        if self.mpris is not None:
            self.mpris.set_stopped()

    def _persist_queue(self, position: float | None = None) -> None:
        data = self.queue.to_dict()
        data["position"] = position if position is not None else (self.player.position if self.player else 0.0)
        data["playback_source"] = getattr(self, "_playback_source", "other")
        self.dirs.write_cache("queue", data)

    # ── playlists ─────────────────────────────────────────────────────
    def _highlighted_song(self) -> Song | None:
        try:
            focused = self.focused
            if focused is not None and focused.id == "tracks-list":
                ol = self.query_one("#tracks-list", NavList)
                if ol.highlighted is not None and ol.highlighted < len(self._songs):
                    return self._songs[ol.highlighted]
            elif focused is not None and focused.id == "queue-list":
                ol = self.query_one("#queue-list", NavList)
                if ol.highlighted is not None and ol.highlighted < len(self.queue.songs):
                    return self.queue.songs[ol.highlighted]
        except Exception:
            pass
        return None

    def action_playlist_add(self) -> None:
        song = self._highlighted_song()
        if song is None:
            self.notify("highlight a track first (tracks or queue panel)", timeout=3)
            return

        def picked(choice: dict | None) -> None:
            if not choice:
                return
            if choice["action"] == "new":
                self.push_screen(
                    InputModal("new playlist", placeholder="name"),
                    lambda name: self._playlist_create(name, song) if name else None,
                )
            elif choice["action"] == "add":
                playlist_ids = choice["playlist_ids"]
                if not playlist_ids:
                    return
                for pid in playlist_ids:
                    self._playlist_append(pid, song)

        self.push_screen(PlaylistPickerModal(f"add “{song.title}” to…", self._playlists), picked)

    def _playlist_created_name(self, name: str | None) -> None:
        if name:
            self._playlist_create(name, None)

    @work(group="mutate")
    async def _playlist_create(self, name: str, song: Song | None) -> None:
        self._mutations += 1
        try:
            await self.client.create_playlist(name, [song.id] if song else [])
        except Exception as e:
            self.notify(f"couldn't create playlist: {e}", severity="error", timeout=5)
            return
        finally:
            self._mutations -= 1
        self.notify(
            f"created “{name}”" + (f" with {song.title}" if song else ""), timeout=3
        )
        self._load_playlists()

    @work(group="mutate")
    async def _playlist_append(self, playlist_id: str, song: Song) -> None:
        self._mutations += 1
        try:
            await self.client.add_to_playlist(playlist_id, [song.id])
        except Exception as e:
            self.notify(f"couldn't add to playlist: {e}", severity="error", timeout=5)
            return
        finally:
            self._mutations -= 1
        playlist = next((p for p in self._playlists if p.id == playlist_id), None)
        self.notify(f"added to “{playlist.name if playlist else 'playlist'}”", timeout=3)
        # the playlist's cached songs are stale now
        try:
            (self.dirs.cache_dir / f"playlist-songs-{playlist_id}.json").unlink()
        except OSError:
            pass
        self._load_playlists()

    # ── starring ──────────────────────────────────────────────────────
    def action_star(self) -> None:
        if self._selection:
            songs = [s for s in self._songs if s.id in self._selection]
            for s in songs:
                s.starred = not s.starred
                self._star(s.id, "song", s.starred)
            self._refresh_song_markers()
            self._render_queue()
            self._clear_selection()
            return
        song = self._highlighted_song()
        if song is None:
            return
        song.starred = not song.starred  # optimistic — the cache IS the truth
        self._star(song.id, "song", song.starred)
        self._refresh_song_markers()
        self._render_queue()
        current = self.queue.current
        if current is not None and song.id == current.id:
            current.starred = song.starred
            self.query_one("#now", NowPlaying).song = current

    @work(group="mutate")
    async def _star(self, item_id: str, kind: str, star: bool) -> None:
        self._mutations += 1
        try:
            await self.client.set_star(item_id, kind, star)
        except Exception as e:
            self.notify(f"couldn't {'star' if star else 'unstar'}: {e}", severity="warning")
        finally:
            self._mutations -= 1

    @work(group="mutate")
    async def _scrobble(self, song_id: str, submission: bool) -> None:
        if getattr(self, "private_mode", False):
            return
        try:
            await self.client.scrobble(song_id, submission)
        except Exception:
            pass  # scrobbling is best-effort

    # ── art ───────────────────────────────────────────────────────────
    @work(exclusive=True, group="art")
    async def _load_art(self, cover_id: str, key: str) -> None:
        panel = self.query_one("#art-panel", CoverArt)
        try:
            path = await self.client.cover_art(cover_id)
        except Exception:
            panel.placeholder()
            return
        panel.show(path, key)
        # Actualizar en caliente MPRIS una vez que la carátula se ha descargado en disco
        if self.mpris is not None and self.queue.current is not None:
            self.mpris.set_song(self.queue.current, str(path))

    # ── search ────────────────────────────────────────────────────────
    def action_search(self) -> None:
        if self.client is None:
            return
        self.push_screen(SearchModal(), self._search_done)

    def _search_done(self, result) -> None:
        if not result:
            return
        kind = result[0]
        if kind == "song":
            _, songs, index = result
            self._play_songs(songs, index)
        elif kind == "song-queue":
            _, song, play_next = result
            if play_next:
                self.queue.add_next([song])
            else:
                self.queue.add([song])
            self._render_queue()
            self._persist_queue()
            self.notify(f"queued {'next: ' if play_next else ''}{song.title}", timeout=2)
        elif kind == "album-queue":
            _, album, play_next = result
            self._enqueue_album(album, play_next=play_next)
        elif kind == "album":
            self._enqueue_album(result[1])
        elif kind == "artist":
            self._load_artist_songs(result[1])

    @work(group="mutate")
    async def _enqueue_album(self, album: Album, play_next: bool = False) -> None:
        try:
            songs = await self.client.get_album_songs(album.id)
        except Exception as e:
            self._connection_trouble(e)
            return
        if play_next:
            self.queue.add_next(songs)
        else:
            self.queue.add(songs)
        self._render_queue()
        self._persist_queue()
        self.notify(f"queued {'next: ' if play_next else ''}album: {album.name}", timeout=3)

    # ── misc actions ──────────────────────────────────────────────────
    def action_focus_panel(self, direction: int) -> None:
        lists = [
            self.query_one("#sidebar-list", NavList),
            self.query_one("#tracks-list", NavList),
            self.query_one("#queue-list", NavList),
        ]
        focused = self.focused
        try:
            i = lists.index(focused)
        except ValueError:
            i = 0 if direction > 0 else 1
            direction = 0 if direction > 0 else -1
        lists[(i + direction) % len(lists)].focus()

    def action_refresh(self) -> None:
        self._load_playlists()
        if self.view.startswith(("artist:", "album:")):
            pass  # ad-hoc view; nothing to re-trigger
        else:
            self._load_view(self.view)
        self.notify("refreshing", timeout=1.5)

    def _maybe_auto_refresh(self) -> None:
        if self.client is None or self._mutations > 0:
            return
        if self.screen is not self.screen_stack[0]:
            return  # modal open — don't yank state around underneath it
        self._load_playlists()
        # No recargar de forma automática la vista activa del medio para evitar cambiarle la lista
        # en curso al usuario de forma sorpresiva y perder su posición de scroll y foco.
        # El refresco de las canciones ahora se realiza exclusivamente de forma explícita presionando 'R'.
        # if not self.view.startswith(("artist:", "album:")):
        #     self._load_view(self.view)

    def action_help(self) -> None:
        self.push_screen(HelpModal(HELP_SECTIONS, title="theia-player · keys"))

    def on_kit_theme_changed(self) -> None:
        if not self.kit_theme_previewing:
            self.dirs.save_state({"theme": self.theme})
        self._render_status()
        if self.client is not None:
            self._render_sidebar()
            self._refresh_song_markers()
            self._render_queue()

    def _persist_width(self, selector: str, width: int | None) -> None:
        widths = self.dirs.load_state().get("widths", {})
        if width is None:
            widths.pop(selector, None)
        else:
            widths[selector] = width
        self.dirs.save_state({"widths": widths})
        if self.view == "home":
            self._refresh_song_markers()

    def on_resize(self, event) -> None:
        if self.view == "home":
            self._refresh_song_markers()

    def _connection_trouble(self, error: Exception) -> None:
        if isinstance(error, SubsonicError):
            self.notify(f"server error: {error}", severity="error", timeout=6)
        else:
            self.notify("offline — showing cached library", severity="warning", timeout=4)

    def on_key(self, event) -> None:
        """Handle keys that can't be expressed as parameterised Binding actions."""
        if event.key in ("1", "2", "3", "4", "5", "0"):
            focused = self.focused
            if focused is not None and focused.id == "tracks-list":
                self.action_rate(int(event.key))
                event.stop()

    async def action_quit(self) -> None:
        if self.mpris is not None:
            self.mpris.stop()
        if self.discord is not None:
            self.discord.stop()
        if self.player is not None:
            self._persist_queue()
            self.player.terminate()
        if self.client is not None:
            try:
                await self.client.close()
            except Exception:
                pass
        self.exit()

    def on_unmount(self) -> None:
        if self._ipc_server is not None:
            try:
                asyncio.create_task(self._ipc_server.stop())
            except Exception:
                pass
        if self.mpris is not None:
            self.mpris.stop()

    def on_app_blur(self, _) -> None:
        """Hide all floating tooltips when the terminal window loses focus."""
        try:
            sidebar = self.query_one("#sidebar-list", SidebarList)
            sidebar._cancel_hover_timer()
            sidebar._last_hover_idx = None
            if sidebar._hover_overlay is not None:
                sidebar._hover_overlay.hide()
        except Exception:
            pass
        try:
            queue = self.query_one("#queue-list", QueueList)
            queue._cancel_hover_timer()
            queue._last_hover_idx = None
            if queue._hover_overlay is not None:
                queue._hover_overlay.hide()
        except Exception:
            pass

    def _get_cached_audio_path(self, song: Song) -> Path:
        return self._audio_cache_dir / f"{song.id}.{song.suffix or 'mp3'}"

    def _cache_audio_async(self, song: Song) -> None:
        url = self.client.stream_url(song.id) if self.client else ""
        if url:
            self._download_song_to_cache(song, url)

    @work(group="cache_download")
    async def _download_song_to_cache(self, song: Song, url: str) -> None:
        if not hasattr(self, "_active_downloads"):
            self._active_downloads = set()
        if song.id in self._active_downloads:
            return
        self._active_downloads.add(song.id)
        try:
            dest = self._get_cached_audio_path(song)
            if dest.exists():
                return
            import httpx
            tmp_dest = dest.with_suffix(".tmp")
            self._rotate_audio_cache_if_needed()
            async with httpx.AsyncClient() as client:
                async with client.stream("GET", url) as response:
                    if response.status_code == 200:
                        with open(tmp_dest, "wb") as f:
                            async for chunk in response.aiter_bytes():
                                f.write(chunk)
                        if tmp_dest.exists():
                            tmp_dest.rename(dest)
        except Exception:
            pass
        finally:
            self._active_downloads.discard(song.id)

    def _rotate_audio_cache_if_needed(self) -> None:
        try:
            limit = float(self._pcfg.get("cache_size_gb", 2.0)) * 1024 * 1024 * 1024
            dir_path = self._audio_cache_dir
            if not dir_path.exists():
                return
            files = [
                (f, f.stat())
                for f in dir_path.iterdir()
                if f.is_file() and not f.name.endswith(".tmp")
            ]
            total_size = sum(stat.st_size for _, stat in files)
            if total_size <= limit:
                return
            files.sort(key=lambda x: x[1].st_atime)
            target_size = limit * 0.8
            for f, stat in files:
                try:
                    f.unlink()
                    total_size -= stat.st_size
                    if total_size <= target_size:
                        break
                except Exception:
                    pass
        except Exception:
            pass

def watchdog_thread() -> None:
    import time
    import os
    import sys
    import traceback
    
    # Esperar 5 segundos
    time.sleep(5.0)
    
    # Si la aplicacion no ha indicado que se inicio correctamente en el hilo de la UI,
    # recopilamos las trazas de todos los hilos activos del proceso, las guardamos en /tmp/theia-player.log
    # y abortamos el proceso inmediatamente para liberar la terminal del usuario.
    global APP_STARTED
    if not APP_STARTED:
        log_path = "/tmp/theia-player.log"
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write("\n🚨 WATCHDOG TIMEOUT: El reproductor se quedo congelado en el arranque (>5.0s).\n")
                f.write("=== COLA DE LLAMADAS DE HILOS (STACK TRACES) ===\n")
                for thread_id, frame in sys._current_frames().items():
                    f.write(f"\n--- Thread {thread_id} ---\n")
                    traceback.print_stack(frame, file=f)
        except Exception:
            pass
        os._exit(1)

def main() -> None:
    import os
    import sys
    import threading
    import traceback

    CLI_COMMANDS = {
        "play", "pause", "play-pause", "playpause", "toggle",
        "next", "prev", "previous", "skip", "stop", "mute",
        "vol", "volume", "status",
    }
    if len(sys.argv) > 1 and sys.argv[1].lower() in CLI_COMMANDS:
        from theiaplayer.ipc import send_ipc_command
        cmd = sys.argv[1].lower()
        args = sys.argv[2:]
        res = send_ipc_command(cmd, *args)
        if res is None:
            print("theia-player is not currently running.", file=sys.stderr)
            sys.exit(1)
        if cmd == "status":
            if res.get("status") in ("playing", "paused"):
                print(f"[{res.get('status').upper()}] {res.get('title')} — {res.get('artist')} ({res.get('album')}) [{res.get('position')}s/{res.get('duration')}s] (vol: {res.get('volume')}%)")
            else:
                print("[STOPPED] No active playback")
        else:
            print(f"theia-player: {res.get('action', cmd)} -> {res.get('status', 'ok')}")
        sys.exit(0)

    # Silenciar warnings menores de PipeWire
    os.environ["PIPEWIRE_DEBUG"] = "0"

    # Ghostty/Kitty detection and textual_image TTY-query bypass live in
    # ``theiaplayer.terminal_probe`` and run automatically when the package
    # is imported (via theiaplayer/__init__.py). Nothing else to do here.

    log_path = "/tmp/theia-player.log"
    try:
        # Intentar limpiar el archivo de log viejo para partir de cero
        if os.path.exists(log_path):
            os.remove(log_path)
    except Exception:
        pass
        
    try:
        with open(log_path, "a", encoding="utf-8") as log_file:
            log_file.write("=== INICIANDO THEIA-PLAYER INTERACTIVO ===\n")
            
        # Lanzar el hilo de watchdog daemonizado de fondo para liberar de inmediato la terminal ante cualquier bloqueo
        t = threading.Thread(target=watchdog_thread, daemon=True)
        t.start()
        
        # Ejecutar la aplicacion
        TheIAPlayerApp().run()
        
    except (KeyboardInterrupt, SystemExit):
        sys.exit(0)
    except Exception:
        # CAPTURAR CUALQUIER EXCEPCIÓN DEL ARRANQUE Y GUARDARLA AL LOG
        try:
            with open(log_path, "a", encoding="utf-8") as log_file:
                log_file.write("\n🚨 CRASH CRÍTICO EN EL ARRANQUE:\n")
                traceback.print_exc(file=log_file)
        except Exception:
            pass
        # Tambien imprimirlo a stderr real por si la Alternate Screen se cierra para que el usuario tenga el traceback en consola
        sys.stderr.write("\n🚨 CRASH CRÍTICO EN EL ARRANQUE:\n")
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()
