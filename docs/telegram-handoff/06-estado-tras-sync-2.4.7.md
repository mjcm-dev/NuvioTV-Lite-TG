# 06 — Estado tras el sync 2.4.7: qué está en el código y qué no

> **Fecha de este corte:** 2026-12-03
> **Rama base:** `dev` @ `baffdda9e`
> **Identidad de build:** `com.nuvio.tv.lite` · `versionCode 10034` · `2.4.7-lite-tg.1`
> **Upstream de referencia:** `hackerslash/NuvioTV-Lite` @ `v2.4.7-lite` (`6ba23cb9d`)

Este documento existe por una razón concreta: **el código ya está en 2.4.7 pero los dispositivos siguen en 2.4.0**, y esa separación entre "lo que hay en `dev`" y "lo que hay instalado" es deliberada, no un olvido. Los demás documentos de este directorio (`01`–`05`) ya están alineados con el corte 2.4.7; cuando este documento y ellos discrepen sobre el **estado**, manda este, y para el **comportamiento** manda siempre el código.

---

## 1. TL;DR

| Pregunta | Respuesta |
|---|---|
| ¿En qué versión está el código de `dev`? | **2.4.7-lite-tg.1**, `versionCode 10034` |
| ¿En qué versión están los dispositivos? | **2.4.0-lite-tg.1**, `versionCode 10033` |
| ¿Se ha revertido el merge? | **No.** Y no debe revertirse (apartado 5) |
| ¿Alguien recibe la 2.4.7 por OTA? | **No.** Es prerelease y no hay usuarios en el canal BETA |
| ¿Está publicada la release? | **Sí**: `v2.4.7-lite-tg.1`, prerelease, 2026-12-03, con el APK verificado con `aapt2` |
| ¿Qué falta para decidir? | Probar 2.4.7 en el HY310 y medir RAM, arranque y disco (apartado 8) |
| ¿Qué está roto? | Nada conocido. 2 fallos de test, uno preexistente y otro que falla igual en upstream |

---

## 2. Qué hay en `dev` ahora mismo

```
1d9bb917e  Merge pull request #40 from mjcm-dev/docs/estado-sync-2.4.7   ← punta de dev
baffdda9e  Merge pull request #39 from mjcm-dev/sync/upstream-v2.4.7-lite  ← sobre este se construyó la release
  ├─ 0a234a9ed  Merge pull request #38 from mjcm-dev/docs/telegram-handoff
  │    └─ 251a46316  docs(telegram): add continuity handoff for the TG fork
  └─ 508186476  merge: upstream v2.4.7-lite (2.4.5 -> 2.4.7, upstream 1.2.0-beta.4)
       ├─ 7626c2e11  (dev antes del sync: 2.4.0-lite-tg.1)
       └─ 6ba23cb9d  (tag upstream v2.4.7-lite)
```

- El merge `508186476` es un **merge real de dos padres**, no un squash: la historia de upstream sigue en el repo.
- Arrastra tres releases de upstream de golpe: **2.4.5 → 2.4.6 → 2.4.7**, base upstream `1.2.0-beta.4`. 850 ficheros, ~238k inserciones.
- La rama `sync/upstream-v2.4.7-lite` sigue publicada en `origin` apuntando a `508186476`. Es el punto de restauración si algún día hace falta.
- La rama `docs/telegram-handoff` está mergeada (sigue publicada en `origin`, apuntando a `251a46316`); su contenido vive en este directorio.

### Identidad horneada en el mismo commit del merge

```
app/build.gradle.kts
  versionCode        10034          (antes 10033)
  versionName        2.4.7          (antes 2.4.0)
  versionNameSuffix  -lite-tg.1
  ⇒ tag derivado     v2.4.7-lite-tg.1
```

Verificado leyendo `output-metadata.json` tras `assembleLiteDebug` y `assembleLiteRelease`: los diez APKs (5 ABIs × debug/release) declaran `10034` / `2.4.7-lite-tg.1`.

---

## 3. Qué recibe el usuario: nada

El sync **no** ha llegado a ningún dispositivo, y no por falta de build sino porque el circuito de OTA no lo entrega. Está verificado en código, no asumido:

| Canal | Endpoint | Qué devuelve con `v2.4.7-lite-tg.1` |
|---|---|---|
| STABLE | `UpdateRepository.getLatestUpdate(STABLE)` → `GitHubReleaseApi.getLatestRelease` (`/releases/latest`) | La 2.4.0. GitHub **excluye** de `/releases/latest` toda release marcada como prerelease o draft |
| BETA | `getLatestUpdate(BETA)` → `getReleases` (`/releases`) + `ReleaseSelector.eligibleReleases` | La 2.4.7, pero **no hay ningún usuario en BETA** |

O sea: la prerelease existe, se puede descargar a mano desde GitHub, y el updater no la ofrece a nadie.

La release se publicó el **2026-12-03** por el workflow `Build Lite Edition` (run `47067300507`, disparado sobre `baffdda9e`, 21m31s, los nueve pasos en verde) con los cinco APKs. No me fié del tamaño: descargué el `armeabi-v7a` de la propia release y lo abrí con `aapt2`, que declara

```
package: name='com.nuvio.tv.lite' versionCode='10034' versionName='2.4.7-lite-tg.1'
```

Ese es el artefacto real que hay en la release, no el build local.

Además, el indicador de "no hay actualización" es explícito para este caso (`UpdateViewModel.noUpdateFeedback`): si el build instalado es prerelease y el canal es STABLE, la app dice *"Waiting for a stable release"* en vez de *"You're on the latest version"*. Ese texto ya está en las builds `-tg.N`.

**Si se quiere que ni siquiera sea descargable por error**: en GitHub, *Edit release* → *Save as draft*. Un draft desaparece de `/releases` y se puede volver a publicar con un clic. No hay que borrar nada ni tocar git.

---

## 4. La duda: ¿se puede pasar de 2.4.0 a 2.4.7 sin romper nada?

La duda es legítima y no está resuelta. Lo que sabemos:

### 4.1 Lo que juega a favor

El rango 2.4.0→2.4.7 trae fixes **específicos para cajas de 1 GB**, no por casualidad:

- `eed08f007` / `077ee8b4f`: presupuestos de memoria y caché de imágenes dimensionados desde el **heap estándar** en TVs low-RAM (antes se sobredimensionaban).
- `35269a980`: el reajuste de heap solo se aplica en dispositivos de 1 GB con `largeHeap` de 512 MB — exactamente el perfil del Allwinner H713.
- `48557a894` / `2cd82e788`: el back-buffer configurado se respeta en low-RAM salvo conversión DV7.
- `92ae40e54`: tier de memoria low-RAM (`DeviceMemoryTier`), con `streamFetchConcurrency = 3` en 1 GB.

Y el módulo TG **no ha cambiado**: `TgWindowConfig` (ventana 48–192 MB en disco, 16 MB atrás), `TgDownloadSessionManager` (un cursor por `fileId`) y `TelegramDataSource` están igual que en 2.4.0. Los 63 tests TG pasan.

### 4.2 Los tres riesgos reales, por orden de impacto

| # | Riesgo | Detalle | Mitigación |
|---|---|---|---|
| 1 | **Usenet** | `libnuvio_usenet.so` corre como **proceso aparte**. Con proveedor e indexador configurados hay un segundo proceso descargando durante la reproducción: en 1 GB es la vía directa a que el LMK mate la app | **No configurar proveedores** en el proyector. Sin configuración no arranca |
| 2 | **Audio-sync** | Añade `libonnxruntime.so` (15,4 MB) y `libsherpa-onnx-jni.so` (3,3 MB) | **Apagado por defecto** (`AudioSyncSettings.fallbackEnabled = false`) y el modelo no va empaquetado. Ocupa disco, no RAM, si no se activa |
| 3 | **Tamaño** | Release `armeabi-v7a`: **73,5 MB** (97,4 MB de `.so` sin comprimir + 31,3 MB de dex). Debug `armeabi-v7a`: 92,4 MB | Ninguna. En un proyector de 8–16 GB no es drama, pero el delta frente a 2.4.0 es real y compite con el caché TG |

### 4.3 Un cambio de comportamiento que no es de rendimiento

`resolveStreamForPlayback` de upstream llama a `preparePlaybackForStream(progressPercent)` **antes** de resolver cualquier fuente no externa, y eso es la pregunta de rewatch de Simkl. Con Simkl activo, ese diálogo aparece ahora también al abrir un stream de Telegram. Funciona, pero en un proyector con mando conviene comprobar que se maneja bien.

---

## 5. Por qué NO se revirtió el merge

Se planteó revertir para "dejar el repo como estaba". Se descartó, y conviene dejar escrito el motivo porque la tentación volverá:

1. **Revertir un merge de upstream envenena el siguiente sync.** `git revert -m 1 508186476` devuelve el árbol al contenido de 2.4.0, pero `v2.4.7-lite` **sigue siendo ancestro de `dev`**. Al mergear `v2.4.8-lite`, git calcula la base común en `v2.4.7-lite`, ve que "nosotros" tenemos contenido de 2.4.0 y "ellos" el de 2.4.8, y produce cientos de conflictos *modified by them / deleted by us* sobre los 850 ficheros. La única salida sería `git revert` del revert antes de cada sync — un paso que se olvida.
2. **Colisión de tag.** El workflow deriva el tag del propio build (`tag="v$version"`). Si `versionName` vuelve a `2.4.0` / `-lite-tg.1`, el tag derivado es `v2.4.0-lite-tg.1`, **que ya existe**: `gh release create` falla y el build no publica. Habría que inventar un `2.4.0-lite-tg.2` declarando 2.4.0 con `versionCode` 10034.
3. **`versionCode`.** 10034 ya está publicado; volver a 10033 obliga a decidir después si el siguiente release es 10034 (repetido) o 10035 (con un hueco que no corresponde a nada).
4. **No resolvía nada.** La preocupación real era "no empujar 2.4.7 a los dispositivos", y eso no requiere tocar git: no hay usuarios en BETA y no se instala.

**Decisión:** se queda el merge. El repo documenta la verdad (2.4.7), los dispositivos se quedan donde están (2.4.0), y la separación se resuelve por rollout, no por historia.

### 5.1 Si algún día hay que revertir de verdad

Solo dos escenarios lo justifican: (a) aparecen usuarios en BETA, o (b) al probar en el HY310 se rompe algo funcional (cuelgues, LMK, seek roto), no "pesa más".

```bash
git checkout -b revert/sync-2.4.7 origin/dev
git revert -m 1 508186476          # revierte el merge, no la historia
# PR a dev, y ANOTAR en AGENTS.md que el siguiente sync necesita revert-of-revert
```

Y antes de mergear ese revert, comprobar que la identidad no colisiona: `versionName` debe seguir siendo `2.4.7` con sufijo `-lite-tg.2` (o superior), no `2.4.0`.

---

## 6. Estado de la documentación de continuidad

El PR #38 (docs de handoff) se mergeó **antes** del sync, así que entraron describiendo 2.4.0. La deuda numérica que listaba la versión anterior de este apartado **está pagada**: se corrigió en el PR de cifras (rama `docs/numeros-2.4.7`, 2026-12-03).

| Fichero | Qué se corrigió |
|---|---|
| `README.md` | cabecera y §4: `1d9bb917e`, `10034`, `2.4.7-lite-tg.1`, "upstream pendiente: ninguno" y fila de "instalado en los dispositivos" |
| `01-delta-y-sync-upstream.md` | bloque de estado, ejemplo de tag, `versionCode`, runbook con `v2.4.8-lite` como siguiente salto, lección de `totalJobs` y del orden de ramas del loopback, y §8.1 con Usenet/audio-sync |
| `02-feature-telegram.md` | `totalJobs` de `+2` a `+3` y la lista de jobs (addons, plugins, Usenet, servidores) |
| `05-runbook-build-test-release.md` | tamaños reales de debug y release, `10034`/`2.4.7` en los ejemplos y el ritual de versión, prerelease y canal por defecto, y cómo promocionar una release concreta sin cambiar el criterio |
| `06` (este) | verificación del build de CI y cierre de esta deuda |

Lo que **no** se ha tocado, porque sigue vigente: la arquitectura TG, el algoritmo de búsqueda (`03`), la guía de port a otra app (`04`), el ritual de marcadores y el runbook en sí. Todo eso está verificado contra el árbol actual.

Riesgo residual: bajo. La cabecera del README declara 2.4.7 como corte vigente, así que la próxima sesión no puede creer que está en 2.4.0.

---

## 7. Qué está verificado y qué no

| Check | Resultado | Cómo |
|---|---|---|
| `compileLiteDebugKotlin` | OK | local, JDK 17 |
| `assembleLiteDebug` | OK, `10034` / `2.4.7-lite-tg.1` | `output-metadata.json` |
| `assembleLiteRelease` | OK (R8 + `lintVital` + firma), 18m05s | local |
| Release de CI | OK, 21m31s, 5 APKs publicados | workflow `Build Lite Edition`, run `47067300507` |
| APK realmente publicado | `com.nuvio.tv.lite`, `10034`, `2.4.7-lite-tg.1` | `aapt2 dump badging` sobre el asset descargado de la release |
| 63 tests TG + updater | OK | `--tests 'com.nuvio.tv.core.telegram.*' --tests 'com.nuvio.tv.updater.*'` |
| Suite completa | **3757 tests, 2 fallos, 4 skipped** | `testLiteDebugUnitTest` |
| Marcadores TG | 222 `TG-START` / 222 `TG-END`, ninguno perdido | comparado fichero a fichero contra `7626c2e11` |
| Prueba en dispositivo | **NO HECHA** | pendiente en el HY310 |

### Las dos excepciones de la suite (ninguna es daño del merge)

1. `LanguageNameAliasTest` — falla desde antes del sync, en este fork. Deuda conocida.
2. `SearchViewModelSuggestionsTest > clearing the field retires the suggestions and the submitted query` — **falla igual en el tag `v2.4.7-lite` de upstream**, comprobado en un worktree limpio del tag. El `SearchViewModel.kt` y su test son idénticos byte a byte a los de upstream.

### Los 12 conflictos resueltos (resumen; el detalle está en el mensaje del commit)

`build.gradle.kts`, `StreamRepositoryImpl`, `PlayerMediaSourceFactory`, `StreamScreenViewModel`, `PlaybackAvailability`, `PlaybackAvailabilityProvider`, `ProfileSettingsSyncService`, `ApkInstaller`, `UpdateViewModel`, `values/strings.xml`, `StreamRepositoryPluginIsolationTest`, `PlaybackAvailabilityViewModelTest`.

Los tres que habrían roto Telegram en silencio:

1. **`totalJobs`**: upstream añadió un job (Usenet) y el fork ya sumaba +1. Con `+2` el canal de resultados se cierra un job antes y se pierden los streams del último emisor.
2. **Orden de ramas en el player**: `isLoopbackUrl()` de upstream también matchea `127.0.0.1`; si el loopback genérico va antes, las URLs de Telegram acaban con la factoría HTTP en vez de `TelegramDataSource` (el `Invalid NAL length` de siempre).
3. **Puerta de firma**: upstream reescribió el flujo de instalación; sin re-aplicar, un APK con firma ajena se instala igual.

---

## 8. Lo que hay que probar en el HY310

Diez minutos, sin desinstalar nada y sin configurar Usenet.

> El APK de **debug** se instala como `com.nuviodebug.com`, en paralelo a la release `com.nuvio.tv.lite` que ya tienes. Es la forma de medir 2.4.7 sin tocar la instalación actual del proyector. Para actualizar de verdad la release (misma firma, `10033` → `10034`) usa el APK de `app/build/outputs/apk/lite/release/`.

```bash
ADB=$HOME/Library/Android/sdk/platform-tools/adb
$ADB connect <IP-del-proyector>:5555
$ADB install -r app/build/outputs/apk/lite/debug/app-lite-armeabi-v7a-debug.apk

# 1. RAM de partida y tras 10 min de TG
$ADB shell dumpsys meminfo com.nuviodebug.com | head -12

# 2. Arranque en frío (el dex creció a 31 MB)
$ADB shell am start -W -n com.nuviodebug.com/com.nuvio.tv.MainActivity

# 3. Buscar película TG, reproducir 1080p, seek a la mitad y al final

# 4. Espacio tras la reproducción
$ADB shell df -h /data
```

Umbrales propuestos:

| Métrica | Freno |
|---|---|
| `TOTAL PSS` | > 350–400 MB en el HY310 |
| `/data` libre | < 500 MB |
| Seek | stall visible o reintento fallido cerca del final del fichero |

Volver atrás, si hace falta: Android no permite bajar `versionCode` con un `install -r` normal, ni en `com.nuviodebug.com` ni en `com.nuvio.tv.lite`.

```bash
$ADB install -r -d app-lite-armeabi-v7a-debug.apk   # -d = permitir downgrade a 10033
```

---

## 9. Decisiones abiertas

| # | Decisión | Estado | Quién |
|---|---|---|---|
| 1 | ¿Se promociona 2.4.7 a STABLE o se espera a 2.4.8? | Abierta: depende de las medidas del apartado 8. Promocionar = desmarcar *prerelease* en la release, sin rebuild | Manuel |
| 2 | ¿Se deja la release `v2.4.7-lite-tg.1` publicada o como draft? | Publicada como prerelease el 2026-12-03. Con 0 usuarios BETA da igual; el draft sería solo por higiene | Manuel |
| 3 | ¿Se fuerza `FEATURE_TORRENT_ENABLED=false` en el flavor `lite`? | Abierta desde 2.4.0. El fork hereda `true` de upstream; Usenet además empaqueta sidecar. **No cambiar a ciegas**: es un PR de producto aparte | Manuel |
| 4 | ¿Se actualizan `README`/`01`/`02`/`05` con los números de 2.4.7? | **Hecho**: PR de solo `docs/` (rama `docs/numeros-2.4.7`) | cerrada |

---

## 10. Cómo verificar este documento

```bash
git log --oneline -3 origin/dev                       # 1d9bb917e en la punta
git log -1 --format='parents: %P' 508186476           # dos padres
git tag --list 'v2.4.7*'                              # v2.4.7-lite-tg.1 (verificado con aapt2)
grep -n 'versionCode\|versionName\|versionNameSuffix' app/build.gradle.kts
python3 -c "import json;d=json.load(open('app/build/outputs/apk/lite/debug/output-metadata.json'));print(d['elements'][1]['versionCode'], d['elements'][1]['versionName'])"
grep -rho 'TG-START' app | wc -l                      # 222
```

Si alguno de estos comandos contradice una tabla de arriba, la tabla es lo que hay que corregir.
