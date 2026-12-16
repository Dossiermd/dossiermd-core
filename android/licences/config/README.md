AboutLibraries collects the dependency inventory from each variant's resolved
runtime classpath. These inputs supplement incomplete POM/SPDX notices without
inventing copyright holders:

- `licenses/apache-2.0.json` copies the complete SPDX Apache-2.0 text verbatim from
  SPDX License List v3.27.0, commit `d46e94e2c78ceede1cfc63cfa0396472d2798d4c`:
  https://raw.githubusercontent.com/spdx/license-list-data/d46e94e2c78ceede1cfc63cfa0396472d2798d4c/text/Apache-2.0.txt
  Both modules use `offlineMode` so licence collection never downloads mutable SPDX
  text. `../verify.gradle` checks every generated variant before packaging; missing
  open-source licence text fails the build, including release APKs and app bundles.

`licenses/libyuv.json` contains the unmodified licence from this fixed commit:
https://chromium.googlesource.com/libyuv/libyuv/+/eeb06a6451ba2e21f8ff272c7b42fc62b9faecc5/LICENSE

CameraX 1.7.0's POM declares generic `BSD-3-Clause` for the libyuv code in
`androidx.camera:camera-core` (earlier releases linked libyuv's README). The phone-only
`libraries/camera-core.json` adds the libyuv licence ID to that library, so its notice
keeps libyuv's own copyright line; AboutLibraries merges the IDs, so the generic
BSD-3-Clause entry stays alongside it. Wear has no camera and excludes the override.

- `licenses/bouncycastle.json` copies `META-INF/LICENSE.md` verbatim from
  `org.bouncycastle:bcprov-jdk18on:1.87`, JAR SHA256
  `12d2d3dd82a9ec15e92ec7c7943ee64f6097c6dc12c07e984f1693b77565b9aa`
  (`META-INF/LICENSE.md` SHA256
  `0e01f1549c9022f406392ac2947d32223b7c2e977d21ea2f8c182fdeb4dae5fd`).
- `licenses/checker-qual.json` replaces the generic MIT copyright placeholder with
  `META-INF/LICENSE.txt` from `org.checkerframework:checker-qual:3.33.0`, JAR SHA256
  `e316255bbfcd9fe50d165314b85abb2b33cb2a66a93c491db648e498a82c2de1`. The Wear debug
  runtime classpath resolves `checker-qual:3.42.0` (JAR SHA256
  `ccaedd33af0b7894d9f2f3b644f4d19e43928e32902e61ac4d10777830f5aac7`) and, since the
  CameraX 1.7.0 bump, the phone resolves `checker-qual:3.43.0` (JAR SHA256
  `3fbc2e98f05854c3df16df9abaa955b91b15b3ecac33623208ed6424640ef0f6`); each one's
  `META-INF/LICENSE.txt` is byte-identical to it (SHA256
  `e90eaa08dea089df10f2bf7f9dba63a5f6237c01562c4741e2e86773e78582d5`).
- `licenses/protobuf.json` supplies the Google copyright and BSD text for the
  phone/watch AndroidX external-protobuf artifacts, copied verbatim from
  https://raw.githubusercontent.com/protocolbuffers/protobuf/482156c0f96dd670b9f1ba4f946e66edeb04535f/LICENSE
  (the v3.22.3 source). The Health Connect JAR's embedded licence omits the copyright
  line; the generic SPDX template also omits its actual holder.
  `androidx.datastore:datastore-preferences-external-protobuf:1.3.0` (added by the datastore 1.3.0
  bump) was reviewed on the same terms: its POM declares BSD-3-Clause and its embedded
  `LICENSE.txt` likewise omits the copyright line (JAR SHA256
  `59226809f449e3409058da98df384a18d24316443e4a1d657e63771b5fd87e36`).

The hashes identify licence declarations in the POM/SPDX inventory. MIT and
BSD-3-Clause currently identify only the above libraries: the phone/watch regression
tests guard that scope and their versions, so upgrades require notice review.
Proprietary Android SDK/ML Kit terms remain identified by their upstream URLs;
they are not open-source licences.

`requireLicense` alone uses AboutLibraries' default `StrictMode.IGNORE`; it is
not the build gate. `../verify.gradle` attaches a failing `doLast` validator to
every `prepareLibraryDefinitions*` task and checks the emitted declarations and
full texts. Removing the Apache-2.0 content fails both phone and Wear generation;
proprietary SDK/ML Kit URL-only notices are the two explicit exceptions.

Custom `libraries/hanken-grotesk.json` and `libraries/newsreader.json` include the
phone's bundled fonts in the same offline inventory. Their separate licence IDs
retain each font's actual copyright notice with the complete SIL OFL 1.1 text,
copied byte-for-byte from the existing pinned `brand/fonts/` notices:

- `Hanken-Grotesk-OFL.txt` SHA256
  `e02ccb89a86839b22feff7872ff5cc355cc0f58318d29eee20e2cf83a612f16d`.
- `Newsreader-OFL.txt` SHA256
  `fdfad38143ec470553cae82a1e45320bdd1b9ec70415d37bd0171051d8a4ded8`.

The Android TTF files are byte-identical to `brand/fonts/hanken-grotesk.ttf` and
`brand/fonts/newsreader.ttf`. Wear generates its config from the shared
dependency texts, excluding the custom font entries and OFL texts because it does
not bundle either font. Only those two font library entries and their two OFL notices
are excluded; additional custom library notices still reach Wear. The font versions (3.013 and 1.003) come from the TTF name
tables. Review the notices whenever those font files change.
