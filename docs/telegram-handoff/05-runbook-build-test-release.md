# 05 — Runbook: build, test, instalar, release y OTA

Comandos y criterios verificados en la fecha del corte. Si algo falla, empieza por la tabla de troubleshooting (§11) antes de tocar código.

---

## 1. Entorno

| Pieza | Valor |
|---|---|
| SO de desarrollo | macOS (Apple Silicon o Intel) |
| JDK | **17** (`/usr/libexec/java_home -v 17`) |
| Android SDK | `~/Library/Android/sdk` |
| `adb` | `~/Library/Android/sdk/platform-tools/adb` |
| Gradle | wrapper del repo (`./gradlew`) |
| Keystore | `nuviotv.jks` en la raíz (alias `nuvio`) |
| Propiedades locales | `local.properties` (SDK) + `local.dev.properties` (claves) |

### 1.1 `local.properties`

Solo necesita el SDK:

```properties
sdk.dir=/Users/manuel/Library/Android/sdk
```

### 1.2 `local.dev.properties`

No se commitea (está ignorado). Claves esperadas:

```properties
SUPABASE_URL=...
SUPABASE_ANON_KEY=...
DEVICE_LOGIN_WEB_BASE_URL=...
TV_LOGIN_WEB_BASE_URL=...
TMDB_API_KEY=...
# Opcional: solo si quieres credenciales TG compiladas como fallback.
# La opción recomendada (B) es meterlas por dispositivo en Ajustes.
TELEGRAM_API_ID=...
TELEGRAM_API_HASH=...
```

`local.example.properties` documenta las claves con valores vacíos. **Nunca** commitees valores reales.

> Si falta `local.dev.properties`, el build funciona pero Supabase queda vacío y el login de la app falla. No es un crash; es un build sin backend.

### 1.3 Keystore

- Fichero: `nuviotv.jks` (raíz del repo).
- Alias: `nuvio`.
- Contraseñas de desarrollo: `nuvio-dev-2026` (keystore y key).
- El build usa `NUVIO_RELEASE_STORE_FILE` si está definido; si no, `../nuviotv.jks`.

En CI el keystore llega por secret (`NUVIO_RELEASE_KEYSTORE_BASE64`) y se escribe en `$RUNNER_TEMP`.

---

## 2. Variables de build

```bash
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
export NUVIO_RELEASE_KEY_ALIAS=nuvio
export NUVIO_RELEASE_KEY_PASSWORD=nuvio-dev-2026
export NUVIO_RELEASE_STORE_PASSWORD=nuvio-dev-2026
```

`NUVIO_RELEASE_STORE_FILE` es opcional si `nuviotv.jks` está en la raíz.

---

## 3. Builds

### 3.1 Debug Lite (el que se instala en la flota)

```bash
./gradlew :app:assembleLiteDebug -x lintVitalLiteDebug
```

- Tarda ~12 minutos en frío.
- Salida:
  - `app/build/outputs/apk/lite/debug/app-lite-armeabi-v7a-debug.apk` (≈92 MB)
  - `app-lite-arm64-v8a-debug.apk` (≈87 MB)
  - `app-lite-universal-debug.apk` (≈222 MB)
  - `app-lite-x86-debug.apk`, `app-lite-x86_64-debug.apk` (≈90 MB cada uno)
- `-x lintVitalLiteDebug` evita que un aviso de lint bloquee el build local. La CI de release **no** lo usa.

> El salto de tamaño frente a 2.4.0 (~73 MB) viene de upstream: el motor de audio-sync (`libonnxruntime.so` 15,4 MB + `libsherpa-onnx-jni.so` 3,3 MB), el sidecar de Usenet (`libnuvio_usenet.so`) y el motor de P2P. En release el APK `armeabi-v7a` es de **73,5 MB**.

### 3.2 Release Lite (el que se publica)

```bash
./gradlew :app:assembleLiteRelease
```

- Firma con el keystore de release.
- Salida: `app/build/outputs/apk/lite/release/*.apk`.
- Es el que ejecuta el workflow `Build Lite Edition`.

### 3.3 Comprobar identidad del APK

```bash
AAPT=$(ls $ANDROID_HOME/build-tools/*/aapt2 | tail -1)
$AAPT dump badging app/build/outputs/apk/lite/debug/app-lite-armeabi-v7a-debug.apk | head -1
```

Debe mostrar:

```
package: name='com.nuviodebug.com' versionCode='10034' versionName='2.4.7-lite-tg.1' ...
```

Para release: `com.nuvio.tv.lite`, mismo `versionCode`/`versionName`.

| Variante | Package | Firma |
|---|---|---|
| Lite debug | `com.nuviodebug.com` | release keystore |
| Lite release | `com.nuvio.tv.lite` | release keystore |
| Full debug | `com.nuviodebug.com` | release keystore |
| Playstore | `com.nuvio.app` / `com.nuvio.appdebug` | release / debug |

Debug y release **no** se actualizan entre sí porque el package cambia. Conviven.

---

## 4. Tests

### 4.1 TG (los que importan para este fork)

```bash
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.core.telegram.*'
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.ui.screens.player.TgUnreadableSourceErrorTest'
```

Esperado: **63 tests verdes**.

| Clase | Tests |
|---|---:|
| `TelegramMediaParserTest` | 21 |
| `TelegramTitleMatcherTest` | 8 |
| `TelegramRegionTest` | 5 |
| `TelegramCredentialsTest` | 4 |
| `TelegramRangeParserTest` | 8 |
| `TgSeekPolicyTest` | 13 |
| `TgUnreadableSourceErrorTest` | 4 |

### 4.2 Updater

```bash
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.updater.*'
```

Cubre `VersionUtils` (incluido el comparador `-tg.N`) y `AbiSelector`.

### 4.3 Suite completa

```bash
./gradlew :app:testLiteDebugUnitTest
```

- ~2.498 tests.
- **Fallo conocido y preexistente:** `LanguageNameAliasTest`. No es regresión de este fork; no bloquea.
- 3 skipped.

### 4.4 Lo que la CI hace en un PR

`.github/workflows/pr-full-debug-build.yml` ejecuta:

```bash
./gradlew :app:testFullDebugUnitTest --tests 'com.nuvio.tv.updater.*' :app:assembleFullDebug
```

Es decir: **la CI no compila ni testea Lite**. Los tests TG y el build Lite hay que pasarlos en local antes de pedir merge. El workflow Lite solo se lanza a mano.

---

## 5. Instalar en dispositivo

### 5.1 Flota conocida (IP por DHCP: verifica siempre)

| Dispositivo | IP histórica | Android | ABI |
|---|---|---|---|
| Proyector Magcubic HY310 | `192.168.5.171` o `192.168.1.45` | 11 | `armeabi-v7a` |
| Mi Box 3 | `192.168.1.42` | 9 | `armeabi-v7a` |
| TCL 43C615 | `192.168.1.36` | — | `armeabi-v7a` |
| Fire TV Stick | `192.168.1.37` | — | `armeabi-v7a` |

```bash
ADB=$HOME/Library/Android/sdk/platform-tools/adb
$ADB connect 192.168.1.45:5555
$ADB devices
```

### 5.2 Instalar el debug

```bash
$ADB -s 192.168.1.45:5555 install -r \
  app/build/outputs/apk/lite/debug/app-lite-armeabi-v7a-debug.apk
$ADB -s 192.168.1.45:5555 shell am start \
  -n com.nuviodebug.com/com.nuvio.tv.MainActivity
```

### 5.3 Instalar el release

```bash
$ADB -s 192.168.1.45:5555 install -r \
  app/build/outputs/apk/lite/release/app-lite-armeabi-v7a-release.apk
$ADB -s 192.168.1.45:5555 shell am start \
  -n com.nuvio.tv.lite/com.nuvio.tv.MainActivity
```

### 5.4 Reglas

- **No** `adb uninstall`, **no** `pm clear`, **no** borrar datos sin permiso explícito. Hay TVs con cuentas configuradas y sesiones TG vinculadas.
- Si `INSTALL_FAILED_UPDATE_INCOMPATIBLE`:
  - Comprueba que estás instalando el mismo package.
  - Comprueba la firma (`apksigner verify --print-certs`).
  - **Pregunta** antes de desinstalar.
- Si `INSTALL_FAILED_VERSION_DOWNGRADE`: el APK tiene un `versionCode` menor que el instalado. Bumpea o desinstala con permiso.
- `adb` por WiFi se cae si el dispositivo cambia de IP o duerme. Reconecta.

---

## 6. Logs

```bash
ADB=$HOME/Library/Android/sdk/platform-tools/adb
$ADB logcat -c
$ADB logcat | grep -E "TelegramRepo|TELEGRAM_GATE|TgSession|TgDataSource|TelegramClient|TelegramStorage|AndroidRuntime"
```

Tags útiles:

| Tag | Qué cuenta |
|---|---|
| `TelegramClient` | Arranque TDLib, auth, errores. |
| `TELEGRAM_GATE` | Si el job TG se salta o busca, semillas, 0 resultados. |
| `TelegramRepo` | Queries, candidatos, accepted/rejected, muestras. |
| `TgSession` | `OPEN`, `ISSUE`, `STALLWAIT`, `BRAKE`, `ROTATE`, `EVICT`, `DROP`, `RESUME`. |
| `TgDataSource` | `OPEN`, `READ`, `CLOSE`, `EPOCH`, `READ EOF`. |
| `TelegramStorage` | `TRIM`, `EVICT`, `CLEAR ALL`. |

Filtra por una película concreta:

```bash
$ADB logcat | grep -E "TelegramRepo|TELEGRAM_GATE" | grep -i "dune"
```

En release, `Log.d` puede estar filtrado. Para depurar el algoritmo usa un build debug.

---

## 7. Ritual de versión

Todo en `app/build.gradle.kts`, flavor `lite`:

```kotlin
versionCode = 10034
versionName = "2.4.7"
versionNameSuffix = "-lite-tg.1"
```

### 7.1 Nueva iteración del mismo upstream

Ejemplo: `2.4.7-lite-tg.1` → `2.4.7-lite-tg.2`.

```diff
- versionCode = 10034
+ versionCode = 10035
  versionName = "2.4.7"
- versionNameSuffix = "-lite-tg.1"
+ versionNameSuffix = "-lite-tg.2"
```

### 7.2 Nuevo upstream

Ejemplo: merge de `v2.4.8-lite`.

```diff
- versionCode = 10034
+ versionCode = 10035
- versionName = "2.4.7"
+ versionName = "2.4.8"
  versionNameSuffix = "-lite-tg.1"   # vuelve a .1: es otra base upstream
```

### 7.3 Reglas

1. **Mismo commit** para `versionCode` y `versionNameSuffix`. Si no, la OTA reofrece la misma release.
2. `versionName` = versión de upstream, sin sufijo.
3. El tag de release se deriva del `versionName` completo: `v2.4.7-lite-tg.1`.
4. Nunca reutilices un tag ni bajes el `versionCode`.
5. Actualiza `CHANGELOG.md` en el mismo PR. La release usa **solo la primera sección `##`**.

Plantilla de CHANGELOG:

```markdown
## v2.4.7-lite-tg.2 — AAAA-MM-DD

- <cambio 1>
- <cambio 2>
- Merge fixes: <bloques TG adaptados>.
- Installs as `com.nuvio.tv.lite`, `versionCode` 10035.
```

---

## 8. Release

### 8.1 Antes de lanzar

- [ ] PR mergeado en `dev`.
- [ ] `dev` limpio y con el commit del bump.
- [ ] Build Lite local OK.
- [ ] 63 tests TG OK.
- [ ] CHANGELOG con la sección nueva arriba.
- [ ] Probado en al menos un dispositivo real (película + serie + seek).

### 8.2 Lanzar el workflow

GitHub → **Actions** → **Build Lite Edition** → **Run workflow**:

| Input | Valor |
|---|---|
| `publish_release` | `true` |
| `release_tag` | **vacío** (se deriva del `versionName`) |
| `prerelease` | deja el valor por defecto (`false`) |

Qué hace:

1. Checkout de la rama seleccionada.
2. Java 17.
3. `local.properties` desde `LOCAL_PROPERTIES_BASE64` (o vacío).
4. `local.dev.properties` desde `LOCAL_DEV_PROPERTIES_BASE64`.
   - **Rechaza** el build si contiene `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` con valor. Es la opción B: claves por dispositivo.
5. Keystore desde secrets.
6. `./gradlew :app:assembleLiteRelease`.
7. Sube los APKs como artefacto (14 días).
8. `gh release create` con tag derivado y notas del CHANGELOG.

### 8.3 Regla de prerelease

El script hace:

```bash
core="${tag#v}"; core="${core%-lite}"
if [ "$prerelease" = "true" ] || [[ "$core" == *-* ]]; then
  args+=( --prerelease )
fi
```

- `v2.4.7-lite-tg.1` → `core=2.4.7-lite-tg.1` → contiene `-` → **prerelease**.
- `v2.4.7-lite` → `core=2.4.7` (se quita el sufijo `-lite`) → no → release normal.

**Consecuencia actual y deliberada:** todas las releases `-tg.N` se publican como prerelease. El usuario pidió expresamente no cambiar este criterio.

Efecto en canales:

- **BETA** ve la release.
- **STABLE** usa `/releases/latest`, que ignora prereleases. Si la última release es `-tg.N`, STABLE se queda en la última no-prerelease.

Si en el futuro se quiere que STABLE vea las `-tg.N`, hay que cambiar el criterio **y** revisar `VersionUtils`/`ReleaseSelector` a la vez. No lo hagas en un PR de sync.

**Promocionar una release concreta sin cambiar el criterio:** editar esa release en GitHub y desmarcar *prerelease*. Pasa a estar en `/releases/latest` sin rebuild, sin tag nuevo y sin tocar el workflow. Es la palanca para validar primero en el canal de pruebas y soltar a STABLE después.

### 8.4 Notas de release

```bash
awk '/^## /{n++; if (n>1) exit; next} n==1 && !/^### /' CHANGELOG.md > RELEASE_NOTES.md
```

- Toma la **primera** sección `##`.
- Ignora subsecciones `###`.
- Si la sección está mal o vacía, la release sale sin notas.

---

## 9. OTA (in-app updater)

### 9.1 Canales

| Canal | Endpoint | Qué incluye |
|---|---|---|
| STABLE | `GET /repos/{owner}/{repo}/releases/latest` | Última release **no** prerelease. |
| BETA | `GET /repos/{owner}/{repo}/releases` | Todas, incluidas prerelease. |

`ReleaseSelector` filtra además por `prerelease` en STABLE.

### 9.2 Canal por defecto

`UpdateChannel.defaultForVersion(versionName)`:

- Si el `versionName` instalado es prerelease → **BETA**.
- Si no → **STABLE**.

Como `2.4.7-lite-tg.1` es prerelease, una instalación nueva arranca en BETA.

Y si el build instalado es prerelease pero el canal elegido es STABLE, el updater no ofrece nada y muestra *"Waiting for a stable release"* (`UpdateViewModel.noUpdateFeedback`), en vez de decir que estás en la última versión.

### 9.3 Comparador

`VersionUtils`:

1. Normaliza: quita `v`, quita el sufijo `-lite` (es edición, no prerelease).
2. Parsea SemVer (`major.minor.patch-prerelease`).
3. Si ambas versiones comparten base `-tg`, compara la iteración `-tg.N` numéricamente.
4. Si no, compara SemVer normal.

Sin el paso 3, `2.4.7-lite-tg.1` y `2.4.7-lite` se considerarían la misma base y la OTA podría reofrecer la misma release para siempre.

### 9.4 Probar la OTA

1. Instala el **release** anterior (no debug) en un dispositivo.
2. Ajustes → Actualizaciones → canal **BETA**.
3. Buscar actualización.
4. Debe ofrecer la nueva y no la instalada.
5. Instalar y verificar `versionName` con `-tg.N`.
6. Volver a buscar: no debe reofrecer la misma.

> El debug no sirve para probar OTA: `IS_DEBUG_BUILD` desactiva el chequeo automático y el package es distinto.

---

## 10. Matriz de dispositivos

| Dispositivo | Android | ABI | Qué validar |
|---|---|---|---|
| Magcubic HY310 | 11 | `armeabi-v7a` | Arranque, TG auth, película 1080p, seek, ASS nuevo, RAM. |
| Mi Box 3 | 9 | `armeabi-v7a` | Igual + compatibilidad Android 9. |
| TCL 43C615 | — | `armeabi-v7a` | Pantalla 4K, HDR, mando. |
| Fire TV Stick | — | `armeabi-v7a` | Mando, rendimiento. |

Prueba mínima por dispositivo:

1. Abrir app y navegar.
2. Ajustes → Telegram → vincular (o verificar `Ready`).
3. Buscar una película con nombre limpio y reproducir 30 s.
4. Seek a la mitad y al final.
5. Buscar una serie `SxxExx` y reproducir.
6. Salir y volver: resume.
7. Comprobar espacio libre tras la reproducción.

---

## 11. Troubleshooting

| Síntoma | Causa probable | Solución |
|---|---|---|
| `SDK location not found` | Falta `local.properties` o `sdk.dir`. | Créalo con la ruta del SDK. |
| `Unsupported class file major version` | JDK incorrecto. | `export JAVA_HOME=$(/usr/libexec/java_home -v 17)`. |
| Build falla en lint | `lintVitalLiteDebug`. | Añade `-x lintVitalLiteDebug` en local; no en release. |
| Firma falla | Faltan env vars o keystore. | Exporta alias/passwords; comprueba `nuviotv.jks`. |
| `INSTALL_FAILED_UPDATE_INCOMPATIBLE` | Package o firma distinta. | Verifica package/firma; pide permiso antes de desinstalar. |
| `INSTALL_FAILED_VERSION_DOWNGRADE` | `versionCode` menor. | Bumpea el código. |
| App arranca sin login | `local.dev.properties` ausente o Supabase vacío. | Rellena las claves y rebuild. |
| Telegram no aparece | ABI sin `libtdjni.so` o build sin binding. | Usa `armeabi-v7a`; revisa `app/src/main/jniLibs`. |
| TG queda `Unavailable` | `.so` no carga. | Logcat `TelegramClient`; verifica ABI. |
| Pide credenciales siempre | `api_id/hash` inválidos. | 32 hex; guarda de nuevo. |
| QR no aparece | TDLib en flujo teléfono o sin red. | Usa teléfono/código; revisa red. |
| Búsqueda 0 resultados | Semilla vacía, título distinto, S/E, año, o el caption del mensaje no contiene el título. | No adivines: `python3 tools/tg-diag/tg_search_diag.py search ...` (doc 07) dice en qué capa se pierde. Logs: `TELEGRAM_GATE` y `TelegramRepo`; doc 03 §13. |
| Reproduce pero buffering infinito | Stall de 30 s o disco lleno. | `TgSession`; libera caché. |
| `Invalid NAL length` | Lectura fuera del prefijo verificado. | Revisa que el DataSource no emita descargas. |
| “Formato ilegible” | Codec/contenedor no soportado. | Prueba otra fuente. |
| OTA reofrece la misma | `versionCode`/sufijo no bumpeados juntos. | Bump ambos en el mismo commit. |
| OTA no ofrece nada en STABLE | La última release es prerelease. | Es el comportamiento actual; usa BETA. |
| Release sin notas | CHANGELOG sin sección `##` válida. | Corrige la primera sección y relanza. |
| `verify-secrets` falla | Secreto real en el repo. | Quita la clave, rota el secreto, reescribe el historial si hace falta. |
| `adb` offline | IP cambió o dispositivo durmiendo. | `adb disconnect`, `adb connect`, despierta el dispositivo. |
| Tests fallan en `LanguageNameAliasTest` | Fallo preexistente. | Ignóralo; no es regresión TG. |

---

## 12. Rollback

- **No borres tags ni releases** salvo que sea imprescindible; la OTA puede quedar en un estado raro.
- Si una release sale mal:
  1. Arregla en `dev`.
  2. Bumpea `versionCode` y `-tg.N`.
  3. Publica una release nueva.
- Si hay que retirar una release:
  1. Márcala como prerelease o bórrala **y** crea una nueva con código mayor.
  2. Nunca reutilices el tag.
- Si el problema es de datos (sesión TG corrupta): “Desvincular” desde Ajustes borra `tdlib/` y `tdlib_files/`. No hace falta `pm clear`.

---

## 13. Checklist de PR

Antes de pedir merge:

- [ ] Rama desde `dev` actualizado.
- [ ] `git status` limpio salvo los ficheros del cambio.
- [ ] `assembleLiteDebug` OK.
- [ ] Tests TG OK (63).
- [ ] Tests updater OK.
- [ ] Marcadores `TG-START` == `TG-END` (si el cambio toca ficheros compartidos).
- [ ] CHANGELOG actualizado (si hay release).
- [ ] Identidad de versión correcta (si hay release).
- [ ] Cuerpo del PR con todas las secciones de `.github/PULL_REQUEST_TEMPLATE.md`.
- [ ] Sin secretos en el diff.

Cuerpo mínimo que pasa `pr-template-check`:

```markdown
## Summary
...
## PR type
- [x] Small maintenance only, with no UI or behavior change
## Why
...
## Issue or approval
No linked issue: ...
## Reproduction steps
No reproduction steps - ...
## UI / behavior impact
- [x] No UI change
- [x] No behavior change
## Policy check
- [x] I have read and understood `CONTRIBUTING.md`.
- [x] This PR fits an accepted contribution category.
- [x] Any feature, larger change, dependency addition, or architecture change has explicit maintainer approval.
- [x] This PR is focused on one problem or approved request.
- [x] This PR does not bundle unrelated refactors, cleanups, formatting, or drive-by changes.
- [x] This PR includes a linked issue, reproduction steps, and testing notes if it is a bug fix.
- [x] I listed the testing performed below.
## Scope boundaries
...
## Testing
...
## Screenshots / Video
Not a UI change
## Breaking changes
None.
## Linked issues
No linked issue: ...
```

Reglas del checker:

- Las 11 secciones son obligatorias y no pueden quedar vacías.
- Exactamente **un** checkbox en “PR type”.
- Al menos **un** checkbox en “UI / behavior impact”.
- **Todos** los de “Policy check” marcados.
- Si el tipo es bug fix o cambio aprobado, debe haber referencia a issue (`#123` o URL).

---

## 14. Resumen

```bash
# Build debug
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
export NUVIO_RELEASE_KEY_ALIAS=nuvio NUVIO_RELEASE_KEY_PASSWORD=nuvio-dev-2026 NUVIO_RELEASE_STORE_PASSWORD=nuvio-dev-2026
./gradlew :app:assembleLiteDebug -x lintVitalLiteDebug

# Tests TG
./gradlew :app:testLiteDebugUnitTest --tests 'com.nuvio.tv.core.telegram.*'

# Instalar
$HOME/Library/Android/sdk/platform-tools/adb install -r app/build/outputs/apk/lite/debug/app-lite-armeabi-v7a-debug.apk

# Release: Actions → Build Lite Edition → release_tag vacío
```

Si dudas entre tocar código o tocar el ritual: **el ritual es más barato de arreglar**. Un merge mal resuelto se paga durante meses; un `versionCode` mal bumpeado se paga en la siguiente OTA.
