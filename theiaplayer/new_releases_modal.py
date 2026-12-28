"""Modal displaying newly discovered releases from MusicBrainz."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Static

from ricekit import palette
from ricekit.widgets import pop_in

from theiaplayer.new_releases import NewRelease
from theiaplayer.roon_modals_info import _SCROLL_BINDINGS, _ScrollableMixin
from theiaplayer.screens import settle_pop_in


class NewReleasesModal(_ScrollableMixin, ModalScreen[str | None]):
    """Displays new studio Albums and EPs from library artists."""

    _scroll_id = "#new-releases-scroll"
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("q", "cancel", show=False),
        Binding("r", "refresh", show=False),
        *_SCROLL_BINDINGS,
    ]
    DEFAULT_CSS = """
    NewReleasesModal { align: center middle; background: $kit-overlay; }
    #new-releases-box {
        width: 78; height: auto; max-height: 85%;
        background: $kit-modal-bg; border: round $kit-border-focus; padding: 1 2;
    }
    #new-releases-title, #new-releases-footer { text-align: center; background: $kit-modal-bg; }
    #new-releases-title { margin-bottom: 1; }
    #new-releases-scroll { height: auto; max-height: 24; }
    #new-releases-scroll Static { background: $kit-modal-bg; color: $text; }
    #new-releases-footer { margin-top: 1; }
    """

    def __init__(
        self,
        releases: Sequence[NewRelease] | None = None,
        *,
        loading: bool = False,
        progress_text: str = "",
        on_refresh: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._releases = list(releases or ())
        self._loading = loading
        self._progress_text = progress_text
        self._on_refresh = on_refresh

    def compose(self) -> ComposeResult:
        with Vertical(id="new-releases-box"):
            yield Static(
                Text("🆕 NOVEDADES DE TUS ARTISTAS", style=f"bold {palette.peach}"),
                id="new-releases-title",
            )
            with VerticalScroll(id="new-releases-scroll"):
                yield Static(self._build_content(), id="new-releases-content")
            yield Static(
                Text(
                    "r actualizar  ·  j/k/↑/↓/PgUp/PgDn scroll  ·  Esc / q cerrar",
                    style=palette.dim,
                ),
                id="new-releases-footer",
            )

    def on_mount(self) -> None:
        pop_in(self.query_one("#new-releases-box"))
        settle_pop_in(self, "#new-releases-box")
        self._scroll().focus()

    def _build_content(self) -> Text:
        text = Text()
        if self._loading:
            suffix = f" ({self._progress_text})" if self._progress_text else "..."
            text.append(f"Buscando novedades en MusicBrainz{suffix}\n", style=palette.dim)
            if not self._releases:
                return text
            text.append("\n")
        if not self._releases:
            text.append("No se encontraron nuevos lanzamientos en los últimos 2 años.\n", style=palette.dim)
            text.append("Presiona 'r' para volver a consultar MusicBrainz.\n", style=palette.faint)
            return text
        for idx, rel in enumerate(self._releases, 1):
            text.append(f"  {idx:>2}. ", style=palette.faint)
            text.append(rel.title, style=f"bold {palette.text}")
            text.append(f" — {rel.artist}", style=palette.sub)
            if rel.release_date:
                text.append(f"  ({rel.release_date})", style=palette.faint)
            if rel.release_type:
                text.append(f"  [{rel.release_type}]", style=palette.lav)
            text.append("\n")
        return text

    def action_refresh(self) -> None:
        if self._loading:
            return
        if callable(self._on_refresh):
            self.update_releases(self._releases, loading=True, progress_text="iniciando...")
            self._on_refresh()
            return
        self.dismiss("refresh")

    def action_cancel(self) -> None:
        self.dismiss(None)

    def update_releases(
        self,
        releases: Sequence[NewRelease] | None,
        *,
        loading: bool = False,
        progress_text: str = "",
    ) -> None:
        """Actualiza el contenido del modal en vivo cuando termina la carga asíncrona."""
        self._releases = list(releases or ())
        self._loading = loading
        self._progress_text = progress_text
        try:
            self.query_one("#new-releases-content", Static).update(self._build_content())
        except NoMatches:
            return
