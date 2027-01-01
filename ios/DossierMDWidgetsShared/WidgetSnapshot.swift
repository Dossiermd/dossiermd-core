import Foundation

// Port of android `app/…/widget/WidgetData.kt`. The schema is a THREE-way contract now — the
// Android widgets, the Wear payload and these iOS widgets all render the same shape — so a field
// added here needs its Kotlin twin in the same unit of work.
//
// Same architecture as Android, for the same reason: the widget extension is a separate process
// with no session, no Keychain access to the token and no way to prompt for Face ID. The APP
// fetches through the normal authenticated API and writes ONE JSON blob into the shared App Group
// container; the extension only ever reads that blob. Nothing here touches the network.
//
// The blob is PLAINTEXT health data in the group container (the Android snapshot has the same
// property — see CLAUDE.md "glanceable surfaces"). It is wiped on logout and on duress. Keep what
// goes in it to what a glanceable surface actually needs.

/// The App Group both targets share. Must match the `com.apple.security.application-groups`
/// entitlement on the app AND the widget extension, or the extension silently reads nothing.
public let dossierAppGroup = "group.com.dossiermd.app"

/// One row a list-style widget shows.
///
/// `tone` is a KEY ("sage" / "ochre" / "clay" / "plum" / "steel" / "primary"), never a colour: the
/// snapshot is written once and read under whichever appearance the widget renders in, so baking
/// in a resolved colour would give a light-mode value to a dark widget.
public struct WidgetItem: Codable, Equatable {
    public var title: String
    public var sub: String
    public var time: String
    public var tone: String
    public var mark: String
    public var done: Bool

    public init(
        title: String, sub: String, time: String = "", tone: String = "",
        mark: String = "", done: Bool = false
    ) {
        self.title = title
        self.sub = sub
        self.time = time
        self.tone = tone
        self.mark = mark
        self.done = done
    }
}

/// Daily readiness, straight off `computeReadiness` (UI/Readiness.swift).
public struct ReadinessSnap: Codable, Equatable {
    public var score: Int
    public var band: String
    public var headline: String
    public init(score: Int, band: String, headline: String) {
        self.score = score
        self.band = band
        self.headline = headline
    }
}

/// Doses taken vs targeted today, summed across the active regimen.
public struct DosesSnap: Codable, Equatable {
    public var taken: Int
    public var target: Int
    public init(taken: Int, target: Int) {
        self.taken = taken
        self.target = target
    }
}

/// Today's hydration. Stored in ml like everywhere else; `display` is pre-rendered by the app
/// because the ml↔fl-oz choice is the family's `nutrition_units` setting and the extension has no
/// session to look it up with. `targetMl == 0` means no goal — the ring then fills against a soft
/// 2 L reference and shows no percentage, matching the app's rule that the reference is a gauge.
public struct WaterSnap: Codable, Equatable {
    public var loggedMl: Int
    public var targetMl: Int
    public var display: String
    public var unit: String
    public var quickAddMl: Int
    public var quickAddLabel: String

    public init(
        loggedMl: Int, targetMl: Int, display: String, unit: String,
        quickAddMl: Int, quickAddLabel: String
    ) {
        self.loggedMl = loggedMl
        self.targetMl = targetMl
        self.display = display
        self.unit = unit
        self.quickAddMl = quickAddMl
        self.quickAddLabel = quickAddLabel
    }
}

/// One row of the tap-to-tick medication checklist. `id` is what the App Intent logs against.
///
/// `dosesToday` / `perDay` are the server's `doses_today` / `target_per_day` (nil for a regimen with
/// no daily target), so a widget tap can be counted in locally (`withDoseLogged`) without guessing:
/// one tap does not finish a twice-daily dose, unless the other was skipped (`skippedToday`). Optional, so a row cached before they existed still
/// decodes — as progress unknown, and then nothing is guessed. Twin: Kotlin `MedSnap`.
public struct MedSnap: Codable, Equatable {
    public var id: String
    public var time: String
    public var name: String
    public var taken: Bool
    public var dosesToday: Int?
    public var perDay: Int?
    public var skippedToday: Int?
    public init(id: String, time: String, name: String, taken: Bool, dosesToday: Int? = nil, perDay: Int? = nil, skippedToday: Int? = nil) {
        self.id = id
        self.time = time
        self.name = name
        self.taken = taken
        self.dosesToday = dosesToday
        self.perDay = perDay
        self.skippedToday = skippedToday
    }
}

/// One metric on the vitals surfaces. `bandLow`/`bandHigh` are nil for metrics we deliberately do
/// not band (HRV, VO₂ max) — the sparkline then draws without a band rather than inventing one,
/// the same call `metricNormalRange` makes in the app.
public struct VitalSnap: Codable, Equatable {
    public var key: String
    public var label: String
    public var value: String
    public var unit: String
    public var delta: String
    public var deltaTone: String
    public var status: String
    public var tone: String
    public var series: [Double]
    public var bandLow: Double?
    public var bandHigh: Double?
    public var target: Double?
    public var latest: Double?

    public init(
        key: String, label: String, value: String, unit: String, delta: String,
        deltaTone: String, status: String, tone: String, series: [Double],
        bandLow: Double? = nil, bandHigh: Double? = nil, target: Double? = nil,
        latest: Double? = nil
    ) {
        self.key = key
        self.label = label
        self.value = value
        self.unit = unit
        self.delta = delta
        self.deltaTone = deltaTone
        self.status = status
        self.tone = tone
        self.series = series
        self.bandLow = bandLow
        self.bandHigh = bandHigh
        self.target = target
        self.latest = latest
    }
}

/// For the widgets, where every character counts. TWIN: Android ui/PrivateOmitted.kt
/// `PRIVATE_OMITTED_SHORT`.
public let PRIVATE_OMITTED_SHORT = "Private entries left out."

/// Everything the widgets render.
///
/// Every property is optional or defaulted and decoding is lenient (see `WidgetSnapshotStore`), so
/// a blob written by an older build still renders — the cached snapshot outlives an app update and
/// the first render after upgrading must not be an error tile.
public struct WidgetSnapshot: Codable, Equatable {
    /// App-lock policy, published by the app. Missing state is no proof of unlock.
    /// Twin: Android TokenStore.lockDueAtMs + widget/WidgetData.kt `widgetMode`.
    public var lockArmed: Bool?
    public var hasSession: Bool?
    public var lockDueAtMs: Int64?
    public var lockDeadline: AppLockDeadline?
    /// Extension-only foreground proof. App-side writes must never consult this lease.
    public var foregroundLease: AppLockDeadline?
    public var sessionGeneration: String?
    public var events: [WidgetItem] = []
    public var reminders: [WidgetItem] = []
    public var measurements: [WidgetItem] = []
    public var eventsTotal: Int = 0
    public var remindersTotal: Int = 0
    public var measurementsTotal: Int = 0
    public var readiness: ReadinessSnap?
    public var doses: DosesSnap?
    /// The day's agenda — appointments and reminders interleaved, in time order.
    public var agenda: [WidgetItem] = []
    public var water: WaterSnap?
    public var meds: [MedSnap] = []
    public var vitals: [VitalSnap] = []
    public var adherencePct: Int?
    /// The family the quick actions write to, and the person they write for.
    public var familyId: String = ""
    public var memberId: String = ""
    /// The next thing due today — clock time and title.
    ///
    /// Stored rather than recomputed so a FAST refresh (which doesn't refetch the event list) can
    /// still render the next-item surfaces. Without it they would blank on every fast refresh,
    /// which at CGM cadence means every few minutes. Twin: Kotlin `nextTime`/`nextTitle`.
    public var nextTime: String = ""
    public var nextTitle: String = ""
    /// Appearance, carried so the widget matches the app's own accent + high-contrast choice
    /// rather than defaulting — the extension can't read the app's in-memory `ThemeSettings`.
    public var accent: String = "TEAL"
    public var highContrast: Bool = false
    /// When the day's figures — readiness, doses, meds, agenda, the next item — were fetched, as
    /// epoch ms; nil when unknown. Written by the full rebuild only.
    ///
    /// The snapshot outlives the network: a phone that cannot reach DossierMD stops rebuilding, and
    /// the cached blob goes on being rendered as it stands. These stamps are how [wearDeadlines]
    /// tells a figure fetched a minute ago from yesterday's.
    ///
    /// The five stamps are OPTIONAL, not defaulted: synthesized `Decodable` ignores a property's
    /// default and fails on a missing key, and `WidgetSnapshotStore.read()` turns that failure into
    /// an EMPTY snapshot — so a defaulted field would blank every widget on the first render after
    /// an upgrade. Twin: Kotlin `WidgetSnapshot.syncedAt` & co. (0 there means what nil means here).
    public var syncedAt: Int64?
    /// When the reading-derived slices (measurements, vitals, water) were fetched — the fast path
    /// refreshes these without touching [syncedAt]. nil when unknown, or when that read failed.
    public var readingsSyncedAt: Int64?
    /// When the reading the latest-reading surfaces show was TAKEN — not synced — and its metric
    /// type: a glucose goes stale in minutes, a weight does not. nil when unknown.
    ///
    /// On iOS those surfaces are the Vitals widget's accessory families (the lock screen and a
    /// paired Apple Watch), which show `vitals.first` — the newest series other than hydration — so
    /// this is that reading's stamp. Android's wrist shows the head of `measurements` instead;
    /// iOS draws no measurements list at all.
    public var latestReadingAt: Int64?
    public var latestReadingMetric: String?
    /// [latestReadingAt] as a time of day in the account's zone and format, for [staleReadingNote].
    public var latestReadingTime: String?
    /// The zone the day's figures were built in, as an IANA id — so every reader ends "today" at
    /// the midnight the figures were computed against, including the extension, which cannot read
    /// the account zone. nil in a snapshot cached before it existed; the reader's zone then stands in.
    public var zone: String?
    /// This phone lacks the private key and the medications it read were short of the private ones
    /// (`PrivateOmitted`): there is then no tally (`doses`, `adherencePct`), which would call a day
    /// done that isn't. `eventsLeftOut` is the same for the events: an empty list then says so, not
    /// that nothing is due. Optional like the stamps above. Twin: Kotlin `WidgetSnapshot.medsLeftOut`.
    public var medsLeftOut: Bool?
    public var eventsLeftOut: Bool?

    public init() {}

    /// The snapshot without anything a measurement POLICY decided. Each vital keeps
    /// its facts (value, unit, sparkline, latest) and loses its status, band, target and summary
    /// delta — used when the saved summaries those came from are retired (a reading, target, record
    /// or roster change), until the next refresh asks the server again. A unit-review
    /// "unavailable" status is a fact about the reading, not a policy, and stays.
    /// TWIN: Android WidgetSnapshot.withoutPolicyStatus().
    public func withoutPolicyStatus() -> WidgetSnapshot {
        var out = self
        out.vitals = vitals.map { vital in
            var v = vital
            if v.status != "unavailable" { v.status = "" }
            v.delta = ""; v.deltaTone = "muted"
            v.bandLow = nil; v.bandHigh = nil; v.target = nil
            return v
        }
        return out
    }
}

/// Epoch milliseconds — the unit every stamp above is in (the Kotlin twin's `System.currentTimeMillis()`).
public func widgetEpochMs(_ date: Date) -> Int64 {
    Int64((date.timeIntervalSince1970 * 1000).rounded(.down))
}

// MARK: - Freshness. Twin: Kotlin `wearDeadlines` / `widgetFreshness` in
// android `app/…/widget/WidgetData.kt` — keep the rules identical, so a figure a watch face hides is
// hidden on the same instant on both platforms.

/// The metric type a CGM reports — the one reading [GLUCOSE_FRESH_MS] applies to.
public let GLUCOSE_METRIC = "blood_glucose"

/// How long a glucose reading may stand on a glanceable surface as the wearer's glucose: 30 minutes.
///
/// A CGM samples every 1-5 minutes and glucose can move several mmol/L in half an hour, so an older
/// reading no longer describes the wearer — and glucose is the one figure here people act on (a
/// correction dose, a snack). 30 minutes is also Nightscout's default "urgent stale" threshold. A
/// fingerstick glucose is held to the same rule on purpose: the slot shows no time, so a reading
/// from breakfast would read as current at teatime.
public let GLUCOSE_FRESH_MS: Int64 = 30 * 60_000

/// The instant each figure stops being true — epoch ms, the FIRST stale instant — or nil when its
/// age is unknown, which is treated as already stale.
public struct WearDeadlines: Equatable {
    public var readiness: Int64?
    public var doses: Int64?
    public var nextItem: Int64?
    public var water: Int64?
    public var latestReading: Int64?

    public init(readiness: Int64?, doses: Int64?, nextItem: Int64?, water: Int64?, latestReading: Int64?) {
        self.readiness = readiness
        self.doses = doses
        self.nextItem = nextItem
        self.water = water
        self.latestReading = latestReading
    }
}

/// The single place that decides how long each figure stays true. On iOS the "wrist" is the
/// accessory families — the lock screen and a paired Apple Watch's complications — and a slot there
/// has no room for "as of yesterday", so a figure past its deadline is not shown at all: a wrong
/// number on a wrist is worse than an empty slot.
///
///  - **A daily figure is true for the day it was built on**, and not after that day's midnight:
///    today's doses, hydration, readiness and the next thing due all describe ONE day, and its
///    midnight is taken in the zone the rebuild built them in ([WidgetSnapshot.zone]). [zone], the
///    reader's own, stands in only for a snapshot cached before it recorded one.
///  - **The latest reading is aged by when it was TAKEN**, not when it was synced — a sync a minute
///    ago can carry a reading from this morning. A glucose stands for [GLUCOSE_FRESH_MS]; any other
///    reading for the rest of the day it was taken on, since the slot shows no date.
///  - **A figure with no stamp has no deadline.** A snapshot cached by a build that predates the
///    stamps, or a read that failed, vouches for nothing.
public func wearDeadlines(_ snapshot: WidgetSnapshot, zone: TimeZone) -> WearDeadlines {
    let built = builtZone(snapshot, zone)
    let endOfBuildDay = endOfDay(snapshot.syncedAt, built)
    let latestReading: Int64?
    if let at = snapshot.latestReadingAt, at > 0 {
        latestReading = snapshot.latestReadingMetric == GLUCOSE_METRIC ? at + GLUCOSE_FRESH_MS : endOfDay(at, built)
    } else {
        latestReading = nil
    }
    return WearDeadlines(
        readiness: endOfBuildDay,
        doses: endOfBuildDay,
        nextItem: endOfBuildDay,
        water: endOfDay(snapshot.readingsSyncedAt, built),
        latestReading: latestReading
    )
}

/// The zone [snapshot]'s day was built in, or [zone] when it names none.
private func builtZone(_ snapshot: WidgetSnapshot, _ zone: TimeZone) -> TimeZone {
    snapshot.zone.flatMap { $0.isEmpty ? nil : TimeZone(identifier: $0) } ?? zone
}

/// The midnight that ends the day [stampMs] fell on in [zone], or nil for an unknown stamp.
private func endOfDay(_ stampMs: Int64?, _ zone: TimeZone) -> Int64? {
    guard let stampMs, stampMs > 0 else { return nil }
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = zone
    let day = calendar.startOfDay(for: Date(timeIntervalSince1970: Double(stampMs) / 1000))
    // startOfDay again: where a DST change skips midnight, the next day starts at 01:00.
    guard let next = calendar.date(byAdding: .day, value: 1, to: day) else { return nil }
    return widgetEpochMs(calendar.startOfDay(for: next))
}

/// Which of the snapshot's time-bound figures a HOME-SCREEN widget may still present as current —
/// decided by the same deadlines as the accessory families ([wearDeadlines]), so the two never
/// disagree about which figures are today's.
///
/// [day] governs readiness, the dose tally and checklist, and the day plan; [water] the hydration
/// total. WidgetKit renders only the entries it was given, and a phone that cannot reach DossierMD
/// stops rebuilding, so without this the Meds widget went on showing yesterday's "✓" rows and
/// "1/1" the next morning — which reads as today's dose already taken.
public struct WidgetFreshness: Equatable {
    public var day: Bool
    public var water: Bool
    public init(day: Bool, water: Bool) {
        self.day = day
        self.water = water
    }
}

public func widgetFreshness(_ snapshot: WidgetSnapshot, nowMs: Int64, zone: TimeZone) -> WidgetFreshness {
    let deadlines = wearDeadlines(snapshot, zone: zone)
    return WidgetFreshness(day: standsAt(deadlines.doses, nowMs), water: standsAt(deadlines.water, nowMs))
}

/// The latest reading may still be shown at [nowMs] — the accessory families' Vitals slot.
public func latestReadingFresh(_ snapshot: WidgetSnapshot, nowMs: Int64, zone: TimeZone) -> Bool {
    standsAt(wearDeadlines(snapshot, zone: zone).latestReading, nowMs)
}

/// What the Vitals widget says of a head reading whose day has passed. Twin: Kotlin `NO_RECENT_READING`.
public let NO_RECENT_READING = "No recent reading"

/// What the home-screen Vitals widget says beside its head figure when that figure may no longer
/// stand as the current reading, or nil when it may: when it was taken if that was today, else
/// [NO_RECENT_READING]. The head figure is always the snapshot's latest reading here.
/// Twin: Kotlin `staleReadingNote`.
public func staleReadingNote(_ snapshot: WidgetSnapshot, nowMs: Int64, zone: TimeZone) -> String? {
    if latestReadingFresh(snapshot, nowMs: nowMs, zone: zone) { return nil }
    guard let at = snapshot.latestReadingAt, let time = snapshot.latestReadingTime else { return NO_RECENT_READING }
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = builtZone(snapshot, zone)
    let sameDay = calendar.isDate(Date(timeIntervalSince1970: Double(at) / 1000),
                                  inSameDayAs: Date(timeIntervalSince1970: Double(nowMs) / 1000))
    return sameDay ? "at \(time)" : NO_RECENT_READING
}

/// Whether a widget is being drawn on a locked surface: the accessory families are the lock
/// screen's and the watch's, and a home-screen family loses its background in StandBy and on the
/// iPad Lock Screen. A tinted Home Screen may take the background away too, but draws accented.
public func widgetOnLockScreen(accessory: Bool, showsBackground: Bool, accented: Bool) -> Bool {
    accessory || (!showsBackground && !accented)
}

/// The next instant after [nowMs] at which [widgetFreshness] changes, or nil when nothing the
/// home-screen widgets show will go stale by time alone. Twin: Kotlin `nextWidgetDeadline`.
public func nextWidgetDeadline(_ snapshot: WidgetSnapshot, nowMs: Int64, zone: TimeZone) -> Int64? {
    let deadlines = wearDeadlines(snapshot, zone: zone)
    return [deadlines.doses, deadlines.water].compactMap { $0 }.filter { $0 > nowMs }.min()
}

/// Every future instant at which a widget must render again: [nextWidgetDeadline]'s figures plus
/// the latest reading, which iOS shows on the accessory families (Android's watch empties that slot
/// on its own clock from the payload's `until`). Ascending, no repeats.
///
/// WidgetKit takes a whole timeline up front and the extension cannot schedule work, so where
/// Android arms one deadline render at a time these become timeline entries — without them the
/// render-time check had nothing to run it until the app next reloaded the timelines, which an
/// offline phone never does.
public func widgetTimelineDeadlines(_ snapshot: WidgetSnapshot, nowMs: Int64, zone: TimeZone) -> [Int64] {
    let deadlines = wearDeadlines(snapshot, zone: zone)
    // [staleReadingNote] names a glucose's time only until the day it was taken ends.
    let latestDayEnd = endOfDay(snapshot.latestReadingAt, builtZone(snapshot, zone))
    return Array(Set([deadlines.doses, deadlines.water, deadlines.latestReading, latestDayEnd,
                      snapshot.lockArmed == true ? snapshot.lockDueAtMs : nil,
                      snapshot.lockArmed == true ? snapshot.lockDeadline?.wallDueAtMs : nil,
                      snapshot.lockArmed == true ? snapshot.foregroundLease?.wallDueAtMs : nil]
        .compactMap { $0 }.filter { $0 > nowMs }))
        .sorted()
}

/// A figure may be shown at [nowMs]: it is dated, and its [deadline] has not arrived.
private func standsAt(_ deadline: Int64?, _ nowMs: Int64) -> Bool {
    guard let deadline else { return false }
    return nowMs < deadline
}

public extension WidgetSnapshot {
    /// Every reading-derived figure, with its stamps, from [other].
    mutating func takeReadings(from other: WidgetSnapshot) {
        measurements = other.measurements
        measurementsTotal = other.measurementsTotal
        vitals = other.vitals
        water = other.water
        readingsSyncedAt = other.readingsSyncedAt
        latestReadingAt = other.latestReadingAt
        latestReadingMetric = other.latestReadingMetric
        latestReadingTime = other.latestReadingTime
    }

    /// Whether the app lock is shut, as far as the extension can tell. It cannot read a live token,
    /// so an armed persisted session requires clock/boot proof. Android can trust a live in-process
    /// token without a record (widget/WidgetData.kt).
    func isLockShut(at nowMs: Int64, clock: LockClock = .now()) -> Bool {
        let record = lockDeadline ?? foregroundLease
        if (lockArmed ?? true) && record == nil { return true }
        return appLockShut(lockArmed: lockArmed ?? true, hasSession: hasSession ?? false,
                           lockDueAtMs: lockDueAtMs ?? record?.wallDueAtMs, nowMs: nowMs,
                           lockDeadline: record, clock: clock)
    }

    /// The home screen keeps the last values while the app lock is shut; the lock screen and the
    /// watch hide them. Until the app has published a lock policy, nothing is shown anywhere.
    func mode(at nowMs: Int64, onLockScreen: Bool, clock: LockClock = .now()) -> WidgetMode {
        lockArmed == nil || (onLockScreen && isLockShut(at: nowMs, clock: clock)) ? .LOCKED : .FULL
    }

    func canWrite(at nowMs: Int64, clock: LockClock = .now()) -> Bool {
        hasSession == true && !isLockShut(at: nowMs, clock: clock)
    }

    /// The app holds the live token; Instant's extension lease must not disable in-app work.
    /// Only the real background deadline and live session govern the drain and Taken action.
    func appCanWrite(lockArmed: Bool, hasSession: Bool, clock: LockClock = .now()) -> Bool {
        canWriteFromWidget(lockArmed: lockArmed, hasSession: hasSession,
                           lockDueAtMs: lockDueAtMs, nowMs: clock.wallMs, lockDeadline: lockDeadline, clock: clock)
    }

    /// This snapshot with one more dose of [supplementId] counted in — the optimistic bump a widget
    /// tap leaves on the tile until the app's next rebuild replaces it with the server's figure.
    ///
    /// Counted as the rebuild counts it, from the row's own `dosesToday` / `perDay`: the row is
    /// ticked off only when this was its last dose due today (the others taken or skipped), and the tally moves only for a regimen
    /// with a daily target. A row whose progress is unknown is left as it is — ticking it off on a
    /// guess showed a twice-daily dose as done after the first. Twin: Kotlin `withDoseLogged`
    /// (android/…/widget/WidgetData.kt).
    func withDoseLogged(_ supplementId: String) -> WidgetSnapshot {
        guard let i = meds.firstIndex(where: { $0.id == supplementId }),
              let before = meds[i].dosesToday else { return self }
        var out = self
        let perDay = meds[i].perDay
        out.meds[i].dosesToday = before + 1
        out.meds[i].taken = before + 1 + (meds[i].skippedToday ?? 0) >= (perDay ?? 1)
        if var doses = out.doses, before < (perDay ?? 0) {
            doses.taken += 1
            out.doses = doses
        }
        return out
    }
}

/// App-side twin: android/app/…/widget/WidgetData.kt. A live token permits foreground work
/// without a deadline. iOS extension callers must use WidgetSnapshot.mode/isLockShut/canWrite for
/// lease proof.
public enum WidgetMode { case LOCKED, REDACTED, FULL }

public func appLockDueAt(backgroundedAtMs: Int64, timeoutMinutes: Int) -> Int64 {
    backgroundedAtMs + Int64(max(0, timeoutMinutes)) * 60_000
}

public func widgetMode(
    lockArmed: Bool, hasSession: Bool, onKeyguard: Bool, lockScreenDetail: Bool,
    lockDueAtMs: Int64? = nil, nowMs: Int64 = widgetEpochMs(Date()),
    lockDeadline: AppLockDeadline? = nil, clock: LockClock? = nil
) -> WidgetMode {
    if onKeyguard && appLockShut(lockArmed: lockArmed, hasSession: hasSession, lockDueAtMs: lockDueAtMs,
                                 nowMs: nowMs, lockDeadline: lockDeadline, clock: clock) { return .LOCKED }
    if onKeyguard && !lockScreenDetail { return .REDACTED }
    return .FULL
}

/// An app lock is armed and nobody has unlocked since it fell due. Twin: Kotlin `appLockShut`.
public func appLockShut(
    lockArmed: Bool, hasSession: Bool, lockDueAtMs: Int64? = nil, nowMs: Int64 = widgetEpochMs(Date()),
    lockDeadline: AppLockDeadline? = nil, clock: LockClock? = nil
) -> Bool {
    lockArmed && (!hasSession || lockDueAtMs.map { nowMs >= $0 } == true ||
        lockDeadline.map { deadline in clock.map { deadline.isDue($0) } ?? true } == true)
}

public func canWriteFromWidget(
    lockArmed: Bool, hasSession: Bool, lockDueAtMs: Int64? = nil, nowMs: Int64 = widgetEpochMs(Date()),
    lockDeadline: AppLockDeadline? = nil, clock: LockClock? = nil
) -> Bool {
    hasSession && !appLockShut(lockArmed: lockArmed, hasSession: hasSession, lockDueAtMs: lockDueAtMs,
                               nowMs: nowMs, lockDeadline: lockDeadline, clock: clock)
}

/// Atomic, backup-excluded App Group content, fenced by the persisted session generation.
public enum WidgetSnapshotStore {
    private static let key = "widget_snapshot_v1"
    private static var defaults: UserDefaults? { UserDefaults(suiteName: dossierAppGroup) }

    private static func readFile(_ dir: URL, generation: String) -> WidgetSnapshot {
        let url = dir.appendingPathComponent("snapshot.json")
        if let legacy = defaults?.data(forKey: key) {
            if !FileManager.default.fileExists(atPath: url.path),
               var migrated = try? JSONDecoder().decode(WidgetSnapshot.self, from: legacy) {
                migrated.meds = []
                migrated.events.removeAll { $0.tone == "plum" }
                migrated.reminders.removeAll { $0.tone == "plum" }
                migrated.agenda.removeAll { $0.tone == "plum" }
                migrated.nextTitle = ""; migrated.nextTime = ""
                migrated.sessionGeneration = generation
                if let data = try? JSONEncoder().encode(migrated) { try? WidgetSessionStore.writeFile(data, to: url) }
            }
            defaults?.removeObject(forKey: key)
        }
        var snapshot = (try? Data(contentsOf: url)).flatMap { try? JSONDecoder().decode(WidgetSnapshot.self, from: $0) }
            ?? WidgetSnapshot()
        if snapshot.sessionGeneration != nil && snapshot.sessionGeneration != generation { snapshot = WidgetSnapshot() }
        snapshot.sessionGeneration = generation
        if let due = snapshot.lockDueAtMs, snapshot.lockDeadline == nil {
            // A pre-dual-clock deadline carries no proof of this boot or of monotonic expiry.
            snapshot.lockDeadline = AppLockDeadline(backgroundedAtMs: 0, wallDueAtMs: due,
                                                     monotonicDueAtMs: 0, bootId: nil)
        }
        return snapshot
    }

    public static func read() -> WidgetSnapshot {
        WidgetSessionStore.access { state, dir in readFile(dir, generation: state.generation) } ?? WidgetSnapshot()
    }

    /// [merging] gets the new snapshot, the stored one and the taps still queued, in the same
    /// transaction, so a tap made while the figures were being read is not lost from the tile.
    @discardableResult
    public static func write(_ snapshot: WidgetSnapshot, ifCurrent: @escaping () -> Bool = { true },
                             merging: @escaping (WidgetSnapshot, WidgetSnapshot, [PendingWidgetAction]) -> WidgetSnapshot = { snap, _, _ in snap }) -> Bool {
        WidgetSessionStore.access { state, dir in
            guard widgetGenerationIsCurrent(snapshot.sessionGeneration, state.generation), ifCurrent() else { return false }
            let current = readFile(dir, generation: state.generation)
            var out = merging(snapshot, current, state.actions.filter { widgetGenerationIsCurrent($0.sessionGeneration, state.generation) })
            out.lockArmed = current.lockArmed
            out.hasSession = current.hasSession
            out.lockDueAtMs = current.lockDueAtMs
            out.lockDeadline = current.lockDeadline
            out.foregroundLease = current.foregroundLease
            guard let data = try? JSONEncoder().encode(out) else { return false }
            do { try WidgetSessionStore.writeFile(data, to: dir.appendingPathComponent("snapshot.json")); return true }
            catch { return false }
        } ?? false
    }

    public static func setLockState(lockArmed: Bool, hasSession: Bool, lockDueAtMs: Int64? = nil,
                                    lockDeadline: AppLockDeadline? = nil, foregroundLease: AppLockDeadline? = nil) {
        let published = WidgetSessionStore.access { state, dir in
            var out = readFile(dir, generation: state.generation)
            out.lockArmed = lockArmed; out.hasSession = hasSession
            out.lockDueAtMs = lockDeadline?.wallDueAtMs ?? lockDueAtMs
            out.lockDeadline = lockDeadline
            out.foregroundLease = foregroundLease
            guard let data = try? JSONEncoder().encode(out) else { return false }
            do { try WidgetSessionStore.writeFile(data, to: dir.appendingPathComponent("snapshot.json")); return true }
            catch { return false }
        } ?? false
        if !published { clear() }
    }

    /// A durable authority survives deletion of content, so a late extension cannot recreate it.
    public static func clear() {
        _ = WidgetSessionStore.access { state, dir in
            state.generation = UUID().uuidString
            state.actions = []; state.doseTaps = [:]
            defaults?.removeObject(forKey: key)
            defaults?.removeObject(forKey: "widget_pending_actions_v1")
            defaults?.removeObject(forKey: "widget_dose_taps_v1")
            try? FileManager.default.removeItem(at: dir.appendingPathComponent("snapshot.json"))
        }
    }
}

/// "3 reminders due" / "1 reminder due" — the redacted stand-in for a list of titles.
/// Twin: Kotlin `redactedCount`.
public func redactedCount(_ n: Int, _ singular: String, _ plural: String, _ verb: String) -> String {
    "\(n) \(n == 1 ? singular : plural) \(verb)"
}
