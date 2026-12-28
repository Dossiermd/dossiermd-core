import SwiftUI

// Port of android ui/CareTeamScreen.kt.

/**
 * Care team directory (mirrors the web CareTeamPage) — doctors, clinics, pharmacies.
 * Name + specialty + contact are Tier-1 (a specialty is a condition-class
 * discriminator), so the specialty grouping below happens client-side over the
 * decrypted list; the server cannot group or filter for us by design.
 */
struct CareTeamScreen: View {
    let repo: DossierMDRepository
    let session: Session

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var addOpen = false
    @State private var editing: CareProviderOut?
    @State private var confirmDelete: CareProviderOut?
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var providers: LoadState<[CareProviderOut]> = .loading
    /// Where the paged provider list stopped; "Load more" advances it.
    @State private var providersMore = HistoryContinuationState()
    // Decrypted records power the "conditions this provider treats" links.
    @State private var records: LoadState<[RecordOut]> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session)
        let memberList = members.value ?? []
        let conditions = (records.value ?? []).filter { $0.record_type == "condition" }
        func memberName(_ id: String?) -> String? {
            memberList.first { $0.id == id }?.display_name
        }
        func conditionTitle(_ id: String) -> String? {
            conditions.first { $0.id == id }?.title
        }

        return ScreenColumn("Care team") {
            MutedText(
                "Everyone who looks after your family — doctors, clinics, pharmacies — with " +
                    "their contact details in one place."
            )
            if editable {
                Button {
                    addOpen = true
                } label: {
                    Text("Add provider").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            ListState(
                state: providers,
                empty: "",
                onRetry: { refresh += 1 },
                emptyContent: {
                    BlurredPreview(
                        title: "No providers yet",
                        description: "Add your GP, specialists and pharmacy so contact details are " +
                            "always at hand — and shareable in an emergency.",
                        sample: .LIST,
                        icon: "cross.case"
                    )
                }
            ) { list in
                // Group by specialty (client-side — Tier-1). Un-specialised entries last.
                let grouped = groupBySpecialty(list)
                ForEach(grouped, id: \.0) { specialty, group in
                    SectionCard(specialty) {
                        ForEach(Array(group.enumerated()), id: \.element.id) { i, p in
                            ProviderRow(
                                provider: p,
                                forName: memberName(p.member_id),
                                treats: p.record_ids.compactMap { conditionTitle($0) },
                                editable: editable,
                                onEdit: { editing = p },
                                onDelete: { confirmDelete = p }
                            )
                            if i != group.count - 1 { Divider().overlay(Color.brandBorder) }
                        }
                    }
                }
                HistoryContinuation(rows: $providers, state: $providersMore, idOf: { $0.id }) { cursor in
                    try await repo.api.careProviderHistory(fid, cursor: cursor)
                }
            }
        }
        .actionWriteErrors(actions)
        .loadTask(id: fid, into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)-\(refresh)", into: $providers) {
            let window = try await repo.api.careProviderHistory(fid)
            await MainActor.run { if !Task.isCancelled { providersMore = HistoryContinuationState(window) } }
            return window.items
        }
        .loadTask(id: fid, session: session, flags: [], into: $records) { try await readRecordsOrSaved(repo.api, fid).rows }
        // TWIN: web separate create/edit instances / Android owner-only CreateFormMemory.
        .background {
            ProviderDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, "", "care-providers"),
                isPresented: $addOpen, existing: nil,
                members: memberList, conditions: conditions,
                onDismiss: { addOpen = false },
                onSave: { snapshot in
                    _ = try await repo.api.createCareProvider(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                },
                onSaved: { addOpen = false; refresh += 1 }
            )
        }
        .sheet(item: $editing) { target in
            ProviderDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, "", "care-providers"),
                existing: target,
                members: memberList, conditions: conditions,
                onDismiss: { editing = nil },
                onSave: { snapshot in
                    let body = try JSONDecoder().decode(CareProviderCreate.self, from: Data(snapshot.bodyJson.utf8))
                    _ = try await repo.api.updateCareProvider(snapshot.owner.familyId, target.id, body)
                },
                onSaved: { editing = nil; refresh += 1 }
            )
        }
        .confirmDialog(
            "Remove this provider?",
            isPresented: Binding(
                get: { confirmDelete != nil },
                set: { if !$0 { confirmDelete = nil } }
            ),
            message: "\(confirmDelete?.name ?? "") will be removed from your care team.",
            confirmLabel: "Remove"
        ) {
            if let p = confirmDelete {
                actions.run("delete|\(p.id)", "Could not remove this provider. Try again.", deleting: true) {
                    try await repo.api.deleteCareProvider(fid, p.id)
                } onDone: { refresh += 1 }
            }
        }
    }
}

/// Group providers by specialty, "Other" last, remaining groups A→Z (Kotlin LinkedHashMap
/// + sortedWith parity).
private func groupBySpecialty(_ list: [CareProviderOut]) -> [(String, [CareProviderOut])] {
    var order: [String] = []
    var groups: [String: [CareProviderOut]] = [:]
    for p in list {
        let trimmedSpecialty = p.specialty?.trimmingCharacters(in: .whitespacesAndNewlines)
        let key = (trimmedSpecialty?.isEmpty ?? true) ? "Other" : trimmedSpecialty!
        if groups[key] == nil { order.append(key) }
        groups[key, default: []].append(p)
    }
    return order
        .sorted { a, b in
            let aOther = a == "Other"
            let bOther = b == "Other"
            if aOther != bOther { return !aOther }
            return a.lowercased() < b.lowercased()
        }
        .map { ($0, groups[$0] ?? []) }
}

private struct ProviderRow: View {
    let provider: CareProviderOut
    let forName: String?
    let treats: [String]
    let editable: Bool
    let onEdit: () -> Void
    let onDelete: () -> Void

    @Environment(\.openURL) private var openURL

    var body: some View {
        let p = provider
        HStack(alignment: .top, spacing: 10) {
            GeneratedCircle(name: p.name, size: 36, provider: true)
            VStack(alignment: .leading, spacing: 2) {
                Text(p.name).font(.body).fontWeight(.medium)
                if p.isEmergencyContact { MutedText("Emergency contact") }
                if let phone = p.phone?.contactNonBlank {
                    ContactLine(icon: "phone", text: phone) {
                        if let url = URL(string: "tel:\(phone.filter { !$0.isWhitespace })") {
                            openURL(url)
                        }
                    }
                }
                if let email = p.email?.contactNonBlank {
                    ContactLine(icon: "envelope", text: email) {
                        if let url = URL(string: "mailto:\(email)") {
                            openURL(url)
                        }
                    }
                }
                if let address = p.address?.contactNonBlank {
                    ContactLine(icon: "mappin.and.ellipse", text: address, onClick: nil)
                }
                if let forName {
                    MutedText(["For \(forName)", p.isEmergencyContact ? p.contact_relationship?.contactNonBlank : nil]
                        .compactMap { $0 }.joined(separator: " · "))
                }
                if !treats.isEmpty { MutedText("Treats \(treats.joined(separator: " · "))") }
                if let notes = p.notes?.contactNonBlank { MutedText(notes) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if editable {
                Button(action: onEdit) {
                    Image(systemName: "pencil")
                }
                .accessibilityLabel("Edit \(p.name)")
                Button(action: onDelete) {
                    Image(systemName: "xmark")
                }
                .accessibilityLabel("Remove \(p.name)")
            }
        }
        .padding(.vertical, 6)
    }
}

/// Icon + text contact line; tappable when [onClick] is set (tel: / mailto: links).
private struct ContactLine: View {
    let icon: String
    let text: String
    let onClick: (() -> Void)?

    var body: some View {
        let row = HStack(spacing: 6) {
            Image(systemName: icon)
                .font(.system(size: 12))
                .foregroundStyle(Color.brandMutedFg)
                .accessibilityHidden(true)
            Text(text)
                .font(.footnote)
                .foregroundStyle(onClick != nil ? Color.brandPrimary : Color.brandMutedFg)
        }
        .padding(.vertical, 2)

        if let onClick {
            Button(action: onClick) { row }
                .buttonStyle(.plain)
        } else {
            row
        }
    }
}

private struct ProviderDialog: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    @State private var submit = CreateSubmit()
    @State private var leaving = false
    let existing: CareProviderOut?
    let members: [MemberDto]
    let conditions: [RecordOut]
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> Void
    let onSaved: () -> Void

    @State private var name: String
    @State private var specialty: String
    @State private var phone: String
    @State private var email: String
    @State private var address: String
    @State private var notes: String
    @State private var memberId: String
    @State private var recordIds: Set<String>
    @State private var emergency: Bool
    @State private var relationship: String

    init(
        repo: DossierMDRepository, writeOwner: WriteOwner, isPresented: Binding<Bool>? = nil,
        existing: CareProviderOut?,
        members: [MemberDto],
        conditions: [RecordOut],
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (WriteSnapshot) async throws -> Void,
        onSaved: @escaping () -> Void
    ) {
        self.repo = repo; self.writeOwner = writeOwner; self.isPresented = isPresented; self.onSaved = onSaved
        self.existing = existing
        self.members = members
        self.conditions = conditions
        self.onDismiss = onDismiss
        self.onSave = onSave
        _name = State(initialValue: existing?.name ?? "")
        _specialty = State(initialValue: existing?.specialty ?? "")
        _phone = State(initialValue: existing?.phone ?? "")
        _email = State(initialValue: existing?.email ?? "")
        _address = State(initialValue: existing?.address ?? "")
        _notes = State(initialValue: existing?.notes ?? "")
        _memberId = State(initialValue: existing?.member_id ?? "")
        _recordIds = State(initialValue: Set(existing?.record_ids ?? []))
        _emergency = State(initialValue: existing?.isEmergencyContact == true)
        _relationship = State(initialValue: existing?.contact_relationship ?? "")
    }

    private var contactReady: Bool {
        !emergency || (!memberId.isEmpty && name.contactNonBlank != nil && phone.contactNonBlank != nil)
    }
    private var valid: Bool { name.contactNonBlank != nil && contactReady }

    // On UPDATE the server pops empty values, so "" (not null) clears an optional field
    // (JSON encoding drops nil, so nil can never clear a value on PATCH).
    private func opt(_ v: String) -> String? {
        let t = v.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? (existing != nil ? "" : nil) : t
    }


    private func prepare(_ body: CareProviderCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, failure: "Could not save this provider. Your details are still here.") { snapshot in
                try await onSave(snapshot)
                return .SYNCED
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error, fallback: result.fallback)
            if result.outcome == .SYNCED {
                if existing == nil {
                    name = existing?.name ?? ""
                    specialty = existing?.specialty ?? ""
                    phone = existing?.phone ?? ""
                    email = existing?.email ?? ""
                    address = existing?.address ?? ""
                    notes = existing?.notes ?? ""
                    memberId = existing?.member_id ?? ""
                    recordIds = Set(existing?.record_ids ?? [])
                    emergency = false
                    relationship = ""
                }
                onSaved()
            }
        }
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { onDismiss() }
    }
    private var recovery: some View {
        FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: offline.offline),
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            .padding(.horizontal, 16)
    }
    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(
                            "A doctor, clinic or pharmacy, or someone to call in an emergency. " +
                                "Your medical data is encrypted with a key unique to your family."
                        )
                        Field("Name", text: $name, placeholder: "e.g. Dr Elena Marsh, Greenway Pharmacy")
                        ToggleRow(
                            label: "Emergency contact", checked: emergency,
                            subtitle: "Show their name and phone number on the person's emergency card."
                        ) { emergency = $0 }
                        if emergency {
                            Field("Relationship (optional)", text: $relationship)
                                .onChange(of: relationship) { _, typed in if typed.count > 100 { relationship = String(typed.prefix(100)) } }
                        }
                        if !contactReady { MutedText(EMERGENCY_CONTACT_NEEDS) }
                        Field("Specialty (optional)", text: $specialty)
                        MutedText("Mainly for")
                        ChipRow(
                            options: [("", "Whole family")] + members.map { ($0.id, $0.display_name) },
                            selected: memberId
                        ) { memberId = $0 }
                        Field(emergency ? "Phone" : "Phone (optional)", text: $phone, keyboard: .phonePad)
                        Field("Email (optional)", text: $email, keyboard: .emailAddress)
                        Field("Address (optional)", text: $address)
                        MultilineField("Notes (optional — clinic hours, who to ask for)", text: $notes, minLines: 2)
                        if !conditions.isEmpty {
                            MutedText("Linked conditions (optional) — the conditions this provider treats.")
                            ForEach(conditions) { r in
                                let owner = members.first { $0.id == r.member_id }?.display_name
                                let label = (members.count > 1 && owner != nil)
                                    ? "\(r.title) — \(owner ?? "")"
                                    : r.title
                                Toggle(isOn: Binding(
                                    get: { recordIds.contains(r.id) },
                                    set: { checked in
                                        if checked { recordIds.insert(r.id) } else { recordIds.remove(r.id) }
                                    }
                                )) {
                                    Text(label).font(.subheadline)
                                }
                                .toggleStyle(CheckboxToggleStyle())
                            }
                        }
                    }
                    .padding(16)
                }
                .disabled(submit.editsLocked)
            }
            .background(Color.brandBackground)
            .navigationTitle(existing != nil ? "Edit provider" : "Add a provider")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(existing != nil ? "Save changes" : "Add provider") {
                        let contact = emergencyContactChange(
                            existingRoles: existing?.providerRoles, marked: emergency, relationship: relationship)
                        prepare(
                            CareProviderCreate(
                                // opt() (not blank→nil) so an EDIT back to "Whole family" sends
                                // "" — JSON drops nil, so nil can never clear a value on PATCH.
                                member_id: opt(memberId),
                                name: name.trimmingCharacters(in: .whitespacesAndNewlines),
                                specialty: opt(specialty),
                                phone: opt(phone),
                                email: opt(email),
                                address: opt(address),
                                notes: opt(notes),
                                // Always sent (replace-set; [] clears) — the dialog owns the full set.
                                record_ids: recordIds.sorted(),
                                roles: contact.roles,
                                contact_relationship: contact.relationship
                            )
                        )
                    }
                    .fontWeight(.semibold)
                    .disabled(!valid || submit.editsLocked || offline.offline)
                }
            }
        }

        .safeAreaInset(edge: .bottom) { recovery }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        .onChange(of: writeOwner) { _, _ in submit.clear(); name = ""; specialty = ""; phone = ""; email = ""; address = ""; notes = ""; memberId = ""; recordIds = []; emergency = false; relationship = "" }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            submit.clear(); name = ""; specialty = ""; phone = ""; email = ""; address = ""; notes = ""; memberId = ""; recordIds = []; emergency = false; relationship = ""; isPresented?.wrappedValue = false
        }
        .presentationDetents([.medium, .large])
    }
}

private extension String {
    var contactNonBlank: String? {
        let t = trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? nil : self
    }
}
