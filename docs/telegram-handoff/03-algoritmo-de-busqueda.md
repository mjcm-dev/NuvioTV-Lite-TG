# 03 — El algoritmo de búsqueda, en profundidad

Este documento describe **exactamente** cómo se decide qué ficheros de Telegram aparecen como fuentes para una película o un episodio. Está pensado para dos usos:

- **Mantener** el algoritmo en este fork sin romperlo por accidente.
- **Reimplementarlo** en otra app (ARVIO, Tizen, un addon, un servidor) sin tener que leer 1.244 líneas de Kotlin.

La implementación vive en:

| Pieza | Fichero |
|---|---|
| Orquestación, queries, filtros, fallback y ranking | `data/repository/TelegramRepositoryImpl.kt` |
| Parseo de nombres y normalización | `core/telegram/TelegramMediaParser.kt` |
| Scoring de título | `core/telegram/TelegramTitleMatcher.kt` |
| Bucket ES/LatAm y prioridad TMDB | `core/telegram/TelegramRegion.kt` |
| Semillas TMDB/meta y mapeo a `Stream` | `data/repository/StreamRepositoryImpl.kt` (bloque TG) |
| Contrato de entrada/salida | `domain/repository/TelegramRepository.kt` |

Todo lo que hay aquí está verificado contra el árbol en la fecha del corte. Si el código cambia, este documento se actualiza en el mismo PR.

---

## 1. Vista de pájaro

```
┌──────────────────────────────────────────────────────────────────┐
│ 1. SEMILLAS (StreamRepositoryImpl.resolveTmdbTitles)             │
│    videoId → imdb → TMDB details (es-ES/es-MX + original + en)   │
│    + alternative titles ordenados por país + meta cacheada        │
│    + meta del addon primario                                      │
│    → titles[1..N], releaseYear, imdbId                            │
└───────────────────────────────┬──────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────┐
│ 2. CANDIDATOS (buildCandidateTitles)                             │
│    cada título → +cabecera, +de-abreviatura, +siglas, +cola       │
│    → dedup por normalizado → take(6)                              │
└───────────────────────────────┬──────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────┐
│ 3. QUERIES (buildSearchQueries)                                  │
│    boosts título×S/E (hasta 9, con imdb) → intercalado por título │
│    → variantes (sin año, sin secuela, tokens, últimos 2)          │
│    → imdb-aware ("query ttXXXX") → dedup → take(14 | 18)          │
└───────────────────────────────┬──────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────┐
│ 4. TDLib (SearchMessages)                                        │
│    por query × {Document, Video}, limit=100, timeout=20 s         │
│    → hasta 40 resultados aceptados                                │
└───────────────────────────────┬──────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────┐
│ 5. POR MENSAJE (addToResultsIfMatch)                             │
│    extrae fichero → extensión/MIME → tamaño mínimo → dedup fileId │
│    → parsea nombre+caption → S/E → año → descarta serie en peli    │
│    → puntúa título → boost imdb / subtítulo / contexto de canal    │
└───────────────────────────────┬──────────────────────────────────┘
                                │
                      ¿0 resultados y es serie con S/E?
                                │ sí
┌───────────────────────────────▼──────────────────────────────────┐
│ 6. FALLBACK POR CANAL (searchFolderContextChats)                 │
│    chats semilla + chats por título → puntuar nombre de canal     │
│    → SearchChatMessages por S/E → GetChatHistory (80×80)          │
│    → reintento relajado si sigue a 0                              │
└───────────────────────────────┬──────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────┐
│ 7. RANKING                                                       │
│    score ↓ → idioma/región ↓ → calidad ↓ → tamaño ↓               │
└──────────────────────────────────────────────────────────────────┘
```

Dos propiedades de diseño que conviene tener presentes:

1. **Todo es heurístico y local.** No hay índice, no hay backend, no hay embeddings. Se lanzan búsquedas de texto contra TDLib y se filtra en cliente.
2. **Los filtros duros van antes que el scoring.** Un fichero con S/E equivocado o un año a ±2 se descarta aunque su título sea perfecto. Esto evita falsos positivos, pero es la causa número uno de “0 resultados” cuando la biblioteca está mal nombrada.

---

## 2. Constantes y umbrales

Todas en `TelegramRepositoryImpl.companion object` salvo donde se indique.

| Constante | Valor | Qué controla |
|---|---:|---|
| `SEARCH_LIMIT` | 100 | Mensajes por query y filtro TDLib. |
| `SEARCH_TIMEOUT_MS` | 20.000 | Timeout de `SearchMessages` / `SearchChatMessages` / `GetChatHistory`. |
| `MIN_FILE_SIZE_BYTES_MOVIE` | 50 MiB | Tamaño mínimo para aceptar una película. |
| `MIN_FILE_SIZE_BYTES_SERIES` | 20 MiB | Tamaño mínimo para aceptar un episodio. |
| `MATCH_THRESHOLD` | 0,70 | Score mínimo de título para aceptar. |
| `MAX_TITLES_QUERIED` | 6 | Títulos candidatos que llegan a queries. |
| `MAX_RESULTS` | 40 | Tope de resultados por búsqueda. |
| `MAX_QUERY_TERMS` | 14 | Queries para películas. |
| `MAX_QUERY_TERMS_WITH_EPISODE` | 18 | Queries para series con S/E. |
| `FOLDER_FALLBACK_CHAT_SEARCH_LIMIT` | 24 | Chats máximos que se escanean en el fallback. |
| `FOLDER_FALLBACK_HISTORY_PAGE_SIZE` | 80 | Mensajes por página de historial. |
| `FOLDER_FALLBACK_HISTORY_PAGES` | 80 | Páginas por chat (máx. 6.400 mensajes). |
| `FOLDER_FALLBACK_CHAT_QUERY_LIMIT` | 80 | Mensajes por `SearchChatMessages`. |
| `FOLDER_FALLBACK_CHAT_TITLE_THRESHOLD` | 0,72 | Score de nombre de canal para el pase estricto. |
| `FOLDER_FALLBACK_RELAXED_CHAT_TITLE_THRESHOLD` | 0,58 | Score mínimo para el pase relajado y para el override duro. |
| `MAX_ALT_TITLES` | 8 | Títulos alternativos TMDB por semilla (`StreamRepositoryImpl`). |
| `MAX_SEASON` | 100 | Temporada máxima parseable (`TelegramMediaParser`). |
| `MAX_EPISODE` | 2000 | Episodio máximo parseable (`TelegramMediaParser`). |

Tablas de filtros:

```kotlin
SEARCH_STOPWORDS = { the,a,an,of,and,to,in,on,for,with,
                     el,la,los,las,un,una,de,del,y,en }

VIDEO_EXTENSIONS = { mkv,mp4,avi,mov,wmv,flv,webm,m4v,mpg,mpeg,m2ts,ts,3gp }

EXCLUDED_NON_VIDEO_EXTENSIONS = { cbz,cbr,cb7,pdf,epub,mobi,azw,azw3,djvu }
```

`SEARCH_STOPWORDS` solo se usa al construir la variante de “tokens significativos” de la query. `NOISE_WORDS` y `ARTICLES` del parser son listas distintas y se usan al limpiar títulos.

---

## 3. Semillas: de `videoId` a títulos, año e IMDb

Función: `StreamRepositoryImpl.resolveTmdbTitles(type, videoId)`.

### 3.1 Entradas

- `type`: `"movie"` o `"series"`.
- `videoId`: normalmente `tt1234567`, `tmdb:603`, `tmdb:1399:3:5`, o un id de addon.

### 3.2 Cascada

```
imdbIdFromVideoId = regex tt\d{7,9} sobre videoId
metaLookupId      = imdbIdFromVideoId ?: videoId
region            = resolveSpanishRegion(...)          // SPAIN | LATAM | OTHER
i18nEnabled       = series ? seriesI18nEnabled : moviesI18nEnabled
```

**Si `i18nEnabled == false`** (`metaOnlySeed`):

1. `metaRepository.getCachedMeta(type, metaLookupId)`.
2. Si no hay, `metaRepository.getMetaFromPrimaryAddon(type, metaLookupId).first()`.
3. `titles = [name]`, `year = releaseInfo.take(4)` si cae en 1900..2100, `imdb = imdbIdFromVideoId`.
4. No se llama a TMDB. Es el modo “como NuvioTV”.

**Si `i18nEnabled == true`:**

1. `preferredLanguage = region.tmdbLanguageTag() ?: preferredTmdbLanguageTag()`
   - `SPAIN → "es-ES"`, `LATAM → "es-MX"`, `OTHER → locale del sistema` (p. ej. `en-US`).
2. `altCountryPriority = region.alternativeCountryPriority(country)`:
   - `SPAIN → [ES, US, GB, MX, <país>]`
   - `LATAM → [<país>, MX, US, GB, ES]`
   - `OTHER → [<país>, US, GB, ES, MX]`
3. `tmdbId = tmdbService.ensureTmdbId(metaLookupId, type)` → `resolveTmdbSeed(...)`.
4. Si hay `imdbId`, `tmdbApi.findByExternalId(imdbId)` → primer `movieResults`/`tvResults` → `resolveTmdbSeed(...)`. Es el puente para ids nuevos que `ensureTmdbId` no resuelve.
5. `metaRepository.getCachedMeta(...)` → `titlesFromMeta`.
6. `metaRepository.getMetaFromPrimaryAddon(...).first()` → `titlesFromMeta`.
7. Si `preferredLanguage != "en-US"`, `resolveTmdbSeed(..., "en-US")` y se añaden sus títulos.
8. Dedup por `lowercase(Locale.US)`, se devuelve `TelegramSearchSeed(titles, releaseYear, imdbId)`.

### 3.3 `resolveTmdbSeed`

Orden de idiomas: `[preferredLanguage, "en-US" (si distinto), null]`. Para cada uno:

- `getMovieDetails` / `getTvDetails` → `title`/`name` + `originalTitle`/`originalName`.
- El año se toma del **primer** idioma que responda (`releaseDate`/`firstAirDate` → 4 primeros dígitos).

Después:

- `getMovieAlternativeTitles` / `getTvAlternativeTitles`.
- Se concatenan `movieTitles` + `tvTitles`.
- Se ordenan por `countryPriority.indexOf(country)` (los no listados van al final) y, a igualdad, por longitud del título (los cortos primero).
- Dedup por minúsculas y `take(8)`.
- `getMovieExternalIds` / `getTvExternalIds` → `imdb_id` si empieza por `tt`.

Consecuencia práctica: la lista de títulos mezcla **localizado + original + alternativos + inglés**. El algoritmo de queries no sabe cuál es “el bueno”; los trata a todos y el scoring decide.

### 3.4 Errores y degradación

- Cualquier llamada TMDB va en `runCatching`. Un fallo no rompe la búsqueda: se pierde esa fuente de títulos.
- Si al final `finalTitles.isEmpty()` → `null` → el job TG loguea `TELEGRAM_GATE: no TMDB titles` y no busca.
- No hay caché propia de semillas: se repite por cada apertura de la pantalla de fuentes. TMDB y la meta cacheada absorben la mayor parte.

---

## 4. Expansión de títulos candidatos

Función: `buildCandidateTitles(titles)` + el `take(6)` de `searchStreams`.

Se aplican cuatro transformaciones **en cascada**, cada una añadiendo su variante al lado de la original:

```
titles
  └─ flatMap { [t, subtitleHeadVariant(t)] }
       └─ flatMap { [t, deabbreviateTitle(t)] }
            └─ flatMap { [t, titleAcronym(t) si len >= 3] }
                 └─ flatMap { [t, subtitleTailVariant(t)] }
                      └─ filter(notBlank)
                      └─ distinctBy(normalizeForMatch)
                      └─ take(6)
```

### 4.1 Qué hace cada transformación

| Transformación | Entrada → salida | Regla |
|---|---|---|
| `subtitleHeadVariant` | `"Expediente X: Creer es la clave"` → `"Expediente X"` | Corta por `:`, `–`, `—` o ` - `. Exige ≥2 tokens significativos en la cabecera. No parte `Spider-Man`. |
| `deabbreviateTitle` | `"Muertos S.L."` → `"Muertos SL"` | Elimina puntos entre letras y el punto final. Devuelve `null` si no cambia. |
| `titleAcronym` | `"Men in Black"` → `"MIB"` | Iniciales de tokens alfanuméricos, 2–8 letras, se descarta si es igual al título. **Solo se usa si ≥3 letras.** |
| `subtitleTailVariant` | `"Expediente X: Creer es la clave"` → `"Creer es la clave"` | Última parte tras el separador. Exige ≥2 tokens significativos. |

Los acrónimos de 2 letras se descartan a propósito: llenan TDLib de ruido y coinciden con nombres cortos no relacionados. Los de 3+ sí se aceptan porque hay ficheros que solo llevan las siglas (`MIB.mkv`).

### 4.2 El problema del `take(6)`

La expansión es **por título y contigua**: el `flatMap` procesa el título 1 entero, con todas sus variantes, y solo después pasa al título 2. El `distinctBy` conserva la primera aparición. Después `searchStreams` hace `take(6)` **sobre la lista de variantes**, no sobre la lista de títulos originales.

Ejemplo real:

```
semilla = ["La Casa de Papel", "Money Heist"]

tras las 4 transformaciones (sin duplicados):
  "La Casa de Papel"     // original
  "LCDP"                 // siglas (4 letras)
  "Money Heist"          // original 2

take(6) → las 3 pasan.
```

Un título con cabecera + acrónimo + de-abreviatura + cola sí puede llenar el cupo:

```
semilla = ["Expediente X: Creer es la clave", "The X-Files"]

variantes del título 1:
  "Expediente X: Creer es la clave"
  "Expediente X"            // cabecera
  "EXCECL"                  // siglas
  "Creer es la clave"       // cola
  // + de-abreviatura si el título lleva puntos

variantes del título 2:
  "The X-Files"
  "TXF"                     // siglas
```

Con `take(6)` el título 2 puede quedar fuera o entrar solo parcialmente, y **el título en inglés es precisamente el que suele encontrar los ficheros**. Cuanto más rica es la semilla TMDB (localizado + original + alternativos + inglés), más probable es que las variantes del primer título monopolicen los 6 slots.

Consecuencias prácticas:

- `buildEpisodeBoostQueries` usa `candidateTitles.take(3)`: si el título 1 generó 3+ variantes, **todos los boosts son del título 1** y el título inglés no recibe boost de episodio.
- `buildInterleavedQueries` intercala las variantes que quedan, pero ya no puede recuperar los títulos descartados por el `take(6)`.
- El `imdbSolo` final puede quedar fuera del `take(14|18)` porque los boosts ocupan los primeros puestos.

**Si añades una variante nueva, mide el recall de los títulos 4–6 antes de mergear.** Está documentado también en `01-delta-y-sync-upstream.md` §8.4.

---

## 5. Generación de queries

Función: `buildSearchQueries(candidateTitles, imdbId, season, episode, localizedSeriesPatterns)`.

### 5.1 Términos de episodio

`buildEpisodeTerms(season, episode, localized)`:

| Término | Ejemplo (S3E5) | ¿Localizado? |
|---|---|---|
| `S03E05` | `S03E05` | Siempre |
| `S3E5` | `S3E5` | Siempre |
| `3x05` | `3x05` | Siempre |
| `03x05` | `03x05` | Siempre |
| `E05` | `E05` | Siempre |
| `Ep 5` | `Ep 5` | Solo si `seriesI18nEnabled` |
| `Cap 5` | `Cap 5` | Solo si `seriesI18nEnabled` |

Si falta temporada o episodio, la lista está vacía y no hay boosts.

### 5.2 Boosts título × episodio

`buildEpisodeBoostQueries`:

```
titleSeeds   = candidateTitles.take(3)
episodeSeeds = episodeTerms.take(3)
para cada (título, término):
    query = "título término"
    si hay imdb: query += " ttXXXX"
```

Máximo 3×3×2 = 18 queries. **Van las primeras** en la lista final. Son las que tienen más probabilidad de encontrar el episodio exacto, y el tope de 40 resultados hace que el orden importe.

Ojo: `titleSeeds` son los **tres primeros candidatos**, y como `candidateTitles` ya viene truncado y agrupado por título (§4.2), pueden ser tres variantes del mismo título. No es “los tres mejores títulos”.

### 5.3 Variantes por título

`queryVariants(rawTitle, episodeTerms)` construye un `LinkedHashSet` en este orden:

1. `base` (el título tal cual).
2. `titleAcronym(base)` si ≥3 letras.
3. `withoutYear`: base sin `19xx`/`20xx`.
4. `withoutSequelMarker`: `withoutYear` sin un sufijo `N`, `part N` o número romano final.
5. Si `normalizeForMatch(withoutSequelMarker)` deja ≥2 tokens de longitud >2 y que no sean stopwords:
   - todos los tokens unidos;
   - los **dos últimos** tokens unidos.
6. Si hay términos de episodio: para las **dos primeras** variantes × los **tres primeros** términos → `"variante término"`.

Nota: el paso 5 usa `normalizeForMatch`, así que pierde diacríticos y puntuación. Es la variante que salva títulos con artículos o coletillas (`"La que se avecina"` → `"que se avecina"`).

### 5.4 Intercalado

`buildInterleavedQueries(perTitleVariants, maxQueries)` hace round-robin:

```
ronda 0: variante[0] de cada título
ronda 1: variante[1] de cada título
...
hasta maxQueries o hasta que una ronda no añada nada
```

Objetivo: que todos los títulos aporten su mejor query antes de que un título prolífico monopolice la lista. El dedup interno es por **string exacto**; después el llamador vuelve a deduplicar por `normalizeForMatch`.

### 5.5 Ensamblado final

**Sin IMDb válido** (`tt\d{7,9}`):

```
(episodeBoostQueries + interleaved)
    .distinctBy(normalizeForMatch)
    .take(14)
```

**Con IMDb válido:**

```
perTitleVariants → para cada variante: ["$variante $imdb", "$variante"]

(episodeBoostQueries + interleaved + imdbSolo)
    .distinctBy(normalizeForMatch)
    .take(14 | 18)
```

`imdbSolo` (`tt1234567` a secas) va **al final** y suele quedar fuera del `take` cuando hay muchos boosts. Es intencional: una query de solo IMDb devuelve cualquier fichero etiquetado con ese id, y eso se acepta con boost 0,85, así que no conviene que domine el orden.

### 5.6 Qué NO se genera

- No se buscan años (`"Dune 2021"` no es query; el año solo se usa como filtro).
- No se buscan calidades ni códecs.
- No se buscan nombres de canal en la fase principal (eso es el fallback).
- No se busca en idiomas distintos de los que dio la semilla.

---

## 6. Búsqueda global en TDLib

```kotlin
queryLoop@ for (title in queryTerms) {
    if (results.size >= MAX_RESULTS) break
    for (filter in [Document, Video]) {
        SearchMessages(query = title, offset = "", limit = 100, filter = filter)
        // timeout 20 s
        for (message in found.messages) {
            totalFound++
            when (addToResultsIfMatch(...)) { ... }
        }
    }
}
```

Detalles que importan:

- **Dos filtros por query.** Un mismo fichero puede aparecer en ambos; `seenFileIds` lo deduplica. `totalFound` sí se infla (cuenta mensajes, no ficheros únicos).
- **Corte duro a 40 aceptados.** Si se llega, se abandona el bucle de queries (`break@queryLoop`). Las queries peor ordenadas nunca se ejecutan.
- **Un fallo de TDLib no aborta.** `runCatching { ... }.getOrNull()`; se loguea `Search failed for "..."` y se sigue.
- **`offset = ""`**: sin paginación. Solo los primeros 100 por query y filtro.
- El coste es `≤ 18 queries × 2 filtros = 36` llamadas, en serie. Con 20 s de timeout cada una, el peor caso teórico es muy alto; en la práctica cada llamada tarda bastante menos.

---

## 7. Por mensaje: extracción y filtros duros

`addToResultsIfMatch` es el corazón. Orden exacto:

### 7.1 Extraer fichero (`extractFile`)

| Contenido | Nombre | Fichero | MIME | Validación extra |
|---|---|---|---|---|
| `MessageDocument` | `document.fileName` | `document.document` | `document.mimeType` | `isPlayableVideoDocument` |
| `MessageVideo` | `video.fileName` | `video.video` | — | Ninguna |
| Otro | — | — | — | `null` |

- Si `fileName` está vacío → `null`.
- `size = file.size` si >0, si no `file.expectedSize`; si ≤0 → `null`.
- `null` se contabiliza como `REJECTED_SIZE`. Es decir, la categoría “size” del log también incluye mensajes que no son vídeo.

### 7.2 `isPlayableVideoDocument`

```
ext = extensión en minúsculas
si ext != "":
    si ext ∈ EXCLUDED_NON_VIDEO_EXTENSIONS → false
    si ext ∈ VIDEO_EXTENSIONS            → true
mime = mimeType en minúsculas
si mime empieza por "video/"      → true
si mime empieza por "application/" → false (y log)
si no                              → false
```

Los cómics/PDF/EPUB se rechazan explícitamente porque los canales suelen mezclar formatos.

### 7.3 Tamaño mínimo

| Tipo | Mínimo |
|---|---:|
| Película | 50 MiB |
| Serie | 20 MiB |

Un “episodio” de 15 MiB se descarta: casi siempre es un sample, un trailer o un archivo equivocado.

### 7.4 Dedup

`seenFileIds.add(fileId)`. Si ya estaba → `DUPLICATE`. El `fileId` de TDLib es único por fichero dentro de la cuenta, así que sirve para deduplicar entre queries y filtros.

### 7.5 Texto a parsear

`buildMatchText`:

```
caption = caption del documento o del vídeo
si fileName vacío y caption no  → caption
si ambos                        → "fileName caption"
si no                           → fileName
```

**Riesgo conocido:** el caption se concatena al nombre y se parsea como si fuera parte del título. Un caption largo (“Película completa en HD, audio latino, únete al canal…”) añade tokens al `cleanTitle` y activa la penalización por tokens extra del matcher. En canales con captions verborreicos esto puede tumbar el score por debajo de 0,70. Si ves `TITLE_REJECT_SAMPLE` con `clean=` lleno de texto de caption, ya sabes por qué.

---

## 8. Decisión de match

### 8.1 Parseo

`TelegramMediaParser.parse(matchText, localizedSeriesPatterns)`.

Preparación: quita la extensión (todo tras el último `.`), cambia `_` y `.` por espacios.

Patrones de temporada/episodio, **en orden, gana el primero**:

1. `S(\d{1,2})[\s._-]?E(\d{1,4})` (numérico, siempre).
2. `(\d{1,2})[xX](\d{1,4})` (numérico, siempre; evita `1920x1080` y `720p`).
3. `Temporada\s+(\d{1,3}) … (Capítulo|Episodio|Ep|Cap)\s*(\d{1,4})` (solo localizado).
4. `T(\d{1,2})[\s._-]*E(\d{1,4})` (solo localizado).

Si no hay S/E completo, se prueban patrones de **solo episodio**:

- Localizado: `(E|Ep|Episodio|Cap|Capitulo|Capítulo)[\s._-]{0,3}(\d{1,4})`.
- Numérico: `E[\s._-]{0,3}(\d{1,4})`.

Si el patrón empieza en la posición 0, el título se toma de lo que hay **después**; si no, de lo que hay **antes**. Si el resultado queda vacío, se usa el nombre completo.

Calidad:

- `(2160|1080|720|480|360)[pi]` en el título, luego en el nombre completo.
- Si no, la palabra `4k` → `"4K"`.
- `2160p`/`2160i` se normalizan a `"4K"`.

Año: **última** coincidencia de `19xx`/`20xx` en el título.

`stripNoise`:

1. Elimina contenido entre paréntesis/corchetes/llaves (no anidado, una línea).
2. Elimina la última aparición del año.
3. Elimina la primera aparición de calidad.
4. Cambia guiones por espacios.
5. Trocea por espacios, recorta puntuación, y descarta tokens: vacíos, >30 chars, sin letras ni dígitos, o en `NOISE_WORDS`.
6. Conserva **dígitos sueltos** (son números de secuela: `Prada 2`, `Rocky 2`).
7. Si queda vacío, cae al nombre sin extensión con `_`/`.` → espacio.

`normalizeForMatch`: minúsculas → NFD → quita marcas diacríticas → todo lo que no sea `[a-z0-9]` a espacio → trim. Es la base de todas las comparaciones.

`matchTokens`: normaliza y descarta `ARTICLES` y `NOISE_WORDS`. Es lo que ve el matcher.

### 8.2 Inferencias de S/E

Tres fuentes, en este orden de preferencia:

```
effectiveSeason  = parsed.season ?: (compactSeasonEpisode si fallback y hay season)
effectiveEpisode = parsed.episode ?: inferEpisodeFromBareNumber ?: compactSeasonEpisode
```

**`inferEpisodeFromBareNumber(matchText)`**:

- Toma el nombre sin extensión, `_`/`.` → espacio.
- Si **empieza** por 1–3 dígitos (con cero inicial opcional) y le sigue un no-dígito o el final → ese número, si está en 1..200.
- Si no, recoge **todos** los números 1..200 del texto; si hay **exactamente uno**, lo devuelve.
- Si hay varios, `null` (ambigüedad).

Ejemplos: `05.mkv` → 5; `Cap 7.mkv` → 7 (vía parser de solo episodio); `1080p.mkv` → null (1080 > 200); `2 Fast 2 Furious.mkv` → null (varios números).

**`inferEpisodeFromCompactSeasonToken`** (solo en fallback y con `season != null`):

- Tokens de 3–4 dígitos.
- 3 dígitos que empiezan por la temporada (`305`, temporada 3) → últimos 2.
- 4 dígitos que empiezan por la temporada a 2 dígitos (`0305`) → últimos 2.
- Exactamente un candidato o `null`.

Es lo que permite `305.mkv` dentro de una carpeta de la temporada 3.

### 8.3 Tokens de temporada solicitada

`containsRequestedSeasonToken(fileName, season, localized)` busca en el texto normalizado:

- `s3`, `s03`, `t3`, `t03`
- `3xNN`, `03xNN`
- `temporada 3`, `season 3` (solo localizado)

`containsExactSeasonEpisodeToken` busca:

- `3x05`, `3x5`
- `s03e05`, `s3e5`
- `t03e05` (solo localizado)

### 8.4 Override duro del fallback

Antes de cualquier otra comprobación de serie:

```kotlin
if (fromFolderFallback &&
    season != null && episode != null &&
    hasExactRequestedToken &&
    (fallbackChatTitleScore ?: 0.0) >= 0.58) {
    return acceptResult(score = 0.70)
}
```

Es la válvula de escape para carpetas tipo `La Casa de Papel/3x05.mkv`, donde el nombre del fichero no contiene el título. Acepta con score 0,70 sin mirar el título del fichero, porque el canal ya se puntuó y el S/E es exacto.

### 8.5 Filtros de serie

```
si season != null y effectiveSeason == null:
    canRelaxSeason = fromFolderFallback
                     && (hasRequestedSeasonToken || hasExactRequestedToken)
                     && episode != null
                     && effectiveEpisode != null
                     && effectiveEpisode == episode
    si !canRelaxSeason → REJECTED_SEASON_EPISODE("missing-season")

si episode != null y effectiveEpisode == null → REJECTED_SEASON_EPISODE("missing-episode")
si effectiveSeason != season                  → REJECTED_SEASON_EPISODE("season-mismatch")
si effectiveEpisode != episode                → REJECTED_SEASON_EPISODE("episode-mismatch")
```

`canRelaxSeason` permite aceptar un fichero sin temporada parseada cuando en el nombre sí aparece el token de temporada y el episodio coincide. Es habitual en `S03E05` mal formado o en `Temporada 3 - 05`.

### 8.6 Filtros de película

```
si parsed.year != null y releaseYear != null y |parsed.year - releaseYear| > 1:
    → REJECTED_TITLE

si discardSeriesInMovies y (parsed.season != null || parsed.episode != null):
    → REJECTED_SERIES
```

Detalles:

- El año tolera ±1 por fechas de estreno por país.
- `discardSeriesInMovies` (default `true`) detecta S/E con **todos** los patrones, independientemente del toggle de i18n de series: se trata de qué **es** el fichero, no de cómo se buscan las series.
- Solo mira `parsed`, no las inferencias. Un `05.mkv` no se detecta como episodio aquí (pero tampoco se aceptaría como película por otros filtros).

### 8.7 Aceptación por título

```
score = TelegramTitleMatcher.bestScore(titles, parsed.cleanTitle)
titleAccepted = isImdbOnlyQuery || hasImdbTag || score >= 0.70
```

- `isImdbOnlyQuery`: la query que trajo el mensaje era exactamente `ttXXXX` (la última query).
- `hasImdbTag`: el nombre normalizado contiene el IMDb id.

Si no se acepta:

- **Película:** `isSingleTokenSubtitleHit` (ver §9.4). Si no, se intenta contexto de canal.
- **Serie:** contexto de canal.

### 8.8 Contexto de canal

```
canUseChannelContext = allowChannelContextSeriesMatch
                       && type == series
                       && (season != null || episode != null)
                       && (effectiveSeason != null || effectiveEpisode != null)
```

Si no se puede → `REJECTED_TITLE`.

Si se puede:

```
chatScore = bestScore(titles, chatTitle(chatId))
si chatScore < 0.70 → REJECTED_TITLE
si no → se acepta, con channelContextScore = chatScore
```

Esto permite canales llamados como la serie cuyos ficheros solo llevan `S03E05` o `Episodio 5`. **No** se aplica a películas.

### 8.9 `acceptResult` y boosts

| Situación | `matchScore` |
|---|---|
| `hasImdbTag` | `max(score, 0.95)` |
| `isImdbOnlyQuery` | `max(score, 0.85)` |
| `channelContextScore > 0` | `max(score, max(channelContextScore × 0.92, 0.70))` |
| Resto (incluye override de fallback y subtítulo de un token) | `score` (0,70 en los overrides) |

Además copia `quality` del parseo.

---

## 9. El matcher, con matemáticas

`TelegramTitleMatcher.score(expectedTitle, candidateCleanTitle)`:

```
expected  = matchTokens(expectedTitle)       // sin artículos ni ruido
candidate = matchTokens(candidateCleanTitle)

si alguno vacío → 0.0

expectedSet, candidateSet
overlap = |{t ∈ expectedSet : t ∈ candidateSet
                            o algún sinónimo ES/EN de t ∈ candidateSet}|
          / |expectedSet|

lev = 1 - levenshtein(expected.join(" "), candidate.join(" "))
base = max(overlap × 1.0, lev × 0.9)

extra   = |candidateSet - expectedSet|
penalty = sqrt(|expectedSet| / (|expectedSet| + extra))

score = clamp(base × penalty, 0, 1)
```

`bestScore(titles, candidate)` = máximo `score` sobre todos los títulos no vacíos.

### 9.1 Sinónimos

```
master ↔ maestro, masters
masters ↔ master, maestros
universe ↔ universo
universo ↔ universe
man ↔ hombre
woman ↔ mujer
day ↔ dia
night ↔ noche
death ↔ muerte
truth ↔ verdad
```

Son unilaterales en el mapa, pero `tokenOverlapScore` solo consulta el sinónimo del token **esperado**. Con `universe`/`universo` funciona en ambos sentidos porque ambas entradas existen.

### 9.2 Por qué el peso de Levenshtein es 0,9

El solape de tokens es la señal fuerte (título contenido). Levenshtein ayuda con erratas y variantes ortográficas, pero puede dar scores altos a cadenas cortas parecidas. Ponderarlo a 0,9 evita que gane a un solape perfecto.

### 9.3 La penalización

`sqrt(expected / (expected + extra))` castiga títulos de fichero con muchos tokens ajenos. Ejemplos con `expected = {dune}`:

| Candidato | extra | penalty | score |
|---|---:|---:|---:|
| `Dune` | 0 | 1,000 | **1,000** |
| `Dune Parte Dos` | 2 | 0,577 | **0,577** |
| `Dune 2021 1080p` (tras parseo: `Dune`) | 0 | 1,000 | **1,000** |

Es lo que impide que `Dune Parte Dos` se acepte como `Dune`. Y es lo que hace que el parseo (que elimina año/calidad/audio) sea crítico: sin él, todos los scores caerían.

Con `expected` de 4 tokens y 2 extra: `sqrt(4/6) = 0,816`. Un solape perfecto sigue pasando el 0,70.

### 9.4 El caso del subtítulo de un token

Problema: `"Expediente X: Creer es la clave"` (4 tokens) contra un fichero llamado `Clave (2008)`. Solape 1/4 = 0,25; Levenshtein muy bajo; penalización 1. Score ≈ 0,25. Imposible.

Solución: `isSingleTokenSubtitleHit`:

```
si no es película → false
si parsedYear == null o releaseYear == null → false
tokens = matchTokens(cleanTitle)
si tokens.size != 1 → false
si tokens[0].length < 4 → false
si tokens[0] ∈ matchTokens(algún título) → true
```

Si es `true`, `effectiveScore = max(score, 0.70)`. Es una aceptación de precisión, no de recall: exige que el año coincida (±1, ya validado antes) y que el token sea discriminativo (≥4 letras).

### 9.5 Lo que el matcher no hace

- No compara contra el **nombre del canal**; eso es `bestScore(titles, chatTitle)` en el contexto de canal, misma función pero otra entrada.
- No usa embeddings ni fuzzy por fonética.
- No distingue mayúsculas ni acentos (todo pasa por `matchTokens`).
- No conoce el año ni el S/E; eso se filtra antes.

---

## 10. Fallback por canal/carpeta

### 10.1 Cuándo se activa

```kotlin
if (results.isEmpty() &&
    allowChannelContextSeriesMatch &&
    type == "series" &&
    (season != null || episode != null)) { ... }
```

Condiciones duras:

- **Cero** resultados. Si la fase principal aceptó uno solo (aunque sea malo), no hay fallback.
- Es una serie.
- Hay temporada o episodio.
- El toggle `allow_channel_context_series_match` está ON.

### 10.2 Semillas de chats

```
seedChatIds = chats donde la fase principal rechazó por S/E
              (solo REJECTED_SEASON_EPISODE, máx. 24)

foundChatIds = findCandidateChatsByTitle(titles)
```

`findCandidateChatsByTitle`:

1. Para cada título y su forma normalizada (longitud ≥3, máx. 6):
   - `SearchChats(query, limit=24, timeout=8 s)`.
2. Recoge ids hasta 24.
3. Puntúa cada nombre de canal con `bestScore(titles, chatTitle)`.
4. Ordena descendente y devuelve hasta 24.

La intuición de las semillas es buena: un canal que devolvió el episodio equivocado es casi seguro un canal de la serie. Por eso se reutiliza aunque su nombre no puntúe.

### 10.3 Selección de canales

```
scoredCandidateChats = chats con nombre no vacío, puntuados y ordenados

strict = chats con score >= 0.72
primary = strict si no está vacío, si no chats con score >= 0.58
si primary vacío → no hay fallback
```

### 10.4 Escaneo de un canal

Para cada chat, en orden de score:

**A. Búsqueda dirigida** (`SearchChatMessages`)

Términos (`buildChatEpisodeSearchTerms`):

```
{season}x{episode2}
{season}x{episode}
S{season2}E{episode2}
S{season}E{episode}
T{season2}E{episode2}   // solo localizado
```

Para cada término × `{Document, Video}`: `query = término`, `limit = 80`, `timeout = 20 s`, `fromMessageId = 0`.

**B. Historial completo** (`GetChatHistory`)

Hasta 80 páginas × 80 mensajes = 6.400 mensajes por chat, avanzando `fromMessageId` con el último id de cada página.

**Cuidado con un detalle de implementación:** el bucle usa `repeat(80)` con `return@repeat` para los casos “sin mensajes” y “tope alcanzado”. En Kotlin eso **continúa** la iteración, no la rompe. Si una página viene vacía, se repiten hasta 80 peticiones con el mismo `fromMessageId`. Es una ineficiencia conocida (no un fallo funcional). Si lo portas, usa `break`.

### 10.5 Puntuación en fallback

Cada mensaje pasa por `addToResultsIfMatch` con:

- `fromFolderFallback = true`
- `queryTerm = chatTitle`
- `fallbackSearchTerm = término de episodio` (o el título del canal en el historial)
- `fallbackChatTitleScore = score del canal`

Con `fromFolderFallback = true` se habilitan:

- El override duro de §8.4.
- `inferEpisodeFromCompactSeasonToken` (`305` → S3E5).
- `canRelaxSeason`.
- Las muestras `SE_REJECT_SAMPLE`.

### 10.6 Reintento relajado

Si tras el pase `primary` sigue habiendo 0 resultados:

```
retryChats = chats con score >= 0.58 que no se hayan escaneado, máx. 24
```

Se escanean igual y se suman las estadísticas. Si tampoco, se devuelve 0.

### 10.7 Coste

El fallback puede ser caro: 24 chats × (5 términos × 2 filtros + 80 páginas de historial). En la práctica la mayoría de canales se resuelven en la búsqueda dirigida y el historial se corta cuando encuentra. Pero en un canal enorme y sin coincidencias, se pueden hacer cientos de peticiones. Es la razón de que solo se active con 0 resultados.

---

## 11. Ranking final

```kotlin
results.sortedWith(
    compareByDescending<TelegramStreamResult> { it.matchScore }
        .thenByDescending { languagePriorityScore(it.fileName, preferredLanguage, region) }
        .thenByDescending { qualityRank(it.quality) }
        .thenByDescending { it.sizeBytes }
)
```

`sortedWith` en Kotlin es **estable**: a igualdad de los cuatro criterios se conserva el orden de inserción (que depende del orden de queries).

### 11.1 Idioma y región

`preferredLanguage` = `locale.language` de la configuración (no el tag completo).

Detección sobre el nombre normalizado:

| Señal | Términos |
|---|---|
| `hasSpanish` | `castellano`, `espanol`, `spanish`, `latino` |
| `hasCastilian` | `castellano`, `espana`, `espanol espana` |
| `hasLatam` | `latino`, `latam` |
| `hasEnglish` | `english`, `ingles` |
| `isDual` | `dual`, `multi audio`, `multiaudio` |

Puntuación:

**UI en español (`es`):**

| Condición | Puntos |
|---|---:|
| Región LATAM y `hasLatam` | 40 |
| Región LATAM y `hasSpanish` | 34 |
| Región LATAM y `hasCastilian` | 30 |
| `hasCastilian` (SPAIN/OTHER) | 40 |
| `hasSpanish` | 34 |
| `hasLatam` | 30 |
| `isDual && (hasSpanish || hasEnglish)` | 26 |
| `isDual` | 22 |
| `hasEnglish` | 10 |
| resto | 0 |

**UI en inglés (`en`):**

| Condición | Puntos |
|---|---:|
| `hasEnglish` | 40 |
| `isDual && hasEnglish` | 30 |
| `isDual` | 20 |
| `hasSpanish` | 8 |
| resto | 0 |

**Otro idioma:** `isDual` 24; `hasEnglish || hasSpanish` 16; resto 0.

La región **solo ordena**, nunca excluye. Los términos de ambos lados se buscan siempre.

### 11.2 Calidad

| Texto | Rank |
|---|---:|
| `4k`, `2160` | 2160 |
| `1080` | 1080 |
| `720` | 720 |
| `480` | 480 |
| `360` | 360 |
| desconocida | -1 |

`parseQualityValue` (mapeo a `Stream.qualityValue`) añade `800` entre 1080 y 720.

### 11.3 Tamaño

Desempate final: a igualdad de todo, gana el fichero más grande. Es una proxy razonable de mejor calidad cuando el nombre no la declara.

---

## 12. Ejemplos resueltos

### 12.1 Película con nombre limpio

```
Semilla: "Dune", año 2021, imdb tt1160419
Fichero: Dune.2021.1080p.WEB-DL.Dual.Latino.Castellano.mkv
```

- Query: `Dune`, `Dune tt1160419`, `Dune 2021`, `Dune 1080p…` (variantes).
- Parse: `cleanTitle="Dune"`, `year=2021`, `quality="1080p"`, S/E null.
- Año: `|2021-2021| = 0` → pasa.
- Título: `bestScore(["Dune", ...], "Dune") = 1.0` → acepta.
- `matchScore = 1.0`, `languagePriority` (es, SPAIN, castellano) = 40, `qualityRank = 1080`.

### 12.2 Serie con S/E correcto

```
Semilla: "La Casa de Papel", S3E5
Fichero: La Casa de Papel S03E05 1080p NF WEB-DL x264.mkv
```

- Parse: `cleanTitle="La Casa de Papel"`, `season=3`, `episode=5`, `quality="1080p"`.
- Filtros: temporada y episodio coinciden.
- Título: tokens esperados `{casa, papel}` (la/de son artículos), candidato igual → 1.0.
- Acepta con `matchScore=1.0`.

### 12.3 Serie con nombre de episodio en el fichero

```
Semilla: "The Last of Us", S1E3
Fichero: The.Last.of.Us.S01E03.Long.Long.Time.1080p.mkv
```

- Parse: `season=1`, `episode=3`, `cleanTitle="The Last of Us Long Long Time"` (el parser corta en `S01E03`, así que en realidad `cleanTitle="The Last of Us"`).
- Esperados `{last, us}` (the/of son artículos), candidato `{last, us}` → 1.0.
- Acepta.

### 12.4 Secuela que NO debe colar

```
Semilla: "Dune", año 2021
Fichero: Dune.Parte.Dos.2024.2160p.mkv
```

- Parse: `cleanTitle="Dune Parte Dos"`, `year=2024`, `quality="4K"`.
- Año: `|2024-2021| = 3 > 1` → `REJECTED_TITLE`. (El año lo pilla antes que el título.)
- Si el año fuera 2021 por error: score `sqrt(1/3)=0,577 < 0,70` → rechazo por título.

### 12.5 Subtítulo de un token

```
Semilla: "Expediente X: Creer es la clave", año 2008
Fichero: Clave.(2008).mkv
```

- Parse: `cleanTitle="Clave"`, `year=2008`.
- Año OK, pero score 0,25 por solape 1/4.
- `isSingleTokenSubtitleHit`: 1 token, `clave` (5 letras) está en los tokens del título, años presentes → `effectiveScore = 0.70`.
- Acepta con 0,70.

### 12.6 Serie en carpeta, fichero sin título

```
Semilla: "La Casa de Papel", S3E5
Canal: "La Casa de Papel"
Fichero: 3x05.mkv
```

- Fase principal: `SearchMessages("La Casa de Papel S03E05")` no devuelve `3x05.mkv` (no contiene el título) → 0 resultados.
- Fallback: `SearchChats("La Casa de Papel")` → canal; `bestScore` = 1.0 ≥ 0.72 → estricto.
- `SearchChatMessages(chat, "3x05")` → mensaje.
- Parse: `season=3`, `episode=5`, `cleanTitle="3x05"` (sin título).
- `hasExactRequestedToken` = true; `chatScore=1.0 ≥ 0.58` → override duro → acepta con 0,70.

### 12.7 Serie en carpeta con token compacto

```
Canal: "La Casa de Papel"
Fichero: 305.mkv
```

- Parse: sin S/E (no hay `x` ni `S…E…`); `inferEpisodeFromBareNumber("305.mkv")` → 305 fuera de 1..200 → null.
- Fallback: `inferEpisodeFromCompactSeasonToken` → token `305`, temporada 3 → episodio 5; `effectiveSeason=3`, `effectiveEpisode=5`.
- `hasRequestedSeasonToken` incluye `compact != null` → true.
- Override duro → acepta.

### 12.8 Película con fichero de serie (descartado)

```
Semilla: "Expediente X" (película), año 1998
Fichero: Expediente.X.S06E03.1080p.mkv
```

- Parse: `season=6`, `episode=3`, `quality="1080p"`.
- `discardSeriesInMovies = true` y hay S/E → `REJECTED_SERIES`. No importa que el título sea perfecto.

---

## 13. Diagnóstico con logs

Una búsqueda deja este rastro (tag `TelegramRepo`, salvo el gate):

```
TELEGRAM_GATE: searching "La Casa de Papel" year=2017 imdb=tt6468322 S=3 E=5
TelegramRepo: Query terms: [La Casa de Papel S03E05, La Casa de Papel 3x05, ...]
TelegramRepo: Telegram candidates: [La Casa de Papel, Money Heist, ...]
TelegramRepo: Telegram search "La Casa de Papel" S=3 E=5: found=1240 accepted=6 (size=310 title=880 series=0 se=44 dup=6)
TelegramRepo: TITLE_REJECT_SAMPLE[0] score=0.42 file=... clean=... year=...
TelegramRepo: SE_REJECT_SAMPLE[0] reason=episode-mismatch term=3x05 chatScore=0.910 ...
TelegramRepo: Context accept chatId=-100... fileId=... titleScore=0.310 chatScore=0.980 parsedS=3 parsedE=5
TelegramRepo: Folder fallback chats: -100123@1.00,-100456@0.78
TelegramRepo: Folder fallback accepted=2 chats=3 seeds=1 found=40 se=12 title=26
```

Cómo leerlo:

| Señal | Interpretación |
|---|---|
| `TELEGRAM_GATE: skip` | TDLib no está `Ready`. No es un problema del algoritmo. |
| `no TMDB titles` | Semilla vacía. Revisa TMDB/meta o el toggle de i18n. |
| `Query terms: []` | Los títulos candidatos quedaron vacíos tras el filtrado. |
| `found=0` | Las queries no alcanzan. Suele ser título muy distinto o idioma no cubierto. |
| `found>0 accepted=0` | Mira el desglose: `size` (muestras/trailers), `title` (umbral), `series` (S/E en película), `se` (S/E). |
| `se>0` en serie | El fallback puede salvarlo si el toggle está ON y hay canal. |
| `TITLE_REJECT_SAMPLE` | Ficheros concretos rechazados por score, con `clean` y `year`. Si `clean` trae caption, ya sabes. |
| `SE_REJECT_SAMPLE` | Solo en fallback; incluye `req`, `parsed`, `effective` y `compact`. |
| `Context accept` | Aceptado por nombre de canal, no por nombre de fichero. |
| `Folder fallback accepted=0` | Ni el canal ni el historial tenían el episodio, o el nombre no era puntuable. |

`Log.d` para queries y muestras; `Log.i` para candidatos y resumen. En release, `Log.d` puede estar filtrado por el sistema; para depurar usa un build debug.

---

## 14. Guía de ajuste

Antes de tocar nada, identifica **qué categoría** se está comiendo los resultados en el log.

| Síntoma | Palanca | Efecto secundario |
|---|---|---|
| `size` alto y películas reales de 40–49 MiB | Bajar `MIN_FILE_SIZE_BYTES_MOVIE` | Entran samples y trailers. |
| `size` alto y episodios de 15–19 MiB | Bajar `MIN_FILE_SIZE_BYTES_SERIES` | Entran previews. |
| `title` alto con títulos correctos | Bajar `MATCH_THRESHOLD` a 0,65 | Suben los falsos positivos de sagas. |
| `title` alto solo en títulos con subtítulo | Revisar `subtitleHead/Tail` y `isSingleTokenSubtitleHit` | Más variantes = más queries y más ruido. |
| `series` alto en búsquedas de película | Poner `discardSeriesInMovies = false` | Vuelven los episodios homónimos. |
| `se` alto en series | Revisar naming; probar fallback | El fallback es caro. |
| `found=0` en títulos de una palabra | Añadir siglas o variantes | Riesgo de `take(6)`. |
| `found=0` en títulos largos con artículo | Variante de tokens significativos | Ya existe; revisa stopwords. |
| Resultados correctos pero mal ordenados | `languagePriorityScore` / `qualityRank` | Afecta a todas las búsquedas. |
| Fallback no encuentra nada | Subir `FOLDER_FALLBACK_*` | Mucho más coste TDLib. |

Reglas:

1. **Un cambio, una medición.** Anota `found/accepted` antes y después en 5–10 títulos representativos (película limpia, película con subtítulo, serie S/E, serie en carpeta, título de una palabra).
2. **No bajes el umbral para arreglar un caso.** Casi siempre el problema es el parseo o la semilla.
3. **Todo cambio de constante va con test.** Los tests actuales cubren parser, matcher y región; si tocas el repositorio, añade un test de la función pura que puedas aislar.
4. **Los logs son parte del contrato.** Si renombras una categoría (`size`, `title`, `series`, `se`, `dup`), actualiza este documento y `02-feature-telegram.md`.

---

## 15. Qué es puro y qué es TDLib (para portar)

### 15.1 Puro (portable tal cual, con tests)

| Pieza | Dependencias | Notas |
|---|---|---|
| `TelegramMediaParser` | Solo `java.text.Normalizer`, regex | Sin Android. |
| `TelegramTitleMatcher` | Solo Kotlin stdlib | Sin Android. |
| `TelegramRegion` | `java.util.Locale` | Sin Android. |
| `buildCandidateTitles` | Parser | Se puede extraer a un objeto puro. |
| `buildSearchQueries` / `queryVariants` / `buildInterleavedQueries` | Parser | Idem. |
| `buildEpisodeTerms` / `contains*Token` | Parser, regex | Idem. |
| `languagePriorityScore` / `qualityRank` | Parser | Idem. |
| `isSingleTokenSubtitleHit` | Parser/matcher | Idem. |

### 15.2 Acoplado a TDLib

| Pieza | Por qué |
|---|---|
| `searchStreams` | `SearchMessages`, `FoundMessages`, timeouts. |
| `addToResultsIfMatch` | Tipos `TdApi.Message`, `MessageDocument`, `MessageVideo`. |
| `extractFile` | `TdApi.File`, `file.size`, `expectedSize`. |
| `searchFolderContextChats` | `SearchChatMessages`, `GetChatHistory`, `SearchChats`, `GetChat`. |
| `chatTitle` | `GetChat` + caché. |

### 15.3 Cómo portarlo sin TDLib

Si el destino no usa TDLib (por ejemplo, un servidor con la API de Telegram o un addon), el algoritmo se divide en dos capas:

```
Capa A (pura, reutilizable):
  títulos + año + imdb + S/E
    → candidateTitles
    → queryTerms
    → para cada "mensaje normalizado" {fileName, caption, chatTitle, sizeBytes}
        → decide(mensaje) → ACCEPT/REJECT + score
    → ranking

Capa B (adaptador):
  queryTerms → búsqueda real → mensajes normalizados
  chatId → chatTitle
```

El contrato mínimo de un mensaje normalizado:

```kotlin
data class TgCandidate(
    val fileId: String,      // identidad única
    val fileName: String,
    val caption: String?,    // opcional; afecta al parseo
    val sizeBytes: Long,
    val chatId: String,
    val chatTitle: String?,
    val isVideo: Boolean     // Document con MIME vídeo o MessageVideo
)
```

Y la decisión:

```kotlin
sealed interface Decision {
    data class Accept(val score: Double, val quality: String?) : Decision
    data object RejectSize : Decision
    data object RejectTitle : Decision
    data object RejectSeasonEpisode : Decision
    data object RejectSeries : Decision
    data object Duplicate : Decision
}
```

Con eso puedes reutilizar parser, matcher, región, queries y ranking **sin** arrastrar Android. Es exactamente lo que hace el addon/puente de `04-portar-a-otra-app.md`.

### 15.4 Orden de port recomendado

1. `TelegramMediaParser` + tests.
2. `TelegramTitleMatcher` + tests.
3. `TelegramRegion` + tests.
4. `buildCandidateTitles` + `buildSearchQueries` (con tests de lista de queries).
5. `addToResultsIfMatch` traducido a la capa pura (sin `TdApi`).
6. Ranking.
7. Fallback por canal (lo último; es el más caro y el más dependiente del backend).

---

## 16. Tests y cobertura

```bash
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.core.telegram.*'
```

| Clase | Tests | Qué fija |
|---|---:|---|
| `TelegramMediaParserTest` | 21 | Películas con tags, `S01E01`, `12x09`, `T12E09`, `720p` que no es episodio, cabecera/cola, secuelas, modo no localizado, de-abreviatura. |
| `TelegramTitleMatcherTest` | 8 | Exacto, diacríticos, extra, saga penalizada, ruido, `bestScore`, secuelas. |
| `TelegramRegionTest` | 5 | Override de app, país, timezone, no español, prioridad TMDB. |
| `TelegramCredentialsTest` | 4 | API ID/hash. |
| `TelegramRangeParserTest` | 8 | Rangos HTTP (legado; útil si se añade proxy). |
| `TgSeekPolicyTest` | 13 | Ventana, histéresis, cooldown, espacio, rotación. |
| `TgUnreadableSourceErrorTest` | 4 | Error visible solo en TG sin frame. |

**No hay tests de `TelegramRepositoryImpl`.** Es deuda técnica: las funciones puras están testeadas, pero la orquestación (orden de queries, filtros, fallback, ranking) no. Si vas a tocar el repositorio, la mejor inversión es extraer la decisión por mensaje a una función pura y testearla con `TgCandidate`.

---

## 17. Límites conocidos y deuda

| Tema | Estado | Impacto |
|---|---|---|
| `take(6)` en candidatos | Intencional, documentado | Un título prolífico puede dejar fuera los títulos 4–6. |
| Caption concatenado | Intencional | Captions largos penalizan el score por tokens extra. |
| `imdbSolo` al final | Intencional | A menudo queda fuera del `take`. |
| `SearchMessages` sin paginar | Intencional | Solo 100 por query/filtro. |
| `repeat` + `return@repeat` en historial | Ineficiencia | Hasta 80 peticiones repetidas con página vacía. |
| Fallback solo con 0 resultados | Intencional | Un resultado malo bloquea el fallback. |
| Sin tests del repositorio | Deuda | Regresiones de orquestación no detectadas. |
| Sin transcoding | Fuera de alcance | DTS/TrueHD pueden fallar en la TV. |
| `fileId` volátil | Fuera del algoritmo | El resume usa `chat+message`, no `fileId`. |
| Idioma detectado por nombre | Heurística | Ficheros sin etiqueta de audio no reciben prioridad. |
| Año ausente | Heurística | Sin año no hay filtro de año; el título decide. |

---

## 18. Resumen ejecutivo para quien vaya a portarlo

Si solo puedes llevarte una idea:

> El algoritmo es **“expandir títulos → buscar barato en TDLib → filtrar duro por S/E, año y tamaño → puntuar con solape de tokens penalizado → ordenar por score, idioma, calidad y tamaño”**. El fallback por canal es un parche para bibliotecas organizadas en carpetas; no es la vía principal.

Y tres trampas que debes evitar al reimplementarlo:

1. **No leas el caption como si fuera el nombre** sin recortarlo; te comerás la penalización.
2. **No aceptes un fichero sin S/E en una búsqueda de serie** salvo que el canal lo respalde (contexto o fallback).
3. **No ordenes solo por score**; el idioma y la calidad son lo que hace que el usuario elija la fuente correcta.
