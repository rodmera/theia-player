<div align="center">

# ♪ TheIA Player

**A fast, animated terminal player for [Navidrome](https://www.navidrome.org/).**

*This is a custom, optimized fork of [NaviTui](https://github.com/Gheat1/NaviTui) for the TheIA ecosystem.*

Cover art rendered right in your terminal, playback through mpv, five themes
via [ricekit](https://github.com/Gheat1/ricekit) — and everything moves.

<img src="assets/shot-main.png" alt="TheIA Player" width="100%">

</div>

---

## what it does

- **songs first** — no album grids to dig through: one sidebar with all
  tracks / recently added / recently played / most played / starred /
  **shuffle everything**, your playlists right under it, and one big track
  list. Albums and artists still exist — inside search (`/`), where they
  belong
- **playlists you can actually edit** — create one from the sidebar, add
  any track with `p`
- **search that queues with category tabs** — global search (`/`) debounced with category tabs (`todas`, `canciones`, `álbumes`, `artistas`), `enter` plays immediately, `a` queues (songs or full albums), `A` slots right after the current song, `←`/`→` cycles categories
- **album browsing** — explore library by albums directly from sidebar (`todos`, `recientes`, `más escuchados`, `aleatorio`, `favoritos`), queue entire albums with `a`/`A`
- **real cover art** — kitty graphics protocol or sixel where available,
  truecolor half-cells everywhere else (`NAVITUI_ART=auto|tgp|sixel|halfcell|unicode|off`);
  preserves correct aspect ratio and auto-centers even when resizing the side panel
- **a queue that behaves** — shows what's *up next* (played tracks dim out
  above; scroll up for history), add (`a`), play-next (`A`), remove, clear,
  shuffle that keeps the current track, repeat off/all/one; hover any row
  in the queue or sidebar to see full song/playlist details (title, genre,
  duration, song count) in a floating popover — column layout stays narrow;
  the queue — including your position *inside the current song* — survives a restart
- **profile switcher** — `ctrl+g` to hop between Navidrome servers (e.g.
  home / work / LAN) in-place, with the queue flushed to avoid cross-track
  bugs
- **audio device switcher** — `ctrl+d` to live-pick the active output
  (laptop speakers, BT DAC, headphones) from `mpv`'s live
  `audio_device_list`; the choice persists across restarts. The saved
  device is re-asserted on every track so the stream stays locked to it;
  if a saved output goes bad (e.g. a BT sink that froze mid-session and
  makes tracks race ahead with no sound), the player auto-detects 3
  tracks ending within 1.5s of start and falls back to the default
  device (`auto`) with an on-screen warning — no manual intervention
  needed
- **bit-perfect mode** — `audio_exclusive = true` in `player.toml` opens
  the ALSA hardware path directly, bypassing PipeWire/Pulse mixers for
  fidelity-audophile output
- **Go-subtui config migration** — drop a `theia-subtui` TOML into
  `~/.config/theia-player/` and the nested keybind subtables are
  normalized to the flat Python schema automatically
- **alive by default** — the wordmark shimmers, the visualizer pulses with
  playback, the progress bar has 1/8-cell resolution and breathes, long
  titles marquee, panels fade in; all driven by one 8fps heartbeat that
  repaints a handful of cells
- **cache-first** — every pane renders instantly from disk, then refreshes
  silently in the background (auto-refresh every 3 minutes)
- **scrobbles & stars** — now-playing + submission scrobbles at 50%, star and
  unstar songs/albums/artists with `f`
- **full mouse support** — click anything, drag the panel dividers, click the
  progress bar to seek, click the volume gauge, click shuffle/repeat
- **five themes**, live-previewed (`t` cycles, `T` picks) — including `clear`
  (your terminal's transparency shows through) and `system` (your terminal's
  own ANSI palette)
- **10-band equalizer (EQ) & Auto-EQ** — parametric software equalizer with real-time audio filters (`ctrl+e` / `y` to adjust bands and toggle presets; includes `AUTO` mode that seamlessly adapts the EQ curve to the track's genre)
- **sleep timer** — sleep timer dialog (`Z` / `ctrl+t`) with presets (15m-90m, end of track, end of album) and smooth volume fade-out in the last 30 seconds
- **internet radio** — tune in to live Navidrome internet radio stations from the sidebar with streaming playback
- **spectrum visualizer styles** — switch the footer visualizer animation (`V`) between `bars`, `led`, `braille`, `wave`, and `peak` with falling caps
- **listening stats & insights** — interactive stats modal (`I`) displaying top artists, favorite albums, scrobbles and audio hardware details
- **remote CLI control** — command `theia-player <play|pause|play-pause|next|prev|status|vol +5/-5>` controls any active instance via local Unix domain socket IPC

<div align="center">
<img src="assets/shot-search.png" alt="search" width="49%">
<img src="assets/shot-void.png" alt="void theme" width="49%">
</div>

## install

You need **libmpv** for playback (everything else ships with the package):

```sh
# arch
sudo pacman -S mpv
# debian/ubuntu
sudo apt install libmpv2
# macos
brew install mpv
# windows: put libmpv-2.dll on PATH — https://mpv.io/installation/
```

### 🚀 El camino más rápido (Recomendado con uv)

Si tienes `uv` instalado, puedes instalarlo de forma limpia, aislada e instantánea en tu PATH con un solo comando:

```sh
# macOS (con soporte para teclas físicas de Apple y Centro de Control integrado)
uv tool install --with "pyobjc-framework-MediaPlayer" git+https://github.com/rodmera/theia-player

# Linux / General
uv tool install git+https://github.com/rodmera/theia-player
```

*(O de forma efímera para probarlo en caliente sin instalar nada: `uvx --with "pyobjc-framework-MediaPlayer" --from "git+https://github.com/rodmera/theia-player" theia-player`)*

### Compilación Standalone (Opcional)

Si deseas empaquetar el reproductor en un **único archivo binario ejecutable de Unix autocontenido** (como `fzf` o `ripgrep`), de modo que puedas compartirlo y correrlo en cualquier máquina destino sin depender de que tenga instalado Python o dependencias, ejecuta:

```sh
.venv/bin/pip install pyinstaller
.venv/bin/pyinstaller --onefile --name theia-player --clean --collect-data textual --collect-submodules theiaplayer --collect-submodules ricekit theiaplayer/__main__.py
```
*Generará el ejecutable binario en `dist/theia-player` listo para distribuir.*

## keys

`?` shows everything, `ctrl+p` opens the command palette (including `o`, `C`, `K`, `F`, `I`, `Y`, `M`), and the responsive 1-to-2-row footer keeps all primary shortcuts visible without clipping. The ones you'll use constantly:

| | |
| --- | --- |
| `space` | play / pause |
| `enter` / double-click | play (track, view, playlist) |
| `n` / `b` | next / previous |
| `←` `→` | seek (`shift` for 30s) |
| `a` / `A` | queue / play next (works in search too) |
| `p` | add track to playlists (multi-select) |
| `i` | pin view / highlighted item to favorites (Pins) |
| `C` | Reseña completa del álbum (booklet_notes, autor, productor, músicos; `1`-`9` salta a colaboradores en biblioteca) |
| `I` | Estadísticas de escucha (top artistas, álbumes, géneros, reproducciones, favoritos, sin escuchar) |
| `Y` | Signal Path (formato, sample rate/bit depth, ReplayGain aplicado, EQ, gapless, dispositivo) |
| `F` | Focus: filtros combinables por década, género, reproducciones, favoritos, sin escuchar y etiqueta propia (`c` pide confirmación `s/n` antes de limpiar) |
| `K` | Explorar por productor, compositor o músico desde el caché de Spotlight |
| `o` | Radio desde el tema, álbum o artista actual (solo biblioteca, con diversidad de artistas) |
| `M` | Etiquetas propias por álbum (JSON local en `~/.local/share/theia-player/album_tags.json`, nunca modifica los FLAC) |
| `D` | Ecualizador paramétrico por audífono (AutoEq: AKG K371 y Soundcore P40i vía `lavfi` de mpv con preamp negativo; apagado por defecto, estado en `~/.local/share/theia-player/eq_state.json`) |
| `U` | Novedades de tus artistas vía MusicBrainz (álbumes de estudio y EPs de los últimos ~2 años que no estén en Navidrome; caché local con TTL; en Home se muestran las primeras 5 en 1 línea bajo las canciones del álbum) |
| `H` | Historial por día (línea de tiempo local + Navidrome reciente con opción de retomar un álbum en la pista exacta; también en el sidebar) |
| `ctrl+d` | Cambiar dispositivo de salida de audio (DAC, BT, parlantes) |
| `backspace` / `escape` / `alt+left` | Volver a la vista anterior (historial de navegación) |
| `alt+a` / `alt+s` / `alt+o` | En vista de artista: filtrar álbumes / singles & EPs / todos los lanzamientos |
| `s` / `r` | shuffle / repeat |
| `f` | star / unstar |
| `N` | toggle notifications (silent mode, muestra `[Silent]` en UI) |
| `P` | modo privado (desactiva scrobbling temporal) |
| `e` / `E` | Ir al álbum / artista del tema resaltado |
| `v` | Alternar selección múltiple (`a`/`A`/`f` aplican a todos) |
| `S` | Crear enlace para compartir (copia al portapapeles) |
| `/` | search |
| `h` `l` `j` `k` `g` `G` | move around, vim-style |
| `t` / `T` | themes |
| `L` | letra sincronizada (LRC) de la canción actual |
| `R` | refrescar biblioteca desde el servidor |
| `ctrl+p` | Paleta de comandos (incluye radio, reseña, créditos, Focus, stats, Signal Path, etiquetas, EQ, novedades e historial) |
| `?` / `q` | ayuda / salir |

## control remoto CLI e integración multimedia (Wayland / Hyprland / Omarchy)

`theia-player` incluye un servidor IPC asíncrono sobre sockets de dominio Unix (`/tmp/theia-player-<uid>.sock`). Puedes controlar la instancia activa de forma remota sin enfocar la terminal:

```sh
theia-player play-pause    # alterna entre reproducción y pausa
theia-player pause         # pausa la reproducción
theia-player play          # reanuda la reproducción
theia-player next          # salta a la siguiente pista
theia-player prev          # vuelve a la pista anterior
theia-player stop          # detiene y vacía el reproductor
theia-player status        # imprime metadatos del track y estado en texto plano o JSON
theia-player vol +5        # sube el volumen 5% (o -5 para bajar)
```

### Vinculación de Teclas Físicas con Fallback Dinámico

En entornos como **Hyprland** u **Omarchy**, los navegadores basados en Chromium (Brave, Chrome) suelen secuestrar las teclas multimedia del sistema operativo mediante `HardwareMediaKeyHandling`. Para priorizar `theia-player` sin perder el control del navegador cuando el TUI esté cerrado:

1. **Evitar secuestro en Brave/Chromium:** Agregar a `~/.config/brave-flags.conf` y `~/.config/chromium-flags.conf`:
   ```
   --disable-features=HardwareMediaKeyHandling
   ```
2. **Configurar atajos en Hyprland (`~/.config/hypr/bindings.lua`):**
   ```lua
   -- Desvincular bindings por defecto
   hl.unbind("XF86AudioPlay")
   hl.unbind("XF86AudioPause")
   hl.unbind("XF86AudioNext")
   hl.unbind("XF86AudioPrev")

   -- Re-enlazar con operador de contingencia (||)
   o.bind("XF86AudioPlay", "theia-player: Play/Pause", "theia-player play-pause || omarchy-shell media playPause", { locked = true })
   o.bind("XF86AudioPause", "theia-player: Pause", "theia-player pause || omarchy-shell media pause", { locked = true })
   o.bind("XF86AudioNext", "theia-player: Siguiente", "theia-player next || omarchy-shell media next", { locked = true })
   o.bind("XF86AudioPrev", "theia-player: Anterior", "theia-player prev || omarchy-shell media previous", { locked = true })
   ```

*Resultado:* Si `theia-player` está abierto, responde instantáneamente en <5ms por su socket IPC. Si está cerrado, la llamada falla de inmediato y el operador `||` delega el evento al reproductor web de Brave o a cualquier otro cliente MPRIS del sistema.

## desarrollo y pruebas

El proyecto cuenta con dos suites de pruebas para garantizar el funcionamiento y robustez del reproductor:

### 1. Pruebas Unitarias (`pytest`) — 434 tests

Para validar la lógica pura del reproductor (cola de reproducción, caché de carátulas, conversión de formatos de color como CMYK, normalización de configuraciones Go-subtui, dataclasses de dominio, contrato de `BINDINGS`, driver de audio, guardas de MPRIS, animaciones, widgets, mock del cliente Subsonic con `httpx.MockTransport`, etc.):

```sh
.venv/bin/python3 -m pytest
```

### 2. Cobertura de Tests

```sh
.venv/bin/python3 -m pytest --cov=theiaplayer --cov-report=term-missing
```

| Módulo | Cobertura |
|---|---|
| `theiaplayer/anim.py` (animaciones, color math) | **100%** |
| `theiaplayer/playqueue.py` (cola de reproducción) | **100%** |
| `theiaplayer/models.py` (dataclasses) | **100%** |
| `theiaplayer/config.py` (carga + Go→Python migrator) | **95%** |
| `theiaplayer/terminal_probe.py` (detección Ghostty/Kitty) | **93%** |
| `theiaplayer/widgets.py` (UI) | **87%** |
| `theiaplayer/mpris.py` (D-Bus) | **70%** |
| `theiaplayer/api.py` (cliente Subsonic) | **69%** |
| `theiaplayer/player.py` (wrapper mpv) | 47% |
| `theiaplayer/screens.py` (modals) | 30% |
| `theiaplayer/art.py` (render carátulas) | 35% |
| `theiaplayer/app.py` (lifecycle principal) | 21% |
| **TOTAL** | **42%** |

> Los módulos con <70% son código de integración (UI events, wrappers mpv, render PIL) que requieren mocks complejos. La lógica pura y crítica para reproducir audio está al 100%.

### 3. Pruebas de Integración Visual / Headless (`screenshots.py`)
Para ejecutar una simulación interactiva completa de la TUI en caliente (levantando `mpv` y simulando pulsaciones de teclado) y exportar los assets visuales en SVG:
```sh
.venv/bin/python3 tools/screenshots.py
```

## the suite

- [**ricekit**](https://github.com/rodmera/theia-player/tree/main/ricekit) — El micro-paquete de diseño embebido e integrado localmente en este repositorio para simplificar la instalación y el desarrollo rápido.
- [**ltui**](https://github.com/Gheat1/ltui) — a fast, beautiful TUI for Linear

## license

[MIT](LICENSE) — Fork maintained by [@rodmera](https://github.com/rodmera) (rodrigo@theia.cl). Original design and core implementation by [@Gheat1](https://github.com/Gheat1).

## v2.6.0 — Optimización de RAM/CPU y estabilidad
- Reutilización de widget `TGPImage` + `cleanup()` explícito en `CoverArt` y tamaño de portada 512 px (`theiaplayer/art.py`, `api.py`).
- Caché LRU en `anim._rgb`/`_blend_rgb` y `_spotlight_memory_cache` (cap 32), cierre explícito de `genai.Client` y throttle en `_on_position` (`MPRIS` / `_check_autoplay`).
- Corrección de `sleep_timer` (`set_paused(True)`), `_eq_enabled` en `SignalPathModal` y `IpcServer.stop()` sin borrar sockets ajenos.
