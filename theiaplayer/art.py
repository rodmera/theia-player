"""Cover art — real images where the terminal can, graceful glyphs where it

can't.

`textual-image` picks the best protocol at runtime (kitty graphics → sixel →
truecolor half-cells → plain unicode). Override with NAVITUI_ART=
auto|tgp|sixel|halfcell|unicode|off. Everything is wrapped defensively: art
must never be the reason the player doesn't start (headless terminals,
multiplexers and ssh all get the fallback or the placeholder).
"""

from __future__ import annotations

import os
from pathlib import Path

from rich.text import Text
from textual.containers import Vertical
from textual.widgets import Static

from ricekit import palette
from ricekit.widgets import pop_in

def cmyk_to_rgb_safe(path: Path) -> bool:
    """Convert a CMYK image at ``path`` to RGB in place.

    ``textual-image`` fails to render PNGs converted from CMYK source JPEGs
    (raises ``OSError: cannot write mode CMYK as PNG`` in
    ``PixelData.to_base64()``). Subsonic occasionally serves CMYK cover art,
    so we normalize it on download and on cache-hit.

    Returns True if conversion actually ran, False if the image was already
    RGB, the path was unreadable, or PIL/the conversion raised. Never raises
    — callers should treat the function as fire-and-forget so a broken cover
    can't kill the player UI.
    """
    try:
        from PIL import Image
        with Image.open(path) as im:
            if im.mode == "CMYK":
                im.convert("RGB").save(path, im.format or "JPEG")
                return True
        return False
    except Exception:
        return False

def _image_class():
    # The blocking TTY probes of textual_image are already neutralized at
    # package import time by ``theiaplayer.terminal_probe`` (Ghostty/Kitty
    # detection + sixel/tgp query monkey-patches). We just honor the resolved
    # NAVITUI_ART env var here.
    kind = os.environ.get("NAVITUI_ART", "auto").lower()
    if kind == "off":
        return None
    try:
        from textual_image import widget as tiw

        return {
            "auto": tiw.Image,  # auto-detected best protocol
            "tgp": tiw.TGPImage,
            "sixel": tiw.SixelImage,
            "halfcell": tiw.HalfcellImage,
            "unicode": tiw.UnicodeImage,
        }.get(kind, tiw.Image)
    except Exception:
        return None

class CoverArt(Vertical):
    """The album-art panel. `show(path)` swaps the image with a fade;
    `placeholder()` draws a big dim note instead of an error."""

    DEFAULT_CSS = """
    CoverArt { align: center middle; }
    CoverArt > .cover-image {
        width: auto;
        height: auto;
        max-width: 100%;
        max-height: 100%;
    }
    CoverArt > #cover-placeholder {
        width: 100%; height: 100%;
        content-align: center middle;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._current: str | None = None
        self._current_path: Path | None = None
        self._cls = _image_class()

    def compose(self):
        yield Static(self._placeholder_text(), id="cover-placeholder")

    def _placeholder_text(self) -> Text:
        t = Text(justify="center")
        t.append("♪\n\n", style=f"bold {palette.vfaint}")
        t.append("no cover", style=palette.faint)
        return t

    def placeholder(self) -> None:
        self._current = None
        self._current_path = None
        self._swap(Static(self._placeholder_text(), id="cover-placeholder"))

    def show(self, path: Path, key: str) -> None:
        """`key` identifies the art so re-selecting the same album is free."""
        self._current_path = path
        if key == self._current:
            self.refresh_art()
            return
        self._current = key
        if self._cls is None:
            return  # art disabled/unavailable; keep the placeholder
        # Reutilizar el widget de imagen existente evita crear/retener objetos PIL huérfanos.
        existing = next((c for c in self.children if isinstance(c, self._cls)), None)
        if existing is not None and hasattr(existing, "image"):
            try:
                existing.image = str(path)
                pop_in(existing, duration=0.25)
                return
            except Exception:
                pass
        try:
            image = self._cls(str(path), classes="cover-image")
        except Exception:
            self.placeholder()
            return
        self._swap(image)

    def refresh_art(self, force: bool = False) -> None:
        """Re-render cover image to fix terminal graphics protocol tearing from overlays/modals."""
        if not self._current_path or self._cls is None:
            return
        if force:
            existing = next((c for c in self.children if isinstance(c, self._cls)), None)
            if existing is not None and hasattr(existing, "image"):
                try:
                    existing.image = str(self._current_path)
                    return
                except Exception:
                    pass
            try:
                image = self._cls(str(self._current_path), classes="cover-image")
                self._swap(image)
            except Exception:
                pass
        else:
            for child in self.children:
                try:
                    child.refresh(layout=True)
                except Exception:
                    pass

    @staticmethod
    def _cleanup_child(child) -> None:
        rend = getattr(child, "_renderable", None)
        if rend is not None:
            cleanup = getattr(rend, "cleanup", None)
            if callable(cleanup):
                try:
                    cleanup()
                except Exception:
                    pass
            img = getattr(rend, "_image", None)
            if img is not None and hasattr(img, "close"):
                try:
                    img.close()
                except Exception:
                    pass

    def _swap(self, widget) -> None:
        async def do() -> None:
            for child in list(self.children):
                self._cleanup_child(child)
            await self.remove_children()
            await self.mount(widget)
            pop_in(widget, duration=0.25)

        self.app.call_next(do)
