import Foundation
import HealthKit

// Port of android health/HealthConnectManager.kt over `HKHealthStore`. The `Hc*` sample structs
// (HcSample / HcSleepStage / HcSleepSession / HcCycleDay) are declared in
// Data/DossierMDRepository.swift and MUST NOT be redeclared here — this file only CONFORMS to
// [HealthSyncing]. The repository's sync logic (cursors, backfill, dedup, batching) is unchanged;
// this is the device-store half the web app fundamentally cannot do.
//
// Metrics the backend has a first-class type for use that type; everything else is sent as `other`
// + a stable [HcSample.customMetric] name (no backend migration) — identical to the Kotlin.
//
// ── PLATFORM DEVIATIONS (also in the final report) ─────────────────────────────────────────────
// 1. READ-AUTHORIZATION IS NOT QUERYABLE. HealthKit deliberately does NOT let an app learn whether
//    a *read* type is authorized (that itself would leak whether the user has that data). So Health
//    Connect's `hasAllPermissions()` / `hasCyclePermissions()` (which check granted permissions)
//    have no HealthKit equivalent. We approximate them with a UserDefaults marker set the first
//    time we REQUEST authorization ([requestPermissions] / [requestCyclePermissions]) — i.e. "we've
//    asked", not "it's granted". A user who denies still flips the marker, so a sync may legitimately
//    return zero samples; the repository already treats an empty first sync as "no data yet", so the
//    UX degrades gracefully (matches MainViewModel.syncHealth's messaging).
// 2. HRV IS SDNN, NOT RMSSD. HealthKit exposes only `heartRateVariabilitySDNN`; Health Connect (and
//    the apps writing into it) report HRV as RMSSD, which the sync sends as `hrv`. SDNN and RMSSD
//    differ ~2×, so — exactly like the Android FILE importer keeps Apple Health SDNN separate as
//    `hrv_sdnn` — we send HealthKit HRV as the custom series **`hrv_sdnn`**, NEVER `hrv`, so the two
//    methods never mix in one chart.
// 3. NO HC-STYLE CROSS-SOURCE DEDUP FOR DAILY TOTALS. Health Connect's aggregation API de-duplicates
//    overlapping records across source apps; `HKStatisticsCollectionQuery` sums samples across
//    sources without that dedup. iPhone+Watch usually reconcile via source priority, but a caveat
//    remains. The daily-total shape (one sample/day at local noon, capped to `until`) is preserved.
// 4. NO BMR-RATE / NO MENSTRUATION-PERIOD-INTERVAL TYPES. HealthKit has no basal-metabolic-*rate*
//    type (only cumulative `basalEnergyBurned`, which we fold into `calories_burned`), so the `bmr`
//    series is dropped; and no period-interval record like HC's `MenstruationPeriodRecord`, so that
//    fill-in is dropped (per-day `menstrualFlow` + `intermenstrualBleeding` are used instead).

/// App-Store-verified writer bundle ids → provider label. Evidence: vendor-published listings
/// and an iTunes lookup.
/// Dexcom is the documented prefix exception (every DexCom, Inc. app is `com.dexcom.*`). Whether a
/// writer's Apple Watch extension writes under its own id is an owner hardware check (tracked as an issue).
let IOS_CLOUD_ORIGIN_LABELS: [String: String] = [
    "com.withings.wiScaleNG": "Withings",
    "com.ouraring.oura": "Oura",
    "com.fitbit.FitbitMobile": "Fitbit",
    "com.strava.stravaride": "Strava",
    "fi.polar.polarflow": "Polar",
    "fi.polar.polarbeat": "Polar",
]

/// The provider labels the backend registry knows (IntegrationDef.device_origins). Twin: Android
/// health/HealthConnectManager.kt CLOUD_ORIGIN_LABELS; pinned by tests/test_device_precedence.py.
let CLOUD_ORIGIN_LABELS: Set<String> = ["Withings", "Dexcom", "Oura", "Fitbit", "Strava", "Polar"]

/// DISPLAY name for a writer bundle (`appLabel` in UI/MeasurementChart.swift delegates here).
/// Unknown ids read as their capitalised last segment. Never provider identity: an upload's
/// `source_app` uses healthConnectOriginLabel. Twin: Android healthConnectAppLabel.
func healthConnectAppLabel(_ pkg: String) -> String {
    if let label = IOS_CLOUD_ORIGIN_LABELS[pkg] { return label }
    if pkg.hasPrefix("com.dexcom.") { return "Dexcom" }
    // Apple Watch / iPhone samples carry com.apple.health.<device UUID>.
    if pkg == "com.apple.health" || pkg == "com.apple.Health" || pkg.hasPrefix("com.apple.health.") {
        return "Apple Health"
    }
    switch pkg {
    case "com.google.android.apps.fitness": return "Google Fit"
    case "com.google.android.apps.healthdata": return "Health Connect"
    case "com.sec.android.app.shealth": return "Samsung Health"
    case "com.omronhealthcare.omronconnect": return "OMRON connect"
    case "com.garmin.android.apps.connectmobile": return "Garmin Connect"
    case "com.myfitnesspal.android": return "MyFitnessPal"
    case "com.dossiermd.app": return "DossierMD"
    default:
        guard let seg = pkg.split(separator: ".").last, let first = seg.first else { return pkg }
        return first.uppercased() + seg.dropFirst()
    }
}

/// IDENTITY label an upload stamps as `source_app`; the server's cloud precedence matches it
/// exactly. A cloud label comes only from a verified id or the `com.dexcom.` prefix; a fallback
/// that happens to spell one stays the raw id. Twin: Android healthConnectOriginLabel.
func healthConnectOriginLabel(_ pkg: String) -> String {
    let label = healthConnectAppLabel(pkg)
    let vouched = IOS_CLOUD_ORIGIN_LABELS[pkg] != nil || pkg.hasPrefix("com.dexcom.")
    return CLOUD_ORIGIN_LABELS.contains(label) && !vouched ? pkg : label
}

/// Known CGM writers. Twin: Android health/HealthConnectManager.kt isCgmGlucoseOrigin.
/// Missing meal-time metadata alone does not identify a CGM reading.
func isCgmGlucoseOrigin(_ pkg: String) -> Bool {
    pkg.hasPrefix("com.dexcom.") || pkg == "tk.glucodata" ||
        pkg == "de.michelinside.glucodatahandler" || pkg == "com.eveningoutpost.dexdrip"
}

/// When a phone's total for `day` is stored: local noon, or the sync's own time `until` while noon is
/// still ahead, because the server refuses a future reading. The stamp may move between two syncs;
/// `HcSample.totalDay` is what keeps the day to one row.
/// Twin: Android `dayTotalStamp` (health/HealthConnectManager.kt).
func dayTotalStamp(_ day: Date, until: Date, calendar: Calendar = .current) -> Date {
    min(calendar.date(bySettingHour: 12, minute: 0, second: 0, of: day) ?? until, until)
}

/// What a HealthKit query found. A type the person did not share, or that this phone does not have,
/// reads as empty. Any other error (the phone locked, for one) is a failure: taken for "no readings",
/// it let the sync move past readings it never sent.
func healthReadResult<T>(_ rows: [T]?, _ error: Error?) -> Result<[T], Error> {
    guard let error else { return .success(rows ?? []) }
    switch (error as? HKError)?.code {
    case .errorNoData, .errorAuthorizationDenied, .errorAuthorizationNotDetermined,
         .errorHealthDataUnavailable, .errorHealthDataRestricted:
        return .success([])
    default:
        return .failure(error)
    }
}

/// The windows a dense type is read in: weeks, cut at fixed whole minutes (a CGM reading is stamped with
/// its minute), so that the readings of one moment are always in the same one.
func healthReadSlices(since: Date, until: Date) -> [(start: Date, end: Date)] {
    let week: TimeInterval = 7 * 86_400
    var slices: [(start: Date, end: Date)] = []
    var start = since
    while start < until {
        let next = Date(timeIntervalSince1970: (floor(start.timeIntervalSince1970 / week) + 1) * week)
        let end = min(next, until)
        slices.append((start: start, end: end))
        start = end
    }
    return slices
}

/// On-device HealthKit access — the [HealthSyncing] implementation the repository drives. Reads the
/// same metric set as the Android HealthConnectManager and normalises each to an [HcSample]; the
/// repository turns those into encrypted measurements via the batch endpoint. Nothing leaves the
/// device except as those readings.
final class HealthKitManager: HealthSyncing {
    private let store = HKHealthStore()
    private let defaults = UserDefaults.standard

    // "authorization was requested" markers — see deviation (1). Distinct keys for the vitals vs
    // reproductive-health flows (Android requested those permission sets separately).
    private static let vitalsRequestedKey = "healthkit_vitals_requested"
    private static let cycleRequestedKey = "healthkit_cycle_requested"

    // MARK: - Availability & permissions

    func isAvailable() -> Bool { HKHealthStore.isHealthDataAvailable() }

    /// Request read access to the vitals set (HealthKit shows one combined sheet). Sets the
    /// "requested" marker so [hasAllPermissions] reports true afterwards (see deviation 1).
    func requestPermissions() async -> Bool {
        guard HKHealthStore.isHealthDataAvailable() else { return false }
        do {
            try await store.requestAuthorization(toShare: [], read: Self.vitalsReadTypes())
            defaults.set(true, forKey: Self.vitalsRequestedKey)
            return true
        } catch {
            return false
        }
    }

    /// Request read access to the reproductive-health set (for the cycle import). Its own marker so
    /// the vitals sync isn't forced to ask for menstrual/sexual-activity access, nor vice-versa.
    func requestCyclePermissions() async -> Bool {
        guard HKHealthStore.isHealthDataAvailable() else { return false }
        do {
            try await store.requestAuthorization(toShare: [], read: Self.cycleReadTypes())
            defaults.set(true, forKey: Self.cycleRequestedKey)
            return true
        } catch {
            return false
        }
    }

    /// See deviation (1): HealthKit can't report read-authorization, so this reflects "we've
    /// requested" rather than "granted".
    func hasAllPermissions() async -> Bool { defaults.bool(forKey: Self.vitalsRequestedKey) }

    func hasCyclePermissions() async -> Bool { defaults.bool(forKey: Self.cycleRequestedKey) }

    // MARK: - readSamples (vitals + daily totals + exercise custom)

    /// Read every supported metric in [since, until], normalise it and hand it to [emit] in parts: a year
    /// of a watch's heart rate does not fit in memory. A part holds every reading a type has at one
    /// moment, in time order. Each type is isolated (a missing type / no data can't sink the whole sync),
    /// like the Kotlin `read` wrapper; a failure of [emit] ends the read. False when a type could not be
    /// read: the caller must read this window again.
    func readSamples(since: Date, until: Date, emit: ([HcSample]) async throws -> Void) async throws -> Bool {
        guard HKHealthStore.isHealthDataAvailable() else { return true }
        var failed = false

        // --- cumulative/interval metrics → DAILY TOTALS (deduplicated per day). ---
        try await emit(await dailyTotalSamples(since, until, &failed))

        // --- blood pressure (systolic + diastolic correlation). ---
        try await emit(await bloodPressureSamples(since, until, &failed))

        // --- exercise, sent as a custom (`other`) series. ---
        // Sleep is not a reading: a night goes up once, as a sleep entry (`readSleepSessions`).
        let workouts = await read(&failed, { try await fetchWorkouts(since, until) })
        try await emit(workouts.map(Self.workoutSample))

        // --- per-sample vitals (first-class + custom `other` series). ---
        for m in Self.quantityMaps {
            guard let type = HKQuantityType.quantityType(forIdentifier: m.type) else { continue }
            for slice in healthReadSlices(since: since, until: until) {
                try Task.checkCancellation()
                var sliceFailed = false
                let rows = await read(&sliceFailed, { try await fetchQuantitySamples(type, slice.start, slice.end) })
                // The rest of this type would fail too (the phone locked), and the whole window is read again.
                if sliceFailed {
                    failed = true
                    break
                }
                // Sorted again: a CGM reading moved to its minute may now belong before a fingerstick.
                try await emit(rows.map { Self.quantitySample(m, $0) }.sorted { $0.measuredAt < $1.measuredAt })
            }
        }

        return !failed
    }

    private static func workoutSample(_ w: HKWorkout) -> HcSample {
        HcSample(
            metricType: "other", value: w.duration / 60.0, unit: "min", measuredAt: w.endDate,
            customMetric: "exercise", originApp: healthConnectOriginLabel(w.sourceRevision.source.bundleIdentifier)
        )
    }

    private static func quantitySample(_ m: QMap, _ s: HKQuantitySample) -> HcSample {
        let app = s.sourceRevision.source.bundleIdentifier
        let cgm = m.type == .bloodGlucose && isCgmGlucoseOrigin(app)
        return HcSample(
            metricType: m.metric, value: s.quantity.doubleValue(for: m.unit) * m.scale, unit: m.unitLabel,
            measuredAt: cgm ? glucoseMinute(s.startDate) : s.startDate,
            customMetric: m.custom, originApp: healthConnectOriginLabel(app), isCgm: cgm
        )
    }

    private static func bloodPressureSample(_ c: HKCorrelation) -> HcSample? {
        guard let sysType = HKQuantityType.quantityType(forIdentifier: .bloodPressureSystolic),
              let diaType = HKQuantityType.quantityType(forIdentifier: .bloodPressureDiastolic),
              let sys = c.objects(for: sysType).first as? HKQuantitySample,
              let dia = c.objects(for: diaType).first as? HKQuantitySample else { return nil }
        let mmHg = HKUnit.millimeterOfMercury()
        return HcSample(
            metricType: "blood_pressure",
            value: sys.quantity.doubleValue(for: mmHg),
            value2: dia.quantity.doubleValue(for: mmHg),
            unit: "mmHg", measuredAt: c.startDate,
            originApp: healthConnectOriginLabel(c.sourceRevision.source.bundleIdentifier)
        )
    }

    // MARK: - readAdded (what was written since the last look)

    private static let bloodPressureKind = "blood_pressure"
    private static let workoutKind = "workout"

    /// Heart rate last, as in `quantityMaps`: by far the most readings.
    var readingKinds: [String] { [Self.bloodPressureKind, Self.workoutKind] + Self.quantityMaps.map(\.type.rawValue) }

    let totalKinds: [String] = [
        HKQuantityTypeIdentifier.stepCount, .distanceWalkingRunning, .activeEnergyBurned, .basalEnergyBurned,
        .flightsClimbed, .dietaryWater,
    ].map(\.rawValue)

    func readAdded(_ kind: String, after anchor: Data?, since floor: Date, limit: Int) async throws -> HealthPage {
        guard HKHealthStore.isHealthDataAvailable() else { return HealthPage() }
        let type: HKSampleType?
        switch kind {
        case Self.bloodPressureKind: type = HKCorrelationType.correlationType(forIdentifier: .bloodPressure)
        case Self.workoutKind: type = .workoutType()
        case HEALTH_SLEEP_KIND: type = HKCategoryType.categoryType(forIdentifier: .sleepAnalysis)
        default: type = HKQuantityType.quantityType(forIdentifier: HKQuantityTypeIdentifier(rawValue: kind))
        }
        guard let type else { return HealthPage() }
        guard let (rows, next) = try await fetchAdded(type, after: anchor.flatMap(decodeQueryAnchor), since: floor, limit: limit)
        else { return HealthPage() }
        var page = HealthPage(anchor: next)
        if kind == HEALTH_SLEEP_KIND {
            // A night is filed under the day it ends on: the day of its last stage, which for a stage
            // before midnight is the day after.
            for row in rows { page.days.formUnion([isoDate(row.endDate, in: .current), isoDate(row.endDate.addingTimeInterval(86_400), in: .current)]) }
        } else if totalKinds.contains(kind) {
            for row in rows { page.days.formUnion(healthSampleDays(row.startDate, row.endDate)) }
        } else {
            page.samples = rows.compactMap { row in
                if let workout = row as? HKWorkout { return Self.workoutSample(workout) }
                if let pressure = row as? HKCorrelation { return Self.bloodPressureSample(pressure) }
                guard let quantity = row as? HKQuantitySample,
                      let map = Self.quantityMaps.first(where: { $0.type.rawValue == kind }) else { return nil }
                return Self.quantitySample(map, quantity)
            }
        }
        return page
    }

    /// The next [limit] samples in the order they were written, and the place after them. Nil when there
    /// are none. Deletions only move the place: what the person removes here stays in DossierMD.
    private func fetchAdded(
        _ type: HKSampleType, after anchor: HKQueryAnchor?, since floor: Date, limit: Int
    ) async throws -> ([HKSample], Data)? {
        try await withCheckedThrowingContinuation { cont in
            let pred = HKQuery.predicateForSamples(withStart: floor, end: nil, options: .strictStartDate)
            let query = HKAnchoredObjectQuery(type: type, predicate: pred, anchor: anchor, limit: limit) { _, samples, deleted, next, error in
                switch healthReadResult(samples, error) {
                case let .failure(error): cont.resume(throwing: error)
                case let .success(rows):
                    if rows.isEmpty, deleted?.isEmpty != false {
                        cont.resume(returning: nil)
                    } else if let place = next.flatMap(encodeQueryAnchor) {
                        cont.resume(returning: (rows, place))
                    } else {
                        // Without a place to go on from, the same page would come again for ever.
                        cont.resume(throwing: HKError(.errorInvalidArgument))
                    }
                }
            }
            store.execute(query)
        }
    }

    func readDayTotals(since: Date, until: Date) async throws -> [HcSample] {
        guard HKHealthStore.isHealthDataAvailable() else { return [] }
        var failed = false
        let totals = await dailyTotalSamples(since, until, &failed)
        // Taken for no totals, the days would be crossed off unsent.
        if failed { throw HKError(.errorDatabaseInaccessible) }
        return totals
    }

    /// One type's rows, or none and [failed] set.
    private func read<T>(_ failed: inout Bool, _ rows: () async throws -> [T]) async -> [T] {
        do {
            return try await rows()
        } catch {
            failed = true
            return []
        }
    }

    /// De-duplicated daily totals for cumulative/interval metrics (steps, distance, calories,
    /// floors, hydration). One [HcSample] per day at `dayTotalStamp`. No single origin app (merged
    /// across sources). Mirrors Android `aggregateDailyTotals`.
    private func dailyTotalSamples(_ since: Date, _ until: Date, _ failed: inout Bool) async -> [HcSample] {
        var out: [HcSample] = []
        if let steps = HKQuantityType.quantityType(forIdentifier: .stepCount) {
            emitDaily(await read(&failed, { try await dailyTotals(steps, .count(), since, until) }), name: "steps", custom: nil, unit: "steps", until: until, into: &out)
        }
        if let dist = HKQuantityType.quantityType(forIdentifier: .distanceWalkingRunning) {
            emitDaily(await read(&failed, { try await dailyTotals(dist, .meterUnit(with: .kilo), since, until) }), name: "other", custom: "distance", unit: "km", until: until, into: &out)
        }
        var energyFailed = false
        var activeByDay: [Date: Double] = [:]
        if let active = HKQuantityType.quantityType(forIdentifier: .activeEnergyBurned) {
            let pairs = await read(&energyFailed, { try await dailyTotals(active, .kilocalorie(), since, until) })
            for (d, v) in pairs { activeByDay[Calendar.current.startOfDay(for: d)] = v }
            emitDaily(pairs, name: "other", custom: "active_calories", unit: "kcal", until: until, into: &out)
        }
        // "calories_burned" = active + basal (parity with HC TotalCaloriesBurned, which includes
        // resting/BMR — named clearly so it doesn't read like a bug on rest days).
        var basalByDay: [Date: Double] = [:]
        if let basal = HKQuantityType.quantityType(forIdentifier: .basalEnergyBurned) {
            for (d, v) in await read(&energyFailed, { try await dailyTotals(basal, .kilocalorie(), since, until) }) {
                basalByDay[Calendar.current.startOfDay(for: d)] = v
            }
        }
        let totalPairs = Set(activeByDay.keys).union(basalByDay.keys)
            .map { ($0, (activeByDay[$0] ?? 0) + (basalByDay[$0] ?? 0)) }
        // Half of the sum would replace a day's full total.
        if energyFailed {
            failed = true
        } else {
            emitDaily(totalPairs, name: "other", custom: "calories_burned", unit: "kcal", until: until, into: &out)
        }
        if let floors = HKQuantityType.quantityType(forIdentifier: .flightsClimbed) {
            emitDaily(await read(&failed, { try await dailyTotals(floors, .count(), since, until) }), name: "other", custom: "floors", unit: "floors", until: until, into: &out)
        }
        if let water = HKQuantityType.quantityType(forIdentifier: .dietaryWater) {
            emitDaily(await read(&failed, { try await dailyTotals(water, .liter(), since, until) }), name: "other", custom: "hydration", unit: "L", until: until, into: &out)
        }
        return out
    }

    private func emitDaily(_ pairs: [(Date, Double)], name: String, custom: String?, unit: String, until: Date, into out: inout [HcSample]) {
        for (day, v) in pairs where v > 0 {
            out.append(HcSample(metricType: name, value: v, unit: unit, measuredAt: dayTotalStamp(day, until: until),
                                customMetric: custom, totalDay: isoDate(day, in: .current)))
        }
    }

    private func bloodPressureSamples(_ since: Date, _ until: Date, _ failed: inout Bool) async -> [HcSample] {
        guard let bpType = HKCorrelationType.correlationType(forIdentifier: .bloodPressure) else { return [] }
        let correlations = await read(&failed, { try await fetchCorrelations(bpType, since, until) })
        return correlations.sorted { $0.startDate < $1.startDate }.compactMap(Self.bloodPressureSample)
    }

    // MARK: - readSleepSessions

    /// Sleep sessions with per-stage segments in [since, until], for the hypnogram. HealthKit has no
    /// session object, so consecutive `sleepAnalysis` category samples are grouped into sessions
    /// (gap > 60 min starts a new one); only groups containing an asleep stage are returned. Throws when
    /// the read failed, like Android.
    func readSleepSessions(since: Date, until: Date) async throws -> [HcSleepSession] {
        guard HKHealthStore.isHealthDataAvailable() else { return [] }
        guard let t = HKCategoryType.categoryType(forIdentifier: .sleepAnalysis) else { return [] }
        let samples = try await fetchCategorySamples(t, since, until)
        return healthSleepSessions(samples.map {
            // One session per writer identity label (cloud precedence).
            HealthSleepSample(writer: String(healthConnectOriginLabel($0.sourceRevision.source.bundleIdentifier).prefix(SOURCE_APP_MAX)),
                              start: $0.startDate, end: $0.endDate,
                              stage: Self.sleepStageLabel($0.value))
        })
    }

    // HKCategoryValueSleepAnalysis → our stage label. `inBed` is a container, not a stage → nil.
    private static func sleepStageLabel(_ value: Int) -> String? {
        switch value {
        case HKCategoryValueSleepAnalysis.asleepDeep.rawValue: return "deep"
        case HKCategoryValueSleepAnalysis.asleepREM.rawValue: return "rem"
        case HKCategoryValueSleepAnalysis.asleepCore.rawValue,
             HKCategoryValueSleepAnalysis.asleepUnspecified.rawValue: return "light"
        case HKCategoryValueSleepAnalysis.awake.rawValue: return "awake"
        default: return nil // inBed
        }
    }

    // MARK: - readCycleDays (reproductive health)

    /// Read the reproductive-health streams in [since, until] and merge them into one [HcCycleDay]
    /// per local date — the cycle log maps almost 1:1. Each type is read independently so one
    /// missing permission can't sink the import; single-value fields are last-write-wins per day.
    func readCycleDays(since: Date, until: Date) async throws -> [HcCycleDay] {
        guard HKHealthStore.isHealthDataAvailable() else { return [] }

        var flow: [String: String] = [:]
        var bbt: [String: Double] = [:]
        var lh: [String: String] = [:]
        var mucus: [String: String] = [:]
        var activity: [String: String] = [:]

        if let t = HKCategoryType.categoryType(forIdentifier: .menstrualFlow) {
            for s in (try? await fetchCategorySamples(t, since, until)) ?? [] {
                if let f = Self.flowLabel(s.value) { flow[Self.localDay(s.startDate)] = f }
            }
        }
        // Intermenstrual bleeding (spotting): HC has no "spotting", so mark the day as light flow
        // WITHOUT overwriting an explicit per-day menstrual flow (putIfAbsent parity).
        if let t = HKCategoryType.categoryType(forIdentifier: .intermenstrualBleeding) {
            for s in (try? await fetchCategorySamples(t, since, until)) ?? [] {
                let k = Self.localDay(s.startDate)
                if flow[k] == nil { flow[k] = "light" }
            }
        }
        if let t = HKQuantityType.quantityType(forIdentifier: .basalBodyTemperature) {
            for s in (try? await fetchQuantitySamples(t, since, until)) ?? [] {
                bbt[Self.localDay(s.startDate)] = s.quantity.doubleValue(for: .degreeCelsius())
            }
        }
        if let t = HKCategoryType.categoryType(forIdentifier: .ovulationTestResult) {
            for s in (try? await fetchCategorySamples(t, since, until)) ?? [] {
                if let r = Self.lhLabel(s.value) { lh[Self.localDay(s.startDate)] = r }
            }
        }
        if let t = HKCategoryType.categoryType(forIdentifier: .cervicalMucusQuality) {
            for s in (try? await fetchCategorySamples(t, since, until)) ?? [] {
                if let m = Self.mucusLabel(s.value) { mucus[Self.localDay(s.startDate)] = m }
            }
        }
        if let t = HKCategoryType.categoryType(forIdentifier: .sexualActivity) {
            for s in (try? await fetchCategorySamples(t, since, until)) ?? [] {
                if let a = Self.activityLabel(s) { activity[Self.localDay(s.startDate)] = a }
            }
        }

        let days = Set(flow.keys).union(bbt.keys).union(lh.keys).union(mucus.keys).union(activity.keys).sorted()
        return days.map { d in
            HcCycleDay(date: d, flow: flow[d], bbt: bbt[d], lhTest: lh[d], cervicalMucus: mucus[d], sexualActivity: activity[d])
        }
    }

    // HealthKit reproductive-health enum → our string labels (Android *Label parity).
    private static func flowLabel(_ value: Int) -> String? {
        switch value {
        case HKCategoryValueMenstrualFlow.light.rawValue: return "light"
        case HKCategoryValueMenstrualFlow.medium.rawValue: return "medium"
        case HKCategoryValueMenstrualFlow.heavy.rawValue: return "heavy"
        default: return nil // unspecified / none
        }
    }

    private static func lhLabel(_ value: Int) -> String? {
        switch value {
        case HKCategoryValueOvulationTestResult.luteinizingHormoneSurge.rawValue: return "positive"
        case HKCategoryValueOvulationTestResult.negative.rawValue: return "negative"
        default: return nil // indeterminate
        }
    }

    private static func mucusLabel(_ value: Int) -> String? {
        switch value {
        case HKCategoryValueCervicalMucusQuality.dry.rawValue: return "dry"
        case HKCategoryValueCervicalMucusQuality.sticky.rawValue: return "sticky"
        case HKCategoryValueCervicalMucusQuality.creamy.rawValue: return "creamy"
        case HKCategoryValueCervicalMucusQuality.watery.rawValue: return "watery"
        case HKCategoryValueCervicalMucusQuality.eggWhite.rawValue: return "eggwhite"
        default: return nil
        }
    }

    private static func activityLabel(_ sample: HKCategorySample) -> String? {
        guard let used = sample.metadata?[HKMetadataKeySexualActivityProtectionUsed] as? Bool else { return nil }
        return used ? "protected" : "unprotected"
    }

    // MARK: - HKHealthStore query wrappers (continuation-bridged)

    private func fetchQuantitySamples(_ type: HKQuantityType, _ since: Date, _ until: Date) async throws -> [HKQuantitySample] {
        try await withCheckedThrowingContinuation { cont in
            let pred = HKQuery.predicateForSamples(withStart: since, end: until, options: .strictStartDate)
            let byTime = NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)
            let q = HKSampleQuery(sampleType: type, predicate: pred, limit: HKObjectQueryNoLimit, sortDescriptors: [byTime]) { _, samples, error in
                cont.resume(with: healthReadResult(samples as? [HKQuantitySample], error))
            }
            store.execute(q)
        }
    }

    private func fetchCategorySamples(_ type: HKCategoryType, _ since: Date, _ until: Date) async throws -> [HKCategorySample] {
        try await withCheckedThrowingContinuation { cont in
            let pred = HKQuery.predicateForSamples(withStart: since, end: until, options: .strictStartDate)
            let q = HKSampleQuery(sampleType: type, predicate: pred, limit: HKObjectQueryNoLimit, sortDescriptors: nil) { _, samples, error in
                cont.resume(with: healthReadResult(samples as? [HKCategorySample], error))
            }
            store.execute(q)
        }
    }

    private func fetchCorrelations(_ type: HKCorrelationType, _ since: Date, _ until: Date) async throws -> [HKCorrelation] {
        try await withCheckedThrowingContinuation { cont in
            let pred = HKQuery.predicateForSamples(withStart: since, end: until, options: .strictStartDate)
            let q = HKCorrelationQuery(type: type, predicate: pred, samplePredicates: nil) { _, correlations, error in
                cont.resume(with: healthReadResult(correlations, error))
            }
            store.execute(q)
        }
    }

    private func fetchWorkouts(_ since: Date, _ until: Date) async throws -> [HKWorkout] {
        try await withCheckedThrowingContinuation { cont in
            let pred = HKQuery.predicateForSamples(withStart: since, end: until, options: .strictStartDate)
            let byTime = NSSortDescriptor(key: HKSampleSortIdentifierEndDate, ascending: true)
            let q = HKSampleQuery(sampleType: .workoutType(), predicate: pred, limit: HKObjectQueryNoLimit, sortDescriptors: [byTime]) { _, samples, error in
                cont.resume(with: healthReadResult(samples as? [HKWorkout], error))
            }
            store.execute(q)
        }
    }

    /// Per-day cumulative sum for a quantity type, anchored at local midnight (one bucket/day).
    /// Always WHOLE days: a sync's window opens in the middle of a day, so the read starts at that
    /// day's midnight, and takes in a sample that runs across it.
    private func dailyTotals(_ type: HKQuantityType, _ unit: HKUnit, _ since: Date, _ until: Date) async throws -> [(Date, Double)] {
        try await withCheckedThrowingContinuation { cont in
            let start = Calendar.current.startOfDay(for: since)
            let pred = HKQuery.predicateForSamples(withStart: start, end: until, options: [])
            let query = HKStatisticsCollectionQuery(
                quantityType: type, quantitySamplePredicate: pred,
                options: .cumulativeSum, anchorDate: start, intervalComponents: DateComponents(day: 1)
            )
            query.initialResultsHandler = { _, results, error in
                var out: [(Date, Double)] = []
                results?.enumerateStatistics(from: start, to: until) { stat, _ in
                    if let sum = stat.sumQuantity() {
                        out.append((stat.startDate, sum.doubleValue(for: unit)))
                    }
                }
                cont.resume(with: healthReadResult(out, error))
            }
            store.execute(query)
        }
    }

    // MARK: - Type sets & the metric map

    private struct QMap {
        let type: HKQuantityTypeIdentifier
        let metric: String
        let custom: String?
        let unit: HKUnit
        let unitLabel: String
        let scale: Double
        init(_ type: HKQuantityTypeIdentifier, _ metric: String, _ custom: String?, _ unit: HKUnit, _ unitLabel: String, _ scale: Double = 1) {
            self.type = type; self.metric = metric; self.custom = custom
            self.unit = unit; self.unitLabel = unitLabel; self.scale = scale
        }
    }

    private static let glucoseUnit = HKUnit.moleUnit(with: .milli, molarMass: HKUnitMolarMassBloodGlucose)
        .unitDivided(by: .liter())
    private static let bpm = HKUnit.count().unitDivided(by: .minute())

    /// Per-sample vitals map (first-class backend metric types + custom `other` series). Byte-for-
    /// byte parity with the Kotlin `read(...)` blocks, except HRV → `hrv_sdnn` (deviation 2).
    // Explicit type name (not `Self.`): the compiler rejects `Self` inside a stored
    // property initializer, even on a final class.
    private static let quantityMaps: [QMap] = [
        QMap(.bodyMass, "weight", nil, .gramUnit(with: .kilo), "kg"),
        QMap(.height, "height", nil, .meterUnit(with: .centi), "cm"),
        QMap(.oxygenSaturation, "oxygen_saturation", nil, .percent(), "%", 100),
        QMap(.bodyTemperature, "temperature", nil, .degreeCelsius(), "°C"),
        QMap(.respiratoryRate, "respiratory_rate", nil, HealthKitManager.bpm, "/min"),
        QMap(.bloodGlucose, "blood_glucose", nil, HealthKitManager.glucoseUnit, "mmol/L"),
        QMap(.restingHeartRate, "other", "resting_heart_rate", HealthKitManager.bpm, "bpm"),
        // HealthKit HRV is SDNN — kept separate from the RMSSD `hrv` series (deviation 2).
        QMap(.heartRateVariabilitySDNN, "other", "hrv_sdnn", .secondUnit(with: .milli), "ms"),
        QMap(.bodyFatPercentage, "other", "body_fat", .percent(), "%", 100),
        QMap(.vo2Max, "other", "vo2max", HKUnit(from: "ml/kg*min"), "mL/kg/min"),
        // Last: by far the most readings, so a read that is cut short has sent everything else.
        QMap(.heartRate, "heart_rate", nil, HealthKitManager.bpm, "bpm"),
    ]

    // MARK: - Background glucose observation (Health/GlucoseObserver.swift)

    /// The blood-glucose quantity type, or nil where HealthKit doesn't vend it.
    static func bloodGlucoseType() -> HKQuantityType? {
        HKQuantityType.quantityType(forIdentifier: .bloodGlucose)
    }

    /// Map ONE HealthKit glucose sample, reusing the SAME [quantityMaps] row [readSamples] uses so
    /// the background observer and the windowed sync can never disagree about the unit. HealthKit
    /// stores glucose in whatever unit the writing app chose (mg/dL in the US, mmol/L elsewhere);
    /// `doubleValue(for:)` against our mmol/L HKUnit is the explicit conversion — the sample's own
    /// unit is never assumed.
    static func glucoseSample(_ s: HKQuantitySample) -> HcSample? {
        quantityMaps.first { $0.type == .bloodGlucose }.map { quantitySample($0, s) }
    }

    /// Twin: Android Health Connect / buildGlucoseDrafts truncate CGM times to the minute.
    static func glucoseMinute(_ date: Date) -> Date {
        Date(timeIntervalSince1970: floor(date.timeIntervalSince1970 / 60) * 60)
    }

    /// The vitals read set (mirrors HealthConnectManager.readableRecords; BMR-rate omitted — see
    /// deviation 4).
    private static func vitalsReadTypes() -> Set<HKObjectType> {
        var types: Set<HKObjectType> = [.workoutType()]
        let quantities: [HKQuantityTypeIdentifier] = [
            .stepCount, .heartRate, .restingHeartRate, .heartRateVariabilitySDNN, .bodyMass, .height,
            .bodyFatPercentage, .bloodPressureSystolic, .bloodPressureDiastolic, .oxygenSaturation,
            .bodyTemperature, .respiratoryRate, .bloodGlucose, .vo2Max, .distanceWalkingRunning,
            .activeEnergyBurned, .basalEnergyBurned, .flightsClimbed, .dietaryWater,
        ]
        for id in quantities { if let t = HKQuantityType.quantityType(forIdentifier: id) { types.insert(t) } }
        if let sleep = HKCategoryType.categoryType(forIdentifier: .sleepAnalysis) { types.insert(sleep) }
        return types
    }

    /// The reproductive-health read set (mirrors HealthConnectManager.cycleRecords).
    private static func cycleReadTypes() -> Set<HKObjectType> {
        var types: Set<HKObjectType> = []
        let categories: [HKCategoryTypeIdentifier] = [
            .menstrualFlow, .intermenstrualBleeding, .ovulationTestResult, .cervicalMucusQuality, .sexualActivity,
        ]
        for id in categories { if let t = HKCategoryType.categoryType(forIdentifier: id) { types.insert(t) } }
        if let bbt = HKQuantityType.quantityType(forIdentifier: .basalBodyTemperature) { types.insert(bbt) }
        return types
    }

    // Local date "yyyy-MM-dd" (Health Connect used ZoneId.systemDefault(); HcCycleDay.date is this).
    private static let localDayFmt: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        f.timeZone = .current
        return f
    }()

    private static func localDay(_ d: Date) -> String { localDayFmt.string(from: d) }
}
