import SwiftUI

// Port of android ui/CaregiverScreen.kt.

/**
 * Caregiver overview — a per-member health pulse (overdue appointments, upcoming appointments,
 * recent abnormal/critical labs, supplement adherence). Reads the server-side aggregation and
 * surfaces the people who need attention first. TWIN: web `CaregiverPage.tsx`.
 */
struct CaregiverScreen: View {
    let vm: MainViewModel
    let session: Session
    var onOpenCalendar: ((String) -> Void)? = nil
    var onOpenMedications: ((String) -> Void)? = nil
    var onAddPerson: (() -> Void)? = nil
    let onOpenPerson: (String) -> Void

    var body: some View {
        CaregiverOverviewRead(
            vm: vm, session: session, onOpenCalendar: onOpenCalendar, onOpenMedications: onOpenMedications,
            onAddPerson: onAddPerson, onOpenPerson: onOpenPerson
        )
        // A switch of family starts over: the old family's names never stay up meanwhile.
        .id(session.activeFamilyId)
    }
}

private struct CaregiverOverviewRead: View {
    let vm: MainViewModel
    let session: Session
    let onOpenCalendar: ((String) -> Void)?
    let onOpenMedications: ((String) -> Void)?
    let onAddPerson: (() -> Void)?
    let onOpenPerson: (String) -> Void

    @State private var overview: LoadState<CaregiverOverviewOut> = .loading
    @State private var retry = 0
    @ObservedObject private var offline = OfflineState.shared

    var body: some View {
        let fid = session.activeFamilyId
        ScreenColumn("Caregiver overview", eyebrow: "Care") {
            CaregiverOverviewBody(
                overview: overview,
                canAddPerson: caregiverCanAddPerson(session.usage, canEdit(session))
                    && !session.me.is_demo && !offline.offline,
                onRetry: { retry += 1 },
                onOpenPerson: onOpenPerson,
                onOpenCalendar: onOpenCalendar,
                onOpenMedications: onOpenMedications,
                onAddPerson: onAddPerson
            )
        }
        .loadTask(id: "\(fid)|\(retry)", into: $overview) { try await vm.repo.api.caregiverOverview(fid) }
    }
}

/// The overview itself. TWIN: web `CaregiverPage.tsx` ↔ Android `CaregiverOverviewBody`.
struct CaregiverOverviewBody: View {
    let overview: LoadState<CaregiverOverviewOut>
    let canAddPerson: Bool
    let onRetry: () -> Void
    let onOpenPerson: (String) -> Void
    var onOpenCalendar: ((String) -> Void)? = nil
    var onOpenMedications: ((String) -> Void)? = nil
    var onAddPerson: (() -> Void)? = nil

    var body: some View {
        ListState(state: overview, empty: caregiverSoloNote, onRetry: onRetry) { data in
            let solo = caregiverIsSolo(data.members)
            if solo {
                SectionCard {
                    MutedText(caregiverSoloNote)
                    if let me = data.members.first {
                        Button("View my health") { onOpenPerson(me.member_id) }.buttonStyle(.bordered)
                    }
                    if canAddPerson, let onAddPerson {
                        Button("Add a person", action: onAddPerson).buttonStyle(.borderedProminent)
                    }
                }
            }
            // Two groups, each in the server's order. Someone on their own still gets their row:
            // the missed-dose notification opens this page.
            ForEach(data.members.filter { caregiverStatus($0) != "untracked" }) { m in
                CaregiverMemberCard(
                    m: m, windowDays: data.adherence_window_days, onOpenPerson: onOpenPerson,
                    onOpenCalendar: onOpenCalendar, onOpenMedications: onOpenMedications
                )
            }
            let untracked = data.members.filter { caregiverStatus($0) == "untracked" }
            // Names only, never a grid of zeros that reads as "all fine".
            if !solo && !untracked.isEmpty {
                SectionCard(caregiverUntrackedTitle) {
                    MutedText(caregiverUntrackedNote)
                    ForEach(untracked) { m in
                        Button { onOpenPerson(m.member_id) } label: { CaregiverPersonHeading(m: m) }
                            .buttonStyle(.plain)
                            .padding(.vertical, 8)
                    }
                }
            }
        }
    }
}

private struct CaregiverPersonHeading: View {
    let m: CaregiverMemberRow

    private var lastRecorded: String? {
        caregiverLastRecorded(m.last_lab_on.map { fmtDate($0) }, m.last_appointment_on.map { fmtDate($0) })
    }

    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(m.member_name + (m.is_self ? " (you)" : ""))
                    .font(.headline)
                    .fontWeight(.semibold)
                if let recorded = lastRecorded { MutedText(recorded) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Image(systemName: "chevron.right")
                .font(.caption)
                .foregroundStyle(Color.brandMutedFg)
                .accessibilityHidden(true)
        }
        .contentShape(Rectangle())
    }
}

private func caregiverStatusTone(_ status: String) -> Tone {
    switch status {
    case "attention": return .CLAY
    case "review", "coverage": return .OCHRE
    case "clear": return .SAGE
    default: return .MUTED
    }
}

private struct CaregiverMemberCard: View {
    let m: CaregiverMemberRow
    let windowDays: Int?
    let onOpenPerson: (String) -> Void
    let onOpenCalendar: ((String) -> Void)?
    let onOpenMedications: ((String) -> Void)?

    // None in the window is "—", not 0: zero abnormal out of nothing checked says nothing.
    private var labValue: String {
        if m.labs_recent == 0 && m.abnormal_labs_recent == 0 { return "—" }
        if m.critical_labs_recent > 0 { return "\(m.abnormal_labs_recent) (\(m.critical_labs_recent) crit)" }
        return String(m.abnormal_labs_recent)
    }

    private var labTone: Tone {
        if m.critical_labs_recent > 0 { return .CLAY }
        return m.abnormal_labs_recent > 0 ? .OCHRE : .MUTED
    }

    private var adherenceHint: String {
        if m.supplements_tracked == 0 { return "no scheduled regimen" }
        return [caregiverPercentCaption, (m.supplement_adherence_window_days ?? windowDays).map(caregiverWindowLabel)]
            .compactMap { $0 }.joined(separator: "\n")
    }

    private var adherenceTone: Tone {
        guard let a = m.supplement_adherence else { return .MUTED }
        if a >= 0.8 { return .SAGE }
        return a >= 0.5 ? .OCHRE : .CLAY
    }

    var body: some View {
        let status = caregiverStatus(m)
        // The heading and each figure are their own buttons, so the card itself is not one.
        SectionCard {
            Button { onOpenPerson(m.member_id) } label: { CaregiverPersonHeading(m: m) }
                .buttonStyle(.plain)
            Text(caregiverStatusLabel(status))
                .font(.caption)
                .fontWeight(.semibold)
                .foregroundStyle(toneColor(caregiverStatusTone(status)))
            HStack(alignment: .top, spacing: 8) {
                StatCard(
                    label: "Overdue", value: String(m.overdue_reminders), icon: "calendar",
                    onClick: onOpenCalendar.map { open in { open(m.member_id) } },
                    hint: "appointments",
                    tone: m.overdue_reminders > 0 ? .CLAY : .MUTED
                )
                StatCard(
                    label: "Upcoming", value: String(m.upcoming_events), icon: "calendar.badge.clock",
                    onClick: onOpenCalendar.map { open in { open(m.member_id) } },
                    hint: "next 14 days", tone: .STEEL
                )
            }
            HStack(alignment: .top, spacing: 8) {
                StatCard(
                    label: "Abnormal labs", value: labValue,
                    icon: m.critical_labs_recent > 0 ? "exclamationmark.triangle" : "testtube.2",
                    onClick: { onOpenPerson(m.member_id) },
                    hint: m.labs_recent == 0 && m.abnormal_labs_recent == 0 ? "none in last 90 days" : "last 90 days",
                    tone: labTone
                )
                StatCard(
                    label: "Adherence", value: caregiverAdherenceValue(m.supplement_adherence), icon: "pills",
                    onClick: onOpenMedications.map { open in { open(m.member_id) } },
                    hint: adherenceHint,
                    tone: adherenceTone
                )
            }
            MutedText(caregiverCoverageLine(m))
        }
    }
}
