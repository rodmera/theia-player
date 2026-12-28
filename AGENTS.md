# CLAUDE.md — theia-player

Fork de [theia-player](https://github.com/Gheat1/theia-player). TUI music player para Navidrome/Subsonic, escrito en Python con Textual + libmpv.

**Repo:** `github.com/rodmera/theia-player`
**Upstream:** `github.com/Gheat1/theia-player` (remote `upstream`) — hacer `git fetch upstream` para traer cambios futuros

## 🚨 CRITICAL: DEFINICIÓN DE HECHO (DoD) — CHECKLIST MANDATORIO
**Antes de dar por completada cualquier tarea y declarar "listo", el agente DEBE ejecutar obligatoriamente este checklist en orden:**

1. **Asegurar Calidad Local:** Ejecutar las pruebas unitarias (`.venv/bin/python3 -m pytest`), el smoke test real solo-lectura contra Navidrome + UI headless (`.venv/bin/python3 scripts/smoke_live.py --with-mb`, exigiendo `SMOKE_LIVE: OK`; sin `--with-mb` solo si MusicBrainz está offline reportándolo explícitamente) y el generador headless (`.venv/bin/python3 tools/screenshots.py`) para verificar que no haya regresiones. El pre-commit versionado (`.githooks/pre-commit`) corre la suite si el commit toca Python; se activa una vez por clon con `ln -sf ../../.githooks/pre-commit .git/hooks/pre-commit`.
2. **Incrementar Versión (SemVer):** Si hay cambios lógicos o correcciones, incrementar progresivamente la versión en:
   * `theiaplayer/__init__.py` (variable `__version__`)
   * `pyproject.toml` (directiva `version = "X.Y.Z"`)
3. **Actualizar Documentación:** Reflejar cualquier cambio de configuración, comportamiento o comandos nuevos en `README.md`.
4. **Hacer Commit y Empujar a GitHub (origin/main):** Confirmar todos los cambios con un commit convencional (sin emojis, autoría única de `Rodrigo Mera R. <rodrigo.mera@gmail.com>` y sin ninguna mención a IAs) y hacer `git push origin main`.
5. **Crear y Empujar Tag Git para CI/CD:** Crear la etiqueta (`git tag -a vX.Y.Z -m "Release vX.Y.Z: ... "`) y subirla al remoto (`git push origin vX.Y.Z`) para disparar el pipeline automático de compilación en GitHub Actions.
6. **Actualizar Bitácora:** Registrar de forma escueta la intervención en el archivo de coordinación general `~/.openclaw/workspace/memory/shared-log.md`.

## Requisitos del Sistema (OS Dependencies)

A diferencia de `theia-subtui` (que invoca al reproductor CLI estándar por subproceso), `theia-player` utiliza bindings de C en Python (`python-mpv`) que requieren obligatoriamente de la **biblioteca dinámica compartida** en memoria (`libmpv.so`). Asegúrate de instalar la biblioteca de C del sistema operativo para que la reproducción funcione de forma asíncrona:

*   **Ubuntu / Debian:** `sudo apt install libmpv2`
*   **Arch Linux:** `sudo pacman -S mpv` (provee la librería compartida nativamente)
*   **macOS (Homebrew):** `brew install mpv`
*   **Windows:** Descargar y colocar `libmpv-2.dll` dentro del PATH.

## Reglas de código

- **`python3` siempre**, nunca `python`
- **Leer antes de editar** — el código upstream es limpio; no romper patrones existentes
- **Sin features no pedidas** — bug fix = bug fix
- **Sin Co-Authored-By ni atribución a IA** en commits

## Arquitectura

```
theiaplayer/app.py         layout, workers, playback glue, keybindings
theiaplayer/api.py         cliente async Subsonic (httpx), token auth, cache de covers
theiaplayer/player.py      wrapper libmpv + NullPlayer fallback si mpv no está; choose_audio_driver()
theiaplayer/playqueue.py   lógica de cola/shuffle/repeat — sin UI, puro lógica
theiaplayer/config.py      carga player.toml; build_bindings(); filter_songs(); _normalize_keybinds (Go→Python)
theiaplayer/mpris.py       MPRIS2 D-Bus bidireccional (dbus-python); GLib loop en hilo daemon; _assert_threads_inited()
theiaplayer/discord_rpc.py Discord Rich Presence via pypresence; no-op si no está instalado
theiaplayer/anim.py        primitivas de animación: shimmer, smooth_bar, marquee, viz (clamp energy [0,1])
theiaplayer/widgets.py     ClickList, Logo, Visualizer, NowPlaying (transport animado), QueueList (con hover overlay), SongTooltip (Container overlay flotante — usa _hover_overlay para evitar colisión con Widget._tooltip)
theiaplayer/nowplaying_mac.py macOS NowPlaying y RemoteCommandCenter nativos (PyObjC)
theiaplayer/art.py         widget CoverArt, cmyk_to_rgb_safe() + detección de protocolo (kitty/sixel/halfcell)
theiaplayer/screens.py     onboarding, SearchModal, InputModal, LyricsModal, AudioDeviceSwitcherModal, PlaylistPickerModal
theiaplayer/roon_modals.py re-export de modales Roon (`roon_modals_info.py` + `roon_modals_browse.py`)
theiaplayer/roon_actions.py mixin de acciones Roon (`C`/`I`/`Y`/`F`/`K`/`o`/`M`) + helpers Home/Artista
theiaplayer/library_features.py etiquetas locales JSON, Focus, discografía, bio Wikipedia ES, stats y Signal Path
theiaplayer/credits_features.py índice de créditos desde caché Spotlight, colaboradores y selección diaria
theiaplayer/models.py      dataclasses Song/Album/Artist/Playlist con to_dict/from_dict
theiaplayer/terminal_probe.py detección Ghostty/Kitty + monkey-patch de query_terminal_support (sixel/tgp) — corre auto al import del paquete
tools/screenshots.py   generador SVG headless + FakeClient (sin red, sin datos reales)
tools/demo.py          posa el app real para capturas (main/playlist/search/void)
```

## Prioridades de diseño (del upstream, mantener)

1. **fast** — cache-first; la UI nunca bloquea en red
2. **alive** — un heartbeat a 8fps maneja TODA la animación; nunca agregar timer por widget
3. **pretty** — temas ricekit en render time; iconos nerd-font como `\uXXXX`, nunca glifos raw PUA

## Bordes afilados

| Gotcha | Regla |
|---|---|
| Callbacks de mpv | Llegan en el thread de mpv — nunca bloquear. Usar `loop.call_soon_threadsafe` (no `call_from_thread` — deadlock contra `terminate()`). Ver `_mpv_position`/`_mpv_track_end` en app.py |
| `_want_playing` flag | Player.py usa este flag para ignorar eventos `end-file` de tracks que se reemplazaron — no sacarlo |
| Temas ANSI (`system`) | `anim.blend`/`can_blend()` degrada a estilos planos cuando no hay RGB — nunca hardcodear colores de palette al importar |
| Textual action args | Son literales Python: `enqueue(True)`, nunca `enqueue(true)` |
| `ricekit` | Micro-paquete de diseño embebido y absorbido localmente en la raíz como `/ricekit/` para simplificar la arquitectura, acelerar el desarrollo y lograr un Monorepo-lite 100% autocontenido y reproducible sin dependencias Git de terceros en el TOML. |
| `_MprisService` en mpris.py | La clase hereda de `dbus.service.Object` — se define dentro de `_define_service()` para evitar `NameError` cuando `dbus-python` no está instalado |
| BINDINGS dinámicos | Aunque `TheIAPlayerApp.BINDINGS` se intente parchear en `__init__` antes de `super().__init__()`, el framework de Textual procesa y compila los atajos de teclado de forma rígida a nivel de clase (metaclasa) en tiempo de importación del módulo. Por ende, **cualquier atajo nuevo (como `ctrl+e`, `e`, `E`, `v`, `S`, `ctrl+up`, `ctrl+down`) debe ser declarado de forma estática y nativa obligatoriamente** en el listado `BINDINGS` de la clase `TheIAPlayerApp` en `theiaplayer/app.py` para ser operativo. **Este contrato está blindado por `tests/test_bindings_complete.py`** — agregar una entrada a `config.DEFAULT_KEYBINDS` sin su correspondiente `Binding(...)` en `BINDINGS` falla en CI. |
| `_pcfg` en `__init__` | Config cargada antes de `super().__init__()` y guardada como `self._pcfg`. No recargar en `on_mount` |
| Filtros en `_show_songs` | `_apply_filters()` opera sobre la lista raw. La lista `self._songs` YA está filtrada — no filtrar de nuevo en `_song_row`. La lógica pura vive en `theiaplayer.config.filter_songs(songs, filters)` y la instancia solo delega; cualquier código nuevo que necesite filtrar canciones debe llamar a esa función, nunca reinventarla (commit `f8a9ee3` documenta la regresión que dejó Auto DJ silenciosamente sin canciones). **Cubierto por `tests/test_filter_songs.py`**. |
| Hilos en `dbus-python` | `dbus-python` requiere de forma obligatoria la llamada `dbus.mainloop.glib.threads_init()` en el hilo principal antes de instanciar `dbus.SessionBus()` en hilos secundarios de Python. Omitirlo provoca un deadlock síncrono infinito en C que congela la app en negro al iniciar. **El módulo `theiaplayer.mpris` exporta `_assert_threads_inited()`** y `_run_loop()` la invoca defensivamente, así un futuro refactor que se salte la llamada muere con `RuntimeError` en vez de congelar el arranque. **Cubierto por `tests/test_mpris.py`**. |
| Escritura de Wrappers | Al escribir archivos en `~/.local/bin/` que previamente eran enlaces simbólicos, Python sigue el enlace físico sobreescribiendo el binario del venv (provocando loops infinitos de Bash). Se debe borrar físicamente con `rm -f` cualquier enlace simbólico previo antes de escribir archivos planos. |
| Negociación en Ghostty | La negociación interactiva de capacidades ANSI de `textual-image` con la TTY física real puede dar timeouts. Para Ghostty, la forma óptima y 100% estable es forzar de forma nativa `NAVITUI_ART=tgp` desde `theiaplayer/terminal_probe.py` (auto-aplicado al import del paquete, sin shells intermedias de Bash). El módulo también neutraliza las blocking queries de `sixel.query_terminal_support` y `tgp.query_terminal_support` para evitar el hang de startup. |
| Carátulas en CMYK | La librería `textual-image` falla al guardar imágenes en modo CMYK como PNG (lanza `OSError: cannot write mode CMYK as PNG` en `PixelData.to_base64()`). La conversión vive en `theiaplayer.art.cmyk_to_rgb_safe(path)` (helper puro, idempotente, nunca lanza) y `api.cover_art` la invoca tanto al escribir el `.part` como al hit de caché. **Cubierto por `tests/test_art_cmyk.py`**. |
| Cortes de Audio / Bluetooth | El modo `audio_exclusive=yes` causa excepciones en Bluetooth (Galaxy Buds) porque carecen de interfaz ALSA exclusiva. Para evitar micro-cortes y el "juego silencioso" (el reproductor sigue avanzando en la UI pero se silencia) cuando otros dispositivos Bluetooth se desconectan en PipeWire, se delega la selección del driver de salida de audio (`ao`) a `theiaplayer.player.choose_audio_driver(ao, platform)`. En Linux el default es `"pipewire"` (revertido de `"pulse"` en commit `0a12bbd`); en macOS deja `None` para que mpv use CoreAudio nativo. Cambiar el default es un one-liner testeable. **Cubierto por `tests/test_player_audio_driver.py`**. Evitar configurar búferes estáticos forzados en `mpv`. **Bit-perfect no es factible por Bluetooth** (los codecs A2DP transforman los bits y el sink es software sobre BlueZ): `audio_exclusive=true` solo aplica a hardware ALSA directo (DAC USB). `player.py::resolve_audio_exclusive` neutraliza el flag cuando el driver es `pipewire`/`pulse` para evitar el "juego silencioso" (incidente 2026-08-12, DAC iFi por LDAC). |
| Controles en Letras | Debido a que `LyricsModal` toma el foco absoluto del teclado por ser un `ModalScreen`, se deben rutear de forma explícita las teclas multimedia y de navegación (`space`, `n`, `b`, `left`, `right`) en sus `BINDINGS` hacia las acciones de la App para que el usuario no pierda el control de la reproducción. |
| Carátula de Inicio Desincronizada | Al arrancar, el resaltado automático inicial del primer track de la lista sobrescribe la carátula de inicio del tema restaurado (ya que `self.player.active` es falso al estar pausado). Para evitarlo, se carga el arte en `_start()` y se restringe `_track_highlighted` a cuando el widget `#tracks-list` tiene el foco activo (`has_focus`). |
| Colisión con Widget._tooltip de Textual | ``Widget._tooltip`` es una propiedad nativa reservada en Textual para tooltips simples de texto. Si un widget asigna un objeto Widget custom a ``self._tooltip``, ``Screen._handle_tooltip_timer`` detecta que el widget tiene tooltip, extrae ``self._tooltip``, se lo pasa al widget ``Tooltip`` interno de Textual (un ``Static``) y falla con ``VisualError: unable to display 'SongTooltip' type``. Solución: nombrar el atributo de overlay custom ``self._hover_overlay`` (nunca ``self._tooltip``). **Cubierto por ``tests/test_queue_hover.py::test_queue_list_does_not_collide_with_textual_tooltip_property``**. |
| `VizModel.energy` debe estar en [0, 1] | El campo `energy` de `anim.VizModel` representa "intensidad" (1.0 = playing, 0.0 = silent). El cálculo del target `(r - floor(r)) * energy` no clampa el resultado, así que `energy > 1.0` deja que `targets` y `heights` se desbordan past 1.0. Hoy en día `NowPlaying.viz.energy` se establece a `0.0` o `1.0` siempre, pero el type hint `float` y la falta de guarda hacen que un futuro caller (p.ej. `set_energy(2.0)` para "más fuerte") rompa el visualizer silenciosamente. **Fix:** `tick()` ahora hace `e = max(0.0, min(1.0, self.energy))` antes de usarlo. **Cubierto por `tests/test_anim.py::test_viz_model_clamps_energy_to_unit_interval`**. |
| `anim.marquee` debe manejar `width <= 0` | Antes del fix, `marquee("hello", width=-1, tick=0)` producía `doubled[0:-1]` (la string casi-completa en lugar de vacío). Ahora retorna `""` para `width <= 0`. **Cubierto por `tests/test_anim.py::test_marquee_width_zero_returns_empty` y `test_marquee_width_negative_returns_empty`**. |
| `_normalize_keybinds` empty list | Un valor `[]` en el TOML Go-style (p.ej. `playback.play_pause = []`) producía un binding con `key=""` — Textual lo acepta pero la acción nunca dispara. **Fix:** `if keys:` antes de `",".join(keys)`. **Cubierto por `tests/test_config_keybinds.py::test_normalize_keybinds_empty_list_should_keep_default`**. |
| `normalize_server` no debe destruir el scheme | `normalize_server("http://")` antes del fix strippeaba el trailing slash ANTES de detectar el scheme, dejando `http:` (sin `://`), y luego el `if "://" not in url` añadía `https://` prefijando el resultado malformado `https://http:`. **Fix:** strip el trailing slash DESPUÉS del `://`. **Cubierto por `tests/test_api_client.py::test_normalize_server_no_separator_does_not_split_scheme`**. |
| `_format_song_tooltip` sanitiza newlines | Un título con `\n` embebido (válido en tracks mal taggeados) generaba phantom lines en el tooltip de 7 secciones, offset-eando todo el layout. **Fix:** helper `_safe()` colapsa newlines/tabs/whitespace múltiple a single spaces antes de renderizar. **Cubierto por `tests/test_queue_hover.py::test_format_song_tooltip_strips_newlines_from_metadata` y `test_format_song_tooltip_handles_tabs_and_multiple_whitespace`**. |
| Tests contra bugs cross-version de textual | El bug de `_content` shadow (v2.2.0/v2.2.1) **no se reprodujo en el `.venv` del proyecto** porque la versión instalada de textual usa `self.__content` (mangled a `_Static__content`), mientras que otras versiones usan `self._content` literal — así que `self._content = Text("")` en una versión crea un atributo nuevo sin chocar, y en la otra choca con el slot del padre. **Lección:** un test que pasa en el entorno del agente NO garantiza que pase en el del usuario. Para clases que interactúan con machinery interna de textual (Static, Container, etc.) se debe: (1) probar la **pipeline completa de layout** (`render()` directo NO es suficiente — el crash sólo ocurre vía `_compositor._arrange_root` → `get_content_width` → `_render`), no sólo llamadas aisladas; (2) declarar el bug en términos del **atributo** que se corrompe (no sólo del comportamiento), de modo que un test que verifique `hasattr(widget, "_content")` también funcione en versiones donde ese atributo ya existe legítimamente. La regla operativa: si el fix depende de qué versión de textual está instalada, hay que (a) documentar la dependencia explícitamente en CLAUDE.md y (b) preferir un diseño que sea inmune a la dependencia (v2.2.2 elimina el `Static` del tooltip por completo). |
| Aspect Ratio en Carátula | Antes del fix, `CoverArt > .cover-image` tenía `width: 100%; height: 100%;` forzado, lo que distorsionaba y estiraba la imagen al cambiar el ancho de la columna derecha (`#side`) con el Splitter. Con `width: auto; height: auto; max-width: 100%; max-height: 100%;`, `ImageSize` calcula automáticamente las celdas preservando la relación de aspecto nativa (1:1 en píxeles para carátulas cuadradas) y `CoverArt` la centra en el panel. **Cubierto por `tests/test_cover_art.py::test_cover_art_square_scaling_preserves_dimensions`**. |
| Dependencia `google-genai` y API Keys | La generación de trivia/reseña en Album Spotlight (`home`) y modal Roon (`C`) requiere el SDK `google-genai>=2.0` (usando modelo `gemini-3.5-flash`). Para evitar fallos si la app se lanza desde entornos sin variables exportadas (ej. launchers gráficos), `app.py` busca `GEMINI_API_KEY` en `os.environ` y como fallback lee los archivos `.env` del ecosistema (`~/.openclaw/.env`, `~/.openclaw/workspace/.env`, `~/.config/theia-player/.env`). Si la clave no está disponible, degrada a los metadatos locales de Navidrome sin bloquear la UI. |
| Teclas Multimedia e Interceptación de Navegadores (Brave/Chromium) | Chromium/Brave intercepta por defecto las teclas de hardware multimedia del sistema (`HardwareMediaKeyHandling`) y los gestores de medios en entornos Wayland (ej. Omarchy/Quickshell) conmutan el foco al reproductor de la pestaña web (YouTube, streams) desplazando al TUI. Solución arquitectónica: (1) En `~/.config/brave-flags.conf` y `chromium-flags.conf`, añadir `--disable-features=HardwareMediaKeyHandling` para evitar que el navegador secuestre eventos directos del sistema manteniendo activa su interfaz MPRIS pasiva; (2) En `~/.config/hypr/bindings.lua`, re-enlazar las teclas `XF86Audio*` usando el operador de contingencia dinámico `theia-player <cmd> || omarchy-shell media <cmd>` (`locked = true`). Esto garantiza que mientras `theia-player` esté abierto su IPC Unix responda en <5ms con prioridad absoluta ignorando al navegador, y al cerrarse degrade automáticamente al shell de medios de Omarchy para controlar la web u otras aplicaciones. |

## Configuración (player.toml)

`~/.config/theia-player/player.toml` — se genera con valores comentados al primer arranque.

Secciones disponibles:

```toml
# Playback
replaygain = "album"   # track | album | no
gapless    = "yes"     # yes | no | weak
default_volume = 80
replaygain_preamp = 4   # preamp base gain in dB (default: 0)
replaygain_fallback = -6 # fallback gain in dB if no metadata exists (default: -6)

# Integraciones
desktop_notifications = true
discord_rich_presence  = false
discord_app_id         = ""    # discord.com/developers/applications

# [keybinds]  — 43 acciones configurables (ver config.py DEFAULT_KEYBINDS; Roon: C, I, Y, F, K, o, M)
# [filters]   — excluir por título/artista/género/duración/play_count
# [columns]   — activar/desactivar campos en la fila de cada track
```

## Dependencias opcionales

```bash
# MPRIS2 (control de escritorio en Linux/FreeBSD)
pip install dbus-python
# o: pip install ".[mpris]"

# macOS Media Controls (teclas de Apple, Centro de Control de macOS)
pip install pyobjc-framework-MediaPlayer
# o: pip install ".[mac]"

# Discord Rich Presence
pip install pypresence
# o: pip install ".[discord]"

# Todo junto (instala automáticamente pyobjc si estás en Mac, o dbus si estás en Linux)
pip install ".[full]"
```

## Correr en desarrollo

### Atajos de ejecución global (Recomendado)
Se han instalado enlaces simbólicos en `~/.local/bin/` (dentro del PATH de usuario), por lo que puedes abrir el reproductor al instante desde cualquier directorio en tu terminal usando:
```bash
tp
# o bien:
theia-player
```

### Ejecución manual tradicional
```bash
cd /home/rodmera/projects/theia-player
.venv/bin/python3 -m navitui
# o:
.venv/bin/theia-player
```

Conecta a Navidrome local: `localhost:4533` / usuario `rodmera`.

```bash
# Instalar dependencias (ya hecho, venv en .venv/)
python3 -m venv .venv && .venv/bin/pip install -e ".[full]"
```

## Features implementadas

| Feature | Archivo | Notas |
|---|---|---|
| ReplayGain album/track/no | `player.py`, `config.py` | Configurable en player.toml |
| Preamp & RG Ganancia | `player.py`, `config.py`, `app.py` | Configurable nativamente en player.toml (`replaygain_preamp` / `replaygain_fallback`) |
| Gapless playback | `player.py`, `config.py` | Configurable en player.toml |
| MPRIS2 D-Bus (Linux) | `mpris.py` | Opcional (dbus-python). Soporta control bidireccional de reproducción completo (Play, Pause, PlayPause, Next, Previous) desde el entorno de escritorio y teclas multimedia del teclado de forma segura para hilos. |
| NowPlaying (macOS Cocoa) | `nowplaying_mac.py` | Opcional (`pyobjc-framework-MediaPlayer`). Soporta integración nativa y de hilos asíncrona de 1:1 con las teclas físicas de Apple (F7/F8/F9), carátulas dinámicas desde disco y el Centro de Sonido de tu Mac. |
| Desktop notifications | `app.py`, `config.py`, `widgets.py` | `notify-send` con cover art; toggle `N` visible en footer. Soportado el modo silencioso, mostrando un indicador estático `[Silent]` a color en la barra de reproducción si las notificaciones de escritorio se desactivan. |
| Discord Rich Presence | `discord_rpc.py` | Opcional: requiere `pypresence` + app_id |
| Keybinds configurables | `config.py`, `app.py` | `[keybinds]` en player.toml — 34 acciones |
| Queue reorder | `playqueue.py`, `app.py` | `ctrl+↑`/`ctrl+↓` en queue panel |
| Tooltip de Cola (Queue Hover) | `widgets.py`, `app.py` | Al pasar el mouse sobre un track de la cola aparece un tooltip flotante (`SongTooltip`) con la metadata completa: título, artista, álbum, año, género, duración, formato, bitrate, track/disc, rating, plays y starred. Se actualiza en vivo al mover el cursor entre filas y se oculta al salir del panel. v2.2.2: `SongTooltip` es un `Container` que override `render()` para retornar un `Text` directo (no usa `Static` en absoluto) — ver gotcha "Tests contra bugs cross-version de textual" abajo. |
| Share link | `api.py`, `app.py` | `S` — llama `createShare`, copia al clipboard |
| Rating 1-5 | `api.py`, `models.py`, `app.py` | Teclas `1`-`5` en tracks panel; `0` borra |
| Letras Sincronizadas (Lyrics) | `api.py`, `screens.py`, `app.py` | `L` — Detección automática de formato LRC (sincronizado por milisegundos). Resalta y desplaza verticalmente (scroll suave) en tiempo real siguiendo la reproducción real de mpv. |
| Modo de Escucha Privado | `app.py`, `api.py` | `P` — Toggle global. Desactiva temporalmente el scrobbling al servidor Navidrome y muestra el indicador visual `[Private]` en magenta en la barra de estado. |
| Auto DJ (Infinite Autoplay) | `app.py`, `config.py` | Cuando la cola tiene <= 1 canción restante, realiza una precarga asíncrona de 15 canciones aleatorias del servidor. Configurable en player.toml. |
| Filtro de Discografía por Release Type | `app.py`, `models.py` | `alt+a` (Álbumes), `alt+s` (Singles & EPs), `alt+o` (Todo) — Filtra en memoria y en caliente la discografía del artista en la vista de artistas sin latencia de red. |
| Caché Offline de Audio (Offline Audio Cache) | `app.py`, `config.py` | Descarga de fondo en chunks asíncronos (`httpx`) de archivos de música a `~/.cache/theia-player/audio/` y priorización local ante reproducción; rotación inteligente LRU por cuota de disco configurable. |
| Álbum del Día con Trivia de Gemini (Home) | `app.py` | La vista `home` selecciona el "Álbum del Día" con una semilla consistente de 24 horas y descarga de fondo anécdotas, datos y curiosidades reales del álbum usando Gemini (`gemini-3.5-flash`), con caché offline y renderizado responsive saltando la lectura de forma nativa en Vim. |
| Pines de Favoritos (Pinned Favorites) | `app.py`, `config.py` | `i` — Fija o desfija cualquier playlist, vista, artista o álbum al tope del sidebar bajo una nueva sección `favorites`, persistido en el estado y previniendo colisiones de IDs mediante prefijos `pin:`. |
| Modal de Playlists Multi-Seleccionable | `app.py`, `screens.py` | `p` — Rediseñado como `PlaylistPickerModal` para permitir la multi-selección interactiva de listas (`space` para conmutar `[✔]`, y `enter`/`ctrl+s` para confirmar) y guardar el track en múltiples playlists en un único lote. |
| Carpetas de Playlists Colapsables | `app.py` | Permite contraer y expandir visual e interactivamente los encabezados de carpetas `📂` / `📁` de playlists en el sidebar presionando `enter` o haciendo click. |
| Caché Local de Letras (LRC Cache) | `app.py`, `api.py` | Guarda las letras sincronizadas en el directorio de caché local con prefijo `lyrics-` para cargarlas de forma instantánea en 0ms y habilitar su visualización offline de letras. |
| Soporte Multi-Servidor (Profile Switcher) | `app.py`, `screens.py` | `ctrl+g` — Modal interactivo de cambio de servidor en caliente con reconexión de cliente Subsonic y flushing seguro de cola para evitar cruce de tracks. |
| Agrupación de Playlists en Carpetas | `app.py` | Detección de `/` en los nombres de playlists en el sidebar para agruparlas cosméticamente bajo cabeceras destacadas e indentación visual. |
| Selección de Dispositivo de Audio (Device Switcher) | `app.py`, `screens.py`, `player.py` | `ctrl+d` — Modal interactivo que consulta `audio_device_list` de `mpv` en tiempo real y te permite alternar en caliente tu dispositivo de salida de audio (parlante, DAC BT, audífonos Jack); persiste la preferencia en estado. |
| Control de Audio Absoluto (Bit-Perfect) | `player.py`, `config.py`, `app.py` | `audio_exclusive = true` en `player.toml` — Le indica a `mpv` que tome el control exclusivo de hardware directo (`alsa/hw:` y `alsa/plughw:`) del DAC o puerto de audio seleccionado, saltándose el mezclador de PipeWire/PulseAudio para reproducción bit-perfect nativa (fidelidad audiófila pura). |
| Normalizador Inteligente de Teclas (Keybind Normalizer) | `config.py` | Detecta y traduce automáticamente y en caliente las subtablas de configuración anidadas de la app de Go (`theia-subtui`) a las acciones planas equivalentes de Python, permitiéndote usar tu configuración preferida (`player.toml`) de forma transparente y sin colisiones. |
| Go to album / artist | `app.py` | `e` / `E` desde cualquier track |
| Multi-selección | `app.py` | `v` toggle; `a`/`A`/`f` operan sobre todos |
| Filtros de biblioteca | `config.py`, `app.py` | `[filters]` en player.toml |
| Columnas configurables | `config.py`, `app.py` | `[columns]` en player.toml |
| Auto-EQ por Género | `screens.py`, `app.py` | `ctrl+e`/`y` + `P` — Modo `AUTO` que detecta el género del track y ajusta en caliente las 10 bandas del ecualizador en mpv (Rock, Electronic, Jazz, Pop, Classical, Acoustic, Vocal, Bass) |
| Sleep Timer con Fade-Out | `screens.py`, `app.py` | `Z`/`ctrl+t` — Temporizador de apagado programable (15m, 30m, 45m, 60m, 90m, fin de canción, fin de álbum) con desvanecimiento de volumen progresivo en los últimos 30 segundos |
| Radio Web (Internet Radio) | `api.py`, `models.py`, `app.py` | Vista `radio` en sidebar que consume `getInternetRadioStations` de Navidrome para reproducir emisoras de streaming en vivo |
| Estilos de Visualizador | `anim.py`, `widgets.py`, `app.py` | `V` — Alterna en caliente entre 5 estilos de visualización de espectro en el footer: `bars`, `led`, `braille`, `wave`, `peak` |
| Estadísticas de Escucha | `screens.py`, `app.py` | `I` — Modal interactivo de insights con top artistas más escuchados, álbumes favoritos, scrobbles y métricas de audio |
| Control Remoto CLI e IPC | `ipc.py`, `app.py` | `theia-player <play|pause|play-pause|next|prev|status|vol +5/-5>` controla la instancia activa vía socket Unix |

## Suite de Pruebas TUI / Integración

El proyecto cuenta con un validador automatizado en modo headless que ejecuta una simulación interactiva real presionando teclas, simulando flujos asíncronos y exportando capturas visuales en SVG y PNG en `/assets/` para confirmar que no haya excepciones o congelamientos en el inicio:

```bash
.venv/bin/python tools/screenshots.py
```

*Nota técnica: Se corrigió quirúrgicamente un bug heredado en este script, actualizando la selección de foco al ID correcto (`#pane1-list` → `#sidebar-list`). La suite ahora pasa limpia con código de salida `0` (exit 0).*

## Compilación, Automatización y Versionado Autónomo (DevOps Pipeline)

El versionamiento y empaquetado del reproductor es administrado de forma **autónoma e inteligente por la IA (el Agente)** mediante Integración y Entrega Continua (CI/CD):

1.  **Versionado Semántico (SemVer):** Al completarse un hito estable de desarrollo, la versión del código se incrementa en `theiaplayer/__init__.py` (variable `__version__`) y se sincroniza en `pyproject.toml`.
2.  **Etiquetas de Git (Tags):** La IA crea y empuja de forma local y remota la etiqueta correspondiente (ej. `v1.0.0`) de forma directa:
    ```bash
    git tag -a v1.0.0 -m "Release v1.0.0: first stable production release"
    git push origin v1.0.0
    ```
3.  **Compilación en la Nube (GitHub Actions):** El archivo `.github/workflows/release.yaml` se ejecuta de forma asíncrona ante el push de cualquier tag `v*`, aprovisionando runners de Linux y macOS para compilar los ejecutables nativos mediante PyInstaller:
    *   **Linux (amd64):** Binario autocontenido nativo ELF `theia-player-linux-amd64`.
    *   **macOS (arm64):** Binario autocontenido nativo Mach-O `theia-player-macos-arm64` (optimizado para Apple Silicon).
4.  **Generación de Releases:** Al finalizar con éxito el build, el pipeline publica automáticamente la Release en tu GitHub y le adjunta de forma segura ambos binarios para su descarga instantánea.

## Actualizar desde upstream

```bash
git fetch upstream
git merge upstream/main
# resolver conflictos si los hay, luego:
git push origin main
```

## 🔒 Prevención de colisiones entre agentes

Tres agentes de coding pueden editar este repo (Claude, Pi, Codex). Para evitar pisarse:
- **Siempre usar el lock antes de empezar a trabajar:**
  ```python
  from lock_agent import repo_lock, LockHeld
  with repo_lock("REPO_PATH") as info:
      # trabajar aquí
  ```
- Si ves `LockHeld`, otro agente ya está trabajando: aborta o coordiná con él.
