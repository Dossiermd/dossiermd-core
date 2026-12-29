import Foundation

// Port of data/DossierMDRepository.kt. The Health Connect dependency becomes the
// [HealthSyncing] protocol seam below — `Health/HealthKitManager.swift` (ported
// separately) is the real implementation; the repository logic (cursors, backfill
// windows, dedup, batching) is identical.

/// Twin: Android FlagResolution and web FeatureFlagState.status.
enum FlagResolution: Equatable { case pending, error, resolved }

/// The signed-in user plus the unit/person we act on (their personal "self"), the caller's
/// role in that unit, and its resolved display feature-flag map, matching
/// web/src/lib/featureFlags.tsx and the Android repository. Offline maps never grant live work.
struct Session {
    let me: Me
    let activeFamilyId: String
    var selfMemberId: String?
    var featureFlags: [String: Bool] = [:]
    var role: String = "member"
    // Unit seat usage for the solo declutter (UI/Capabilities.swift). Nullable + defaulted:
    // a failed fetch means "not solo" — an error never hides a surface.
    var usage: UsageOut? = nil
    var featureFlagsLive = true
    var flagResolution: FlagResolution = .pending
    // Twins: Android Session / web FeatureFlagState. Recheck errors preserve display
    // data; new writes wait for success. The epoch is the accepted login generation.
    var featureFlagsError = false
    var sessionEpoch = 0
    /// The server can't name the family's people without its key, so `selfMemberId` is only what the
    /// saved copy says. The shell reads the session again once the key is here.
    var selfLocked = false
    /// Which person this login is was never read: nobody may be picked in their place. Only the
    /// server can say that a login has no person of its own; a saved copy may be from before it got one.
    var selfUnknown = false

    /// A feature shows iff the operator flag resolves on AND the user hasn't
    /// personally hidden it (Settings → Menu features). Twin: web useFeatureFlags composition.
    func operatorFlag(_ key: String) -> Bool {
        flagResolution == .resolved && operatorFlagValue(featureFlags, key)
    }
    func flag(_ key: String) -> Bool {
        operatorFlag(key) && !me.hidden_features.contains(key)
    }
    /// Off for certain, not merely unread. For a section that may hold a warning: a failed flag
    /// read must not hide it. Twins: Android `knownOff`, web `useOperatorFlagOff`.
    func knownOff(_ key: String) -> Bool {
        me.hidden_features.contains(key)
            || (flagResolution == .resolved && !operatorFlagValue(featureFlags, key))
    }

    var canCreateApiKey: Bool { featureFlagsLive && flag("public_api") }

    // Role rank viewer < member < admin < owner — keep in sync with the web twin
    // (web/src/lib/roles.ts). UI trigger sites gate via the Roles helpers, not these directly.
    private var roleRank: Int {
        switch role {
        case "owner": return 3
        case "admin": return 2
        case "member": return 1
        default: return 0 // viewer (read-only)
        }
    }

    /// member+ — may create/edit/delete health data. False = read-only viewer.
    var canEdit: Bool { roleRank >= 1 }

    /// Synced onboarding progress (step key → "done"|"skipped"; an absent key = not started).
    /// Drives the welcome wizard's auto-open and the per-page setup prompts.
    var onboarding: [String: String] { me.onboarding }

    /// admin/owner — may manage the family (users, invites, integrations).
    var canManage: Bool { roleRank >= 2 }
}

/// Only explicit true in the resolved server map enables a flag; absence denies.
/// Session.operatorFlag enforces readiness. Twins: web/src/lib/featureFlags.tsx and
/// android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt `operatorFlagValue`.
func operatorFlagValue(_ featureFlags: [String: Bool], _ key: String) -> Bool {
    featureFlags[key] == true
}

/// Frozen pre-v2 historical display defaults, ONLY for a decoded legacy vault snapshot.
/// Never used by live policy, written as v2, or used to admit a sweep/API-key mint.
/// Twin: android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt `legacyOfflineFeatureFlags`.
/// Web has no legacy native vault; the archive viewer owns its separate display snapshot.
private func legacyOfflineFeatureFlags(_ flags: [String: Bool]) -> [String: Bool] {
    Dictionary(uniqueKeysWithValues: [
        "exercise", "exercise_classes", "nutrition", "supplements", "medications", "sleep",
        "journal", "cycle", "intimacy_log", "pregnancy", "immunizations", "growth", "labs",
        "episodes", "condition_hubs", "trigger_finder", "care_team", "caregiver", "newborn",
        "data_quality", "assessments", "measurements", "documents", "imaging_viewer", "family_history",
    ].map { ($0, true) }).merging(flags) { _, saved in saved } // Explicit saved denials win.
}

/// Outcome of a health-store sync. [incremental] = we'd synced before (so a zero
/// [count] means "no new data since last sync", not "the health store is empty").
///
/// [sleepImported] / [sleepFailed] count the nights of sleep that did and did not upload — sent one
/// POST per night, so each fails on its own, and every failure used to vanish into `try?` while the
/// receipt reported the readings alone. A night already on the record (an ordinary server 409) is
/// neither new nor failed; cloud-precedence skips are counted separately. Twin: Android
/// `HealthSyncResult.sleepFailed`.
struct HealthSyncResult {
    let count: Int
    let incremental: Bool
    var sleepImported: Int = 0
    var sleepFailed: Int = 0
    /// The health store held sleep in this window, whether or not any of it was new.
    var sleepFound: Bool = false
    /// Readings and nights a connected cloud account supplies instead; neither failed nor unsent.
    var skippedCloud: Int = 0
    /// Readings the server already holds, left out because the upload carried no family keys to
    /// replace them with.
    var skippedStored: Int = 0
    /// Readings left on the phone because replacing them needs the family's keys and this device
    /// holds none right now (`needsVaultKeysToReplace`). They hold the cursor, and the next sync
    /// that has the keys sends them.
    var heldForKeys: Int = 0
    /// Items DossierMD refused for good: the same item gets the same answer on every sync.
    var refused: [RefusedHealthItem] = []
    /// False when a part did not reach the server and still can.
    var complete: Bool = true
    /// Older or late data is left: a later sync goes on with it.
    var moreToSend: Bool = false
    /// Why older or late data was left, unless the keys are missing.
    var failure: Error?
}

/// One reading or night DossierMD refused, on [day] (or at that instant), and the reason it gave.
/// TWIN: Android `RefusedHealthItem`.
struct RefusedHealthItem: Equatable {
    let what: String
    let day: String
    let reason: String
}

/// TWIN: Android `refusedReading`.
func refusedHealthItem(_ row: MeasurementCreate, _ detail: MeasurementRejectionDetail) -> RefusedHealthItem {
    let reason: String
    if let min = detail.min, let max = detail.max {
        reason = "must be between \(entryBoundNumber(min)) and \(entryBoundNumber(max))"
    } else {
        reason = detail.message ?? "the value or unit is not valid"
    }
    return RefusedHealthItem(
        what: prettyMetric(row.metric_type, row.custom_metric), day: row.total_day ?? row.measured_at ?? "", reason: reason)
}

/// What is left to send besides the last days, and how far the phone has read (`catchUpHealth`). It belongs
/// to one unit and one login.
struct HealthCatchUp: Codable, Equatable {
    var familyId: String
    /// Older samples are never read. It stays the same, because a place in the health store counts only for one query.
    var floor: Date
    /// By type: everything written to the health store before it is sent, or named in [days] or [nights].
    var anchors: [String: Data] = [:]
    /// Local days whose totals are still to send.
    var days: Set<String> = []
    /// Nights still to send, by the day they end on.
    var nights: Set<String> = []
    /// The last sync in this unit left nothing.
    var done = false
}

/// The local days a sample from [start] to [end] counts for. One that ends at midnight is not in the next day.
func healthSampleDays(_ start: Date, _ end: Date, calendar: Calendar = .current) -> Set<String> {
    var days: Set<String> = [isoDate(start, in: calendar.timeZone)]
    var day = calendar.startOfDay(for: start)
    while let next = calendar.date(byAdding: .day, value: 1, to: day), next < end {
        days.insert(isoDate(next, in: calendar.timeZone))
        day = next
    }
    return days
}

/// When the local day [day] (yyyy-MM-dd) begins.
func healthDayStart(_ day: String) -> Date? {
    let parts = day.split(separator: "-").compactMap { Int($0) }
    guard parts.count == 3 else { return nil }
    // Not the phone's own calendar, which may count other years.
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = .current
    return calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2]))
        .map { calendar.startOfDay(for: $0) }
}

/// Whether the server can file `row` only with the family's keys. Two kinds of `overwrite` row need
/// them. A day's step total grows until the day is over, and without keys the server keeps the
/// figure it has and leaves the fuller one out. A custom series
/// (`metric_type = "other"`) is stored under a keyed index of its name, so an `overwrite` of one
/// sent keyless is refused with 428 `vault_locked`, and with it the WHOLE batch. Every other row
/// goes up keyless. TWIN: Android `needsVaultKeysToReplace`.
func needsVaultKeysToReplace(_ row: MeasurementCreate) -> Bool {
    row.overwrite && ["other", "steps"].contains(row.metric_type)
}

/// How many of [rows] go in the next upload of at most [max]: never a part of the readings of one moment.
/// The server merges two values of one reading, the later one winning, only when they come together.
/// TWIN: Android `healthUploadCut`.
func healthUploadCut(_ rows: [MeasurementCreate], max: Int) -> Int {
    guard rows.count > max else { return rows.count }
    var cut = max
    while cut > 0, rows[cut - 1].measured_at == rows[cut].measured_at { cut -= 1 }
    return cut > 0 ? cut : max
}

/// Outcome of a cycle import from the health store: [found] days read, [imported] of them saved. A
/// found day that could not be saved must never read as "no cycle data found".
/// Twin: Android `CycleImportResult`.
struct CycleImportResult: Equatable {
    let found: Int
    let imported: Int
}

/// Outcome of an on-device CGM (LibreView) sync. [error] is a user-facing message, or nil.
struct CgmSyncResult {
    let created: Int
    let error: String?
}

/// On-device CGM connection status for the Integrations UI (no credentials — those stay sealed).
struct CgmStatus {
    let memberId: String?
    let lastSync: String?
    let lastError: String?
    let readingCount: Int
}

/// Outcome of a quick-log write: reached the server, or — on a transport failure — captured
/// into the encrypted offline queue for idempotent replay. Callers
/// treat both as "saved"; the repository already toasts the offline case.
enum QuickLogOutcome: Sendable {
    case SYNCED
    case SAVED_OFFLINE
    case CAPTURED
}

/// The server refused a quick-log; the entry stays on this device for review, and that has been said.
/// TWIN: Android RefusedForReviewException.
struct RefusedForReviewError: Error { let cause: Error }

// --- Health-store seam (Android HealthConnectManager ↔ iOS HealthKitManager) ------------------
// The sample types mirror the Kotlin `Hc*` data classes in health/HealthConnectManager.kt so
// the sync logic below ports 1:1. HealthKitManager.swift (ported by a separate unit of work)
// conforms to [HealthSyncing]; do NOT redeclare these types there.

/// One reading from the device health store. Metrics the backend has a first-class type for
/// use that type; everything else is sent as `other` + a stable [customMetric] name.
struct HcSample {
    let metricType: String
    let value: Double
    var value2: Double? = nil
    let unit: String?
    let measuredAt: Date
    /// When metricType == "other", the canonical name the backend groups the series by.
    var customMetric: String? = nil
    /// The originating app that wrote this reading (friendly-mapped, e.g. "Fitbit") — the
    /// sub-provider under the health store. Nil for aggregated daily totals (merged across
    /// apps, so they have no single origin). Sent to the backend as source_app.
    var originApp: String? = nil
    /// Keep CGM identity through mapping; friendly source labels are not origin identifiers.
    var isCgm: Bool = false
    /// The local day (yyyy-MM-dd) a running total counts, sent as `total_day`: the server replaces
    /// that day's earlier total with this one, whatever time either was stamped with.
    var totalDay: String? = nil
}

/// `Measurement.source_app` is `String(120)` server-side, and an over-long value is far worse than
/// a 422: `/measurements/batch` validates PER ROW AND SKIPS, answering 200 — and every draft in a
/// batch carries the same `source_app`, so one over-long label makes the server silently drop the
/// WHOLE batch and report success, after which the caller clears its buffer. Total, invisible data
/// loss. Capped AFTER labelling, because `healthConnectAppLabel`'s unmapped branch returns the
/// bundle id's last dotted segment — a long *dotless* id comes back whole. Twin: Kotlin
/// `SOURCE_APP_MAX`.
let SOURCE_APP_MAX = 120

/// A health-store sleep session + its stage segments (for the hypnogram).
struct HcSleepStage {
    let stage: String
    let start: Date
    let end: Date
}

struct HcSleepSession {
    let start: Date
    let end: Date
    let stages: [HcSleepStage]
    var originApp: String? = nil
}

/// One HealthKit sleep-analysis sample before grouping. `writer` is the identity label
/// (healthConnectOriginLabel, capped at SOURCE_APP_MAX) to group by.
struct HealthSleepSample {
    let writer: String
    let start: Date
    let end: Date
    let stage: String?
}

/// Groups sleep samples into sessions per writer (the existing > 60-minute gap rule within each
/// writer). Only groups with an asleep stage.
func healthSleepSessions(_ samples: [HealthSleepSample]) -> [HcSleepSession] {
    var out: [HcSleepSession] = []
    let writers = Set(samples.map(\.writer)).sorted()
    for writer in writers {
        let sorted = samples.filter { $0.writer == writer }.sorted { $0.start < $1.start }
        var current: [HealthSleepSample] = []
        var lastEnd: Date?
        func emit(_ group: [HealthSleepSample]) {
            guard let start = group.map(\.start).min(), let end = group.map(\.end).max() else { return }
            let stages = group.compactMap { sample -> HcSleepStage? in
                guard let stage = sample.stage else { return nil }
                return HcSleepStage(stage: stage, start: sample.start, end: sample.end)
            }
            guard stages.contains(where: { $0.stage != "awake" }) else { return }
            out.append(HcSleepSession(start: start, end: end, stages: stages, originApp: writer))
        }
        for sample in sorted {
            if let previous = lastEnd, sample.start.timeIntervalSince(previous) > 3600 {
                emit(current)
                current = []
                lastEnd = nil
            }
            current.append(sample)
            lastEnd = max(lastEnd ?? sample.end, sample.end)
        }
        emit(current)
    }
    return out.sorted {
        $0.start != $1.start ? $0.start < $1.start : ($0.originApp ?? "") < ($1.originApp ?? "")
    }
}

/// One merged cycle-log day assembled from the health store's reproductive-health records.
/// Each field maps 1:1 to our cycle-log payload; all optional (a day may have only one).
struct HcCycleDay {
    let date: String // local date, YYYY-MM-DD (Kotlin used LocalDate; its toString() is this)
    var flow: String? = nil // "light"|"medium"|"heavy"
    var bbt: Double? = nil // basal body temperature, °C
    var lhTest: String? = nil // "positive"|"negative"
    var cervicalMucus: String? = nil // "dry"|"sticky"|"creamy"|"watery"|"eggwhite"
    var sexualActivity: String? = nil // "protected"|"unprotected"
}

/// What was written to one type of the health store after a place in it.
struct HealthPage {
    /// Empty for totals and sleep, which are read whole from their [days].
    var samples: [HcSample] = []
    var days: Set<String> = []
    /// The place after this page, or nil when nothing was written.
    var anchor: Data?
}

/// Sleep, as `HealthSyncing.readAdded` names it.
let HEALTH_SLEEP_KIND = "sleep"

/// What the repository needs from the device health store — implemented by
/// `Health/HealthKitManager.swift` (the HealthConnectManager port). Kept protocol-shaped so
/// this file compiles and tests without HealthKit.
protocol HealthSyncing {
    /// Whether the vitals read types are already authorized (Android hasAllPermissions).
    func hasAllPermissions() async -> Bool
    /// Whether the reproductive-health read types are authorized (Android hasCyclePermissions).
    func hasCyclePermissions() async -> Bool
    /// Hands the readings to [emit] in parts. A failure of [emit] ends the read. False when a part of the
    /// window could not be read.
    func readSamples(since: Date, until: Date, emit: ([HcSample]) async throws -> Void) async throws -> Bool
    func readSleepSessions(since: Date, until: Date) async throws -> [HcSleepSession]
    func readCycleDays(since: Date, until: Date) async throws -> [HcCycleDay]
    /// The types `readAdded` reads as readings, in the order to send them, and those that add up to a day's total.
    var readingKinds: [String] { get }
    var totalKinds: [String] { get }
    /// Up to [limit] samples of [kind] from [floor] on, in the order they were written, after [anchor].
    func readAdded(_ kind: String, after anchor: Data?, since floor: Date, limit: Int) async throws -> HealthPage
    /// The totals of whole local days. Throws when one could not be read.
    func readDayTotals(since: Date, until: Date) async throws -> [HcSample]
}

/// Default no-op health store (no permissions / HealthKit unavailable / tests).
struct NoopHealthSync: HealthSyncing {
    init() {}
    func hasAllPermissions() async -> Bool { false }
    func hasCyclePermissions() async -> Bool { false }
    func readSamples(since: Date, until: Date, emit: ([HcSample]) async throws -> Void) async throws -> Bool { true }
    func readSleepSessions(since: Date, until: Date) async throws -> [HcSleepSession] { [] }
    func readCycleDays(since: Date, until: Date) async throws -> [HcCycleDay] { [] }
    var readingKinds: [String] { [] }
    var totalKinds: [String] { [] }
    func readAdded(_ kind: String, after anchor: Data?, since floor: Date, limit: Int) async throws -> HealthPage { HealthPage() }
    func readDayTotals(since: Date, until: Date) async throws -> [HcSample] { [] }
}

/// Service-local error for the Kotlin `error(...)` / NoSuchElementException sites.
struct RepositoryError: Error, LocalizedError {
    let message: String

    init(_ message: String) {
        self.message = message
    }

    var errorDescription: String? { message }
}

/// "enforce" passes; anything else (a `tno_mode` this build does not know, blank or
/// missing) raises ``ClientUpgradeState`` and refuses with `SERVER_NEEDS_NEWER_APP`. Guessing a
/// mode could send a credential the wrong way, so the ceremony stops before anything is sent.
/// TWIN: Android `requireKnownTnoMode` (data/DossierMDRepository.kt), ADR-0062.
/// The rule behind `canViewOfflineCopy`: signed out, or nothing saved, is nothing to view.
func offlineCopyAvailable(signedIn: Bool, hasSnapshot: Bool) -> Bool { signedIn && hasSnapshot }

func requireKnownTnoMode(_ value: Any?) throws {
    guard tnoModeOf(value) == .updateRequired else { return }
    ClientUpgradeState.signal()
    throw ServerNeedsNewerAppError()
}

/// Single entry point the UI talks to (manual DI; held by the App).
/// Networking + auth + the health-store → encrypted-record sync.
final class DossierMDRepository: @unchecked Sendable {
    /// The live API client — carries the offline read-fallback when the vault is wired
    /// ([OfflineFallbackApi], built by `Network.create(tokens:vault:)`; a plain client
    /// otherwise). Android wraps inside the repo (`wrapOffline`) — Swift can't wrap a
    /// concrete class instance, so the wrapped/raw pair is injected instead.
    let api: ApiService
    /// The UNWRAPPED client. The vault refresher + replay worker use this so an offline
    /// "fetch" can never be served from the vault and re-written as freshly synced.
    let rawApi: ApiService
    let tokens: TokenStore
    let health: HealthSyncing
    // On-device CGM pull. Defaulted so existing construction sites need only add the credential
    // store. See [connectCgm]/[syncCgm].
    let libre: LibreLinkUpClient
    private let cgmCreds: CgmCredentialStore?
    // Offline vault. Defaulted nil so existing construction/test
    // sites are untouched; when wired (MainViewModel.makeDefaultRepository) [api] carries the
    // vault read-fallback and the quick-logs gain offline capture.
    private let vault: OfflineVault?
    /// Whether DossierMD refused to show this person. TWIN: Android refusedPeople.
    func isRefused(_ user: String, _ family: String, _ member: String) -> Bool {
        vault?.refusedPeople.known(user, family)?[member] != nil
    }

    // TWIN: Android hubAccessStates; observes revocation from sibling hub/preview reads.
    func hubAccessState(_ user: String, _ family: String, _ member: String) -> HubAccessState? {
        vault?.hubAccessState(user, family, member)
    }
    func readHubData(_ family: String, _ member: String, _ body: HubDataRequest) async throws -> (data: HubDataOut, epoch: String?) {
        if let fallback = api as? OfflineFallbackApi { return try await fallback.hubDataRead(family, member, body) }
        return (try await api.hubData(family, member, body), nil)
    }
    // One lock for every repository: increments and compare-and-clear must be atomic.
    // Never held while deleting files or taking a vault lock. TWIN: Android `exportCleanupLock`.
    private static let exportCleanupLock = NSLock()
    /// Test observer at the file-cleanup/acknowledgement boundary; called without state locks.
    /// TWIN: Android DossierMDRepository.kt `beforeExportCleanupAcknowledged`.
    var beforeExportCleanupAcknowledged: (@Sendable () -> Void)?

    /// Decodes vault JSON in ``loadSessionOffline`` (the cold-start path that never touches the
    /// network). The read-fallback client has its own; this one is for the session itself.
    private let offlineDecoder = JSONDecoder()

    private let deleteVaultKey: () -> Void

    private let sessionUserLock = NSLock()
    private var _sessionUserId: String?
    /// The signed-in session's user id: the ONE userId source for every form-write owner
    /// (`formWriteOwner`) and every capture-identity guard. Never the vault scope, which can be
    /// absent and appear mid-session — an owner built before it appeared would then differ from one
    /// built after, refusing Retry, hiding a live send and re-keying a create. MainViewModel sets it
    /// when it adopts a session and clears it at sign-out.
    var sessionUserId: String? {
        get { sessionUserLock.lock(); defer { sessionUserLock.unlock() }; return _sessionUserId }
        set { sessionUserLock.lock(); _sessionUserId = newValue; sessionUserLock.unlock() }
    }

    /// The capture-identity user guard: a frozen write's user must be the signed-in session's user,
    /// and the vault scope, when present, must belong to that same user. Before any session was
    /// adopted (a bare test repository) it falls back to the vault scope's user.
    private func captureUserMatches(_ vaultUser: String?) -> Bool {
        if let session = sessionUserId, let vaultUser, vaultUser != session { return false }
        let expected = sessionUserId ?? vaultUser
        return CaptureIdentity.userId == nil || expected == nil || CaptureIdentity.userId == expected
    }

    init(
        api: ApiService,
        rawApi: ApiService? = nil,
        tokens: TokenStore,
        health: HealthSyncing = NoopHealthSync(),
        libre: LibreLinkUpClient = LibreLinkUpClient(),
        cgmCreds: CgmCredentialStore? = nil,
        vault: OfflineVault? = nil,
        deleteVaultKey: @escaping () -> Void = VaultKey.delete
    ) {
        self.api = api
        self.rawApi = rawApi ?? api
        self.tokens = tokens
        self.health = health
        self.libre = libre
        self.cgmCreds = cgmCreds
        self.vault = vault
        self.deleteVaultKey = deleteVaultKey
        // The widget's saved policy status retires with the saved summaries it
        // came from. TWIN: Android DossierMDRepository init (vault.onSummariesRetired).
        vault?.onSummariesRetired = { [weak self] _, familyId in
            Task.detached { _ = self?.retireWidgetPolicyStatus(familyId) }
        }
        vault?.hasUnsentWork = { WorkoutDraftStore.isStored }
        vault?.keepUnsentWork = WorkoutDraftStore.keep(at:)
        vault?.returnUnsentWork = WorkoutDraftStore.restore(from:)
        (api as? OfflineFallbackApi)?.setHubPublication { [weak self] in
            guard let self else { return nil }
            return self.withSweepState { self.vaultPublication }
        }
        (api as? OfflineFallbackApi)?.setChanged { [weak self] in self?.refreshVaultDataset($0) }
        tokens.onReservedSessionFinalized = {
            Reminders.cancelHealthSync()
            Reminders.cancelCgmSync()
            GlucoseObserver.stop()
            WidgetRefresh.clear()
        }
        tokens.rejectionCleanupFactory = { [weak self] reservation, refusal in
            guard let self else { return { false } }
            let stamp = self.vault?.scopeStamp()
            let publication = self.withSweepState { self.vaultPublication }
            return { [weak self] in
                guard let self else { return false }
                return self.endReservedVaultSession(reservation, stamp: stamp, publication: publication) {
                    if refusal.keepsOfflineData { self.vault?.hold() }
                    else if self.vault?.heldUser() == nil || self.vault?.heldUser() == self.vault?.activeScope()?.user {
                        self.vault?.wipeAll(); self.deleteVaultKey()
                    }
                }
            }
        }

    }

    /// The widget's saved policy status (status, band, target, summary delta)
    /// retires with the saved summaries it was computed from, on the same measurement, target,
    /// record, roster and replay changes; the facts stay until the next refresh asks again.
    /// TWIN: Android DossierMDRepository.retireWidgetPolicyStatus.
    @discardableResult
    func retireWidgetPolicyStatus(_ familyId: String) -> Bool {
        WidgetRefresh.retirePolicyStatus(familyId: familyId)
    }

    // How far back each incremental health-store sync re-reads, to catch readings that
    // source apps write with a back-dated timestamp after the cursor advanced.
    private static let BACKFILL_LOOKBACK_DAYS: TimeInterval = 3

    /// A first sync sends these days first, and then the rest of the year.
    private static let FIRST_SYNC_DAYS: TimeInterval = 14
    // Label for the HealthDataSource row that on-device CGM readings are attributed to
    // (kind="device"; there's no CGM-specific SourceKind — the label carries the meaning).
    private static let CGM_SOURCE_LABEL = "FreeStyle Libre (CGM)"
    // Throttle for the fire-and-forget vault refresh: loadSession runs on login,
    // app-foreground AND every background poll pass — don't re-GET the 11 datasets
    // more often than this.
    private static let VAULT_REFRESH_MIN_INTERVAL_MS: Int64 = 5 * 60_000
    // TWIN: Android VAULT_TOP_UP_RETRY_MS.
    private static let VAULT_TOP_UP_RETRY_SECONDS: [UInt64] = [2, 8, 30]
    // Readings per upload; the server takes at most 2,000. TWIN: Android HEALTH_BATCH.
    private static let HEALTH_BATCH = 2000

    private static let isoInstant: ISO8601DateFormatter = {
        let fmt = ISO8601DateFormatter()
        fmt.formatOptions = [.withInternetDateTime]
        return fmt
    }()

    private static let isoInstantFractional: ISO8601DateFormatter = {
        let fmt = ISO8601DateFormatter()
        fmt.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return fmt
    }()

    /// Instant.parse parity — accepts with/without fractional seconds.
    private static func parseInstant(_ iso: String) -> Date? {
        isoInstant.date(from: iso) ?? isoInstantFractional.date(from: iso)
    }

    func openRecordExplanation(_ family: String, _ source: SourceRef) async throws -> ExplanationOpening { try await RecordExplanationAccess(rawApi, vault).open(family, source) }
    func readRecordExplanation(_ family: String, _ id: String) async throws -> ExplanationRead { try await RecordExplanationAccess(rawApi, vault).read(family, id) }
    func deleteRecordExplanation(_ family: String, _ id: String) async throws { try await RecordExplanationAccess(rawApi, vault).delete(family, id) }
    func requestRecordExplanation(_ family: String, _ body: ExplanationCreate) async throws -> ExplanationOut { try await rawApi.createExplanation(family, body) }
    func saveRecordExplanationQuestions(_ family: String, _ id: String, _ indices: [Int]) async throws -> ExplanationRead { try await RecordExplanationAccess(rawApi, vault).saveQuestions(family, id, indices) }
    func savedRecordExplanationQuestions(_ family: String, _ member: String, _ cursor: String? = nil) async throws -> SavedQuestionsPage { try await RecordExplanationAccess(rawApi, vault).savedQuestions(family, member, cursor) }
    // `async` so the reader's main-actor callers hop off it: each decrypts and parses the whole
    // saved-explanation envelope.
    func offlineRecordExplanationQuestions(_ family: String, _ member: String) async throws -> [ExplanationRead] { try RecordExplanationAccess(rawApi, vault).savedQuestionsOffline(family, member) }
    func savedRecordComparison(_ family: String, _ source: SourceRef) async throws -> ExplanationRead? { try RecordExplanationAccess(rawApi, vault).savedComparison(family, source) }
    func savedRecordExplanation(_ family: String, _ source: SourceRef) async throws -> ExplanationRead? { try RecordExplanationAccess(rawApi, vault).savedPrimary(family, source) }
    func ownsExplanationAuthorizationChange(_ notification: Notification) -> Bool { (notification.object as? OfflineVault) === vault }
    func explanationScopeStamp() -> OfflineVault.ScopeStamp? { vault?.scopeStamp() }

    // --- DIY condition hubs. Reads go straight through `api` (the offline
    // fallback serves the vaulted list/layout/last data). Writes are online-only: a transport
    // failure is reported, never queued. They use `rawApi` so a 409 re-read is never answered
    // from the vault with a stale version.
    func saveHub(_ familyId: String, _ hubId: String, _ update: HubUpdate) async throws -> HubSaveResult {
        try await saveHubLayout(rawApi, familyId, hubId, update)
    }

    func hasSession() -> Bool { tokens.hasSession() }

    func requestSigninLink(_ email: String) async throws { try await rawApi.requestSigninLink(email) }
    func exchangeSigninLink(_ body: SigninLinkExchangeRequest) async throws -> AttemptGrantOut {
        try await rawApi.exchangeSigninLink(body)
    }

    /// A finished sign-up. `session` is nil when the account was made but the session could not be
    /// read yet: the recovery phrase is still shown, and the session is read again afterwards.
    /// `signInRequired` is set when the account was made but this device could not keep its session
    /// or keys: the phrase is still shown, then the person signs in. `keyProblem` is the server key
    /// check's own message when that is why the keys were not kept. TWIN: Android `RegisterOutcome`.
    struct OpaqueRegisterOutcome {
        let session: Session?
        let recoveryPhrase: String
        var signInRequired = false
        var keyProblem: String?
    }

    /// Fetch `GET /auth/vault-epoch` and check the server's issuer & recovery keys against the
    /// bundled hosted pin or persisted TOFU pin.
    func checkServerKeyPin() async throws -> VaultCustody.ServerPinStatus {
        let epochOut = try await rawApi.vaultEpoch()
        let status = try VaultCustody.evaluateEpochOut(epochOut, baseURL: rawApi.resolvedBaseURL)
        // After the key check, so only a server whose epoch reads (verified, mismatched or awaiting
        // first-use confirmation) can raise "Update required"; still before any credential is sent.
        // TWIN: Android `checkServerPin`.
        try requireKnownTnoMode(epochOut.tno_mode)
        if case .mismatch = status { return status }
        // The pin check reads the issuer only; the epoch's window is checked when the key bundles
        // arrive, after the password has been used. A device clock that puts this fresh epoch
        // outside its window would fail there with a generic error: say what is wrong, up front.
        // TWIN: Android `checkServerKeys` → `DeviceClockWrongException`.
        if let epoch = VaultCustody.parseEpochDict(epochOut.epoch), VaultCustody.deviceClockRefusesEpoch(epoch) {
            throw VaultCustody.DeviceClockWrongError()
        }
        return status
    }

    /// ADR-0062: whether "View offline copy" has something to show: a signed-in session on this
    /// device (unlocked, or behind the app lock, which then still comes first) AND a saved
    /// snapshot of it in the offline vault. The same snapshot `loadSessionOffline` opens from.
    /// Reads no key and decrypts nothing. TWIN: Android `canViewOfflineCopy`.
    func canViewOfflineCopy() -> Bool {
        let signedIn: Bool
        switch tokens.credentialState() {
        case .present, .refreshOnly, .locked: signedIn = true
        default: signedIn = false
        }
        return offlineCopyAvailable(signedIn: signedIn, hasSnapshot: vault?.hasActiveSnapshot(VaultDatasets.ME) == true)
    }

    /// ADR-0062: read the public `GET /client-policy` (no Authorization header) and say whether
    /// this build is below the operator's floor. true = below, false = supported, nil = could not
    /// tell (offline, a non-200, bad JSON, an older server's 404, the 4 s session deadline).
    /// Changes nothing. TWIN: Android `checkClientPolicy`.
    func checkClientPolicy() async -> Bool? {
        guard let policy = try? await OfflinePolicy.withDeadline(OfflinePolicy.sessionDeadline, { [rawApi] in
            try await rawApi.clientPolicy()
        }) else { return nil }
        return clientBelowFloor(kind: CLIENT_KIND, version: CLIENT_VERSION, minimumVersions: policy.floors)
    }

    /// Login ALWAYS uses OPAQUE (`/auth/opaque/login/start` -> `/finish`).
    /// Never sends a plaintext password to `POST /auth/login`.
    func login(email: String, password: String, proof: SigninAttemptProof? = nil, secretKey: String? = nil) async throws -> LoginOutcome {
        let cleanEmail = email.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanSk = secretKey?.trimmingCharacters(in: .whitespacesAndNewlines)
        return try await opaqueLogin(
            email: cleanEmail,
            password: password,
            secretKey: (cleanSk?.isEmpty == false) ? cleanSk : nil,
            proof: proof
        )
    }

    /// A sign-up between its two halves: the finish body, built and held in memory only, waiting
    /// for the code DossierMD emails. A wrong code may be tried again on the same ceremony.
    /// TWIN: Android data/DossierMDRepository.kt `PendingSignup`.
    final class PendingSignup {
        let email: String
        let needsCode: Bool
        fileprivate let built: VaultCustody.OpaqueRegistrationFinishResult
        fileprivate let userId: String
        fileprivate init(email: String, needsCode: Bool, built: VaultCustody.OpaqueRegistrationFinishResult, userId: String) {
            self.email = email
            self.needsCode = needsCode
            self.built = built
            self.userId = userId
        }
    }

    /// The first half of a sign-up: make the account's keys and recovery phrase on this device
    /// (`/auth/opaque/register/start`), seal C2 v4 recovery escrow (unless `strictTno`) after
    /// verifying `pub_recovery` against the server-key pin, and build the finish body. The
    /// password never leaves the device. TWIN: Android `startSignup`, web lib/tnoAuth.ts.
    func startSignup(
        email: String,
        password: String,
        displayName: String,
        familyName: String,
        country: String,
        acceptance: AccountAcceptanceRequest,
        secretKey: String? = nil,
        strictTno: Bool = false
    ) async throws -> PendingSignup {
        let cleanEmail = email.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanSk = secretKey?.trimmingCharacters(in: .whitespacesAndNewlines)
        let activeSk = (cleanSk?.isEmpty == false) ? cleanSk : nil
        let (blindScalar, blindedB64) = try VaultCustody.prepareOpaqueRegistration(
            password: password,
            secretKey: activeSk
        )
        let startOut = try await rawApi.opaqueRegisterStart(
            OpaqueRegisterStartIn(
                email: cleanEmail,
                blinded_element: blindedB64,
                display_name: displayName.trimmingCharacters(in: .whitespacesAndNewlines),
                family_name: familyName.trimmingCharacters(in: .whitespacesAndNewlines),
                country: country,
                acceptance: acceptance
            )
        )
        let built = try VaultCustody.buildOpaqueRegistrationFinish(
            password: password,
            secretKey: activeSk,
            email: cleanEmail,
            blindScalar: blindScalar,
            startOut: startOut,
            strictTno: strictTno,
            baseURL: rawApi.resolvedBaseURL
        )
        return PendingSignup(email: cleanEmail, needsCode: startOut.verification_required == true,
                             built: built, userId: startOut.user_id)
    }

    /// The second half: send the finish body with the emailed code, then save the session and
    /// store the keys made in ``startSignup``. TWIN: Android `finishSignup`.
    func finishSignup(_ pending: PendingSignup, emailCode: String?) async throws -> OpaqueRegisterOutcome {
        let login = tokens.loginGeneration()
        var finishIn = pending.built.finishIn
        finishIn.email_code = emailCode.map(normalizeCode)
        let pair = try await rawApi.opaqueRegisterFinish(finishIn)
        let phrase = pending.built.recoveryPhrase
        // The account exists from here on: its one-time recovery phrase is returned whatever
        // happens next, or it would be lost. A session or keys this device could not keep are
        // dropped (no keys, no session) and the person signs in after saving the phrase. So is an
        // answer that came after another login began or ended, and that login is left alone.
        // TWIN: Android `finishSignup`.
        var mine: Int?
        do {
            let saved = try tokens.save(pair, login: login)
            mine = saved
            let epochOut = try? await rawApi.vaultEpoch()
            let epoch = epochOut.flatMap { VaultCustody.parseEpochDict($0.epoch) }
            try tokens.withLogin(saved) {
                let lockEnabled = tokens.biometricEnabled() || tokens.pinLockEnabled()
                try VaultCustody.storeBundles(
                    [pending.built.bundle],
                    epoch: epoch,
                    appLockEnabled: lockEnabled,
                    baseURL: rawApi.resolvedBaseURL
                )
                VaultCustody.storeJournalKey(
                    pending.userId,
                    vkJournal: pending.built.vkJournal,
                    persistWrap: true,
                    appLockEnabled: lockEnabled
                )
            }
        } catch {
            // The server key check's refusal keeps its own warning.
            let keyProblem = (error as? VaultCustody.ServerKeyUnverifiedError)?.errorDescription
            if let mine { abandonSignIn(mine) }
            return OpaqueRegisterOutcome(session: nil, recoveryPhrase: phrase, signInRequired: true, keyProblem: keyProblem)
        }
        let session = try? await loadSession()
        if tokens.loginGeneration() != mine {
            return OpaqueRegisterOutcome(session: nil, recoveryPhrase: phrase, signInRequired: true)
        }
        return OpaqueRegisterOutcome(session: session, recoveryPhrase: phrase)
    }

    /// Both halves at once, for a server that asks for no emailed code.
    func opaqueRegister(
        email: String,
        password: String,
        displayName: String,
        familyName: String,
        country: String,
        acceptance: AccountAcceptanceRequest,
        secretKey: String? = nil,
        strictTno: Bool = false
    ) async throws -> OpaqueRegisterOutcome {
        let pending = try await startSignup(email: email, password: password, displayName: displayName,
                                            familyName: familyName, country: country, acceptance: acceptance,
                                            secretKey: secretKey, strictTno: strictTno)
        return try await finishSignup(pending, emailCode: nil)
    }

    /// The vault could not be unlocked after DossierMD accepted the sign-in: the key bundle could
    /// not be fetched, failed verification, or the second factor outlived the key it waited for.
    /// Carries the cause for classification only (reachable or not) — never key material, and
    /// nothing here is logged. The session it saved is given up already.
    /// TWIN: Android DossierMDRepository.kt.
    struct VaultUnlockError: Error {
        let underlying: Error?
    }

    #if DEBUG
    /// Test seam: fixed OPAQUE client randomness, so a stubbed server can answer with the recorded
    /// KE2 of tests/fixtures/tno_crypto_vectors_v1.json. Compiled out of release builds.
    static var opaqueLoginRandomnessForTest: (blind: TnoCrypto.BigUInt, nonce: Data, ephPriv: TnoCrypto.BigUInt)?
    #endif

    /// Fetch and unlock this login's key bundle. A failure is thrown, not swallowed: the session
    /// would otherwise open with every family request locked and nothing saying why. `login` is the
    /// one its save began: nothing is stored once another took its place.
    private func unlockVault(muk: Data, login: Int) async throws {
        let keys: VaultKeysOut
        do {
            let vk = try await rawApi.vaultKeys()
            keys = vk
            try tokens.withLogin(login) {
                _ = try VaultCustody.unlockFromVaultKeys(
                    vk,
                    muk: muk,
                    appLockEnabled: tokens.biometricEnabled() || tokens.pinLockEnabled(),
                    baseURL: rawApi.resolvedBaseURL
                )
            }
        } catch {
            // Whatever ended it, a timeout or a cancel included: the session just saved could open
            // nothing, so it is given up. TWIN: Android `unlockVaultAfterSignIn`.
            abandonSignIn(login)
            if error is CancellationError || (error as? URLError)?.code == .cancelled { throw error }
            throw VaultUnlockError(underlying: error)
        }
        onVaultUnlocked()
        resealRecoveryCopiesInBackground(keys, login: login)
    }

    /// An email change left a 72-hour recovery copy under the old address: seal it again now
    /// the keys are open, for as long as `login` lasts. Twin of Android and web
    /// `resealRecoveryCopiesInBackground` (lib/api.ts).
    private func resealRecoveryCopiesInBackground(_ keys: VaultKeysOut, login: Int) {
        guard (keys.family_keys ?? []).contains(where: { $0.recovery_escrow_stale == true }) else { return }
        let api = rawApi
        let baseURL = rawApi.resolvedBaseURL
        let tokens = tokens
        Task.detached {
            await VaultCustody.resealStaleRecoveryCopies(
                keys,
                baseURL: baseURL,
                email: { try await api.me().email },
                // The address and the keys are this login's only while it lasts.
                pubRecovery: { try await api.vaultEpoch().pub_recovery },
                send: {
                    try tokens.withLogin(login)
                    _ = try await api.setStrictTno($0)
                }
            )
        }
    }

    private var appLockArmed: Bool { tokens.biometricEnabled() || tokens.pinLockEnabled() }

    /// Throws unless `epochOut` is signed by this server's confirmed keys and this device's clock
    /// can use it.
    private func requireServerKeysVerified(_ epochOut: VaultEpochOut) throws {
        if let epoch = VaultCustody.parseEpochDict(epochOut.epoch), VaultCustody.deviceClockRefusesEpoch(epoch) {
            throw VaultCustody.DeviceClockWrongError()
        }
        switch try VaultCustody.evaluateEpochOut(epochOut, baseURL: rawApi.resolvedBaseURL) {
        case .verified: return
        case .mismatch(let message): throw VaultPinError.mismatch(message)
        case .needsConfirmation(let origin, let fingerprint, _, _, _):
            throw VaultPinError.unconfirmed(origin: origin, fingerprint: fingerprint)
        }
    }

    /// Open this login's keys again with the password, keeping the session: a family's keys changed
    /// (`VaultUnlockPrompt`). Nothing here ends the session, whatever fails: signing out would
    /// delete the entries waiting to be sent. False when the server has no copy of `familyId`'s
    /// keys for this login; a stored copy settles the prompt itself.
    /// TWIN: web `api.unlockVaultInPlace` ↔ Android `unlockVaultInPlace`.
    func unlockVaultInPlace(
        familyId: String, email: String, password: String, secretKey: String?,
        admission: @escaping @MainActor @Sendable () -> SigninAttemptProof? = { nil }
    ) async throws -> Bool {
        let login = tokens.loginGeneration()
        let generation = tokens.displayGeneration()
        // What can fail without the password comes first: a started proof is charged as an attempt.
        let keys = try await rawApi.vaultKeys()
        try requireServerKeysVerified(VaultEpochOut(epoch: keys.vault_epoch))
        let (proof, muk) = try await OpaqueAccount.reauthProofAndKey(email: email, password: password, secretKey: secretKey) {
            [rawApi] ke1 in
            let admitted = await admission()
            return try await rawApi.opaqueReauthStart(OpaqueProofStartIn(
                ke1: ke1, preauth_nonce: admitted?.preauth_nonce, attempt_grant: admitted?.attempt_grant))
        }
        // Clears the charged attempt. The keys open without it.
        try? await rawApi.opaqueReauthFinish(OpaqueLoginFinishIn(ceremony_id: proof.ceremonyId, ke3: proof.ke3))
        try Task.checkCancellation()
        // Storing the keys closes the sheet that started this, so the rest must not end with it.
        try await Task.detached { [self] in
            // Not into a phone that was locked, or a login that ended, while this ran.
            try tokens.withSessionGeneration(generation) {
                _ = try VaultCustody.unlockFromVaultKeys(
                    keys, muk: muk, appLockEnabled: appLockArmed, baseURL: rawApi.resolvedBaseURL)
            }
            await keepNewVaultKeys()
            resealRecoveryCopiesInBackground(keys, login: login)
        }.value
        guard let copy = keys.family_keys?.first(where: { $0.family_id.lowercased() == familyId.lowercased() }),
              let held = VaultCustody.heldKeyEpoch(familyId) else { return false }
        return held >= copy.key_epoch
    }

    /// Whether this login can open `familyId`'s records here, asked of the server: one it still has to
    /// be given is noted for the page (`VaultUnlockPrompt.blockOf`), and a sealed copy newer than what
    /// is held asks for the password. `asked` = the person pressed the button, so it asks again even
    /// for a copy that did not open before. TWIN: Android `checkFamilyKeys`.
    func checkFamilyKeys(_ familyId: String, asked: Bool = false) async throws {
        let generation = tokens.displayGeneration()
        let keys = try await rawApi.vaultKeys()
        try tokens.withSessionGeneration(generation) {
            VaultUnlockPrompt.shared.note(keys)
            guard let copy = keys.family_keys?.first(where: { $0.family_id.lowercased() == familyId.lowercased() }),
                  (VaultCustody.heldKeyEpoch(familyId) ?? 0) < copy.key_epoch else { return }
            VaultUnlockPrompt.shared.raise(familyId, neededEpoch: copy.key_epoch, asked: asked, quietly: !asked)
        }
    }

    /// New family keys are in memory: put them behind the app lock too, and let what waited go on.
    /// A failed seal costs one more password prompt after the next app unlock, nothing else.
    private func keepNewVaultKeys() async {
        if appLockArmed { _ = try? await tokens.resealVaultCustody() }
        onVaultUnlocked()
        await MainActor.run { OfflineState.shared.refreshReads() }
    }

    /// Ask for a key change of `familyId` (`FamilyKeyChange`). The password opens the owner's own
    /// keys here (they sign the new copies) and its proof rides the request; the password itself is
    /// never sent. Afterwards the attempt is `FamilyKeyChange.pending`, also when the answer was
    /// lost: the next status read tells which.
    /// TWIN: web lib/familyKeyChange.ts `requestKeyChange` ↔ Android `requestFamilyKeyChange`.
    func requestFamilyKeyChange(
        familyId: String, email: String, password: String, secretKey: String?,
        secondFactor: @MainActor () async throws -> SecondFactor
    ) async throws {
        let login = tokens.loginGeneration()
        let generation = tokens.displayGeneration()
        let refusal = OpaqueAccount.Refusal(message: KeyChangeCopy.NOT_PREPARED)
        let baseURL = rawApi.resolvedBaseURL

        // Everything that can fail without the password comes before it: a started proof is
        // charged as an attempt until the request that carries it is accepted.
        let keys = try await rawApi.vaultKeys()
        let roster = try await rawApi.memberPublicKeys(familyId)
        var server = try await rawApi.vaultEpoch()
        guard let family = keys.family_keys?.first(where: { $0.family_id == familyId }) else { throw refusal }
        if keys.has_secret_key, secretKey?.isEmpty != false {
            throw OpaqueAccount.Refusal(message: "This account also needs its Secret Key to confirm your password.")
        }
        if (VaultCustody.heldKeyEpoch(familyId) ?? 0) < family.key_epoch {
            try tokens.withSessionGeneration(generation) {
                VaultUnlockPrompt.shared.raise(familyId, neededEpoch: family.key_epoch, asked: true, quietly: true)
            }
            throw FamilyKeyChange.OldKeysError()
        }
        // A family without a 72-hour copy does not gain one here.
        if server.pub_recovery?.isEmpty == true || !family.recovery_escrow_active || family.strict_tno {
            server.pub_recovery = nil
        }
        try requireServerKeysVerified(server)
        let recoveryKey = try server.pub_recovery.map { try TnoCrypto.b64uDecode($0) }
        if let recoveryKey { try VaultCustody.verifyRecoveryKeyAgainstPin(recoveryKey, baseURL: baseURL) }

        let (proof, muk) = try await OpaqueAccount.reauthProofAndKey(email: email, password: password, secretKey: secretKey) {
            [rawApi] in try await rawApi.opaqueReauthStart(OpaqueProofStartIn(ke1: $0))
        }
        let made: FamilyKeyChange.Made
        do {
            let own = try OpaqueAccount.openUserKeys(keys, muk: muk)
            made = try FamilyKeyChange.build(
                familyId: familyId, userId: keys.user_id, email: email, keyEpoch: family.key_epoch + 1,
                roster: roster, xwingSeed: own.xwingSeed, edSeed: own.edSeed, pubRecovery: recoveryKey)
        } catch {
            throw refusal
        }

        let factor = try await secondFactor()
        // Both sealed headers name the access token, so it is renewed now and not on the way.
        guard await refreshAccess(reusePublished: false) == .ok, let bearer = tokens.accessToken() else {
            throw URLError(.notConnectedToInternet)
        }
        let path = "/families/\(familyId)/key-change"
        guard let grant = VaultCustody.grantHeaderForRequest(
            rawPath: path, method: "POST", bearerToken: bearer, baseURL: baseURL, includePrivate: true, includeBlindSeeds: true
        ), let newKeys = VaultCustody.sealForServer(
            made.bundle, rawPath: path, method: "POST", bearerToken: bearer, baseURL: baseURL
        ) else { throw refusal }
        let mine = FamilyKeyChange.Pending(
            familyId: familyId, attemptId: UUID().uuidString.lowercased(), recoveryPhrase: made.recoveryPhrase,
            done: false, userId: keys.user_id, bundle: made.bundle)
        let body = FamilyKeyChangeIn(
            attempt_id: mine.attemptId,
            new_keys: newKeys,
            new_pub_vault_sig: made.pubVaultSig,
            new_pub_vault_private_sig: made.pubVaultPrivateSig,
            member_copies: made.copies,
            recovery_wrapped: made.recoveryWrapped,
            recovery_hsm_wrapped: made.recoveryHsmWrapped,
            opaque_ceremony_id: proof.ceremonyId,
            opaque_ke3: proof.ke3,
            totp_code: factor.totpCode,
            passkey_handle: factor.passkey?.handle,
            passkey_assertion: factor.passkey?.assertion
        )
        try Task.checkCancellation()
        try tokens.withLogin(login) { FamilyKeyChange.shared.publish(mine) }
        // Detached: leaving the screen must not lose the phrase of a change the server may
        // already be making.
        try await Task.detached { [self] in
            var knownBy: TimeInterval?
            do {
                _ = try await rawApi.requestFamilyKeyChange(familyId, grant: grant, body)
            } catch {
                if !outcomeUnknown(error) || error is VaultKeysChangedError {
                    FamilyKeyChange.shared.advance(mine, nil)
                    throw error
                }
                knownBy = ProcessInfo.processInfo.systemUptime + FamilyKeyChange.lostAnswerGraceSeconds
            }
            Task.detached { [knownBy] in await self.followFamilyKeyChange(mine, login: login, knownBy: knownBy) }
        }.value
    }

    /// Follow the attempt to its end, whichever screen is showing. The phrase is dropped only on the
    /// server's word: the attempt failed, or the server no longer tells about it and the family's
    /// keys are not the ones made here. `knownBy` is set when the request's answer was lost.
    /// Nothing is read or adopted while the app is locked.
    private func followFamilyKeyChange(_ mine: FamilyKeyChange.Pending, login: Int, knownBy: TimeInterval?) async {
        let state = FamilyKeyChange.shared
        var refusedSince: TimeInterval?
        while state.pending === mine {
            try? await Task.sleep(nanoseconds: UInt64(FamilyKeyChange.pollSeconds * 1_000_000_000))
            guard tokens.loginGeneration() == login else { state.advance(mine, nil); return }
            let generation = tokens.displayGeneration()
            let readAt = ProcessInfo.processInfo.systemUptime
            func end(_ message: String) { state.advance(mine, nil, .init(familyId: mine.familyId, message: message)) }
            guard tokens.accessToken() != nil else { continue }
            var attempt: FamilyKeyChangeAttempt?
            do {
                attempt = try await rawApi.familyKeyChange(mine.familyId).attempt
                refusedSince = nil
            } catch {
                guard OfflinePolicy.isApiRejection(error, statusCodes: [403, 404]) else { continue }
                refusedSince = refusedSince ?? readAt
            }
            let own = attempt?.attempt_id == mine.attemptId ? attempt : nil
            if own?.status == "failed" { end(KeyChangeCopy.failure(own?.error)); return }
            if own == nil {
                // Another attempt may have replaced a finished one: the keys themselves tell.
                guard let used = try? mine.isUsed(try await rawApi.vaultKeys()) else { continue }
                if !used {
                    if let refusedSince {
                        if readAt - refusedSince >= FamilyKeyChange.refusedReadsSeconds { end(KeyChangeCopy.failure("owner_changed")) }
                    } else if let knownBy {
                        if readAt >= knownBy { end(KeyChangeCopy.NOT_RECEIVED) }
                    } else {
                        end(KeyChangeCopy.failure(nil))
                    }
                    continue
                }
            } else if own?.status != "done" {
                continue
            }
            do {
                try tokens.withSessionGeneration(generation) {
                    // This phone then doesn't ask for the password again; if it fails, the prompt does.
                    try? VaultCustody.adoptChangedFamilyKeys(
                        userId: mine.userId, bundle: mine.bundle, appLockEnabled: appLockArmed,
                        baseURL: rawApi.resolvedBaseURL)
                }
            } catch { continue } // locked meanwhile: again once it is open
            if state.advance(mine, mine.finished()) { await keepNewVaultKeys() }
        }
    }

    private func opaqueLogin(email: String, password: String, secretKey: String?, proof: SigninAttemptProof?) async throws -> LoginOutcome {
        let login = tokens.loginGeneration()
        let state = try OpaqueAccount.startLogin(email: email.lowercased(), password: password, secretKey: secretKey)
        let start = OpaqueLoginStartIn(email: email, ke1: TnoCrypto.b64uEncode(state.ke1))
        let startOut = try await rawApi.opaqueLoginStart(proof?.applying(to: start) ?? start)
        let fin = try TnoCrypto.opaqueClientFinishLogin(state, ke2: try TnoCrypto.b64uDecode(startOut.ke2))
        let r = try await rawApi.opaqueLoginFinish(
            OpaqueLoginFinishIn(ceremony_id: startOut.ceremony_id, ke3: TnoCrypto.b64uEncode(fin.ke3))
        )
        if r.totp_required, let challenge = r.challenge {
            VaultCustody.stashPendingTwofaMuk(fin.muk, challenge: challenge)
            return .totp(challenge: challenge)
        }
        if r.passkey_required, let challenge = r.challenge {
            VaultCustody.stashPendingTwofaMuk(fin.muk, challenge: challenge)
            return .passkey(challenge: challenge)
        }
        try await unlockVault(muk: fin.muk, login: tokens.save(r.tokenPair(), login: login))
        return .ok(session: try await loadSession())
    }

    /// Save the second step's session and unlock with the key the password step left behind, taken
    /// before the save clears it. A key that is gone is a failed unlock too, and saves nothing.
    private func finishSecondStep(challenge: String, pair: TokenPair, login: Int) async throws {
        guard let pendingMuk = VaultCustody.consumePendingTwofaMuk(challenge: challenge) else {
            throw VaultUnlockError(underlying: nil)
        }
        try await unlockVault(muk: pendingMuk, login: tokens.save(pair, login: login))
    }

    /// Second login step: exchange the challenge + an OTP/recovery code for a session.
    func verifyTwofa(challenge: String, code: String) async throws -> Session {
        let login = tokens.loginGeneration()
        let pair = try await api.twofaVerify(TwoFAVerifyRequest(
            challenge: challenge,
            code: code.trimmingCharacters(in: .whitespacesAndNewlines)
        ))
        try await finishSecondStep(challenge: challenge, pair: pair, login: login)
        return try await loadSession()
    }

    /// The options for the passkey check a correct password asked for.
    func passkeyFactorBegin(challenge: String) async throws -> PasskeyFactorOptionsOut {
        try await api.passkeyFactorBegin(PasskeyFactorBeginRequest(challenge: challenge))
    }

    /// Second login step for a passkey-only account: joins the path behind ``verifyTwofa``.
    func passkeyFactorComplete(challenge: String, handle: String, credential: [String: JSONValue]) async throws -> Session {
        let login = tokens.loginGeneration()
        let pair = try await api.passkeyFactorComplete(PasskeyFactorCompleteRequest(challenge: challenge, handle: handle, credential: credential))
        try await finishSecondStep(challenge: challenge, pair: pair, login: login)
        return try await loadSession()
    }

    /// Resolve the active unit (the personal one by default) and the caller's self.
    ///
    /// [refreshVault] exists for the background glucose path. The vault refresh is throttled by a
    /// PER-INSTANCE marker, so a repository built fresh in a woken background process always misses
    /// the throttle and fires a full ~11-request sync plus 11 encrypted file writes — an absurd
    /// price for delivering one glucose reading, and paid on every cold delivery.
    ///
    /// [callDeadline] bounds EACH of the three session reads on its own (the recovery loop, D11): one
    /// budget round all three could never be met on a link where every round trip takes 5–10 s,
    /// though each read answered. A read that runs out throws `URLError(.timedOut)` — a transport
    /// failure by type, so ``OfflinePolicy/isUnreachable(_:)`` reads it as "could not reach", never
    /// as the caller's own cancellation. Nil (every other caller) leaves the reads to the caller's
    /// own bound. Twin: Android `loadSession(callDeadlineMs)`.
    ///
    /// [background] is a read whose session the app does not adopt: a reminder check, a sync, a
    /// snapshot refresh. It neither ends another session read nor is ended by one. When a read the
    /// app adopts (or a profile save) starts meanwhile, that one decides the preferences and the
    /// vault, and this read leaves them alone. Of reads that overlap, only one that started later
    /// than the last to publish may publish. Twin: Android `loadSession(background)`.
    private let flagGenerationLock = NSLock()
    private var flagGeneration = 0
    private func beginFlagRequest() -> Int {
        flagGenerationLock.lock(); defer { flagGenerationLock.unlock() }
        flagGeneration += 1
        return flagGeneration
    }
    func invalidateFeatureFlags() { _ = beginFlagRequest() }
    private func currentFlagRequest() -> Int {
        flagGenerationLock.lock(); defer { flagGenerationLock.unlock() }
        return flagGeneration
    }
    private var readOrder = 0
    private var publishedRead = 0
    private func nextReadOrder() -> Int {
        flagGenerationLock.lock(); defer { flagGenerationLock.unlock() }
        readOrder += 1
        return readOrder
    }
    private func claimPublication(_ order: Int) -> Bool {
        flagGenerationLock.lock(); defer { flagGenerationLock.unlock() }
        guard order > publishedRead else { return false }
        publishedRead = order
        return true
    }
    private func flagRequestCurrent(_ request: Int) -> Bool {
        flagGenerationLock.lock(); defer { flagGenerationLock.unlock() }
        return request == flagGeneration
    }

    /// With no app lock, a new process gets its family keys back from the device's own wrap.
    /// TWIN: Android `restoreBackgroundKeys`.
    private func restoreBackgroundKeys() {
        if !(tokens.biometricEnabled() || tokens.pinLockEnabled()), VaultCustody.restoreHardwareBackgroundWrap() {
            onVaultUnlocked()
        }
    }

    func loadSession(
        refreshVault: Bool = true, applyPreferences: Bool = true, callDeadline: TimeInterval? = nil, preferredFamilyId: String? = nil,
        background: Bool = false
    ) async throws -> Session {
        restoreBackgroundKeys()
        let login = tokens.loginGeneration()
        let flagsRequest = background ? currentFlagRequest() : beginFlagRequest()
        let order = nextReadOrder()
        let preferenceGeneration = tokens.displayGeneration()
        let preferenceRevision = !applyPreferences ? nil
            : background ? tokens.currentFormatRevision() : tokens.reserveFormatRevision(preferenceGeneration)
        func bounded<T: Sendable>(_ call: @escaping @Sendable () async throws -> T) async throws -> T {
            guard let callDeadline else { return try await call() }
            guard let value = try await OfflinePolicy.withDeadline(callDeadline, call) else {
                throw URLError(.timedOut)
            }
            return value
        }
        func requireCurrent() throws {
            guard tokens.displayGeneration() == preferenceGeneration,
                  background || flagRequestCurrent(flagsRequest) else { throw CancellationError() }
        }
        let me = try await bounded { [rawApi] in try await rawApi.me() }
        try requireCurrent()
        VaultUnlockPrompt.shared.keepOnly(me.units.map(\.id))
        // First, whatever [refreshVault] says: data held for a signed-out user is claimed or wiped
        // before anything arms the scope for this one (`refreshVaultSoon` does). Twin: Android.
        let held = reconcileHeldVault(me.id, login: login)
        // Only the decoded live /me above can revoke a vault, never an unreachable read or
        // loadSessionOffline. Check the claimed scope before any later read or refresh can change it.
        // TWIN: android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt `loadSession`.
        try Task.checkCancellation()
        // An older user's answer must not wipe another account's active vault, even if it
        // switches AFTER this check: the generation is compared again under the vault lock.
        // Nor may an older background answer wipe a family adopted since it began.
        if let stamp = vault?.scopeStamp(), stamp.user == me.id, flagRequestCurrent(flagsRequest),
           !OfflinePolicy.vaultFamilyStillMember(stamp.family, me.units.map(\.id)) {
            _ = wipeOfflineVaultIfScope(stamp)
        }
        if held == .discarded { markExportCleanupPending() }
        retryExportCleanup()
        guard let unit = me.units.first(where: { $0.id == preferredFamilyId })
            ?? me.units.first(where: { $0.is_personal }) ?? me.units.first else {
            throw RepositoryError("account has no family")
        }
        // A family whose key this phone doesn't hold opens too: its pages say why (`VaultUnlockPrompt`),
        // and Settings, Help and Support stay in reach. TWIN: Android `loadSession`.
        let members: [MemberDto]?
        do {
            members = try await bounded { [rawApi] in try await rawApi.members(unit.id) }
        } catch {
            guard !background, lacksFamilyKey(error) else { throw error }
            members = nil
        }
        // Until the key is here the saved copy says which person this login is, so going offline
        // doesn't show someone else's records first.
        let own: String?
        if let members {
            own = members.first(where: { $0.is_self })?.id
        } else {
            own = vault.flatMap { savedSelf($0, me.id, unit.id) }
        }
        try requireCurrent()
        let flags = try await bounded { [rawApi] in try await rawApi.featureFlags(unit.id) }
        try requireCurrent()
        // Seat capabilities for the solo declutter (UI/Capabilities.swift) remain optional:
        // nil on failure means "not solo", so nothing is ever hidden by an error.
        // Bounded because it is the one call on the session path with NO vault fallback, so
        // offline it would otherwise sit on a dead socket after everything else has resolved.
        var usage: UsageOut?
        if let bounded = try? await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
            [rawApi] in try await rawApi.usage(unit.id)
        }) {
            usage = bounded
        }
        try Task.checkCancellation()
        try requireCurrent()
        var newest = flagRequestCurrent(flagsRequest)
        if applyPreferences, newest {
            let (claimed, accepted) = await MainActor.run {
                guard claimPublication(order) else { return (false, true) }
                return (true, tokens.withDisplayGeneration(preferenceGeneration, revision: preferenceRevision) { applySessionPrefs(me) })
            }
            guard accepted || background else { throw CancellationError() }
            newest = claimed && accepted
            if newest { persistDisplayPrefs(me, generation: preferenceGeneration, revision: preferenceRevision) }
        }
        try requireCurrent()
        let session = Session(
            me: me,
            activeFamilyId: unit.id,
            selfMemberId: own,
            featureFlags: flags,
            role: unit.role ?? "member",
            usage: usage,
            flagResolution: .resolved, sessionEpoch: tokens.formEpoch(), selfLocked: members == nil,
            selfUnknown: members == nil && own == nil
        )
        // The claimed entries go out now. Idempotency keys are user-scoped server-side, so an entry
        // that did land before the session expired is answered with its original receipt.
        if held == .resumed { scheduleSessionReplay() }
        // Keep the offline snapshot fresh (background, throttled). Only while this login lasts: a
        // session read that a sign-out overtook would make the copy held for the next sign-in active.
        if refreshVault, newest, flagRequestCurrent(flagsRequest) {
            tokens.withDisplayGeneration(preferenceGeneration) { if !tokens.isEnding { refreshVaultSoon(session) } }
        }
        return session
    }

    /// Account-wide display preferences that ride /me — applied identically whether the session
    /// came from the server or from the vault.
    @MainActor func applySessionPrefs(_ me: Me) {
        // Apply the account's preferred timezone app-wide (date/time formatting).
        DateFormatPrefs.apply(accountFormatPreferences(me))
        // Apply the account's preferred temperature unit (°C/°F) app-wide.
        TempUnitPrefs.set(me.temperature_unit)
        // Apply the account's synced measurement unit system (metric/imperial) app-wide.
        UnitSystemPrefs.set(me.unit_system)
    }

    /// Refresh the existing owned ME snapshot; no new unowned defaults.
    /// Twins: web AuthProvider/FormatCard ↔ Android persistDisplayPrefs.
    func persistDisplayPrefs(_ me: Me, generation: Int, revision: Int? = nil) {
        let confirmedRevision = revision ?? tokens.reserveFormatRevision(generation)
        var publication: VaultRefreshGuard?
        var epoch: VaultRefreshGuard?
        tokens.withDisplayGeneration(generation, revision: confirmedRevision) {
            // TWIN: Android persistDisplayPrefs. A preference save fences ME alone, never datasets.
            let retired = withSweepState { () -> VaultRefreshGuard in
                epoch = vaultPublication
                let previous = mePublication
                mePublication = VaultRefreshGuard(); publication = mePublication
                return previous
            }
            retired.cancel()
        }
        guard let publication, let epoch else { return }
        guard let v = vault else { return }
        let stamp = v.scopeStamp()
        guard stamp.user == me.id, let family = stamp.family else { return }
        tokens.withDisplayGeneration(generation, revision: confirmedRevision) {
            epoch.publish {
                publication.publish {
                    try? v.withScope(stamp) {
                        guard let data = try? JSONEncoder().encode(me), let json = String(data: data, encoding: .utf8) else { return }
                        v.write(me.id, family, VaultDatasets.ME, json)
                    }
                }
            }
        }
    }

    /// The saved account's dates and zone, for a tap that starts this process before any screen has
    /// applied them; what is applied now when nothing is saved. Twin: Android storedDisplayContext.
    func storedDisplayContext() -> FormatContext {
        guard let v = vault, let scope = v.activeScope(),
              let me: Me = readVault(v, scope.user, scope.family, VaultDatasets.ME), me.id == scope.user
        else { return DateFormatPrefs.context }
        return resolveFormatContext(accountFormatPreferences(me), deviceDisplayRuntime())
    }

    /// Build a session from the encrypted vault ALONE — no network, no waiting (nil when nothing
    /// has ever been synced on this install).
    ///
    /// This is what lets the app open at a pharmacy counter or in a basement clinic. ``loadSession``
    /// is network-FIRST and each of its calls falls back to the vault only after that call has
    /// failed, so on a network that accepts connections and never answers it costs several request
    /// timeouts in a row — which is the "unlock hangs" bug. Callers race ``loadSession`` against
    /// ``OfflinePolicy/sessionDeadline`` and come here when it expires.
    ///
    /// Deliberately no `usage` fetch: seat capabilities only declutter the UI, and a nil usage
    /// already means "not solo", so nothing is hidden by its absence (UI/Capabilities.swift).
    func loadSessionOffline() async -> Session? {
        let login = tokens.loginGeneration()
        if !(tokens.biometricEnabled() || tokens.pinLockEnabled()) {
            VaultCustody.restoreHardwareBackgroundWrap()
        }
        let flagsRequest = beginFlagRequest()
        let preferenceGeneration = tokens.displayGeneration()
        let preferenceRevision = tokens.reserveFormatRevision(preferenceGeneration)
        guard let v = vault, let scope = v.activeScope() else { return nil }
        let stamp = v.scopeStamp()
        guard let stored = v.read(scope.user, scope.family, VaultDatasets.ME),
              let me = try? offlineDecoder.decode(Me.self, from: Data(stored.json.utf8)),
              let unit = me.units.first(where: { $0.id == scope.family })
        else { return nil }
        let own = savedSelf(v, scope.user, scope.family)
        let flags: [String: Bool]?
        // A present but corrupt v2 snapshot cannot recover availability from legacy defaults.
        if v.hasActiveSnapshot(VaultDatasets.FEATURE_FLAGS) {
            flags = readVault(v, scope.user, scope.family, VaultDatasets.FEATURE_FLAGS)
        } else {
            let legacy: [String: Bool]? = readVault(v, scope.user, scope.family, "feature_flags")
            flags = legacy.map(legacyOfflineFeatureFlags)
        }
        guard me.id == scope.user, v.scopeStamp() == stamp, flagRequestCurrent(flagsRequest) else { return nil }
        restoreUnsentWork(v, scope.user, login)
        let accepted = await MainActor.run { tokens.withDisplayGeneration(preferenceGeneration, revision: preferenceRevision) { applySessionPrefs(me) } }
        guard accepted, tokens.displayGeneration() == preferenceGeneration, flagRequestCurrent(flagsRequest) else { return nil }
        // The banner: "not connected — showing saved data from <t>".
        let syncedAt = stored.syncedAt
        await MainActor.run { OfflineState.shared.markOffline(syncedAt) }
        return Session(
            me: me,
            activeFamilyId: unit.id,
            selfMemberId: own,
            featureFlags: flags ?? [:],
            role: unit.role ?? "member",
            usage: nil,
            featureFlagsLive: false,
            flagResolution: flags == nil ? .error : .resolved, sessionEpoch: tokens.formEpoch(),
            selfUnknown: own == nil
        )
    }

    /// The login's own person in the saved copy, unless the server has refused them since. Nil
    /// doesn't mean that the login has none: the copy may be from before it got its person.
    private func savedSelf(_ v: OfflineVault, _ userId: String, _ familyId: String) -> String? {
        guard let saved: [MemberDto] = readVault(v, userId, familyId, VaultDatasets.MEMBERS) else { return nil }
        // Read-safe: when the list of refusals doesn't open, nobody saved may be shown.
        guard let refused = try? v.refusedPeople.of(userId, familyId) else { return nil }
        return saved.first(where: { $0.is_self && refused[$0.id] == nil })?.id
    }

    private func readVault<T: Decodable>(
        _ v: OfflineVault, _ userId: String, _ familyId: String, _ dataset: String
    ) -> T? {
        guard let stored = v.read(userId, familyId, dataset) else { return nil }
        return try? offlineDecoder.decode(T.self, from: Data(stored.json.utf8))
    }

    /// What a session restore should do next — the ONE distinction that decides whether a user
    /// keeps their account and their offline snapshot (see ``OfflinePolicy/isApiRejection(_:)``).
    enum RefreshOutcome: Equatable {
        /// A fresh access token is in hand; the authed endpoints work.
        case ok
        /// We couldn't reach DossierMD. The session is untouched — open offline and retry later.
        case offline
        /// DossierMD refused the refresh token only because it had expired (`refresh_expired`):
        /// sign out, but hold the offline data for the same user's next sign-in
        /// (``endExpiredSession()``).
        case expired
        /// DossierMD itself rejected the refresh token (a JSON 401/403) — sign out for real.
        case rejected
        case signInRequired
    }

    /// After a biometric unlock we hold only the refresh token (in memory); mint a fresh
    /// access token so the authed endpoints work.
    /// `reusePublished: false` renews it even when a newer one is already in hand.
    func refreshAccess(
        deadline: TimeInterval = OfflinePolicy.sessionDeadline, reusePublished: Bool = true
    ) async -> RefreshOutcome {
        let owner: TokenStore.RefreshOwner
        switch tokens.credentialState() {
        case let .present(current), let .refreshOnly(current): owner = current
        default: return .offline
        }
        if tokens.requiresRefreshSignIn() { return .signInRequired }
        do {
            guard let result = try await OfflinePolicy.withDeadline(deadline, {
                [rawApi] in try await rawApi.refreshSession(owner, reusePublishedAccess: reusePublished)
            }, scheduler: tokens.deadlineScheduler) else { return .offline }
            try Task.checkCancellation()
            switch result {
            case .refreshed: return try tokens.accessForOwnerChecked(owner) == nil ? .offline : .ok
            case .unreachable, .deferred, .rejected: return .offline
            case .signInRequired:
                return tokens.refreshOwner()?.generation == owner.generation && tokens.requiresRefreshSignIn() ? .signInRequired : .offline
            case .refused(let refusal):
                guard tokens.isRejection(for: owner) else { return .offline }
                return refusal == .expired ? .expired : .rejected
            }
        } catch { return .offline }
    }

    func credentialLoadState() -> CredentialLoadState { tokens.credentialState() }

    // TWIN: Android prepareQueuedSend. No health request before a pending auth commit.
    func prepareQueuedSend() async -> Bool {
        switch credentialLoadState() {
        case .present:
            guard !tokens.requiresRefreshSignIn() else { return false }
            if !tokens.hasPendingRefresh() { return true }
        case .refreshOnly: if tokens.requiresRefreshSignIn() { return false }
        default: return false
        }
        return await refreshAccess() == .ok
    }

    func beginReauthentication(leaveUnkept: Bool = false) async throws -> Bool {
        guard let owner = tokens.refreshOwner(), let reservation = try tokens.reserveReauthentication(owner) else { return false }
        defer { tokens.releaseEnding(reservation) }
        let publication = withSweepState { vaultPublication }
        func retain() throws -> Bool {
            guard let vault else { return true }
            var retained = false
            let stamp = vault.scopeStamp()
            _ = try vault.withReservedScope(stamp, active: { reservation.active }) {
                retained = try vault.retainForReauthentication(expected: stamp, leaveUnkept: leaveUnkept)
            }
            return retained
        }
        guard try retain(), reservation.active else { return false }
        guard endReservedVaultSession(reservation, stamp: nil, publication: publication, {}) else { return false }
        // A background write that was already on its way can have made the scope active again. Its guard
        // is retired now, so holding once more is final. TWIN: Android beginReauthentication.
        if vault?.activeScope() != nil { guard try retain() else { return false } }
        return tokens.finishEnding(reservation)
    }

    var onReservedPublicationDetached: () -> Void = {}

    private func endReservedVaultSession(_ reservation: TokenStore.EndingReservation, stamp: OfflineVault.ScopeStamp?,
                                        publication: VaultRefreshGuard, _ dispose: () -> Void) -> Bool {
        var oldMe: VaultRefreshGuard?
        var oldSweep: Task<Void, Never>?
        var detached = false
        let owned = tokens.withEndingReservation(reservation) {
            withSweepState {
                if vaultPublication === publication {
                    oldMe = mePublication; oldSweep = vaultSweep
                    vaultSweepSerial &+= 1
                    vaultSweep = nil
                    vaultPublication = VaultRefreshGuard(); mePublication = VaultRefreshGuard()
                    lastVaultRefreshMs = 0; claimedHold = nil
                    detached = true
                }
            }
        }
        guard owned, detached else { return false }
        onReservedPublicationDetached()
        // Disk publications may finish here; the next login already owns fresh guards.
        oldSweep?.cancel()
        publication.cancel(); oldMe?.cancel()
        if let vault, let stamp { return vault.withReservedScope(stamp, active: { reservation.active }, dispose) }
        guard reservation.active else { return false }
        dispose()
        return true
    }

    /// The committing strict-mode change. Tokens in its answer go through the same fence as a password
    /// change's pair, so an app lock stays on. A new Secret Key goes through ``activateSecretKey``.
    /// Twin: Android `DossierMDRepository.setStrictTno`.
    @discardableResult
    func setStrictTno(_ body: StrictTnoIn, deadline: TimeInterval = OfflinePolicy.formWriteDeadline) async throws -> StrictTnoOut {
        try await runCredentialChange { [self] in
            let before = tokens.refreshOwner()
            if let before { tokens.beginCredentialChange(before) }
            var published = false
            defer { if let before { tokens.endCredentialChange(before, published: published) } }
            guard let out = try await OfflinePolicy.withDeadline(deadline, { [api] in try await api.setStrictTno(body) }) else {
                throw URLError(.timedOut)
            }
            if let before, let pair = out.tokens { published = try await tokens.publishCredentialPair(before: before, pair: pair) }
            return out
        }
    }

    /// The password change of a login whose password is never sent: an OPAQUE exchange
    /// on this device proves `current`, the record is rebuilt for `next` and the SAME keys are
    /// wrapped again (`OpaqueAccount.changePasswordFinish`); neither password leaves the device.
    /// `secondFactor` gives the enrolled factor right before the finish, which answers with this
    /// device's replacement pair (published through the fence, see `sendPasswordChange`). A
    /// `stale_credential_version` refusal runs the exchange once more. Afterwards the vault is
    /// opened again with the new wraps; a failure there leaves the unlock prompt, never an error.
    /// TWIN: Android DossierMDRepository.changeOpaquePassword ↔ web lib/opaqueAccount.ts `changeOpaquePassword`.
    func changeOpaquePassword(
        email: String, current: String, next: String, deadline: TimeInterval = OfflinePolicy.formWriteDeadline,
        admission: @escaping @MainActor @Sendable () -> SigninAttemptProof? = { nil },
        secondFactor: @escaping @Sendable () async throws -> SecondFactor
    ) async throws {
        try await runCredentialChange { [self] in
            // An earlier change with no known outcome first: a second one would replace its ID.
            guard await settlePendingChange() else { throw URLError(.notConnectedToInternet) }
            do {
                try await changeOpaquePasswordNow(email: email, current: current, next: next, deadline: deadline, admission: admission, secondFactor: secondFactor)
            } catch let error as ApiError {
                guard case .http(409, _, _, _, _) = error, errorDetailCode(error) == "stale_credential_version" else { throw error }
                try await changeOpaquePasswordNow(email: email, current: current, next: next, deadline: deadline, admission: admission, secondFactor: secondFactor)
            }
        }
    }

    private typealias PreparedPasswordChange = (VaultKeysOut, OpaqueChangePasswordFinishIn, OpaqueAccount.Credential)

    #if DEBUG
    /// Test seam: a change already built, for the tests of how it is sent. Compiled out of release builds.
    var preparedPasswordChangeForTest: (VaultKeysOut, OpaqueChangePasswordFinishIn, OpaqueAccount.Credential)?
    #endif

    private func changeOpaquePasswordNow(
        email: String, current: String, next: String, deadline: TimeInterval,
        admission: @escaping @MainActor @Sendable () -> SigninAttemptProof?,
        secondFactor: () async throws -> SecondFactor
    ) async throws {
        // Asked for first: a cancelled passkey prompt spends no attempt and no mailed code.
        let factor = try await secondFactor()
        let (vaultKeys, built, credential) = try await beforeChange(OpaqueAccount.passwordChangeNotPrepared) { [self, api] () async throws -> PreparedPasswordChange in
            #if DEBUG
            if let prepared = preparedPasswordChangeForTest { return prepared }
            #endif
            let vaultKeys = try await api.vaultKeys()
            if vaultKeys.has_secret_key { throw OpaqueAccount.Refusal(message: OpaqueAccount.secretKeyUnavailable) }
            let admitted = await admission()
            let (built, credential) = try await OpaqueAccount.changePasswordFinish(
                email: email, currentPassword: current, newPassword: next, secretKey: nil, vaultKeys: vaultKeys
            ) { ke1, blinded in
                try await api.opaqueChangePasswordStart(OpaqueChangePasswordStartIn(
                    ke1: ke1, blinded_element: blinded,
                    preauth_nonce: admitted?.preauth_nonce, attempt_grant: admitted?.attempt_grant))
            }
            return (vaultKeys, built, credential)
        }
        var finish = built
        finish.totp_code = factor.totpCode
        finish.passkey_handle = factor.passkey?.handle
        finish.passkey_assertion = factor.passkey?.assertion
        let body = finish
        try await sendPasswordChange(deadline: deadline) { [api] id in
            var sent = body
            sent.change_id = id
            return try await api.opaqueChangePasswordFinish(sent)
        }
        var rewrapped = vaultKeys
        rewrapped.wrapped_user_keys = finish.wrapped_user_keys
        rewrapped.wrapped_vk_journal = finish.wrapped_vk_journal
        if (try? VaultCustody.unlockFromVaultKeys(
            rewrapped, muk: credential.muk, appLockEnabled: tokens.biometricEnabled() || tokens.pinLockEnabled(),
            baseURL: rawApi.resolvedBaseURL
        )) != nil {
            onVaultUnlocked()
        }
    }

    /// Send an email change for a login whose password is never sent: the proof and the rebuilt
    /// record (`OpaqueAccount.emailChange`) where the password was, and the address in its stored
    /// form, which the record is built for.
    /// TWIN: Android DossierMDRepository.opaqueEmailChange ↔ web lib/opaqueAccount.ts `opaqueEmailChangeFields`.
    func opaqueEmailChange(email: String, _ body: ChangeEmailRequest) async throws -> ChangeEmailStartOut? {
        let newEmail = OpaqueAccount.storedEmail(body.new_email)
        let (proof, rebind) = try await beforeChange(OpaqueAccount.emailChangeNotPrepared) { [api] () async throws -> (OpaqueAccount.Proof, OpaqueRebindRequest) in
            let vaultKeys = try await api.vaultKeys()
            if vaultKeys.has_secret_key { throw OpaqueAccount.Refusal(message: OpaqueAccount.secretKeyUnavailable) }
            return try await OpaqueAccount.emailChange(
                email: email, newEmail: newEmail, password: body.current_password, secretKey: nil, vaultKeys: vaultKeys
            ) { ke1, blinded in
                try await api.opaqueReauthStart(OpaqueProofStartIn(
                    ke1: ke1, blinded_element: blinded, preauth_nonce: body.preauth_nonce, attempt_grant: body.attempt_grant))
            }
        }
        var sent = body
        sent.new_email = newEmail
        sent.current_password = ""
        sent.opaque_ceremony_id = proof.ceremonyId
        sent.opaque_ke3 = proof.ke3
        sent.opaque_rebind = rebind
        // Spent on the start of the proof.
        sent.preauth_nonce = nil
        sent.attempt_grant = nil
        return try await api.changeEmail(sent)
    }

    /// The steps of a password or email change before anything is changed. A wrong current
    /// password keeps the server-shaped 400 (`OpaqueAccount.wrongPasswordError`) and a wait keeps
    /// its retry; anything else is `notPrepared`, never "we couldn't confirm the change".
    /// TWIN: Android DossierMDRepository.beforeChange ↔ web lib/opaqueAccount.ts.
    private func beforeChange<T>(_ notPrepared: String, _ steps: () async throws -> T) async throws -> T {
        do {
            return try await steps()
        } catch is CancellationError {
            throw CancellationError()
        } catch let refusal as OpaqueAccount.Refusal {
            throw refusal
        } catch let api as ApiError where api.status == 400 && errorDetailCode(api) == OpaqueAccount.wrongCurrentPassword {
            throw api
        } catch let api as ApiError where api.status == 429 || api.status == 503 {
            throw api
        } catch {
            throw OpaqueAccount.Refusal(message: notPrepared)
        }
    }

    // ONE serial chain for every change that replaces this login's session: password and factor
    // changes share it, so two can never hold the credential-change fence at once.
    // TWIN: Android DossierMDRepository.credentialChangeLock.
    private let changePasswordLock = NSLock()
    private var changePasswordTail: Task<Void, Never>?

    /// Runs one change behind the one before it. Cancelling the caller before its change starts
    /// abandons it: the change is then never sent. The await itself still returns only when the
    /// queued change gets its turn; the caller is released earlier by its bounded form write
    /// (``OfflinePolicy/withDeadline(_:_:)`` answers at the deadline and cancels this call, which
    /// is what says "unconfirmed"). Once sent, nothing cancels a change: the pair is the only live
    /// credential. Twin: Android `credentialChangeLock.withLock`, whose wait is cancellable.
    func runCredentialChange<T: Sendable>(_ operation: @escaping @Sendable () async throws -> T) async throws -> T {
        let ticket = CredentialChangeTicket()
        let change = enqueueCredentialChange(ticket, operation)
        return try await withTaskCancellationHandler {
            try await change.value
        } onCancel: {
            ticket.abandon()
        }
    }

    /// Chains the change behind the one before it. Synchronous so the lock is never held across an
    /// `await` (`NSLock` is unavailable from async contexts).
    private func enqueueCredentialChange<T: Sendable>(
        _ ticket: CredentialChangeTicket,
        _ operation: @escaping @Sendable () async throws -> T
    ) -> Task<T, Error> {
        changePasswordLock.lock()
        defer { changePasswordLock.unlock() }
        let previous = changePasswordTail
        let change = Task { () async throws -> T in
            _ = await previous?.result
            guard ticket.start() else { throw CancellationError() }
            return try await operation()
        }
        changePasswordTail = Task { _ = await change.result }
        return change
    }

    /// Two-factor setup: a reauthenticated form call (current password), not a session boundary.
    func twofaSetup(_ body: TwoFASetupRequest) async throws -> TwoFASetupResponse {
        try await api.twofaSetup(body)
    }

    /// Initial enable, or the explicit "Get new recovery codes" reissue.
    /// The server retires every session and answers the caller's replacement as `.session`; it
    /// publishes here through the credential-change fence BEFORE the codes and generation return to
    /// the one screen that asked. Never retried: nil means two-factor is on but the codes are lost
    /// with the answer, and new ones need an explicit reissue. TWIN: Android
    /// DossierMDRepository.twofaEnable ↔ web api.twofaEnable.
    func twofaEnable(_ body: TwoFAEnableRequest, deadline: TimeInterval = OfflinePolicy.formWriteDeadline) async throws -> TwoFAEnableResponse? {
        try await replaceSession(deadline: deadline) { [api] id in
            var sent = body
            sent.change_id = id
            let out = try await api.twofaEnable(sent)
            return ChangeAnswer(result: out, pair: out.session)
        }
    }

    /// Turn two-factor off. The replacement session it answers publishes through the fence.
    func twofaDisable(_ body: TwoFACodeRequest, deadline: TimeInterval = OfflinePolicy.formWriteDeadline) async throws {
        _ = try await replaceSession(deadline: deadline) { [api] id in
            var sent = body
            sent.change_id = id
            return ChangeAnswer(result: true, pair: try await api.twofaDisable(sent).session)
        }
    }

    /// Bind the account to a new Secret Key. A normal return means the server now needs the key,
    /// also when its answer was lost. TWIN: Android `activateSecretKey` ↔ web api.activateSecretKey.
    func activateSecretKey(_ body: StrictTnoIn, deadline: TimeInterval = OfflinePolicy.formWriteDeadline) async throws {
        _ = try await replaceSession(deadline: deadline) { [api] id in
            var sent = body
            sent.change_id = id
            return ChangeAnswer(result: true, pair: try await api.setStrictTno(sent).tokens)
        }
    }

    /// Start-or-abandon latch for one queued credential change: whichever comes first wins.
    final class CredentialChangeTicket: @unchecked Sendable {
        private let lock = NSLock()
        private var abandoned = false
        private var started = false

        /// True when the change may be sent; false when its caller already stopped waiting.
        func start() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            if abandoned { return false }
            started = true
            return true
        }

        /// The caller stopped waiting. Has no effect on a change that was already sent.
        func abandon() {
            lock.lock()
            defer { lock.unlock() }
            if !started { abandoned = true }
        }
    }

    private struct ChangeAnswer<T: Sendable>: Sendable {
        let result: T
        let pair: TokenPair?
    }

    /// One session-replacing change that is not a password change, through ``sendChange``.
    /// TWIN: Android replaceSession.
    private func replaceSession<T: Sendable>(
        deadline: TimeInterval, _ send: @escaping @Sendable (_ changeId: String) async throws -> ChangeAnswer<T>
    ) async throws -> T? {
        try await runCredentialChange { [self] in
            // An earlier change with no known outcome first: a second one would replace its ID.
            guard await settlePendingChange() else { throw URLError(.notConnectedToInternet) }
            return try await sendChange(deadline: deadline, notSaved: CHANGE_NOT_SAVED, send)
        }
    }

    /// Change the password and keep this session on the pair the change minted.
    ///
    /// The change bumps `token_version`, so from the moment it commits any request still in flight
    /// under the old access token gets a JSON 401 and its refresh is refused `revoked`. The fence
    /// ([TokenStore.beginCredentialChange]) holds that refusal back until the pair is published, so
    /// it cannot sign the user out and wipe the vault and the unsent queue first; the request fails
    /// as unreachable instead. A change that published nothing (refused, lost, timed out) applies
    /// the held refusal on the way out. Bounded as a form write: a stalled answer throws
    /// `URLError(.timedOut)`, an unknown outcome. `deadline` is a test seam. The change runs in its
    /// own task: a dismissed sheet must not cancel it half-way.
    ///
    /// One change at a time: the fence holds one slot per login, and the dialog can be dismissed and
    /// reopened while a change is still on the wire. A second change reset the first's fence and,
    /// failing, applied a refusal the first's pair was about to make stale, wiping the session and its
    /// unsent work. Each change now waits for the one before it to end (bounded by its deadline).
    /// Twin: Android `DossierMDRepository.sendPasswordChange` / `changePasswordLock`.
    private func sendPasswordChange(
        deadline: TimeInterval, _ send: @escaping @Sendable (_ changeId: String) async throws -> TokenPair
    ) async throws {
        _ = try await sendChange(deadline: deadline, notSaved: passwordNotChangedMessage) { id in
            ChangeAnswer(result: true, pair: try await send(id))
        }
    }

    /// The one send of a change that replaces this device's session. Its ID is sealed on this device
    /// first (`TokenStore.beginChange`), so an unknown outcome is not the end: the next refresh
    /// asks the server, which answers with the session the change issued (nil here: saved, but its
    /// answer is gone) or rules the change out (`ChangeNotSaved` with `notSaved`). Still
    /// unreachable: the original failure, with the session, the vault and the unsent queue kept, and
    /// every later refresh asks again. The caller has settled an earlier change.
    /// TWIN: web `recoverableChange` (shared browserSession.ts) ↔ Android DossierMDRepository.sendChange.
    private func sendChange<T: Sendable>(
        deadline: TimeInterval, notSaved: String, _ send: @escaping @Sendable (_ changeId: String) async throws -> ChangeAnswer<T>
    ) async throws -> T? {
        guard let before = tokens.refreshOwner() else { throw URLError(.userAuthenticationRequired) }
        let failure: Error
        switch try await changeOutcome(before, deadline: deadline, send) {
        case .success(let result): return result
        case .failure(let error): failure = error
        }
        guard await settlePendingChange() else { throw failure }
        guard let now = tokens.refreshOwner(), now.generation == before.generation, before.sessionId != nil else { throw failure }
        if now.sessionId == before.sessionId {
            if authRetry(failure) != nil { throw failure }
            throw ChangeNotSaved(message: notSaved)
        }
        return nil
    }

    /// Sends the change under the fence. A failure here means the outcome is unknown; it throws
    /// when nothing was sent or DossierMD refused the change. An answer without a pair is
    /// never accepted: the change replaced this device's session.
    private func changeOutcome<T: Sendable>(
        _ before: TokenStore.RefreshOwner, deadline: TimeInterval, _ send: @escaping @Sendable (String) async throws -> ChangeAnswer<T>
    ) async throws -> Result<T, Error> {
        tokens.beginCredentialChange(before)
        var published = false
        defer { tokens.endCredentialChange(before, published: published) }
        guard let id = try await tokens.beginChange(before) else { throw URLError(.userAuthenticationRequired) }
        do {
            guard let answer = try await OfflinePolicy.withDeadline(deadline, { try await send(id) }) else { throw URLError(.timedOut) }
            guard let pair = answer.pair, !pair.access_token.isEmpty, !pair.refresh_token.isEmpty else { throw URLError(.cannotParseResponse) }
            published = try await tokens.publishCredentialPair(before: before, pair: pair)
            // The login ended meanwhile, so this answer is not its to show.
            guard published else { throw URLError(.cannotParseResponse) }
            return .success(answer.result)
        } catch {
            // DossierMD's own refusal, except a 401: the session a committed change replaced
            // answers 401 too.
            if let api = error as? ApiError, (400..<500).contains(api.status), api.status != 401,
               OfflinePolicy.isApiRejection(error, statusCodes: [api.status]) {
                try await tokens.dropChange(before, id)
                throw error
            }
            // Unsettled, a 401 must not read as a refusal of what the person typed.
            return .failure((error as? ApiError)?.status == 401 ? URLError(.userAuthenticationRequired) : error)
        }
    }

    /// Ask the server about a change with no known outcome. False when it stays unknown.
    private func settlePendingChange() async -> Bool {
        // The first round may only join a refresh that was already on the wire without the ID.
        for _ in 0..<2 {
            if tokens.pendingChange() == nil { return true }
            guard let owner = tokens.refreshOwner(), (try? await api.refreshOwned(owner)) != nil else { return false }
        }
        return tokens.pendingChange() == nil
    }

    /// The server half of signing out. A change with no known outcome is settled first:
    /// the session it issued is the one to revoke. Twin: Android `logout`.
    func revokeSession() async throws {
        _ = await settlePendingChange()
        try await api.logout()
    }

    func logout() {
        clearLocalSession()
    }

    /// Clear every device-local trace of a session after the server has already rejected it —
    /// except offline data held for a signed-out user (``discardSessionData()``): a cold start after
    /// an expiry and a cancelled sign-in both come through here, and neither is that user's to wipe.
    /// Twin: Android `clearLocalSession`.
    func clearLocalSession() {
        tokens.clear()
        discardSessionData()
    }

    /// The unlock and the recovery loop found the session `refresh_expired`: hold the offline data
    /// first and clear the tokens second, so a crash between the two leaves the data claimable.
    /// `tokens.clear()` still clears the LocalPHI drafts and disarms the app lock.
    ///Twin: Android `endExpiredSession`.
    /// Nothing can claim the hold in between: the vault takes no writes until the tokens are gone.
    func endExpiredSession() {
        tokens.notifySessionEnding() // Clear UI secrets before holding any repository data.
        endVaultSession(thenEnd: { tokens.clear() }) { vault?.hold() }
    }

    /// The sign-in screen's Cancel abandoned a round after its POST saved a session: clear what it
    /// saved. Data the round had already claimed back from a hold (``reconcileHeldVault(_:)`` runs as
    /// soon as /me answers, with three reads still ahead) is held again, not wiped with the round's
    /// tokens — that round opened no session, so the data is still its user's to claim at their next
    /// sign-in. Everything else goes as ``clearLocalSession()`` does. Does nothing once `login`, the
    /// one the round saved, is no longer current: what is there then is not the round's.
    /// Twin: Android `abandonSignIn`.
    func abandonSignIn(_ login: Int? = nil) {
        let login = login ?? tokens.loginGeneration()
        if tokens.loginGeneration() != login { return }
        if keepsEntriesWhenAbandoned() {
            endExpiredSession()
        } else if tokens.clearLogin(login) {
            // A /me answer can claim the hold between the check above and the clear, never after it.
            if keepsEntriesWhenAbandoned() { retainOfflineVault() } else { discardSessionData() }
        }
    }

    /// Whether ``abandonSignIn(_:)`` would hold the offline copy and the unsent entries again: this
    /// sign-in claimed them from a hold. Twin: Android `keepsEntriesWhenAbandoned`.
    func keepsEntriesWhenAbandoned() -> Bool {
        guard let claimed = withSweepState({ claimedHold }) else { return false }
        return vault?.activeScope()?.user == claimed
    }

    /// The app opened: the person has their entries back, and a later sign-out deletes like any other.
    /// Twin: Android `endClaim`.
    func endClaim() { withSweepState { claimedHold = nil } }

    // --- Offline vault ------------------------------------------------

    // The whole-vault sweep's lifecycle, all guarded by
    // [vaultRefreshLock]: when a sweep last COMPLETED, the sweep [refreshVaultSoon] has in flight, and
    // the publication guard every refresh started for the current sign-in writes through.
    // [wipeOfflineVault] retires the guard and resets the other two. Twin: Android `vaultSweepLock`.
    private let vaultRefreshLock = NSLock()
    private var lastVaultRefreshMs: Int64 = 0
    private var vaultSweep: Task<Void, Never>?
    private var vaultTopUps: [String: Task<Void, Never>] = [:]
    private var vaultSweepSerial = 0
    private var vaultPublication = VaultRefreshGuard()
    private var mePublication = VaultRefreshGuard()
    // The user whose held data ``reconcileHeldVault(_:)`` claimed, until the vault next ends a session
    // (``endVaultSession(_:)``): what ``abandonSignIn()`` holds again. The same lock guards it.
    // Twin: Android `claimedHold`.
    private var claimedHold: String?

    /// Every read or write of the sweep bookkeeping above. A plain function, so the async callers
    /// never hold the lock across a suspension point.
    private func withSweepState<T>(_ body: () -> T) -> T {
        vaultRefreshLock.lock()
        defer { vaultRefreshLock.unlock() }
        return body()
    }

    private static func nowMs() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }

    /// Background, throttled snapshot refresh — fire-and-forget; failures leave old files.
    /// Deliberately NOT gated by the Data & background settings: the offline vault's refresh
    /// triggers are binding, and the mostly-on-cellular user is exactly the one who needs the
    /// offline vault fresh.
    ///
    /// One sweep at a time: the throttle is stamped when a sweep COMPLETES, so while one is running
    /// a second request (sign-in's loadSession and the foreground hook land together) is dropped
    /// here rather than starting a second whole-vault fetch.
    func refreshVaultSoon(_ session: Session) {
        guard session.featureFlagsLive, session.flagResolution == .resolved else { return }
        guard let v = vault else { return }
        let uid = session.me.id
        let fid = session.activeFamilyId
        withSweepState {
            let publication = vaultPublication
            // Arm the offline scope on EVERY call, ahead of the throttle: it is one small local write
            // with no network cost, and it is what makes [offlineQueue] exist. Behind the throttle, a
            // sign-out and sign-in inside five minutes left no scope and so no queue — quickLog then
            // refused every offline save. Off the caller's thread (the shell calls this on the main
            // actor, and it is disk I/O under the vault's lock) and through the guard, so a sign-out
            // that gets there first wins.
            Task.detached {
                publication.publish {
                    if v.activeScope()?.user != uid || v.activeScope()?.family != fid { v.setActiveScope(uid, fid) }
                }
            }
            if vaultSweep != nil { return }
            if Self.nowMs() - lastVaultRefreshMs < Self.VAULT_REFRESH_MIN_INTERVAL_MS { return }
            vaultSweepSerial += 1
            let serial = vaultSweepSerial
            // The sign-in's guard as `publication` too (not nil, as before): a sign-out retires it and
            // cancels this task, so the sweep neither re-arms the scope nor writes for an account
            // that has signed out — or behind the duress decoy, which must hold no snapshot at all —
            // rather than leaning on the vault's own scope check alone. Android passes the same guard.
            vaultSweep = Task.detached { [weak self] in
                guard let self else { return }
                await self.refreshVaultNow(session, publication: publication)
                self.withSweepState { if self.vaultSweepSerial == serial { self.vaultSweep = nil } }
            }
        }
    }

    /// Unthrottled refresh (the recovery loop, and the replay worker after a successful drain).
    ///
    /// Every write goes through the current sign-in's guard as well as the caller's own. A wipe
    /// retires that guard, and retiring it waits out a write already sealing, so a snapshot cannot
    /// come back for a signed-out account. The recovery loop's guard cannot do this on its own: the
    /// rejection cleanup wipes before recovery is cancelled.
    ///
    /// Stamps the throttle only on COMPLETION, only when something was refreshed, and only for a
    /// sign-in the vault still belongs to. Stamped up front, a sweep cancelled two datasets in (the
    /// recovery loop's, stopped by background, lock or a flip back offline) still counted as
    /// "refreshed just now" and suppressed the throttled sweep that would have finished; a sweep in
    /// which every dataset failed did the same; and a sweep outlived by a wipe would carry its stamp
    /// over to the next account to sign in. Twin: Android `refreshVaultNow`.
    func refreshVaultNow(_ session: Session, publication: VaultRefreshGuard? = nil, queueOwner: OfflineQueue? = nil) async {
        // A direct refresh must not promote historical display flags into live policy. Twin: Android.
        guard session.featureFlagsLive, session.flagResolution == .resolved else { return }
        guard let v = vault else { return }
        let (epoch, meGuard) = withSweepState { (vaultPublication, mePublication) }
        let written = await VaultSync.refresh(
            api: rawApi, vault: v, session: session, publication: publication, queueOwner: queueOwner, epoch: epoch, mePublication: meGuard
        )
        // VaultSync returns early, rather than throwing, when its task is cancelled — so a cancelled
        // sweep reaches this line and must be told apart here. The guards are asked before the sweep
        // state is locked: a claim holds a guard when it takes that lock.
        let completed = !Task.isCancelled && epoch.active && publication?.active != false
        withSweepState {
            // A detached old guard can still be finishing; only the current epoch owns the throttle.
            if completed && vaultPublication === epoch && written > 0 {
                lastVaultRefreshMs = Self.nowMs()
            }
        }
    }

    /// See `VaultSync.showPrivateOmitted`; the shell asks once it knows whose copies it may show.
    func showPrivateOmitted(_ session: Session) async {
        guard let v = vault else { return }
        let (uid, fid) = (session.me.id, session.activeFamilyId)
        await Task.detached { VaultSync.showPrivateOmitted(v, uid, fid) }.value
    }

    /// Reads one dataset again after a write that is not a capture changed it (a capture's own
    /// confirmation already asks for a sweep): the food diary, the care team, records and medications. A
    /// later change of the same dataset replaces a read still under way: that one may lack it, and
    /// records can be many pages. A top-up that
    /// fails leaves the version before the write as the offline copy, so it is tried again a few times;
    /// a wipe or a newer sign-in ends it. TWIN: Android `refreshVaultDataset`.
    func refreshVaultDataset(_ dataset: String) {
        guard [VaultDatasets.FOOD_ENTRIES, VaultDatasets.CARE_PROVIDERS, VaultDatasets.RECORDS, VaultDatasets.SUPPLEMENTS].contains(dataset), let v = vault, let scope = v.activeScope() else { return }
        let epoch = withSweepState { vaultPublication }
        // Started and kept under one lock, so that the read kept is the one that started last.
        withSweepState {
            vaultTopUps[dataset]?.cancel()
            vaultTopUps[dataset] = Task.detached { [rawApi] in
                for wait in [0] + Self.VAULT_TOP_UP_RETRY_SECONDS {
                    try? await Task.sleep(nanoseconds: wait * 1_000_000_000)
                    guard epoch.active, !Task.isCancelled else { return }
                    if await VaultSync.refreshDataset(api: rawApi, vault: v, uid: scope.user, fid: scope.family, dataset: dataset, epoch: epoch) { return }
                }
            }
        }
    }

    /// The active user's durable offline write queue, or nil when the vault isn't wired
    /// (tests) or no session has ever been recorded on this install.
    func offlineQueue() -> OfflineQueue? {
        guard let v = vault, let userId = v.activeScope()?.user else { return nil }
        return v.queue(userId)
    }

    func offlineScope() -> (user: String, family: String)? { vault?.activeScope() }

    func logWorkout(_ familyId: String, _ bodyJson: String, _ idempotencyKey: String) async throws -> QuickLogOutcome {
        let owner = offlineScope()
        guard tokens.refreshOwner() != nil else { throw CancellationError() }
        let authOwner = tokens.formEpoch()
        if let supplied = CaptureIdentity.ownerGeneration, supplied != authOwner { throw CancellationError() }
        let publication = withSweepState { vaultPublication }
        let queue = offlineQueue()
        guard owner == nil || owner?.family == familyId else { throw CancellationError() }
        guard captureUserMatches(owner?.user),
              CaptureIdentity.familyId == nil || CaptureIdentity.familyId == familyId,
              CaptureIdentity.endpoint == nil || CaptureIdentity.endpoint == "workout-sessions",
              !idempotencyKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              CaptureIdentity.idempotencyKey == nil || CaptureIdentity.idempotencyKey == idempotencyKey else { throw CancellationError() }
        let entry = OfflineQueue.PendingWrite(idempotencyKey: idempotencyKey, kind: "workout", familyId: familyId,
            pathSuffix: "workout-sessions", bodyJson: CaptureIdentity.frozenBodyJson ?? bodyJson, capturedAtEpochMs: CaptureIdentity.capturedAtEpochMs ?? queue?.retryClock.wallMs() ?? RetryClock.system.wallMs())
        let online = await MainActor.run { !OfflineState.shared.offline }
        // The send is bounded, and a send that could not reach DossierMD marks the app known-offline,
        // inside `captureWorkout` (Android's placement) — it sees the deadline and the
        // content type this closure cannot. The whole answer goes back, content type included.
        func current() -> Bool {
            self.offlineScope()?.user == owner?.user && self.offlineScope()?.family == owner?.family &&
                self.offlineQueue() === queue && self.tokens.formEpoch() == authOwner && publication.active
        }
        let outcome = try await captureWorkout(queue, entry, online, current, capture: { [self] in
            if let queue {
                guard let user = owner?.user else { throw CancellationError() }
                // A device-storage failure is nothing sent: typed, so the keyed form says it could not
                // save here and stays editable, never "we couldn't confirm". TWIN: Android logWorkout.
                do { try enqueueCaptured(queue, entry, user, authOwner, publication) }
                catch is CancellationError { throw CancellationError() }
                catch { throw CaptureStorageError() }
            }
        }) { captured in
            let receipt = try await self.rawApi.replayQuickLogReceipt(captured.method, captured.familyId, captured.pathSuffix,
                captured.idempotencyKey, Data(captured.bodyJson.utf8))
            // TWIN: Android logWorkout. The existing lease/deadline only retires a verified ACK.
            if (200..<300).contains(receipt.status), receipt.id == nil { throw URLError(.badServerResponse) }
            return (receipt.status, receipt.contentType)
        }
        guard current() else { throw CancellationError() }
        if case .SAVED_OFFLINE = outcome { OfflineReplay.schedule(); notifySavedOffline(current) }
        return outcome
    }

    /// TWIN: Android DossierMDRepository.kt `withExportCleanupState`.
    private func withExportCleanupState<T>(_ body: () -> T) -> T {
        Self.exportCleanupLock.lock()
        defer { Self.exportCleanupLock.unlock() }
        return body()
    }

    /// Caller holds [exportCleanupLock]. Keep the counter after acknowledging a request, so an
    /// older retry can never match a reused generation. Also replaces the old Boolean marker.
    /// TWIN: Android DossierMDRepository.kt `advanceExportCleanupGeneration`.
    private func advanceExportCleanupGeneration(_ defaults: UserDefaults) -> Int64 {
        let generation = max((defaults.object(forKey: "export_cleanup_generation") as? NSNumber)?.int64Value ?? 0,
                             (defaults.object(forKey: "pending_export_cleanup_generation") as? NSNumber)?.int64Value ?? 0) + 1
        defaults.set(generation, forKey: "export_cleanup_generation")
        defaults.set(generation, forKey: "pending_export_cleanup_generation")
        defaults.removeObject(forKey: "pending_export_cleanup")
        return generation
    }

    /// Device cleanup state survives erasing the vault and clearing session tokens.
    /// TWIN: Android DossierMDRepository.kt `markExportCleanupPending` / `pending_export_cleanup_generation`.
    private func markExportCleanupPending() {
        withExportCleanupState { _ = advanceExportCleanupGeneration(UserDefaults.standard) }
    }

    /// Capture one request; upgrade a previously persisted Boolean without losing its retry.
    /// TWIN: Android DossierMDRepository.kt `pendingExportCleanupGeneration`.
    private func pendingExportCleanupGeneration() -> Int64? {
        withExportCleanupState {
            let defaults = UserDefaults.standard
            let generation = (defaults.object(forKey: "pending_export_cleanup_generation") as? NSNumber)?.int64Value ?? 0
            if generation > 0 { return generation }
            return defaults.bool(forKey: "pending_export_cleanup") ? advanceExportCleanupGeneration(defaults) : nil
        }
    }

    /// A successful older retry cannot acknowledge a newer wipe. Compare AND clear under the
    /// shared state lock. TWIN: Android DossierMDRepository.kt `acknowledgeExportCleanup`.
    private func acknowledgeExportCleanup(_ generation: Int64) {
        withExportCleanupState {
            let defaults = UserDefaults.standard
            guard (defaults.object(forKey: "pending_export_cleanup_generation") as? NSNumber)?.int64Value == generation else { return }
            defaults.removeObject(forKey: "pending_export_cleanup_generation")
        }
    }

    /// Called after EVERY decoded live /me, even with no vault. Exports have no family metadata,
    /// so a pending wipe removes them all. A missing directory is already clean; any list/delete
    /// failure keeps its generation. TWIN: Android DossierMDRepository.kt `retryExportCleanup`.
    private func retryExportCleanup() {
        guard let generation = pendingExportCleanupGeneration() else { return }
        let files = FileManager.default
        let exports = files.temporaryDirectory.appendingPathComponent("exports", isDirectory: true)
        do {
            if files.fileExists(atPath: exports.path) {
                for file in try files.contentsOfDirectory(at: exports, includingPropertiesForKeys: nil) {
                    try files.removeItem(at: file)
                }
            }
            beforeExportCleanupAcknowledged?()
            acknowledgeExportCleanup(generation)
        } catch {
            // Fixed message only: an exception or file path can contain health data.
            #if DEBUG
            NSLog("Export cleanup pending; will retry")
            #endif
        }
    }

    /// Destroy the vault: snapshot + queue files AND the Keychain key. Called on logout
    /// (which account close funnels through) and the duress-PIN decoy — duress must open a
    /// vault-less state.
    ///
    /// Unconditional, held data included: duress, the environment switch and a different user
    /// signing in (``reconcileHeldVault(_:)``) come here directly.
    func wipeOfflineVault() {
        endVaultSession {
            vault?.wipeAll()
            deleteVaultKey()
        }
    }

    /// Membership disposal belongs to the exact generation checked after /me. Retire publication
    /// before taking the vault lock (the normal lock order), then compare again inside it.
    /// A changed scope keeps its snapshot, queue AND key; no export cleanup is scheduled for it.
    /// TWIN: Android DossierMDRepository.kt `wipeOfflineVaultIfScope`.
    @discardableResult
    func wipeOfflineVaultIfScope(_ stamp: OfflineVault.ScopeStamp) -> Bool {
        guard let vault, vault.scopeStamp() == stamp else { return false }
        var wiped = false
        endVaultSession {
            wiped = vault.wipeIfScope(stamp, beforeWipe: { self.markExportCleanupPending() }, afterWipe: {
                deleteVaultKey()
            })
        }
        return wiped
    }

    /// Hold the snapshot + queue for the same user's next sign-in instead of destroying them (
    /// `refresh_expired` only): nothing reads, replays or sweeps them until that user signs back in
    /// (``reconcileHeldVault(_:)``). The Keychain key is kept, or they could never be opened again.
    /// Twin: Android `retainOfflineVault`.
    func retainOfflineVault() {
        endVaultSession { vault?.hold() }
    }

    /// True when offline data is held for a signed-out user's next sign-in — the only time the
    /// sign-in form may say entries are kept (`MainViewModel.sessionExpiredKeepsEntries`). A hold
    /// that could not record its marker wiped instead (`OfflineVault.hold`). Asked after the hold,
    /// never inferred from the refusal. Twin: Android `holdsOfflineDataForSignIn`.
    func holdsOfflineDataForSignIn() -> Bool { vault.map { $0.heldUser() != nil && !$0.unsentWorkLost } ?? false }

    /// The wipe every non-expiry sign-out does — unless data is held for a signed-out user, which is
    /// theirs to claim at their next sign-in and not this caller's to destroy. A hold naming the ACTIVE
    /// user is no hold: that is a claim `OfflineVault.release` re-pointed but whose marker it never
    /// deleted (the process died between the two), and it must not keep that signed-in user's data
    /// past a sign-out or a revocation. Twin: Android `discardSessionData`.
    func discardSessionData() {
        let held = vault.flatMap { v in v.heldUser().flatMap { $0 == v.activeScope()?.user ? nil : $0 } }
        if held == nil { wipeOfflineVault() }
    }

    /// What ``reconcileHeldVault(_:)`` did with data held for a signed-out user. Twin: Android
    /// `DossierMDRepository.HeldVault`.
    enum HeldVault { case none, resumed, discarded }

    /// [userId] just signed in: claim the data held for them, or wipe data held for someone else
    /// (silently). `login` is the one that signed in: nothing is put back once it ended.
    /// Twin: Android `reconcileHeldVault`.
    func reconcileHeldVault(_ userId: String, login: Int? = nil) -> HeldVault {
        guard let v = vault else { return .none }
        let login = login ?? tokens.loginGeneration()
        var released = false
        if let heldUser = v.heldUser() {
            // An answer that outlived its login decides nothing about what is held now.
            guard tokens.loginGeneration() == login else { return .none }
            guard heldUser == userId else {
                wipeOfflineVault()
                return .discarded
            }
            // Claimed only while `login` is current and not ending, and through the guard an ending
            // retires first: a /me answer that a sign-out overtakes leaves the hold alone.
            try? tokens.withLogin(login) {
                if tokens.isEnding { return }
                withSweepState { vaultPublication }.publish {
                    released = v.release(userId)
                    if released { withSweepState { claimedHold = userId } }
                }
            }
        }
        // Whether or not anything was held: a draft that could not be given back is tried again at the next start.
        restoreUnsentWork(v, userId, login)
        return released ? .resumed : .none
    }

    /// The login ``restoreUnsentWork(_:_:_:)`` ran for: once per app start or sign-in, before a screen
    /// can hold a workout of its own. Twin: Android `unsentWorkReturnedTo`.
    var unsentWorkReturnedTo: Int?

    private func restoreUnsentWork(_ v: OfflineVault, _ userId: String, _ login: Int) {
        guard let kept = v.unsentWork(of: userId) else { return }
        let first = withSweepState { () -> Bool in
            defer { unsentWorkReturnedTo = login }
            return unsentWorkReturnedTo != login
        }
        if first { try? tokens.withLogin(login) { WorkoutDraftStore.restore(from: kept) } }
    }

    /// Asks the replay worker to send a held queue its owner just claimed. A property so a test can
    /// observe it. Twin: Android `scheduleSessionReplay`.
    var scheduleSessionReplay: @Sendable () -> Void = { OfflineReplay.schedule() }

    /// Asks for a fresh drain after the person re-saved an entry DossierMD refused.
    /// TWIN: Android DossierMDRepository.scheduleUserRetry.
    var scheduleUserRetry: @Sendable () -> Void = { OfflineReplay.schedule(userRetry: true) }

    /// Set by the replay drain when DossierMD answered a queued write with a 428 asking for vault
    /// keys this device did not hold: the drain stopped with every entry live.
    private let replayKeysLock = NSLock()
    private var replayAwaitingVaultKeys = false

    func noteReplayAwaitsVaultKeys() {
        replayKeysLock.lock(); replayAwaitingVaultKeys = true; replayKeysLock.unlock()
    }

    /// Called when vault keys become available (sign-in unlock, app unlock, the background wrap
    /// restored): a drain that stopped for want of them is asked to run again now, rather than
    /// waiting for the next foreground trigger. Once per stop. TWIN: Android `onVaultUnlocked`.
    func onVaultUnlocked() {
        replayKeysLock.lock()
        let stopped = replayAwaitingVaultKeys
        replayAwaitingVaultKeys = false
        replayKeysLock.unlock()
        if stopped { scheduleSessionReplay() }
    }

    /// The shared tail of ``wipeOfflineVault()`` and ``retainOfflineVault()``; [dispose] does the
    /// one thing that differs, to the files. `thenEnd` ends the login too, before the vault takes
    /// writes again. Twin: Android `endVaultSession`.
    private func endVaultSession(thenEnd: () -> Void = {}, _ dispose: () -> Void) {
        // Retire every refresh started before this wipe FIRST. cancel() waits out a publication
        // already writing — every vault write goes through this guard, the recovery loop's and the
        // replay worker's included — and turns every later one into a no-op, so a sweep response
        // landing after the files are gone cannot re-create a dataset (nor mint the Keychain key it
        // would need to seal one) for an account that has signed out, or behind the duress decoy.
        let retired: VaultRefreshGuard = withSweepState {
            vaultSweep?.cancel()
            vaultSweep = nil
            return vaultPublication
        }
        retired.cancel()
        dispose()
        thenEnd()
        // The next sign-in starts clean: a live guard, and no throttle inherited from a sweep that
        // filled a vault which no longer exists (it would leave that sign-in with no fresh snapshot
        // for up to five minutes). Twin: Android `wipeOfflineVault`.
        withSweepState {
            vaultPublication = VaultRefreshGuard()
            mePublication = VaultRefreshGuard()
            lastVaultRefreshMs = 0
            claimedHold = nil
        }
        Task { @MainActor in DoseLogState.shared.reset(); OfflineState.shared.markOnline() }
    }

    // TWIN: Android enqueueCaptured. Synchronous queue core stays inside the scope/wipe boundary.
    private func enqueueCaptured(_ queue: OfflineQueue, _ entry: OfflineQueue.PendingWrite, _ user: String,
                                 _ generation: Int?, _ publication: VaultRefreshGuard, replaceRefused: Bool = false, replaces: String? = nil) throws {
        try publishCapture(queue, user, entry.familyId, generation, publication) {
            try queue.enqueueNow(entry, replaceRefused: replaceRefused, replaces: replaces)
        }
    }

    /// Puts ticked doses on disk while Undo is still open, so the app closing cannot lose one
    /// (`OfflineQueue.holdNow`). True once they are there. A failure says nothing here: the dose is
    /// saved again, and a failure reported, when the window closes (`logSupplementIntake`).
    /// TWIN: Android holdTicked.
    func holdTicked(_ doses: [OfflineQueue.PendingWrite], generation: Int?) async -> Bool {
        guard let queue = offlineQueue(), let owner = offlineScope(), let generation,
              doses.allSatisfy({ $0.familyId == owner.family }) else { return false }
        let publication = withSweepState { vaultPublication }
        return await Task.detached { [self] in
            (try? publishCapture(queue, owner.user, owner.family, generation, publication) { try queue.holdNow(doses) }) != nil
        }.value
    }

    /// A ticked dose whose own save never ran or was cut off (the app
    /// locked): the queue sends the stored one. True when it does. TWIN: Android releaseTicked.
    func releaseTicked(_ keys: Set<String>) -> Bool {
        guard offlineQueue()?.releaseHeld(keys) == true else { return false }
        scheduleUserRetry()
        return true
    }

    /// Undo of `holdTicked`. TWIN: Android undoTicked.
    func undoTicked(_ keys: Set<String>) async {
        guard let queue = offlineQueue() else { return }
        let undone = await Task.detached { queue.discardHeld(keys) }.value
        if !undone { await MainActor.run { OfflineState.shared.toast = UNDO_FAILED } }
    }

    private func publishCapture(_ queue: OfflineQueue, _ user: String, _ familyId: String, _ generation: Int?,
                                _ publication: VaultRefreshGuard, _ write: () throws -> Void) throws {
        var result: Result<Void, Error> = .failure(CancellationError())
        // The session store's lock first (see `withSessionLock`): a claim of held data holds it when
        // it asks for the guard and the vault, and the other order would lock both up.
        tokens.withSessionLock {
            publication.publish {
                _ = self.vault?.publishForQueue(queue, user, familyId) {
                    result = Result {
                        guard self.tokens.formEpoch() == generation else { throw CancellationError() }
                        try write()
                    }
                }
            }
        }
        try result.get()
    }

    /// Durably capture first, then send independently of the editor. Validation/auth refusals
    /// stay visible as encrypted review receipts; replay always uses the original capture key.
    /// TWIN: Android DossierMDRepository.kt quickLog.
    private func quickLog<B: Encodable>(
        _ familyId: String, _ kind: String, _ pathSuffix: String, _ body: B,
        method: String = "POST", headless: Bool = false, frozenBodyJson: String? = nil, confirmOffline: Bool = true,
        idempotencyKey explicitKey: String? = nil,
        observeSend: Bool = false,
        awaitSync: Bool = false,
        replaces: String? = nil,
        takenNow: Bool = false,
        dayStartMs: Int64? = nil,
        _ attempt: @escaping @Sendable (OfflineQueue.PendingWrite) async throws -> String
    ) async throws -> QuickLogOutcome {
        try Task.checkCancellation()
        let generation = tokens.formEpoch()
        if let supplied = CaptureIdentity.ownerGeneration, supplied != generation { throw CancellationError() }
        let owner = offlineScope(), queue = offlineQueue()
        let publication = withSweepState { vaultPublication }
        guard owner == nil || owner?.family == familyId else { throw CancellationError() }
        // A caller's explicit key is the canonical runner's own key, never a second identity.
        // TWIN: Android quickLog explicitKey.
        if let explicitKey, let scoped = CaptureIdentity.idempotencyKey, scoped != explicitKey { throw CancellationError() }
        let key = CaptureIdentity.idempotencyKey ?? explicitKey ?? UUID().uuidString
        // TWIN: Android quickLog. Frozen bytes never borrow another route or owner's key.
        guard captureUserMatches(owner?.user),
              CaptureIdentity.familyId == nil || CaptureIdentity.familyId == familyId,
              CaptureIdentity.endpoint == nil || CaptureIdentity.endpoint == pathSuffix,
              !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              CaptureIdentity.frozenBodyJson == nil || frozenBodyJson == nil || CaptureIdentity.frozenBodyJson == frozenBodyJson else { throw CancellationError() }
        let bodyJson = try CaptureIdentity.frozenBodyJson ?? frozenBodyJson ?? captureBodyJson(body)
        let entry = OfflineQueue.PendingWrite(idempotencyKey: key, kind: kind, familyId: familyId,
            pathSuffix: pathSuffix, bodyJson: bodyJson,
            capturedAtEpochMs: CaptureIdentity.capturedAtEpochMs ?? queue?.retryClock.wallMs() ?? RetryClock.system.wallMs(),
            method: method, notificationId: CaptureIdentity.notificationId, sourceDocumentId: CaptureIdentity.sourceDocumentId, takenNow: takenNow, dayStartMs: dayStartMs)
        guard tokens.formEpoch() == generation, publication.active else { throw CancellationError() }
        guard let queue else {
            guard try await OfflinePolicy.withDeadline(OfflinePolicy.writeDeadline, { try await attempt(entry) }) != nil else { throw URLError(.timedOut) }
            guard tokens.formEpoch() == generation, publication.active else { throw CancellationError() }
            return .SYNCED
        }
        guard let user = owner?.user else { throw CancellationError() }
        func current() -> Bool { publication.active && tokens.formEpoch() == generation && offlineQueue() === queue && offlineScope()?.user == user && offlineScope()?.family == familyId }
        // Disk capture outlives the editor, but never its original owner or publication epoch.
        // A keyed form's correction after a live refusal replaces the refused capture.
        let replaceRefused = explicitKey != nil
        // An entry is replaced only under the sender lease: never while it is on its way.
        if replaces != nil {
            guard await queue.sender.tryAcquire() else { throw UnsentEntryGone() }
        }
        let captured = await Task.detached { [self] in
            Result { try enqueueCaptured(queue, entry, user, generation, publication, replaceRefused: replaceRefused, replaces: replaces) }
        }.value
        if replaces != nil { await queue.sender.release() }
        do { try captured.get() }
        catch is CancellationError { throw CancellationError() }
        catch let gone as UnsentEntryGone { throw gone }
        catch {
            throw CaptureStorageError()
        }
        if kind == "supplement_intake" { await Reminders.doseLogged(self) }
        let offline = await MainActor.run { OfflineState.shared.shortCircuit }
        // Said before the send, which may answer at once: a refusal must have the last word.
        await MainActor.run { if confirmOffline && current() { OfflineState.shared.toast = offline ? "Saved offline — will sync when you're back online" : CAPTURE_RECEIPT } }
        let sending = Task.detached { [self] () -> SendVerdict in
            await queue.sender.acquire()
            var verdict = SendVerdict.waiting
            if !offline { verdict = await sendCaptured(queue, entry, user, generation, publication, headless, confirmOffline, awaitSync, attempt) }
            await queue.sender.release()
            return verdict
        }
        guard current() else { throw CancellationError() }
        OfflineReplay.schedule()
        guard current() else { throw CancellationError() }
        // Sleep's live editor observes the bounded verdict after capture. Offline capture and
        // the detached sender still outlive the editor; a late refusal remains Needs review.
        if observeSend && !offline {
            // Include the replay-lease wait; expiry stops observing, never the detached send.
            do {
                _ = try await OfflinePolicy.withDeadline(OfflinePolicy.writeDeadline, {
                    if case .refused(let refusal) = await sending.value { throw refusal }
                    return true
                })
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                // A refusal reaches only the owner that is still current. TWIN: Android quickLog.
                guard current() else { throw CancellationError() }
                throw error
            }
        }
        // A widget tap rebuilds its tile from the server, so it must know the write arrived, and a
        // refused dose must not be counted as taken. The refused entry itself stays, for review.
        if awaitSync && !offline {
            let verdict = try? await OfflinePolicy.withDeadline(OfflinePolicy.writeDeadline, { await sending.value }, scheduler: tokens.deadlineScheduler)
            guard current() else { throw CancellationError() }
            switch verdict {
            case .synced: return .SYNCED
            case .refused(let refusal): throw RefusedForReviewError(cause: refusal)
            case .waiting, nil: break
            }
        }
        return offline ? .SAVED_OFFLINE : .CAPTURED
    }

    /// What one send of a captured entry ended in; `waiting`: no verdict, the replay sends it again.
    private enum SendVerdict: Sendable {
        case synced
        case refused(Error)
        case waiting
    }

    private func sendCaptured(_ queue: OfflineQueue, _ entry: OfflineQueue.PendingWrite, _ user: String, _ generation: Int, _ publication: VaultRefreshGuard, _ headless: Bool, _ confirmOffline: Bool, _ awaitSync: Bool,
        _ attempt: @escaping @Sendable (OfflineQueue.PendingWrite) async throws -> String) async -> SendVerdict {
        func current() -> Bool { publication.active && tokens.formEpoch() == generation && offlineQueue() === queue && offlineScope()?.user == user && offlineScope()?.family == entry.familyId }
        let queued = await queue.snapshot()
        guard current() else { return .waiting }
        func sayRefused(_ status: Int) async {
            await MainActor.run {
                if current() {
                    OfflineState.shared.toast = "Entry couldn't sync (\(status)). It is saved on this device and needs review."
                }
            }
        }
        guard let pending = queued.first(where: { $0.idempotencyKey == entry.idempotencyKey }) else {
            // The replay drain held the lease and sent it first, unless it was discarded meanwhile.
            let sent = await queue.projectionSnapshot().contains { $0.idempotencyKey == entry.idempotencyKey && $0.confirmedId != nil }
            return sent ? .synced : .waiting
        }
        // A refusal replay parked before this sender reached the lease is still this editor's verdict.
        if let status = pending.failureStatus {
            if awaitSync { await sayRefused(status) }
            return .refused(ApiError.http(status: status, body: pending.failureBody ?? "", contentType: "application/json"))
        }
        guard pending.willReplay else { return .waiting }
        // TWIN: Android quickLog — dependent older captures retain FIFO under the sender lease.
        guard !queued.prefix(while: { $0.idempotencyKey != entry.idempotencyKey }).contains(where: {
            $0.willReplay && $0.familyId == entry.familyId && !replayIndependent($0, entry)
        }) else { return .waiting }
        guard await prepareQueuedSend(), current() else { return .waiting }
        // A notification tap can start the process, before any session read has brought the family's
        // keys back. TWIN: Android quickLog.
        if headless { restoreBackgroundKeys() }
        let captured: OfflineQueue.PendingWrite
        do {
            guard let prepared = try await queue.prepareForSend(entry.idempotencyKey, queue.retryClock.wallMs()) else { return .waiting }
            captured = prepared
        } catch { return .waiting } // Local storage failure is neither an outage nor a refusal.
        guard current() else { return .waiting }
        func send(_ write: OfflineQueue.PendingWrite) async throws -> String {
            guard let answer = try await OfflinePolicy.withDeadline(OfflinePolicy.writeDeadline, { try await attempt(write) }, scheduler: tokens.deadlineScheduler) else { throw URLError(.timedOut) }
            return answer
        }
        let id: String
        do {
            do { id = try await send(captured) } catch let ApiError.futureReading(http, serverMs) {
                // A reading taken now on a phone whose clock runs fast: sent once more with its time put
                // right. TWIN: Android quickLog.
                guard current(), let corrected = try? await queue.putTimeRight(entry.idempotencyKey, serverMs: serverMs) else { throw http }
                id = try await send(corrected)
            }
        } catch {
            guard current() else { return .waiting }
            if OfflinePolicy.isUnreachable(error) {
                // Refused by the app lock: the entry waits, and the connection is not to blame.
                if !headless, !isAppLocked(error) { await MainActor.run { if current() { OfflineState.shared.markOffline(nil) } } }
            } else if !(error is CancellationError) {
                if error is VaultKeysChangedError { noteReplayAwaitsVaultKeys() }
                // TWIN: Android quickLog. An undecodable 2xx never becomes a server refusal.
                if !(error is ApiError) { return .waiting }
                let status = (error as? ApiError)?.status ?? 422
                // The family's keys are not on hand: no verdict on this entry. It stays queued, and
                // the replay that follows the unlock sends it, as in the drain.
                if replayAwaitsVaultKeys(status, (error as? ApiError)?.body) {
                    noteReplayAwaitsVaultKeys()
                    return .waiting
                }
                let refusal = error
                do { try await queue.setFailure(entry.idempotencyKey, status, failureBody: (refusal as? ApiError)?.body) } catch {
                    do { try await queue.setFailure(entry.idempotencyKey, status, failureBody: (refusal as? ApiError)?.body) } catch {
                        if awaitSync { await sayRefused(status) }
                        return .refused(refusal)
                    }
                }
                // The dose is not recorded after all: its reminder comes back.
                if entry.kind == "supplement_intake" { await Reminders.pollNow() }
                if entry.kind != "measurement" || confirmOffline { await sayRefused(status) }
            }
            return OfflinePolicy.isUnreachable(error) || error is CancellationError ? .waiting : .refused(error)
        }
        guard current(), !id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return .waiting }
        // TWIN: Android quickLog — storage failure is not a server refusal or network outage.
        do { try await queue.acknowledge(entry.idempotencyKey, id) } catch { return .waiting }
        // A poll that ran before this counted the dose twice may have taken a later notice down.
        if entry.kind == "supplement_intake" { await Reminders.pollNow() }
        // A confirmed reading makes every saved summary of the family stale — retired now,
        // before the refetch below, so a failed refetch cannot leave them. TWIN: Android
        // VaultSync.refreshDataset's SUMMARY_DEPENDENCIES.
        if entry.kind == "measurement", let vault, let scope = vault.activeScope(), scope.family == entry.familyId {
            MeasurementSummaryVault.invalidate(vault, scope.user, scope.family)
        }
        Task { [self] in
            guard current() else { return }
            if let session = try? await loadSession(refreshVault: false, applyPreferences: false, background: true), current() {
                await refreshVaultNow(session, queueOwner: queue)
            }
        }
        return .synced
    }

    /// The food diary, with the days this answer covers. TWIN: Android DossierMDRepository.foodHistory.
    func foodHistory(_ familyId: String, memberId: String, start: String, end: String,
                     partial: Bool = false) async throws -> FoodHistoryRead {
        if let client = api as? OfflineFallbackApi {
            return try await client.foodHistory(familyId, memberId: memberId, start: start, end: end, partial: partial)
        }
        let asOf = Self.nowMs()
        let live = try await api.foodEntryHistory(familyId, memberId: memberId, start: start, end: end)
        return FoodHistoryRead(rows: try partial ? live.items : live.completeOrThrow(), start: start, asOf: asOf)
    }

    // TWIN: Android DossierMDRepository.supplementIntakesCovered. Old positional supplementId/start/end
    // callers stay valid; the nutrient card adds memberId + dayTimezone. Both branches build
    // coverage with the same `liveIntakeCoverage` for the request they actually made.
    func supplementIntakesCovered(_ familyId: String, _ supplementId: String? = nil, start: String? = nil,
                                  end: String? = nil, memberId: String? = nil,
                                  dayTimezone: String? = nil) async throws -> IntakeHistoryRead {
        if let client = api as? OfflineFallbackApi {
            return try await client.supplementIntakesCovered(familyId, supplementId: supplementId, memberId: memberId,
                                                             start: start, end: end, dayTimezone: dayTimezone)
        }
        let day = LocalDate.now()
        let fetchStart = start ?? day.minusDays(366).description
        let fetchEnd = end ?? day.description
        return IntakeHistoryRead(
            rows: try await api.supplementIntakes(familyId, supplementId: supplementId, memberId: memberId,
                                                  start: fetchStart, end: fetchEnd, dayTimezone: dayTimezone),
            coverage: liveIntakeCoverage(fetchStart, fetchEnd, limit: nil, dayTimezone: dayTimezone))
    }


    private func notifySavedOffline(_ isCurrent: @escaping () -> Bool = { true }) {
        Task { @MainActor in if isCurrent() { OfflineState.shared.toast = "Saved offline — will sync when you're back online" } }
    }

    private func nowIso() -> String {
        Self.isoInstant.string(from: Date())
    }

    /// Log a reading; offline-capturable. Stamps the capture time when the caller left
    /// `measured_at` empty, so an offline reading replays with its capture time. [headless]: see
    /// `quickLog`. [takenNow]: `measured_at` is this phone's clock, not a time someone typed, so it may
    /// be put right when that clock runs fast (`OfflineQueue.putTimeRight`). [dayLogZone]: the reading
    /// belongs to its day in this zone rather than to a moment (`hydrationMeasuredAt`), so it may be put
    /// right too. [awaitSync] waits, up to the write deadline, answers `.SYNCED` once the server has it,
    /// and throws `RefusedForReviewError` when the server refuses it.
    func logMeasurement(_ familyId: String, _ body: MeasurementCreate, headless: Bool = false, frozenBodyJson: String? = nil, confirmOffline: Bool = true, idempotencyKey: String? = nil, awaitSync: Bool = false, takenNow: Bool = false, dayLogZone: TimeZone? = nil) async throws -> QuickLogOutcome {
        var stamped = body
        if stamped.measured_at == nil { stamped.measured_at = nowIso() }
        let create = stamped
        var dayStartMs: Int64?
        if let dayLogZone, let taken = captureInstant(create.measured_at) {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = dayLogZone
            dayStartMs = Int64(calendar.startOfDay(for: taken).timeIntervalSince1970 * 1000)
        }
        return try await quickLog(familyId, "measurement", "measurements", create, headless: headless, frozenBodyJson: frozenBodyJson, confirmOffline: confirmOffline, idempotencyKey: idempotencyKey, awaitSync: awaitSync, takenNow: takenNow, dayStartMs: dayStartMs) { [api] captured in
            return try await api.createMeasurement(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.sentBodyJson).verifiedId()
        }
    }

    /// Log an ad-hoc dose; offline-capturable (capture-time `taken_at` when empty).
    func logDose(_ familyId: String, _ body: DoseLogCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        var stamped = body
        if stamped.taken_at == nil { stamped.taken_at = nowIso() }
        let create = stamped
        return try await quickLog(familyId, "dose", "doses", create, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.createDose(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Log a night of sleep; offline-capturable (`night_of` is required at capture, so the
    /// entry already carries its own date).
    func logSleep(_ familyId: String, _ body: SleepEntryCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "sleep", "sleep-entries", body, idempotencyKey: idempotencyKey, observeSend: true) { [api] captured in
            return try await api.createSleep(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Log a supplement/medication intake; offline-capturable (capture-time `taken_at` when
    /// the caller supplied neither a day nor a time). [headless]: see
    /// `quickLog`. [awaitSync]: see `logMeasurement`.
    func logSupplementIntake(
        _ familyId: String,
        _ supplementId: String,
        _ body: SupplementIntakeCreate,
        headless: Bool = false,
        idempotencyKey: String? = nil,
        awaitSync: Bool = false
    ) async throws -> QuickLogOutcome {
        var stamped = body
        if stamped.taken_on == nil && stamped.taken_at == nil { stamped.taken_at = nowIso() }
        let create = stamped
        return try await quickLog(
            familyId, "supplement_intake", "supplements/\(supplementId)/log", create, headless: headless, idempotencyKey: idempotencyKey, awaitSync: awaitSync) { [api] captured in
            return try await api.logSupplement(familyId, supplementId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    // --- The remaining quick-log flows (the backend's QUEUE_KINDS, app/services/idempotency.py).
    // Each Create body below REQUIRES its own capture date/time
    // (`logged_on` / `entry_date` / `taken_at` / `started_at`), so nothing is stamped here: the entry
    // replays as the day the user chose. Quick-log screens call these — never `repo.api.<x>` — so an
    // offline tap is captured, not lost behind a `try?` that closed the sheet as if it had saved.
    // Twin: Android DossierMDRepository (same names, same kinds, same paths).

    /// Log an intimacy day; offline-capturable (per-day upsert on the server).
    func logIntimacy(_ familyId: String, _ body: IntimacyLogCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "intimacy", "intimacy-log", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.logIntimacy(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Log a food entry; offline-capturable.
    func logFood(_ familyId: String, _ body: FoodEntryCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "food_entry", "food-entries", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.logFood(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Log a saved meal preset as today's entry; offline-capturable.
    func logMealPreset(_ familyId: String, _ presetId: String, _ body: MealPresetLog, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "meal_preset_log", "meal-presets/\(presetId)/log", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.logMealPreset(familyId, presetId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Condition-hub daily check-in; offline-capturable.
    func logCheckin(_ familyId: String, _ body: DailyCheckinCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "checkin", "daily-checkins", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.createCheckin(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// POTS active-stand test; offline-capturable.
    func logStandTest(_ familyId: String, _ body: StandTestCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "stand_test", "stand-tests", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.createStandTest(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Log an episode (incl. the one-tap "I had one now"); offline-capturable.
    func logEpisode(_ familyId: String, _ body: EpisodeCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "episode", "episodes", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.createEpisode(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// The body a journal save puts on the wire: prose still in plain is sealed with the author's
    /// journal key, and `text` is emptied. A body that is already sealed, has no prose,
    /// or has no author to seal for goes unchanged. Throws
    /// when the key is unavailable: plain prose is never sent in its place.
    /// TWIN: Android DossierMDRepository.kt saveJournalEntry.
    static func sealedJournalBody(
        _ body: JournalEntryUpsert, familyId: String, authorUserId: String?
    ) throws -> JournalEntryUpsert {
        guard let uid = authorUserId, !uid.isEmpty, !body.text.isEmpty, (body.encrypted_text ?? "").isEmpty else {
            return body
        }
        guard let sealed = VaultCustody.encryptJournalText(
            authorUserId: uid, entryDateIso: body.entry_date, plaintext: body.text, familyId: familyId, memberId: body.member_id
        ) else {
            throw TnoCryptoError.invalidInput("Private diary encryption key is locked")
        }
        var wireBody = body
        wireBody.text = ""
        wireBody.encrypted_text = sealed
        return wireBody
    }

    /// Save a day's journal entry; offline-capturable. The server call is a PUT (whole-day
    /// replace), so the queued entry replays as a PUT too — replayed as a POST it would be a 405.
    ///
    /// Because the body REPLACES the day, a screen may offer Save only when it knows what it is
    /// replacing: the day was read successfully (Android `journalSaveEnabled`). An editor that opened blank because the read
    /// failed would otherwise capture the user's one new line, and the replay would delete the entry
    /// written on another device that day. JournalScreen saves through this wrapper behind the ported
    /// `journalSaveEnabled` read gate (Screens/JournalScreen.swift). Android's vaulted journal dataset
    /// is not ported, so offline the read fails and Save stays disabled;
    /// a capture happens only when the read succeeded and the save then got no answer (tripwire:
    /// QuickLogCaptureTests.testTheJournalWrapperIsOnlyUsedBehindTheReadGate).
    func saveJournalEntry(
        _ familyId: String,
        _ body: JournalEntryUpsert,
        idempotencyKey: String? = nil,
        sealAuthorUserId: String? = nil
    ) async throws -> QuickLogOutcome {
        let wireBody = try Self.sealedJournalBody(body, familyId: familyId, authorUserId: sealAuthorUserId)
        return try await quickLog(familyId, "journal_entry", "journal-entries", wireBody, method: "PUT", idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.upsertJournalEntry(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    private static let journalDraftLane = DispatchQueue(label: "com.dossiermd.journal-drafts", qos: .userInitiated)

    /// Keep one day's unsaved journal words in the active vault, or forget them (nil). They share the
    /// offline queue's fate: held for the same user when a session expires, wiped at sign-out, an
    /// account switch or a duress unlock. With no vault nothing is stored. Written in call order.
    /// TWIN: Android DossierMDRepository.keepJournalDraft.
    func keepJournalDraft(_ userId: String, _ familyId: String, _ memberId: String, _ day: String, _ draft: StoredJournalDraft?) {
        guard let vault else { return }
        let publication = withSweepState { vaultPublication }
        let dataset = VaultDatasets.journalDraft(memberId, day)
        Self.journalDraftLane.async {
            publication.publish {
                guard let scope = vault.activeScope(), scope.user == userId, scope.family == familyId else { return }
                if let draft {
                    // Refused while the device is locked (complete file protection); the previous copy stays.
                    guard let json = try? JSONEncoder().encode(draft) else { return }
                    vault.write(userId, familyId, dataset, String(decoding: json, as: UTF8.self))
                } else {
                    vault.remove(userId, familyId, dataset)
                }
            }
        }
    }

    /// Every day with unsaved words for this person, newest first, and the days whose words are there
    /// but do not open. TWIN: Android DossierMDRepository.journalDrafts.
    func journalDrafts(_ userId: String, _ familyId: String, _ memberId: String) async -> StoredJournalDrafts {
        guard let vault else { return StoredJournalDrafts() }
        return await withCheckedContinuation { answer in
            Self.journalDraftLane.async {
                var found = StoredJournalDrafts()
                defer { answer.resume(returning: found) }
                guard let scope = vault.activeScope(), scope.user == userId, scope.family == familyId else { return }
                let prefix = VaultDatasets.journalDraft(memberId, "")
                for dataset in vault.datasetFiles(withPrefix: prefix, userId, familyId).sorted(by: >) {
                    let day = String(dataset.dropFirst(prefix.count))
                    switch vault.open(userId, familyId, dataset) {
                    case .absent: break
                    case .cannotOpen(let damaged): found.unreadable.append(UnreadableJournalDraft(day: day, damaged: damaged))
                    case .opened(let json):
                        // Words that open but are not a draft this build knows are another build's: kept, never offered for deletion.
                        if let draft = try? JSONDecoder().decode(StoredJournalDraft.self, from: Data(json.utf8)) { found.kept.append((day, draft)) }
                        else { found.unreadable.append(UnreadableJournalDraft(day: day, damaged: false)) }
                    }
                }
            }
        }
    }

    /// Delete one day's unsaved words, after the person confirmed it. Looks again first: false, and
    /// nothing deleted, when they open or may open later. TWIN: Android DossierMDRepository.discardJournalDraft.
    func discardJournalDraft(_ userId: String, _ familyId: String, _ memberId: String, _ day: String) async -> Bool {
        guard let vault else { return false }
        let publication = withSweepState { vaultPublication }
        let dataset = VaultDatasets.journalDraft(memberId, day)
        return await withCheckedContinuation { answer in
            Self.journalDraftLane.async {
                var gone = false
                publication.publish {
                    guard let scope = vault.activeScope(), scope.user == userId, scope.family == familyId else { return }
                    switch vault.open(userId, familyId, dataset) {
                    case .absent: gone = true; return
                    case .cannotOpen(damaged: true): break
                    case .opened(let json):
                        guard let draft = try? JSONDecoder().decode(StoredJournalDraft.self, from: Data(json.utf8)), draft.neverOpens(userId, day) else { return }
                    default: return
                    }
                    vault.remove(userId, familyId, dataset)
                    gone = !vault.hasSnapshot(userId, familyId, dataset)
                }
                answer.resume(returning: gone)
            }
        }
    }

    /// Log a cycle day; offline-capturable.
    /// `replaces`: the unsent save of the day this one takes the place of.
    func logCycleDay(_ familyId: String, _ body: CycleLogCreate, idempotencyKey: String? = nil, replaces: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "cycle_log", "cycle-logs", body, idempotencyKey: idempotencyKey, replaces: replaces) { [api] captured in
            return try await api.logCycle(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Log a newborn feed / pump / nappy; offline-capturable.
    func logNewborn(_ familyId: String, _ body: NewbornLogCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "newborn_log", "newborn-logs", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.createNewbornLog(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    /// Log a pregnancy event (kicks, contraction, symptom); offline-capturable.
    func logPregnancyEvent(_ familyId: String, _ body: PregnancyLogCreate, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
        try await quickLog(familyId, "pregnancy_log", "pregnancy-logs", body, idempotencyKey: idempotencyKey) { [api] captured in
            return try await api.createPregnancyLog(familyId, idempotencyKey: captured.idempotencyKey, bodyJson: captured.bodyJson).verifiedId()
        }
    }

    // --- signed-in devices (sessions) -- thin wrappers over the API (Settings → Security
    // devices list; the server-side sign-out of THIS device is api.logout, called
    // best-effort from MainViewModel.logout before [logout] clears the local tokens).

    func devices() async throws -> [DeviceOut] {
        try await api.devices()
    }

    func revokeDevice(_ deviceId: String) async throws {
        try await api.revokeDevice(deviceId)
    }

    /// Sign out everywhere — every device's session (including this one) dies immediately;
    /// the caller must then clear the local session and show login.
    func revokeAllDevices() async throws {
        try await api.revokeAllDevices()
    }

    // --- API keys (public developer API) -- thin wrappers over the API for Settings →
    // API keys: create, list, revoke and usage.

    func apiScopes() async throws -> [ApiScopeOut] {
        try await api.apiScopes()
    }

    func apiTokens() async throws -> [ApiTokenOut] {
        try await api.apiTokens()
    }

    func createApiToken(_ body: ApiTokenCreate) async throws -> ApiTokenOut {
        try await api.createApiToken(body)
    }

    func revokeApiToken(_ tokenId: String) async throws {
        try await api.revokeApiToken(tokenId)
    }

    func revokeAllApiTokens() async throws {
        try await api.revokeAllApiTokens()
    }

    func apiTokenUsage(_ tokenId: String, days: Int = 30) async throws -> ApiUsageOut {
        try await api.apiTokenUsage(tokenId, days: days)
    }

    /// Record an onboarding step as "done" or "skipped". PATCH /me MERGES the map server-side,
    /// so this never clears other steps. The caller (MainViewModel.markOnboarding) reloads the
    /// session afterwards; other devices pick it up via the `profile` realtime event.
    func markOnboarding(key: String, value: String) async throws {
        _ = try await api.updateProfile(ProfileUpdate(onboarding: [key: value]))
    }

    /// Dry run: parse + stage a health-export file and return what committing it WOULD do.
    /// Nothing is written until `commitMeasurementImport`. `filename` is the file's REAL name
    /// (it becomes the import-history row's label), not a placeholder.
    func previewMeasurementImport(
        familyId: String,
        memberId: String,
        file: Data,
        filename: String,
        format: String? = nil
    ) async throws -> ImportPreviewOut {
        let part = MultipartPart(name: "file", filename: filename,
                                 contentType: "application/octet-stream", data: file)
        return try await api.previewMeasurementImport(familyId, memberId, format, part)
    }

    /// Write the readings staged by `previewMeasurementImport`. The run's person is immutable —
    /// changing the person re-runs the preview instead, so the figures on screen stay true.
    func commitMeasurementImport(familyId: String, runId: String) async throws -> ImportRunOut {
        try await api.commitMeasurementImport(familyId, runId)
    }

    /// Import history, newest first. Never includes `pending` staging rows.
    func listImportRuns(familyId: String, memberId: String? = nil, limit: Int? = nil) async throws -> ImportRunListOut {
        try await api.listImportRuns(familyId, memberId: memberId, limit: limit)
    }

    /// Upload a document (photo/scan/file) for a member. Returns the created docs
    /// (a .zip expands to several). [password] decrypts a protected file once. [idempotencyKey]
    /// is the sheet's one key per picked file, so a retry after a lost answer replays the stored
    /// document instead of storing it twice.
    func uploadDocument(
        familyId: String,
        memberId: String,
        documentType: String,
        filename: String,
        mime: String?,
        bytes: Data,
        password: String?,
        documentDate: String? = nil,
        idempotencyKey: String? = nil,
        displayName: String? = nil
    ) async throws -> [DocumentOut] {
        let part = MultipartPart(name: "file", filename: filename,
                                 contentType: mime ?? "application/octet-stream", data: bytes)
        let date = (documentDate?.isEmpty == false) ? documentDate : nil
        let name = displayName?.trimmingCharacters(in: .whitespacesAndNewlines)
        return try await api.uploadDocument(familyId, memberId, documentType, date, password,
                                            displayName: (name?.isEmpty == false) ? name : nil,
                                            idempotencyKey: idempotencyKey, part)
    }

    /// Upload several files (or a .zip) as one collection ("study") — e.g. a folder
    /// of DICOM slices. Each entry is (filename, mime, bytes).
    func uploadCollection(
        familyId: String,
        memberId: String,
        name: String,
        documentType: String,
        collectionDate: String?,
        files: [(String, String?, Data)],
        idempotencyKey: String? = nil
    ) async throws -> CollectionDetailOut {
        let parts = files.map { filename, mime, bytes in
            MultipartPart(name: "files", filename: filename,
                          contentType: mime ?? "application/octet-stream", data: bytes)
        }
        return try await api.uploadCollection(familyId, memberId, name, documentType, collectionDate,
                                              idempotencyKey: idempotencyKey, parts)
    }

    /// Set/replace a person's profile photo from picked image bytes. Returns the
    /// updated member (has_photo flips true) so the avatar can refresh.
    func uploadMemberPhoto(
        familyId: String,
        memberId: String,
        filename: String,
        mime: String?,
        bytes: Data
    ) async throws -> MemberDto {
        let part = MultipartPart(name: "file", filename: filename,
                                 contentType: mime ?? "image/jpeg", data: bytes)
        return try await api.uploadMemberPhoto(familyId, memberId, part)
    }

    /// The complete summaries for ONE exact scope (person, series, unit, window, zone,
    /// options), with the versioned vault snapshot behind this wrapper; online it is the
    /// live read, and callers validate the answer with `summaryForScope`.
    /// TWIN: Android `DossierMDRepository.measurementSummaries(familyId, scope)`.
    func measurementSummaries(_ familyId: String, _ scope: SummaryScope) async throws -> [SeriesSummaryOut] {
        // The vault's exact-scope envelope answers when DossierMD can't be reached.
        if let fallback = api as? OfflineFallbackApi { return try await fallback.measurementSummaries(for: familyId, scope) }
        return try await api.measurementsSummary(familyId, memberId: scope.memberId, metricType: scope.metric,
            customMetric: scope.customMetric, start: scope.window.start, end: scope.window.end, tz: scope.window.tz,
            histBins: scope.histBins, agpSlots: scope.agpSlots)
    }

    /// Every series of one person over `window` (label-only); callers select and validate per scope.
    func memberMeasurementSummaries(_ familyId: String, _ memberId: String, _ window: MeasurementWindow) async throws -> [SeriesSummaryOut] {
        try await api.measurementsSummary(familyId, memberId: memberId, start: window.start, end: window.end,
            tz: window.tz, histBins: 12, agpSlots: 0)
    }

    /// One metric's summary for everyone in the family over `window`. No saved copy: it fails offline.
    func familyMeasurementSummaries(_ familyId: String, _ metric: String, _ window: MeasurementWindow) async throws -> [SeriesSummaryOut] {
        try await api.measurementsSummary(familyId, metricType: metric, start: window.start, end: window.end,
            tz: window.tz, histBins: 12, agpSlots: 0)
    }

    /// The validated state for one scope: selection by person/series/unit, then `summaryForScope`.
    /// A failed read is unavailable — never a local band.
    func measurementSummaryState(_ familyId: String, _ scope: SummaryScope) async -> SummaryState {
        do {
            let rows = try await measurementSummaries(familyId, scope)
            return summaryForScope(selectScopeSummary(rows, scope), scope)
        } catch is MeasurementSummaryOffline {
            // Unreachable with no saved summary for this exact window: say so, readings stay dated.
            return .unavailable(SUMMARY_UNAVAILABLE_OFFLINE)
        } catch {
            // A window too large to summarise says so, in the read-budget copy.
            return .unavailable(readBudgetMessage(error) ?? SUMMARY_UNAVAILABLE)
        }
    }

    func measurements(_ familyId: String, _ memberId: String?, tz: String? = nil) async throws -> [MeasurementOut] {
        // Cap each metric series server-side (min/max decimation — extremes survive) so dense
        // histories scale. With no
        // start/end/limit the server bounds this to the last 90 days — callers that need a
        // longer window (charts, growth) pass their own start via api.measurements directly.
        try await api.measurements(familyId, memberId: memberId, maxPoints: 1000, tz: try measurementRequestBounds(tz: tz).tz)
    }

    /// Reissue this unit's recovery phrase (owner/admin, re-authed with the current login
    /// password). Returns the fresh phrase ONCE; the previous phrase is invalidated.
    func reissueRecoveryPhrase(familyId: String, password: String) async throws -> String {
        try await api.reissueRecoveryPhrase(familyId, RecoveryReissueRequest(password: password)).recovery_phrase
    }

    /// Move a login member out to their own personal family (seeded with their slice; their
    /// person stays here as managed). Owner/admin of the family, or the member themselves.
    /// Returns the NEW family's one-time recovery phrase (shown ONCE) + connection details.
    /// `body` carries the caller's re-auth; never queued offline.
    func moveOutMember(familyId: String, memberId: String, body: MoveOutRequest) async throws -> MoveOutResult {
        try await api.moveOutMember(familyId, memberId, body)
    }

    // --- cycle (menstrual tracking) -- thin wrappers over the API (cycle math is
    // derived client-side in the Cycle screen; see web/src/lib/cycle.ts twin).

    func cycleLogs(_ familyId: String, _ memberId: String) async throws -> [CycleLogOut] {
        try await api.cycleLogs(familyId, memberId: memberId)
    }

    /// One day however old, nil when none is saved: `cycleLogs` holds only the latest days.
    func cycleDay(_ familyId: String, _ memberId: String, _ day: String) async throws -> CycleLogOut? {
        try await api.cycleLogs(familyId, memberId: memberId, since: day, until: day).first { $0.logged_on == day }
    }

    func deleteCycle(_ familyId: String, _ entryId: String, expectedUpdatedAt: String) async throws {
        try await api.deleteCycle(familyId, entryId, expectedUpdatedAt: expectedUpdatedAt)
    }

    // --- pregnancy -- thin wrappers (week/trimester/countdown math is client-side in
    // the Pregnancy screen; see web/src/lib/pregnancy.ts twin).

    func pregnancies(_ familyId: String, _ memberId: String) async throws -> CollectedHistory<PregnancyOut> {
        try await api.pregnancyHistory(familyId, memberId: memberId)
    }

    func createPregnancy(_ familyId: String, _ body: PregnancyCreate, idempotencyKey: String? = nil) async throws -> PregnancyOut {
        try await api.createPregnancy(familyId, idempotencyKey: idempotencyKey, body)
    }

    func updatePregnancy(_ familyId: String, _ id: String, _ body: PregnancyUpdate) async throws -> PregnancyOut {
        try await api.updatePregnancy(familyId, id, body)
    }

    func deletePregnancy(_ familyId: String, _ id: String) async throws {
        try await api.deletePregnancy(familyId, id)
    }

    func pregnancyLogs(_ familyId: String, _ pregnancyId: String, cursor: String? = nil) async throws -> CollectedHistory<PregnancyLogOut> {
        try await api.pregnancyLogHistory(familyId, pregnancyId: pregnancyId, cursor: cursor)
    }

    func deletePregnancyLog(_ familyId: String, _ id: String) async throws {
        try await api.deletePregnancyLog(familyId, id)
    }

    // --- immunizations -- thin wrappers (schedule/due-overdue math is client-side in
    // the Immunizations screen; see web/src/lib/immunizations.ts twin).

    func immunizations(_ familyId: String, _ memberId: String) async throws -> [ImmunizationOut] {
        try await api.immunizations(familyId, memberId: memberId)
    }

    func createImmunization(_ familyId: String, _ body: ImmunizationCreate, idempotencyKey: String? = nil) async throws -> ImmunizationOut {
        try await api.createImmunization(familyId, idempotencyKey: idempotencyKey, body)
    }

    func deleteImmunization(_ familyId: String, _ id: String) async throws {
        try await api.deleteImmunization(familyId, id)
    }

    // --- health-history intake -- thin wrappers (the wizard renders the catalog generically
    // in the IntakeWizard; twin of the web IntakeWizard). Apply-mapping stays server-side.

    func intakeCatalog(_ familyId: String) async throws -> IntakeCatalogOut {
        try await api.intakeCatalog(familyId)
    }

    /// Owner/member fills a history in-app: applies immediately (status="applied").
    func submitIntake(
        _ familyId: String, _ memberId: String, _ answers: IntakeAnswers, idempotencyKey: String? = nil
    ) async throws -> IntakeSubmissionOut {
        try await api.submitIntake(familyId, memberId, idempotencyKey: idempotencyKey, IntakeSubmissionCreate(answers: answers))
    }

    /// The review list: metadata pages filtered by the server; `cursor` resumes "Load more".
    func intakeSubmissionHistory(_ familyId: String, memberId: String? = nil, status: String? = nil,
                                 cursor: String? = nil) async throws -> CollectedHistory<IntakeSubmissionSummaryOut> {
        try await api.intakeSubmissionHistory(familyId, memberId: memberId, status: status, cursor: cursor)
    }

    func intakeSubmission(_ familyId: String, _ submissionId: String) async throws -> IntakeSubmissionOut {
        try await api.intakeSubmission(familyId, submissionId)
    }

    func applyIntakeSubmission(_ familyId: String, _ submissionId: String) async throws -> IntakeSubmissionOut {
        try await api.applyIntakeSubmission(familyId, submissionId)
    }

    func rejectIntakeSubmission(_ familyId: String, _ submissionId: String) async throws -> IntakeSubmissionOut {
        try await api.rejectIntakeSubmission(familyId, submissionId)
    }

    /// Mint a capability link (returns token/url/password ONCE); optionally emails it.
    func createIntakeLink(_ familyId: String, _ memberId: String, _ body: IntakeLinkCreate, stepUpToken: String? = nil) async throws -> IntakeLinkOut {
        try await api.createIntakeLink(familyId, memberId, body, stepUpToken: stepUpToken)
    }

    func intakeLinks(_ familyId: String, _ memberId: String) async throws -> [IntakeLinkOut] {
        try await api.intakeLinks(familyId, memberId)
    }

    func deleteIntakeLink(_ familyId: String, _ linkId: String) async throws {
        try await api.deleteIntakeLink(familyId, linkId)
    }

    /// Import reproductive-health records from the device health store into the cycle log.
    /// Reads one merged day per local date, then upserts each via `api.logCycle`. Only days that
    /// HAVE health-store data are written; for those, the store's values are MERGED onto the
    /// day's existing entry (the backend upsert replaces the whole payload, so we preserve
    /// manually-logged flow/symptoms/mood/notes the user already entered). Returns the days found
    /// and the days saved.
    ///
    /// A day that could not be saved is not "no data": when days were found and none saved, the
    /// first failure reaches the caller; a partial save reports both counts. `try?` used to count
    /// only the successes, so found-but-unsaved days read as "No cycle data found".
    ///
    /// A failed read of the existing days ABORTS the import and reaches the caller.
    /// It used to read as "nothing logged yet", and every imported day was then replaced by the health
    /// store's values alone — the user's own symptoms and notes gone, and a day kept private made
    /// shareable again. Twin: Android `importCycleFromHealthConnect`.
    func importCycleFromHealthConnect(
        familyId: String,
        memberId: String,
        since: Date,
        until: Date
    ) async throws -> CycleImportResult {
        let login = tokens.loginGeneration()
        let days = try await health.readCycleDays(since: since, until: until)
        if days.isEmpty { return CycleImportResult(found: 0, imported: 0) }
        let existingList = try await api.cycleLogs(familyId, memberId: memberId)
        var existing = [String: CycleLogOut]()
        for log in existingList { existing[log.logged_on] = log }
        var imported = 0
        var firstFailure: Error?
        for d in days {
            let iso = d.date
            let prev = existing[iso]
            // One key per imported day, minted before its write: any re-send of THIS request
            // replays its receipt. Another import is a new request (the day is an upsert).
            // TWIN: Android importCycleFromHealthConnect.
            let idempotencyKey = UUID().uuidString
            // Signed out meanwhile: the rest is not the next login's to send.
            try tokens.withLogin(login)
            do {
                _ = try await api.logCycle(
                    familyId,
                    idempotencyKey: idempotencyKey,
                    CycleLogCreate(
                        member_id: memberId,
                        logged_on: iso,
                        // Health-store value wins where present; otherwise keep what the user logged.
                        flow: d.flow ?? prev?.flow,
                        symptoms: prev?.symptoms ?? [],
                        mood: prev?.mood,
                        notes: prev?.notes,
                        bbt: d.bbt ?? prev?.bbt,
                        lh_test: d.lhTest ?? prev?.lh_test,
                        cervical_mucus: d.cervicalMucus ?? prev?.cervical_mucus,
                        sexual_activity: d.sexualActivity ?? prev?.sexual_activity,
                        // The upsert rewrites the whole day, so carry the "Keep private" flag over
                        // or an imported day would silently lose its Tier-2 opt-out.
                        exclude_from_processing: prev?.exclude_from_processing,
                        // Replace only the version read above; a day changed since is refused.
                        expected_updated_at: prev?.updated_at
                    )
                )
                imported += 1
            } catch {
                if Self.isCancellation(error) { throw error }
                if firstFailure == nil { firstFailure = error }
            }
        }
        if imported == 0, let firstFailure { throw firstFailure }
        return CycleImportResult(found: days.count, imported: imported)
    }

    /// Send the last year again ("Re-import"), each reading in place of the one already stored. Nothing is
    /// deleted first: readings the phone no longer holds, or that are older than a year, stay. One run
    /// only: if it is cut short, the person asks again. A later sync that finished it would undo their
    /// corrections. TWIN: Android `resyncHealthFromScratch`.
    func resyncHealthFromScratch(_ session: Session) async throws -> HealthSyncResult {
        try await syncHealth(session, reimport: true)
    }

    /// Read the health store since the last sync and push to the encrypted record via
    /// the batch endpoint (stamped with our registered source). [HealthSyncResult.incremental]
    /// is true when we'd synced before, so a zero count means "no NEW data" rather
    /// than "the health store is empty".
    func syncHealth(_ session: Session, login: Int? = nil, reimport: Bool = false) async throws -> HealthSyncResult {
        let login = login ?? tokens.loginGeneration()
        // Asks again instead of queueing, so that a sign-out or the end of a background run ends the wait.
        // A background run waits too: its time lets a sync that was suspended with the app go on.
        while await !healthSyncLease.tryAcquire() {
            try await Task.sleep(nanoseconds: 200_000_000)
        }
        do {
            let result = try await syncHealthNow(session, login: login, reimport: reimport)
            await healthSyncLease.release()
            return result
        } catch {
            await healthSyncLease.release()
            throw error
        }
    }

    /// One sync at a time: the app and its background run, both on a first sync, would send the same year
    /// twice. TWIN: Android `healthSyncLock`.
    private let healthSyncLease = CaptureSender()

    /// What one health sync has done so far.
    private final class HealthRun {
        let familyId: String
        let memberId: String
        let sourceId: String
        /// An upload can outlast a sign-out. Everything this sync sends or stores on the phone belongs to the
        /// login it began under: the next one must not inherit a cursor for history it never sent.
        let login: Int
        let until = Date()
        var accepted = 0
        var skippedCloud = 0
        var skippedStored = 0
        var heldForKeys = 0
        var sleepImported = 0
        var sleepFailed = 0
        var sleepFound = false
        var refused: [RefusedHealthItem] = []
        /// Nights this sync already tried to send. The window and the catch-up may both name one.
        var triedNights: Set<String> = []
        /// Those that did not get there and still can.
        var unsentNights: Set<String> = []
        var failure: Error?

        init(familyId: String, memberId: String, sourceId: String, login: Int) {
            self.familyId = familyId
            self.memberId = memberId
            self.sourceId = sourceId
            self.login = login
        }
    }

    /// Send the last days, then what is left of the year and what was written late (`catchUpHealth`).
    private func syncHealthNow(_ session: Session, login: Int, reimport: Bool) async throws -> HealthSyncResult {
        guard let memberId = session.selfMemberId else {
            throw RepositoryError("no personal record to sync into")
        }
        let familyId = session.activeFamilyId
        try tokens.withLogin(login)
        // A first sync needs the family's keys, which no background write carries: reading it would only
        // keep the app's own sync waiting.
        if ApiService.backgroundWrite, tokens.lastSync() == nil {
            return HealthSyncResult(count: 0, incremental: false, complete: false)
        }
        let run = HealthRun(
            familyId: familyId, memberId: memberId, sourceId: try await ensureSource(familyId, memberId, login), login: login)
        let until = run.until
        let lastSyncIso = tokens.lastSync()
        let cursor = reimport ? nil : lastSyncIso.flatMap { Self.parseInstant($0) }
        let incremental = cursor != nil
        // The first sync after a sign-in. Part of it may be stored already: by an earlier login or
        // another app, from an archive, or by a first sync that was cut short. Nobody asked to replace
        // it, so it stays as it is, corrections included, and only what is missing is added.
        let keepStored = !incremental && !reimport
        // Overlap the incremental window by a few days, with `overwrite` so re-reads replace rather than
        // duplicate: apps correct their recent readings, and a background sync has no catch-up.
        let since: Date
        if let cursor {
            since = min(cursor, until.addingTimeInterval(-Self.BACKFILL_LOOKBACK_DAYS * 86_400))
        } else {
            since = until.addingTimeInterval(-(reimport ? 365 : Self.FIRST_SYNC_DAYS) * 86_400)
        }
        var found = 0
        // The keyed rows carry the family's keys when this device holds them; in a background run no
        // write does (ApiService.backgroundWrite). A 428 means there are none right now: those rows stay
        // on the phone and hold the cursor. TWIN: Android importHealthWindow sendKeyless / sendKeyed.
        var keylessRows: [MeasurementCreate] = []
        var keyedRows: [MeasurementCreate] = []
        func sendKeyless(over limit: Int) async throws {
            while keylessRows.count > limit {
                let cut = healthUploadCut(keylessRows, max: Self.HEALTH_BATCH)
                _ = try await uploadHealthRows(run, Array(keylessRows.prefix(cut)), keyed: false)
                keylessRows.removeFirst(cut)
            }
        }
        func sendKeyed(over limit: Int) async throws {
            // A replacement goes after the reading it replaces, which may still wait above.
            if keyedRows.count > limit { try await sendKeyless(over: 0) }
            while keyedRows.count > limit {
                // Once refused, the rest would be too: a full year has many.
                if run.heldForKeys > 0 {
                    run.heldForKeys += keyedRows.count
                    keyedRows.removeAll()
                    return
                }
                let cut = healthUploadCut(keyedRows, max: Self.HEALTH_BATCH)
                _ = try await uploadHealthRows(run, Array(keyedRows.prefix(cut)), keyed: true, keepStored: keepStored)
                keyedRows.removeFirst(cut)
            }
        }
        // Each part is sent as it is read: a year of heart rate does not fit in memory.
        let readComplete = try await health.readSamples(since: since, until: until) { part in
            let rows = Self.buildHealthDrafts(samples: part, memberId: memberId, overwrite: !keepStored)
            found += rows.count
            for row in rows {
                // A first sync or a full year goes up with the keys: without them the server does not find
                // a reading that came from an archive or another app, and would store it twice.
                if !incremental || needsVaultKeysToReplace(row) {
                    keyedRows.append(row)
                } else {
                    keylessRows.append(row)
                }
            }
            try await sendKeyless(over: Self.HEALTH_BATCH)
            try await sendKeyed(over: Self.HEALTH_BATCH)
        }
        try await sendKeyless(over: 0)
        try await sendKeyed(over: 0)
        // A night belongs to the window it ends in, and may begin before it. From midnight, or a nap after
        // [since] would take the place of that day's night.
        let firstNight = Calendar.current.startOfDay(for: since)
        let sessions = try await health.readSleepSessions(since: firstNight.addingTimeInterval(-86_400), until: until)
            .filter { $0.end >= firstNight }
        // Any night a later sync could still send holds the cursor: a night that failed a week ago is
        // outside the next window. Twin: Android importHealthWindow.
        try await sendHealthNights(run, sessions)
        let complete = readComplete && run.unsentNights.isEmpty && run.heldForKeys == 0
        // A non-empty reading window settles even when the cloud supplies every reading instead.
        // An empty sync must NOT count as one, or the next would say "up to date" where the health store
        // holds nothing. Nor does the cursor pass a part that could not be read, a night that never reached
        // DossierMD or readings held for the family's keys. Nights count: a phone that shares only sleep has no readings.
        if (found > 0 || !sessions.isEmpty) && complete {
            // Nights alone post no readings, and only the batch records the sync on the source. The
            // nights are stored already, so a failure here only leaves "last synced" behind.
            if found == 0 {
                try tokens.withLogin(login)
                do {
                    _ = try await api.batchDevice(familyId, MeasurementBatch(source_id: run.sourceId, measurements: []))
                } catch {
                    if Self.isCancellation(error) { throw error }
                }
            }
            try tokens.withLogin(login) {
                tokens.setLastSync(Self.isoInstant.string(from: until))
            }
        }
        // The rest needs the keys, so the app sends it, never a background run. A phone that could not be
        // read just now, or holds no keys, would fail there too.
        var moreToSend = false
        if !reimport, !ApiService.backgroundWrite {
            moreToSend = true
            if readComplete, run.heldForKeys == 0 {
                do {
                    moreToSend = try await !catchUpHealth(run, session, windowSince: since)
                } catch {
                    if Self.isCancellation(error) { throw error }
                    // The last days are sent, and what is left is kept for the next sync.
                    run.failure = error
                }
                // All that the health store holds may be older than the window.
                if complete, tokens.lastSync() == nil, tokens.healthCatchUp()?.anchors.isEmpty == false {
                    try tokens.withLogin(login) { tokens.setLastSync(Self.isoInstant.string(from: until)) }
                }
            }
        }
        return HealthSyncResult(
            count: run.accepted, incremental: incremental,
            sleepImported: run.sleepImported, sleepFailed: run.sleepFailed, sleepFound: run.sleepFound,
            skippedCloud: run.skippedCloud, skippedStored: run.skippedStored, heldForKeys: run.heldForKeys,
            refused: run.refused, complete: complete, moreToSend: moreToSend, failure: run.failure
        )
    }

    /// Send what was written to the health store since the last look at it, a year back at most, whatever
    /// time it carries: at first the whole year, later what an app wrote late. Each type has its own place
    /// (`HealthCatchUp.anchors`), kept once everything before it is sent, so a sync that is cut short or
    /// cancelled goes on from there. Nothing stored is replaced but a day's total: the person may have
    /// corrected it. Only the new samples go up, not the rest of their day, which the person may have deleted.
    /// False when something is left to send. TWIN: Android `PendingHealthDays` (by days, from the changes feed).
    private func catchUpHealth(_ run: HealthRun, _ session: Session, windowSince: Date) async throws -> Bool {
        var state = tokens.healthCatchUp()
            ?? HealthCatchUp(familyId: run.familyId, floor: run.until.addingTimeInterval(-365 * 86_400))
        if state.familyId != run.familyId {
            // It goes on when that unit is open again, unless the person has left it.
            if session.me.units.contains(where: { $0.id == state.familyId }) { return state.done }
            state = HealthCatchUp(familyId: run.familyId, floor: run.until.addingTimeInterval(-365 * 86_400))
        }
        state.done = false
        var kept = state
        func save() throws {
            try tokens.withLogin(run.login) { tokens.setHealthCatchUp(state) }
            kept = state
        }
        try save()
        /// One type that fails must not keep the others away. False when [work] failed. Throws when the rest would fail too.
        func attempt(_ work: () async throws -> Void) async throws -> Bool {
            do {
                try await work()
                return true
            } catch {
                if Self.isCancellation(error) || Self.healthFailureStops(error) { throw error }
                run.failure = run.failure ?? error
                return false
            }
        }
        /// Reads on from the type's place until nothing is left or [take] says stop. A type that never gave
        /// anything keeps no place: the person may allow it later, and then its whole year is new.
        func read(_ kind: String, limit: Int, _ take: (HealthPage) async throws -> Bool) async throws {
            while true {
                try Task.checkCancellation()
                let page = try await health.readAdded(kind, after: state.anchors[kind], since: state.floor, limit: limit)
                guard let anchor = page.anchor else { return }
                state.anchors[kind] = anchor
                guard try await take(page) else { return }
            }
        }

        // Totals and nights are read whole again, so their samples only name the days.
        for kind in health.totalKinds {
            _ = try await attempt {
                try await read(kind, limit: 20_000) { state.days.formUnion($0.days); try save(); return true }
            }
        }
        _ = try await attempt {
            try await read(HEALTH_SLEEP_KIND, limit: 20_000) { state.nights.formUnion($0.days); try save(); return true }
            guard let first = state.nights.min().flatMap(healthDayStart),
                  let last = state.nights.max().flatMap(healthDayStart) else { return }
            let sessions = try await health.readSleepSessions(
                since: first.addingTimeInterval(-86_400), until: min(last.addingTimeInterval(2 * 86_400), run.until))
            let named = state.nights
            try await sendHealthNights(run, sessions.filter { named.contains(isoDate($0.end, in: .current)) })
            state.nights.formIntersection(run.unsentNights)
            try save()
        }

        let totals = "totals"
        var totalDays: Set<String> = []
        var waiting: [String: [HcSample]] = [:]
        var stuck: Set<String> = []
        var keysMissing = false
        func upload(_ samples: [HcSample]) async throws {
            // The window has just sent and counted its own days. They go up again because an app may have
            // written to them meanwhile, but they are no news.
            let windowDay = isoDate(windowSince, in: .current)
            func inWindow(_ sample: HcSample) -> Bool {
                sample.totalDay.map { $0 >= windowDay } ?? (sample.measuredAt >= windowSince)
            }
            for counted in [true, false] {
                let part = samples.filter { inWindow($0) != counted }.sorted { $0.measuredAt < $1.measuredAt }
                var rows = Self.buildHealthDrafts(samples: part, memberId: run.memberId, overwrite: false)
                while !rows.isEmpty, !keysMissing {
                    let cut = healthUploadCut(rows, max: Self.HEALTH_BATCH)
                    keysMissing = try await !uploadHealthRows(
                        run, Array(rows.prefix(cut)), keyed: true, keepStored: true, counted: counted)
                    rows.removeFirst(cut)
                }
            }
        }
        /// Send what waits, all types together, and keep the places read so far. If that fails, each type goes
        /// alone, and the one that fails again keeps its old place.
        func send() async throws {
            var rest = waiting
            waiting = [:]
            if rest.count > 1, try await attempt({ try await upload(rest.values.flatMap { $0 }) }) { rest = [:] }
            for (kind, samples) in rest where !keysMissing {
                if try await attempt({ try await upload(samples) }) { continue }
                stuck.insert(kind)
                state.anchors[kind] = kept.anchors[kind]
                if kind == totals { state.days = totalDays }
            }
            if !keysMissing { try save() }
        }
        _ = try await attempt {
            guard let first = state.days.min().flatMap(healthDayStart),
                  let last = state.days.max().flatMap(healthDayStart) else { return }
            let named = state.days
            waiting[totals] = try await health.readDayTotals(since: first, until: min(last.addingTimeInterval(2 * 86_400), run.until))
                .filter { $0.totalDay.map(named.contains) == true }
            // Crossed off once they are sent.
            totalDays = named
            state.days = []
        }
        for kind in health.readingKinds where !keysMissing {
            _ = try await attempt {
                try await read(kind, limit: Self.HEALTH_BATCH) {
                    waiting[kind, default: []] += $0.samples
                    if waiting.values.reduce(0, { $0 + $1.count }) >= Self.HEALTH_BATCH { try await send() }
                    return !keysMissing && !stuck.contains(kind)
                }
            }
        }
        if !keysMissing { try await send() }
        if keysMissing || run.failure != nil || !state.nights.isEmpty { return false }
        state.done = true
        try save()
        return true
    }

    /// The server cannot be reached or takes nothing now, so every other upload would fail too. Twin: Android `HealthRun.failed`.
    private static func healthFailureStops(_ error: Error) -> Bool {
        OfflinePolicy.isTransportFailure(error)
            || [401, 403, 404, 408, 428, 429, 502, 503, 504].contains((error as? ApiError)?.status ?? 0)
    }

    /// Upload one batch. False when it waits for the family's keys. An upload that is not [counted] only
    /// repeats what the window sent.
    private func uploadHealthRows(
        _ run: HealthRun, _ rows: [MeasurementCreate], keyed: Bool, keepStored: Bool = false, counted: Bool = true
    ) async throws -> Bool {
        try tokens.withLogin(run.login)
        do {
            let receipt = try await api.batchDevice(
                run.familyId,
                MeasurementBatch(source_id: run.sourceId, keep_stored: keepStored, measurements: rows),
                reportRejections: true, keyless: !keyed)
            guard counted else { return true }
            run.accepted += receipt.measurements.count
            run.skippedCloud += receipt.skipped_cloud
            run.skippedStored += receipt.skipped_stored
            run.refused += receipt.rejected.compactMap { refusal in
                rows.indices.contains(refusal.index) ? refusedHealthItem(rows[refusal.index], refusal.detail) : nil
            }
            return true
        } catch {
            if keyed, (error as? ApiError)?.status == 428 || error is VaultKeysChangedError {
                if counted { run.heldForKeys += rows.count }
                return false
            }
            // Defence in depth: the server no longer 404s a batch over a deleted source
            // (app/api/measurement.py batch_log_measurements treats an unknown-but-not-
            // foreign source as "no source"), but if this id is ever reported gone, forget
            // it so the NEXT sync recreates one instead of reusing a dead id forever.
            if (error as? ApiError)?.status == 404 { try? tokens.withLogin(run.login) { tokens.clearHealthSourceId() } }
            throw error
        }
    }

    /// Sleep sessions go up one POST per night, and each can fail on its own.
    private func sendHealthNights(_ run: HealthRun, _ found: [HcSleepSession]) async throws {
        // Import sleep sessions with their stage segments (powers the hypnogram). Dedup by
        // night_of so re-syncs don't create duplicate health_app entries.
        func asleepMinutes(_ s: HcSleepSession) -> Double? {
            deviceStageMinutes(SleepEntryOut(
                id: "", member_id: run.memberId, night_of: "",
                sleep_start: Self.isoInstant.string(from: s.start), sleep_end: Self.isoInstant.string(from: s.end),
                stages: s.stages.map {
                    SleepStage(stage: $0.stage, start: Self.isoInstant.string(from: $0.start), end: Self.isoInstant.string(from: $0.end))
                }
            ))
        }
        let tried = run.triedNights
        // The server keeps one entry per night, so of several sessions ending on one day the most
        // sleep is offered first. A session without stages counts for half its length: a similar one
        // with stages wins over it, a nap with stages does not.
        let sessions = found
            .filter { !tried.contains(isoDate($0.end, in: .current)) }
            .map { (session: $0, rank: asleepMinutes($0) ?? $0.end.timeIntervalSince($0.start) / 120) }
            .sorted { $0.rank > $1.rank }
            .map(\.session)
        if sessions.isEmpty { return }
        run.sleepFound = true
        let nights = Set(sessions.map { isoDate($0.end, in: .current) })
        run.triedNights.formUnion(nights)
        // The only duplicate check a night has on this side, so a lookup that failed is not "none
        // on the server yet": send none this time and leave them for the next sync.
        try tokens.withLogin(run.login)
        let listed: [SleepEntryOut]
        do {
            listed = try await api.sleepEntries(run.familyId, memberId: run.memberId)
        } catch {
            if Self.isCancellation(error) { throw error }
            run.sleepFailed += nights.count
            run.unsentNights.formUnion(nights)
            return
        }
        var existingNights = Set(listed.filter { $0.source == "health_app" }.map { $0.night_of })
        for s in sessions {
            let night = isoDate(s.end, in: .current)
            if existingNights.contains(night) { continue }
            // One key per night, minted before its write: any re-send of THIS request (the
            // auth refresh resend) replays its receipt. A later sync is a new attempt and
            // skips the night by the night_of read above. TWIN: Android importHealthWindow.
            let idempotencyKey = UUID().uuidString
            let stages = s.stages.isEmpty ? nil : s.stages.map {
                SleepStage(stage: $0.stage, start: Self.isoInstant.string(from: $0.start), end: Self.isoInstant.string(from: $0.end))
            }
            let asleep = asleepMinutes(s)
            try tokens.withLogin(run.login)
            let upload = try await uploadHealthItem {
                _ = try await api.createSleep(
                    run.familyId,
                    idempotencyKey: idempotencyKey,
                    SleepEntryCreate(
                        member_id: run.memberId,
                        night_of: night,
                        sleep_start: Self.isoInstant.string(from: s.start),
                        sleep_end: Self.isoInstant.string(from: s.end),
                        duration_min: asleep,
                        stages: stages,
                        source: "health_app",
                        source_app: s.originApp.map { String($0.prefix(SOURCE_APP_MAX)) },
                        duration_basis: asleep == nil ? "unknown" : "device"
                    )
                )
            }
            switch upload {
            case .stored:
                existingNights.insert(night)
                run.sleepImported += 1
            case .alreadyStored: existingNights.insert(night)
            case .skippedCloud: run.skippedCloud += 1
            case let .refused(error):
                run.sleepFailed += 1
                run.refused.append(RefusedHealthItem(what: "Sleep", day: night, reason: friendlyWriteError(error, "no reason given")))
            // The next sync sends it. Another session of that night must not take its place now.
            case .unsent: existingNights.insert(night); run.sleepFailed += 1; run.unsentNights.insert(night)
            }
        }
    }

    /// How one health-store sleep session's POST ended. Twin: Android `HealthItemUpload`.
    private enum HealthItemUpload {
        /// Created on the server by this request.
        case stored
        /// A 409: the night was already on the record (the documented case is a connector
        /// re-syncing a night the user typed in, app/api/sleep.py), so nothing new was stored. A
        /// cloud-precedence 409 is skippedCloud instead.
        case alreadyStored
        /// A connected cloud account supplies this item for this period (409 cloud_precedence).
        /// Terminal for this attempt: neither failed nor unsent.
        case skippedCloud
        /// DossierMD refused THIS item — a 4xx about its content (a night over 24 h). The same body
        /// gets the same answer on every retry, so it is reported but cannot hold the cursor: that
        /// would re-read an ever-growing window on every sync, for good.
        case refused(Error)
        /// It never got there — a transport failure, a 5xx, an appliance's or an expired session's
        /// 401/403, a timeout, a rate limit, or a 428 (this device holds no family keys right now).
        /// A later sync could still send it.
        case unsent
    }

    private func uploadHealthItem(_ send: () async throws -> Void) async throws -> HealthItemUpload {
        do {
            try await send()
            return .stored
        } catch {
            if Self.isCancellation(error) { throw error }
            guard let status = (error as? ApiError)?.status else { return .unsent }
            switch status {
            case 409:
                let body = (error as? ApiError)?.body ?? ""
                let json = try? JSONSerialization.jsonObject(with: Data(body.utf8))
                let detail = (json as? [String: Any])?["detail"] as? [String: Any]
                return (detail?["code"] as? String) == "cloud_precedence" ? .skippedCloud : .alreadyStored
            case 401, 403, 408, 428, 429: return .unsent
            case 400 ..< 500: return .refused(error)
            default: return .unsent
            }
        }
    }

    /// The caller's task was cancelled: URLSession reports it as `URLError(.cancelled)`, Swift
    /// concurrency as `CancellationError`. Neither is a failed upload.
    private static func isCancellation(_ error: Error) -> Bool {
        error is CancellationError || (error as? URLError)?.code == .cancelled
    }

    /// Convert health-store samples into `/measurements/batch` drafts — the ONE mapping, shared by
    /// the windowed [syncHealth] and the background glucose observer (Health/GlucoseObserver.swift).
    ///
    /// CGM `measured_at` is whole-minute ISO: `overwrite` matches on the EXACT timestamp, so it
    /// must match what the other CGM path posted. Non-CGM glucose retains seconds and fractions.
    /// That is also why this is one function — two copies of the mapping is
    /// two chances for the two paths to disagree about a timestamp they must agree on.
    ///
    /// A day's total grows, so every sync replaces it; other readings follow [overwrite]. Exact
    /// same-writer duplicates collapse; same-writer corrections reach server validation before merging.
    /// The server treats device + health_app as one phone writer family keyed by source_app,
    /// preserving other writers and manual readings at the same timestamp. Twin: Android syncHealth.
    ///
    /// Pure, so it is unit-testable without a device.
    static func buildHealthDrafts(
        samples: [HcSample],
        memberId: String,
        overwrite: Bool
    ) -> [MeasurementCreate] {
        let drafts = samples.map { sample in
            let cgm = sample.metricType == "blood_glucose" && sample.isCgm
            let at = cgm ? HealthKitManager.glucoseMinute(sample.measuredAt) : sample.measuredAt
            let fractionalGlucose = sample.metricType == "blood_glucose" && !cgm &&
                at.timeIntervalSince1970 != floor(at.timeIntervalSince1970)
            let stamp = (fractionalGlucose ? isoInstantFractional : isoInstant).string(from: at)
            return MeasurementCreate(
                member_id: memberId,
                metric_type: sample.metricType,
                value: sample.value,
                value2: sample.value2,
                unit: sample.unit,
                measured_at: stamp,
                source: "health_app",
                // The originating app under the health store (Fitbit / …), for per-reading
                // provenance. Nil for aggregated daily totals (no single origin).
                source_app: sample.originApp.map { String($0.prefix(SOURCE_APP_MAX)) },
                custom_metric: sample.customMetric,
                overwrite: overwrite || sample.totalDay != nil,
                total_day: sample.totalDay
            )
        }
        var seen: Set<MeasurementCreate> = []
        return drafts.filter { seen.insert($0).inserted }
    }

    /// Reuse this device's registered health-store source, or create one once.
    ///
    /// A failed lookup throws: read as "no source yet" it registered a SECOND one.
    /// Twin: Android `ensureSource`.
    private func ensureSource(_ familyId: String, _ memberId: String, _ login: Int) async throws -> String {
        try tokens.withLogin(login)
        if let id = tokens.healthSourceId() { return id }
        let existing = try await api.healthSources(familyId, memberId: memberId)
            .first { $0.kind == "apple_health" }
        let id: String
        if let existing {
            id = existing.id
        } else {
            try tokens.withLogin(login)
            id = try await api.registerHealthSource(
                familyId,
                HealthSourceCreate(
                    member_id: memberId,
                    kind: "apple_health",
                    label: "iOS · HealthKit"
                )
            ).id
        }
        // Throws if the person signed out meanwhile, so nothing is stored or sent for the next login.
        try tokens.withLogin(login) {
            tokens.setHealthSourceId(id)
        }
        return id
    }

    /// Post readings the background HealthKit observer just saw (Health/GlucoseObserver.swift),
    /// through the SAME `/measurements/batch` seam and the SAME registered Apple Health source
    /// [syncHealth] uses.
    ///
    /// Sharing the source id keeps the source's reading count / last-synced stamp, which the Apple
    /// Health card shows, honest.
    ///
    /// Deliberately does NOT advance the sync cursor: this covers ONE metric, and moving the
    /// cursor would make the next windowed sync skip everything else in the same window.
    func ingestHealthKitReadings(
        _ familyId: String,
        _ memberId: String,
        _ drafts: [MeasurementCreate]
    ) async throws -> Int {
        guard !drafts.isEmpty else { return 0 }
        let login = tokens.loginGeneration()
        let sourceId = try await ensureSource(familyId, memberId, login)
        for chunk in drafts.chunked(2000) {
            try tokens.withLogin(login)
            do {
                _ = try await api.batch(familyId, MeasurementBatch(source_id: sourceId, measurements: chunk))
            } catch {
                // Defence in depth — see syncHealth's batch call for the full rationale.
                if (error as? ApiError)?.status == 404 { try? tokens.withLogin(login) { tokens.clearHealthSourceId() } }
                throw error
            }
        }
        return drafts.count
    }

    // --- On-device CGM (LibreView) sync -------------------------------------------------------
    // The pull runs here on the device (its own IP); the LibreView password stays sealed in the
    // Keychain ([CgmCredentialStore]) and never reaches this server. Readings flow through the same
    // /measurements/batch seam as HealthKit. This is the only LibreView live path.

    private struct NoReadingStoredError: Error {}

    private struct IngestOutcome {
        let created: Int
        let maxMillis: Int64?
    }

    private func ingestGlucose(
        _ familyId: String,
        _ memberId: String,
        _ readings: [GlucoseReading],
        _ watermark: Int64?,
        _ login: Int
    ) async throws -> IngestOutcome {
        let drafts = buildGlucoseDrafts(readings: readings, memberId: memberId, watermark: watermark)
        if drafts.isEmpty { return IngestOutcome(created: 0, maxMillis: nil) }
        let sourceId = try await ensureCgmSource(familyId, memberId, login)
        var stored: [MeasurementCreate] = []
        for chunk in drafts.chunked(2000) {
            try tokens.withLogin(login)
            let receipt: MeasurementBatchOut
            do {
                receipt = try await api.batchDevice(familyId, MeasurementBatch(source: "device", source_id: sourceId, measurements: chunk))
            } catch {
                // Defence in depth — see syncHealth's batch call for the full rationale.
                if (error as? ApiError)?.status == 404 { try? tokens.withLogin(login) { tokens.clearCgmSourceId() } }
                throw error
            }
            // The server answers 200 even when it leaves every row out, for a person who is not in
            // this family for one. Only what it has counts as sent. TWIN: Android ingestGlucose.
            guard receipt.skipped_invalid < chunk.count else { throw NoReadingStoredError() }
            let refused = Set(receipt.rejected.map(\.index))
            stored += chunk.enumerated().filter { !refused.contains($0.offset) }.map(\.element)
        }
        let maxMillis = stored
            .compactMap { $0.measured_at.flatMap { Self.parseInstant($0) } }
            .map { Int64($0.timeIntervalSince1970 * 1000) }
            .max()
        return IngestOutcome(created: stored.count, maxMillis: maxMillis)
    }

    /// Connect this device to LibreView: validate the credentials with a live pull, and ONLY on
    /// success seal + persist them (so bad credentials are never stored and no background task
    /// hammers LibreLinkUp with them). Runs an initial sync in the same step.
    func connectCgm(
        session: Session,
        memberId: String,
        email: String,
        password: String,
        region: String?
    ) async throws -> CgmSyncResult {
        guard let store = cgmCreds else { return CgmSyncResult(created: 0, error: "CGM storage unavailable") }
        let login = tokens.loginGeneration()
        let familyId = session.activeFamilyId
        // 1. Validate the credentials with a live login+pull. A LibreView-side failure (bad login,
        //    no follower) throws HERE, before anything is persisted — so bad creds are never stored.
        let pull: GlucosePull
        do {
            pull = try await libre.fetchGlucose(email: email, password: password, region: region)
        } catch let e as LibreLinkUpException {
            return CgmSyncResult(created: 0, error: e.message)
        }
        // 2. Credentials are good — persist the connection (sealed creds + member + resolved region
        //    + the one followed patient it imports, so another patient can never land here later).
        guard let sealed = store.seal(CgmCredentials(email: email, password: password)) else {
            return CgmSyncResult(created: 0, error: "CGM storage unavailable")
        }
        //    Throws if the person signed out during the pull: the next login must not hold them.
        try tokens.withLogin(login) {
            tokens.saveCgmConnection(sealed, pull.region ?? region, memberId, pull.patientId)
        }
        // 3. Initial ingest. A failure HERE is our own backend/network (not the credentials), so it's
        //    SOFT: the connection stays (error==nil so the caller schedules the background refresh +
        //    shows "Connected"), the error is recorded, and the periodic sync retries — mirroring how
        //    the server-pull connector saves the row and reflects the sync outcome in its status. This
        //    avoids the inconsistent "connected but no worker, told it failed" state.
        do {
            let outcome = try await ingestGlucose(familyId, memberId, pull.readings, nil, login)
            // Only for the login this began under: another's watermark would skip their readings.
            try tokens.withLogin(login) {
                if let maxMillis = outcome.maxMillis { tokens.setCgmWatermark(maxMillis) }
                tokens.addCgmReadingCount(outcome.created)
                tokens.setCgmLastSync(Self.isoInstant.string(from: Date()))
                tokens.setCgmLastError(nil)
            }
            return CgmSyncResult(created: outcome.created, error: nil)
        } catch {
            try? tokens.withLogin(login) {
                tokens.setCgmLastError("Connected, but the first sync didn't complete — it'll retry.")
            }
            return CgmSyncResult(created: 0, error: nil) // connection established; not a hard failure
        }
    }

    /// Pull new glucose since the watermark and push it. Swallows its own errors onto the stored
    /// status (called from the background refresh + a manual "Sync now"), never throws.
    /// `login` is for a caller whose work began earlier, before its own first request.
    func syncCgm(_ session: Session, login: Int? = nil) async -> CgmSyncResult {
        guard let store = cgmCreds else { return CgmSyncResult(created: 0, error: "CGM storage unavailable") }
        let login = login ?? tokens.loginGeneration()
        guard (try? tokens.withLogin(login)) != nil else { return CgmSyncResult(created: 0, error: "Not connected") }
        let familyId = session.activeFamilyId
        guard let memberId = tokens.cgmMemberId() else { return CgmSyncResult(created: 0, error: "Not connected") }
        guard let sealed = tokens.cgmSealedCreds() else { return CgmSyncResult(created: 0, error: "Not connected") }
        guard let creds = store.open(sealed) else {
            let m = "Stored LibreView credentials are unreadable — reconnect."
            try? tokens.withLogin(login) { tokens.setCgmLastError(m) }
            return CgmSyncResult(created: 0, error: m)
        }
        let pinned = tokens.cgmPatientId()
        let pull: GlucosePull
        do {
            pull = try await libre.fetchGlucose(
                email: creds.email, password: creds.password, region: tokens.cgmRegion(), patientId: pinned
            )
        } catch let e as LibreLinkUpException {
            try? tokens.withLogin(login) { tokens.setCgmLastError(e.message) }
            return CgmSyncResult(created: 0, error: e.message)
        } catch {
            try? tokens.withLogin(login) { tokens.setCgmLastError("Sync failed") }
            return CgmSyncResult(created: 0, error: "Sync failed")
        }
        // Signed out during the pull: nothing here is the next login's to store or send.
        guard (try? tokens.withLogin(login) {
            tokens.setCgmRegion(pull.region)
            // A connection made before patients were pinned pins on its first unambiguous sync.
            // Only if this is still the same, unpinned connection: a reconnect during the pull owns the pin.
            if pinned == nil, tokens.cgmPatientId() == nil, tokens.cgmSealedCreds() == sealed {
                tokens.setCgmPatientId(pull.patientId)
            }
        }) != nil else { return CgmSyncResult(created: 0, error: "Sync failed") }
        do {
            let outcome = try await ingestGlucose(familyId, memberId, pull.readings, tokens.cgmWatermark(), login)
            // Only for the login this began under: another's watermark would skip their readings.
            try tokens.withLogin(login) {
                if let maxMillis = outcome.maxMillis { tokens.setCgmWatermark(maxMillis) }
                tokens.addCgmReadingCount(outcome.created)
                tokens.setCgmLastSync(Self.isoInstant.string(from: Date()))
                tokens.setCgmLastError(nil)
            }
            return CgmSyncResult(created: outcome.created, error: nil)
        } catch {
            try? tokens.withLogin(login) { tokens.setCgmLastError("Could not save readings") }
            return CgmSyncResult(created: 0, error: "Could not save readings")
        }
    }

    func disconnectCgm() {
        tokens.clearCgm()
    }

    func cgmStatus() -> CgmStatus? {
        guard tokens.cgmConnected() else { return nil }
        return CgmStatus(
            memberId: tokens.cgmMemberId(),
            lastSync: tokens.cgmLastSync(),
            lastError: tokens.cgmLastError(),
            readingCount: tokens.cgmReadingCount()
        )
    }

    /// Reuse this device's registered CGM source, or create one once (kind="device").
    private func ensureCgmSource(_ familyId: String, _ memberId: String, _ login: Int) async throws -> String {
        try tokens.withLogin(login)
        if let id = tokens.cgmSourceId() { return id }
        let existing = ((try? await api.healthSources(familyId, memberId: memberId)) ?? [])
            .first { $0.kind == "device" && $0.label == Self.CGM_SOURCE_LABEL }
        let id: String
        if let existing {
            id = existing.id
        } else {
            try tokens.withLogin(login)
            id = try await api.registerHealthSource(
                familyId,
                HealthSourceCreate(member_id: memberId, kind: "device", label: Self.CGM_SOURCE_LABEL)
            ).id
        }
        try tokens.withLogin(login) { tokens.setCgmSourceId(id) }
        return id
    }

    /// Stream an assistant answer: emits each SSE frame (token/done/error) from the API's
    /// `/assistant/chat/stream`. (Kotlin returns a Flow; the Swift twin is an
    /// AsyncThrowingStream — consume with `for try await event in …`.)
    func assistantStream(_ familyId: String, _ body: AssistantChatRequest) -> AsyncThrowingStream<AssistantStreamEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task { [api] in
                do {
                    let bytes = try await api.assistantChatStream(familyId, body)
                    let decoder = JSONDecoder()
                    for try await line in bytes.lines {
                        guard line.hasPrefix("data:") else { continue }
                        let json = String(line.dropFirst("data:".count)).trimmingCharacters(in: .whitespaces)
                        guard !json.isEmpty, let data = json.data(using: .utf8) else { continue }
                        if let event = try? decoder.decode(AssistantStreamEvent.self, from: data) {
                            continuation.yield(event)
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}

fileprivate extension Array {
    /// Kotlin `chunked(size)` parity.
    func chunked(_ size: Int) -> [[Element]] {
        guard size > 0, !isEmpty else { return isEmpty ? [] : [self] }
        return stride(from: 0, to: count, by: size).map { Array(self[$0 ..< Swift.min($0 + size, count)]) }
    }
}

// Twins: Android ui/DateFormat.kt adapter ↔ web AuthProvider; DTO-free formatter stays Foundation-only.
func accountFormatPreferences(_ me: Me) -> AccountFormatPreferences {
    AccountFormatPreferences(country: me.country, date_style: me.date_style, time_style: me.time_style, timezone: me.timezone)
}
