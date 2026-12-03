# 01 — Delta del fork y sincronización con upstream

Este documento responde a dos preguntas:

1. **¿Qué tiene este fork que no tiene NuvioTV-Lite?**
2. **¿Cómo se integra una nueva versión de NuvioTV-Lite sin perder nada de eso?**

Si vas a tocar el fork por primera vez, lee también el README y el runbook de build/release (`05-runbook-build-test-release.md`).

---

## 1. Repos, remotos y reglas del juego

| Remoto | URL | Uso |
|---|---|---|
| `origin` | `git@github.com:mjcm-dev/NuvioTV-Lite-TG.git` | Fork propio. Es donde viven `dev`, las ramas y las releases. |
| `lite-upstream` | `https://github.com/hackerslash/NuvioTV-Lite.git` | Upstream Lite. Solo lectura; **nunca** se hace push. |

Reglas:

- `dev` está **protegida**. Todo entra por PR (aunque el PR lo abra y mergee el dueño del repo).
- No se desarrolla una feature directamente en `dev`.
- Los tags propios nunca reutilizan el tag de upstream: `<upstream>-tg.N` (p. ej. `v2.4.7-lite-tg.1`).
- El fork **no** cambia la app de sitio: mantiene la edición Lite y su package `com.nuvio.tv.lite`; lo que añade es la capa Telegram y la identidad de release/OTA propia.
- P2P/Nuvio Engine: la intención declarada es mantenerlo fuera del alcance del fork. **Ojo:** el estado real del árbol en este corte no lo garantiza (ver §8.1).

### Estado en la fecha del corte

```
dev                     1d9bb917e   (merge PR #39: upstream v2.4.7-lite; PR #40: docs de estado)
último tag upstream     v2.4.7-lite  (6ba23cb9d)
tags upstream ya fuera  ninguno: 2.4.5, 2.4.6 y 2.4.7 entraron en el merge de v2.4.7
última release fork     v2.4.7-lite-tg.1 (10034, prerelease)
instalado en flota      2.4.0-lite-tg.1 (10033) — rollout pendiente
```

La rama `sync/upstream-v2.4.7-lite` sigue existiendo y apunta al commit del merge (`508186476`): es el punto de restauración si hubiera que deshacer. Para el siguiente salto, crea una rama nueva desde `dev` con el nombre del tag nuevo.

---

## 2. Qué añade el fork (delta funcional)

### 2.1 Identidad de release y OTA

| Cambio | Dónde | Por qué |
|---|---|---|
| `GITHUB_OWNER`/`GITHUB_REPO` apuntan a `mjcm-dev/NuvioTV-Lite-TG` | `app/build.gradle.kts` (bloque TG) | La OTA in-app debe buscar releases del fork, no de Nuvio. |
| `versionCode` propio (10034) y `versionNameSuffix = "-lite-tg.N"` | flavor `lite` | Android necesita un `versionCode` creciente para actualizar; el sufijo permite distinguir iteraciones TG del mismo upstream. |
| Comparador OTA consciente de `-tg.N` | `updater/VersionUtils.kt` (bloque TG) | Sin esto, el updater compara `2.4.7-lite-tg.1` con `2.4.7-lite` y puede reofrecer la misma release para siempre. |
| Gate de firma antes de instalar | `updater/ApkInstaller.kt` + `UpdateViewModel.kt` (bloques TG) | Evita instalar un APK con firma distinta; conserva el gate propio sobre el flujo de sesión de upstream. |
| Workflow `Build Lite Edition` | `.github/workflows/lite-build.yml` | Construye `assembleLiteRelease` y publica la release; el tag se deriva del `versionName`. |

**Regla de oro del versionado:** el bump de `versionCode` y el bump de `versionNameSuffix` van **en el mismo commit**. Si no, el APK instalado declara una versión y el tag declara otra, y la OTA entra en bucle.

### 2.2 Módulo Telegram (código nuevo)

Casi todo vive en `app/src/main/java/com/nuvio/tv/core/telegram/` y en dos ficheros de repositorio:

| Área | Ficheros |
|---|---|
| Parseo y scoring | `TelegramMediaParser.kt`, `TelegramTitleMatcher.kt`, `TelegramRegion.kt` |
| TDLib | `TelegramClientManager.kt`, `TelegramCredentials.kt`, `TelegramAuthState.kt` |
| Streaming | `TelegramDataSource.kt`, `TgDownloadSessionManager.kt`, `TgWindowConfig.kt`, `TgSeekPolicy.kt`, `TelegramStorageManager.kt`, `TelegramStreamProxy.kt` |
| Búsqueda | `data/repository/TelegramRepositoryImpl.kt`, `domain/repository/TelegramRepository.kt` |
| Ajustes | `data/local/TelegramSearchSettingsDataStore.kt` |
| UI | `ui/screens/settings/telegram/TelegramAuthScreen.kt`, `TelegramAuthViewModel.kt` |
| Tests | `app/src/test/java/com/nuvio/tv/core/telegram/` (6 clases) + `TgUnreadableSourceErrorTest.kt` |

`TelegramStreamProxy` **no es un servidor HTTP**: es un builder de URLs de loopback (`http://127.0.0.1:0/tg/...`). El NanoHTTPD que hubo en una fase anterior se eliminó. La lectura la hace `TelegramDataSource` directamente sobre el fichero temporal de TDLib.

### 2.3 Integración con la app existente

| Punto | Fichero | Qué hace |
|---|---|---|
| Arranque de sesión persistida | `NuvioApplication.kt` | `resumePersistedSession()` solo si existe `tdlib/td.binlog`; no paga TDLib si nunca se vinculó. |
| Binding Hilt | `core/di/RepositoryModule.kt` | `TelegramRepositoryImpl` como `TelegramRepository`. |
| Job de búsqueda | `data/repository/StreamRepositoryImpl.kt` | Un job más en el `coroutineScope` de fuentes; resuelve semillas y mapea a `AddonStreams("Telegram")`. |
| Disponibilidad de reproducción | `core/streams/PlaybackAvailability.kt` + `ui/components/PlaybackAvailabilityProvider.kt` | Una cuenta TG vinculada hace que películas/series sigan siendo reproducibles aunque no haya addons. |
| Navegación y ajustes | `Screen.kt`, `NuvioNavHost.kt`, `SettingsCatalog.kt`, `SettingsScreen.kt` | Entrada “Cuenta de Telegram” bajo SERVICES. |
| Sincronización de perfiles | `core/sync/ProfileSettingsSyncService.kt` | Los 4 toggles de búsqueda viajan en el blob del perfil; credenciales y sesión **no**. |
| Strings | `res/values*/strings.xml` | Textos ES/EN/ES-419 dentro de bloques TG. |
| ProGuard | `app/proguard-rules.pro` | `-keep` del binding JNI `org.drinkless.tdlib.**`. |

### 2.4 Reproducción y resume

| Punto | Fichero | Qué hace |
|---|---|---|
| Ruteo de URL | `ui/screens/player/PlayerMediaSourceFactory.kt` | Host `127.0.0.1` → `ProgressiveMediaSource` con `TelegramDataSource.Factory`. |
| LoadControl específico | `PlayerRuntimeControllerInitialization.kt` | Buffer 32 MB, 15–90 s, back-buffer 2 s para TG. |
| Error visible | `PlayerRuntimeControllerPlaybackEvents.kt` | Fuente TG que termina sin frame y sin error → mensaje “formato ilegible, prueba con otra fuente”. |
| Resume estable | `StreamScreenViewModel.kt` | Identidad `chat+message`, no `fileId`; caché de último enlace 30 días. |
| Metadatos de sesión | `PlayerMediaSessionMetadata.kt` | Título/artista a partir del nombre TG. |

---

## 3. Inventario de ficheros y marcadores

### 3.1 Ficheros 100 % TG (`TG-ONLY-FILE`)

La primera línea es `// TG-ONLY-FILE: ...` (o `<!-- ... -->` en Markdown). En un merge, **el fichero entero se conserva tal cual**; si upstream crea un fichero con la misma ruta, se compara a mano.

```
app/src/main/java/com/nuvio/tv/core/telegram/*.kt                (13 ficheros)
app/src/main/java/com/nuvio/tv/data/local/TelegramSearchSettingsDataStore.kt
app/src/main/java/com/nuvio/tv/data/repository/TelegramRepositoryImpl.kt
app/src/main/java/com/nuvio/tv/domain/repository/TelegramRepository.kt
app/src/main/java/com/nuvio/tv/ui/screens/settings/telegram/*.kt  (2 ficheros)
app/src/test/java/com/nuvio/tv/core/telegram/*.kt                (6 ficheros)
app/src/test/java/com/nuvio/tv/ui/screens/player/TgUnreadableSourceErrorTest.kt

app/src/main/java/org/drinkless/tdlib/Client.java
app/src/main/java/org/drinkless/tdlib/TdApi.java
app/src/main/jniLibs/armeabi-v7a/libtdjni.so
```

> El binding `org/drinkless/tdlib` y la `.so` no llevan marcador en la cabecera (son vendorizados), pero son igual de intocables: si upstream no los trae, se conservan; si los trae, se comparan versión a versión.

### 3.2 Ficheros compartidos con bloques `TG-START` / `TG-END`

En la fecha del corte hay **222 pares**. Los más importantes:

| Fichero | Bloques | Contenido TG |
|---|---:|---|
| `data/repository/TelegramRepositoryImpl.kt` | 46 | Todo el algoritmo (el fichero es TG-only, pero se marca por dentro para revisiones). |
| `ui/screens/settings/telegram/TelegramAuthScreen.kt` | 24 | UI de conexión y ajustes. |
| `ui/screens/stream/StreamScreenViewModel.kt` | 22 | Resume TG, claves de caché, orden preferente. |
| `data/repository/StreamRepositoryImpl.kt` | 13 | Semillas TMDB, job TG, mapeo de streams. |
| `ui/screens/stream/StreamScreen.kt` | 9 | Badge/pill de resume preferente. |
| `app/build.gradle.kts` | 6 | Identidad, OTA, claves TMDB/TG. |
| `ui/screens/settings/SettingsScreen.kt` | 6 | Sección Telegram y toggles. |
| `ui/screens/settings/telegram/TelegramAuthViewModel.kt` | 6 | Estado de auth + caché. |
| `core/telegram/TelegramClientManager.kt` | 5 | Credenciales por dispositivo, push de `UpdateFile`. |
| `data/local/TelegramSearchSettingsDataStore.kt` | 4 | 4 toggles por perfil. |
| `ui/components/PlaybackAvailabilityProvider.kt` | 5 | TG como fuente disponible. |
| `updater/UpdateViewModel.kt` | 5 | Observabilidad y gate de firma. |
| `core/telegram/TelegramStorageManager.kt` | 3 | Pinning/eviction. |
| `ui/screens/player/PlayerMediaSourceFactory.kt` | 3 | Ruteo loopback. |
| `core/di/RepositoryModule.kt` | 3 | Binding. |
| Resto | 1–2 | Imports, strings, tests, navegación, versión. |

### 3.3 Comprobación mecánica

```bash
# Deben coincidir y no bajar tras un merge
git grep -c "TG-START" -- 'app/*' 'local.example.properties' | awk -F: '{s+=$2} END {print "START", s}'
git grep -c "TG-END"   -- 'app/*' 'local.example.properties' | awk -F: '{s+=$2} END {print "END", s}'

# Lista de ficheros TG-only
git grep -l "TG-ONLY-FILE" -- 'app/*' | sort
```

El documento `docs/telegram-release-strategy.md` se autoexcluye del conteo porque menciona los marcadores en prosa. Los documentos de este directorio también los mencionan: no los incluyas en el `git grep` de verificación.

---

## 4. Contrato de marcadores

### 4.1 Sintaxis

```kotlin
// TG-START: <motivo corto> (re-apply on upstream merge)
...código TG...
// TG-END
```

```xml
<!-- TG-START: <motivo> (re-apply on upstream merge) -->
...
<!-- TG-END -->
```

```properties
# TG-START: <motivo> (re-apply on upstream merge)
...
# TG-END
```

### 4.2 Qué va dentro y qué no

**Dentro:**

- Código que no existiría sin Telegram.
- Modificaciones a código upstream necesarias para TG (un `if`, un import, un parámetro, una rama).
- Strings, entradas de menú, tests y reglas ProGuard de TG.

**Fuera:**

- Cambios de estilo, refactors o fixes que no son de TG. Si upstream los acepta, deben llegar por upstream, no escondidos en un bloque TG.
- Secretos. Nunca `API_ID`/`API_HASH`/`TMDB_API_KEY` reales en el repo. `local.dev.properties` está ignorado; `local.example.properties` va vacío.

**Regla de resolución de conflictos:** ante la duda, **gana upstream** y se re-aplica encima el bloque TG. Si un bloque TG ya no encaja porque upstream cambió la estructura, se adapta el bloque (no se revierte upstream).

### 4.3 Por qué este ritual

Sin marcadores, cada merge de una app grande se convierte en arqueología. Con marcadores:

- El conflicto se localiza en decenas de líneas concretas.
- Se puede revisar el diff TG de un merge anterior (`git diff <sync-anterior>..<sync-nuevo>`).
- Se puede verificar de forma mecánica que no se ha perdido ningún bloque.

---

## 5. Runbook: integrar una nueva release de upstream

Ejemplo con `v2.4.8-lite` (el siguiente salto). Sustituye el tag por el que toque.

### Paso 0 — Preparación

```bash
cd /Users/manuel/Development/NuvioTV-Lite-TG
git fetch origin --prune
git fetch lite-upstream --tags
git switch dev
git pull --ff-only origin dev
git status                      # debe estar limpio
git log --oneline -5
```

Comprueba qué tags nuevos hay:

```bash
git tag --sort=-creatordate | head -10
git log --oneline v2.4.7-lite..v2.4.8-lite | head -40
```

### Paso 1 — Rama de sincronización

```bash
git switch -c sync/upstream-v2.4.8-lite
```

### Paso 2 — Merge (nunca rebase en `dev`)

```bash
git merge v2.4.8-lite --no-edit
```

Se esperan conflictos en los ficheros compartidos. Los ficheros `TG-ONLY-FILE` no deberían conflictuar salvo que upstream cree la misma ruta.

### Paso 3 — Resolver conflictos

Orden recomendado:

1. **Ficheros sin TG** → quédate con upstream (`git checkout --theirs <file>` y `git add`).
2. **Ficheros con bloques TG** → abre el conflicto, quédate con la estructura de upstream y vuelve a insertar los bloques TG en el sitio equivalente.
3. **`app/build.gradle.kts`** → resuelve dependencias/flavors con upstream y re-aplica:
   - `GITHUB_OWNER`/`GITHUB_REPO` del fork,
   - `versionCode` propio,
   - `versionName` = versión upstream,
   - `versionNameSuffix = "-lite-tg.1"`,
   - bloques de `TMDB_API_KEY` y `TELEGRAM_API_*`,
   - cualquier bloque TG de dependencias o source sets.
4. **`UpdateViewModel.kt` / `ApkInstaller.kt`** → conserva el gate de firma TG y la observabilidad; descarta duplicados de instalación que upstream haya podido añadir.
5. **`StreamRepositoryImpl.kt`** → el job TG y las semillas deben seguir compilando con la nueva firma de `getStreams`/`Flow`. Si upstream cambió el pipeline, adapta el bloque, no lo elimines. **Si upstream añade un job propio, el contador `totalJobs` suma uno más**: en 2.4.7 pasó de `+2` a `+3` por el job de Usenet, y con el número viejo el canal de resultados se cierra antes de tiempo y se pierden los streams del último emisor.
6. **`StreamScreenViewModel.kt` / `StreamScreen.kt`** → conserva `preferredResumeStreamUrl`, `streamUrlMatchesPreferred`, `telegramScopeKey`, las claves de caché con episodio y el badge.
7. **Player** → conserva el ruteo `127.0.0.1`, el `LoadControl` TG y el error de fuente ilegible. El ruteo TG tiene que ir **antes** de cualquier rama de loopback genérica que upstream añada (en 2.4.7 apareció `directLoopback`, que también matchea `127.0.0.1`): si va después, la URL de Telegram acaba con la factoría HTTP en vez de `TelegramDataSource`.
8. **Strings** → re-aplica los bloques en los tres `values*`; si upstream renombró una clave, renómbrala también en el bloque TG.

Trucos:

```bash
# Ver solo lo que el fork añadió respecto al upstream anterior
git diff v2.4.7-lite..HEAD -- app/src/main/java/com/nuvio/tv/core/telegram

# Ver cómo estaba un fichero en el merge anterior
git show sync/upstream-v2.4.7-lite:app/src/main/java/com/nuvio/tv/data/repository/StreamRepositoryImpl.kt

# Ver conflictos pendientes
git diff --name-only --diff-filter=U
```

### Paso 4 — Verificación mecánica

```bash
git grep -c "TG-START" -- 'app/*' 'local.example.properties' | awk -F: '{s+=$2} END {print "START", s}'
git grep -c "TG-END"   -- 'app/*' 'local.example.properties' | awk -F: '{s+=$2} END {print "END", s}'
git grep -l "TG-ONLY-FILE" -- 'app/*' | wc -l
```

Los dos conteos deben coincidir y no bajar respecto al merge anterior (222 en este corte). Si bajan, falta un bloque.

### Paso 5 — Build y tests

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
export NUVIO_RELEASE_KEY_ALIAS=nuvio \
       NUVIO_RELEASE_KEY_PASSWORD=nuvio-dev-2026 \
       NUVIO_RELEASE_STORE_PASSWORD=nuvio-dev-2026

./gradlew :app:assembleLiteDebug -x lintVitalLiteDebug
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.core.telegram.*'
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.updater.*'
```

Criterio:

- Build OK.
- 63 tests TG OK.
- El fallo conocido `LanguageNameAliasTest` puede seguir fallando; **no es regresión**.
- Si hay un fallo nuevo, no se mergea.

### Paso 6 — CHANGELOG

Añade la sección arriba del todo, con el formato existente:

```markdown
## v2.4.8-lite-tg.1 — AAAA-MM-DD

- TG port of upstream `v2.4.8-lite`: <resumen upstream>.
- Merge fixes: <qué bloques TG hubo que adaptar>.
- All TG blocks re-applied (222/222 `TG-START`/`TG-END`). Installs as `com.nuvio.tv.lite`, `versionCode` 10035.
```

> En el sync de 2.4.7 el CHANGELOG decía "P2P engine stays OFF in this fork" y **no era cierto**: el flavor `lite` hereda `FEATURE_TORRENT_ENABLED=true` desde upstream. No copies esa frase de plantillas antiguas (ver §8.1).

El workflow de release lee **solo la primera sección `##`** del CHANGELOG como notas de la release. Si la sección está mal, la release sale sin notas.

### Paso 7 — Commit y PR

```bash
git add -A
git commit -m "sync(upstream): merge v2.4.8-lite as 2.4.8-lite-tg.1 (10035)"
git push -u origin sync/upstream-v2.4.8-lite
```

Abre el PR a `dev` con:

- Base `dev`, compare la rama.
- Título: `sync(upstream): v2.4.8-lite → 2.4.8-lite-tg.1`.
- Cuerpo: upstream tag, resumen de conflictos, build/tests, marcadores, riesgos.
- Merge con **“Create a merge commit”** (no squash): conserva el merge de dos padres y hace auditable el salto.

### Paso 8 — Release

Una vez mergeado el PR y con CI verde en `dev`:

1. GitHub → Actions → **Build Lite Edition** → *Run workflow*:
   - `publish_release`: `true`
   - `release_tag`: **vacío** (se deriva del `versionName`, p. ej. `v2.4.8-lite-tg.1`)
   - `prerelease`: deja el valor por defecto.
2. El workflow compila `assembleLiteRelease`, publica los APKs y crea el tag.
3. **Ojo:** el workflow marca como prerelease cualquier tag que, tras quitar `-lite`, contenga un `-`. `2.4.8-lite-tg.1` → `2.4.8-tg.1` → **prerelease**. Es el comportamiento actual y deliberado; no lo cambies sin decidir antes cómo afecta al canal STABLE.
4. Canal BETA ve la release; STABLE (`/releases/latest`) **no** ve una prerelease.

### Paso 9 — OTA

- Instala la release anterior en un dispositivo de prueba.
- Canal BETA → buscar actualización → debe ofrecer la nueva.
- Instala, comprueba que el `versionName` instalado lleva `-tg.N` y que no vuelve a ofrecer la misma.
- Prueba una película TG y una serie TG (búsqueda + seek).

---

## 6. Puntos calientes de conflicto

| Fichero | Qué suele pasar | Qué hacer |
|---|---|---|
| `app/build.gradle.kts` | Upstream cambia versiones/dependencias; el fork tiene identidad y claves. | Estructura upstream + bloques TG. Nunca dejes `versionCode`/`versionNameSuffix` de upstream. |
| `UpdateViewModel.kt` | Upstream reescribe el flujo de descarga/instalación. | Conserva el gate de firma y los logs TG; elimina la instalación duplicada. |
| `StreamRepositoryImpl.kt` | Upstream cambia el pipeline de addons/plugins. | Reinserta el job TG en el `coroutineScope` y adapta `resolveTmdbTitles`/`buildTelegramAddonStreams`. |
| `StreamScreenViewModel.kt` | Upstream reescribe resume y caché. | Conserva claves con episodio, `preferredResumeStreamUrl` y matching `chat+message`. |
| `PlayerRuntimeController*` | Upstream cambia buffers o el ciclo de vida. | Conserva `LoadControl` TG y el error de fuente ilegible. |
| `PlaybackAvailability.kt` | Upstream añade fuentes. | TG debe seguir contando como fuente para movie/series. |
| `ProfileSettingsSyncService.kt` | Upstream añade features al blob. | Mantén `TelegramSearchSettingsDataStore.FEATURE` en la lista. |
| `strings.xml` | Upstream renombra/elimina claves. | Reaplica el bloque TG con las claves nuevas. |
| `proguard-rules.pro` | Upstream añade reglas. | Mantén el `-keep` del binding TDLib. |
| `local.example.properties` | Upstream añade claves. | Mantén el bloque TG con `TELEGRAM_API_ID=0` y hash vacío. |

---

## 7. Cómo añadir una feature TG nueva sin romper el ritual

Checklist:

1. **Lógica pura primero.** Si es parseo/scoring/política, ponla en `core/telegram/` y acompáñala de tests JVM. Así sobrevive a merges y se puede portar a otra app.
2. **Fichero nuevo → `TG-ONLY-FILE`.** No lo mezcles con lógica upstream.
3. **Fichero compartido → bloque `TG-START`/`TG-END`.** Cuanto más pequeño, mejor.
4. **Ajuste de usuario → `TelegramSearchSettingsDataStore`.** Es por perfil y se sincroniza; no lo metas en `SharedPreferences` (eso es solo para credenciales de dispositivo).
5. **Texto → los tres `values*`.** ES, ES-419 y EN; dentro de bloque TG.
6. **Entrada de UI → `SettingsCatalog`/`SettingsScreen`** dentro de bloque TG.
7. **Logs:** usa `Log.i`/`Log.d` con prefijos estables (`TELEGRAM_GATE`, `TgSession`, `TgDataSource`, `TelegramRepo`). No loguees tokens, hashes, teléfonos ni rutas sensibles.
8. **Tests:** si tocas el algoritmo, añade un caso en `TelegramMediaParserTest`/`TelegramTitleMatcherTest`/`TelegramRegionTest` y verifica los 63.
9. **Documenta:** si cambias constantes o umbrales, actualiza `03-algoritmo-de-busqueda.md` en el mismo PR.

---

## 8. Deuda técnica y riesgos conocidos

### 8.1 P2P: el documento y el código no coinciden

`AGENTS.md` y el CHANGELOG dicen que P2P/Nuvio Engine queda OFF en el fork (`FEATURE_TORRENT_ENABLED=false`). **En el árbol actual eso no está garantizado:** el flavor `lite` no fuerza el flag y hereda el default `true`; el `BuildConfig` de `liteDebug` generado para 2.4.7 tiene `FEATURE_TORRENT_ENABLED = true`. Upstream habilitó P2P en Lite en el commit `a022dd49d` (“ship P2P streaming on the Nuvio Engine”), que **eliminó** el override `false` del flavor.

En 2.4.7 esto además creció: el APK de `lite` ya empaqueta el motor (`libnuvio_engine.so`), el sidecar de Usenet (`libnuvio_usenet.so`, que corre como **proceso aparte** en cuanto hay proveedor configurado) y el motor de audio-sync (`libonnxruntime.so` + `libsherpa-onnx-jni.so`). Consecuencia: "que el motor no se empaquete" **ya no es alcanzable** sin trabajo de build; lo que sí se puede controlar es que no se active.

Qué hacer:

- Si la intención de producto sigue siendo OFF, añade explícitamente `buildConfigField("boolean", "FEATURE_TORRENT_ENABLED", "false")` en el flavor `lite` y verifica que el motor no se activa en runtime (el empaquetado seguirá ahí).
- Si se acepta P2P en Lite, actualiza `AGENTS.md` y el CHANGELOG para que dejen de mentir.
- **No lo cambies a ciegas dentro de un PR de sincronización**: es una decisión de producto, no un conflicto mecánico.

### 8.2 Documentación histórica obsoleta

- `docs/CONTINUE_NuvioTV-Lite-TG.md`: estado de septiembre, versiones 1.4.x, IPs antiguas.
- `TELEGRAM_STREAMING_PLAN.md`: plan de agosto, con el bug de `priority=1000` ya corregido.
- `docs/telegram-requirements.md`: sigue siendo la **spec funcional** válida, pero algunas notas de implementación (FASE 0–5, NanoHTTPD) son históricas.

Este directorio (`docs/telegram-handoff/`) es la fuente de continuidad. Si un documento viejo contradice el código, gana el código.

### 8.3 `TelegramStreamProxy` es un stub

`port = -1`, `isRunning = false`, `start()/stop()` vacíos. No hay servidor HTTP. Si un agente nuevo asume que existe un proxy en `127.0.0.1:<puerto>`, va a perder tiempo. La URL solo codifica identidad; el `DataSource` hace el resto.

### 8.4 El truncado de variantes puede comerse mejoras

`buildCandidateTitles` expande cada título con cabecera/cola/siglas/de-abreviatura y luego hace `take(6)`. La expansión es en profundidad por título: un título con muchas variantes puede ocupar varios slots y dejar fuera los siguientes títulos. Está documentado en `03-algoritmo-de-busqueda.md` (§4.2). Si añades una variante nueva, mide el impacto: puede mejorar un caso y empeorar el recall de títulos 4–6.

### 8.5 `docs/telegram-requirements.md` vs implementación

La spec pide “hasta ~6 títulos y ~14 términos”. La implementación los respeta, pero el orden efectivo de las variantes y el truncado no están descritos allí. Este handoff sí.

### 8.6 TDLib y ABI

Solo hay `libtdjni.so` para `armeabi-v7a`. En `arm64-v8a`/`x86_64` la librería no carga y Telegram queda `Unavailable` (sin crash). Si en el futuro se quiere soportar más ABIs, hay que añadir las `.so` y verificar el tamaño del APK.

### 8.7 El paquete de debug y el de release conviven

- Release: `com.nuvio.tv.lite`.
- Debug: `com.nuviodebug.com` (por `variant.applicationId.set`).
- No son actualizables entre sí. Para validar OTA, usa el release.

### 8.8 DHCP y dispositivos

Las IPs de los dispositivos cambian. `AGENTS.md` cita `192.168.5.171` para el proyector, pero la flota histórica usa `192.168.1.x`. Verifica siempre con `adb devices` / `sdb devices` antes de instalar. No hagas `adb uninstall` ni `pm clear` sin permiso explícito.

---

## 9. Definición de “sincronización terminada”

- [ ] Merge de upstream resuelto sin revertir cambios upstream.
- [ ] `TG-START` == `TG-END` y ≥ valor anterior (222).
- [ ] Ficheros `TG-ONLY-FILE` intactos o adaptados conscientemente.
- [ ] `assembleLiteDebug` OK.
- [ ] 63 tests TG OK; únicamente falla el test preexistente conocido.
- [ ] Identidad de build correcta: `versionCode` nuevo, `versionName` = upstream, sufijo `-lite-tg.1`.
- [ ] CHANGELOG con la sección nueva.
- [ ] PR mergeado con merge commit.
- [ ] Release publicada con tag derivado del `versionName`.
- [ ] OTA probada en un dispositivo real (BETA).
- [ ] Película TG y serie TG reproducen con seek.
