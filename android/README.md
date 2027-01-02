# DossierMD for Android

The native Android patient app, with a tethered Wear OS app (`wear/`). It is one of the three
patient clients over the DossierMD API, kept in step with the web app and the iOS app: the
binding parity rules and the shared client logic ("twins") are described in the root
`CLAUDE.md`, and the Android conventions in `android/CLAUDE.md`.

`operator/` is a separate app for the people who run an installation: the operator console on a
phone, opened with a fingerprint (ADR-0084). It uses the console's own API, with its own
hand-written DTOs in `ConsoleModels.kt`, and compiles the patient app's design system from the list
in `operator/build.gradle.kts`. Build it with `./gradlew :operator:assembleDebug`. A debug build may
also pair with `http://localhost:7402` after `adb reverse tcp:7402 tcp:7402`.

## What it does

- Signs in to a DossierMD server: one of the hosted regions, or **Your own server** (the sign-in
  screen asks for its address and checks it before switching).
- Reads and writes the same records as the web app: people and the family tree, measurements,
  labs, medications and supplements, calendar, documents, sleep, nutrition, exercise, the
  journal and the rest of the patient features.
- Syncs readings from **Health Connect** on the device into the encrypted record.
- Keeps an encrypted offline copy and queues quick entries while offline (ADR-0031).
- Home-screen widgets and Wear OS tiles and complications.

## Build and test

```bash
cd android
./gradlew assembleDebug                         # the phone and watch apps
./gradlew createDebugUnitTestCoverageReport     # unit tests (incl. TwinLogicTest) + JaCoCo
./gradlew verifyRoborazziDebug                  # screenshot tests
```

CI builds the app, runs lint, the unit tests and the screenshot tests on every pull request
that touches `android/` (`.github/workflows/android.yml`).

## Requirements

- Android Studio matching the project's **AGP 9.2.1** and the Gradle wrapper. JDK 21:
  install it yourself, because Gradle is set not to download one.
- A device/emulator on **API 26+**. For Health Connect: it's built into Android 14+,
  or install the *Health Connect* app from Play on Android 13.
- The DossierMD API running (repo root: `docker compose up`).

## Configure the API endpoint

`API_BASE_URL` is a `BuildConfig` field in `app/build.gradle.kts` (defaults to
`http://10.0.2.2:7400/` — the host machine as seen from the Android **emulator**).
Override it per-machine with `mm.apiBaseUrl` in the gitignored `android/local.properties`;
you can instead pass `-Pmm.apiBaseUrl=...` or set `DM_ANDROID_API_BASE_URL`. Debug builds
permit cleartext HTTP through `src/debug/res/xml/network_security_config.xml`; release builds
refuse it.

On a **physical device**, in order of how well they hold up:

- **A private mesh VPN (best).** Put the dev machine and the phone on the same mesh VPN and
  point at the machine's stable mesh name rather than an IP:

  ```properties
  mm.apiBaseUrl=http://<dev-host>.<your-mesh-domain>:7400/
  ```

  The name is stable (it is not a DHCP lease), it needs no adb, it survives changing networks,
  and it is immune to APs that isolate clients. A raw mesh IP (`http://100.x.y.z:7400/`) works
  the same way if you would rather not use the name; traffic is encrypted by the tunnel either
  way, so plaintext HTTP is fine there.
- **Host LAN IP.** Set `mm.apiBaseUrl=http://192.168.1.20:7400/` and be on the same
  network. No adb dependency, but it needs a rebuild whenever your LAN IP changes — and
  it silently fails on any AP with client isolation (common on guest/mesh networks),
  where the phone and laptop share a subnet but cannot route to each other.
- **Loopback + `adb reverse` (last resort).** Set `mm.apiBaseUrl=http://127.0.0.1:7400/`.
  On a phone that is the phone's *own* loopback, so it only works through a tunnel; the
  `adbReverse` task establishes one as a finalizer of every `install*Debug` (Android
  Studio's Run button included). Be aware the tunnel is genuinely fragile — it dies on an
  adb-server restart or a wireless-adb reconnect, and in practice also gets dropped by
  Android Studio and by concurrent Gradle builds *while the device stays attached*. If the
  app stops reaching the API without a reinstall, re-run `./gradlew :app:adbReverse`.

If the app can't reach the server, check the environment chip *before* the network:
debug builds badge every environment (`DEV`, `PROD_EU`, …) because the choice is
persisted in DataStore and survives reinstalls. The 7-tap on the auth screen's version
text opens the picker. A staging entry appears there only when the build names its host
(`mm.stagingHost` in `local.properties`, or `-Pmm.stagingHost=...`).

## The release build is shrunk

`./gradlew assembleRelease` runs R8, which leaves out the library code and resources the app never
reaches. It does not rename anything. What the app reaches only by reflection must be kept by name in
`app/proguard-rules.pro` or `wear/proguard-rules.pro`; a missing rule compiles and passes every unit
test, then fails on the phone. So after a change to those files, to `data/AppGson.kt`, or a new
library that uses reflection, run the **Android release walk** workflow on your branch.

That workflow ([android-walk.yml](../.github/workflows/android-walk.yml)) uses the release APK on an
emulator: [walk/walk.py](walk/walk.py) opens every page and fills in and saves every add form, and
fails on a crash or a form that will not save. It finds what the unit tests cannot, because they run
on a desktop Java (a regular expression that only Android refuses, for example). No release is
published unless it passes. A new page is walked by itself, from the app's menus; a new form needs a
step in `walk.py`, and `tests/test_android_walk.py` fails until it has one. On a Linux machine with
KVM, PostgreSQL and Redis: `bash android/walk/start.sh <apk>`, then `python android/walk/walk.py add`.

Crash reports need `app/build/outputs/mapping/release/mapping.txt` from the
same build to give exact source lines (CI keeps it as `android-r8-mapping`).

## Dependency checksums

Gradle checks the SHA-256 of every plugin and library it downloads against
`gradle/verification-metadata.xml` and stops on a file that is missing there or differs. After
changing a version (a Dependabot pull request included), add the new checksums from `android/`:

```bash
./gradlew --no-configuration-cache --write-verification-metadata sha256 \
  lintDebug assembleDebug assembleRelease createDebugUnitTestCoverageReport verifyRoborazziDebug
```

Then read the diff: only the artifacts you meant to change, and what they pull in, should be new.
A new `also-trust` line means the file published for a version already listed has changed: Gradle
keeps the old checksum and trusts the new file beside it. Find out why before you commit it.

Gradle records only the files your own computer needs. AGP's `aapt2` has one jar per operating
system, so after an AGP bump add the other two by hand (`linux`, `osx`, `windows`); a test in
`tests/test_build_tool_pins.py` fails while one is missing. For each, run
`curl -sSfL https://dl.google.com/android/maven2/com/android/tools/build/aapt2/<version>/aapt2-<version>-<os>.jar | sha256sum`.

## AGP and Kotlin versions

The project uses AGP's built-in Kotlin. The Compose compiler plugin version (the `kotlin` key in
`gradle/libs.versions.toml`) must match the Kotlin version AGP bundles. If a future AGP changes
it and Gradle reports a mismatch, set that key to the version it names.
