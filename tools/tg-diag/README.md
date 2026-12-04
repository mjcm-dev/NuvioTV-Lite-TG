# `tg-diag` — diagnóstico de la búsqueda de Telegram

Herramienta **de diagnóstico, no de producto**. Reproduce paso a paso lo que hace
`TelegramRepositoryImpl` en el APK y escribe **una línea por mensaje visto**, con
el veredicto y el motivo. No forma parte del build de Android, no se compila en
Gradle y no debe contener credenciales.

## Por qué existe

El APK solo registra *muestras* de lo que descarta (`TITLE_REJECT_SAMPLE`,
`SE_REJECT_SAMPLE`) y se corta a los `MAX_RESULTS = 40`. Cuando una búsqueda no
devuelve nada, o devuelve otra serie, desde el dispositivo no se puede saber si el
problema está en:

1. las queries que se lanzan,
2. la búsqueda server-side (texto/caption **y** nombre del fichero del documento),
3. el parser de nombres,
4. el scoring de título,
5. la puerta de temporada/episodio, o
6. el fallback de carpetas/historial.

El script separa esas seis capas y dice en cuál se pierde el resultado.

## Instalación

Hay dos backends MTProto y `--backend auto` (por defecto) elige el mejor
disponible:

| Backend | Instalación | Cuándo |
|---|---|---|
| `telethon` (puro Python) | `python3 -m pip install --user telethon` | Siempre funciona. Usa `messages.searchGlobal` / `messages.search`, los mismos métodos server-side que llama TDLib. |
| `tdlib` (fidelidad exacta) | `python3 -m pip install tdjson` (trae TDLib; en macOS **solo arm64**) o `TDJSON_PATH=/ruta/libtdjson.dylib` | Si tienes la librería. Reproduce literalmente `searchMessages` con `chatId=0`. |

En un Mac Intel no existe wheel de TDLib (`tdjson` solo publica macOS arm64 y
la fórmula `tdlib` de Homebrew no tiene botella x86_64), así que `auto` cae en
`telethon`. En Apple Silicon o Linux sí se puede usar `tdlib`.

El login por QR se puede escanear desde la app; si además instalas `qrcode` el
código se dibuja en la terminal:

```bash
python3 -m pip install --user qrcode     # opcional, solo para ver el QR
```

> Ojo: `prebuilt-tdlib` **no** es un paquete de PyPI; es el paquete npm de
> `tdl`. Para Python el equivalente es `tdjson`.

Si la librería está en una ruta no estándar:

```bash
export TDJSON_PATH=/usr/local/lib/libtdjson.dylib
```

Credenciales: las mismas que introduces a mano en la TV (Ajustes → Telegram). El
APK nunca las lleva compiladas, así que el script tampoco:

```bash
export TG_API_ID=1234567
export TG_API_HASH=0123456789abcdef0123456789abcdef
```

La sesión se guarda en `~/.cache/nuvio-tg-diag/<sesión>` (o `NUVIO_TG_DIAG_HOME`).
No se descarga ningún fichero ni se escribe en la base de datos local de mensajes.

## Uso

```bash
# 1. Sin red: ver las queries que lanzaría la app
python3 tools/tg-diag/tg_search_diag.py queries \
    --title "El juego del calamar" --alt "Squid Game" \
    --type series --season 1 --episode 1 --year 2021 --imdb tt10919420

# 2. Login una vez (QR o teléfono + 2FA)
python3 tools/tg-diag/tg_search_diag.py login --qr
python3 tools/tg-diag/tg_search_diag.py login --login phone --phone +34...

# 3. Búsqueda real con volcado de veredictos
python3 tools/tg-diag/tg_search_diag.py search \
    --title "El juego del calamar" --alt "Squid Game" \
    --type series --season 1 --episode 1 --year 2021 --imdb tt10919420 \
    --jsonl /tmp/calamar.jsonl

# 4. Sin red: puntuar un nombre de fichero concreto
python3 tools/tg-diag/tg_search_diag.py score \
    --title "El juego del calamar" \
    --file "El.Juego.Del.Calamar.El.Desafio.S01E01.1080p.mkv"

# 5. Comprobar que el port sigue siendo fiel al Kotlin
python3 tools/tg-diag/tg_search_diag.py selftest
```

Opciones que cambian el veredicto (por defecto replican los ajustes de fábrica,
que son `true` en los tres casos):

| Flag | Efecto |
|---|---|
| `--backend auto\|tdlib\|telethon` | Backend MTProto (por defecto `auto`) |
| `--proxy socks5://host:port` | proxy para el backend `telethon` |
| `--no-series-i18n` | solo patrones numéricos de S/E |
| `--no-discard-series-in-movies` | no descarta episodios en búsquedas de película |
| `--no-channel-context` | desactiva el rescate por nombre de canal |
| `--no-folder-fallback` | desactiva el barrido de carpetas/historial |
| `--force-fallback` | fuerza ese barrido aunque la búsqueda global ya tenga resultados (diagnóstico; la app no lo hace) |
| `--scan-all` | ignora el tope de 40 resultados de la app |
| `--max-results 0` | ídem |
| `--search-limit N` | mensajes por query y filtro (la app usa 100) |

## Qué imprime

- **Queries**: títulos candidatos tras `buildCandidateTitles` y la lista exacta de
  queries en orden, que es la mitad del diagnóstico.
- **ACCEPTED**: lo que listaría la app, ya ordenado con `matchScore`, prioridad de
  idioma/región, calidad y tamaño.
- **REJECTED / DUPLICATED**: cada mensaje descartado con `outcome`, `detail`,
  score, nombre de fichero, `cleanTitle` parseado, S/E y año.
- **SUMMARY**: contadores por `MatchOutcome`, igual que la línea
  `Telegram search ... found=... accepted=...` del log del APK.
- **DIAGNOSIS HINTS**: avisos automáticos (títulos derivados aceptados, rechazos
  de título mayoritarios, puerta S/E, vídeos sin nombre con caption usable, `1×1`
  escrito con U+00D7, etc.).
- **JSONL**: todo lo anterior por fila, con `score_detail` (overlap, Levenshtein,
  penalización, tokens extra) para análisis posterior.

## Mapa con el código Kotlin

| Kotlin | Python |
|---|---|
| `TelegramRepositoryImpl` (constantes) | `SEARCH_LIMIT`, `MATCH_THRESHOLD`, `MAX_QUERY_TERMS`… |
| `TelegramMediaParser.parse` | `parse_media_name` |
| `TelegramMediaParser.matchTokens` | `match_tokens` |
| `TelegramMediaParser.normalizeForMatch` | `normalize_for_match` |
| `TelegramMediaParser.stripNoise` | `strip_noise` |
| `subtitleHeadVariant` / `subtitleTailVariant` / `deabbreviateTitle` | homónimos |
| `TelegramTitleMatcher.score` | `score_detail` |
| `TelegramTitleMatcher.bestScore` | `best_score` |
| `buildCandidateTitles` | `build_candidate_titles` |
| `buildSearchQueries` | `build_search_queries` |
| `addToResultsIfMatch` | `evaluate_message` |
| `searchFolderContextChats` | `run_folder_fallback` |
| `languagePriorityScore` | `language_priority_score` |

### Diferencias deliberadas

- Por defecto **se corta donde se corta la app** (40 aceptados). `--scan-all` sigue
  para ver lo que la app nunca llega a mirar.
- Con `--backend telethon` el cliente es otro, pero las llamadas server-side son
  las mismas: si aparece una diferencia, suele ser visibilidad de chats, no
  filtros ni umbrales.
- Los documentos no reproducibles se marcan `REJECTED_SIZE` (el outcome real) con
  `detail="non-video ..."`; el APK lo registra igual a nivel DEBUG.
- La sesión TDLib es independiente de la de la TV, pero la búsqueda es server-side:
  los resultados son los mismos mensajes.
- No reproduce la ordenación visual de la UI, solo el orden de `searchStreams`.

## Paridad verificada

- **30/30** vectores de `TelegramTitleMatcher.score` idénticos al Kotlin real
  (tolerancia `1e-6`), volcados con un test JUnit temporal contra
  `:app:testLiteDebugUnitTest`.
- **20/20** nombres de fichero con `season`, `episode`, `year`, `quality` y
  `cleanTitle` idénticos a `TelegramMediaParser.parse`.

El vector set vive en `PARITY_VECTORS` dentro del script, así que `selftest`
falla si un merge de upstream cambia el scoring sin actualizar el port.

## Hallazgos que ya ha destapado

1. **Títulos derivados aceptados.** La penalización por tokens extra es
   `sqrt(|esperado| / (|esperado| + extra))`, demasiado blanda: con un título de
   4 tokens, dos tokens de más dejan el score en `0.816`, por encima de `0.70`.
   `El Juego Del Calamar El Desafio`, `Squid Game The Challenge` y
   `The Walking Dead Dead City` se aceptan como la serie base.
2. **Con `imdbId`, la query del título llano desaparece.** `buildSearchQueries`
   concatena `episodeBoostQueries + interleaved + imdbId` y corta en 18. Las
   boosts son `3 títulos × 3 términos × 2 (con/sin imdb) = 18`, así que el título
   sin token de episodio nunca se busca. Se ve al instante con `queries --imdb ...`
   frente a `queries` sin `--imdb`. Y esa query es justo la que alcanza un canal
   **cuyo título es la serie**: el servidor devuelve sus documentos aunque ni el
   texto ni el nombre del fichero lleven el título (hallazgo 4).
3. **Vídeos sin `DocumentAttributeFilename` se tiran antes de puntuar.** Un post
   con `file_name=""` y caption `1×1 Luz roja, luz verde` sale como
   `REJECTED_SIZE / blank file name`: `extractFile` corta en
   `if (fileName.isBlank()) return null` y nunca se llega a `buildMatchText`, que
   sí sabría usar el caption. Además, `1×1` usa U+00D7 y los patrones del parser
   solo aceptan `[xX]`, así que aun con nombre el S/E no se parsea. Con las dos
   cosas arregladas, el rescate por nombre de canal (`channel-context`, que ya
   existe en `addToResultsIfMatch`) acepta el post con 0.92.
4. **El servidor casa el título del chat.** Con la query `El juego del calamar`
   (idéntica al título de un canal), `messages.searchGlobal` devolvió los 9 posts
   de ese canal aunque sus captions (`1×1 ...`) y sus nombres (vacíos) no
   contuvieran el título. El fallback de carpetas **no** intervino: con
   `--imdb` esa query no existe y el canal no aparece; sin `--imdb`, sí.

## Si `login` no imprime nada o no sale el QR

El script escribe el progreso por **stderr**, así que se ve aunque redirijas stdout:

```text
[i] backend telethon, api_id=..., session=...
[i] Telegram DC 149.154.167.51:443 reachable (36 ms)
[i] connecting to Telegram...
[i] connected
[i] no session yet: starting the login flow
```

- Si se queda en `connecting`, la red no habla MTProto (algunos ISP/router la
  filtran aunque el TCP/443 responda): prueba `--proxy socks5://host:port` o
  `--proxy http://host:port`.
- Si no aparece el QR es porque falta `qrcode` en ese `python3`
  (`python3 -m pip install --user qrcode`); sin él se imprime igualmente el
  enlace `tg://login?...`, que se puede abrir en el móvil.
- Con un `api_id`/`api_hash` inválidos el script sale con
  `Telethon could not connect: The api_id/api_hash combination is invalid` en
  vez de quedarse colgado.

## Lo que este script no puede hacer

- **Renombrar un post de un canal ajeno.** Telegram solo permite editar mensajes
  a los administradores de ese canal. La alternativa es un override local en la
  app (alias normalizado → título canónico) o una lista de rechazo para derivados.
- Leer el estado de descargas o el `local.path` del dispositivo.
- Adivinar los ajustes activos: hay que pasar los flags.

## Mantenimiento

Tras cada merge de upstream `NuvioTV-Lite`:

1. Revisar que las constantes de cabecera siguen cuadrando con
   `TelegramRepositoryImpl`.
2. Ejecutar `selftest`; si falla, el matcher o el parser cambiaron y hay que
   re-portarlos antes de seguir usando los logs del script.
3. Comprobar que `buildSearchQueries` sigue teniendo la misma concatenación y
   los mismos topes (`MAX_QUERY_TERMS`, `..._WITH_EPISODE`).
