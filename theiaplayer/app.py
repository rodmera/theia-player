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
import logging
import os
import random
import subprocess
import time
from typing import Any, Iterable

from rich.cells import cell_len
from rich.text import Text
from textual import on, work
from textual.app import SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option, OptionDoesNotExist

from ricekit import KitApp, icons, palette
from ricekit.modals import HelpModal
from ricekit.storage import AppDirs
from ricekit.widgets import NavList, Splitter

from theiaplayer import (
    anim,
    config as playerconfig,
    history_features as histfeat,
    library_features as libfeat,
    mpris as mprismod,
    new_releases as relfeat,
    player as playermod,
)
from theiaplayer.api import SubsonicClient, SubsonicError
from theiaplayer.art import CoverArt
from theiaplayer.models import Album, Artist, Playlist, Song
from theiaplayer.playqueue import PlayQueue
from theiaplayer.roon_actions import (
    RoonActionsMixin,
    build_artist_header_options,
    build_daily_selection_options,
    merge_spotlight_preserving_existing,
    resolve_album_artist,
)
from theiaplayer.screens import InputModal, LyricsModal, OnboardingScreen, SearchModal, PlaylistPickerModal
from theiaplayer.text_wrap import truncate_cells, wrap_styled_text
from theiaplayer.widgets import ClickList, Logo, MultiRowFooter, NowPlaying, PAUSE_GLYPH, PLAY_GLYPH

VIEWS = [
    ("home", "home"),
    ("all-songs", "all tracks"),
    ("newest", "recently added"),
    ("recent", "recently played"),
    ("history", "historial"),
    ("frequent", "most played"),
    ("starred", "starred"),
    ("radio", "internet radio"),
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
            ("o", "radio desde tema, álbum o artista (biblioteca)"),
            ("C", "reseña completa del álbum (1-9 colaboradores)"),
            ("K", "créditos: explorar por productor / compositor / músico"),
            ("F", "Focus: filtros combinables de álbumes"),
            ("I", "stats: estadísticas de escucha"),
            ("Y", "Signal Path (formato, ReplayGain, EQ, gapless, salida)"),
            ("M", "etiquetas propias del álbum (JSON local)"),
            ("D", "ecualizador por audífono (AKG K371 / Soundcore P40i)"),
            ("U", "novedades de tus artistas (MusicBrainz)"),
            ("H", "historial por día (retomar álbum en pista exacta)"),
            ("L", "show / scroll lyrics of current track"),
            ("S", "create share link (copies to clipboard)"),
            ("R", "refresh from server"),
        ],
    ),
    (
        "app",
        [
            ("N", "toggle desktop notifications"),
            ("P", "modo privado (pausa scrobbling)"),
            ("ctrl+d", "cambiar dispositivo de salida de audio"),
            ("ctrl+p", "paleta de comandos"),
            ("t", "cycle kit themes"),
            ("T", "theme picker (live preview)"),
            ("?", "this help"),
            ("q", "quit"),
        ],
    ),
]

APP_STARTED: bool = False

_LOG = logging.getLogger(__name__)
_CACHED_GEMINI_KEY: str | None = None
_GEMINI_KEY_CHECKED: bool = False
_SPOTLIGHT_FAIL_COOLDOWN_S: float = 300.0
_SPOTLIGHT_FIELDS = ("album", "artist", "year", "label", "genre", "producer", "composers", "key_musicians", "trivia", "booklet_notes")


def _parse_env_key_value(raw_val: str) -> str:
    val = raw_val.strip()
    if val and val[0] in ("'", '"'):
        quote = val[0]
        end = val.find(quote, 1)
        val = val[1:end] if end != -1 else val[1:]
    else:
        val = val.split("#", 1)[0].strip()
    if not val or val.startswith("$"):
        return ""
    return val


def get_gemini_api_key() -> str | None:
    """Resolve GEMINI_API_KEY from environment or common .env files (with negative cache)."""
    global _CACHED_GEMINI_KEY, _GEMINI_KEY_CHECKED
    if _GEMINI_KEY_CHECKED:
        return _CACHED_GEMINI_KEY

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if api_key:
        _CACHED_GEMINI_KEY = api_key
        _GEMINI_KEY_CHECKED = True
        return api_key

    for env_file in (
        os.path.expanduser("~/.openclaw/.env"),
        os.path.expanduser("~/.openclaw/workspace/.env"),
        os.path.expanduser("~/.config/theia-player/.env"),
        os.path.expanduser("~/.bashrc"),
        os.path.expanduser("~/.zshrc"),
    ):
        if not os.path.exists(env_file):
            continue
        try:
            with open(env_file, "r", encoding="utf-8", errors="ignore") as ef:
                for line in ef:
                    line = line.strip()
                    if line.startswith("export "):
                        line = line[7:].strip()
                    for key_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                        if line.startswith(f"{key_name}="):
                            val = _parse_env_key_value(line.split("=", 1)[1])
                            if val:
                                _CACHED_GEMINI_KEY = val
                                _GEMINI_KEY_CHECKED = True
                                return val
        except OSError as exc:
            _LOG.debug("[spotlight] no se pudo leer %s: %s", env_file, exc)
    _GEMINI_KEY_CHECKED = True
    return None


def _normalize_spotlight_data(raw: Any) -> dict[str, str] | None:
    """Validate and coerce spotlight payload fields to safe strings."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    for key in _SPOTLIGHT_FIELDS:
        val = raw.get(key)
        if val is None:
            continue
        if isinstance(val, list):
            sep = " " if key in ("trivia", "booklet_notes") else ", "
            out[key] = sep.join(str(item).strip() for item in val if item is not None and str(item).strip())
        else:
            out[key] = str(val).strip()
    return out


def _run_gemini_spotlight_query(album_name: str, artist_name: str) -> dict | None:
    """Fetch album credits and trivia JSON from Gemini for the Home Spotlight."""
    api_key = get_gemini_api_key()
    if not api_key:
        return None
    try:
        from google import genai
        from google.genai import types as genai_types

        # Gemini exige timeout/deadline >= 10s; usamos 20s para no colgar hilos del executor.
        client = genai.Client(api_key=api_key, http_options=genai_types.HttpOptions(timeout=20_000))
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
        try:
            response = client.models.generate_content(model="gemini-3.5-flash", contents=prompt)
        finally:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as close_exc:
                    _LOG.debug("[spotlight] error cerrando cliente Gemini: %s", close_exc)
        if not response or not response.text:
            return None
        cleaned_text = response.text.strip()
        if cleaned_text.startswith("```"):
            lines_text = cleaned_text.splitlines()
            if lines_text and lines_text[0].startswith("```"):
                lines_text = lines_text[1:]
            if lines_text and lines_text[-1].startswith("```"):
                lines_text = lines_text[:-1]
            cleaned_text = "\n".join(lines_text).strip()
        data = _normalize_spotlight_data(json.loads(cleaned_text))
        if not data:
            return None
        data["status"] = "cached"
        return data
    except Exception as exc:
        _LOG.debug("[spotlight] error consultando Gemini para '%s': %s", album_name, exc)
        return None


class TheIAPlayerApp(RoonActionsMixin, KitApp):
    TITLE = "theia-player"

    BINDINGS = [
        Binding("space", "play_pause", "play/pause"),
        Binding("n", "next_track", "next"),
        Binding("b", "prev_track", show=False),
        Binding("slash", "search", "buscar"),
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
        Binding("t", "cycle_kit_theme", "tema"),
        Binding("T", "change_theme", show=False),
        Binding("i", "toggle_pin", "pin", show=True),
        Binding("question_mark", "help", "ayuda"),
        Binding("N", "toggle_notifications", "silent", show=True),
        Binding("P", "toggle_private_mode", "privado", show=True),
        Binding("L", "show_lyrics", "letras", show=True),
        Binding("ctrl+d", "switch_audio_device", "audio", show=True),
        Binding("backspace,escape,alt+left", "go_back", "volver", show=True),
        Binding("alt+a", "filter_albums", "albums", show=False),
        Binding("alt+s", "filter_singles", "singles/EPs", show=False),
        Binding("alt+o", "filter_all", "all releases", show=False),
        Binding("o", "start_radio", "radio", show=True),
        Binding("C", "show_spotlight_modal", "reseña", show=True),
        Binding("K", "show_credits_explorer", "créditos", show=True),
        Binding("F", "show_focus", "focus", show=True),
        Binding("I", "show_stats", "stats", show=True),
        Binding("Y", "show_signal_path", "signal path", show=True),
        Binding("M", "edit_album_tags", "etiquetas", show=True),
        Binding("D", "show_eq_modal", "EQ", show=True),
        Binding("U", "show_new_releases", "novedades", show=True),
        Binding("H", "show_listening_history", "historial", show=True),
        Binding("q", "quit", "salir"),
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
    #sidebar-panel { width: 32; }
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
        self._last_home_width: int | None = None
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
        if isinstance(cached, dict):
            if mem_cache is not None:
                while len(mem_cache) >= 32:
                    mem_cache.pop(next(iter(mem_cache)))
                mem_cache[album_id] = cached
            return cached
        return None

    def _write_spotlight(self, album_id: str | None, data: dict | None) -> None:
        """Write spotlight data to L1 in-memory cache (LRU cap 32) and L2 disk cache."""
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
                yield ClickList(id="sidebar-list")
            yield Splitter("#sidebar-panel", on_resized=self._persist_width, id="split1")
            with Vertical(id="tracks-panel", classes="panel"):
                yield ClickList(id="tracks-list")
            yield Splitter("#side", invert=True, on_resized=self._persist_width, id="split2")
            with Vertical(id="side"):
                yield CoverArt(id="art-panel")
                with Vertical(id="queue-panel", classes="panel"):
                    yield ClickList(id="queue-list")
        yield NowPlaying(id="now")
        yield MultiRowFooter()

    def get_system_commands(self, screen) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        if isinstance(screen, OnboardingScreen):
            return
        yield SystemCommand(
            "Radio desde biblioteca (o)",
            "Inicia radio desde el tema, álbum o artista actual",
            self.action_start_radio,
        )
        yield SystemCommand(
            "Reseña del álbum (C)",
            "Muestra reseña, créditos y colaboradores del álbum",
            self.action_show_spotlight_modal,
        )
        yield SystemCommand(
            "Créditos: explorar (K)",
            "Explorar por productor, compositor o músico",
            self.action_show_credits_explorer,
        )
        yield SystemCommand(
            "Focus: filtros de álbumes (F)",
            "Filtros combinables por década, género y etiquetas",
            self.action_show_focus,
        )
        yield SystemCommand(
            "Stats: estadísticas de escucha (I)",
            "Top artistas, álbumes, géneros y reproducciones",
            self.action_show_stats,
        )
        yield SystemCommand(
            "Signal Path (Y)",
            "Formato, sample rate, ReplayGain, gapless y dispositivo",
            self.action_show_signal_path,
        )
        yield SystemCommand(
            "Etiquetas del álbum (M)",
            "Editar etiquetas locales del álbum actual",
            self.action_edit_album_tags,
        )
        yield SystemCommand(
            "Ecualizador por audífono (D)",
            "Elegir perfil paramétrico AutoEq (AKG K371 / Soundcore P40i / Off)",
            self.action_show_eq_modal,
        )
        yield SystemCommand(
            "Novedades de tus artistas (U)",
            "Álbumes y EPs nuevos de tus artistas vía MusicBrainz",
            self.action_show_new_releases,
        )
        yield SystemCommand(
            "Historial por día (H)",
            "Línea de tiempo diaria con opción de retomar álbum",
            self.action_show_listening_history,
        )

    def on_mount(self) -> None:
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
        self._apply_eq_profile(self._get_eq_store().get_profile_id(), persist=False)
        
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

    def _render_status(self) -> None:
        if self.client is None:
            return
        host = self.client.server.split("://", 1)[-1]
        text = Text()
        if getattr(self, "private_mode", False):
            text.append("[Private] ", style="bold #ff007f")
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

            busy = any(
                not w.is_finished
                for w in self.workers
                if w.group in ("lib", "songs")
            )
            viz_settling = any(h > 0.01 for h in now.viz.heights)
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

            panel = getattr(self, "_cached_tracks_panel", None)
            if panel is None or not panel.is_mounted:
                panel = self.query_one("#tracks-panel")
                self._cached_tracks_panel = panel
            if busy:
                panel.border_subtitle = f"{anim.spinner(int(now._tick))} refreshing"
            elif panel.border_subtitle and "refreshing" in panel.border_subtitle:
                count = (
                    len(self._songs)
                    if self.view == "home"
                    else self.query_one("#tracks-list", NavList).option_count
                )
                panel.border_subtitle = str(count) if count else None
        except LookupError:
            return  # shutdown race: the timer can fire while widgets unmount
        except Exception as exc:
            if not getattr(self, "_hb_err_logged", False):
                self._hb_err_logged = True
                import sys
                print(f"[theia-player] heartbeat error: {type(exc).__name__}: {exc}", file=sys.stderr)
            return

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
                "radio": ("Radio por internet", "Streaming", "Emisoras configuradas en Navidrome"),
                "shuffle-all": ("Mezclar todo", "Reproducción", "Mezcla aleatoria de toda la biblioteca"),
            }

            for view_id, label in VIEWS:
                row = Text(no_wrap=True, overflow="ellipsis")
                glyph, color = ("◍", palette.mauve)
                if view_id == "home":
                    glyph, color = "🏠", palette.peach
                elif view_id == "starred":
                    glyph, color = icons.STAR, palette.yellow
                elif view_id == "radio":
                    glyph, color = "📻", palette.blue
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
            options.append(Option(Text("álbumes", style=f"bold {palette.dim}"), disabled=True))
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
                row.append(f"{glyph} ", style=color)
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
                options.append(Option(Text("favorites", style=f"bold {palette.dim}"), disabled=True))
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
                    row.append(f"{glyph} ", style=palette.peach)
                    row.append(pin["name"], style=palette.text)
                    pin_option_id = f"pin:{pin['id']}"
                    options.append(Option(row, id=pin_option_id))

                    tooltip_map[pin_option_id] = {
                        "title": pin["name"],
                        "category": f"Favorito · {pin_type}",
                        "details": "Acceso rápido fijado en la barra lateral",
                        "border_title": "favorito",
                    }

            import unicodedata
            def _norm(s: str) -> str:
                return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")

            # Categorize playlists into Ambientes (moods/épocas), Géneros, and Playlists
            mood_keywords = [
                "lectura", "suave", "nocturna", "work", "focus", "concentracion",
                "chill", "relax", "ambient", "joyas", "80s", "energia", "manana",
                "90s", "clasicos", "sin escuchar",
            ]

            ambientes = []
            generos = []
            others = []

            for p in self._playlists:
                name_l = _norm(p.name)
                if name_l.startswith(("genero · ", "genre · ")):
                    generos.append(p)
                elif any(kw in name_l for kw in mood_keywords):
                    ambientes.append(p)
                else:
                    others.append(p)

            # Render Ambientes / Moods
            if ambientes:
                options.append(Option(Text(" "), disabled=True))
                options.append(Option(Text("ambientes & modos", style=f"bold {palette.dim}"), disabled=True))
                icons_map = {
                    "lectura": "📖",
                    "suave": "☕",
                    "nocturna": "🌙",
                    "work": "🎯",
                    "focus": "🎯",
                    "joyas": "💎",
                    "80s": "🎸",
                    "energia": "⚡",
                    "manana": "🌅",
                    "90s": "🪩",
                    "clasicos": "📻",
                    "sin escuchar": "🆕",
                }
                for p in ambientes:
                    name_l = _norm(p.name)
                    icon = "🎧"
                    for kw, ic in icons_map.items():
                        if kw in name_l:
                            icon = ic
                            break
                    row = Text(no_wrap=True, overflow="ellipsis")
                    row.append(f"{icon} ", style=palette.sub)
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
                options.append(Option(Text("playlists", style=f"bold {palette.dim}"), disabled=True))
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
                            folder_row.append(f"{icon} {folder}", style=f"bold {palette.peach}")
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
                        row.append("  ", style=palette.vfaint)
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
                options.append(Option(Text("géneros", style=f"bold {palette.dim}"), disabled=True))
                for p in generos:
                    clean_name = p.name.split("·", 1)[1].strip() if "·" in p.name else p.name
                    row = Text(no_wrap=True, overflow="ellipsis")
                    row.append("🎷 ", style=palette.blue)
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
            new_row.append(f"{icons.PLUS} ", style=palette.green)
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
    async def _fetch_home_songs(self) -> list[Song]:
        """Resolve spotlight album, load tracklist, seed cache and trigger async Gemini credits."""
        current_song = self.queue.current
        album_id = current_song.album_id if (current_song and current_song.album_id) else None
        album_name = current_song.album if (current_song and current_song.album) else None
        artist_hint = (
            (getattr(current_song, "album_artist", "") or current_song.artist)
            if current_song
            else None
        )

        album_list: list[Album] = []
        if not album_id:
            album_list = await self.client.get_album_list("recent", size=30)
            if not album_list:
                return []
            selected = random.Random(time.strftime("%Y-%m-%d")).choice(album_list)
            album_id, album_name, artist_hint = selected.id, selected.name, selected.artist

        cached_album = self.dirs.read_cache(f"home-album-{album_id}")
        if cached_album and cached_album.get("songs"):
            songs = [Song.from_dict(s) for s in cached_album["songs"]]
        else:
            songs = await self.client.get_album_songs(album_id)
            if songs:
                self.dirs.write_cache(f"home-album-{album_id}", {"songs": [s.to_dict() for s in songs]})

        artist_name = resolve_album_artist(artist_hint, songs)
        self._current_spotlight_album_id = album_id
        cached = self._read_spotlight(album_id)
        if not cached:
            first_song = songs[0] if songs else None
            cached = {
                "album": album_name or (first_song.album if first_song else "N/A"),
                "artist": artist_name,
                "year": str(first_song.year) if (first_song and first_song.year) else "N/A",
                "label": "N/A",
                "genre": first_song.genre if (first_song and first_song.genre) else "N/A",
                "trivia": "",
                "status": "pending",
            }
            self._write_spotlight(album_id, cached)

        # Selección diaria (3–5 álbumes con reseña) usando caché existente sin bloquear el arranque
        if not album_list:
            raw_cached_albums = self.dirs.read_cache("albums-albums-all")
            if isinstance(raw_cached_albums, dict) and raw_cached_albums.get("albums"):
                album_list = [Album.from_dict(a) for a in raw_cached_albums["albums"]]
        if album_list:
            raw_songs = self.dirs.read_cache("all-songs")
            all_songs = [Song.from_dict(s) for s in raw_songs["songs"]] if (isinstance(raw_songs, dict) and raw_songs.get("songs")) else songs
            daily = libfeat.select_daily_albums(album_list, all_songs, self._read_spotlight, limit=5)
            self._daily_selection = daily
            self._daily_albums = [d["album"] for d in daily if d.get("album") is not None]
        else:
            self._daily_selection = []
            self._daily_albums = []

        self._current_spotlight_text = str(cached.get("trivia") or "")
        if self._should_fetch_spotlight(cached) and get_gemini_api_key():
            self._fetch_spotlight_trivia_async(album_id, album_name or cached.get("album", "N/A"), artist_name or cached.get("artist", "N/A"))
        return songs

    async def _fetch_songs_for_view(self, view_id: str) -> list[Song]:
        if view_id == "home":
            return await self._fetch_home_songs()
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

    def _should_fetch_spotlight(self, cached: dict | None) -> bool:
        """Decide if spotlight needs Gemini fetch, respecting cached status and failure cooldown."""
        if not cached:
            return True
        status = cached.get("status")
        if status == "cached":
            return False
        if status == "failed":
            failed_at = float(cached.get("failed_at") or 0.0)
            return (time.time() - failed_at) >= _SPOTLIGHT_FAIL_COOLDOWN_S
        has_trivia = bool(cached.get("trivia"))
        has_credits = any(cached.get(k) and cached.get(k) != "N/A" for k in ("producer", "composers", "key_musicians"))
        return not has_trivia or not has_credits

    def _mark_spotlight_failed(self, album_id: str, existing: dict | None, error: str | None = None) -> None:
        record = dict(existing) if isinstance(existing, dict) else {}
        record["status"] = "failed"
        record["failed_at"] = time.time()
        if error:
            record["error"] = error
        self._write_spotlight(album_id, record)

    def _get_spotlight_in_flight(self) -> set[str]:
        in_flight = getattr(self, "_spotlight_in_flight", None)
        if in_flight is None:
            in_flight = set()
            self._spotlight_in_flight = in_flight
        return in_flight

    @work(exclusive=True, group="spotlight_gen")
    async def _fetch_spotlight_trivia_async(self, album_id: str, album_name: str, artist_name: str) -> None:
        in_flight = self._get_spotlight_in_flight()
        if album_id in in_flight:
            return
        in_flight.add(album_id)
        existing = self._read_spotlight(album_id)
        try:
            loop = asyncio.get_running_loop()
            data = await loop.run_in_executor(None, _run_gemini_spotlight_query, album_name, artist_name)
            if data:
                data = merge_spotlight_preserving_existing(existing, data)
                self._write_spotlight(album_id, data)
                if getattr(self, "_current_spotlight_album_id", None) == album_id:
                    self._current_spotlight_text = str(data.get("trivia") or "")
                    if self.view == "home":
                        self._render_home_spotlight()
            else:
                self._mark_spotlight_failed(album_id, existing)
        except Exception as exc:
            _LOG.debug("[spotlight] fetch falló para %s: %s", album_id, exc)
            self._mark_spotlight_failed(album_id, existing, str(exc))
        finally:
            in_flight.discard(album_id)

    def _render_home_spotlight(self) -> None:
        self._show_songs(self._songs, "home · spotlight")

    def _prefetch_upcoming_spotlights(self) -> None:
        """Prefetch Spotlight context for upcoming albums in the queue."""
        if not hasattr(self, "queue") or not self.queue or not self.queue.songs:
            return
        if not get_gemini_api_key():
            return
        in_flight = self._get_spotlight_in_flight()
        curr_idx = getattr(self.queue, "index", 0)
        seen = {self.queue.current.album_id} if (self.queue.current and self.queue.current.album_id) else set()
        for song in self.queue.songs[curr_idx + 1 : curr_idx + 6]:
            if song.album_id and song.album_id not in seen and song.album_id not in in_flight:
                seen.add(song.album_id)
                cached = self._read_spotlight(song.album_id)
                if self._should_fetch_spotlight(cached):
                    album_songs = [s for s in self.queue.songs if s.album_id == song.album_id]
                    alb_artist = resolve_album_artist(getattr(song, "album_artist", "") or song.artist, album_songs)
                    self._prefetch_single_spotlight_async(song.album_id, song.album or "N/A", alb_artist)

    @work(group="spotlight_prefetch")
    async def _prefetch_single_spotlight_async(self, album_id: str, album_name: str, artist_name: str) -> None:
        in_flight = self._get_spotlight_in_flight()
        if album_id in in_flight:
            return
        in_flight.add(album_id)
        existing = self._read_spotlight(album_id)
        try:
            loop = asyncio.get_running_loop()
            data = await loop.run_in_executor(None, _run_gemini_spotlight_query, album_name, artist_name)
            if data:
                data = merge_spotlight_preserving_existing(existing, data)
                self._write_spotlight(album_id, data)
                if getattr(self, "_current_spotlight_album_id", None) == album_id:
                    self._current_spotlight_text = str(data.get("trivia") or "")
                    if self.view == "home":
                        self._render_home_spotlight()
            else:
                self._mark_spotlight_failed(album_id, existing)
        except Exception as exc:
            _LOG.debug("[spotlight] prefetch falló para %s: %s", album_id, exc)
            self._mark_spotlight_failed(album_id, existing, str(exc))
        finally:
            in_flight.discard(album_id)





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

    def _spotlight_panel_width(self) -> int:
        # 1) Medir #tracks-list (NavList): descuenta padding horizontal y reserva scrollbar vertical.
        try:
            ol = self.query_one("#tracks-list")
        except Exception:
            ol = None
        if ol is not None:
            sb_raw = getattr(getattr(ol, "styles", None), "scrollbar_size_vertical", 1)
            sb = sb_raw if isinstance(sb_raw, int) and sb_raw >= 0 else 1
            scr_w = getattr(getattr(ol, "scrollable_content_region", None), "width", None)
            if isinstance(scr_w, int) and scr_w > 12:
                if not bool(getattr(ol, "show_vertical_scrollbar", False)):
                    scr_w -= sb
                return max(20, scr_w)
            cs_w = getattr(getattr(ol, "content_size", None), "width", None)
            if isinstance(cs_w, int) and cs_w > 12:
                return max(20, cs_w - sb)
            sz_w = getattr(getattr(ol, "size", None), "width", None)
            if isinstance(sz_w, int) and sz_w > 12:
                if getattr(ol, "id", None) == "tracks-list":
                    return max(20, sz_w - 2 - sb)
                return max(20, sz_w - 5)

        # 2) Fallback: medir #tracks-panel (descuenta borde=2, padding=2, scrollbar=1).
        try:
            panel = self.query_one("#tracks-panel")
        except Exception:
            panel = None
        if panel is not None:
            cs_w = getattr(getattr(panel, "content_size", None), "width", None)
            if isinstance(cs_w, int) and cs_w > 12:
                return max(20, cs_w - 3)
            sz_w = getattr(getattr(panel, "size", None), "width", None)
            if isinstance(sz_w, int) and sz_w > 12:
                return max(20, sz_w - 5)

        return 72

    def _maybe_refresh_home_for_width(self) -> bool:
        """Re-render Home solo cuando el ancho real de #tracks-list cambió."""
        if getattr(self, "view", None) != "home":
            return False
        width = self._spotlight_panel_width()
        prev_width = getattr(self, "_last_home_width", None)
        if width == prev_width:
            return False
        has_content = bool(
            getattr(self, "_songs", None)
            or getattr(self, "_daily_selection", None)
            or getattr(self, "_new_releases", None)
            or getattr(self, "_current_spotlight_album_id", None)
        )
        if not has_content:
            self._last_home_width = width
            return False
        try:
            options = self._get_tracks_options()
            self._fill("#tracks-list", options, "#tracks-panel")
        except (NoMatches, LookupError):
            self._last_home_width = prev_width
            return False
        self._last_home_width = width
        return True

    def on_resize(self, _event=None) -> None:
        if getattr(self, "view", None) != "home":
            return
        if getattr(self, "is_running", False):
            self.call_after_refresh(self._maybe_refresh_home_for_width)
        else:
            self._maybe_refresh_home_for_width()

    @staticmethod
    def _fmt_spotlight_value(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, list):
            parts: list[str] = []
            for item in val:
                if item is None:
                    continue
                cleaned = " ".join(str(item).split())
                if cleaned and cleaned.upper() != "N/A":
                    parts.append(cleaned)
            text = ", ".join(parts)
        else:
            text = " ".join(str(val).split())
        return "" if not text or text.upper() == "N/A" else text

    def _get_home_spotlight_state(self) -> tuple[dict[str, Any] | None, str]:
        album_id = getattr(self, "_current_spotlight_album_id", None)
        if not album_id:
            return None, ""
        cached = self._read_spotlight(album_id)
        has_metadata = isinstance(cached, dict) and any(
            cached.get(k) for k in ("album", "artist", "trivia", "text")
        )
        spotlight_text = str(getattr(self, "_current_spotlight_text", "") or "").strip()
        if not has_metadata and not spotlight_text:
            return None, ""
        return (cached if has_metadata else None), spotlight_text

    def _home_album_header_options(
        self,
        state: tuple[dict[str, Any] | None, str] | None = None,
        width: int | None = None,
    ) -> list[Option]:
        """Encabezado compacto del álbum actual con wrap limpio al ancho disponible."""
        cached, _ = self._get_home_spotlight_state() if state is None else state
        if not cached:
            return []

        album = self._fmt_spotlight_value(cached.get("album"))
        artist = self._fmt_spotlight_value(cached.get("artist"))
        meta_parts = [
            part
            for part in (
                self._fmt_spotlight_value(cached.get("year")),
                self._fmt_spotlight_value(cached.get("label")),
                self._fmt_spotlight_value(cached.get("genre")),
            )
            if part
        ]
        if not album and not artist and not meta_parts:
            return []

        target_width = self._spotlight_panel_width() if width is None else width
        header_segments: list[tuple[str, str]] = []
        if album:
            header_segments.append((album, f"bold {palette.text}"))
        if artist:
            if album:
                header_segments.append((" — ", palette.dim))
            header_segments.append((artist, palette.sub))
        if meta_parts:
            header_segments.append((f" ({' · '.join(meta_parts)})", palette.dim))

        header = wrap_styled_text(
            ("  📌 ", f"bold {palette.lav}"),
            header_segments,
            target_width,
            indent="     ",
        )
        options: list[Option] = [Option(header, disabled=True)]

        credit_parts: list[str] = []
        for label, key in (
            ("Mezcla", "producer"),
            ("Autor", "composers"),
            ("Músicos", "key_musicians"),
        ):
            val = self._fmt_spotlight_value(cached.get(key))
            if val:
                credit_parts.append(f"{label}: {val}")
        if credit_parts:
            credits_line = wrap_styled_text(
                ("     ", palette.sub),
                [(" · ".join(credit_parts), palette.sub)],
                target_width,
                indent="     ",
            )
            options.append(Option(credits_line, disabled=True))

        return options

    def _home_spotlight_context_options(
        self,
        state: tuple[dict[str, Any] | None, str] | None = None,
        width: int | None = None,
    ) -> list[Option]:
        """Reseña/contexto compacto del álbum debajo del tracklist (sin bloques vacíos)."""
        cached, spotlight_text = self._get_home_spotlight_state() if state is None else state
        if not cached and not spotlight_text:
            return []

        trivia_raw = (cached.get("trivia") or cached.get("text")) if cached else ""
        if not trivia_raw:
            trivia_raw = spotlight_text
        trivia = (
            " ".join(str(x).strip() for x in trivia_raw if x is not None and str(x).strip())
            if isinstance(trivia_raw, list)
            else str(trivia_raw or "").strip()
        )
        if not trivia:
            return []

        target_width = self._spotlight_panel_width() if width is None else width
        text_style = palette.text if cached else palette.dim
        header = wrap_styled_text(
            ("  📌 ", f"bold {palette.lav}"),
            [("ALBUM SPOTLIGHT", f"bold {palette.lav}")],
            target_width,
            indent="     ",
        )
        body = wrap_styled_text(
            ("  ", text_style),
            [(trivia, text_style)],
            target_width,
            indent="  ",
        )
        return [
            Option(header, disabled=True),
            Option(body, disabled=True),
        ]

    def _home_spotlight_options(self) -> list[Option]:
        """Build the compact Album Spotlight options (header + context, without blank padding)."""
        state = self._get_home_spotlight_state()
        header = self._home_album_header_options(state=state)
        context = self._home_spotlight_context_options(state=state)
        if header and context:
            return [*header, Option(Text(""), disabled=True), *context]
        return [*header, *context]

    @staticmethod
    def _append_home_section(options: list[Option], section: list[Option]) -> None:
        if not section:
            return
        if options and str(options[-1].prompt).strip():
            options.append(Option(Text(""), disabled=True))
        options.extend(section)

    def _get_tracks_options(self) -> list[Option]:
        if self.view in ALBUM_VIEW_LABELS or self.view == "albums-focus":
            return self._get_album_options()
        if self.view == "history":
            return histfeat.build_history_options(
                getattr(self, "_history_grouped", []),
                self._spotlight_panel_width(),
            )
        if self.view == "home":
            width = self._spotlight_panel_width()
            self._last_home_width = width
            spotlight_state = self._get_home_spotlight_state()
            options: list[Option] = self._home_album_header_options(state=spotlight_state, width=width)
            self._append_home_section(options, [self._song_row(s, width=width) for s in self._songs])
            self._append_home_section(
                options,
                self._home_spotlight_context_options(state=spotlight_state, width=width),
            )
            self._append_home_section(
                options,
                build_daily_selection_options(getattr(self, "_daily_selection", []), width),
            )
            self._append_home_section(
                options,
                relfeat.build_home_new_releases_options(
                    getattr(self, "_new_releases", []),
                    width,
                    loading=bool(getattr(self, "_new_releases_loading", False)),
                ),
            )
            return options
        options = []
        if self.view.startswith("artist:"):
            options.extend(build_artist_header_options(
                getattr(self, "_current_artist_name", ""),
                getattr(self, "_current_artist_bio", ""),
                getattr(self, "_current_artist_discography", {}),
                getattr(self, "_current_artist_similar", []),
                self._spotlight_panel_width(),
            ))
        width = self._spotlight_panel_width()
        for s in self._songs:
            options.append(self._song_row(s, width=width))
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
        if view_id == "history":
            await self._load_history_view()
            return
        if view_id == "home" and getattr(self, "is_running", False) and not getattr(self, "_new_releases_loaded", False) and not getattr(self, "_new_releases_loading", False):
            self._load_new_releases_async()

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
                self._current_spotlight_text = str(spot_cached.get("trivia") or "") if spot_cached else ""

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
        self._current_artist_bio = ""
        self._current_artist_similar = []
        self._current_artist_discography = {}
        cache_key = f"artist-songs-{artist.id}"
        cached = self.dirs.read_cache(cache_key)
        if cached:
            self._current_artist_songs = [Song.from_dict(s) for s in cached.get("songs", [])]
            self._current_artist_albums = [Album.from_dict(a) for a in cached.get("albums", [])]
            self._current_artist_bio = str(cached.get("bio") or "")
            self._current_artist_similar = list(cached.get("similar") or [])
            self._current_artist_discography = libfeat.categorize_artist_discography(
                self._current_artist_albums, artist.name, all_songs=self._current_artist_songs,
            )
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

        bio = ""
        similar: list[dict[str, Any]] = []
        if hasattr(self.client, "get_artist_info2"):
            try:
                info = await self.client.get_artist_info2(artist.id)
                bio = str(info.get("biography") or "")
                similar = list(info.get("similar_artists") or [])
            except Exception as exc:
                _LOG.debug("[artist] get_artist_info2 falló: %s", exc)
        if not bio:
            try:
                bio = await libfeat.fetch_wikipedia_es_bio(artist.name)
            except Exception as exc:
                _LOG.debug("[artist] wikipedia es falló: %s", exc)

        self._current_artist_albums = albums
        self._current_artist_songs = songs
        self._current_artist_bio = bio
        self._current_artist_similar = similar
        self._current_artist_discography = libfeat.categorize_artist_discography(
            albums, artist.name, all_songs=songs,
        )
        self.dirs.write_cache(cache_key, {
            "songs": [s.to_dict() for s in songs],
            "albums": [a.to_dict() for a in albums],
            "bio": bio,
            "similar": similar,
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
            if view_id == "albums-all" and hasattr(self.client, "get_all_albums"):
                albums = await self.client.get_all_albums(list_type, page=500)
            else:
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
    def _current_playing_song(self) -> Song | None:
        queue = getattr(self, "queue", None)
        if queue is not None:
            return getattr(queue, "current", None)
        player = getattr(self, "player", None)
        player_current = getattr(player, "current", None) if player is not None else None
        if player_current is not None:
            return player_current
        return getattr(self, "_now_song", None)

    @staticmethod
    def _is_current_song(song: Song, current: Song | None) -> bool:
        if current is None:
            return False
        if song.id and current.id:
            return song.id == current.id
        return (
            song.title == current.title
            and song.artist == current.artist
            and song.album == current.album
        )

    def _song_row(self, s: Song, width: int | None = None) -> Option:
        current = self._current_playing_song()
        is_current = self._is_current_song(s, current)
        is_selected = s.id in getattr(self, "_selection", set())
        cols = getattr(self, "_pcfg", {}).get("columns", playerconfig.DEFAULT_COLUMNS)
        max_width = self._spotlight_panel_width() if width is None else width
        row = Text(no_wrap=True, overflow="ellipsis")

        # selection marker or play marker
        prefix_parts: list[tuple[str, str]] = []
        if is_selected:
            prefix_parts.append((" ● ", palette.peach))
        elif is_current:
            prefix_parts.append((" ▶ ", f"bold {palette.green}"))
        else:
            prefix_parts.append((" · ", palette.vfaint))

        if cols.get("track_number") and s.track:
            prefix_parts.append((f"{s.track:>2d} ", f"bold {palette.green}" if is_current else palette.vfaint))

        badge_parts: list[tuple[str, str]] = []
        if s.starred:
            badge_parts.append((f" {icons.STAR}", palette.yellow))
        if s.rating and cols.get("rating"):
            badge_parts.append((f" {'★' * s.rating}", palette.yellow))

        duration_part = (
            (f" · {anim.fmt_time(s.duration)}", palette.sub if is_current else palette.vfaint)
            if cols.get("duration", True)
            else None
        )

        prefix_cells = sum(cell_len(t) for t, _ in prefix_parts)
        badge_cells = sum(cell_len(t) for t, _ in badge_parts)
        duration_cells = cell_len(duration_part[0]) if duration_part else 0
        avail_body = max(1, max_width - prefix_cells - duration_cells)
        for seg_text, seg_style in prefix_parts:
            row.append(seg_text, style=seg_style)

        title_text = " ".join(str(s.title or "").split())
        artist_text = " ".join(str(s.artist or "").split())
        album_text = " ".join(str(s.album or "").split())
        genre_text = " ".join(str(s.genre or "").split())
        title_style = f"bold {palette.peach}" if is_current else palette.text
        title_cells = cell_len(title_text)

        if title_cells + badge_cells > avail_body:
            if badge_cells < avail_body:
                row.append(truncate_cells(title_text, avail_body - badge_cells), style=title_style)
                for seg_text, seg_style in badge_parts:
                    row.append(seg_text, style=seg_style)
            else:
                row.append(truncate_cells(title_text, avail_body), style=title_style)
        else:
            row.append(title_text, style=title_style)
            for seg_text, seg_style in badge_parts:
                row.append(seg_text, style=seg_style)
            rem = avail_body - title_cells - badge_cells

            if cols.get("artist", True) and artist_text and rem > 0:
                art_style = f"bold {palette.text}" if is_current else palette.dim
                art_full = f"  {artist_text}"
                art_cells = cell_len(art_full)
                if art_cells <= rem:
                    row.append(art_full, style=art_style)
                    rem -= art_cells
                elif rem >= 5:
                    row.append(f"  {truncate_cells(artist_text, rem - 2)}", style=art_style)
                    rem = 0

            extra_cols: list[tuple[str, str, bool]] = []
            if cols.get("album") and album_text:
                extra_cols.append((album_text, palette.sub if is_current else palette.faint, True))
            if cols.get("year") and s.year:
                extra_cols.append((str(s.year), palette.vfaint, False))
            if cols.get("genre") and genre_text:
                extra_cols.append((genre_text, palette.vfaint, False))
            if cols.get("bit_rate") and s.bit_rate:
                extra_cols.append((f"{s.bit_rate}k", palette.vfaint, False))
            if cols.get("play_count") and s.play_count:
                extra_cols.append((f"{s.play_count}×", palette.vfaint, False))

            for val_text, val_style, can_truncate in extra_cols:
                if rem <= 0:
                    break
                seg = f" · {val_text}"
                seg_cells = cell_len(seg)
                if seg_cells <= rem:
                    row.append(seg, style=val_style)
                    rem -= seg_cells
                elif can_truncate and rem >= 6:
                    row.append(f" · {truncate_cells(val_text, rem - 3)}", style=val_style)
                    rem = 0

        if duration_part is not None:
            row.append(duration_part[0], style=duration_part[1])

        return Option(row, id=s.id)

    def _tracks_subtitle_count(self, options: list[Option]) -> int:
        if getattr(self, "view", None) == "home":
            return len(getattr(self, "_songs", []))
        return len(options)

    def _fill(self, selector: str, options: list[Option], subtitle_of: str | None = None) -> None:
        ol = self.query_one(selector, NavList)
        had_focus = ol.has_focus
        highlighted = ol.highlighted
        ol.clear_options()
        ol.add_options(options)
        if options:
            keep = highlighted if highlighted is not None and highlighted < len(options) else 0
            if options[keep].disabled:
                first_enabled = next((i for i, opt in enumerate(options) if not opt.disabled), None)
                keep = first_enabled if first_enabled is not None else keep
            ol.highlighted = keep
        if subtitle_of:
            panel = self.query_one(subtitle_of)
            count = (
                self._tracks_subtitle_count(options)
                if subtitle_of == "#tracks-panel"
                else len(options)
            )
            panel.border_subtitle = str(count) if count else None
        if had_focus:
            ol.focus()

    # ── tracks pane ───────────────────────────────────────────────────
    @on(OptionList.OptionHighlighted, "#tracks-list")
    def _track_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self.player is not None and self.player.active:
            return  # while playing, the cover belongs to the current song
        # Only change cover art on highlight if the tracks list actually has focus
        if not event.option_list.has_focus:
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
        if oid and oid.startswith("hist:"):
            row_map = getattr(self, "_history_row_map", {}) or {}
            target = row_map.get(oid)
            if target is not None and target[0]:
                self._resume_album_from_history(target[0], target[1])
            return
        if oid and oid.startswith("newrel:"):
            self.action_show_new_releases()
            return
        if oid and oid.startswith("sim:"):
            parts = oid.split(":", 2)
            if len(parts) == 3 and parts[2]:
                sid = parts[1].strip()
                sname = parts[2]
                if not sid or sid == "-1":
                    self.notify(f"El artista similar “{sname}” no está en tu biblioteca", timeout=3)
                    return
                self._load_artist_songs(Artist(id=sid, name=sname))
            return
        if oid and oid.startswith("alb:"):
            aid = oid.split(":", 1)[1]
            pool = [
                *getattr(self, "_albums", []),
                *getattr(self, "_daily_albums", []),
                *getattr(self, "_current_artist_albums", []),
            ]
            album = next((a for a in pool if a.id == aid), None)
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
            self._refresh_song_markers()
            if self.mpris is not None:
                self.mpris.set_stopped()
            return

        # Close and pro-actively reload lyrics if currently viewing them
        from theiaplayer.screens import LyricsModal
        if isinstance(self.screen, LyricsModal):
            self.pop_screen()
            self.action_show_lyrics()
        
        if getattr(song, "stream_url", None):
            self.player.play(song.stream_url, start=0.0)
        else:
            self.player.play(self.client.stream_url(song.id), start=resume_at)

        # Track playback start timestamp for rapid failure detection
        self._last_play_time = time.time()

        # Re-assert target audio device from state so stream stays locked to user's selected device
        saved_device = self.dirs.load_state().get("audio_device")
        if saved_device and self.player is not None:
            self.player.set_audio_device(saved_device)
            
        now.set_song(song)
        now.set_progress(resume_at, song.duration)
        self._scrobbled = False
        self._scrobble(song.id, False)
        self._record_listening_history(song)
        if song.cover_art:
            self._load_art(song.cover_art, f"song-{song.id}")
        if song.album_id and song.album_id != getattr(self, "_current_spotlight_album_id", None):
            if self.view == "home":
                self._current_spotlight_album_id = song.album_id
                spot_cached = self._read_spotlight(song.album_id)
                self._current_spotlight_text = str(spot_cached.get("trivia") or "") if spot_cached else ""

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
        self._prefetch_upcoming_spotlights()
        self._send_notification(song)
        self._check_autoplay()

    def _refresh_song_markers(self) -> None:
        """Re-render the tracks pane so the ▶ marker follows the player."""
        self._fill("#tracks-list", self._get_tracks_options(), "#tracks-panel")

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



    # ── sleep timer ───────────────────────────────────────────────────

    # ── visualizer style ──────────────────────────────────────────────

    # ── listening stats ───────────────────────────────────────────────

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

        song = self.queue.advance(natural=not failed and not is_rapid_end)
        if song is not None:
            self._play_current()
        else:
            self.player.stop()
            now = self.query_one("#now", NowPlaying)
            now.set_playing(False)
            now.set_progress(0.0, 0.0)
            self._render_queue()
            self._refresh_song_markers()
            if self.mpris is not None:
                self.mpris.set_stopped()

    # ── queue ─────────────────────────────────────────────────────────
    def _render_queue(self) -> None:
        panel = self.query_one("#queue-panel")
        ol = self.query_one("#queue-list", ClickList)
        had_focus = ol.has_focus
        num_w = max(2, len(str(len(self.queue.songs))))
        options = []
        for i, song in enumerate(self.queue.songs):
            row = Text(no_wrap=True, overflow="ellipsis")
            if i < self.queue.index:
                # already played: dim it way down, scroll up to revisit
                row.append(f"{i + 1:>{num_w}d} ", style=palette.dim)
                row.append(song.title, style=palette.dim)
                row.append(f"  {song.artist}", style=palette.dim)
            elif i == self.queue.index:
                glyph = PLAY_GLYPH if (self.player and self.player.active and not self.player.paused) else PAUSE_GLYPH
                row.append(f"{glyph} ", style=f"bold {palette.green}")
                row.append(song.title, style=f"bold {palette.peach}")
                row.append(f"  {song.artist}", style=f"bold {palette.text}")
            else:
                row.append(f"{i + 1:>{num_w}d} ", style=f"bold {palette.text}")
                row.append(song.title, style=f"bold {palette.peach}")
                row.append(f"  {song.artist}", style=palette.text)
            options.append(Option(row, id=f"q{i}"))
        self._fill("#queue-list", options)
        if options and 0 <= self.queue.index < len(options):
            track_changed = self.queue.index != self._queue_scrolled_to
            if not had_focus or track_changed:
                ol.highlighted = self.queue.index
                self._queue_scrolled_to = self.queue.index
                index = self.queue.index
                self.call_after_refresh(
                    lambda: ol.scroll_to(y=index, animate=False)
                )
        upcoming = self.queue.songs[self.queue.index + 1 :] if self.queue.index >= 0 else self.queue.songs
        remaining = sum(s.duration for s in upcoming)
        panel.border_subtitle = (
            f"{len(upcoming)} up next · {anim.fmt_time(remaining)}" if self.queue.songs else None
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
        if focused is None:
            return
        if focused.id == "tracks-list" and self.view.startswith("pl:"):
            pid = self.view.split(":", 1)[1]
            ol_t = self.query_one("#tracks-list", NavList)
            if self._selection:
                target_ids = [s.id for s in self._songs if s.id in self._selection]
            elif ol_t.highlighted is not None and 0 <= ol_t.highlighted < len(self._songs):
                target_ids = [self._songs[ol_t.highlighted].id]
            else:
                return
            if not target_ids and ol_t.highlighted is not None and 0 <= ol_t.highlighted < len(self._songs):
                target_ids = [self._songs[ol_t.highlighted].id]
            if target_ids:
                self._playlist_remove_tracks(pid, target_ids)
            return
        if focused.id == "sidebar-list":
            ol_s = self.query_one("#sidebar-list", ClickList)
            if ol_s.highlighted is None:
                return
            opt = ol_s.get_option_at_index(ol_s.highlighted)
            oid = opt.id if opt else None
            if not oid:
                return
            real_id = oid.split(":", 1)[1] if oid.startswith("pin:") else oid
            if not real_id.startswith("pl:"):
                return
            pid = real_id.split(":", 1)[1]
            pl = next((p for p in self._playlists if p.id == pid), None)
            label = pl.name if pl else pid
            self.push_screen(
                InputModal(f"delete “{label}”? type yes", placeholder="yes"),
                lambda ans: self._playlist_delete(pid) if (ans or "").strip().lower() in ("yes", "si", "sí") else None,
            )
            return
        if focused.id != "queue-list":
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
        self._refresh_song_markers()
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
                if ol.highlighted is not None:
                    if hasattr(ol, "get_option_at_index"):
                        try:
                            opt = ol.get_option_at_index(ol.highlighted)
                        except (IndexError, OptionDoesNotExist):
                            return None
                        oid = getattr(opt, "id", None)
                        if not isinstance(oid, str) or not oid:
                            return None
                        return next((s for s in self._songs if s.id == oid), None)
                    if 0 <= ol.highlighted < len(self._songs):
                        return self._songs[ol.highlighted]
            elif focused is not None and focused.id == "queue-list":
                ol = self.query_one("#queue-list", NavList)
                if ol.highlighted is not None and 0 <= ol.highlighted < len(self.queue.songs):
                    return self.queue.songs[ol.highlighted]
        except Exception:
            pass
        return None

    def action_playlist_add(self) -> None:
        focused = self.focused
        songs: list[Song] = []
        if self._selection and focused is not None and focused.id == "tracks-list":
            songs = [s for s in self._songs if s.id in self._selection]
        if not songs:
            one = self._highlighted_song()
            songs = [one] if one is not None else []
        if not songs:
            self.notify("highlight a track first (tracks or queue panel)", timeout=3)
            return

        label = f"{len(songs)} tracks" if len(songs) > 1 else f"“{songs[0].title}”"

        def picked(choice: dict | None) -> None:
            if not choice:
                return
            if choice["action"] == "new":
                self.push_screen(
                    InputModal("new playlist", placeholder="name"),
                    lambda name: self._playlist_create(name, songs) if name else None,
                )
            elif choice["action"] == "add":
                playlist_ids = choice["playlist_ids"]
                if not playlist_ids:
                    return
                self._playlist_append_many(list(playlist_ids), songs)

        self.push_screen(PlaylistPickerModal(f"add {label} to…", self._playlists), picked)

    def _playlist_created_name(self, name: str | None) -> None:
        if name:
            self._playlist_create(name, [])

    @work(group="playlist_mut")
    async def _playlist_create(self, name: str, songs: list[Song] | Song | None) -> None:
        batch = [songs] if isinstance(songs, Song) else list(songs or [])
        if getattr(self, "_playlist_busy", False):
            self.notify("playlist update in progress", timeout=2)
            return
        self._playlist_busy = True
        self._mutations += 1
        try:
            await self.client.create_playlist(name, [s.id for s in batch])
        except Exception as e:
            self.notify(f"couldn't create playlist: {e}", severity="error", timeout=5)
            return
        finally:
            self._mutations -= 1
            self._playlist_busy = False
        if batch and self._selection:
            self._selection.difference_update({s.id for s in batch})
            self._render_tracks()
        suffix = f" with {len(batch)} tracks" if len(batch) > 1 else (f" with {batch[0].title}" if batch else "")
        self.notify(f"created “{name}”{suffix}", timeout=3)
        self._load_playlists()

    @work(group="playlist_mut")
    async def _playlist_append_many(self, playlist_ids: list[str], songs: list[Song] | Song) -> None:
        batch = [songs] if isinstance(songs, Song) else list(songs)
        if not batch or not playlist_ids:
            return
        if getattr(self, "_playlist_busy", False):
            self.notify("playlist update in progress", timeout=2)
            return
        self._playlist_busy = True
        self._mutations += 1
        succeeded: list[str] = []
        failed: list[str] = []
        try:
            for pid in playlist_ids:
                try:
                    await self.client.add_to_playlist(pid, [s.id for s in batch])
                    succeeded.append(pid)
                    self._unlink_playlist_cache(pid)
                except Exception as e:
                    failed.append(pid)
                    pl = next((p for p in self._playlists if p.id == pid), None)
                    self.notify(f"couldn't add to “{pl.name if pl else pid}”: {e}", severity="error", timeout=5)
        finally:
            self._mutations -= 1
            self._playlist_busy = False
        if not succeeded:
            return
        if not failed and self._selection:
            self._selection.difference_update({s.id for s in batch})
            self._render_tracks()
        what = f"{len(batch)} tracks " if len(batch) > 1 else ""
        if len(succeeded) == 1:
            pl = next((p for p in self._playlists if p.id == succeeded[0]), None)
            self.notify(f"added {what}to “{pl.name if pl else 'playlist'}”", timeout=3)
        else:
            self.notify(f"added {what}to {len(succeeded)} playlists", timeout=3)
        self._load_playlists()

    def _unlink_playlist_cache(self, playlist_id: str) -> None:
        if not playlist_id or "/" in playlist_id or "\\" in playlist_id or ".." in playlist_id or "\x00" in playlist_id:
            return
        try:
            cache_root = self.dirs.cache_dir.resolve()
            target = (cache_root / f"playlist-songs-{playlist_id}.json").resolve()
            if target.parent != cache_root:
                return
            target.unlink()
        except OSError:
            pass

    @work(group="playlist_mut")
    async def _playlist_remove_tracks(self, playlist_id: str, song_ids: list[str]) -> None:
        from collections import Counter
        counts = Counter(song_ids)
        if not counts:
            return
        if getattr(self, "_playlist_busy", False):
            self.notify("playlist update in progress", timeout=2)
            return
        self._playlist_busy = True
        self._mutations += 1
        ordered: list[int] = []
        try:
            server_songs = await self.client.get_playlist_songs(playlist_id)
            matched: list[int] = []
            for i, s in enumerate(server_songs):
                if counts.get(s.id, 0) > 0:
                    matched.append(i)
                    counts[s.id] -= 1
            ordered = sorted(matched, reverse=True)
            if ordered:
                await self.client.remove_from_playlist(playlist_id, ordered)
        except Exception as e:
            self.notify(f"couldn't remove from playlist: {e}", severity="error", timeout=5)
            return
        finally:
            self._mutations -= 1
            self._playlist_busy = False
        self._selection.difference_update(song_ids)
        self._unlink_playlist_cache(playlist_id)
        if ordered:
            self.notify(f"removed {len(ordered)} track(s) from playlist", timeout=3)
        self._load_playlists()
        if self.view == f"pl:{playlist_id}":
            self._load_view(self.view)

    @work(group="playlist_mut")
    async def _playlist_delete(self, playlist_id: str) -> None:
        if getattr(self, "_playlist_busy", False):
            self.notify("playlist update in progress", timeout=2)
            return
        self._playlist_busy = True
        self._mutations += 1
        try:
            await self.client.delete_playlist(playlist_id)
        except Exception as e:
            self.notify(f"couldn't delete playlist: {e}", severity="error", timeout=5)
            return
        finally:
            self._mutations -= 1
            self._playlist_busy = False
        self._unlink_playlist_cache(playlist_id)
        pin_key = f"pl:{playlist_id}"
        state = self.dirs.load_state()
        pins = state.get("pins") if isinstance(state, dict) else None
        if isinstance(pins, list) and any(isinstance(p, dict) and p.get("id") == pin_key for p in pins):
            self.dirs.save_state({"pins": [p for p in pins if not (isinstance(p, dict) and p.get("id") == pin_key)]})
        self.notify("playlist deleted", timeout=3)
        self._load_playlists()
        if self.view == pin_key:
            self._load_view("all-songs")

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
        # Actualizar en caliente MPRIS solo si la carátula corresponde a la canción sonando
        if (
            self.mpris is not None
            and self.queue.current is not None
            and self.queue.current.cover_art == cover_id
        ):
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
        if getattr(self, "view", None) == "home":
            if getattr(self, "is_running", False):
                self.call_after_refresh(self._maybe_refresh_home_for_width)
            else:
                self._maybe_refresh_home_for_width()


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






def watchdog_thread() -> None:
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
