import SwiftUI

// Port of android ui/Screens.kt — DashboardScreen (the family dashboard) + the shared
// one-line helpers `humanizeAction` (also used by AuditScreen) and `memberSubtitle`
// (also used by PersonScreen). The getting-started welcome wizard the dashboard hosts
// lives in Screens/Onboarding.swift (GettingStartedCard).

// --- Dashboard ------------------------------------------------------------

struct DashboardScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let onOpenHistory: () -> Void
    let onOpenConnections: () -> Void
    let onOpenPeople: () -> Void
    var onOpenNotifications: () -> Void = {}
    /// Open an in-app route (the getting-started recap's Open buttons).
    var onOpen: (String) -> Void = { _ in }

    @ObservedObject private var welcomeWizard = WelcomeWizard.shared
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0

    // The records/documents fetches exist ONLY to drive the getting-started wizard (shown once,
    // for a fresh account). Its dismissal is the SYNCED `onboarding.welcome` field, so
    // finishing/skipping on one device suppresses it everywhere; "Replay setup" (Settings)
    // forces it open regardless. When retired, we stop fetching those lists on every
    // dashboard open.
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var notifications: LoadState<[NotificationOut]> = .loading
    @State private var activity: LoadState<[AuditEntryOut]> = .loading
    @State private var records: LoadState<[RecordOut]> = .loading
    @State private var documents: LoadState<[DocumentOut]> = .loading
    @State private var medications: LoadState<[SupplementOut]> = .loading
    @State private var measurements: LoadState<[MeasurementOut]> = .loading
    @State private var bpDaily: LoadState<MeasurementDailyResponse> = .loading
    @State private var events: LoadState<[EventOut]> = .loading

    var body: some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        let selfId = session.selfMemberId
        let forceWelcome = welcomeWizard.forceOpen
        let gsActive = session.onboarding["welcome"] == nil || forceWelcome
        let measurementWindow = measurementFetchBounds(TimeRangeSel(preset: "90d"))
        let bucketBounds = measurementBucketBounds(measurementWindow)
        let measurementKey = "\(fid)|\(selfId ?? "")|\(measurementWindow.start)|\(measurementWindow.end)|\(measurementWindow.tz)"

        // --- Highlights (mirror the web dashboard) ---
        let todayStr = today()
        let in7 = isoDate(Calendar.current.date(byAdding: .day, value: 7, to: Date()) ?? Date())
        let scheduled = (events.value ?? []).filter { $0.status == "scheduled" }
        let upcoming7 = scheduled.filter { $0.scheduled_for >= todayStr && $0.scheduled_for <= in7 }
        let upcomingAppointments = upcoming7.filter { $0.event_type == "appointment" }.count
        let overdueEvents = scheduled.filter { $0.scheduled_for < todayStr }.count
        let connectedCount = (members.value ?? []).filter { !($0.linked_unit_name ?? "").isEmpty }.count
        // The BP tile reads the DAY rollup: a bucket's `last` carries ITS OWN `value2_last` (the
        // systolic and diastolic of the same reading), so the tile can never pair a systolic with
        // an unrelated diastolic — and it costs no raw-row decrypt. A unit whose rollups are
        // missing or rebuilding falls back to the raw readings already fetched here.
        let bpDays = (bpDaily.value?.days ?? []).sorted { $0.day < $1.day }
        let useBpRollup = bucketBounds != nil && canRenderBuckets(bpDaily.value?.coverage) && !bpDays.isEmpty
        let selfBp = (measurements.value ?? [])
            .filter { $0.member_id == selfId && $0.metric_type == "blood_pressure" && measurementContains($0.measured_at, measurementWindow) }
            .sorted { $0.measured_at < $1.measured_at }
        let latestBp = latestMeasurementForComputation(selfBp)
        let bpValue: String = {
            if useBpRollup, let d = bpDays.last {
                guard let sys=d.last, let dia=d.value2_last, measurementBucketLatestAvailable(d) else { return "—" }
                return "\(Int(sys.rounded()))/\(Int(dia.rounded()))"
            }
            guard let latestBp, let dia=latestBp.value2 else { return "—" }
            return "\(Int(latestBp.value.rounded()))/\(Int(dia.rounded()))"
        }()
        let bpTrend = bpTrendText(useBpRollup ? bpDays.compactMap { $0.mean } : selfBp.compactMap { measurementForComputation($0)?.value })

        ScreenColumn("Hi, \(session.me.display_name)", eyebrow: "Family dashboard") {
            Group {
                UrgentReadings(repo: repo, familyId: fid, country: session.me.country).id(fid)
                GettingStartedCard(
                    vm: vm,
                    session: session,
                    forceOpen: forceWelcome,
                    members: members.value,
                    records: records.value,
                    measurements: measurements.value,
                    // Switched off, the read never runs: that is "none". Not knowing yet is a wait.
                    documents: session.flag("documents") || session.flagResolution != .resolved ? documents.value : [],
                    medications: session.flag("medications") ? medications.value : [],
                    onOpen: onOpen
                )
            }
            HStack(alignment: .top, spacing: 12) {
                // Solo declutter: a 1-person unit's "Family members" count is a dead end — the
                // tile reads "My profile" instead (the People route lands there anyway). Twin:
                // web DashboardPage / Android DashboardScreen.
                let solo = soloMembers(session.usage)
                StatCard(
                    label: solo ? "My profile" : "Family members",
                    value: solo ? "You" : "\((members.value ?? []).count)",
                    icon: "person.2",
                    onClick: onOpenPeople,
                    hint: connectedCount > 0 ? "+\(connectedCount) connected" : nil
                )
                StatCard(
                    label: "Upcoming · 7d",
                    value: events.isLoading ? "—" : "\(upcoming7.count)",
                    icon: "calendar",
                    onClick: onOpenNotifications,
                    hint: upcomingAppointments > 0
                        ? "\(upcomingAppointments) appointment" + (upcomingAppointments == 1 ? "" : "s")
                        : nil,
                    tone: .STEEL
                )
            }
            HStack(alignment: .top, spacing: 12) {
                StatCard(
                    label: "Open reminders",
                    value: "\((notifications.value ?? []).filter { !$0.read }.count)",
                    icon: "bell",
                    onClick: onOpenNotifications,
                    hint: overdueEvents > 0 ? "\(overdueEvents) overdue" : nil,
                    tone: .OCHRE
                )
                StatCard(
                    label: "Avg BP · you",
                    value: bpValue,
                    icon: "heart",
                    onClick: onOpenHistory,
                    hint: bpTrend,
                    tone: .CLAY
                )
            }

            SectionCard("Reminders") {
                if notifications.isLoading {
                    ProgressView()
                        .controlSize(.small)
                } else {
                    let due = Array((notifications.value ?? []).filter { $0.kind == "reminder" && !$0.read }.prefix(6))
                    if due.isEmpty {
                        MutedText("Nothing due right now.")
                    } else {
                        ForEach(due) { n in
                            RowItem(
                                title: n.title ?? "Reminder",
                                subtitle: [n.member_name, fmtDate(n.scheduled_for ?? n.due_on)]
                                    .compactMap { $0 }
                                    .joined(separator: " · ") + " · tap to mark read",
                                onClick: {
                                    actions.run("read|\(n.id)", "Could not mark this notification read. Try again.") {
                                        try await repo.api.markNotificationRead(fid, n.id)
                                    } onDone: { refresh += 1 }
                                }
                            )
                        }
                    }
                }
            }

            SectionCard("Recent activity") {
                ListState(state: activity, empty: "No recent activity.", onRetry: { refresh += 1 }) { list in
                    ForEach(list) { a in
                        RowItem(
                            title: humanizeAction(a.action),
                            subtitle: "\(a.actor_label) · \(fmtDate(a.created_at))"
                        )
                    }
                }
            }

            Button(action: onOpenHistory) {
                Text("View family history").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            Button(action: onOpenConnections) {
                Text("Connections").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
        .actionWriteErrors(actions)
        .loadTask(id: fid, into: $members) {
            try await repo.api.members(fid)
        }
        .loadTask(id: "\(fid)|\(refresh)", into: $notifications) {
            try await repo.api.notifications(fid)
        }
        .loadTask(id: "\(fid)|\(refresh)", into: $activity) {
            try await repo.api.auditLog(fid, limit: 8, view: "recent_changes").items
        }
        // Existence probes for the checklist — a single row is all its `isEmpty` needs, and
        // only while the card is still live (documents has no limit param, so gating is the
        // bound).
        .loadTask(id: "\(fid)|\(gsActive)", session: session, flags: [], into: $records) {
            if gsActive { return try await repo.api.records(fid, limit: 1) }
            return []
        }
        .loadTask(id: "\(fid)|\(gsActive)", session: session, flags: ["documents"], into: $documents) {
            if gsActive { return try await repo.api.documents(fid, ungrouped: true) }
            return []
        }
        .loadTask(id: "\(fid)|\(gsActive)", session: session, flags: ["medications"], into: $medications) {
            if gsActive { return try await repo.api.supplements(fid, includeInactive: true, kind: "medication") }
            return []
        }
        // Scope the dashboard's measurements to the signed-in person (the BP tile is "you") and
        // let the server's default 90-day window bound it — was a family-wide, all-time scan.
        .loadTask(id: measurementKey, into: $measurements) {
            guard let selfId else { return [] }
            return try await repo.api.measurements(fid, memberId: selfId, start: measurementWindow.start,
                end: measurementWindow.end, maxPoints: 1000, tz: measurementWindow.tz)
        }
        // One Tier-0 aggregate series (90 day buckets) for the BP tile — a DAY call site: it
        // folds to one value per day before doing anything, so the bucket IS its input.
        .loadTask(id: measurementKey + "|bp", into: $bpDaily) {
            guard let selfId, let bucketBounds else { return MeasurementDailyResponse(coverage: RollupCoverage()) }
            return try await repo.api.measurementsDaily(
                fid, memberId: selfId, metricType: "blood_pressure", grain: "day",
                start: bucketBounds.start, end: bucketBounds.end
            )
        }
        // Events rely on the server's default window (all future + last 366d), which is exactly
        // the dashboard's need (upcoming 7d + recent overdue) — no all-time scan.
        .loadTask(id: "\(fid)|\(refresh)", into: $events) {
            try await repo.api.events(fid)
        }
    }
}

/// Newer-vs-older systolic mean over the self BP series — "→ steady"/"↓ improving"/"↑ rising",
/// or nil below 4 points (the Android `bpTrend` run block). Takes the systolic values so it
/// works over raw readings or over day-bucket means alike.
private func bpTrendText(_ sys: [Double]) -> String? {
    if sys.count < 4 { return nil }
    let mid = sys.count / 2
    let older = sys.prefix(mid).reduce(0, +) / Double(mid)
    let newer = sys.dropFirst(mid).reduce(0, +) / Double(sys.count - mid)
    let diff = newer - older
    if abs(diff) < 2 { return "→ steady" }
    return diff < 0 ? "↓ improving" : "↑ rising"
}

/// "record_create" → "Record create" (audit actions). Internal (not fileprivate) because the
/// Kotlin file-private lived beside AuditScreen in one Screens.kt — on iOS AuditScreen.swift
/// reuses this same definition.
func humanizeAction(_ action: String) -> String {
    let s = action.replacingOccurrences(of: "_", with: " ")
    guard let first = s.first else { return s }
    return String(first).uppercased() + String(s.dropFirst())
}

// --- People ---------------------------------------------------------------

/// One-line descriptor shared by the People list and the person header.
func memberSubtitle(_ m: MemberDto) -> String {
    let kind: String
    if m.is_self {
        kind = "You"
    } else if let linked = m.linked_unit_name {
        kind = "Linked · \(linked)"
    } else if m.user_id != nil {
        kind = "Has login"
    } else {
        kind = "Managed"
    }
    // Deceased: a lifespan ("1941–2025") instead of a running "b. year".
    let life: String?
    if m.is_deceased, let birthYear = m.birth_year, let deceasedOn = m.deceased_on {
        life = "\(birthYear)\u{2013}\(m.deceased_on_approximate ? "~" : "")\(String(deceasedOn.prefix(4)))"
    } else if m.is_deceased {
        life = [m.birth_year.map { "b. \($0)" }, "deceased"].compactMap { $0 }.joined(separator: " · ")
    } else {
        life = m.birth_year.map { "b. \($0)" }
    }
    return [
        kind,
        m.relationship_label,
        m.sex.map { String($0.prefix(1)).uppercased() + String($0.dropFirst()) },
        life,
    ]
    .compactMap { $0 }
    .joined(separator: " · ")
}
