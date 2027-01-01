# iOS port — conventions (binding)

The iOS app is a 1:1 SwiftUI port of the Android Compose app (`android/`), the third
patient surface over the same API. **Cross-platform parity is binding** (see
`CLAUDE.md`): when a feature changes on web/Android it must change here in the same
unit of work. These conventions exist so the port stays mechanically diffable
against its Kotlin source — do not "improve" structure while porting.

## Toolchain

- Swift 5.9+, iOS 17 minimum, SwiftUI only. **One third-party dependency**, the pinned
  `phc-winner-argon2` Swift package (see NOTICE) — otherwise none, which
  matches the privacy posture (no analytics/SDKs; hand-rolled charts and DICOM
  decoding, exactly like Android).
- The Xcode project is generated: `cd ios && xcodegen generate` (spec in
  `project.yml`). Never hand-edit a `.xcodeproj`.

## File mapping (one Kotlin file → one Swift file, same base name)

| Android | iOS |
| --- | --- |
| `data/ApiModels.kt` | `DossierMD/Data/ApiModels*.swift` (split by domain, names verbatim) |
| `data/ApiService.kt` | `DossierMD/Data/ApiService.swift` |
| `data/Network.kt`, `TokenStore.kt`, `RealtimeClient.kt`, `DossierMDRepository.kt`, `PinLock.kt`, `AppLock.kt`, `LibreLinkUpClient.kt`, `CgmCredentialStore.kt` | `DossierMD/Data/<SameName>.swift` |
| `ui/theme/Theme.kt` | `DossierMD/UI/Theme.swift` |
| `ui/<X>Screen.kt`, dialogs, cards | `DossierMD/Screens/<X>Screen.swift` |
| shared `ui/` helpers (Common, Pickers, Metrics, Analytics, …) | `DossierMD/UI/<SameName>.swift` |
| `ui/help/*` | `DossierMD/Help/*` |
| `health/HealthConnectManager.kt` | `DossierMD/Health/HealthKitManager.swift` |
| `notify/*` | `DossierMD/Notify/*` |
| `app/src/test/java/…` unit tests | `DossierMDTests/<SameName>s.swift` (XCTest) |

## Naming parity (the twin-maintenance rule)

- **Keep every Kotlin name verbatim**: types (`MemberDto`, `MeasurementOut`),
  functions (`metricNormalRange`, `effectiveRange`, `classifySupplement`),
  and **DTO properties in snake_case** (`display_name`, `has_photo`). Swift
  style would say camelCase; parity wins — a reviewer must be able to diff a
  Swift twin against its Kotlin/TS counterpart line by line.
- Kotlin file-level `private` helpers stay `private`/`fileprivate` in the same file.
- Screen composable signatures map 1:1:
  `@Composable fun SleepScreen(repo, session, preselectMemberId: String? = null)`
  → `struct SleepScreen: View { let repo: DossierMDRepository; let session: Session; var preselectMemberId: String? = nil }`.
  Callbacks keep their names: `onOpenPerson: (String) -> Void`.

## DTOs (Codable)

- `struct FooOut: Codable, Hashable` (+ `Identifiable` when it has `id`).
- Property names are the JSON keys — **no CodingKeys**, no key strategy.
- Kotlin nullable (`String?`) → Swift optional. Kotlin non-null **with default**
  (`val read: Boolean = false`) → property wrapper from `Data/CodableDefaults.swift`:
  `@DefaultFalse var read: Bool`, `@DefaultTrue`, `@DefaultZeroInt`,
  `@DefaultZeroDouble`, `@DefaultEmptyString`, `@DefaultEmptyList var xs: [T]`,
  `@DefaultEmptyMap`. These decode missing/null to the default (Gson parity) and
  encode normally.
- Kotlin `Map<String, Any?>` / heterogeneous JSON → `JSONValue`
  (`Data/CodableDefaults.swift`): `[String: JSONValue]`, with `.stringValue`,
  `.doubleValue`, `.boolValue`, `.arrayValue`, `.objectValue` accessors.
- Dates stay **ISO strings** end-to-end, exactly like Android; format/parse via
  the `DateFormat.swift` helpers (`fmtDate`, `fmtTime`, `fmtDateTime`, `isoDate`).

## API client

- `final class ApiService` (URLSession, `async throws`), method names/args as in
  Kotlin: `func members(_ familyId: String) async throws -> [MemberDto]`.
- Errors: `ApiError.http(status: Int, body: String)` — helpers `httpDetail(_:)`
  extract the backend `{"detail": …}` like Android's `httpDetail`.
- Auth: bearer access token, transparent single-flight refresh on 401, and the
  `X-Client: ios` header on every request (Android sends `X-Client: android`), with
  `X-Client-Version` and `X-Client-Capabilities` beside it (`stampClientSignal`, ADR-0062).
- Base URL: `Network.baseURL` follows the environment chosen at sign-in (a hosted region, or
  the person's own server from `Screens/OwnServerSheet.swift`); debug builds default to
  `http://localhost:7400/`. Token material ONLY in Keychain.

## Loading state (port of the Android `load()` helper)

Android screens use `val x by load(key) { api.call() }` → `Result<T>?`
(nil = loading). iOS uses the same shape via `UI/Loadable.swift`:

```swift
@State private var members: LoadState<[MemberDto]> = .loading
…
.loadTask(id: familyId) { try await repo.api.members(familyId) } into: $members
```

`LoadState<T>` is `enum { loading, loaded(T), failed(String) }` with `.value`,
`.error`, `.isLoading` accessors. Re-runs when `id` changes (Kotlin `load(key)`
parity). Refresh counters (`MembersRefresh.version` etc.) fold into the id.

## Theme & tones

`UI/Theme.swift` defines `Brand` (same HSL values as Compose/`web/src/index.css`),
adaptive via UIColor dynamic providers so light/dark/high-contrast resolve
automatically. Use:

- `Color.brandPrimary`, `.brandBackground`, `.brandCard`, `.brandMuted`,
  `.brandMutedFg`, `.brandBorder`, `.brandDestructive`, `.brandSuccess`.
- `Tone` enum (`teal/sage/clay/ochre/plum/steel/muted`) + `toneColor(_:)` /
  `toneTint(_:)` — same roles as Android.
- Type: large titles use the serif design face (`.brandDisplay(size:)` = New York
  via `.fontDesign(.serif)`), body stays sans — mirrors Compose `BrandTypography`.
- Theme mode / accent / high-contrast are user settings on `MainViewModel`
  (`themeMode`, `accent`, `highContrast`) applied at the root via
  `.preferredColorScheme` + environment.

## Component mapping (Compose → SwiftUI)

| Compose | SwiftUI |
| --- | --- |
| `Scaffold` + `TopAppBar` | shell-owned `NavigationStack` toolbar |
| `Card`/`Surface(border)` | `SectionCard { }` (UI/Common.swift) |
| `ExpandSection` | `ExpandSection` (DisclosureGroup-styled twin) |
| `AlertDialog` | `.alert` for confirms; `.sheet` for form dialogs |
| `ModalBottomSheet` | `.sheet` with `.presentationDetents([.medium, .large])` |
| `OutlinedTextField` | `Field` / `MultilineField` (UI/Common.swift) |
| `DateField`/`TimeField` (ui/Pickers.kt) | same names in UI/Pickers.swift (store ISO, display via DateFormat prefs) |
| `FilterChip` rows | `ChipRow` / `Chip` (UI/Common.swift) |
| `DropdownMenu` pickers | `MenuPicker` (UI/Common.swift) |
| `SearchablePickerField` / `SearchPickerSheet`: one choice from more than about five; pills (`ChipRow`) for fewer | same names in UI/SearchablePicker.swift |
| `CircularProgressIndicator` | `ProgressView` / `CenteredLoader` |
| `SnackbarHost` messages | `.toast(message:)` helper (UI/Common.swift) |
| `Canvas` charts | SwiftUI `Canvas` — port the draw math verbatim |
| `LazyColumn` | `ScrollView + LazyVStack` (or `List` where Android used swipe actions) |

## Navigation

- Routes are one `enum Route: Hashable` (App/Navigation.swift) mirroring the
  Android string routes 1:1 (`person/{memberId}` → `.person(memberId: String)`).
- iPhone (compact width): custom bottom bar (Home · Family · ＋ · Schedule · Me)
  + drawer-equivalent menu sheet. Tap ＋ opens quick-add; hold opens voice already listening when
  available, otherwise it behaves like tap.
- iPad (regular width): `NavigationSplitView` with the grouped nav list as the
  sidebar (same `navGroups` data), detail pane hosts the routes. One shared
  route registry — never two switch statements.
- Global one-shots keep their Android names as `@MainActor` observable
  singletons in App/AppSignals.swift: `PendingNav`, `PendingOAuth`, `PendingAdd`,
  `ActivePerson`, `WelcomeWizard`, `MembersRefresh`, `SupplementsRefresh`,
  `SupportRefresh`, `ExportsRefresh` (+ `ConsumeQuickAdd` view modifier).

## Responsiveness (iPad is a first-class citizen)

- Never fixed screen widths. Content columns cap at `.frame(maxWidth: 760)`
  centered on regular width (`ContentColumn` wrapper in UI/Common.swift).
- Grids use `LazyVGrid(columns: [GridItem(.adaptive(minimum: 320))])` where
  Android stacks cards in one column — cards flow to 2–3 columns on iPad.
- Check `@Environment(\.horizontalSizeClass)`; no device-idiom branching.

## Accessibility (binding, same as CLAUDE.md)

- Icon-only buttons: `.accessibilityLabel("…")` (port every `contentDescription`).
- Canvas charts: `.accessibilityLabel` describing the series (port every
  `Modifier.semantics { contentDescription }`); decorative sparklines
  `.accessibilityHidden(true)`.
- Respect Dynamic Type (never fixed font sizes for body text) and
  `accessibilityReduceMotion`.

## Platform substitutions

| Android | iOS |
| --- | --- |
| EncryptedSharedPreferences / Keystore | Keychain (`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`) |
| BiometricPrompt | LocalAuthentication (`LAContext`, Face ID / Touch ID) |
| Health Connect | HealthKit (same metric mapping table) |
| ML Kit barcode + CameraX | `AVFoundation` metadata output (no SDK) |
| `SpeechRecognizer(EXTRA_PREFER_OFFLINE)` | `SFSpeechRecognizer` with `requiresOnDeviceRecognition = true` — audio never leaves the device |
| WorkManager polling | `BGAppRefreshTask` (+ foreground SSE, same as Android) |
| System notifications (channels) | `UNUserNotificationCenter` categories; the supplement "✓ Taken" action → `UNNotificationAction` |
| OkHttp SSE loop | `URLSession.bytes(for:)` line reader |
| Glance widget | WidgetKit (`DossierMDWidgets/`) |

## App Store compliance (differences from Android are deliberate)

- **Billing is read-only AND must not link out** (guideline 3.1.1): show plan
  status only. Android's "manage on the website" copy/link is **omitted** on iOS
  — no button, link, or copy directing to external purchase. Referral *sharing*
  is fine (not a purchase flow).
- Account deletion (5.1.1(v)): the Close-account flow must stay reachable in
  Settings.
- Medical-app posture (1.4.1): the DisclaimerGate ("not medical advice") is
  mandatory on first login — port unchanged.
- Privacy manifest `Resources/PrivacyInfo.xcprivacy`; new required-reason API
  usage must be declared there.
- Every permission is requested lazily at the feature (no launch-time blast).

## What is server-side stays server-side

Same rule as Android: Tier-1 math (day totals, e1RM, adherence) is client-side
twin logic — port numbers byte-for-byte from the Kotlin (they're covered by
`DossierMDTests/TwinLogicTests.swift`). Anything already served by the API
(scoring, classification) is **not** re-implemented.
