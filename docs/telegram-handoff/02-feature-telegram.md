# 02 — La feature Telegram: conectar, buscar, reproducir

Este documento describe **qué hace la feature y cómo está construida**, no el algoritmo de búsqueda en detalle (eso está en `03-algoritmo-de-busqueda.md`).

---

## 1. Alcance

La feature convierte la cuenta personal de Telegram del usuario en una fuente de streams para películas y series dentro de NuvioTV-Lite-TG.

Lo que **sí** hace:

- Vincula una cuenta de Telegram en el dispositivo (QR o teléfono + código + 2FA).
- Busca ficheros de vídeo en **todos los chats/canales** a los que tiene acceso la cuenta.
- Los presenta en la lista de fuentes como el addon `Telegram`, ordenados por relevancia.
- Reproduce el fichero directamente desde los temp files de TDLib, con seek.
- Mantiene una caché acotada y protege el fichero en reproducción.
- Recuerda la última fuente TG usada para un contenido.

Lo que **no** hace:

- No indexa canales ni exige suscripción a un canal concreto: busca en la cuenta.
- No hay backend propio, ni NAS, ni servidor HTTP.
- No descarga el fichero completo antes de reproducir: lee por ventanas.
- No transcodea audio. Si el dispositivo no soporta el codec del fichero (p. ej. DTS/TrueHD), fallará aunque TG lo sirva.
- No fusiona ficheros multiparte (`.001`, `.002`): se rechazan.
- No lee `.zip`/`.rar`/`.7z`.

---

## 2. Requisitos previos

| Requisito | Detalle |
|---|---|
| ABI | `libtdjni.so` incluido solo para `armeabi-v7a`. En otras ABIs, `TelegramAuthState.Unavailable`. |
| Credenciales API | `API_ID` + `API_HASH` de `my.telegram.org`. Opción B: por dispositivo en *Ajustes → Telegram*; las compiladas son solo fallback. |
| Espacio libre | ≥128 MB para resumir sesión; ≥96 MB para abrir un stream; con menos de 64 MB la descarga se frena. |
| Red | La cuenta debe estar logueada y TDLib debe poder conectar. |
| Memoria | Pensado para 1 GB de RAM: TDLib sin bases de datos opcionales, buffers TG de 32 MB. |

---

## 3. Conexión (conectar)

### 3.1 Máquina de estados

`TelegramAuthState` es un `sealed interface`; la pantalla renderiza un estado por caso.

| Estado | Significado | UI |
|---|---|---|
| `Idle` | Cliente no arrancado. | Pantalla inicial / botón. |
| `Initializing` | TDLib arrancando. | “Conectando con Telegram…”. |
| `Unavailable` | `libtdjni.so` no carga en este ABI. | Mensaje; app usable. |
| `MissingCredentials` | No hay API ID/hash válidos. | Formulario de credenciales del dispositivo. |
| `WaitingQrCode(link)` | Hay un enlace QR. | QR + instrucciones. |
| `WaitingPhoneNumber` | TDLib pide teléfono. | Campo teléfono. |
| `WaitingCode(length)` | TDLib pide código. | Campo código (longitud conocida). |
| `WaitingPassword` | TDLib pide contraseña 2FA. | Campo contraseña. |
| `Ready(firstName, userId)` | Cuenta vinculada. | “Vinculada como …” + ajustes. |
| `Error(message)` | Fallo terminal. | Mensaje; no reintenta solo. |

### 3.2 Flujo principal (QR)

1. El usuario entra en *Ajustes → Servicios → Cuenta de Telegram*.
2. `TelegramAuthViewModel.initialize()` → `TelegramClientManager.initialize()`.
3. Si la librería y las credenciales están bien, `Client.create(...)`.
4. TDLib pide parámetros (`AuthorizationStateWaitTdlibParameters`) → `sendTdlibParameters()`:
   - `databaseDirectory = filesDir/tdlib`
   - `filesDirectory = filesDir/tdlib_files`
   - `useFileDatabase = false`, `useChatInfoDatabase = false`, `useMessageDatabase = false`
   - `apiId/apiHash` efectivos
   - `systemLanguageCode = "es"`, `deviceModel = "NuvioTV Lite"`
5. TDLib entra en `WaitOtherDeviceConfirmation` → `WaitingQrCode(link)`.
6. La pantalla dibuja el QR. En el móvil: Telegram → Ajustes → Dispositivos → Vincular dispositivo.
7. Al confirmar, TDLib pasa a `Ready`; se hace `GetMe()` para mostrar el nombre.

`requestQrCode()` envía `RequestQrCodeAuthentication(LongArray(0))`, que es lo que fuerza el flujo QR si TDLib había caído en el flujo de teléfono.

### 3.3 Flujo alternativo (teléfono → código → 2FA)

- `submitPhoneNumber(phone)` → `SetAuthenticationPhoneNumber`.
- `submitCode(code)` → `CheckAuthenticationCode`.
- `submitPassword(password)` → `CheckAuthenticationPassword`.

Es el mismo cliente; solo cambia la pantalla según el estado.

### 3.4 Credenciales por dispositivo (opción B)

- Se guardan en `SharedPreferences` privadas `tg_credentials` (`api_id`, `api_hash`).
- `effectiveApiId()`: si el dispositivo tiene `apiId != 0`, gana; si no, `BuildConfig.TELEGRAM_API_ID`.
- `effectiveApiHash()`: si el hash del dispositivo es válido (32 hex), gana; si no, `BuildConfig.TELEGRAM_API_HASH`.
- `saveCredentials()` valida y relanza `initialize()`.
- El formulario solo aparece en `MissingCredentials`; no hay callejón sin salida.
- La CI **rechaza** compilar si `local.dev.properties` contiene claves TG (opción B). En local sí pueden estar como fallback, pero el APK resultante no debe distribuirse.

### 3.5 Persistencia entre reinicios

- La sesión vive en `filesDir/tdlib` (incluye `td.binlog`), no en preferencias.
- Al arrancar la app, `NuvioApplication` llama a `resumePersistedSession()`.
- Solo intenta resumir si `tdlib/td.binlog` existe y no está vacío. Si nunca se vinculó, **no paga el coste de TDLib**.
- Antes de resumir hace `storageManager.maybeTrim("app_start")`.
- Si el espacio libre es <128 MB: borra descargas TG y reintenta; si sigue bajo, **no resumir** pero **no borra la sesión**.
- Un fallo terminal (`Error`) no se reintenta automáticamente: hace falta reentrar, desvincular o reiniciar.

### 3.6 Desvincular

`TelegramClientManager.unbind()`:

1. `LogOut` con timeout de 10 s; si falla, `Close`.
2. `client = null`, estado `Idle`.
3. Borra `filesDir/tdlib` y `filesDir/tdlib_files` recursivamente.

No queda sesión ni ficheros. Es la única operación que borra la sesión; “Liberar caché” no.

### 3.7 Seguridad y privacidad

- La sesión y las credenciales **nunca** salen del dispositivo.
- No se sincronizan por perfil ni por Supabase. Los toggles de búsqueda sí; las credenciales no.
- No se loguean tokens, teléfonos, contraseñas ni hashes.
- El `API_HASH` compilado se puede extraer del APK; por eso la opción B es la recomendada y la CI bloquea las claves.

---

## 4. Búsqueda (buscar)

### 4.1 Dónde se dispara

`StreamRepositoryImpl.getStreams(type, videoId, ...)` lanza un job más junto a addons, plugins, Usenet y servidores:

```
totalJobs = streamAddons.size + 3 + serverSources.size   // addons + plugins + usenet + servers + telegram
```

El job TG:

1. Si `!telegramRepository.isAvailable()` → log `TELEGRAM_GATE: skip, TDLib not Ready` y termina.
2. `resolveTmdbTitles(type, videoId)` → semillas.
3. Si no hay semillas → log y termina.
4. `telegramRepository.searchStreams(type, titles, year, imdbId, season, episode)`.
5. Si hay resultados → `resultChannel.send(buildTelegramAddonStreams(results))`.
6. Los resultados se acumulan y se emiten según llegan (`mergePresentedResult`).

No bloquea a los addons: si TG tarda 20 s, la lista de fuentes ya puede estar mostrando otras.

### 4.2 Semillas de títulos (resumen)

La cascada completa está en `03-algoritmo-de-busqueda.md` §3. En corto:

1. `imdbId` extraído del `videoId` (`tt\d{7,9}`).
2. `type` movie/series y región ES/LatAm.
3. Si el toggle de internacionalización del tipo está OFF → **solo** metadatos de la interfaz (meta cacheada o addon primario), sin TMDB.
4. Si está ON:
   - TMDB details en idioma preferido (`es-ES`/`es-MX`/locale) + original.
   - TMDB alternative titles, ordenados por país según región, máximo 8.
   - TMDB por `imdbId` (`findByExternalId`).
   - Meta cacheada y meta del addon primario (fallback si TMDB falla).
   - Títulos en inglés si el idioma preferido no es inglés.
5. Se deduplican y se pasan al repositorio TG.

### 4.3 Ejecución de la búsqueda

`TelegramRepositoryImpl.searchStreams`:

1. `buildCandidateTitles(titles)` → variantes (cabecera, cola, siglas ≥3, de-abreviatura) y `take(6)`.
2. `buildSearchQueries(...)` → hasta 14 términos (películas) o 18 (series con S/E).
3. Por cada término, dos filtros TDLib: `SearchMessagesFilterDocument` y `SearchMessagesFilterVideo`, `limit=100`, timeout 20 s.
4. Por cada mensaje, `addToResultsIfMatch(...)` aplica filtros duros, parseo, S/E y scoring.
5. Hasta 40 resultados globales.
6. Si es serie, hay 0 resultados, el toggle de canal/carpeta está ON y hay S/E → fallback por canal (ver doc 03 §7).
7. Orden final: score → idioma/región → calidad → tamaño.

### 4.4 Mapeo a la lista de fuentes

`buildTelegramAddonStreams` crea un `AddonStreams(addonName = "Telegram")` con un `Stream` por resultado:

| Campo | Valor |
|---|---|
| `name` / `title` | `fileName` |
| `description` | `chatTitle • tamaño` (p. ej. `Cine Clásico • 8.2 GB`) |
| `url` | `http://127.0.0.1:0/tg/{chatId}/{messageId}/{fileId}` |
| `behaviorHints.filename` | `fileName` (identidad de resume) |
| `behaviorHints.videoSize` | tamaño en bytes |
| `quality` / `qualityValue` | `4K`/`1080p`/… y su valor numérico |
| `addonName` | `Telegram` |

El chip “Telegram” aparece en la lista de fuentes como cualquier addon.

---

## 5. Reproducción (reproducir)

### 5.1 URL interna

```
http://127.0.0.1:0/tg/<chatId>/<messageId>/<fileId>
```

- `chatId` y `messageId` son identidad estable para resume.
- `fileId` es lo que usa TDLib para descargar.
- El puerto `0` es deliberado: **no hay servidor**. Solo se usa el host para rutear.

### 5.2 Ruteo en el reproductor

`PlayerMediaSourceFactory`:

```kotlin
val isTelegramLocalhost = Uri.parse(url).host == "127.0.0.1"
if (isTelegramLocalhost) {
    val telegramFactory = TelegramDataSource.Factory(context)
    val progressiveFactory = ProgressiveMediaSource.Factory(telegramFactory, extractorsFactory)
    return progressiveFactory.createMediaSource(mediaItem)
}
```

- Se usa `ProgressiveMediaSource`, no HLS/DASH.
- **No se fuerza** el MIME a MP4: se conserva el detectado. Forzarlo rompía contenedores distintos.
- Cualquier URL con host `127.0.0.1` va por TG. Hoy no hay otro uso de loopback; si en el futuro lo hay, hay que añadir un discriminador de path.

### 5.3 `TelegramDataSource` (lector fino)

Contrato:

- `open(dataSpec)`:
  - Parsea el path; exige 4 segmentos y `tg` como primero.
  - `fileId = segmentos[3]`.
  - `sessionManager.openReader(fileId, dataSpec.position)` → meta + cursor + path.
  - Abre `RandomAccessFile` sobre el temp de TDLib.
  - Devuelve `totalSize - position`.
- `read(buffer, offset, length)`:
  - `ensureEpoch()` → si la sesión rotó el temp, reabre.
  - `sessionManager.awaitReadable(fileId, position, length) { closed }` → bytes disponibles (≥1) o `-1` en EOF.
  - Revalida epoch y path (TDLib puede mover el temp).
  - Lee del `RandomAccessFile` y avanza.
  - Si `bytesRemaining <= 0` → `-1`; si no, `IOException` (lectura corta).
- `close()`:
  - Cierra el `raf` y `sessionManager.releaseReader(fileId)`.

Reglas:

- `open()` y `read()` **nunca** emiten `DownloadFile`.
- Un `available <= 0` se interpreta como EOF **solo** cuando el manager lo dice; un timeout lanza `IOException`, no `-1`.
- El doble `open()` del extractor (sniff + play) no duplica descargas.

### 5.4 `TgDownloadSessionManager` (dueño del cursor)

Estado por `fileId`:

```kotlin
Session(
  totalSize, localPath, cursor, generation,
  verifiedStart, verifiedEnd, downloadActive, completed,
  downloadedBytes, readers, lastUsedMs,
  issueInFlight, pendingWindow, pendingReason,
  lastIssueMs, issueCount, pinned, braked, epoch, lastPos, ...
)
```

`UpdateFile` (push de TDLib) actualiza:

- `verifiedStart = local.downloadOffset`
- `verifiedEnd = downloadOffset + downloadedPrefixSize`
- `downloadActive`, `completed`, `downloadedBytes`
- `notifyAll()` para despertar lectores.

`openReader`:

1. `blockingMeta` (`GetFile`, timeout 10 s, caché 2 min): tamaño y path.
2. Piso de espacio: si libre <96 MB → `evictAllExcept(pinned)`; si sigue <96 MB → `TgLowStorageException`.
3. `readers++`, `pin(path)`.
4. `ensureCursorFor(pos, reason="open", isOpenPhase=true)` (solo emite si no hay cursor).
5. `waitForFile` (15 s) hasta que el temp exista y sea legible.

`awaitReadable` (bucle de 30 s):

1. Freno/rotación/evicción (`spaceCheck`, throttle 1 s).
2. Vía rápida: `pos` dentro de `[verifiedStart, verifiedEnd)` → devuelve bytes.
3. Si `completed` → devuelve lo que quede o `-1`.
4. Sonda `GetFileDownloadedPrefixSize` (throttle 1 s) → si hay bytes, los devuelve **sin mover el cursor**.
5. Si la descarga está parada y `pos` no es legible → `ensureCursorFor(..., force=true)`.
6. Si vence el deadline:
   - si `braked` → `TgLowStorageException`
   - si no → `TgStallTimeoutException`
7. Espera 250 ms y repite.

`ensureCursorFor`:

- `needsReposition`: no hay cursor, o `pos < start - 16 MB`, o `pos > end + 32 MB`.
- `mayReposition`: si no hay cursor, sí; si es fase open, no; si no, respeta cooldown de 3 s.
- `windowFor(pos, total, free)`: `ahead = clamp(free/4, 48 MB, 192 MB)`; si el fichero cabe en `back + ahead`, la ventana es el fichero entero; si no, `[pos-16 MB, pos+ahead]`.

`issueWindow`:

- `single-flight` con `generation`: si hay una emisión en vuelo, guarda `pendingWindow` y no emite.
- Al terminar, emite el último pendiente (coalescing).
- `DownloadFile(priority=32, offset, limit, synchronous=false)`.
- Prioridad máxima válida de TDLib: 32. `1000` fue un bug histórico.

### 5.5 Seek y `moov` al final

- Un seek dentro de la ventana es gratis (se lee del temp).
- Un seek fuera de la ventana mueve el cursor con histéresis y cooldown.
- El extractor MP4 suele abrir el final para leer `moov`. Ese open entra en fase open; si ya hay cursor, no lo mueve; la lectura sostenida posterior lo moverá tras el cooldown.
- Los helpers `isTailRegion`/`tailProbeWindow` existen en `TgSeekPolicy` y en tests, pero **el manager actual no los llama**: la ventana genérica cubre el caso. Es deuda técnica, no un bug.

### 5.6 Stall, reintentos y error visible

- Stall de 30 s → `TgStallTimeoutException` (`IOException`).
- ExoPlayer reintenta con su política; el `DataSource` se reconstruye con la posición.
- Si el fichero no se puede leer y no se renderiza ningún frame ni hay error fatal, `PlayerRuntimeControllerPlaybackEvents` muestra “formato ilegible, prueba con otra fuente”.
- `TgLowStorageException` muestra un mensaje específico de espacio.

### 5.7 LoadControl

En `PlayerRuntimeControllerInitialization`:

```
DefaultLoadControl.Builder()
  .setTargetBufferBytes(32 * 1024 * 1024)
  .setBufferDurationsMs(15_000, 90_000, 2_000, 3_000)
  .setPrioritizeTimeOverSizeThresholds(true)
  .setBackBuffer(2_000, true)
```

Motivo: 1 GB de RAM y un `DataSource` que puede tardar en servir. El back-buffer corto evita retener minutos de vídeo.

### 5.8 Límites del dispositivo

- La TV/proyector debe soportar el contenedor y los codecs. La biblioteca del usuario es mayoritariamente AC3/AAC, que se reproducen bien; DTS/TrueHD pueden fallar.
- No hay transcoding. Si se necesita, es una fase aparte (HLS/ffmpeg).
- `MediaCodec` puede fallar en ficheros con `NAL` corruptos si el `DataSource` devolvió basura; de ahí la regla de no leer fuera del prefijo verificado.

---

## 6. Caché y almacenamiento

### 6.1 Ubicaciones

| Ruta | Contenido |
|---|---|
| `filesDir/tdlib` | Sesión TDLib (`td.binlog`, etc.). |
| `filesDir/tdlib_files` | Descargas temporales de TDLib. |

No se usa la caché genérica de ExoPlayer para TG.

### 6.2 Techos

`TelegramStorageManager`:

| Constante | Valor | Uso |
|---|---|---|
| `CAP_BYTES` | 1.200 MB | Techo total de descargas TG. |
| `SOFT_WATERMARK` | 0.85 | Se hace trim al superar ~1.020 MB. |
| `MIN_FREE_BYTES` | 700 MB | Si el libre baja de aquí, trim. |
| `TARGET_FREE_BYTES` | 900 MB | Objetivo tras el trim. |
| `TARGET_CAP_BYTES` | 900 MB | Objetivo de tamaño tras el trim. |
| `TRIM_COOLDOWN_MS` | 15 s | Anti-thrashing. |

### 6.3 Pinning

- Al abrir un lector, se hace `pin(path)`.
- `maybeTrim` y `evictAllExcept` **nunca** borran un path pinned.
- Al cerrar el último lector, si el disco está bajo (<96 MB) se cancela y borra el temp inmediatamente; si no, la sesión sobrevive 10 min para re-entradas.
- “Liberar caché TG” (`clearCacheExceptActive`) borra todo menos las sesiones vivas.

### 6.4 Freno, rotación y evicción

| Situación | Acción |
|---|---|
| Libre <64 MB | `BRAKE`: cancela la descarga y marca `braked`. |
| Libre ≥150 MB estando braked | `RESUME`: desmarca y fuerza reemisión en el playhead. |
| Libre <200 MB y temp ≥300 MB y hay lectores | `ROTATE`: cancela, borra el temp, `epoch++`, reemite en el playhead. |
| Libre <120 MB | `EVICT-OTHERS`: borra otras descargas (throttle 15 s). |
| Sin lectores durante 10 min | `EVICT` de la sesión (cancela y despinea). |

---

## 7. Resume: última fuente TG

### 7.1 Identidad

La identidad estable es **`chatId + messageId`**. El `fileId` de TDLib es volátil entre sesiones/dispositivos y **no** se usa para comparar.

`StreamScreenViewModel`:

```kotlin
private fun telegramScopeKey(url: String): String? {
    val segments = Uri.parse(url).pathSegments
    if (segments.size < 4 || !segments[0].equals("tg", true)) return null
    return "tg|${segments[1]}|${segments[2]}"
}
```

`streamUrlMatchesPreferred(candidate, preferred)` devuelve `true` si:

- la URL es exactamente igual, o
- ambas comparten `tg|chat|message` (aunque cambie el `fileId`).

### 7.2 Fuente preferente

`resolvePreferredResumeStreamUrl()`:

1. Si “empezar desde el principio” está activo → `null`.
2. Si hay progreso visto a medias (2 %–90 %) y tiene `addonBaseUrl` → esa URL.
3. Si no, el último enlace cacheado para ese contenido (`StreamLinkCacheDataStore`, TTL 30 días).

Las claves de caché incluyen tipo, `videoId`, `contentId` y episodio (`contentId:season:episode`), y hay claves de fallback para padre/episodio.

### 7.3 Priorización

`prioritizePreferredStream(allStreams, preferredUrl)` mueve al frente las coincidentes y conserva el orden del resto. El badge “Resume” puede exigir igualdad exacta de URL; por eso un cambio de `fileId` sigue priorizando pero puede no mostrar el badge. Es comportamiento conocido y aceptado.

### 7.4 Casos borde

- Mensaje re-subido/borrado → el scope cambia → no hay resume (correcto).
- Mensaje con varios ficheros → el scope es el mismo → ambigüedad.
- Caché muy vieja → URL muerta; el reproductor falla y se vuelve al selector, nunca auto-reproduce en bucle.

---

## 8. Ajustes de búsqueda

`TelegramSearchSettingsDataStore` (por perfil, DataStore `telegram_search_settings`):

| Ajuste | Clave | Default | Efecto |
|---|---|---|---|
| Internacionalización películas | `movies_i18n_enabled` | `true` | ON: TMDB + original + alternativos + siglas. OFF: solo título de interfaz. |
| Descartar series (en películas) | `discard_series_in_movies` | `true` | Rechaza ficheros con S/E cuando se busca una película. |
| Internacionalización series | `series_i18n_enabled` | `true` | ON: patrones localizados (`Temporada/Capítulo`, `T02E05`, `Ep/Cap`). OFF: solo numéricos (`SxxExx`, `NxNN`, `Exx`). |
| Canal/Carpeta con solo episodios | `allow_channel_context_series_match` | `true` | Activa contexto de canal y fallback por carpeta para series. |

- Todos son `StateFlow` y se sincronizan en el blob del perfil (`ProfileSettingsSyncService` incluye `TelegramSearchSettingsDataStore.FEATURE`).
- La sección de ajustes solo se muestra cuando la cuenta está `Ready`; antes empujaría el QR fuera del viewport 1080p con mando.
- Credenciales y sesión **no** se sincronizan.

---

## 9. Observabilidad

### 9.1 Tags y prefijos

| Tag / prefijo | Origen | Qué cuenta |
|---|---|---|
| `TelegramClient` | `TelegramClientManager` | Arranque, auth, errores TDLib. |
| `TELEGRAM_GATE` | `StreamRepositoryImpl` | Si el job TG se salta o busca, semillas y 0 resultados. |
| `TelegramRepo` | `TelegramRepositoryImpl` | Queries, candidatos, resumen de aceptados/rechazos, muestras. |
| `TgSession` | `TgDownloadSessionManager` | `OPEN`, `ISSUE`, `STALLWAIT`, `BRAKE`, `ROTATE`, `EVICT`, `DROP`, `RESUME`, `CLEAR-CACHE`. |
| `TgDataSource` | `TelegramDataSource` | `OPEN`, `READ`, `CLOSE`, `EPOCH`, `PATH ROTATE`, `READ EOF`. |
| `TelegramStorage` | `TelegramStorageManager` | `TRIM`, `EVICT`, `CLEAR ALL`. |

### 9.2 Líneas que importan

```
TELEGRAM_GATE: searching "La Casa de Papel" year=2017 imdb=tt6468322 S=3 E=5
TelegramRepo: Query terms: [La Casa de Papel S03E05, ...]
TelegramRepo: Telegram candidates: [La Casa de Papel, Money Heist, ...]
TelegramRepo: Telegram search "La Casa de Papel" S=3 E=5: found=120 accepted=6 (size=80 title=30 series=0 se=4 dup=0)
TelegramRepo: SE_REJECT_SAMPLE[0] reason=episode-mismatch term=3x05 ...
TgDataSource: OPEN sid=1 fileId=123 size=2048MB pos=0MB free=900MB
TgSession: ISSUE fileId=123 gen=1 reason=open offset=0MB limit=64MB issues=1
TgDataSource: READ sid=1 fileId=123 pos=12MB verified=0..64MB dl=64/2048MB active=true consume=3200KB/s ingress=4100KB/s issues=1
```

Lectura:

- `found` es lo que devolvió TDLib (puede incluir basura).
- `accepted` es lo que verá el usuario.
- `size/title/series/se/dup` explica **por qué** se rechazó.
- `verified..` es el prefijo legible; si el playhead sale de ahí y `active=false`, hay stall.
- `consume` vs `ingress`: si `consume` > `ingress` durante mucho tiempo, el disco se vacía y habrá stall.

### 9.3 Diagnóstico de una búsqueda vacía

1. ¿`TELEGRAM_GATE: skip`? → TDLib no está `Ready`.
2. ¿`no TMDB titles`? → semillas vacías; revisa TMDB/meta.
3. ¿`found=0`? → los queries no alcanzan; revisa variantes/idioma.
4. ¿`found>0 accepted=0`? → mira `size/title/se` y las muestras; puede ser umbral, año o S/E.
5. ¿Serie con `se>0` y `accepted=0`? → prueba el fallback por canal (toggle ON).

---

## 10. Fallos típicos y qué hacer

| Síntoma | Causa probable | Acción |
|---|---|---|
| Telegram no aparece en Ajustes | `Unavailable` (ABI) o build sin binding. | Verifica `libtdjni.so` y `armeabi-v7a`. |
| Pide credenciales siempre | `api_id/hash` inválidos o no guardados. | 32 hex; vuelve a guardar. |
| QR no aparece | TDLib en `WaitPhoneNumber` o sin red. | Usa el flujo teléfono; revisa red. |
| Búsqueda 0 resultados en películas | Título de 1 palabra con ruido o año distinto. | Revisa `TITLE_REJECT_SAMPLE`; ajusta umbral con cuidado. |
| Serie 0 resultados | Ficheros solo con `6x03` y título en el canal. | Activa “Canal/Carpeta con solo episodios”. |
| Reproduce pero se queda en buffering | Stall de 30 s o disco lleno. | Mira `TgSession`; libera caché. |
| `Invalid NAL length` | Se leyó fuera del prefijo verificado (regresión). | Revisa que nadie reemita descargas desde el DataSource. |
| Seek lejano tarda | Ventana pequeña o cooldown. | Normal; espera o baja la histéresis con cuidado. |
| “Formato ilegible” | Codec/contenedor no soportado o fichero corrupto. | Prueba otra fuente. |
| La OTA reofrece la misma versión | `versionNameSuffix` no se bumpeó con `versionCode`. | Bump ambos en el mismo commit. |

---

## 11. Tests

```bash
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.core.telegram.*'
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.ui.screens.player.TgUnreadableSourceErrorTest'
```

Cobertura actual (63 tests):

| Clase | Tests | Qué cubre |
|---|---:|---|
| `TelegramMediaParserTest` | 21 | Películas, S/E, `T12E09`, `720p` vs episodio, cabecera/cola, secuelas, modo no localizado, de-abreviatura. |
| `TelegramTitleMatcherTest` | 8 | Exacto, diacríticos, extras, saga, ruido, `bestScore`, secuelas. |
| `TelegramRegionTest` | 5 | Override de app, país, timezone, no-español, prioridad TMDB. |
| `TelegramCredentialsTest` | 4 | API ID/hash. |
| `TelegramRangeParserTest` | 8 | Rangos HTTP (legacy, útil si se añade proxy). |
| `TgSeekPolicyTest` | 13 | Ventana, histéresis, cooldown, espacio, rotación. |
| `TgUnreadableSourceErrorTest` | 4 | Error visible solo en TG sin frame. |

No hay tests instrumentados de TDLib ni de reproducción real: eso se valida en dispositivo.
