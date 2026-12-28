import SwiftUI

// Port of android ui/AllergiesScreen.kt.

private func isEmergency(_ sev: String?) -> Bool { sev == "severe" || sev == "life-threatening" }

// Sort key: most severe first. Shared with the person-page Allergies section.
// Twin: web lib/allergies.ts allergySeverityRank.
func allergySeverityRank(_ sev: String?) -> Int {
    switch sev {
    case "life-threatening": return 3
    case "severe": return 2
    case "moderate": return 1
    default: return 0
    }
}

func severityLabel(_ sev: String?) -> String? {
    switch sev {
    case "mild": return "Mild"
    case "moderate": return "Moderate"
    case "severe": return "Severe"
    case "life-threatening": return "Life-threatening"
    default: return nil
    }
}

// Twins of web lib/allergies.ts ALLERGY_SEVERITY / ALLERGY_PATTERNS — keep the keys identical.
let ALLERGY_SEVERITY_OPTIONS: [(String, String)] = [
    ("mild", "Mild"),
    ("moderate", "Moderate"),
    ("severe", "Severe"),
    ("life-threatening", "Life-threatening"),
]
let ALLERGY_PATTERN_OPTIONS: [(String, String)] = [
    ("seasonal", "Seasonal"),
    ("perennial", "Perennial (year-round)"),
    ("episodic", "Episodic"),
]

func allergyPatternLabel(_ p: String?) -> String? {
    ALLERGY_PATTERN_OPTIONS.first { $0.0 == p }?.1
}

/// What a person's empty allergy list says. TWIN: Android `noAllergiesText`.
@MainActor func noAllergiesText(_ memberId: String, complete: Bool = true) -> String {
    if !complete { return EMERGENCY_INCOMPLETE }
    return PrivateOmitted.shared.has(["records"], memberId) ? PRIVATE_NONE_SHOWN : "None recorded."
}

/// Allergies & intolerances — the iOS mirror of the web AllergiesPage. Lists
/// allergy/intolerance records with life-threatening ones surfaced in an emergency banner;
/// add/edit reuses the canonical [AddRecordDialog].
struct AllergiesScreen: View {
    let repo: DossierMDRepository
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    var preselectMemberId: String? = nil

    // The person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var privateOmitted = PrivateOmitted.shared

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var addOpen = false
    @State private var addOpenRevision = 0
    @State private var edit: RecordOut?

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var records: LoadState<RecordsRead> = .loading
    @State private var recordsReadFor: String?
    @State private var usage: LoadState<UsageOut> = .loading

    private var fid: String { session.activeFamilyId }

    /// Life-threatening first, then severe, then the rest (stable, like Kotlin sortedBy).
    private func severityOrder(_ r: RecordOut) -> Int {
        if r.details?["severity"] == "life-threatening" { return 0 }
        if r.details?["severity"] == "severe" { return 1 }
        return 2
    }

    private func deleteAllergy(_ rec: RecordOut) {
        // The sheet goes first: a failure is said, with its retry, on the list behind it.
        edit = nil
        actions.run("delete|\(rec.id)", "Couldn't delete the record.", deleting: true) {
            try await repo.api.deleteRecord(fid, rec.id)
        } onDone: { refresh += 1 }
    }

    private func activeBySeverity(_ shown: [RecordOut]) -> [RecordOut] {
        let open: [RecordOut] = shown.filter { $0.ended_on == nil }
        let ranked: [(offset: Int, element: RecordOut)] = Array(open.enumerated())
        return ranked.sorted { a, b in
            let ra = severityOrder(a.element), rb = severityOrder(b.element)
            return ra != rb ? ra < rb : a.offset < b.offset
        }.map { $0.element }
    }

    private func emergencyLine(_ r: RecordOut) -> String {
        var line = "⚠ \(r.title)"
        if let reaction = r.details?["reaction"] { line += " · \(reaction)" }
        if let severity = severityLabel(r.details?["severity"]) { line += " · \(severity)" }
        return line
    }

    private func activeSubtitle(_ r: RecordOut) -> String {
        let parts: [String?] = [
            r.record_type == "allergy" ? "Allergy" : "Intolerance",
            allergyPatternLabel(r.details?["pattern"]),
            r.details?["reaction"],
            severityLabel(r.details?["severity"]),
            codedTermLabel(r.code_system, r.code, r.code_display),
        ]
        return parts.compactMap { $0 }.joined(separator: " · ")
    }

    private func resolvedSubtitle(_ r: RecordOut) -> String {
        let parts: [String?] = [
            r.record_type == "allergy" ? "Allergy" : "Intolerance",
            r.ended_on.map { "until \(fmtDate($0))" },
            codedTermLabel(r.code_system, r.code, r.code_display),
        ]
        return parts.compactMap { $0 }.joined(separator: " · ")
    }

    var body: some View {
        let editable = canEdit(session) // read-only viewers get no write affordances
        let preferred = usage.value?.preferred_taxonomy ?? "none"
        let memberList = members.value ?? []
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first { $0.is_self }?.id ?? memberList.first?.id

        // One person's rows say nothing about the next one picked, not even for a frame.
        let records = scopedRead(self.records, readScope: recordsReadFor, owner: memberId ?? "")
        let all = (records.value?.rows ?? [])
            .filter { $0.record_type == "allergy" || $0.record_type == "intolerance" }
        let shown = memberId == nil ? all : all.filter { $0.member_id == memberId }
        let active = activeBySeverity(shown)
        let resolved = shown.filter { $0.ended_on != nil }
        let emergencies = active.filter { isEmergency($0.details?["severity"]) }

        ScreenColumn("Allergies & intolerances") {
            if memberId != nil && editable {
                Button {
                    addOpen = true
                } label: {
                    Text("Add allergy or intolerance").frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
            }

            if records.value?.complete == false { MutedText(EMERGENCY_INCOMPLETE) }

            if !emergencies.isEmpty {
                SectionCard("Emergency — severe allergies") {
                    ForEach(emergencies) { r in
                        MutedText(emergencyLine(r))
                    }
                }
            }

            if records.isLoading {
                SectionCard { MutedText("Loading…") }
            } else if records.error != nil {
                // A failed read is not "No known allergies": the one empty state that can get someone hurt.
                SectionReadError("this person's allergies") { retryRead { refresh += 1 } }
            } else if active.isEmpty && resolved.isEmpty && records.value?.complete == false {
                // The line above says why nothing is shown.
                EmptyView()
            } else if active.isEmpty && resolved.isEmpty {
                BlurredPreview(
                    title: privateLeftOut ? "No allergies or intolerances shown" : "No known allergies or intolerances",
                    description: privateLeftOut
                        ? "Private entries are left out, so there may be one that isn't on this page."
                        : "Record an allergy or intolerance so it's on hand for you and your clinicians — like the preview behind this.",
                    sample: .LIST
                )
            } else {
                if !active.isEmpty || records.value?.complete != false {
                    SectionCard("Active") {
                        if active.isEmpty {
                            MutedText("None active.")
                        } else {
                            ForEach(active) { r in
                                RowItem(
                                    title: r.title,
                                    subtitle: activeSubtitle(r),
                                    onClick: editable ? { edit = r } : nil
                                )
                            }
                        }
                    }
                }
                if !resolved.isEmpty {
                    SectionCard("Resolved / past") {
                        ForEach(resolved) { r in
                            RowItem(
                                title: r.title,
                                subtitle: resolvedSubtitle(r),
                                onClick: editable ? { edit = r } : nil
                            )
                        }
                    }
                }
            }
        }
        .actionWriteErrors(actions)
        .background { addDialog(memberId: memberId, preferred: preferred) }
        .sheet(item: $edit) { rec in editDialog(rec, preferred: preferred) }
        .onChange(of: fid) { _, _ in edit = nil }
        .onChange(of: memberId) { _, _ in edit = nil }
        .onChange(of: editable) { _, _ in edit = nil }
        .loadTask(id: fid, session: session, flags: [], into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)", session: session, flags: [], into: $records) {
            recordsReadFor = memberId ?? ""
            return try await readRecordsOrSaved(repo.api, fid, memberId: memberId)
        }
        .loadTask(id: fid, session: session, flags: [], into: $usage) { try await repo.api.usage(fid) }
    }

    private var privateLeftOut: Bool { privateOmitted.has(["records"], nil) }

    @ViewBuilder
    private func addDialog(memberId: String?, preferred: String) -> some View {
        if let memberId {
            AddRecordDialog(
                memberId: memberId,
                repo: repo,
                familyId: fid,
                session: session, currentSession: currentSession,
                onDismiss: { addOpen = false },
                onSave: { create, createKey in
                    // A throw keeps the form open with its fields, for a retry under the same
                    // key (a lost response then replays the allergy instead of filing two).
                    _ = try await repo.api.createRecord(fid, idempotencyKey: createKey, bodyJson: try formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    addOpen = false
                    addOpenRevision += 1
                    refresh += 1
                },
                preferredTaxonomy: preferred,
                defaultType: "allergy",
                allowedTypes: ["allergy", "intolerance"],
                isPresented: $addOpen
            )
            .id("\(session.me.id)|\(fid)|\(memberId)|addOpen|\(addOpenRevision)")
        }
    }

    private func editDialog(_ rec: RecordOut, preferred: String) -> some View {
        AddRecordDialog(
            memberId: rec.member_id,
            repo: repo,
            familyId: fid,
            session: session, currentSession: currentSession,
            onDismiss: { edit = nil },
            onSave: { upd, _ in
                // An edit is a PATCH: no key. A throw keeps the edit open with its reason
                // instead of closing as if it had saved.
                _ = try await repo.api.updateRecord(fid, rec.id, upd)
                edit = nil
                refresh += 1
            },
            preferredTaxonomy: preferred,
            existing: rec,
            onDelete: { deleteAllergy(rec) }
        )
        .id("\(fid)|\(rec.member_id)|\(rec.id)|\(repo.tokens.formEpoch())")
    }
}
