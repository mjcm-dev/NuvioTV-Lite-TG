# 04 — Portar la feature a otra app (ARVIO y otras)

Este documento explica cómo llevar la búsqueda y la reproducción de Telegram de `NuvioTV-Lite-TG` a otra aplicación. Está escrito contra un caso real: **ARVIO** (`~/Development/ARVIO`, `com.arvio.tv`), que ya tiene un módulo Telegram propio pero con un algoritmo más simple. También sirve para una app sin nada de Telegram.

---

## 0. Licencia y atribución

Los tres repos implicados son **GPL-3.0**:

- `hackerslash/NuvioTV-Lite` (upstream)
- `mjcm-dev/NuvioTV-Lite-TG` (este fork)
- `mjcm-dev/NuvioTVSmartTG` (Tizen)
- `ARVIO` (comprobado en `LICENSE`)

Puedes reutilizar código entre ellos, pero **la app derivada debe seguir siendo GPL-3.0 y distribuir el código fuente**. Si publicas un APK con este algoritmo, tienes que ofrecer las fuentes correspondientes. No es compatible con una app propietaria ni con una tienda que prohíba GPL.

Atribución recomendada en el README y en “Acerca de”:

```
Telegram streaming based on NuvioTV-Lite-TG (GPL-3.0)
https://github.com/mjcm-dev/NuvioTV-Lite-TG
```

---

## 1. Dos escenarios

### A. La app ya tiene Telegram (ARVIO)

No portes el módulo entero. **Sustituye la capa de decisión** (parseo, queries, scoring, ranking) y conserva lo que ya funciona (TDLib, auth, proxy HTTP, ajustes). Es un cambio de ~5 ficheros y se puede hacer por fases.

### B. La app no tiene Telegram

Porta en este orden:

1. Binding TDLib + `.so` de la ABI objetivo.
2. Auth (QR/teléfono/2FA) y persistencia de sesión.
3. Búsqueda (parser + matcher + región + queries + filtros).
4. Reproducción (DataSource o proxy).
5. Caché, resume y ajustes.

No empieces por la reproducción. Sin búsqueda no hay nada que reproducir, y el playback es la parte más dependiente del reproductor de cada app.

---

## 2. Qué portar y qué no

### 2.1 Portar (alto valor, bajo acoplamiento)

| Pieza | Por qué |
|---|---|
| `TelegramMediaParser` | Convierte nombres heterogéneos en S/E/calidad/año. Es puro Kotlin. |
| `TelegramTitleMatcher` | Solape de tokens + Levenshtein + penalización. Es puro Kotlin. |
| `TelegramRegion` | Bucket ES/LatAm y prioridad de títulos TMDB. Puro. |
| `buildCandidateTitles` / `buildSearchQueries` | Variantes y boosts. Se pueden copiar tal cual. |
| Filtros duros por mensaje | Tamaño, extensión/MIME, S/E, año, serie-en-película. |
| Ranking final | score → idioma/región → calidad → tamaño. |
| Override de subtítulo de un token | Barato y resuelve un caso real. |
| Fallback por canal (opcional) | Solo si la app puede permitirse el coste. |

### 2.2 No portar

| Pieza | Motivo |
|---|---|
| `NuvioApplication.resumePersistedSession()` | Está acoplado a Hilt y al ciclo de vida de Nuvio. |
| `PlayerMediaSourceFactory` | Depende de Media3 y del pipeline de Nuvio. |
| `StreamRepositoryImpl` completo | Es el orquestador de Nuvio (addons, plugins, debrid). Solo interesa el bloque TG. |
| `StreamScreenViewModel` | Resume/caché acoplados a la UI de Nuvio. Reimplementa el concepto, no el fichero. |
| `TgDownloadSessionManager` sin entenderlo | Es la pieza más delicada. Si el destino usa proxy HTTP, no lo necesitas igual. |
| Marcadores `TG-START`/`TG-END` | Son del ritual de merge de este fork. |

### 2.3 Nunca copiar

- `FEATURE_TORRENT_ENABLED` heredado en `true` sin decidirlo (ver §10).
- URLs de loopback con puerto `0` en una app que espere un servidor real.
- `fileId` como identidad de resume.
- `idPrefixes` restrictivos en un addon (si haces addon).
- `foregroundServiceType=dataSync` para un servicio de streaming en Android 14+.
- Credenciales o `API_HASH` en el repo.

---

## 3. ARVIO: qué hay hoy

Ruta: `app/src/main/kotlin/com/arflix/tv/data/telegram/`.

| Fichero | Líneas | Qué hace |
|---|---:|---|
| `TelegramClient.kt` | 237 | TDLib, auth, `sendRequest`, errores. |
| `TelegramRepository.kt` | 271 | Chats, búsqueda global y por chat, caché, wipe, proxy start. |
| `TelegramSearchMatcher.kt` | 186 | Queries y scoring **contains** (con soporte hebreo). |
| `TelegramSourceResolver.kt` | 260 | Orquesta búsqueda, TMDB, caché, mapeo a `StreamSource`. |
| `TelegramStreamingProxy.kt` | 316 | Servidor Ktor CIO con Range, `DownloadFile` + `ReadFilePart`. |
| `TelegramAuthState.kt` | 12 | Estados. |
| `TelegramConfig.kt` | 6 | Constantes. |

Fortalezas actuales:

- TDLib ya vendorizado (`src/main/tdlib-java`).
- Proxy HTTP con Range, prefetch dinámico y política de buffer testeada (`TelegramBufferPolicyTest`).
- Exclusión de chats por usuario.
- Soporte hebreo (mercado de ARVIO).
- Caché de resultados con TTL corto/largo.
- Búsquedas en paralelo (`async`/`awaitAll`).

Debilidades frente a Lite-TG:

| Área | ARVIO hoy | Lite-TG |
|---|---|---|
| Match de título | `contains()` sobre el texto combinado | Solape de tokens + Levenshtein + penalización por extra |
| Falso positivo `Dune` vs `Dune Parte Dos` | Sí (contains) | No (penalización 0,58) |
| Diacríticos | NFKD + quita marcas | Igual, además normaliza a `[a-z0-9]` |
| S/E | Solo `SxxExx`/`Season x Episode` y hebreo | + `NxNN`, `TxxExx`, `Ep/Cap`, `Temporada N …`, compacto `305` |
| Inferencia de episodio | No | `inferEpisodeFromBareNumber` + compacto |
| Año | Suma/resta puntos | Filtro duro ±1 |
| Serie en búsqueda de película | Resta 20 puntos | Rechazo explícito (`REJECTED_SERIES`) |
| Títulos alternativos TMDB | No | Hasta 8 ordenados por país |
| Variantes de título | Inglés + localizado | Cabecera, cola, siglas, de-abreviatura, sin año, sin secuela, últimos 2 tokens |
| IMDb en queries | No | `query ttXXXX` + boost 0,95 si el nombre lo lleva |
| Fallback por canal/carpeta | No | Sí (24 chats + historial) |
| Ranking | Hebreo → calidad → tamaño | Score → idioma/región → calidad → tamaño |
| Idioma por nombre | No | `languagePriorityScore` |
| Identidad de resume | `fileId` (volátil) | `chatId+messageId` |
| Dedup | `(fileName, size)` (puede colapsar ficheros distintos) | `fileId` |
| Tamaño mínimo | No | 50 MiB película / 20 MiB serie |
| Extensión/MIME | `video/*` o `application/x-matroska` | Lista de extensiones + exclusión de cómic/PDF/EPUB |
| Caché de disco | Borra `tdlib_files` al arrancar | Techos, LRU, pinning, freno por espacio |

Conclusión: ARVIO tiene una base sólida de **transporte** (TDLib + proxy) y una capa de **decisión** mucho más débil. El port debe centrarse en la decisión.

---

## 4. Plan de port a ARVIO (por fases)

### Fase 0 — Preparación

1. Crea una rama `feat/tg-search-v2`.
2. Copia los tres ficheros puros, **sin** dependencias de Android:
   - `TelegramMediaParser.kt` → `data/telegram/search/TelegramMediaParser.kt`
   - `TelegramTitleMatcher.kt` → `data/telegram/search/TelegramTitleMatcher.kt`
   - `TelegramRegion.kt` → `data/telegram/search/TelegramRegion.kt`
3. Copia sus tests JVM. Deben pasar sin tocar nada.
4. No cambies todavía `TelegramSearchMatcher`; lo dejarás como fallback hasta que el nuevo camino esté validado.

Criterio de salida: 34 tests nuevos verdes (21 parser + 8 matcher + 5 región).

### Fase 1 — Modelo de mensaje normalizado

ARVIO ya tiene `TelegramVideoMessage`. Extiéndelo en vez de crear otro:

```kotlin
data class TelegramVideoMessage(
    val messageId: Long,
    val chatId: Long,
    val fileName: String,
    val fileId: Int,
    val fileSize: Long,
    val duration: Int,
    val mimeType: String,
    val caption: String,
    // Nuevo:
    val chatTitle: String? = null,
    val isVideoMessage: Boolean = true // MessageVideo vs Document
)
```

Cambios en `TelegramRepository`:

- Dedup por `fileId`, no por `(fileName, size)`.
- Resolver `chatTitle` con `GetChat` y cachearlo (`HashMap<Long, String?>` + `Mutex`).
- Aplicar la lista de extensiones y la exclusión de cómic/PDF/EPUB, no solo MIME.
- Mantener `excludedChatIds` como filtro previo (es una feature de ARVIO que Lite-TG no tiene y está bien).

Criterio de salida: la búsqueda devuelve los mismos mensajes que antes, con `chatTitle` y dedup correcto.

### Fase 2 — Decisión por mensaje

Extrae de `TelegramRepositoryImpl` una función pura:

```kotlin
data class TgQueryContext(
    val type: String,              // "movie" | "series"
    val titles: List<String>,
    val releaseYear: Int?,
    val imdbId: String?,
    val season: Int?,
    val episode: Int?,
    val localizedSeriesPatterns: Boolean,
    val discardSeriesInMovies: Boolean,
    val allowChannelContextSeriesMatch: Boolean
)

sealed interface TgDecision {
    data class Accept(val score: Double, val quality: String?) : TgDecision
    data object RejectSize : TgDecision
    data object RejectTitle : TgDecision
    data object RejectSeries : TgDecision
    data class RejectSeasonEpisode(val reason: String) : TgDecision
}
```

Y pórtala con este orden exacto (es el orden del código, no lo reordenes):

1. Tamaño mínimo por tipo.
2. Extensión/MIME.
3. Dedup por `fileId`.
4. `parse(fileName + " " + caption)`.
5. `inferEpisodeFromBareNumber` y (si fallback) compacto.
6. Override duro de fallback.
7. Filtros de serie (season/episode).
8. Filtros de película (año ±1, serie-en-película).
9. `bestScore(titles, cleanTitle)`.
10. `isImdbOnlyQuery` / `hasImdbTag`.
11. `isSingleTokenSubtitleHit` (solo película).
12. Contexto de canal (solo serie).
13. Boosts de score.

Criterio de salida: tests con los 8 ejemplos de `03-algoritmo-de-busqueda.md` §12.

### Fase 3 — Queries

Sustituye `TelegramSearchMatcher.buildMovieQueries` / `buildSeriesQueries` por el builder de Lite-TG, **manteniendo** las queries hebreas de ARVIO como variantes adicionales.

Diseño recomendado:

```kotlin
fun buildQueries(
    titles: List<String>,          // semilla TMDB (localizado + original + alternativos + inglés)
    imdbId: String?,
    season: Int?,
    episode: Int?,
    languageCode: String,          // "he" añade patrones hebreos
    localizedSeriesPatterns: Boolean
): List<String>
```

- Reutiliza `buildCandidateTitles` + `buildSearchQueries` tal cual.
- Añade al final las queries hebreas de `buildSeriesQueries` (si `languageCode == "he"`), con `take` ampliado para no comerse el presupuesto.
- Mantén el `distinctBy(normalizeForMatch)`.
- No lances más de 18–22 queries; el proxy/TDLib no es infinito.

En `TelegramSourceResolver.resolveInternal`:

- Sustituye `fetchTitles` por una cascada equivalente a `resolveTmdbTitles` (details en inglés + localizado + alternativos + original).
- Pasa `imdbId` al builder.
- Cambia el `seen` a `fileId`.
- Aplica la decisión pura.
- Ordena con el ranking de Lite-TG (score → idioma/región → calidad → tamaño), conservando el boost hebreo como criterio de idioma.

Criterio de salida: para una muestra de 10 títulos, `accepted` sube o se mantiene, y los falsos positivos (secuelas, episodios en películas) bajan.

### Fase 4 — Contexto de canal y fallback (opcional)

Solo si la fase 3 no basta para series organizadas en carpetas.

1. Añade `buildChatEpisodeSearchTerms`.
2. Implementa `searchFolderContextChats` con `SearchChats`, `SearchChatMessages` y `GetChatHistory`.
3. Respeta los topes: 24 chats, 80 páginas × 80 mensajes, timeout 20 s.
4. **Corrige el bug del `repeat`**: usa `break` cuando la página venga vacía o se alcance `MAX_RESULTS`.
5. Actívalo solo con 0 resultados y solo para series con S/E.

Criterio de salida: una serie que hoy da 0 en ARVIO (ficheros `3x05.mkv` en carpeta) devuelve al menos 1.

### Fase 5 — Reproducción e identidad

ARVIO ya reproduce con proxy Ktor. Dos mejoras concretas:

1. **URL con identidad estable.** Hoy `getUrl(fileId)` genera `http://localhost:<port>/file/<fileId>`. Añade `chatId` y `messageId` sin romper la ruta existente:
   ```
   http://localhost:<port>/file/<fileId>?chat=<chatId>&msg=<messageId>
   ```
   El proxy sigue sirviendo por `fileId` e ignora los parámetros; la app los usa para resume. Si prefieres una ruta explícita, añade `/tg/<chatId>/<messageId>/<fileId>` y deja `/file/<fileId>` como alias. Sin esto, el progreso se pierde cuando TDLib reasigna `fileId`.
2. **`behaviorHints.filename`** ya se rellena; úsalo como clave de resume junto con `chatId+messageId`, no el `fileId`.

Opcional: sustituir el proxy por un `DataSource` de Media3 si ARVIO migra a `ProgressiveMediaSource` para TG. Ventajas: menos RAM, sin sockets, sin puerto. Desventajas: deja de funcionar con reproductores que no sean Media3 (mpv, web). Si ARVIO mantiene varios reproductores, **quédate con el proxy**.

Criterio de salida: pausar, salir y volver a entrar reanuda en el mismo punto; seek lejano funciona.

### Fase 6 — Caché y almacenamiento

ARVIO borra `tdlib_files` al arrancar. Eso es simple pero pierde la caché entre sesiones y no protege el disco durante la reproducción. Porta, como mínimo:

- Techos (`CAP_BYTES` 1.200 MB, watermark 0,85, libre mínimo 700 MB).
- Pin del fichero en reproducción.
- Freno cuando el libre <64 MB y reanudación con ≥150 MB.
- Evicción de sesiones inactivas (10 min).

Si no quieres el `TgDownloadSessionManager` completo, al menos implementa “no borrar el fichero que se está leyendo” y “no dejar que TDLib llene el disco”.

---

## 5. Contrato de entrada/salida

Cualquier implementación debe respetar esto:

### 5.1 Entrada

```kotlin
searchStreams(
    type: String,            // "movie" | "series"
    titles: List<String>,    // >= 1, mejor primero
    releaseYear: Int?,       // año de estreno / primera emisión
    imdbId: String?,         // tt\d{7,9}
    season: Int?,            // solo series
    episode: Int?            // solo series
): List<TgResult>
```

Reglas:

- `titles` vacío → `[]` (no lanzar).
- `season` sin `episode` (o al revés) → se permite, pero el filtro S/E se relaja; documenta el comportamiento.
- `type` desconocido → tratar como película.

### 5.2 Salida

```kotlin
data class TgResult(
    val chatId: Long,
    val messageId: Long,
    val fileId: Int,
    val fileName: String,
    val sizeBytes: Long,
    val quality: String?,   // "4K", "1080p", ...
    val matchScore: Double, // 0..1
    val chatTitle: String?
)
```

Reglas:

- Ordenado: score ↓, idioma/región ↓, calidad ↓, tamaño ↓.
- Sin duplicados por `fileId`.
- `chatId+messageId` estable; `fileId` solo para descargar.
- `matchScore` es informativo; no lo uses para decidir en la UI salvo para depurar.

---

## 6. Diferencias de reproductor y cuál elegir

| Modelo | Cómo funciona | Ventajas | Inconvenientes | Encaja en |
|---|---|---|---|---|
| **DataSource** (Lite-TG) | Media3 lee del temp de TDLib vía `RandomAccessFile` | Sin sockets ni puerto; menos RAM; seek nativo del extractor | Acoplado a Media3; hay que gestionar cursor/ventana | NuvioTV, ARVIO si usa Media3 para TG |
| **Proxy HTTP** (ARVIO, TeleStremio) | Servidor local sirve Range; el player hace HTTP | Funciona con cualquier player (Media3, mpv, web, VLC); testeable con `curl` | Más RAM; un puerto; hay que parsear Range; riesgo de seguridad si se expone | ARVIO multipantalla, addons, Tizen |

Recomendación:

- Si la app tiene **un solo reproductor Media3** y controla el `MediaSource`: usa **DataSource**.
- Si tiene **varios reproductores** o quiere que la TV/móvil consuman por red: usa **proxy** con Range.
- No mezcles los dos para el mismo flujo: duplica descargas y rompe el single-flight de TDLib.

---

## 7. Checklist de tests

### 7.1 Unitarios (JVM)

- [ ] Parser: película con tags, `S01E01`, `12x09`, `T12E09`, `720p` que no es episodio, `Temporada 24 Capítulo 3`, `305`, sin extensión.
- [ ] Matcher: exacto, diacríticos, extra, saga penalizada, `bestScore`, sinónimos.
- [ ] Región: override de app, país, timezone, no español, prioridad de alternativos.
- [ ] Queries: sin IMDb ≤14, con IMDb ≤18, boosts primero, sin duplicados normalizados, variantes de año/secuela.
- [ ] Decisión: los 8 ejemplos del doc 03.
- [ ] Ranking: desempates por idioma, calidad y tamaño.

### 7.2 Integración (dispositivo)

- [ ] Película con nombre limpio → aparece y reproduce.
- [ ] Película con subtítulo (`Clave (2008)`) → aparece.
- [ ] Secuela (`Dune Parte Dos` buscando `Dune`) → **no** aparece.
- [ ] Serie `S03E05` → aparece el episodio correcto, no el de otra temporada.
- [ ] Serie en carpeta (`3x05.mkv`) → aparece con el fallback.
- [ ] Película buscando `Expediente X` → no aparece `S06E03`.
- [ ] Seek a la mitad y al final.
- [ ] Pausa → salir → volver → resume.
- [ ] Disco casi lleno → no crash, mensaje claro.
- [ ] ABI sin `.so` → Telegram no aparece, app usable.

### 7.3 Regresión

- [ ] Sin cuenta TG, la app funciona igual.
- [ ] Con cuenta TG pero sin resultados, la lista de addons no se bloquea.
- [ ] Los toggles de búsqueda persisten por perfil.
- [ ] Desvincular borra sesión y ficheros.

---

## 8. Trampas concretas al portar

### 8.1 `contains()` no es matching

El matcher de ARVIO hace `normalizedCombined.contains(normalizedTitle)`. Eso acepta:

- `Dune` → `Dune Parte Dos` (falso positivo).
- `It` → `It Follows`, `It Comes at Night` (falso positivo).
- `Up` → cualquier cosa con “up”.

El matcher de Lite-TG exige solape de tokens con penalización. Es la mejora de mayor impacto y la más barata de portar.

### 8.2 El caption no es el nombre

ARVIO combina `fileName + caption` y hace `contains`. Lite-TG también combina, pero luego **parsea y limpia**. Si portas solo el `contains`, los captions largos seguirán dando falsos positivos. Porta el parser.

### 8.3 `fileId` no es identidad

ARVIO usa `fileId` en la URL y en el dedup. El `fileId` de TDLib:

- Cambia entre sesiones.
- Puede cambiar si el fichero se re-sube.
- No distingue dos mensajes con el mismo fichero.

Usa `chatId+messageId` para identidad y `fileId` solo para descargar.

### 8.4 El proxy y el `DownloadFile`

Si el proxy emite `DownloadFile` por cada Range, **cancela la descarga anterior** (TDLib solo permite una por fichero). ARVIO ya lo mitiga con `beginStreamRequest`/`endStreamRequest` y un prefetch, pero revisa que:

- No haya dos requests concurrentes al mismo `fileId` emitiendo `DownloadFile`.
- El `limit` del prefetch no sea menor que el chunk que vas a leer.
- Al cambiar de Range no se reinicie la descarga desde cero.

Lite-TG resuelve esto con un único cursor y `TgDownloadSessionManager`; si portas el proxy, al menos copia la idea de single-flight.

### 8.5 El `repeat` que no rompe

Si portas el fallback, no copies el `repeat(80) { ... return@repeat }` para “parar”. Usa `break`. En Lite-TG es una ineficiencia conocida; no la propagues.

### 8.6 El año es un filtro, no un adorno

ARVIO suma +20 si el año coincide y −10 si no. Lite-TG **rechaza** si difiere en más de 1. Para películas es lo que evita remakes y secuelas. Si tu biblioteca tiene años mal puestos, empieza con ±1 y mídelo; no lo quites sin datos.

### 8.7 Hebreo y español no son excluyentes

ARVIO tiene un mercado hebreo; Lite-TG uno español/LatAm. No elimines el soporte hebreo al portar: añade las queries hebreas como variantes y deja que el scoring decida. El parser de Lite-TG es agnóstico al idioma; solo las palabras de ruido son ES/EN. Para hebreo, añade `NOISE_WORDS` y `ARTICLES` hebreos si hace falta.

### 8.8 TMDB: no confíes en un solo título

ARVIO pide inglés + localizado. Lite-TG añade original, alternativos (hasta 8, ordenados por país) y, si el idioma no es inglés, inglés. En catálogos con títulos comercialmente distintos (`Money Heist` vs `La Casa de Papel`), esos alternativos son la diferencia entre 0 y varios resultados.

---

## 9. Estimación y orden

| Fase | Trabajo | Riesgo |
|---|---|---|
| 0. Ficheros puros + tests | 1–2 h | Bajo |
| 1. Modelo + dedup + chatTitle | 2–4 h | Bajo |
| 2. Decisión pura + tests | 4–8 h | Medio (es el núcleo) |
| 3. Queries + semillas TMDB | 3–6 h | Medio |
| 4. Fallback por canal | 6–10 h | Alto (coste TDLib) |
| 5. Resume estable | 2–4 h | Medio |
| 6. Caché/espacio | 4–8 h | Medio |
| 7. Pruebas en dispositivo | 4–8 h | — |

Orden recomendado: **0 → 1 → 2 → 3 → 5 → 7**. El fallback (4) y la caché avanzada (6) solo si los datos lo justifican.

---

## 10. Casos especiales por plataforma

### 10.1 Android TV / caja de 1 GB

- `libtdjni.so` solo `armeabi-v7a` en este fork. Si el destino es `arm64-v8a`, necesitas otra `.so`.
- Buffers TG de 32 MB y back-buffer de 2 s.
- Evita descargar el fichero completo; usa ventana.
- No actives P2P por inercia: en Lite-TG el flag quedó heredado en `true` y es deuda (ver `01-delta-y-sync-upstream.md` §8.1).

### 10.2 Tizen / web

No hay TDLib nativo. La vía es un **puente externo** (Node.js + `tdl` + `prebuilt-tdlib`) que expone búsqueda y streaming HTTP con Range. La spec completa está en `NuvioTVSmartTG/docs/telegram-tg-spec.md`. El algoritmo de este documento se implementa **en el puente**, no en la TV; la TV solo envía títulos/año/imdb/S/E y recibe resultados.

### 10.3 Addon (Stremio/Nuvio)

Un addon HTTP puede reutilizar el algoritmo y devolver `streams` con URLs al proxy. Ventajas: se integra sin tocar el player. Inconvenientes:

- Necesita un servidor (APK con FGS o un host).
- La URL del addon debe ser accesible desde la TV (IP LAN).
- Sin `idPrefixes` para aceptar `tt…`, `tmdb:…`, etc.
- Token de dispositivo en la URL o cabecera; revocable.

El análisis “addon + APK” y la variante Tizen están en el historial de la sesión; este documento no los repite.

---

## 11. Definición de “port terminado”

- [ ] Los 34 tests puros pasan en el destino.
- [ ] Los 8 ejemplos del doc 03 dan el resultado esperado.
- [ ] La búsqueda no bloquea la lista de fuentes (job/coroutine independiente).
- [ ] Película, serie, carpeta y secuela se comportan como en Lite-TG.
- [ ] Resume usa `chatId+messageId`, no `fileId`.
- [ ] Desvincular borra sesión y ficheros.
- [ ] Sin cuenta TG, la app no cambia.
- [ ] Licencia GPL-3.0 y atribución visibles.
- [ ] Documentación del delta actualizada (este directorio o el equivalente del destino).

---

## 12. Resumen

> **Porta la decisión, no el andamiaje.** El valor de Lite-TG está en cómo convierte nombres sucios en S/E/calidad/año, cómo expande títulos y queries, cómo filtra duro y cómo ordena. El transporte (TDLib, proxy, DataSource) ya existe en ARVIO y en otras apps; reemplazarlo solo añade riesgo.

Si solo puedes hacer una cosa: **sustituye el `contains()` de ARVIO por `TelegramTitleMatcher` + `TelegramMediaParser`**. Es media hora de integración y elimina la mayor fuente de falsos positivos.
