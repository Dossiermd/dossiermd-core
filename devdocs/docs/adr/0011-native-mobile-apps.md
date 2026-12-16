---
title: "ADR-0011: Native mobile apps instead of a cross-platform toolkit"
sidebar_label: "0011: Native mobile apps"
sidebar_position: 11
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why DossierMD has native Android and iOS apps rather than a cross-platform toolkit or a web app only."
---

# ADR-0011: Native mobile apps instead of a cross-platform toolkit

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

A health tracker on the web alone misses most of its data. Wearables, scales, glucose
monitors and phones write their readings into the phone's health store (Health Connect on
Android, HealthKit on iOS), and only an app on the phone can read them, usually in the
background. Medication reminders, home-screen glance views and quick logging also belong on
the phone.

The first commit already contained a native Android app, written in Kotlin with Jetpack
Compose, talking to the same API as the web app ([ADR-0001](/adr/0001-api-first-fastapi-backend)).
Its README called it "A native companion to the web app" whose flagship was "the thing the web
can't do — syncs vitals from Health Connect on the device into your encrypted record". It also
had a home-screen widget, a biometric app lock and background reminder notifications. The iOS
app followed on 2026-07-13 as a SwiftUI port of the Android app; that port is recorded in
[ADR-0028](/adr/0028-ios-port-with-naming-parity).

## Options considered

### Native apps per platform (chosen)

Kotlin and Compose on Android, Swift and SwiftUI on iOS. Each app uses its platform's health
store, background scheduler, keystore, widgets and accessibility services directly. The cost is
two mobile codebases besides the web app, kept in step by hand.

### React Native or Expo

Would share the TypeScript skills and some code with the React web app. Health Connect,
HealthKit, widgets, watch apps and background sync all live behind native modules, so the
features that justify a phone app would be native code wrapped in a bridge anyway.

### Flutter or Kotlin Multiplatform

One shared UI (Flutter) or shared logic (Kotlin Multiplatform) across both phones. Flutter
brings a third UI language and its own rendering, and still needs platform channels for the
health stores. Kotlin Multiplatform would share logic but not UI. Neither existed in the code
when Android was already native.

### An installable web app only

A progressive web app reuses the web client entirely. It cannot read Health Connect or
HealthKit, has limited background execution and no home-screen widgets or watch
complications.

## Decision

We build **native apps**: Android in Kotlin with Jetpack Compose, iOS in Swift with SwiftUI.
Both are clients of the same API, hold no business rules about access or encryption, and use
platform features directly where the product needs them.

## Consequences

- **The phone does what only a phone can.** The apps read Health Connect and HealthKit in the
  background and post readings to the API. They pull FreeStyle Libre glucose data on the device
  with credentials sealed in the platform keystore
  ([ADR-0027](/adr/0027-cgm-credentials-stay-on-the-phone)). They offer home-screen widgets on
  both platforms and, since 2026-07-30, a Wear OS app with tiles and complications. They keep an
  encrypted offline copy and a queue of entries to replay
  ([ADR-0031](/adr/0031-encrypted-offline-vault-on-phones)).
- **Three user interfaces for every patient feature.** Web, Android and iOS must stay in step.
  The repository makes this a binding rule: a feature changed on one client is changed on the
  others in the same unit of work, or the gap is written down. That is the largest ongoing cost
  of this decision.
- **Shared logic is written three times.** Display maths, formatters and label maps cannot be
  one file across TypeScript, Kotlin and Swift. They are kept as paired "twins" with shared test
  fixtures ([ADR-0017](/adr/0017-shared-logic-twins)), and logic that can live on the server is
  pushed there.
- **Contract drift is a risk.** Android's data classes are hand-written for its JSON library and
  checked against a reference generated from `openapi.json`
  ([ADR-0016](/adr/0016-openapi-contract-and-codegen)).
- **Platform rules apply.** Each store has review rules, permission prompts and background
  limits. Health Connect and HealthKit permissions are requested per data type.
- **Revisit if** the cost of three UIs outgrows the value of platform features, or if a shared
  toolkit gains first-party access to both health stores, widgets and watches.

## Where it lives

- [`android/app/src/main/java/com/dossiermd/`](gh:android/app/src/main/java/com/dossiermd/):
  the Android app (`health/` for Health Connect, `widget/` for widgets)
- [`android/wear/`](gh:android/wear/): the Wear OS app
- [`ios/DossierMD/`](gh:ios/DossierMD/): the iOS app (`Health/` for HealthKit)
- [`ios/DossierMDWidgets/`](gh:ios/DossierMDWidgets/): the iOS widgets
- [`ios/PORTING.md`](gh:ios/PORTING.md): the iOS naming-parity conventions
