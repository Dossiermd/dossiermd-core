import SwiftUI

// Port of android ui/TravelScreen.kt — keep in lockstep (see ios/PORTING.md).

private func requirementLabel(_ req: String) -> String {
    switch req {
    case "required": return "Required"
    case "recommended": return "Recommended"
    default: return "Routine — keep up to date"
    }
}

private let REQUIREMENT_ORDER = ["required", "recommended", "routine"]

/// Travel health — pick a destination + person to see recommended/required vaccines (with
/// coverage from existing immunisations), prophylactic medications, and advice. Mirrors the
/// web TravelPage. Records a vaccine via the immunisation endpoint and adds a prophylaxis as
/// a medication, reusing the existing write paths.
struct TravelScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil
    var onOpenRegimen: OpenRegimen = { _, _, _ in }

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var refresh = 0
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var catalogState: LoadState<TravelCatalogOut> = .loading
    @State private var catalogRetry = 0
    @State private var immsState: LoadState<[ImmunizationOut]> = .loading
    @State private var destKey: String? = nil
    // One-tap creates: each Record / Add row keys on its tap target. A tap retried after a
    // lost response replays the first create instead of filing a second dose or medication; the
    // row drops its entry (so the next create gets a fresh key) once the create has landed.
    @State private var rowWrites: [String: CreateSubmit] = [:]
    // Prophylactic medications added from this page (family + person + destination + name).
    // Nothing here re-reads medications, so the row itself carries the receipt and stops
    // offering a second, duplicate add. Twin of Android TravelScreen's addedProphylaxis.
    @State private var addedProphylaxis: Set<String> = []

    var body: some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session) // read-only viewers get no write affordances
        let members = membersState.value ?? []
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId ?? members.first?.id
        let recordedCodes = Set((immsState.value ?? []).map { $0.vaccine_code })

        ScreenColumn("Travel health") {
            ForEach(rowWrites.keys.filter { $0.hasPrefix("vaccine|") }.sorted(), id: \.self) { target in
                if let write = rowWrites[target], let snapshot = write.snapshot,
                   let pending = try? JSONDecoder().decode(ImmunizationCreate.self, from: Data(snapshot.bodyJson.utf8)) {
                    // TWIN: Android TravelScreen / web TravelPage identify the frozen retry target.
                    let person = members.first { $0.id == pending.member_id }?.display_name ?? "Person unavailable"
                    let vaccine = catalogState.value?.destinations.flatMap(\.vaccines)
                        .first { $0.code == pending.vaccine_code }?.name ?? pending.vaccine_code
                    Text("\(person) · \(vaccine)")
                    FormActionMessage(error: write.error, blockedReason: networkFormBlockReason(offline: OfflineState.shared.offline),
                        onRetry: write.canReplay ? { if let snapshot = write.snapshot { dispatchVaccine(target, snapshot) } } : nil,
                        failureRevision: write.failureRevision,
                        onStartNewAfterReview: write.phase == .PARKED ? { rowWrites[target]?.startNewAfterReview() } : nil)
                }
            }
            if let memberId {
                ListState(state: catalogState, empty: "No destinations available.", onRetry: { catalogRetry += 1 }) { catalog in
                    let destinations = catalog.destinations
                    let dest = destinations.first { $0.key == destKey } ?? destinations.first

                    SectionCard("Where are you going?") {
                        MenuPicker(
                            options: destinations.map { ($0.key, $0.name) },
                            selected: dest?.key ?? "",
                            onSelect: { destKey = $0 }
                        )
                    }

                    if !catalog.disclaimer.isEmpty {
                        MedicalDisclaimer(catalog.disclaimer)
                    }

                    if let dest {
                        SectionCard("Vaccines") {
                            // Until this person's record has been READ, no vaccine is known to be
                            // unrecorded: an in-flight or failed read listed every one with a live
                            // Record button, and a tap filed a second dose dated today. The
                            // requirements stay readable; Record waits for a read that succeeded.
                            if immsState.isLoading {
                                MutedText("Checking which vaccines are already recorded…")
                            } else if immsState.error != nil {
                                MutedText("Couldn't check which vaccines are already recorded. Nothing has been lost.")
                                Button("Try again") { retryRead { refresh += 1 } }
                            }
                            let recordKnown = immsState.value != nil
                            let ordered = REQUIREMENT_ORDER.flatMap { req in
                                dest.vaccines.filter { $0.requirement == req }
                            }
                            ForEach(ordered, id: \.code) { v in
                                let recorded = recordedCodes.contains(v.code)
                                let rowId = "vaccine|\(fid)|\(memberId)|\(dest.key)|\(v.code)"
                                let write = rowWrites[rowId] ?? CreateSubmit()
                                RowItem(
                                    title: v.name,
                                    subtitle: requirementLabel(v.requirement) +
                                        (v.note.isEmpty ? "" : " · \(v.note)"),
                                    trailing: {
                                        if (recorded || write.phase == .CONFIRMED) && write.snapshot == nil {
                                            Text("Recorded")
                                                .font(.caption)
                                                .fontWeight(.medium)
                                                .foregroundStyle(Color.brandPrimary)
                                        } else if editable && recordKnown {
                                            // Recording a dose is a write — viewers browse only.
                                            Button(write.saving ? "Recording…" : "Record") {
                                                record(v, dest: dest, fid: fid, memberId: memberId, rowId: rowId)
                                            }
                                            .disabled(write.editsLocked)
                                        }
                                    }
                                )
                                // A row a later read shows as Recorded drops a stale failure (the
                                // answer was lost but the dose landed).
                                            }
                        }

                        if !dest.medications.isEmpty {
                            SectionCard("Prophylactic medications") {
                                ForEach(dest.medications, id: \.name) { m in
                                    let addKey = "\(fid):\(memberId):\(dest.key):\(m.name)"
                                    let rowId = "prophylaxis|\(addKey)"
                                    let write = rowWrites[rowId] ?? CreateSubmit()
                                    RowItem(
                                        title: m.name,
                                        subtitle: m.note.isEmpty ? m.category : m.note,
                                        trailing: {
                                            if addedProphylaxis.contains(addKey) {
                                                Text("Added")
                                                    .font(.caption)
                                                    .fontWeight(.medium)
                                                    .foregroundStyle(Color.brandPrimary)
                                            } else if editable {
                                                // Adding a medication is a write — viewers browse only.
                                                Button(write.saving ? "Adding…" : "Add") {
                                                    addMedication(m, dest: dest, fid: fid, memberId: memberId, rowId: rowId, addKey: addKey)
                                                }
                                                .disabled(write.editsLocked || OfflineState.shared.offline)
                                            }
                                        }
                                    )
                                    .createDuplicateReview(write, personOf: { id in members.first { $0.id == id }?.display_name },
                                        onConfirm: { sendMedication($0, fid: fid, memberId: memberId, rowId: rowId, addKey: addKey) },
                                        onBack: { rowWrites[rowId]?.reopen() }, onView: onOpenRegimen)
                                    if write.error != nil {
                                        FormActionMessage(error: write.error, blockedReason: networkFormBlockReason(offline: OfflineState.shared.offline),
                                            onRetry: write.canRetry ? { if let snapshot = rowWrites[rowId]?.snapshot { dispatchMedication(rowId, addKey, snapshot) } } : nil,
                                            failureRevision: write.failureRevision,
                                            onStartNewAfterReview: write.phase == .PARKED ? { rowWrites[rowId]?.startNewAfterReview() } : nil)
                                        SavedRegimenLink(submit: write, kind: "medication", onView: onOpenRegimen)
                                    }
                                }
                                if editable {
                                    MutedText("Adds an ongoing medication you can edit on the Medications page — your travel clinic decides the right one and timing.")
                                }
                            }
                        }

                        if !dest.advice.isEmpty {
                            SectionCard("Before & during your trip") {
                                ForEach(dest.advice, id: \.self) { MutedText("• \($0)") }
                            }
                        }
                    }
                }
            } else {
                MutedText("Add a person to start planning.")
            }
        }
        .onChange(of: "\(session.me.id)|\(fid)") { _, _ in
            rowWrites = rowWrites.filter { !$0.key.hasPrefix("vaccine|") }
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            rowWrites = rowWrites.filter { !$0.key.hasPrefix("vaccine|") }
        }
        .loadTask(id: "members|\(fid)", into: $membersState) { try await repo.api.members(fid) }
        .loadTask(id: "catalog|\(fid)|\(catalogRetry)", into: $catalogState) { try await repo.api.travelCatalog(fid) }
        .loadTask(id: "imms|\(fid)|\(memberId ?? "")|\(refresh)", into: $immsState) {
            guard let memberId else { return [] }
            return try await repo.immunizations(fid, memberId)
        }
    }

    private func record(_ v: TravelVaccineOut, dest: TravelDestinationOut, fid: String, memberId: String, rowId: String) {
        let body = ImmunizationCreate(member_id: memberId, vaccine_code: v.code, given_on: today(), notes: "\(v.name) — travel: \(dest.name)")
        do { dispatchVaccine(rowId, try formWriteSnapshot(body, owner: formWriteOwner(repo, fid, memberId, "immunizations"), submit: rowWrites[rowId] ?? CreateSubmit())) }
        catch { rowWrites[rowId, default: CreateSubmit()].end(formWriteFailureMessage(error, "Could not prepare this vaccine.")) }
    }
    private func dispatchVaccine(_ rowId: String, _ proposal: WriteSnapshot) {
        guard !OfflineState.shared.offline, formWriteCurrent(proposal, repo: repo),
              let frozen = rowWrites[rowId, default: CreateSubmit()].begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.createImmunization(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard rowWrites[rowId]?.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            rowWrites[rowId]?.end(outcome: result.outcome, error: result.error)
            if result.outcome == .SYNCED { refresh += 1 }
        }
    }

    // A one-tap regimen CREATE: one frozen snapshot per medication row, online-only, resent
    // unchanged on Retry. TWIN: Android TravelScreen addMedication / web TravelPage.
    private func addMedication(
        _ m: TravelMedicationOut, dest: TravelDestinationOut, fid: String, memberId: String,
        rowId: String, addKey: String
    ) {
        guard rowWrites[rowId]?.editsLocked != true else { return }
        let body = SupplementCreate(
            member_id: memberId,
            kind: "medication",
            name: m.name,
            notes: "Travel prophylaxis — \(dest.name)",
            frequency: "daily",
            started_on: today()
        )
        sendMedication(body, fid: fid, memberId: memberId, rowId: rowId, addKey: addKey)
    }
    private func sendMedication(_ body: SupplementCreate, fid: String, memberId: String, rowId: String, addKey: String) {
        do { dispatchMedication(rowId, addKey, try formWriteSnapshot(body, owner: formWriteOwner(repo, fid, memberId, "supplements"), submit: rowWrites[rowId] ?? CreateSubmit())) }
        catch { rowWrites[rowId, default: CreateSubmit()].end(formWriteFailureMessage(error, "Couldn't add this medication.")) }
    }
    private func dispatchMedication(_ rowId: String, _ addKey: String, _ proposal: WriteSnapshot) {
        guard !OfflineState.shared.offline, formWriteCurrent(proposal, repo: repo),
              let frozen = rowWrites[rowId, default: CreateSubmit()].begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await sendRegimen(snapshot) { body in
                    try await repo.api.addSupplement(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: body)
                }
                return .SYNCED
            }
            guard rowWrites[rowId]?.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            rowWrites[rowId]?.end(outcome: result.outcome, error: result.error)
            if result.outcome == .SYNCED { rowWrites[rowId] = nil; addedProphylaxis.insert(addKey) }
        }
    }
}
