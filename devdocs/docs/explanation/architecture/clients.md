---
title: "The web, Android and iOS clients"
sidebar_label: "Clients"
sidebar_position: 6
description: "How the three patient apps, the Wear OS companion and the shared package are built, and how they talk to the API."
---

# The web, Android and iOS clients

Patients use DossierMD through three apps: a web app, an Android app (with a Wear OS
companion) and an iOS app. All three are native to their platform and talk to the same API. This
page describes how each is built, what they share, and how they reach the server. It is mainly for
contributors, and for reviewers who want to know what a phone stores.

## How the clients reach the API

```mermaid
flowchart TB
  web["Web app: React"]
  android["Android app: Compose"]
  wear["Wear OS companion"]
  ios["iOS app: SwiftUI"]
  widgets["Home-screen widgets"]
  api["api"]
  events["Live events: SSE"]
  web -->|"HTTPS JSON"| api
  android -->|"HTTPS JSON"| api
  ios -->|"HTTPS JSON"| api
  api --> events
  events --> web
  events --> android
  events --> ios
  android -->|"Data Layer snapshot"| wear
  android --> widgets
  ios --> widgets
```

Every client calls the same endpoints, almost all under `/families/{family_id}/...`, with a
short-lived bearer access token. They differ in how they keep a session:

- **The web app** keeps no long-lived token in browser storage. Its refresh authority is an
  HTTP-only cookie, and it holds the access token in memory. The browser-session code is in
  `@dossiermd/shared` and is used by the operator console too. It always asks for the browser
  session transport and has no fallback.
- **The phone apps** keep their session in the platform's secure storage and can lock it behind
  a biometric check or a PIN.

All three sign in with OPAQUE, so the password never leaves the device, and all three hold the
keys of a zero-standing-key family (one created under `DM_TNO_MODE=enforce`, the shipped
setting). The app seals the family's standard key into an `X-Vault-Grant` header on each request
that needs data, and sends the key for private items only when the server asks for it. The web
app keeps the keys in the memory of a shared worker; the phones keep them under a device key or
the app lock ([family keys on the device](../security/devices-and-offline-data.md#family-keys-on-the-device)).
The phone apps can sign in to such an account but cannot yet create one, change its password or
email address, manage its second factors or complete the forms that ask for the password again;
they send the person to the web app. A legacy
family's key never reaches a client.

Every client also sends its kind, version and capabilities in three headers (`X-Client`,
`X-Client-Version`, `X-Client-Capabilities`). An operator can set a minimum version, and an older
app then gets a 426 and shows an update screen without ending the session
([ADR-0062](/adr/0062-client-version-signal-and-minimum-version)).

All three open the live-update stream (`GET /events`, with a one-use ticket) and refetch whatever
the server says changed. Nothing in the event is health data.

The phones also read on-device health stores and post the readings to the API: Health Connect
and Android's usage statistics on Android, and HealthKit on iOS. The FreeStyle Libre (LibreView)
connection runs on the phone; the apps seal its password in the device keystore and do not send it
to the server ([ADR-0027](/adr/0027-cgm-credentials-stay-on-the-phone)).

One store build of each phone app serves every server, so the phone code also holds screens for
services that only some servers offer: plan status, referral and promotion cards, support
tickets and in-app feedback. They appear only when the server reports them. Plan screens need the
server to sell plans (`billing_enabled` with a `billing` plan summary); support and feedback need
their feature flags, which only a server running that service defines. On any other server the
apps neither show these screens nor call their routes.

There is no push-notification service. The Android app runs a background worker that fetches the
notification feed and raises local notifications. The iOS app fetches it when it opens or
resumes and when a live event says it changed, and the web app reads it while it is open.

## The web app

[`web/`](gh:web/) is a single-page app in React and TypeScript, built with Vite:

- **Tailwind** with CSS-variable theming (light, dark, system and a high-contrast mode) and
  **Radix UI** primitives for accessible dialogs, menus and tabs.
- **TanStack Query** for server state and **React Router** for pages.
- [`web/src/lib/api.ts`](gh:web/src/lib/api.ts) is the one API client. Request and response
  types come from [`web/src/lib/api.gen.ts`](gh:web/src/lib/api.gen.ts), generated from
  `openapi.json` ([the API contract](../design/api-contract.md)).
- `providers/` holds the session (`AuthProvider`) and the active family (`UnitProvider`); every
  page reads the active family from there.
- Pure logic (chart maths, formatters, label maps, date handling) lives in
  [`web/src/lib/`](gh:web/src/lib/), beside the API client. The offline archive viewer bundles
  those pure modules from source, and its build fails if it reaches the API client, the
  providers or TanStack Query ([the offline viewer](offline-viewer.md)).

The web app serves its own fonts and assets and has no analytics or CDNs. The one third-party
request is map tiles from OpenStreetMap when a workout route map is shown; the Android app does
the same, and the iOS app uses MapKit
([ADR-0035](/adr/0035-no-third-party-requests-from-apps)). Voice transcription can run in
the browser with WebGPU, but only if the operator serves the model files from the web app's
own origin and points `VITE_WHISPER_MODEL_URL` there (a URL on any other origin is ignored); otherwise the server-side model is used. Anything the app stores in
the browser that contains user content is removed when a session starts or ends.

The web app has no offline vault. If the server cannot be reached, it says so rather than showing
old data.

## The Android app

[`android/`](gh:android/) has three Gradle modules: `app`, the phone app, `wear`, the watch
companion, and `operator`, a separate app for operators that
[the operator console page](./operator-console.md#the-operator-app) describes.

The phone app is Kotlin with Jetpack Compose. It talks to the API through Retrofit and OkHttp
(including OkHttp's server-sent events client), with DTOs written by hand in `data/ApiModels.kt`.
They are hand-written because they are tuned for the JSON library, and a check compares them with
`openapi.json`. `DossierMDRepository` is the one place screens get data from.

Background work runs as WorkManager workers: reminders and the notification feed
(`ReminderWorker`), health-store sync (`HealthSyncWorker`), CGM sync (`CgmSyncWorker`), screen-time
sync, offline replay (`ReplayWorker`) and widget expiry. The sync workers follow the user's Data
and background settings, such as Wi-Fi only.

Timed doses do not wait for a worker, which the system may hold back for hours on an idle phone.
After each poll the app arms a system alarm for the next dose of the coming day
([`DoseAlarms.kt`](gh:android/app/src/main/java/com/dossiermd/notify/DoseAlarms.kt)). The alarm
reads the notification feed at once, so a dose that is already logged stays quiet. If the server
cannot be reached, it shows "1 reminder due" with no name. The alarms are armed again after a
restart, an app update or a clock change, and signing out or locking the app clears them.

**The offline vault.** The app keeps an encrypted snapshot of the family's core data (people,
records, medications, recent measurements, events and more) so the main screens open without a
signal, with a banner saying how old the data is. Quick logs made offline go into a queue and are
replayed when the connection returns, each with an idempotency key so a replay never creates a
duplicate ([backend idempotency](backend.md#idempotency-keys),
[ADR-0031](/adr/0031-encrypted-offline-vault-on-phones)). The vault code is in
[`data/offline/`](gh:android/app/src/main/java/com/dossiermd/data/offline/). What the vault holds
and how it is protected is covered in
[devices and offline data](../security/devices-and-offline-data.md).

**Widgets.** Home-screen widgets (Jetpack Glance) draw from a snapshot that the app writes when
it refreshes; drawing a widget makes no network call and decrypts nothing. One pure function,
`widgetMode`, decides how much a widget may show: on the lock screen, nothing while the app lock is armed and
due, and counts only if the user has turned detail off; full content otherwise. A home-screen
widget keeps showing its last values while DossierMD itself is locked by biometrics, and shows
nothing while it is locked by a PIN. The
quick actions on a widget (log a glass of water, tick off a dose) run in the app process through
the normal repository, and only while there is a live session and the app lock is not due.

**Wear OS.** The `wear` module is tethered. The watch has no login, no API client, no keys and no
`INTERNET` permission. The phone pushes a reduced, dated payload over the Wearable Data Layer,
and the watch shows it as complications and a tile. When the phone signs out or wipes, it pushes
an empty payload and the watch shows nothing.

## The iOS app

[`ios/`](gh:ios/) is a SwiftUI port of the Android app for iOS 17 and later. It follows
[`ios/PORTING.md`](gh:ios/PORTING.md): one Kotlin file maps to one Swift file with the same base
name, and type, function and DTO property names are kept verbatim, so a reviewer can diff a Swift
file against its Kotlin source. It has no third-party dependencies. The Xcode project is generated
from `project.yml` with XcodeGen.

It has the same parts as Android: a repository over the API, the offline vault and replay queue
(`Data/Offline/`), HealthKit sync, the on-device LibreLinkUp client and app lock. Widgets use
WidgetKit and read a snapshot the app writes into the shared App Group. WidgetKit's accessory
families cover the lock screen and Apple Watch complications, so there is no separate watchOS
app.

iOS decides when a closed app may run, so timed doses are handed to the system ahead of time. After
each poll the app schedules a local notification for each dose of the next seven days, at most 48
([`DoseNotices.swift`](gh:ios/DossierMD/Notify/DoseNotices.swift)), and removes the ones already
logged, paused or changed. A dose logged on another device is removed at the next poll, so until then
its notification can still arrive. If the app stays closed for seven days, the reminders stop until it
is opened. Signing out removes them. A notification's text is fixed when it is
scheduled, so only doses in the next 24 hours name the medication; later ones say "Medication
reminder" or "Supplement reminder" until a poll brings them within a day. With an app lock on, they name no medication and no person.

:::note
The iOS port is newer than the other two clients. Its compile check is a manually started
workflow rather than a check on every change, and its full test suite does not run in CI.
:::

## The shared package

[`shared/`](gh:shared/) is the `@dossiermd/shared` package: the canonical UI primitives (button,
card, input, dialog, tabs, table and others), the brand mark, the browser-session helper and the
Help Center. The web app, the marketing site, the offline viewer and the operator console consume
it.

```mermaid
flowchart LR
  shared["shared/src"]
  lib["web/src/lib"]
  contract["openapi.json"]
  webapp["web"]
  site["site"]
  viewer["viewer"]
  admin["admin"]
  androidref["Android DTO reference"]
  shared --> webapp
  shared --> site
  shared --> viewer
  shared --> admin
  lib --> webapp
  lib --> viewer
  contract --> webapp
  contract --> admin
  contract --> androidref
```

Each app's Vite build bundles the shared source directly, while TypeScript checks against the
package's compiled type declarations. The package is not a hoisted npm workspace, so each app
keeps its own lockfile. The Help Center is written once and appears in the signed-in app, the
signed-out app and the marketing site. The phones carry their own copy of the help articles, kept
in step with the shared one.

## Parity

A patient feature ships on web, Android and iOS together, or the gap is written down. Logic that
cannot be one file across TypeScript, Kotlin and Swift (chart maths, formatters, label maps,
dose schedules) is kept as **twins**: one copy per client, each pointing at the others, pinned by
shared test fixtures. [Cross-platform parity and shared logic](../design/cross-platform-parity.md)
explains the rule and why it exists, and the
[shared logic twins reference](../../reference/shared-logic-twins.md) lists every pair. To make a
change across all clients, follow
[ship a feature on every client](../../how-to/contributing/ship-a-feature-on-every-client.md).
