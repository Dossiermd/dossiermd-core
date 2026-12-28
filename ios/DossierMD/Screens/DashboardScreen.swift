import SwiftUI

// Port of android ui/Screens.kt — DashboardScreen (the family dashboard) + the shared
// one-line helpers `humanizeAction` (also used by AuditScreen) and `memberSubtitle`
// (also used by PersonScreen).

// --- Dashboard ------------------------------------------------------------

struct DashboardScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let onOpenHistory: () -> Void
    let onOpenConnections: () -> Void
    let onOpenPeople: () -> Void
    var onOpenNotifications: () -> Void = {}

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var notifications: LoadState<[NotificationOut]> = .loading
    @State private var activity: LoadState<[AuditEntryOut]> = .loading
    @State private var bpSummary: LoadState<ScopedSummaryState> = .loading
    @State private var events: LoadState<[EventOut]> = .loading

    var body: some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        let selfId = session.selfMemberId
        let bpScope = selfId.map { summaryScope($0, "blood_pressure", nil, nil, measurementFetchBounds(TimeRangeSel(preset: "90d"))) }
        let bpKey = summaryScopeKey(fid, bpScope)

        // --- Highlights (mirror the web dashboard) ---
        let todayStr = today()
        let in7 = isoDate(Calendar.current.date(byAdding: .day, value: 7, to: Date()) ?? Date())
        let scheduled = (events.value ?? []).filter { $0.status == "scheduled" }
        let upcoming7 = scheduled.filter { $0.scheduled_for >= todayStr && $0.scheduled_for <= in7 }
        let upcomingAppointments = upcoming7.filter { $0.event_type == "appointment" }.count
        let overdueEvents = scheduled.filter { $0.scheduled_for < todayStr }.count
        let connectedCount = (members.value ?? []).filter { !($0.linked_unit_name ?? "").isEmpty }.count
        // The BP tile reads the server's complete summary of the window: `latest` is one reading, so a
        // systolic is never paired with another reading's diastolic, and the trend is the server's own.
        let bp: SeriesSummaryOut? = { if case .ready(let s)? = scopedSummary(bpSummary, bpKey) { return s }; return nil }()
        let bpValue: String = {
            guard let bp, !bp.latest_observation_excluded, let latest = bp.latest, let dia = latest.value2 else { return "—" }
            return "\(Int(latest.value.rounded()))/\(Int(dia.rounded()))"
        }()
        let bpTrend = bp?.trend.map { bpTrendText($0.delta) }

        ScreenColumn("Hi, \(session.me.display_name)", eyebrow: "Family dashboard") {
            UrgentReadings(repo: repo, familyId: fid, country: session.me.country).id(fid)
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
        // The BP tile is "you", so only the signed-in person's blood pressure is read.
        .loadTask(id: bpKey, into: $bpSummary) {
            guard let bpScope else { return ScopedSummaryState(key: bpKey, state: .unavailable(SUMMARY_UNAVAILABLE)) }
            return ScopedSummaryState(key: bpKey, state: await repo.measurementSummaryState(fid, bpScope))
        }
        // Events rely on the server's default window (all future + last 366d), which is exactly
        // the dashboard's need (upcoming 7d + recent overdue) — no all-time scan.
        .loadTask(id: "\(fid)|\(refresh)", into: $events) {
            try await repo.api.events(fid)
        }
    }
}

/// The server's systolic trend in words: under 2 mmHg either way is steady.
func bpTrendText(_ delta: Double) -> String {
    if abs(delta) < 2 { return "→ steady" }
    return delta < 0 ? "↓ improving" : "↑ rising"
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
