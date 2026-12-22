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
    let onOpenPerson: (String) -> Void

    @State private var overview: LoadState<CaregiverOverviewOut> = .loading
    @State private var retry = 0

    var body: some View {
        let fid = session.activeFamilyId
        ScreenColumn("Caregiver overview", eyebrow: "Care") {
            ListState(state: overview, empty: "No people to summarise yet.", onRetry: { retry += 1 }) { data in
                if data.members.isEmpty {
                    MutedText("No people to summarise yet.")
                } else {
                    ForEach(data.members) { m in
                        CaregiverMemberCard(m: m, onOpenPerson: onOpenPerson)
                    }
                }
            }
        }
        .loadTask(id: "\(fid)|\(retry)", into: $overview) { try await vm.repo.api.caregiverOverview(fid) }
    }
}

private func needsAttention(_ m: CaregiverMemberRow) -> Bool {
    m.critical_labs_recent > 0 || m.overdue_reminders > 0 || m.supplements_behind > 0
}

private struct CaregiverMemberCard: View {
    let m: CaregiverMemberRow
    let onOpenPerson: (String) -> Void

    var body: some View {
        SectionCard(onClick: { onOpenPerson(m.member_id) }) {
            HStack {
                Text(m.member_name + (m.is_self ? " (you)" : ""))
                    .font(.headline)
                    .fontWeight(.semibold)
                    .frame(maxWidth: .infinity, alignment: .leading)
                let attention = needsAttention(m)
                Text(attention ? "Needs attention" : "On track")
                    .font(.caption)
                    .fontWeight(.semibold)
                    .foregroundStyle(attention ? toneColor(.CLAY) : toneColor(.SAGE))
            }
            Spacer().frame(height: 10)
            let adherence = m.supplement_adherence.map { "\(Int(($0 * 100).rounded()))%" } ?? "—"
            let labValue = m.critical_labs_recent > 0
                ? "\(m.abnormal_labs_recent) (\(m.critical_labs_recent) crit)"
                : String(m.abnormal_labs_recent)
            HStack(alignment: .top, spacing: 8) {
                StatCard(
                    label: "Overdue", value: String(m.overdue_reminders), icon: "calendar",
                    hint: "appointments",
                    tone: m.overdue_reminders > 0 ? .CLAY : .MUTED
                )
                StatCard(
                    label: "Upcoming", value: String(m.upcoming_events), icon: "calendar.badge.clock",
                    hint: "next 14 days", tone: .STEEL
                )
            }
            Spacer().frame(height: 8)
            HStack(alignment: .top, spacing: 8) {
                StatCard(
                    label: "Abnormal labs", value: labValue,
                    icon: m.critical_labs_recent > 0 ? "exclamationmark.triangle" : "testtube.2",
                    hint: "last 90 days",
                    tone: {
                        if m.critical_labs_recent > 0 { return .CLAY }
                        if m.abnormal_labs_recent > 0 { return .OCHRE }
                        return .MUTED
                    }()
                )
                StatCard(
                    label: "Adherence", value: adherence, icon: "pills",
                    hint: m.supplements_tracked > 0
                        ? "\(m.supplements_behind)/\(m.supplements_tracked) behind"
                        : "no regimen",
                    tone: {
                        guard let a = m.supplement_adherence else { return .MUTED }
                        if a >= 0.8 { return .SAGE }
                        if a >= 0.5 { return .OCHRE }
                        return .CLAY
                    }()
                )
            }
        }
    }
}
