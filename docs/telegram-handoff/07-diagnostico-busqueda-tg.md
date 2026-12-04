# 07 — Diagnóstico de la búsqueda de Telegram

> **Qué es:** una herramienta de diagnóstico que reproduce el algoritmo de
> `TelegramRepositoryImpl` fuera del APK y escribe **una línea por mensaje visto**
> con el veredicto y el motivo. Sirve para responder "¿por qué esta búsqueda no
> encuentra nada, o encuentra otra serie?" sin adivinar.
>
> **Qué no es:** parte del producto. No se compila en Gradle, no se distribuye y
> no debe contener credenciales.

- Código: [`tools/tg-diag/tg_search_diag.py`](../../tools/tg-diag/tg_search_diag.py)
- Instalación y uso: [`tools/tg-diag/README.md`](../../tools/tg-diag/README.md)

---

## 1. Por qué hacía falta

Cuando la app devuelve 0 resultados, o devuelve resultados que no son la serie
buscada, el log del dispositivo no permite localizar la capa que falla:

- Solo se registran **muestras** de descartes (`TITLE_REJECT_SAMPLE[0..7]`,
  `SE_REJECT_SAMPLE[0..23]`).
- El bucle se corta a los `MAX_RESULTS = 40`, así que lo que viene después no se ve.
- La búsqueda global es matching **server-side** sobre el texto/caption, el
  nombre del fichero del documento **y el título del chat**. Comprobado con la
  cuenta real: un `.mkv` llamado `El_juego_del_calamar_S01E01_Luz_roja...mkv` con
  caption vacío aparece con la query `El juego del calamar S01E01`; y un canal
  titulado `El juego del calamar` devuelve sus 9 posts con la query del título
  llano aunque ni el nombre (vacío) ni el caption (`1×1 ...`) lo contengan (5.4).
  Lo que la app no puede ver es un mensaje al que no llega ninguna query, o que
  las puertas locales descartan después.

El script separa las seis capas y dice en cuál se pierde el resultado:

1. queries que se lanzan (`buildSearchQueries`),
2. búsqueda server-side de TDLib,
3. parseo del nombre (`TelegramMediaParser`),
4. scoring de título (`TelegramTitleMatcher`),
5. puerta de temporada/episodio y descarte de series en películas,
6. fallback de carpetas/historial (`searchFolderContextChats`).

## 2. Cómo se usa

```bash
python3 -m pip install --user telethon      # backend puro Python (recomendado aquí)
# opcional, fidelidad exacta con TDLib:  python3 -m pip install tdjson
export TG_API_ID=... TG_API_HASH=...        # las mismas de Ajustes → Telegram

# Sin red: queries y títulos candidatos
python3 tools/tg-diag/tg_search_diag.py queries \
    --title "El juego del calamar" --alt "Squid Game" \
    --type series --season 1 --episode 1 --year 2021 --imdb tt10919420

# Login una vez (QR, o teléfono + código + 2FA)
python3 tools/tg-diag/tg_search_diag.py login --qr
python3 tools/tg-diag/tg_search_diag.py login --login phone --phone +34...

# Búsqueda real + volcado
python3 tools/tg-diag/tg_search_diag.py search \
    --title "El juego del calamar" --alt "Squid Game" \
    --type series --season 1 --episode 1 --year 2021 --imdb tt10919420 \
    --jsonl /tmp/calamar.jsonl

# Sin red: veredicto completo de un fichero concreto
python3 tools/tg-diag/tg_search_diag.py score \
    --title "El juego del calamar" --type series --season 1 --episode 1 \
    --file "El.Juego.Del.Calamar.El.Desafio.S01E01.1080p.mkv"

# Paridad del port con el Kotlin
python3 tools/tg-diag/tg_search_diag.py selftest
```

Por defecto replica los ajustes de fábrica (`seriesI18nEnabled`,
`discardSeriesInMovies`, `allowChannelContextSeriesMatch` = `true`) y se corta
donde se corta la app. `--scan-all` ignora el tope de 40 para ver lo que la app
nunca llega a mirar, y `--force-fallback` ejecuta el barrido de
carpetas/historial aunque la búsqueda global ya tenga resultados (la app no lo
hace; sirve para comprobar si un canal concreto es alcanzable).

Backends: `--backend auto|tdlib|telethon`. `tdlib` emite exactamente las mismas
llamadas que la app; `telethon` (Python puro, instalable en cualquier equipo) usa
`messages.searchGlobal`/`messages.search`, los mismos métodos server-side. `auto`
prefiere TDLib si hay librería y cae en Telethon si no. En un Mac Intel no hay
wheel de TDLib, así que se usa Telethon.

`login` acepta QR (por defecto) o teléfono + código + 2FA. Si `qrcode` está
instalado, el QR se dibuja en la terminal; si no, se imprime el enlace
`tg://login?...` para abrirlo en el móvil. El progreso (`backend`, ping TCP a un
DC, `connecting`, `connected`) va por stderr, así que un cuelgue se localiza al
instante; `--proxy socks5://host:port` cubre redes que filtran MTProto.

> Nota de implementación: el backend Telethon se conduce con **un único event
> loop en el hilo principal** y el cliente se construye *dentro* de ese loop.
> Construirlo antes y moverlo a otro hilo produce un deadlock real de Telethon
> (`Future attached to a different loop`): `connect()` no termina nunca y no se
> imprime nada. Era el fallo que hacía que `login` pareciera colgado.

## 3. Qué imprime

| Bloque | Contenido |
|---|---|
| Queries | Títulos candidatos tras `buildCandidateTitles` y queries exactas en orden. |
| ACCEPTED | Lo que listaría la app, ordenado como en `searchStreams` (score, idioma/región, calidad, tamaño). |
| REJECTED / DUPLICATED | Cada mensaje con `outcome`, `detail`, score, `cleanTitle`, S/E y año parseados. |
| SUMMARY | Contadores por `MatchOutcome`, como la línea `Telegram search ... found=...` del log. |
| DIAGNOSIS HINTS | Avisos automáticos: títulos derivados aceptados, rechazos de título mayoritarios, puerta S/E. |
| JSONL | Todo lo anterior con `score_detail` (overlap, Levenshtein, penalización, tokens extra). |

## 4. Paridad con el Kotlin

El port no se valida "a ojo": se volcaron valores reales con un test JUnit
temporal contra `:app:testLiteDebugUnitTest` (no se commitea) y se compararon
con el script.

| Superficie | Vectores | Resultado |
|---|---|---|
| `TelegramTitleMatcher.score` | 30 | **30/30 idénticos** (tolerancia `1e-6`) |
| `TelegramMediaParser.parse` | 20 nombres de fichero | **20/20 idénticos** en S, E, año, calidad y `cleanTitle` |

Los vectores viven en `PARITY_VECTORS` dentro del script: si un merge de upstream
cambia el scoring o el parser y no se re-porta, `selftest` falla.

## 5. Hallazgos (corte 2.4.7)

### 5.1 Los títulos derivados pasan el umbral

La penalización por tokens extra es `sqrt(|esperado| / (|esperado| + extra))`,
demasiado blanda. Con un título de 4 tokens, dos tokens de más dejan el score en
`0.816`, por encima de `MATCH_THRESHOLD = 0.70`:

| Esperado | Fichero | Score | Veredicto |
|---|---|---|---|
| El juego del calamar | `El Juego Del Calamar` | 1.000 | acepta |
| El juego del calamar | `El Juego Del Calamar El Desafio` | **0.816** | **acepta (mal)** |
| Squid Game | `Squid Game The Challenge` | **0.816** | **acepta (mal)** |
| The Walking Dead | `The Walking Dead Dead City` | **0.816** | **acepta (mal)** |
| The Walking Dead | `The Walking Dead Daryl Dixon` | 0.707 | acepta al borde |

Como el dedupe es por `fileId` y no por nombre, varios canales que reenvían el
mismo rip del spin-off producen exactamente el síntoma "3 resultados, todos
iguales y ninguno el esperado".

### 5.2 Con `imdbId`, la query del título llano desaparece

`buildSearchQueries` concatena `episodeBoostQueries + interleaved + imdbId` y
corta en `MAX_QUERY_TERMS_WITH_EPISODE = 18`. Las boosts son
`3 títulos × 3 términos × 2 (con/sin imdb) = 18`, así que **el título sin token
de episodio nunca se busca**:

```text
$ tg_search_diag.py queries --title "El juego del calamar" --type series --season 1 --episode 1 --imdb tt10919420
 [0] 'El juego del calamar S01E01'
 [1] 'El juego del calamar S01E01 tt10919420'
 ...
[17] 'Squid Game 1x01 tt10919420'      # 18/18 son boosts de episodio

$ tg_search_diag.py queries --title "El juego del calamar" --type series --season 1 --episode 1
 [6] 'El juego del calamar'            # sin imdb sí entra el título llano
```

Hoy ese hueco se tapa, mal y tarde, con el fallback de carpetas: solo se ejecuta
cuando no hay resultados, solo para series con S/E y solo sobre 24 chats. Y no
siempre sirve: un canal cuyo título coincide con la serie **sí** responde a la
query del título llano (hallazgo 5.4), pero no a `título + S01E01`.

> Matiz tras ver datos reales: el episodio correcto se encontró por el **nombre
> del fichero** con la primera query, así que para el caso "resultado principal"
> el impacto parecía menor. La segunda ejecución lo agranda: el **título llano es
> la única query que alcanza un canal llamado como la serie** (hallazgo 5.4),
> porque el servidor casa el título del chat, no el texto del post. Sin esa
> query, ese tipo de canal es inalcanzable mientras haya `imdbId`.

### 5.3 Primera ejecución con la cuenta real (2026-12, `dev` = 2.4.7)

`search --title "El juego del calamar" --alt "Squid Game" --season 1 --episode 1
--imdb tt10919420` → 18 queries, **6 mensajes vistos**, 7,8 s:

| Fichero | Canal | Score | Veredicto |
|---|---|---|---|
| `El_juego_del_calamar_S01E01_Luz_roja,_luz_verde_@Compartir.mkv` (2,4 GB, caption vacío) | charlitas sanas risas a doquier | **1.000** | acepta (correcto) |
| `El Juego Del Calamar El Desafio s01e01.mp4` | Chat FC | 0.816 | **acepta (spin-off)** |
| `1x01 El Juego Del Calamar El Desafío @viciousfans.mkv` | ⛵️⩎៩Ɯ... | 0.707 | **acepta al borde** |

Conclusiones que solo da el dato real:

1. **El servidor sí indexa el nombre del fichero.** El primer resultado tiene
   `caption: ""` y aun así sale con la query `El juego del calamar S01E01`.
   El aviso antiguo ("TDLib solo mira el caption") era falso.
2. **El caso correcto gana**: 1.000 en primera posición. Con el código de `dev`
   la búsqueda acierta; los dos spin-offs son el ruido conocido del matcher.
3. **Un vídeo propio en Saved Messages se pierde por nombre vacío**:
   `caption = "El juego del calamar 1x01 Luz roja, luz verde"`, 471 MB, sin
   `DocumentAttributeFilename`. `TelegramRepositoryImpl` hace
   `if (fileName.isBlank()) return null` (línea ~1090) **antes** de
   `buildMatchText`, que sí sabría caer al caption. Es decir: el caption perfecto
   no salva a un fichero sin nombre. Candidato claro de mejora local.
4. **Los `.rar` se descartan bien** (`application/vnd.rar`), aunque son el mismo
   episodio del spin-off partido en dos volúmenes.

### 5.4 El canal "El juego del calamar": sí aparece, y ahí se ven tres fallos

Caso reportado: un canal titulado `El juego del calamar` con el post
`1×1 Luz roja, luz verde` (forward del propio fichero del usuario) no devolvía
nada. La segunda ejecución real, **sin `--imdb`**, desmiente la primera
explicación y deja el diagnóstico mucho más fino.

Datos (`/tmp/calamar-canal.jsonl`, 195 filas, 13 queries, 0 filas de fallback):

| Hecho | Dato |
|---|---|
| El canal **sí** salió | 18 filas, 9 posts distintos (`chat_id -1001484254764`) |
| Con qué query | `El juego del calamar` y `juego calamar` (título llano) |
| Texto del post | `1×1 Luz roja, luz verde`; **no** contiene el título |
| Nombre del fichero | vacío (sin `DocumentAttributeFilename`) |
| Veredicto | **9/9 `REJECTED_SIZE` / `blank file name`** |

Es decir: lo que casó en el servidor fue el **título del chat** (la query es el
título exacto), no el texto ni el encabezado de reenvío. Y el fallback de
carpetas **no hizo falta**: `grep -c folder-` = 0 porque esa fase ni se ejecutó
(se lanzó sin `--force-fallback`). Corregido el diagnóstico anterior: el canal
no es "invisible por diseño"; es alcanzable con la query correcta.

Por qué en la app no se ve, en orden:

1. **Con `imdbId` la query del título llano no existe** (hallazgo 5.2). Las 18
   queries son `título + S/E (+ imdb)`, y con esas el servidor no devuelve este
   canal: sus posts no llevan S/E ni título en el texto. En la primera ejecución
   (con `--imdb`) hubo 0 filas de este canal; en la segunda (sin `--imdb`), 18.
2. **El nombre vacío lo tira antes de puntuar.** Mismo bug que el vídeo de Saved
   Messages (5.3.3): `if (fileName.isBlank()) return null` en `extractFile`.
   El caption ya trae un nombre utilizable (`1×1 ...`), y `buildMatchText` sabe
   caer a él, pero nunca se llega ahí.
3. **`×` no es `x`.** Aun quitando la puerta anterior, `1×1` (U+00D7) no casa con
   los patrones `[xX]` del parser: `parse("1×1 Luz roja, luz verde")` devuelve
   `season=null, episode=null` y el mensaje muere en `missing-season`. Tampoco
   `containsExactSeasonEpisodeToken` lo reconoce.

Simulación con el payload real (`evaluate_message`, mismos umbrales):

| Entrada | Veredicto |
|---|---|
| `file_name=""`, caption `1×1 ...` | `REJECTED_SIZE` blank file name (lo que pasa hoy) |
| nombre = caption (`1×1 ...`) | `REJECTED_SEASON_EPISODE` missing-season |
| nombre = caption, `×` → `x` | **`ACCEPTED` channel-context (0.92)** |
| idem + fallback de carpeta (título 1.000) | `ACCEPTED` folder-override (0.70) |

La aceptación por **channel-context ya existe** en `addToResultsIfMatch`
(≈línea 622): si el título del fichero no llega a 0.70 pero el chat se llama como
la serie y hay S/E parseados, acepta. No es exclusiva del fallback (eso también
lo dije mal antes). Con el caption como nombre y `×` normalizado, el canal entra
sin tocar el fallback.

Fix mínimo para este caso, en tres piezas independientes:

1. Que la query del título llano exista siempre (aunque haya `imdbId`).
2. Usar el caption como nombre cuando no hay `DocumentAttributeFilename`.
3. Normalizar `×` (U+00D7) a `x` antes de buscar S/E (no en el título).

Las tres son locales y no cambian el reparto de resultados de los casos que hoy
funcionan; la 2 y la 3 se pueden probar con vectores de regresión del parser.

## 6. Lo que el script no puede hacer

- **Renombrar un post de un canal ajeno.** Telegram solo permite editar mensajes a
  los administradores de ese canal (`channels.editMessage` sobre mensajes propios).
  No existe edición de mensajes de terceros, ni desde cliente ni desde la API.
- Cambiar el conjunto de resultados que el servidor devuelve a *otra* cuenta: con
  `--backend telethon` el cliente es distinto pero los métodos server-side son los
  mismos (`messages.searchGlobal` / `messages.search`), así que una diferencia
  apunta a visibilidad de chats de la cuenta usada, no a filtros ni umbrales.
- Leer el estado de descargas o el `local.path` del dispositivo.
- Adivinar los ajustes activos: hay que pasar los flags correspondientes.

## 7. Decisiones abiertas

| Decisión | Estado |
|---|---|
| Endurecer el matcher para sufijos (exigir más score cuando hay ≥2 tokens extra) | Pendiente de decidir; rompería sagas legítimas, necesita vectores de regresión. |
| Override local de alias (normalizado → título canónico) y lista de rechazo de derivados | Pendiente de decidir; resuelve el caso de raíz sin tocar TDLib. |
| Usar el caption como `fileName` cuando el documento no trae `DocumentAttributeFilename` | Pendiente de decidir; hoy ese mensaje se tira antes de puntuar (hallazgos 5.3.3 y 5.4). |
| Reservar al menos una query para el título llano cuando hay `imdbId` | Pendiente de decidir; es la única query que alcanza un canal llamado como la serie (5.4); cambiaría el reparto de `MAX_QUERY_TERMS_WITH_EPISODE`. |
| Normalizar `×` (U+00D7) a `x` antes de buscar S/E | Pendiente de decidir; sin ella `1×1` no parsea ni cuenta como token exacto (5.4). |
| Script en `tools/` del repo | Hecho: `tools/tg-diag/`. |

## 8. Mantenimiento tras un merge de upstream

1. Revisar que las constantes de cabecera del script siguen cuadrando con
   `TelegramRepositoryImpl`.
2. Ejecutar `selftest`; si falla, el matcher o el parser cambiaron: re-portar
   antes de fiarse de los logs del script.
3. Comprobar que `buildSearchQueries` conserva la misma concatenación y los
   mismos topes (`MAX_QUERY_TERMS`, `MAX_QUERY_TERMS_WITH_EPISODE`).
