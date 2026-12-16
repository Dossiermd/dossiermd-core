# App Store review checklist — DossierMD iOS

What in the app satisfies each App Review guideline that a medical / account-based /
health-data app is judged on. Keep this current when a surface changes — a review
rejection here is expensive.

## Guidelines addressed in code

| Guideline | Requirement | Where it's satisfied |
| --- | --- | --- |
| **1.4.1** (medical apps) | Don't provide inaccurate diagnostic claims; be clear about what the app is | `App/AppRoot.swift` `DisclaimerGate` — one-time, non-dismissible "informational only — not a medical device / not medical advice" gate on first authenticated load, recorded server-side (`disclaimer_acknowledged_at`) so it persists across devices. Reference ranges/scores are labelled informational throughout. |
| **3.1.1** (in-app purchase) | No buttons, external links, or copy directing users to a purchase mechanism other than IAP | Billing is **read-only status only** (`Screens/SettingsScreen.swift` `PlanUsageCard`): plan + status text, no Upgrade/Manage-billing button, no price, no checkout link, no "manage on the website" copy (the Android link is deliberately omitted). Referral-code *sharing* and the engagement-promo checklist remain — they are not purchase flows. No StoreKit is integrated (self-host + hosted-web-purchase model; iOS never sells). |
| **5.1.1(v)** (account deletion) | Apps that support account creation must let users initiate deletion in-app | `Screens/SettingsScreen.swift` → "Close account" card → `Screens/AccountDialogs.swift` `CloseAccountDialog` → `closeAccount` API (with the shared-data revoke/keep choice). Reachable without leaving the app. |
| **5.1.1** (data collection & storage) | Request permission before accessing protected resources; explain why | Every permission is requested **lazily at the feature**, never at launch. Usage strings in `Info.plist`: Camera (barcode scan / document photo), Photo Library (attach photos), Microphone + Speech Recognition (voice logging — on-device), Face ID (app lock), Health Share/Update (Apple Health sync), Location When-In-Use (workout GPS route). |
| **5.1.2** (data use & sharing) | Privacy manifest; no undisclosed tracking | `Resources/PrivacyInfo.xcprivacy`: `NSPrivacyTracking=false`, empty tracking domains; declared collected types (Health, Email) are *linked, not tracked*, purpose = App Functionality; required-reason API declarations (UserDefaults CA92.1, FileTimestamp C617.1). No third-party SDK, no analytics — data goes only to the user's configured server. The one third-party library, `phc-winner-argon2`, is compiled from source and collects nothing. |
| **2.5.1** (private APIs) | Use only public APIs | No private APIs; no third-party binaries. The one third-party library, `phc-winner-argon2` (Argon2id), is built from pinned source as a Swift package. Charts, DICOM decode, avatars are hand-rolled (same as Android). |
| **Export compliance** | Declare encryption use | The app encrypts on the device with standard, published algorithms only (no proprietary cryptography): Apple CryptoKit (AES-256-GCM, P-256, Curve25519, HKDF, HMAC, SHA-256) for the offline vault, OPAQUE sign-in and device-sealed shares; a built-in ML-KEM-768 for X-Wing key wrapping; and Argon2id from `phc-winner-argon2`. `Info.plist` sets `ITSAppUsesNonExemptEncryption`; its value must match the export-compliance answers given in App Store Connect for this use of encryption. |
| **HealthKit** (health data handling) | HealthKit entitlement + usage strings; don't use Health data for advertising/data-mining | Entitlement in `DossierMD.entitlements` + `project.yml`; `NSHealthShareUsageDescription`/`NSHealthUpdateUsageDescription` present. Health data is only read (with the user's chosen types) and written to the user's own server; never used for ads or shared with third parties. |
| **4.2** (minimum functionality) | Not a thin web wrapper | Native SwiftUI throughout — no WebView shell. |
| **iPad support** | iPad apps support all orientations; no letterboxing | `UISupportedInterfaceOrientations~ipad` = all four; `UIRequiresFullScreen=false`; adaptive `NavigationSplitView` on regular width. `TARGETED_DEVICE_FAMILY=1,2`. |
| **Accessibility** (not a guideline gate but a review signal) | VoiceOver labels, Dynamic Type | Icon-only controls carry `.accessibilityLabel`; Canvas charts expose text alternatives; forms use labelled fields; Dynamic Type respected (no fixed body sizes); high-contrast mode + reduce-motion honoured. |

## Before each submission

- Fill App Store Connect privacy answers to match `PrivacyInfo.xcprivacy`.
- Give the reviewer a test account on a server they can reach.
- If billing is ever sold on iOS, that requires StoreKit IAP; today iOS sells nothing.
