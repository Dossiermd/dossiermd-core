import Foundation
import WidgetKit

// Builds the widgets' cached snapshot and hands it to the extension through the App Group.
// Port of android `app/…/widget/WidgetRefresh.kt`; keep the two producing the same shape.
//
// Runs in the APP, which is the whole point: the widget extension has no session, no Keychain
// access to the token and no way to prompt for Face ID, so everything authenticated happens here
// and the extension only reads one blob. Same split as Android.
//
// The fetches degrade independently wherever a slice can stand alone. A widget showing four of its
// five slices because the sleep call timed out is useful; one that renders empty because a single
// call failed is a bug report — and so is one that renders a failed read as "nothing due today",
// which is why the day's two lists (events, medications) keep the last good snapshot instead
// ([refresh]).
//
// **Every read goes to the server over `repo.rawApi`, never `repo.api`** (twin: Android, same rule).
// `repo.api` is the screens' read fallback: it answers an unreachable server from the offline vault
// AND marks the app offline. A widget rebuild answered from the vault stamped the vault's copy —
// possibly days old — with the time of the rebuild, which is exactly the lie the stamps exist to
// stop. So the snapshot only ever holds what the server said, stamped when it said it, and a read
// that fails leaves the cached figures, and their stamps, as they stand.

enum WidgetRefresh {
    /// Retire the cached snapshot's policy-derived vital fields for [familyId]
    /// (`WidgetSnapshot.withoutPolicyStatus`). Returns whether anything changed; another family's
    /// snapshot, or one already retired, is left as it stands. TWIN: Android
    /// DossierMDRepository.retireWidgetPolicyStatus (TokenStore.updateWidgetSnapshot).
    @discardableResult
    static func retirePolicyStatus(familyId: String) -> Bool {
        let cached = WidgetSnapshotStore.read()
        guard cached.familyId == familyId else { return false }
        let retired = cached.withoutPolicyStatus()
        guard retired != cached, WidgetSnapshotStore.write(retired) else { return false }
        WidgetCenter.shared.reloadAllTimelines()
        return true
    }

    static func setLockState(lockArmed: Bool, hasSession: Bool, lockDueAtMs: Int64? = nil, lockDeadline: AppLockDeadline? = nil, foregroundLease: AppLockDeadline? = nil) {
        WidgetSnapshotStore.setLockState(lockArmed: lockArmed, hasSession: hasSession, lockDueAtMs: lockDueAtMs, lockDeadline: lockDeadline, foregroundLease: foregroundLease)
        WidgetCenter.shared.reloadAllTimelines()
    }

    /// The lock state a new process publishes. A lock timeout still running from before the process ended
    /// keeps running: a dose ticked on a widget launches the app, and that must not be what locks the
    /// widget and drops the tap (`LogDoseIntent`).
    static func setLockStateOnLaunch(lockArmed: Bool, hasTokens: Bool) {
        let before = WidgetSnapshotStore.read()
        if lockArmed, before.lockArmed == true, let deadline = before.lockDeadline,
           before.canWrite(at: widgetEpochMs(Date())) {
            setLockState(lockArmed: true, hasSession: true, lockDeadline: deadline)
        } else {
            setLockState(lockArmed: lockArmed, hasSession: widgetSessionOnLaunch(lockArmed: lockArmed, hasTokens: hasTokens))
        }
    }

    /// How many rows a list widget draws, and how many points each sparkline gets.
    private static let rows = 6
    private static let vitalSeries = 4
    private static let sparkPointsMax = 24

    /// Category colour for an event, matching the app's own event-type tones.
    private static func eventTone(_ type: String) -> String {
        switch type {
        case "supplement", "medication": return "plum"
        case "measurement": return "ochre"
        case "sleep": return "steel"
        case "exercise", "class": return "sage"
        default: return "primary"
        }
    }

    /// Category colour for a metric — the design's semantic set, resolved once at build time.
    private static func metricTone(_ metric: String, _ custom: String?) -> String {
        switch metric {
        case "blood_pressure", "temperature": return "ochre"
        case "blood_glucose": return "steel"
        case "steps", "active_calories", "calories_burned", "vo2max": return "sage"
        case "heart_rate", "resting_heart_rate", "hrv", "hrv_sdnn": return "primary"
        case "other": return (custom ?? "").lowercased() == "hydration" ? "steel" : "primary"
        default: return "primary"
        }
    }

    /// Rebuild the snapshot and reload the widget timelines. Returns whether it published.
    ///
    /// Drains any quick-logs the widget queued first, so a tap made ten minutes ago is written
    /// before we read the totals back — otherwise the refresh would overwrite the optimistic bump
    /// with a server total that doesn't yet include it, and the tap would appear to have failed.
    ///
    /// The day's figures — agenda, reminders, the next item, the medication checklist and its tally
    /// — share one stamp ([WidgetSnapshot.syncedAt]), so they stand or fall together: when the
    /// events or the medications cannot be read, nothing is published and the last good snapshot,
    /// stamps and all, stands. Publishing the failed read's empty list under a fresh stamp told the
    /// widget "nothing scheduled" and vouched for it. A readings read that fails keeps this person's
    /// cached readings and their stamps instead — the 400-point read is the one a slow link times
    /// out, and its placeholder blanked the reading widgets. What the rest is built from — a sleep
    /// log, a check-in, a range override, the water goal — still degrades on its own.
    ///
    /// Twin: Kotlin `refreshWidget` (android/…/widget/WidgetRefresh.kt).
    @discardableResult
    static func refresh(repo: DossierMDRepository, session: Session, nowMs: Int64? = nil, drained: Bool = false) async -> Bool {
        let generation = LocalPHI.generation
        let widgetGeneration = WidgetSnapshotStore.read().sessionGeneration
        // TWIN: Android refreshAfterWrite. A local capture must release without another GET.
        // [drained]: the fast path has just sent the taps itself.
        if !drained {
            guard await drainPendingActions(repo: repo, session: session) else { return false }
        }
        let savedBefore = savedCount()

        // Taken BEFORE `today`, so the stamp can never fall on a later day than the one every
        // figure below is computed for.
        let startedAt = nowMs ?? widgetEpochMs(Date())
        // `today` in a zone held on to: the snapshot records it, so the extension — which cannot
        // read the account zone — ends this day at the midnight the figures were computed against.
        let formatContext = resolveFormatContext(accountFormatPreferences(session.me), deviceDisplayRuntime())
        let zone = displayZone(formatContext)
        let snapshotDate = Date(timeIntervalSince1970: Double(startedAt) / 1000)
        let today = isoDate(snapshotDate, in: zone)
        let waterWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: today, end: today), zone: zone)
        let api = repo.rawApi
        let familyId = session.activeFamilyId
        let selfId = session.selfMemberId
        // The day's two reads: either failing publishes nothing (see above). Both come before the
        // readings read, so a rebuild that publishes nothing has not spent the 400-point read either.
        // doses_today / target_per_day are derived server-side.
        let shortMeds = PrivateOmitted.shared.answers("supplements")
        let supplements: [SupplementOut]
        if let selfId {
            guard let read = await bounded({ try await api.supplements(familyId, memberId: selfId) }) else { return false }
            supplements = read
        } else {
            supplements = []
        }
        let medsLeftOut = PrivateOmitted.shared.answers("supplements") != shortMeds
        let shortEvents = PrivateOmitted.shared.answers("events")
        guard let events = await bounded({ try await api.events(familyId) }) else { return false }
        let eventsLeftOut = PrivateOmitted.shared.answers("events") != shortEvents
        let cached = WidgetSnapshotStore.read()
        let samePerson = cached.familyId == familyId && cached.memberId == (selfId ?? "")

        var snap = WidgetSnapshot()
        snap.familyId = familyId
        snap.memberId = selfId ?? ""
        snap.accent = ThemeSettings.currentAccent.rawValue
        snap.highContrast = ThemeSettings.currentHighContrast
        snap.syncedAt = startedAt
        snap.zone = zone.identifier
        snap.medsLeftOut = medsLeftOut
        snap.eventsLeftOut = eventsLeftOut

        let upcoming = events
            .filter { $0.status == "scheduled" && $0.scheduled_for >= today }
            .sorted { ($0.scheduled_for, $0.scheduled_time ?? "") < ($1.scheduled_for, $1.scheduled_time ?? "") }

        func toItems(_ list: [EventOut]) -> [WidgetItem] {
            list.prefix(rows).map { e in
                let sub = [fmtDate(e.scheduled_for, context: formatContext), eventTimeLabel(e, context: formatContext), e.event_type.replacingOccurrences(of: "_", with: " ")]
                    .compactMap { $0 }
                    .joined(separator: " · ")
                return WidgetItem(
                    title: widgetEventTitle(e),
                    sub: sub,
                    time: e.scheduled_time.map { fmtTime($0, context: formatContext) } ?? "",
                    tone: eventTone(e.event_type)
                )
            }
        }

        // Reminders feed the Reminders slice; appointments, tests and visits feed the Calendar
        // slice. The day plan interleaves both.
        let reminderEvents = upcoming.filter(isReminderEvent)
        let calendarEvents = upcoming.filter { !isReminderEvent($0) }
        snap.events = toItems(calendarEvents)
        snap.reminders = toItems(reminderEvents)
        snap.eventsTotal = calendarEvents.count
        snap.remindersTotal = reminderEvents.count
        // The next thing still ahead of us today — stored so a FAST refresh can reproduce the
        // next-item surfaces without refetching the event list.
        // In the zone `today` is, as `scheduled_time` is: a GMT clock skipped a whole day's items
        // east of UTC. Twin: Kotlin `nowClock()`.
        let nowHm = clock(snapshotDate, in: zone)
        if let next = upcoming.first(where: {
            $0.scheduled_for == today && ($0.scheduled_time?.prefix(5) ?? "") >= nowHm && $0.scheduled_time != nil
        }) {
            snap.nextTime = next.scheduled_time.map { fmtTime($0, context: formatContext) } ?? ""
            // Neutral before it crosses to the watch complications.
            snap.nextTitle = widgetEventTitle(next)
        }
        // The day plan is TODAY only — an agenda that quietly includes next Tuesday is not one.
        snap.agenda = upcoming.filter { $0.scheduled_for == today }.prefix(rows).map { e in
            WidgetItem(
                title: widgetEventTitle(e),
                sub: [e.event_type.replacingOccurrences(of: "_", with: " "), eventZoneNote(e, context: formatContext)]
                    .compactMap { $0 }.joined(separator: " · "),
                time: e.scheduled_time.map { fmtTime($0, context: formatContext) } ?? "",
                tone: eventTone(e.event_type)
            )
        }

        let imperial = (session.usage?.nutrition_units ?? "metric") == "imperial"
        var freshReadings = false
        if let selfId {
            let fetched = await bounded { try await api.measurements(familyId, memberId: selfId, maxPoints: 400, tz: waterWindow.tz) }
            let readings = fetched ?? []

            let bySeries = Dictionary(grouping: readings, by: { measurementComputationKey($0) })
            let latestPerSeries = bySeries
                .compactMap { $0.value.max(by: { $0.measured_at < $1.measured_at }) }
                .sorted { $0.measured_at > $1.measured_at }
            snap.measurementsTotal = latestPerSeries.count
            snap.measurements = latestPerSeries.prefix(rows).map { m in
                WidgetItem(
                    title: prettyMetric(m.metric_type, m.custom_metric),
                    sub: [measurementForAccount(m, session.me)?.display() ?? "Unit needs review — excluded from calculations", fmtDate(m.measured_at, context: formatContext)]
                        .filter { !$0.isEmpty }
                        .joined(separator: " · "),
                    tone: metricTone(m.metric_type, m.custom_metric)
                )
            }

            // Vitals: shared with the fast path so the two can't disagree about what a
            // reading means. Each vital's status/band/delta from its delivered policy.
            let policies = await widgetPolicies(api, familyId, latestPerSeries, zone)
            snap.vitals = vitalsFrom(latestPerSeries, bySeries: bySeries, policies: policies, me: session.me)

            // Hydration: today's total against the nutrition goal, in the family's own units. The
            // goal changes about once a year, so a failed read keeps the cached one rather than
            // dropping the ring's target.
            let targetMl = (await bounded { try await api.nutritionGoal(familyId, memberId: selfId) })?.water_target_ml
                ?? (samePerson ? cached.water?.targetMl : nil) ?? 0
            snap.water = waterSnap(readings, window: waterWindow, targetMl: targetMl, imperial: imperial)
            if fetched != nil {
                freshReadings = true
                // Unstamped when the readings read failed: `water` is then a 0 ml placeholder.
                snap.readingsSyncedAt = startedAt
                let stamp = latestReadingStamp(latestPerSeries)
                stampLatestReading(&snap, at: stamp.at, metric: stamp.metric, zone: zone, context: formatContext)
            }

            // Readiness reuses the pure twin in UI/Readiness.swift — the same score the Me screen
            // shows. computeReadiness needs only ONE objective signal, so a failed sleep call still
            // yields a score from HRV/resting HR.
            let sleep = await bounded { try await api.sleepEntries(familyId, memberId: selfId, limit: 40) } ?? []
            let subjective = (await bounded {
                try await api.assessments(familyId, memberId: selfId, questionnaireKey: "readiness_checkin", limit: 10)
            })?.first(where: { $0.taken_on == today })?.score
            if let r = computeReadiness(
                ReadinessInput(
                    hrv: readings, restingHr: readings, sleep: sleep,
                    subjective: subjective.map(Double.init), on: today
                )
            ) {
                snap.readiness = ReadinessSnap(score: r.score, band: r.band, headline: r.headline)
            }

            let active = supplements.filter { $0.active && !$0.course_complete }
            let medsNow = medsSlices(active, today: today, context: formatContext)
            snap.doses = medsLeftOut ? nil : medsNow.doses
            snap.meds = medsNow.meds
            let adherences = active.compactMap(\.adherence_30d)
            if !adherences.isEmpty, !medsLeftOut {
                let mean = adherences.reduce(0, +) / Double(adherences.count)
                snap.adherencePct = min(100, max(0, Int((mean * 100).rounded())))
            }

            // A failed readings read keeps today's cached readiness (the readings themselves are
            // kept at the write, below): recomputed without them, a score that needed HRV or a
            // resting heart rate went to nil under the fresh stamp, and the widget said "Not enough
            // signal yet." as today's answer. Yesterday's score is not today's, so past its day it
            // is recomputed from what there is.
            if fetched == nil, samePerson, let kept = cached.readiness,
               widgetFreshness(cached, nowMs: startedAt, zone: zone).day {
                snap.readiness = kept
            }
        }

        // Every fetch above swallows its own failure — a cancellation included — and hands on what
        // it had. Degrading because one call FAILED is the design; publishing because the refresh
        // was CANCELLED would overwrite a good snapshot with a half-built one. So it publishes nothing.
        guard !Task.isCancelled else { return false }
        snap.sessionGeneration = widgetGeneration
        let readReadings = freshReadings
        guard WidgetSnapshotStore.write(snap, ifCurrent: { LocalPHI.generation == generation }, merging: { snap, current, held in
            let samePerson = current.familyId == snap.familyId && current.memberId == snap.memberId
            // A rebuild that began later has already published. Twin: Kotlin refreshWidget.
            if samePerson, isNewer(current.syncedAt, than: startedAt) { return current }
            var out = snap
            // Readings that could not be read, or that a later read has already published, stand with
            // their stamps. Only with nothing of this person's cached does the placeholder go in.
            let keepReadings = samePerson && (!readReadings || isNewer(current.readingsSyncedAt, than: startedAt))
            if keepReadings { out.takeReadings(from: current) }
            let saved = savedTaps(after: savedBefore)
            // Between the save and its removal a tap is in both lists; it is counted by the second.
            let owed = held.filter { tap in !saved.contains { $0.idempotencyKey == tap.idempotencyKey } }
            out = withHeldTaps(out, owed, day: today, zone: zone, doses: true, water: readReadings && !keepReadings, imperial: imperial)
            return samePerson ? keepingTapCounts(out, of: saved, in: current, zone: zone, imperial: imperial) : out
        }) else { return false }
        WidgetCenter.shared.reloadAllTimelines()
        return true
    }

    /// The Meds slices from a person's ACTIVE regimen items. Only items due today count toward
    /// "n of target" — a Monday-only medication is not owed on a Tuesday — and a scheduled item
    /// that isn't due today has nothing to tick, so it leaves the checklist too; as-needed items
    /// stay, because a tap is how a dose gets logged whenever one is taken. `isDueToday`
    /// (UI/DoseSchedule.swift) decides from the schedule on the schedule's own day — never the
    /// server's `due_today`, so a cached snapshot still answers for today. Pure, so
    /// TwinLogicTests.swift covers it.
    /// The one title a glanceable surface shows for a "Keep private" event.
    /// TWIN: android `widget/WidgetRefresh.kt` `PRIVATE_EVENT_TITLE` — byte-identical.
    static let privateEventTitle = "Reminder"

    /// An event's title on the widgets and the watch complications: neutral when the server says the
    /// event or anything it links to is private (`effective_private`), or it carries its own marker.
    /// TWIN: android `widget/WidgetRefresh.kt` `widgetEventTitle`.
    static func widgetEventTitle(_ e: EventOut) -> String {
        e.effective_private || e.exclude_from_processing ? privateEventTitle : e.title
    }

    /// Port twin: android `widget/WidgetRefresh.kt` `medsSlices`.
    static func medsSlices(_ active: [SupplementOut], today: String, context: FormatContext = DateFormatPrefs.context) -> (doses: DosesSnap?, meds: [MedSnap]) {
        let due = active.filter { isDueToday($0, today) }
        let dueIds = Set(due.map(\.id))
        let target = due.reduce(0) { $0 + ($1.target_per_day ?? 0) }
        var doses: DosesSnap?
        if target > 0 {
            let taken = due.reduce(0) { $0 + min($1.doses_today, $1.target_per_day ?? 0) }
            doses = DosesSnap(taken: taken, target: target)
        }
        // Ordered so what's still due floats to the top — a checklist whose outstanding item
        // is below the fold has failed at its one job.
        let meds = active
            .filter { dueIds.contains($0.id) || scheduleOf($0, today).pattern == "as_needed" }
            // The rest of today's doses skipped: neither still due nor taken, so not a row to tick.
            .filter { s in
                guard s.skipped_today > 0, let n = s.target_per_day else { return true }
                return s.doses_today >= n || s.answeredToday < n
            }
            .sorted {
                let aDone = $0.doses_today >= ($0.target_per_day ?? 1)
                let bDone = $1.doses_today >= ($1.target_per_day ?? 1)
                return aDone == bDone ? $0.name < $1.name : (!aDone && bDone)
            }
            .prefix(4)
            .map { s -> MedSnap in
                // The first timed dose slot — the schedule's, or the legacy reminder times'.
                let firstTime = scheduleOf(s, today).slots.first(where: { slot in slot.time != nil })?.time
                return MedSnap(
                    id: s.id,
                    time: firstTime.map { fmtTime($0, context: context) } ?? "",
                    name: s.exclude_from_processing
                        ? (s.kind == "supplement" ? "Supplement reminder" : "Medication reminder")
                        : s.name,
                    taken: s.doses_today >= (s.target_per_day ?? 1),
                    // So a widget tap can be counted in as this counts it (`withDoseLogged`).
                    dosesToday: s.doses_today,
                    perDay: s.target_per_day,
                    skippedToday: s.skipped_today
                )
            }
        return (doses, meds)
    }

    /// The FAST path: patch ONLY the reading-derived slices into the cached snapshot.
    ///
    /// Two API calls against the seven a full refresh makes, so it is affordable at CGM cadence.
    /// Called when a realtime `measurements` event lands and when the app comes to the foreground
    /// — the two moments a fresh glucose value can reach a glanceable surface promptly. iOS
    /// background execution is opportunistic (`BGAppRefreshTask` gives no cadence guarantee at
    /// all), so on this platform these two triggers matter even more than on Android.
    ///
    /// With no cached snapshot the full refresh has never run, so there is nothing to patch: it
    /// runs the full refresh instead. Likewise when the day's figures it holds have expired (a new
    /// day, or a cache older than the stamps): the widgets say "Not synced today" over those, and
    /// this path only patches readings in, so it could never put that right — not even on the
    /// refresh that runs when the app is opened. A rebuild that could not read the day publishes
    /// nothing; over a cached snapshot the readings are then still patched in below, under their
    /// own stamps. Twin: Kotlin `refreshMeasurements`.
    static func refreshMeasurements(repo: DossierMDRepository, session: Session) async {
        let formatContext = resolveFormatContext(accountFormatPreferences(session.me), deviceDisplayRuntime())
        let zone = displayZone(formatContext)
        let generation = LocalPHI.generation
        let widgetGeneration = WidgetSnapshotStore.read().sessionGeneration
        // The full rebuild can fall back to patching old-day readings; stop BEFORE either path
        // when a widget tap was just handed to the encrypted queue.
        guard await drainPendingActions(repo: repo, session: session) else { return }
        let savedBefore = savedCount()
        guard let memberId = session.selfMemberId else { return }
        let cached = WidgetSnapshotStore.read()
        if cached.familyId.isEmpty || !widgetFreshness(cached, nowMs: widgetEpochMs(Date()), zone: zone).day {
            if await refresh(repo: repo, session: session, drained: true) || cached.familyId.isEmpty { return }
        }
        var snap = cached
        let familyId = session.activeFamilyId
        // Taken BEFORE `today`, so the stamp can never fall on a later day than the water total's.
        let startedAt = widgetEpochMs(Date())
        let today = isoDate(Date(), in: zone)
        let waterWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: today, end: today), zone: zone)
        // A readings read that FAILED has nothing to patch in: written over the cache, its empty
        // placeholder blanked the widgets' readings and set hydration to 0 ml. The last good
        // snapshot, and its stamps, stand. (An empty SUCCESSFUL read is patched in: those are the
        // readings.)
        let api = repo.rawApi
        guard let readings = await bounded({ try await api.measurements(familyId, memberId: memberId, maxPoints: 400, tz: waterWindow.tz) }) else {
            return
        }
        let bySeries = Dictionary(grouping: readings, by: { measurementComputationKey($0) })
        let latestPerSeries = bySeries
            .compactMap { $0.value.max(by: { $0.measured_at < $1.measured_at }) }
            .sorted { $0.measured_at > $1.measured_at }
        snap.measurementsTotal = latestPerSeries.count
        snap.measurements = latestPerSeries.prefix(rows).map { m in
            WidgetItem(
                title: prettyMetric(m.metric_type, m.custom_metric),
                sub: [measurementForAccount(m, session.me)?.display() ?? "Unit needs review — excluded from calculations", fmtDate(m.measured_at, context: formatContext)]
                    .filter { !$0.isEmpty }
                    .joined(separator: " · "),
                tone: metricTone(m.metric_type, m.custom_metric)
            )
        }
        let policies = await widgetPolicies(api, familyId, latestPerSeries, zone)
        snap.vitals = vitalsFrom(latestPerSeries, bySeries: bySeries, policies: policies, me: session.me)
        // Hydration rides the same response — free. The target changes about once a year, so the
        // cached one is reused rather than costing a third call on every fast refresh.
        let imperial = (session.usage?.nutrition_units ?? "metric") == "imperial"
        snap.water = waterSnap(readings, window: waterWindow, targetMl: snap.water?.targetMl ?? 0, imperial: imperial)
        snap.zone = zone.identifier
        snap.readingsSyncedAt = startedAt
        let stamp = latestReadingStamp(latestPerSeries)
        stampLatestReading(&snap, at: stamp.at, metric: stamp.metric, zone: zone, context: formatContext)

        // Same rule as `refresh`: a refresh cancelled mid-flight publishes nothing.
        guard !Task.isCancelled else { return }
        snap.sessionGeneration = widgetGeneration
        // Patched into the snapshot as it stands NOW: a dose tapped, or a full rebuild published,
        // during the reads was written back over with the older copy. Twin: Kotlin refreshMeasurements.
        guard WidgetSnapshotStore.write(snap, ifCurrent: { LocalPHI.generation == generation }, merging: { snap, current, held in
            guard current.familyId == snap.familyId, current.memberId == snap.memberId,
                  !isNewer(current.readingsSyncedAt, than: startedAt) else { return current }
            var out = current
            out.takeReadings(from: snap)
            out.zone = snap.zone
            let saved = savedTaps(after: savedBefore)
            // Between the save and its removal a tap is in both lists; it is counted by the second.
            let owed = held.filter { tap in !saved.contains { $0.idempotencyKey == tap.idempotencyKey } }
            out = withHeldTaps(out, owed, day: today, zone: zone, doses: false, water: true, imperial: imperial)
            return keepingTapCounts(out, of: saved, in: current, zone: zone, imperial: imperial)
        }) else { return }
        WidgetCenter.shared.reloadAllTimelines()
    }

    /// One widget read, bounded: nil when it failed OR did not finish in time — both a failed read.
    ///
    /// URLSession's 10 s timeout is an inactivity timer, reset by every byte, so on a link that
    /// trickles the 400-point readings read ran for minutes; and the reminder poll awaits this
    /// rebuild inline, single-flight, so every later poll waited behind it. Through `repo.api` the
    /// vault fallback's attempt deadline used to bound each read; the raw client has none of its own.
    private static func bounded<T: Sendable>(_ read: @escaping @Sendable () async throws -> T) async -> T? {
        try? await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, read)
    }

    private static let WATER_UNAVAILABLE = "Unavailable"

    /// Today's hydration total against [targetMl], in the family's own units. Shared by the full and
    /// fast paths so the two can't disagree about it.
    static func waterSnap(_ readings: [MeasurementOut], window: MeasurementWindow, targetMl: Int, imperial: Bool) -> WaterSnap {
        let loggedMl = hydrationDailyMl(readings
            .filter {
                $0.metric_type == "other"
                    && ($0.custom_metric ?? "").trimmingCharacters(in: .whitespaces).lowercased() == "hydration"
                    && measurementContains($0.measured_at, window)
            }) ?? 0
        let originals=readings.filter { isHydration($0) && measurementContains($0.measured_at, window) }
        let unavailable = !originals.isEmpty && originals.allSatisfy { hydrationMl($0) == nil }
        let quick = waterQuickAdds(imperial).first ?? ("+200 ml", 200)
        return WaterSnap(
            loggedMl: Int(loggedMl.rounded()),
            targetMl: targetMl,
            display: unavailable ? WATER_UNAVAILABLE : formatWater(loggedMl, imperial),
            unit: targetMl > 0 ? formatWater(Double(targetMl), imperial) : "",
            quickAddMl: Int(quick.1.rounded()),
            quickAddLabel: quick.0
        )
    }

    /// When the reading the accessory families show was TAKEN, and its metric: the head of the
    /// vitals — the newest series other than hydration (see `vitalsFrom`). nil / nil with none, or
    /// with an unreadable `measured_at`: an unknown age is never "now".
    private static func latestReadingStamp(_ latestPerSeries: [MeasurementOut]) -> (at: Int64?, metric: String?) {
        guard let head = latestPerSeries.first(where: { !isHydration($0) }),
              let at = isoMillis(head.measured_at) else { return (nil, nil) }
        return (at, head.metric_type)
    }

    /// The one hydration predicate for the vitals and their stamp, which must agree. (`waterSnap`
    /// also trims whitespace: widening the vitals' test to match is a behaviour change, not made here.)
    private static func isHydration(_ m: MeasurementOut) -> Bool {
        m.metric_type == "other" && (m.custom_metric ?? "").lowercased() == "hydration"
    }

    /// The glucose series' key — `seriesKeyOf` yields the bare metric type for a non-custom metric.
    private static let glucoseKey = "blood_glucose"

    /// What the health-store mapping posts, and so the unit to assume before any series exists.
    private static let glucoseFallbackUnit = "mmol/L"

    /// Patch pushed glucose readings into the cached snapshot LOCALLY — no network at all.
    ///
    /// This is the point of the background-delivery path. [refreshMeasurements] is already the
    /// "fast" refresh, but it still costs two API round trips, and a CGM delivers roughly every
    /// minute — re-fetching the series each time would be absurd. So a pushed reading moves the
    /// glanceable surfaces immediately, in milliseconds, while the actual POST is batched behind
    /// the observer's debounce. A later [refreshMeasurements] reconciles against the server and
    /// overwrites whatever we patched here, so a dropped or rejected reading self-corrects rather
    /// than sticking on the widget forever.
    ///
    /// (Android pushes to the watch separately here; on iOS WidgetKit's accessory families ARE the
    /// complications, so reloading the timelines covers the wrist too.)
    ///
    /// No-ops with no cached snapshot: the full refresh has never run, so there is no agenda/meds
    /// to preserve and writing one now would leave a half-empty snapshot over nothing — the same
    /// rule [refreshMeasurements] applies.
    ///
    /// Twin: Kotlin `applyGlucoseReading` (android/…/widget/WidgetRefresh.kt).
    static func applyGlucoseReadings(_ drafts: [MeasurementCreate], context: FormatContext = DateFormatPrefs.context) {
        let ordered = drafts.sorted { ($0.measured_at ?? "") < ($1.measured_at ?? "") }
        guard let newest = ordered.last else { return }
        var snap = WidgetSnapshotStore.read()
        guard !snap.familyId.isEmpty else { return }

        let vital = snap.vitals.first { $0.key == glucoseKey }
        // The unit the user actually SEES: the existing series' unit where there is one, else what
        // the drafts carry. Never hardcoded — a mg/dL user's widget must not silently switch units
        // the moment a background reading lands.
        let seriesUnit = vital?.unit ?? ""
        let unit = seriesUnit.isEmpty ? (newest.unit ?? glucoseFallbackUnit) : seriesUnit
        guard let value = metricValueOrNull("blood_glucose",newest.value,newest.unit,unit) else { return }
        // The canonical reading figure (web `formatReading`), the same text a full refresh writes.
        let shown = fmtReadingValue(value)
        let date = fmtDate(newest.measured_at, context: context)

        // Only touch the head row when it is ALREADY the glucose row. Promoting it here would
        // invent an ordering the next full refresh disagrees with (that orders by measured_at
        // across every series).
        let glucoseTitle = prettyMetric(glucoseKey, nil)
        if let first = snap.measurements.first, first.title == glucoseTitle {
            snap.measurements[0].sub = ["\(shown) \(unit)", date]
                .filter { !$0.isEmpty }
                .joined(separator: " · ")
        }

        let appended = ordered.compactMap { metricValueOrNull("blood_glucose",$0.value,$0.unit,unit) }
        snap.vitals = snap.vitals.map { v in
            guard v.key == glucoseKey else { return v }
            var out = v
            out.value = shown
            out.unit = unit
            out.latest = value
            out.series = Array((v.series + appended).suffix(sparkPointsMax))
            out.status = status(value, v.bandLow, v.bandHigh)
            return out
        }
        // The accessory families show `vitals.first`: when that is the glucose just patched, they
        // age it from THIS reading's time, or a fresh reading would blank on the last one's deadline
        // and a stale one would outlive its own. (Kotlin re-stamps when it patched its head row.)
        if snap.vitals.first?.key == glucoseKey, let at = newest.measured_at.flatMap(isoMillis) {
            stampLatestReading(&snap, at: at, metric: glucoseKey,
                               zone: snap.zone.flatMap(TimeZone.init(identifier:)) ?? displayZone(context), context: context)
        }

        WidgetSnapshotStore.write(snap)
        WidgetCenter.shared.reloadAllTimelines()
    }

    /// Derive the vitals slice. Shared by the full and fast paths so the two can't disagree about
    /// what a reading means. Shown in the account's display unit (`measurementForAccount`);
    /// TWIN: Android `widgetApiVitals`.
    static func vitalsFrom(
        _ latestPerSeries: [MeasurementOut],
        bySeries: [String: [MeasurementOut]],
        policies: [String: SummaryState],
        me: Me? = nil
    ) -> [VitalSnap] {
        latestPerSeries
            .filter { !isHydration($0) }
            .prefix(vitalSeries)
            .map { original in
                let key=measurementComputationKey(original)
                guard let latest=measurementForAccount(original, me) else {
                    return VitalSnap(key:key,label:prettyMetric(original.metric_type,original.custom_metric).uppercased(),value:"—",unit:original.unit ?? "",delta:"",deltaTone:"muted",status:"unavailable",tone:metricTone(original.metric_type,original.custom_metric),series:[])
                }
                let series = (bySeries[key] ?? [])
                    .sorted { $0.measured_at < $1.measured_at }
                    .suffix(sparkPointsMax)
                    .compactMap { measurementForAccount($0, me)?.value }
                let policy = policies[original.id] ?? .unavailable(SUMMARY_UNAVAILABLE)
                var delivered: ResolvedRangeOut? = nil
                if case .ready(let summary) = policy { delivered = summary.resolved_range }
                let range = drawableBand(effectiveRange(delivered, latest.metric_type, latest.unit))
                let (delta, deltaTone) = summaryDeltaPill(policy, latest.metric_type, latest.custom_metric, latest.unit)
                return VitalSnap(
                    key: key,
                    label: prettyMetric(latest.metric_type, latest.custom_metric).uppercased(),
                    value: latest.display().components(separatedBy: " ").first ?? latest.display(),
                    unit: latest.unit ?? "",
                    delta: delta,
                    deltaTone: deltaTone,
                    status: vitalStatus(original, policy),
                    tone: metricTone(latest.metric_type, latest.custom_metric),
                    series: Array(series),
                    bandLow: range.low,
                    bandHigh: range.high,
                    target: range.target,
                    latest: latest.value
                )
            }
    }

    /// What a widget tap says when DossierMD refused its write. Twin: Kotlin `WATER_NOT_LOGGED` /
    /// `DOSE_NOT_LOGGED` (android/…/widget/WidgetActions.kt).
    static let WATER_NOT_LOGGED = "Couldn't log water — open DossierMD to try again"
    static let DOSE_NOT_LOGGED = "Couldn't log that dose — open DossierMD to try again"

    /// [snap] with [held] — the taps DossierMD does not have yet — counted in. A rebuild that showed
    /// the server's figures alone would un-tick a dose the user already tapped, and invite a second
    /// tap. [doses] / [water] say which figures came fresh from the server; a cached one already
    /// carries its taps' own bump. Only taps made on [day] count towards its figures.
    static func withHeldTaps(_ snap: WidgetSnapshot, _ held: [PendingWidgetAction], day: String, zone: TimeZone,
                             doses: Bool, water: Bool, imperial: Bool) -> WidgetSnapshot {
        var out = snap
        for tap in held where isoDate(tap.at, in: zone) == day {
            switch tap.kind {
            case .dose:
                if doses { out = out.withDoseLogged(tap.supplementId) }
            case .water:
                // "Unavailable": the day holds water in a unit nothing can add to.
                guard water, var total = out.water, total.display != WATER_UNAVAILABLE else { continue }
                total.loggedMl += tap.amountMl
                total.display = formatWater(Double(total.loggedMl), imperial)
                out.water = total
            }
        }
        return out
    }

    /// [snap] with the counts of [taps] — saved by another refresh's drain during this one's reads —
    /// kept from [current], which carries their bump. The reads may have crossed the save, so each is
    /// the larger of the two counts, never the sum. Twin: Kotlin `keepingTapCount`.
    static func keepingTapCounts(_ snap: WidgetSnapshot, of taps: [PendingWidgetAction], in current: WidgetSnapshot,
                                 zone: TimeZone, imperial: Bool) -> WidgetSnapshot {
        var out = snap
        let fresh = widgetFreshness(current, nowMs: widgetEpochMs(Date()), zone: zone)
        for tap in taps {
            switch tap.kind {
            case .dose:
                func count(_ s: WidgetSnapshot) -> Int? { s.meds.first { $0.id == tap.supplementId }?.dosesToday }
                guard fresh.day, let kept = count(current), let read = count(out), read < kept else { continue }
                for _ in read ..< kept { out = out.withDoseLogged(tap.supplementId) }
            case .water:
                guard fresh.water, let kept = current.water?.loggedMl, var total = out.water,
                      total.loggedMl < kept, total.display != WATER_UNAVAILABLE else { continue }
                total.loggedMl = kept
                total.display = formatWater(Double(kept), imperial)
                out.water = total
            }
        }
        return out
    }

    /// Send the widget's queued taps, then say whether the snapshot may be rebuilt.
    ///
    /// Single-flight: the foreground can start two refreshes at once (the reminder poll and the
    /// fast path, which rebuilds on a new day), and both would send the same queued taps. The second
    /// waits for the running drain and takes its answer. A cancelled caller (a background run that
    /// iOS is ending) stops the drain at once; the taps stay queued, and a caller still running
    /// starts another drain.
    private static func drainPendingActions(repo: DossierMDRepository, session: Session) async -> Bool {
        var mayRefresh = true
        while true {
            let drain = sharedDrain { await sendPendingActions(repo: repo, session: session) }
            let answer = await withTaskCancellationHandler { await drain.value } onCancel: { drain.cancel() }
            mayRefresh = mayRefresh && answer
            guard drain.isCancelled, !Task.isCancelled else { return mayRefresh }
        }
    }

    /// Perform the quick-logs the widget queued, through the SAME offline-capable repository
    /// wrappers the in-app editors use — one definition of a quick-log, and the write still queues
    /// for idempotent replay if the phone is offline.
    ///
    /// **A tap leaves the App Group only once its write is settled** (`WidgetActionQueue.remove`):
    /// `.SYNCED`, handed to the repository's offline queue (which owns it from there), or refused by
    /// DossierMD (`isRefused`) — dropped AND said so (`WATER_NOT_LOGGED` / `DOSE_NOT_LOGGED`),
    /// because a refusal is the same answer every time. Every other failure keeps the tap for the
    /// next drain. A re-send is safe: the tap carries one key from the moment it was made.
    ///
    /// A captured tap waits for its verdict, as Android's widget write does (`awaitSync`). Refused, its
    /// entry stays in the offline queue for review, which `quickLog` says; the tap leaves the tile
    /// (`withholdFigures`).
    ///
    /// Returns false — do not rebuild — while the widgets are locked or their session has changed,
    /// and when a tap was left with the offline queue: the server does not have it yet, and its
    /// figures would replace the tap's bump. TWIN: Android refreshAfterWrite. A tap that stays here
    /// does not stop the rebuild; it is counted in instead (`withHeldTaps`).
    private static func sendPendingActions(repo: DossierMDRepository, session: Session) async -> Bool {
        guard WidgetSnapshotStore.read().appCanWrite(lockArmed: repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled(),
                                                     hasSession: repo.hasSession()) else { return false }
        // Before the queue is touched: with no person to write for, every tap stays where it is.
        guard let memberId = session.selfMemberId else { return true }
        let familyId = session.activeFamilyId
        let context = resolveFormatContext(accountFormatPreferences(session.me), deviceDisplayRuntime())
        let zone = displayZone(context)
        var mayRefresh = true
        // One tap that got no verdict in time is enough: the ones behind it don't each wait as well.
        var awaitSync = true
        for action in WidgetActionQueue.pending() {
            guard widgetGenerationIsCurrent(action.sessionGeneration, WidgetSnapshotStore.read().sessionGeneration ?? "") else { return false }
            guard WidgetSnapshotStore.read().appCanWrite(lockArmed: repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled(),
                                                     hasSession: repo.hasSession()) else { return false }
            // Discarded by the user while the taps ahead of it were being sent.
            guard WidgetActionQueue.pending().contains(where: { $0.idempotencyKey == action.idempotencyKey }) else { continue }
            do {
                let outcome = try await CaptureIdentity.$idempotencyKey.withValue(action.idempotencyKey) {
                    switch action.kind {
                    case .water:
                        return try await repo.logMeasurement(
                            familyId,
                            MeasurementCreate(
                                member_id: memberId,
                                metric_type: "other",
                                value: Double(action.amountMl),
                                unit: "ml",
                                // The tap's OWN time, not now — a glass logged at breakfast belongs to
                                // breakfast even if the app only ran at lunch.
                                measured_at: hydrationMeasuredAt(isoDate(action.at, in: zone), now: action.at, context: context),
                                source: "manual",
                                custom_metric: "hydration"
                            ),
                            // Headless, as Android's widget writes are: this drain also runs in background
                            // launches with no recovery loop to clear a known-offline latch. The tap's
                            // own key, so a re-drain replays this glass rather than adding one.
                            headless: true,
                            idempotencyKey: action.idempotencyKey,
                            awaitSync: awaitSync,
                            dayLogZone: zone
                        )
                    case .dose:
                        return try await repo.logSupplementIntake(
                            familyId,
                            action.supplementId,
                            // The tap's own instant too: left empty, the repository stamps the DRAIN
                            // time, and a dose ticked at 08:00 was recorded at whenever the app next ran.
                            SupplementIntakeCreate(source: "manual", taken_at: isoInstant(action.at)),
                            headless: true,
                            idempotencyKey: action.idempotencyKey,
                            awaitSync: awaitSync
                        )
                    }
                }
                if outcome != .SYNCED { mayRefresh = false; awaitSync = false }
                noteSaved(action)
                WidgetActionQueue.remove(action)
            } catch is RefusedForReviewError {
                WidgetActionQueue.remove(action)
                withholdFigures(of: [action])
            } catch {
                if isRefused(error) {
                    WidgetActionQueue.remove(action)
                    withholdFigures(of: [action])
                    // Its reminder was taken down for the tap.
                    if action.kind == .dose { await Reminders.pollNow() }
                    let message = action.kind == .water ? WATER_NOT_LOGGED : DOSE_NOT_LOGGED
                    Task { @MainActor in OfflineState.shared.toast = message }
                } else if isUndelivered(error) {
                    WidgetActionQueue.recordUndelivered(action)
                } else if OfflinePolicy.isTransportFailure(error) {
                    // No connection: the taps behind this one would each wait out the same deadline.
                    break
                }
            }
        }
        await StuckWidgetTaps.shared.reload()
        return mayRefresh
    }

    /// Taps leave the queue without being counted by DossierMD, but the tiles still count them, and the
    /// next rebuild may not get through. The figures they are in are withheld, not corrected, until the
    /// next read.
    static func withholdFigures(of taps: [PendingWidgetAction]) {
        WidgetSnapshotStore.write(WidgetSnapshotStore.read(), merging: { _, current, _ in
            var out = current
            if taps.contains(where: { $0.kind == .dose }) { out.syncedAt = nil }
            if taps.contains(where: { $0.kind == .water }) { out.readingsSyncedAt = nil }
            return out
        })
        WidgetCenter.shared.reloadAllTimelines()
    }

    /// The send was answered without a verdict on the tap — a sign-in page's 2xx, a proxy's page, a
    /// 5xx — or this device could not save it. Unlike a lost connection it may never clear by itself, so
    /// it is counted, and the app shows a tap that keeps meeting one (`StuckWidgetTapsNotice`).
    private static func isUndelivered(_ error: Error) -> Bool {
        if error is DecodingError || error is CaptureStorageError { return true }
        guard let api = error as? ApiError else { return false }
        return replayUnreachable(api.status, api.contentType)
    }

    /// DossierMD itself refused the write — its own JSON 4xx: the supplement was deleted on another
    /// device (404), a validation error (422), this role may not log (403). The same tap gets the
    /// same answer every time, so it is not kept.
    ///
    /// Nothing else is a refusal, and everything else stays queued: a write the repository could
    /// neither send nor capture (no offline queue while signed out or locked, a capture that could
    /// not be sealed or whose queue a sign-out retired), a cancellation, a JSON 401 (the session is
    /// being renewed or ended — an ended one clears this queue with it), a 408 or 429 asking for
    /// later, and an appliance's non-JSON 4xx page, which says nothing about the tap — the offline
    /// replay's rule (`replayUnreachable`). Treating "anything else" as refused dropped taps that
    /// reached neither DossierMD nor the offline queue.
    private static func isRefused(_ error: Error) -> Bool {
        guard let api = error as? ApiError, (400 ..< 500).contains(api.status),
              ![401, 408, 429].contains(api.status) else { return false }
        return !replayUnreachable(api.status, api.contentType)
    }

    private static let drainLock = NSLock()
    private static var runningDrain: Task<Bool, Never>?
    private static var savedTotal = 0
    private static var recentlySaved: [(tap: PendingWidgetAction, number: Int)] = []

    /// How many taps the drains have saved: taken before a refresh's reads, for [savedTaps].
    private static func savedCount() -> Int {
        drainLock.lock()
        defer { drainLock.unlock() }
        return savedTotal
    }

    /// The taps saved after [count] was taken. Numbered, not timed: a clock set back would miss one.
    private static func savedTaps(after count: Int) -> [PendingWidgetAction] {
        drainLock.lock()
        defer { drainLock.unlock() }
        return recentlySaved.filter { $0.number > count }.map(\.tap)
    }

    /// Call BEFORE the tap leaves the queue, so no write can see it neither held nor saved.
    private static func noteSaved(_ action: PendingWidgetAction) {
        drainLock.lock()
        savedTotal += 1
        // The queue holds at most 32 taps: more than one refresh can overlap.
        if recentlySaved.count >= 64 { recentlySaved.removeFirst() }
        recentlySaved.append((action, savedTotal))
        drainLock.unlock()
    }

    /// [stamp] is later than [startedAt]. One later than now is a clock that was set back, not a
    /// later read, and must not freeze the widgets. Twin: Kotlin refreshWidget / refreshMeasurements.
    private static func isNewer(_ stamp: Int64?, than startedAt: Int64) -> Bool {
        guard let stamp else { return false }
        return stamp > startedAt && stamp <= widgetEpochMs(Date())
    }

    /// The running drain, or [drain] started as the running one.
    private static func sharedDrain(_ drain: @escaping @Sendable () async -> Bool) -> Task<Bool, Never> {
        drainLock.lock()
        defer { drainLock.unlock() }
        if let runningDrain { return runningDrain }
        let task = Task {
            let mayRefresh = await drain()
            endDrain()
            return mayRefresh
        }
        runningDrain = task
        return task
    }

    private static func endDrain() {
        drainLock.lock()
        runningDrain = nil
        drainLock.unlock()
    }

    /// [date]'s wall-clock "HH:mm" in [zone] — the clock the next item is picked against.
    static func clock(_ date: Date, in zone: TimeZone) -> String {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.timeZone = zone
        fmt.dateFormat = "HH:mm"
        return fmt.string(from: date)
    }

    /// The time is written out here because the extension cannot read the account's time format.
    private static func stampLatestReading(_ snap: inout WidgetSnapshot, at: Int64?, metric: String?,
                                           zone: TimeZone, context: FormatContext) {
        snap.latestReadingAt = at
        snap.latestReadingMetric = metric
        snap.latestReadingTime = at.map { ms in
            fmtTime(clock(Date(timeIntervalSince1970: Double(ms) / 1000), in: zone), context: context)
        }
    }

    /// An instant as the API's ISO-8601 (UTC, whole seconds) — what `taken_at` carries.
    private static func isoInstant(_ date: Date) -> String {
        let fmt = ISO8601DateFormatter()
        fmt.formatOptions = [.withInternetDateTime]
        return fmt.string(from: date)
    }

    /// Wipe every widget surface — logout and duress. Twin: Kotlin `clearWidgets`.
    static func clear() {
        WidgetSnapshotStore.clear()
        WidgetActionQueue.clear()
        Task { @MainActor in StuckWidgetTaps.shared.reload() }
        WidgetCenter.shared.reloadAllTimelines()
    }

    // MARK: - Derivations

    /// Newer-half vs older-half mean, rendered as the design's "▼ 4" pill and toned by SEMANTICS —
    /// a falling resting heart rate is sage-good, a rising one ochre-concerning. Same rule as
    /// `metricGoodDirection` drives in the app, so the widget and the chart never disagree.
    private static func pill(_ diff: Double, _ metric: String, _ custom: String?) -> (String, String) {
        if abs(diff) < 0.01 { return ("—", "muted") }
        let arrow = diff > 0 ? "▲" : "▼"
        let magnitude = abs(diff) >= 10
            ? String(Int(abs(diff).rounded()))
            : String(format: "%.1f", abs(diff))
        let good = metricGoodDirection(metric, custom)
        let tone: String
        switch good {
        case "higher": tone = diff > 0 ? "sage" : "ochre"
        case "lower": tone = diff < 0 ? "sage" : "ochre"
        default: tone = "steel"
        }
        return ("\(arrow) \(magnitude)", tone)
    }

    /// A vital's widget status: a formatter over the one per-reading classifier — the
    /// latest reading's OWN canonical values against the delivered server policy (`readingStatus`;
    /// BP on both values, high winning a split). No policy → blank. Twin: android `vitalStatus`.
    static func vitalStatus(_ original: MeasurementOut, _ policy: SummaryState) -> String {
        switch readingStatus(original, policy) {
        case "high": return "HIGH"
        case "low": return "LOW"
        case "normal": return "IN RANGE"
        default: return ""
        }
    }

    /// The vital's delta pill from the SERVER summary trend of its exact scope, in the
    /// shown unit; no summary trend → no figure ("", muted) — never a sampled half-mean.
    /// Twin: android `summaryDeltaPill`.
    static func summaryDeltaPill(_ policy: SummaryState, _ metric: String, _ custom: String?, _ unit: String?) -> (String, String) {
        guard case .ready(let summary) = policy else { return ("", "muted") }
        let shown: SeriesSummaryOut?
        if let unit, !unit.isEmpty { shown = summaryForDisplay(summary, unit) } else { shown = summary }
        guard let diff = shown?.trend?.delta else { return ("", "muted") }
        return pill(diff, metric, custom)
    }

    /// The label-only policy for each vital's latest reading (its own account day), live only.
    private static func widgetPolicies(_ api: ApiService, _ familyId: String, _ latest: [MeasurementOut],
                                       _ zone: TimeZone) async -> [String: SummaryState] {
        var out: [String: SummaryState] = [:]
        for original in latest.filter({ !isHydration($0) }).prefix(vitalSeries) {
            guard let scope = visibleSpanScope([original], zone) else { continue }
            let rows = await bounded {
                try await api.measurementsSummary(familyId, memberId: scope.memberId, metricType: scope.metric,
                    customMetric: scope.customMetric, start: scope.window.start, end: scope.window.end,
                    tz: scope.window.tz, histBins: scope.histBins, agpSlots: scope.agpSlots)
            }
            out[original.id] = rows.map { summaryForScope(selectScopeSummary($0, scope), scope) } ?? .unavailable(SUMMARY_UNAVAILABLE)
        }
        return out
    }

    /// IN RANGE / HIGH / LOW against the effective band, or blank for a metric we don't band. B3 (user-owned
    /// ranges): IN RANGE needs BOTH edges; with one edge only HIGH / LOW is reported, otherwise blank.
    private static func status(_ value: Double, _ low: Double?, _ high: Double?) -> String {
        if let high, value > high { return "HIGH" }
        if let low, value < low { return "LOW" }
        return low != nil && high != nil ? "IN RANGE" : ""
    }
}
