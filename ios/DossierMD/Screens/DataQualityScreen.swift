import SwiftUI

// Port of android ui/DataQualityScreen.kt.

/// The 8 tracked domains, in display order. TWIN: web `DataQualityPage` DOMAIN_LABEL.
private let DOMAIN_LABELS: [(String, String)] = [
    ("measurements", "Measurements"),
    ("records", "Records"),
    ("documents", "Documents"),
    ("labs", "Labs"),
    ("workouts", "Workouts"),
    ("nutrition", "Nutrition"),
    ("sleep", "Sleep"),
    ("episodes", "Episodes"),
]

private struct Staleness {
    let label: String
    let stale: Bool
}

/// "no date" / "today" / "N d ago" / "N mo ago" / a date — stale once >30 days.
/// TWIN: web `DataQualityPage` `staleness` (+ `daysSince`, local calendar days).
private func staleness(_ last: String?) -> Staleness {
    guard let last, !last.isEmpty else { return Staleness(label: "no date", stale: true) }
    guard let day = LocalDate.parse(String(last.prefix(10))) else {
        return Staleness(label: fmtDate(last), stale: true)
    }
    let days = max(LocalDate.now().toEpochDay - day.toEpochDay, 0)
    if days == 0 { return Staleness(label: "today", stale: false) }
    if days < 30 { return Staleness(label: "\(days) d ago", stale: false) }
    if days < 365 { return Staleness(label: "\(Int((Double(days) / 30.0).rounded())) mo ago", stale: true) }
    return Staleness(label: fmtDate(last), stale: true)
}

/**
 * Data completeness & quality console (mirrors the web DataQualityPage). Built from
 * Tier-0 metadata ONLY — the endpoint never opens the crypto boundary, so this screen
 * is free to load often and costs no key-unwrap audit noise. It answers: where are
 * the holes?
 */
struct DataQualityScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let onOpenPerson: (String) -> Void
    let onOpenDocuments: () -> Void
    let onOpenCalendar: () -> Void

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var quality: LoadState<DataQualityOut> = .loading
    @State private var retry = 0

    var body: some View {
        let fid = session.activeFamilyId
        let memberById = Dictionary(uniqueKeysWithValues: (members.value ?? []).map { ($0.id, $0) })

        ScreenColumn("Data quality") {
            MutedText(
                "Where the holes are — per person and per domain. Built entirely from " +
                    "unencrypted metadata: this page never touches your family key."
            )
            ListState(state: quality, empty: "No data yet.", onRetry: { retry += 1 }) { data in
                let issues = buildIssues(data, memberById: memberById)

                SectionCard("Needs attention") {
                    if issues.isEmpty {
                        HStack(spacing: 8) {
                            Image(systemName: "checkmark.circle")
                                .font(.system(size: 14))
                                .foregroundStyle(toneColor(.SAGE))
                                .accessibilityHidden(true)
                            MutedText("Nothing needs attention.")
                        }
                    } else {
                        ForEach(Array(issues.enumerated()), id: \.offset) { i, issue in
                            IssueRow(text: issue.0, onClick: issue.1)
                            if i != issues.count - 1 { Divider().overlay(Color.brandBorder) }
                        }
                    }
                }

                SectionLabel("Freshness by person")
                MutedText("Most recent entry per domain. “—” means not tracked yet.")
                ForEach(data.members) { m in
                    if let person = memberById[m.member_id] {
                        SectionCard {
                            Button {
                                onOpenPerson(m.member_id)
                            } label: {
                                HStack(spacing: 10) {
                                    MemberAvatar(
                                        repo: repo, familyId: fid, memberId: person.id,
                                        name: person.display_name, hasPhoto: person.has_photo, size: 28,
                                        photoScanStatus: person.photo_scan_status
                                    )
                                    Text(person.display_name + (m.is_deceased ? " (deceased)" : ""))
                                        .font(.body)
                                        .fontWeight(.medium)
                                        .foregroundStyle(Color.brandForeground)
                                    Spacer(minLength: 0)
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            MemberDomainRows(m: m)
                        }
                    }
                }

                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: "externaldrive")
                        .font(.system(size: 12))
                        .foregroundStyle(Color.brandMutedFg)
                        .padding(.top, 2)
                        .accessibilityHidden(true)
                    Text(
                        "Counts and dates come from unencrypted scheduling metadata only — building " +
                            "this page never decrypts any health data."
                    )
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
                }
            }
        }
        .loadTask(id: fid, into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)|\(retry)", into: $quality) { try await repo.api.dataQuality(fid) }
    }

    private func buildIssues(
        _ data: DataQualityOut,
        memberById: [String: MemberDto]
    ) -> [(String, (() -> Void)?)] {
        var issues: [(String, (() -> Void)?)] = []
        func s(_ n: Int) -> String { n == 1 ? "" : "s" }
        if data.documents_failed > 0 {
            issues.append(("\(data.documents_failed) document\(s(data.documents_failed)) failed to parse", onOpenDocuments))
        }
        if data.documents_pending > 0 {
            issues.append(("\(data.documents_pending) document\(s(data.documents_pending)) still parsing", onOpenDocuments))
        }
        if data.documents_skipped > 0 {
            issues.append((
                "\(data.documents_skipped) scanned document\(s(data.documents_skipped)) " +
                    "with no readable text",
                onOpenDocuments
            ))
        }
        if data.overdue_events > 0 {
            issues.append((
                "\(data.overdue_events) calendar event\(s(data.overdue_events)) past due " +
                    "with no outcome",
                onOpenCalendar
            ))
        }
        for m in data.members {
            guard let person = memberById[m.member_id] else { continue }
            let memberId = m.member_id
            if m.problems.contains("impossible_dates") {
                issues.append((
                    "\(person.display_name) has dates of birth or passing that can't be right",
                    { onOpenPerson(memberId) }
                ))
            }
            if m.problems.contains("ancestry_loop") {
                issues.append(("\(person.display_name) is recorded as their own ancestor", { onOpenPerson(memberId) }))
            }
            if m.is_deceased { continue }
            if !m.missing_demographics.isEmpty {
                let what = m.missing_demographics
                    .map { $0 == "sex" ? "sex at birth" : "birth year" }
                    .joined(separator: " and ")
                issues.append(("\(person.display_name) is missing \(what)", { onOpenPerson(memberId) }))
            }
        }
        return issues
    }
}

private struct IssueRow: View {
    let text: String
    let onClick: (() -> Void)?

    var body: some View {
        let row = HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 14))
                .foregroundStyle(toneColor(.OCHRE))
                .accessibilityHidden(true)
            Text(text).font(.subheadline)
            Spacer(minLength: 0)
        }
        .padding(.vertical, 8)
        .contentShape(Rectangle())

        if let onClick {
            Button(action: onClick) { row }
                .buttonStyle(.plain)
        } else {
            row
        }
    }
}

/// One label/value row per domain: "count · staleness" (amber once stale, unless the
/// person is deceased) or an em-dash when not tracked yet.
private struct MemberDomainRows: View {
    let m: MemberDataQuality

    var body: some View {
        ForEach(DOMAIN_LABELS, id: \.0) { key, label in
            HStack {
                MutedText(label)
                Spacer(minLength: 0)
                let domain = m.domains[key]
                if domain == nil || domain?.count == 0 {
                    MutedText("—")
                } else if let domain {
                    let s = staleness(domain.last)
                    Text("\(domain.count) · \(s.label)")
                        .font(.subheadline)
                        .foregroundStyle(s.stale && !m.is_deceased ? toneColor(.OCHRE) : Color.brandMutedFg)
                }
            }
            .padding(.vertical, 2)
        }
    }
}
