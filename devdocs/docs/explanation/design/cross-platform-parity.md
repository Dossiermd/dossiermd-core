---
title: "Cross-platform parity and shared logic"
sidebar_label: "Parity and twins"
sidebar_position: 2
description: "Why the web, Android and iOS apps stay in lockstep over one backend, how shared logic is kept as tested twins, and what is exempt."
---

# Cross-platform parity and shared logic

DossierMD is one product on several surfaces. This page explains what keeps those surfaces
behaving the same: the parity rule, the API contract, and **twins**, which are paired copies of
client logic pinned by shared test fixtures. It is for contributors about to change a feature,
and for anyone wondering why a one-line copy change can touch four files.

## The surfaces

One FastAPI backend serves every client through one HTTP API. Over it sit:

| Surface | Code | Parity rule |
| --- | --- | --- |
| Web app | [`web/`](gh:web/) (React) | Full patient parity |
| Android app | [`android/`](gh:android/) (Kotlin, Jetpack Compose) | Full patient parity |
| iOS app | [`ios/`](gh:ios/) (SwiftUI) | Full patient parity |
| Offline archive viewer | [`viewer/`](gh:viewer/) (React, runs from `file://`) | Read paths only |
| Operator console | [`admin/`](gh:admin/) | Exempt: operator-only |
| Marketing site | not in this repository | Exempt |

The three patient clients are native apps with native UI code, not one cross-platform toolkit
([ADR-0011](/adr/0011-native-mobile-apps)). That gives each platform its own conventions and
accessibility tools. The cost is that no screen is shared, so the agreement between them has to
come from tooling and discipline. The [clients page](../architecture/clients.md) describes each
app's structure.

## Why lockstep matters

A person with a family often uses more than one client: the web app at a desk, a phone in the
kitchen, a parent's tablet. If the same reading is "within range" on the web and "high" on
Android, at least one of them is wrong, and the person cannot tell which. Silently diverging
clients are the largest single source of bugs and confusion in a product like this. So the rule
is strict:

- When you add, change or fix a user-facing feature on one client, make the same change on the
  others **in the same unit of work**.
- If you cannot, file an issue for the gap in the project's issue tracker, so it is visible and
  not forgotten.

Parity is about behaviour and meaning, not pixels. Each platform keeps its own layout idiom.
What must match is what a person can do, what the app tells them, and the numbers it shows.

## What keeps them aligned

Three mechanisms work together.

### One contract

Every client talks to the same API, described by one machine-readable contract,
[`openapi.json`](gh:openapi.json) at the repository root. Web types are generated from it, and
the Android data classes are checked against a generated reference. A change to the API is not
finished until every client's view of it is updated. See
[The API contract and code generation](api-contract.md).

### One component per concept, per client

Within each client, one UI concept is one component, reused everywhere: one measurement chart,
one event dialog, one avatar. That rule is in the [design principles](design-principles.md#4-one-concept-one-component).
It keeps each client internally consistent, which is a precondition for keeping the clients
consistent with each other.

### Twins for shared logic

Some logic has to run on the client: chart grain routing, date formatting, dose-schedule
arithmetic, the copy a dialog shows. It cannot be one literal file, because the clients are
written in TypeScript, Kotlin and Swift. So each piece of shared logic exists as a set of
**twins**: one implementation per client, written to behave identically, and changed together.

Where logic can live on the server, we put it there, because then there is one definition. Two
kinds of logic stay on the clients. The first is presentation: copy, labels and display rules
that belong to the screen. The second is logic over values the client already holds. Tier 1
values are ciphertext in the database, so the server cannot compute over them in a query; it can
only decrypt them inside an audited boundary for one request, as the
[measurement summary](measurements.md#summaries-are-computed-on-the-server) does. Logic that runs
while a person types, or over data already on the screen or held offline on a phone, runs on the
client. Most twins are one of these two kinds.

## How a twin works

A twin has four parts:

1. **An implementation per client**, with the same function names where the languages allow.
   For example, chart grain routing is
   [`web/src/lib/rollup.ts`](gh:web/src/lib/rollup.ts),
   [`ui/Rollup.kt`](gh:android/app/src/main/java/com/dossiermd/ui/Rollup.kt) and
   [`UI/Rollup.swift`](gh:ios/DossierMD/UI/Rollup.swift). Each defines the same thresholds and
   the same `shouldPromoteToRaw` function. Swift spells constants in its own style
   (`rawMaxDays` for `RAW_MAX_DAYS`), so a search should cover both spellings.
2. **A cross-reference comment** in each file naming its counterparts. The web file says
   `TWIN: Android ui/Rollup.kt, iOS UI/Rollup.swift.` A contributor who opens one half can find
   the others.
3. **Shared test vectors.** Each half has a test that checks the same inputs against the same
   expected outputs. The strongest form is a JSON fixture under
   [`tests/fixtures/`](gh:tests/fixtures/) that every suite reads.
4. **Sometimes a server member.** When the backend makes the same decision, it joins the twin.
   The server's hub resolver uses the same grain thresholds in
   [`app/services/hubs/grain.py`](gh:app/services/hubs/grain.py), pinned by
   [`tests/test_hub_grain.py`](gh:tests/test_hub_grain.py) on the web test's vectors.

The diagram shows one backend serving the three patient clients, and one twin, the onboarding
goal registry, whose three halves are pinned by a single fixture file.

```mermaid
flowchart TB
  api["FastAPI backend"]
  web["Web app"]
  android["Android app"]
  ios["iOS app"]
  tw["onboardingGoals.ts"]
  ta["OnboardingGoals.kt"]
  ti["OnboardingGoals.swift"]
  fx["onboarding_goals_v1.json"]
  api -->|"one API"| web
  api -->|"one API"| android
  api -->|"one API"| ios
  web --- tw
  android --- ta
  ios --- ti
  fx -->|"Vitest"| tw
  fx -->|"JUnit"| ta
  fx -->|"XCTest"| ti
```

The fixture reaches each suite by a different route, and all three read the same bytes. The web
test imports [`tests/fixtures/onboarding_goals_v1.json`](gh:tests/fixtures/onboarding_goals_v1.json)
directly. The Android build adds `tests/fixtures` as a test resource directory in
[`android/app/build.gradle.kts`](gh:android/app/build.gradle.kts), so
[`OnboardingGoalsTest.kt`](gh:android/app/src/test/java/com/dossiermd/OnboardingGoalsTest.kt)
loads it from the classpath. The iOS project bundles named fixtures into the test target through
[`ios/project.yml`](gh:ios/project.yml), and
[`OnboardingGoalsTests.swift`](gh:ios/DossierMDTests/OnboardingGoalsTests.swift) reads it from
the bundle. If one half drifts, its suite fails against the shared expected values.

Where there is no fixture file, the vectors are literal values copied into each suite, and the
cross-reference comments name the counterpart tests. Many Android twins are pinned in one file,
[`TwinLogicTest.kt`](gh:android/app/src/test/java/com/dossiermd/TwinLogicTest.kt), mirrored by
[`TwinLogicTests.swift`](gh:ios/DossierMDTests/TwinLogicTests.swift).

The [shared logic twins reference](../../reference/shared-logic-twins.md) lists every twin
family, its files and its tests. The steps for changing one are in
[Change shared client logic](../../how-to/contributing/change-shared-client-logic.md).

### What makes a good twin

- **Rules, not screens.** A twin is pure logic or fixed copy: a threshold, a label map, a
  parser, a formula. Layout stays per platform.
- **Identical constants.** Thresholds such as `SPARSE_READINGS = 5` or the lab unit conversion
  factors are copied, never re-derived, because a re-derivation can round differently.
- **Server authority stays on the server.** A client twin may preview what the server will
  decide, for example the flag shown while a lab value is being typed. The stored result is
  always the server's, and clients render what they are given.

## The offline viewer is a fifth surface for reading

Every portable archive includes a self-contained viewer that opens from the archive folder with
no server, no network and no account. It renders the archive's data with the same pure
`web/src/lib` code and the same shared UI package as the web app, imported by source. So a twin
on the web side is also the viewer's logic, which is why the dose-schedule twin is described as
five-way: server, web, Android, iOS and the viewer.

The parity rule for the viewer covers reading only. Every new patient-facing domain, feature or
metric must, in the same unit of work:

1. ride the archive, by being listed in `ARCHIVE_TABLES` and the data keys in
   [`app/export/portable.py`](gh:app/export/portable.py); and
2. be rendered by the viewer, or excluded from it with a written reason.

Gates enforce both. Mapper-walk tests in
[`tests/test_scaling_backup.py`](gh:tests/test_scaling_backup.py) and
[`tests/test_viewer_emit.py`](gh:tests/test_viewer_emit.py) catch a model that does not travel.
[`web/src/lib/viewerCoverage.test.ts`](gh:web/src/lib/viewerCoverage.test.ts) and
[`tests/test_viewer_assets.py`](gh:tests/test_viewer_assets.py) check that every navigation and
feature key is either a viewer section or has a recorded reason. The viewer's built files are
committed to the repository, and the
[viewer gate workflow](gh:.github/workflows/viewer-gate.yml) rebuilds them and fails if the
committed copy is stale. See [The offline archive viewer](../architecture/offline-viewer.md) and
[Rebuild the offline viewer](../../how-to/contributing/rebuild-the-offline-viewer.md).

Write paths, sign-in and accounts do not apply to the viewer, because it has none.

## What is exempt

- **The operator console** ([`admin/`](gh:admin/)) is for the people running an installation,
  not for patients. Site administration is deliberately not a patient feature, so it lives only
  there. Its parity rule is narrower: the console stays in sync with the admin API, and its
  generated API types are refreshed with the web app's. See
  [The operator console](../architecture/operator-console.md).
- **The marketing site** is not a client of patient data.

## Naming parity between Android and iOS

The iOS app is a SwiftUI port of the Android app, with a binding naming convention: one Kotlin
file becomes one Swift file with the same base name, and functions keep their names
([ADR-0028](/adr/0028-ios-port-with-naming-parity)). `ui/Rollup.kt` is `UI/Rollup.swift`;
`data/TokenStore.kt` is `Data/TokenStore.swift`. The full mapping is in
[`ios/PORTING.md`](gh:ios/PORTING.md). A contributor fixing a bug in one can find its twin by
name, and a grep for a function finds both halves.

## Testing status, platform by platform

The web and Android halves of every twin run in continuous integration. The Android unit tests,
including `TwinLogicTest.kt`, run in the Android workflow on pull requests. The full web Vitest
suite runs in the main CI workflow after each merge to `main`.

The iOS app was ported from the Android sources and its Swift tests mirror the Kotlin ones,
reading the same fixtures. iOS builds and tests need macOS and Xcode. The repository has a
manually triggered [iOS build workflow](gh:.github/workflows/ios-build.yml) that generates the
Xcode project and compiles the app for the simulator, and can run a small selection of XCTest
suites. Until the iOS suites run regularly, the web and Android halves are the ones CI verifies.

:::note
If you can build on a Mac, running `xcodebuild test` against the iOS project
(see [`ios/README.md`](gh:ios/README.md)) is one of the most useful contributions you can make.
:::

## Deliberate divergences

Sometimes the right behaviour differs by platform. That is allowed when it is deliberate and
written down. Each divergence is recorded beside the twin, in its comments and in the twin list,
so a reviewer can tell a choice from a drift. Examples in the code:

- **Catalogue search.** The web pickers ask the server for the empty query once when they open,
  to show a browse list. Android and iOS list nothing below two characters.
- **Platform store names.** The copy that explains cloud-versus-phone precedence names
  "Health Connect" on Android, "Apple Health" on iOS and both on the web.
- **Native-only twins.** Some logic exists only on the phones because only they do the work:
  the offline banner's timing, background sync policy, and the identity label a phone stamps on
  uploaded readings.
- **Platform gaps.** A few twins have no iOS half yet, such as the chart Y-axis tick ladder
  (`niceTicks`), which iOS charts do not use. The rule is that each gap of this kind is filed
  as an issue rather than left implicit.

A divergence that is not recorded is treated as a bug.
