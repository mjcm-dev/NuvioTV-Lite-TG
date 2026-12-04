# Handoff Telegram — NuvioTV-Lite-TG

> **Fecha de este corte:** 2026-12-03
> **Rama base:** `dev` @ `d63434389`
> **Identidad de build:** `com.nuvio.tv.lite` · `versionCode 10034` · `2.4.7-lite-tg.1`
> **Upstream de referencia:** `hackerslash/NuvioTV-Lite` @ `v2.4.7-lite`
> **Estado de despliegue:** el código está en 2.4.7; los dispositivos siguen en 2.4.0 (`10033`) hasta que se valide en el HY310. Motivos, riesgos y decisiones abiertas en [`06-estado-tras-sync-2.4.7.md`](06-estado-tras-sync-2.4.7.md).

Este directorio es el **contexto de continuidad** del fork `mjcm-dev/NuvioTV-Lite-TG`. Está escrito para que otra sesión, otro harness o otro modelo pueda:

1. Entender qué se cambió respecto a NuvioTV-Lite y **seguir sincronizando** el fork con upstream sin romper Telegram.
2. Entender la feature Telegram de punta a punta: **conectar, buscar y reproducir**.
3. **Reproducir el algoritmo de búsqueda** en otra aplicación (por ejemplo ARVIO) sin arrastrar toda la app.

No es una spec de producto: es documentación de **implementación real**, con nombres de fichero, constantes y comportamientos verificados en el árbol actual. Cuando el código y este documento discrepen, manda el código; si encuentras una discrepancia, actualiza el documento en el mismo PR.

---

## 1. Orden de lectura

| # | Documento | Para qué |
|---|---|---|
| 1 | [`01-delta-y-sync-upstream.md`](01-delta-y-sync-upstream.md) | Qué añade el fork, mapa de ficheros, ritual `TG-START`/`TG-END`, runbook de merge con upstream, releases y OTA, riesgos conocidos. |
| 2 | [`02-feature-telegram.md`](02-feature-telegram.md) | Feature completa: estados de conexión, integración con la búsqueda de streams, reproducción por ventanas, caché, resume, ajustes, logs y fallos. |
| 3 | [`03-algoritmo-de-busqueda.md`](03-algoritmo-de-busqueda.md) | Algoritmo de búsqueda en profundidad: semillas, variantes, queries, parseo S/E, scoring, fallback por canal, idioma/región, filtros de fichero y ranking. |
| 4 | [`04-portar-a-otra-app.md`](04-portar-a-otra-app.md) | Cómo extraer la búsqueda y el playback a otra app (ARVIO u otra), contratos, orden de port, qué NO copiar y licencia. |
| 5 | [`05-runbook-build-test-release.md`](05-runbook-build-test-release.md) | Comandos de build, tests, instalación en dispositivos, logs, release/OTA y troubleshooting. |
| 6 | [`06-estado-tras-sync-2.4.7.md`](06-estado-tras-sync-2.4.7.md) | **Estado vigente:** código en 2.4.7 y dispositivos en 2.4.0, por qué no se revirtió el merge, qué está verificado, qué falta medir y qué decisiones siguen abiertas. |
| 7 | [`07-diagnostico-busqueda-tg.md`](07-diagnostico-busqueda-tg.md) | Herramienta `tools/tg-diag/` para reproducir la búsqueda fuera del APK, paridad verificada con el Kotlin y hallazgos (títulos derivados aceptados, presupuesto de queries con `imdbId`). |

Si solo tienes 10 minutos, lee el apartado 2 de este README y el diagrama del apartado 4.

---

## 2. Modelo mental en una página

```
NuvioTV-Lite (upstream)  ──merge──▶  NuvioTV-Lite-TG
                                      ├─ capa TG (código propio)
                                      ├─ identidad de release propia
                                      └─ OTA contra este repo
```

**La app sigue siendo NuvioTV-Lite.** El fork no reescribe la app: le añade una fuente de streams llamada `Telegram` y una capa de reproducción que lee ficheros de Telegram como si fueran un fichero local.

### Flujo de búsqueda (resumen)

```
Película/serie abierta
  └─ StreamRepositoryImpl
       ├─ resuelve títulos/año/imdb (TMDB + meta cacheada + addon primario)
       ├─ aplica toggles de idioma y región (ES vs LatAm)
       └─ TelegramRepositoryImpl.searchStreams(...)
            ├─ expande variantes de título (cabecera, cola, siglas, de-abreviaturas)
            ├─ genera hasta 14/18 queries y las lanza contra TDLib
            │    (SearchMessages: documentos + vídeos, 100 por query)
            ├─ por cada mensaje: extrae fichero, filtra tamaño/extensión,
            │    parsea S/E/calidad/año, puntúa título y aplica umbrales
            ├─ si una serie se queda a 0: fallback por canal/carpeta
            └─ ordena por score → idioma/región → calidad → tamaño
  └─ resultados → AddonStreams("Telegram") → lista de fuentes
```

### Flujo de reproducción (resumen)

```
Stream.url = http://127.0.0.1:0/tg/<chatId>/<messageId>/<fileId>
  └─ PlayerMediaSourceFactory detecta host 127.0.0.1
       └─ TelegramDataSource (Media3 DataSource)
            └─ TgDownloadSessionManager
                 ├─ un único cursor DownloadFile por fileId (single-flight)
                 ├─ ventana adaptativa alrededor del playhead
                 ├─ lee solo bytes verificados del temp de TDLib
                 └─ stall 30 s → IOException → reintento de ExoPlayer
```

### Las tres reglas que nunca se deben romper

1. **Un solo `DownloadFile` activo por `fileId`.** Una segunda orden cancela la primera. El dueño del cursor es `TgDownloadSessionManager`; `TelegramDataSource.open()` y `read()` **nunca** emiten descargas.
2. **No leer fuera de los bytes verificados.** `local.downloadOffset + local.downloadedPrefixSize` (push de `UpdateFile`) o `GetFileDownloadedPrefixSize`. Leer fuera devuelve basura, y el extractor MP4 revienta con `Invalid NAL length`.
3. **Nunca devolver EOF prematuro.** Si el reproductor pide una posición que aún no está en disco, se espera de forma acotada; al expirar se lanza una `IOException` para que ExoPlayer reintente, nunca `-1`/fin de stream.

---

## 3. Mapa rápido del código

| Ruta | Qué es |
|---|---|
| `app/src/main/java/com/nuvio/tv/core/telegram/` | Módulo TG completo (14 ficheros). Casi todo es `TG-ONLY-FILE`. |
| `TelegramMediaParser.kt` | Parseo de nombres de fichero (S/E, calidad, año, limpieza) y normalización. |
| `TelegramTitleMatcher.kt` | Scoring título esperado vs título del fichero. |
| `TelegramRegion.kt` | Bucket ES/LatAm/Other y prioridad de títulos TMDB. |
| `TgWindowConfig.kt` / `TgSeekPolicy.kt` | Política pura de ventana, histéresis, espacio y rotación. |
| `TgDownloadSessionManager.kt` | Dueño del cursor TDLib, single-flight, esperas, freno de disco, rotación. |
| `TelegramDataSource.kt` | `DataSource` de Media3 que lee el temp de TDLib. |
| `TelegramStorageManager.kt` | Techos de caché, LRU, pinning del fichero en curso. |
| `TelegramClientManager.kt` | Singleton TDLib, auth QR/teléfono/2FA, `sendRequest`. |
| `TelegramCredentials.kt` | API ID/hash por dispositivo (SharedPreferences). |
| `data/repository/TelegramRepositoryImpl.kt` | **El algoritmo de búsqueda** (1.244 líneas). |
| `domain/repository/TelegramRepository.kt` | Contrato de entrada/salida de la búsqueda. |
| `data/local/TelegramSearchSettingsDataStore.kt` | 4 toggles por perfil. |
| `data/repository/StreamRepositoryImpl.kt` | Semillas TMDB/meta + job TG + mapeo a `Stream`. |
| `ui/screens/settings/telegram/` | Pantalla de conexión, estado y caché. |
| `ui/screens/player/PlayerMediaSourceFactory.kt` | Ruteo de la URL de loopback a `TelegramDataSource`. |
| `ui/screens/stream/StreamScreenViewModel.kt` | Resume por `chat+message` y caché de último enlace. |
| `tools/tg-diag/tg_search_diag.py` | Diagnóstico externo: reproduce la búsqueda y explica veredictos (doc 07). No entra en el build. |

---

## 4. Estado del fork en este corte

| Elemento | Valor |
|---|---|
| Rama | `dev` @ `d63434389` (protegida; todo por PR) |
| Último merge upstream | `v2.4.7-lite` (PR #39), que arrastra 2.4.5 y 2.4.6 de una vez |
| Última release | `v2.4.7-lite-tg.1` (`10034`, prerelease → sólo canal BETA) |
| Instalado en los dispositivos | `2.4.0-lite-tg.1` (`10033`); la 2.4.7 espera validación en el HY310 |
| Upstream pendiente | ninguno: `v2.4.7-lite` (`6ba23cb9d`) es el último tag |
| Marcadores TG | 222 `TG-START` / 222 `TG-END` (solo `app/*` + `local.example.properties`) |
| Tests TG | 63 (parser, matcher, región, credenciales, range, seek policy, error ilegible) |
| Test preexistente que falla | `LanguageNameAliasTest` (no es regresión TG) |

> **Aviso de estado:** `docs/CONTINUE_NuvioTV-Lite-TG.md` y `TELEGRAM_STREAMING_PLAN.md` son documentos históricos (septiembre/agosto 2026) y contienen datos ya obsoletos (versiones, IPs, “P2P OFF”). Este directorio los sustituye como fuente de continuidad. No los uses como verdad.

---

## 5. Convenciones de estos documentos

- **“Debe”** = invariante verificado en código; romperlo es un bug.
- **“Hoy”** = comportamiento del árbol en la fecha del corte, aunque sea mejorable.
- **“Riesgo”** = comportamiento correcto pero frágil, o deuda técnica conocida.
- Las rutas son relativas a la raíz del repo.
- Los ejemplos de log son literales de `Log.i`/`Log.d` del código (pueden variar en formato, no en contenido).
- Los números de línea no se citan: cambian con cada merge. Se citan nombres de función y constantes.
