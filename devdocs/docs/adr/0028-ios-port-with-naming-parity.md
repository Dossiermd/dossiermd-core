---
title: "ADR-0028: The iOS app is a SwiftUI port of the Android app, with naming parity"
sidebar_label: "0028: iOS port with naming parity"
sidebar_position: 28
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why the iOS app is a file-by-file SwiftUI port of the Android app that keeps Android's names."
---

# ADR-0028: The iOS app is a SwiftUI port of the Android app, with naming parity

- **Status:** Accepted
- **Date:** 2026-07-13
- **Deciders:** Project maintainers

## Context

DossierMD ships native mobile apps rather than a cross-platform toolkit
([ADR-0011](/adr/0011-native-mobile-apps)). By July 2026 the Android app (Kotlin, Jetpack
Compose) was a large, working client, and the project rule was already that every patient
feature stays in step across web and Android. An iPhone app was the next surface.

A second native client brings a maintenance problem. Much of the client logic cannot live
on the server, because it works on decrypted Tier-1 data the server only sees inside the
crypto boundary: workout volume, nutrient totals, adherence, readiness scores, chart
windows. Those rules already existed as web ↔ Android twins. An iOS app would make each of
them a three-way twin. If the Swift code were structured and named in its own way, nobody
could check a Swift function against its Kotlin source, and the three would drift.

## Options considered

### An idiomatic Swift app designed from scratch

The most natural code for an iOS developer. Every feature would be reimplemented, and every
twin rule would need a fresh, independent review against two other clients.

### A cross-platform layer for shared logic (for example Kotlin Multiplatform)

One definition of the shared rules. It adds a toolchain and a build bridge to both apps,
and it would have been a large change to the existing Android app at the moment the iOS
work began.

### A mechanical port of the Android app

Translate Kotlin to Swift file by file and keep the names. The Swift is less idiomatic, but
a reviewer can diff each Swift twin against its Kotlin counterpart line by line.

## Decision

We build the iOS app as a 1:1 SwiftUI port of the Android app and bind it to naming parity.
The binding conventions are in `ios/PORTING.md`:

- **One Kotlin file maps to one Swift file with the same base name.** `ui/SleepScreen.kt`
  becomes `Screens/SleepScreen.swift`; shared `ui/` helpers become `UI/<SameName>.swift`;
  `data/ApiModels.kt` is split by domain into `Data/ApiModels*.swift`.
- **Names are kept verbatim**: types, functions, callback names and DTO properties, which
  stay in snake_case (`display_name`, `has_photo`) even though Swift style prefers
  camelCase. Parity wins over local style.
- **Screen signatures map 1:1** from Compose functions to SwiftUI views.
- **SwiftUI only, iOS 17 minimum, no third-party dependencies**, matching the Android app's
  privacy posture: no analytics or SDKs, and hand-written charts and DICOM decoding.
- **The Xcode project is generated** with XcodeGen from `ios/project.yml` and is never
  edited by hand.
- Unit tests port too: an Android test file becomes `DossierMDTests/<SameName>s.swift`.

The iOS app is a full patient surface under the parity rule. When a feature changes on web
or Android, it changes here in the same unit of work, or the gap is recorded.

## Consequences

- Each shared rule has a findable counterpart on every client, which is what makes the twin
  discipline workable ([ADR-0017](/adr/0017-shared-logic-twins)).
- The Swift code reads as Kotlin written in Swift. Contributors used to idiomatic Swift will
  find snake_case properties and Compose-shaped views. Do not "improve" the structure while
  porting, because it breaks the diff.
- Android is the reference design for mobile. An iOS-first improvement has to be made on
  Android too, or recorded as a gap.
- Platform features without an Android equivalent are handled one at a time:
  Health Connect maps to HealthKit, and home-screen widgets map to WidgetKit.
- The port was written from the Android source, largely without a macOS toolchain. iOS
  builds run in a manually triggered workflow, and most of the Swift unit tests have not yet
  run in CI. Twin changes are therefore pinned by the Android and web tests first. This is
  a known gap, not a design choice.
- **Revisit if** keeping three clients in step costs more than a shared-logic layer would.
  The naming parity makes a later move to shared code easier, because the boundaries already
  line up.

## Where it lives

- [ios/PORTING.md](gh:ios/PORTING.md): the binding conventions
- [ios/project.yml](gh:ios/project.yml): the XcodeGen spec
- [ios/DossierMD/](gh:ios/DossierMD/): the app; [ios/DossierMDTests/](gh:ios/DossierMDTests/)
  for the ported tests
- [android/app/src/main/java/com/dossiermd/](gh:android/app/src/main/java/com/dossiermd/):
  the Kotlin source it mirrors
- [.github/workflows/ios-gate.yml](gh:.github/workflows/ios-gate.yml): the build and XCTest
  gate (it replaced the original manual build workflow)
- [The web, Android and iOS clients](../explanation/architecture/clients.md) and
  [Cross-platform parity and shared logic](../explanation/design/cross-platform-parity.md)
