import SwiftUI

// Port of the dialog block of android ui/InsuranceScreen.kt (PolicyDialog / ClaimDialog /
// ExpenseDialog + the shared MoneyField / MemberPicker bits). Compose `AlertDialog` forms
// → `.sheet` content views per PORTING.md; each dialog carries its own Cancel/Save chrome.

/// Web `num()` — blank means "leave unset" (Gson drops null, so a number can't be
/// cleared on edit); malformed nonblank values are blocked by the form before saving.
private func num(_ s: String) -> Double? {
    return parseNumber(s)
}

private extension String {
    var trimmedIns: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

/// Shared sheet chrome for the insurance form dialogs (the `AlertDialog` → `.sheet`
/// substitution): inline title, Cancel, and a validity-gated Save over a scrollable column.
/// Named apart from the shared `DialogSheet` (UI/DialogSheet.swift) so the two never
/// collide in type lookup; this chrome differs and is not yet consolidated (tracked as an issue).
private struct InsuranceDialogSheet<Content: View>: View {
    let title: String
    var saveLabel: String = "Save"
    let valid: Bool
    var locked = false
    var busy = false
    let onDismiss: () -> Void
    let onSave: () -> Void
    @ViewBuilder let content: () -> Content

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) { content() }
                        .padding(16)
                }
                .disabled(locked)
            }
            .background(Color.brandBackground)
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss).disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saveLabel, action: onSave)
                        .fontWeight(.semibold)
                        .disabled(!valid)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

// --- shared dialog bits ------------------------------------------------------

private struct MoneyField: View {
    let label: String
    @Binding var text: String

    init(_ label: String, text: Binding<String>) {
        self.label = label
        self._text = text
    }

    var body: some View {
        DecimalField(label, text: $text, error: !text.trimmedIns.isEmpty && num(text) == nil ? "Enter a number." : nil) { _, _ in }
    }
}

private struct MemberPicker: View {
    let members: [MemberDto]
    let value: String
    let onChange: (String) -> Void

    var body: some View {
        MutedText("Covers")
        ChipRow(
            options: [("", "Whole family")] + members.map { ($0.id, $0.display_name) },
            selected: value,
            onSelect: onChange
        )
    }
}

// --- Policy dialog -----------------------------------------------------------

struct PolicyDialog: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    @State private var submit = CreateSubmit()
    @State private var leaving = false
    let existing: InsurancePolicyOut?
    let members: [MemberDto]
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> Void
    let onSaved: () -> Void

    @State private var insurer: String
    @State private var planName: String
    @State private var coverageType: String
    @State private var policyNumber: String
    @State private var memberNumber: String
    @State private var deductible: String
    @State private var oopMax: String
    @State private var premium: String
    @State private var currency: String
    @State private var renewalDate: String
    @State private var memberId: String
    @State private var notes: String

    init(
        repo: DossierMDRepository, writeOwner: WriteOwner, isPresented: Binding<Bool>? = nil,
        existing: InsurancePolicyOut?,
        members: [MemberDto],
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (WriteSnapshot) async throws -> Void,
        onSaved: @escaping () -> Void
    ) {
        self.repo = repo; self.writeOwner = writeOwner; self.isPresented = isPresented; self.onSaved = onSaved
        self.existing = existing
        self.members = members
        self.onDismiss = onDismiss
        self.onSave = onSave
        _insurer = State(initialValue: existing?.insurer ?? "")
        _planName = State(initialValue: existing?.plan_name ?? "")
        _coverageType = State(initialValue: existing?.coverage_type ?? "")
        _policyNumber = State(initialValue: existing?.policy_number ?? "")
        _memberNumber = State(initialValue: existing?.member_number ?? "")
        _deductible = State(initialValue: (existing?.deductible).map { formatDecimalInput($0) } ?? "")
        _oopMax = State(initialValue: (existing?.out_of_pocket_max).map { formatDecimalInput($0) } ?? "")
        _premium = State(initialValue: (existing?.premium).map { formatDecimalInput($0) } ?? "")
        _currency = State(initialValue: existing?.currency ?? "")
        _renewalDate = State(initialValue: existing?.renewal_date ?? "")
        _memberId = State(initialValue: existing?.member_id ?? "")
        _notes = State(initialValue: existing?.coverage_notes ?? "")
    }

    private var valid: Bool { !insurer.trimmedIns.isEmpty && [deductible, oopMax, premium].allSatisfy { $0.trimmedIns.isEmpty || num($0) != nil } }

    // opt() (not blank→nil) so an EDIT that clears a text field sends "" — Gson/JSON drops
    // null, so null can never clear a value on PATCH.
    private func opt(_ v: String) -> String? {
        let t = v.trimmedIns
        return t.isEmpty ? (existing != nil ? "" : nil) : t
    }


    private func prepare(_ body: InsurancePolicyCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, failure: "Could not save this policy. Your details are still here.") { snapshot in
                try await onSave(snapshot)
                return .SYNCED
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error, fallback: result.fallback)
            if result.outcome == .SYNCED {
                if existing == nil {
                    insurer = existing?.insurer ?? ""
                    planName = existing?.plan_name ?? ""
                    coverageType = existing?.coverage_type ?? ""
                    policyNumber = existing?.policy_number ?? ""
                    memberNumber = existing?.member_number ?? ""
                    deductible = (existing?.deductible).map { formatDecimalInput($0) } ?? ""
                    oopMax = (existing?.out_of_pocket_max).map { formatDecimalInput($0) } ?? ""
                    premium = (existing?.premium).map { formatDecimalInput($0) } ?? ""
                    currency = existing?.currency ?? ""
                    renewalDate = existing?.renewal_date ?? ""
                    memberId = existing?.member_id ?? ""
                    notes = existing?.coverage_notes ?? ""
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
        InsuranceDialogSheet(
            title: existing != nil ? "Edit policy" : "Add a policy",
            saveLabel: existing != nil ? "Save changes" : "Add policy",
            valid: valid && !submit.editsLocked && !offline.offline,
            locked: submit.editsLocked, busy: submit.saving,
            onDismiss: close,
            onSave: {
                prepare(
                    InsurancePolicyCreate(
                        member_id: memberId.isEmpty ? nil : memberId,
                        renewal_date: renewalDate.isEmpty ? nil : renewalDate,
                        insurer: insurer.trimmedIns,
                        plan_name: opt(planName),
                        coverage_type: opt(coverageType),
                        policy_number: opt(policyNumber),
                        member_number: opt(memberNumber),
                        premium: num(premium),
                        deductible: num(deductible),
                        out_of_pocket_max: num(oopMax),
                        currency: opt(currency),
                        coverage_notes: opt(notes)
                    )
                )
            }
        ) {
            MutedText("Your medical data is encrypted with a key unique to your family.")
            Field("Insurer", text: $insurer, placeholder: "e.g. Aegis Health")
            Field("Plan name (optional)", text: $planName)
            MutedText("Coverage")
            ChipRow(
                options: [("", "—")] + COVERAGE_TYPES.map { ($0, coverageTypeLabel($0)) },
                selected: coverageType
            ) { coverageType = $0 }
            Field("Policy number (optional)", text: $policyNumber)
            Field("Member number (optional)", text: $memberNumber)
            MoneyField("Deductible (optional)", text: $deductible)
            MoneyField("Out-of-pocket max (optional)", text: $oopMax)
            MoneyField("Premium (optional)", text: $premium)
            Field("Currency (e.g. USD)", text: $currency)
            DateField("Renews on (optional)", value: renewalDate) { renewalDate = $0 }
            MemberPicker(members: members, value: memberId) { memberId = $0 }
            MultilineField("Coverage notes (optional — exclusions, excess)", text: $notes, minLines: 2)
        }
        .safeAreaInset(edge: .bottom) { recovery }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        .onChange(of: writeOwner) { _, _ in submit.clear(); insurer = ""; planName = ""; coverageType = ""; policyNumber = ""; memberNumber = ""; deductible = ""; oopMax = ""; premium = ""; currency = ""; renewalDate = ""; memberId = ""; notes = "" }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            submit.clear(); insurer = ""; planName = ""; coverageType = ""; policyNumber = ""; memberNumber = ""; deductible = ""; oopMax = ""; premium = ""; currency = ""; renewalDate = ""; memberId = ""; notes = ""; isPresented?.wrappedValue = false
        }

    }
}

// --- Claim dialog ------------------------------------------------------------

/// `id` when `options` offer it, else "" (none) — how the claim and expense editors seed a policy or
/// claim link, so a deleted one never rides along unseen: what the chips show is what Save sends.
///Twin: android ui/InsuranceScreen.kt `offered`.
func offered(_ id: String?, _ options: [String]) -> String {
    guard let id, options.contains(id) else { return "" }
    return id
}

/// The claim editor's fields as it holds them, and the one body its Save builds — for the page's
/// write and an Inbox draft alike. `draft` reopens a saved draft and wins over `existing` field by
/// field; a policy the list doesn't offer opens as none. Twin: android ui/InsuranceScreen.kt
/// `ClaimDialog` (its remembered fields and Save body).
struct ClaimFields: Hashable {
    var provider: String
    var statusV: String
    var policyId: String
    var serviceDate: String
    var billed: String
    var allowed: String
    var insurerPaid: String
    var owes: String
    var claimNumber: String
    var currency: String
    var memberId: String
    var notes: String

    init(existing: InsuranceClaimOut?, draft: InsuranceClaimCreate?, policies: [InsurancePolicyOut]) {
        provider = draft?.provider ?? existing?.provider ?? ""
        statusV = draft?.status ?? existing?.status ?? "submitted"
        policyId = offered(draft?.policy_id ?? existing?.policy_id, policies.map(\.id))
        serviceDate = draft?.service_date ?? existing?.service_date ?? ""
        billed = (draft?.billed_amount ?? existing?.billed_amount).map { formatDecimalInput($0) } ?? ""
        allowed = (draft?.allowed_amount ?? existing?.allowed_amount).map { formatDecimalInput($0) } ?? ""
        insurerPaid = (draft?.insurer_paid ?? existing?.insurer_paid).map { formatDecimalInput($0) } ?? ""
        owes = (draft?.patient_owes ?? existing?.patient_owes).map { formatDecimalInput($0) } ?? ""
        claimNumber = draft?.claim_number ?? existing?.claim_number ?? ""
        currency = draft?.currency ?? existing?.currency ?? ""
        memberId = draft?.member_id ?? existing?.member_id ?? ""
        notes = draft?.notes ?? existing?.notes ?? ""
    }

    /// Save's body. On an edit (`editing`) a blank text field goes as "" (the page's PATCH drops a
    /// nil); in draft mode it names no person — the Inbox's "File to" owns that.
    func body(editing: Bool, draftMode: Bool) -> InsuranceClaimCreate {
        func opt(_ v: String) -> String? {
            let t = v.trimmedIns
            return t.isEmpty ? (editing ? "" : nil) : t
        }
        return InsuranceClaimCreate(
            member_id: (draftMode || memberId.isEmpty) ? nil : memberId,
            policy_id: policyId.isEmpty ? nil : policyId,
            provider: opt(provider),
            status: statusV,
            service_date: serviceDate.isEmpty ? nil : serviceDate,
            claim_number: opt(claimNumber),
            billed_amount: num(billed),
            allowed_amount: num(allowed),
            insurer_paid: num(insurerPaid),
            patient_owes: num(owes),
            currency: opt(currency),
            notes: opt(notes)
        )
    }
}

struct ClaimDialog: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    @State private var submit = CreateSubmit()
    @State private var leaving = false
    let existing: InsuranceClaimOut?
    let policies: [InsurancePolicyOut]
    let members: [MemberDto]
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> Void
    let onSaved: () -> Void
    // Draft mode (the Inbox's "Add to your records"): with `onDraft` set, Save
    // hands the body to it instead of `onSave`, so nothing is written until the email is filed, and
    // the host closes the sheet. The Inbox's "File to" owns the person, so the picker is hidden and
    // the body names no one (the server sets the filing person; an update may not carry one).
    // Title, fields and Save label stay. `draft` (init) reopens a saved draft and wins over
    // `existing` field by field, so an update draft reopens with `existing` = the picked claim and
    // `draft` = what was saved. Both paths take their body from the one builder, `ClaimFields.body`.
    // TWIN: android ui/InsuranceScreen.kt ClaimDialog (`draft`/`onDraft`),
    // web components/insurance/InsuranceClaimDialog.tsx (`draft`/`onSubmitDraft`).
    let onDraft: ((InsuranceClaimCreate) -> Void)?
    private var draftMode: Bool { onDraft != nil }

    @State private var fields: ClaimFields

    init(
        repo: DossierMDRepository, writeOwner: WriteOwner, isPresented: Binding<Bool>? = nil,
        existing: InsuranceClaimOut?,
        policies: [InsurancePolicyOut],
        members: [MemberDto],
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (WriteSnapshot) async throws -> Void,
        onSaved: @escaping () -> Void,
        draft: InsuranceClaimCreate? = nil,
        onDraft: ((InsuranceClaimCreate) -> Void)? = nil
    ) {
        self.repo = repo; self.writeOwner = writeOwner; self.isPresented = isPresented; self.onSaved = onSaved
        self.existing = existing
        self.policies = policies
        self.members = members
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onDraft = onDraft
        _fields = State(initialValue: ClaimFields(existing: existing, draft: draft, policies: policies))
    }


    private func prepare(_ body: InsuranceClaimCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, failure: "Could not save this claim. Your details are still here.") { snapshot in
                try await onSave(snapshot)
                return .SYNCED
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error, fallback: result.fallback)
            if result.outcome == .SYNCED {
                if existing == nil { fields = ClaimFields(existing: nil, draft: nil, policies: policies) }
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
        InsuranceDialogSheet(
            title: existing != nil ? "Edit claim" : "Add a claim",
            saveLabel: existing != nil ? "Save changes" : "Add claim",
            valid: !submit.editsLocked && (draftMode || !offline.offline) &&
                [fields.billed, fields.allowed, fields.insurerPaid, fields.owes].allSatisfy { $0.trimmedIns.isEmpty || num($0) != nil },
            locked: submit.editsLocked, busy: submit.saving,
            onDismiss: close,
            onSave: {
                let claim = fields.body(editing: existing != nil, draftMode: draftMode)
                if let onDraft { onDraft(claim) } else { prepare(claim) }
            }
        ) {
            MutedText("Your medical data is encrypted with a key unique to your family.")
            Field("Provider (who billed)", text: $fields.provider)
            MutedText("Status")
            ChipRow(
                options: CLAIM_STATUSES.map { ($0, claimStatusLabel($0)) },
                selected: fields.statusV
            ) { fields.statusV = $0 }
            MutedText("Policy")
            ChipRow(
                options: [("", "—")] + policies.map { ($0.id, $0.insurer) },
                selected: fields.policyId
            ) { fields.policyId = $0 }
            DateField("Service date (optional)", value: fields.serviceDate) { fields.serviceDate = $0 }
            MoneyField("Billed (optional)", text: $fields.billed)
            MoneyField("Allowed (optional)", text: $fields.allowed)
            MoneyField("Insurer paid (optional)", text: $fields.insurerPaid)
            MoneyField("You owe (patient responsibility)", text: $fields.owes)
            Field("Claim # (optional)", text: $fields.claimNumber)
            Field("Currency (e.g. USD)", text: $fields.currency)
            if !draftMode {
                MemberPicker(members: members, value: fields.memberId) { fields.memberId = $0 }
            }
            MultilineField("Notes (optional)", text: $fields.notes, minLines: 2)
        }
        .safeAreaInset(edge: .bottom) { recovery }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        .onChange(of: writeOwner) { _, _ in submit.clear(); fields = ClaimFields(existing: nil, draft: nil, policies: policies) }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            submit.clear(); fields = ClaimFields(existing: nil, draft: nil, policies: policies); isPresented?.wrappedValue = false
        }

    }
}

// --- Expense dialog ----------------------------------------------------------

/// The expense editor's fields as it holds them, and the one body its Save builds — for the page's
/// write and an Inbox draft alike. A new expense opens on `defaultDate`; a policy or claim the lists
/// don't offer opens as none. Twin: android ui/InsuranceScreen.kt `ExpenseDialog` (its
/// remembered fields, `valid` and Save body).
struct ExpenseFields: Hashable {
    var amount: String
    var category: String
    var expenseDate: String
    var paidTo: String
    var currency: String
    var reimbursable: Bool
    var reimbursed: String
    var policyId: String
    var claimId: String
    var memberId: String
    var notes: String

    init(existing: MedicalExpenseOut?, draft: MedicalExpenseCreate?, policies: [InsurancePolicyOut],
         claims: [InsuranceClaimOut], defaultDate: String) {
        amount = (draft?.amount ?? existing?.amount).map { formatDecimalInput($0) } ?? ""
        category = draft?.category ?? existing?.category ?? "copay"
        expenseDate = draft?.expense_date ?? existing?.expense_date ?? defaultDate
        paidTo = draft?.paid_to ?? existing?.paid_to ?? ""
        currency = draft?.currency ?? existing?.currency ?? ""
        reimbursable = draft?.reimbursable ?? existing?.reimbursable ?? false
        reimbursed = (draft?.reimbursed_amount ?? existing?.reimbursed_amount).map { formatDecimalInput($0) } ?? ""
        policyId = offered(draft?.policy_id ?? existing?.policy_id, policies.map(\.id))
        claimId = offered(draft?.claim_id ?? existing?.claim_id, claims.map(\.id))
        memberId = draft?.member_id ?? existing?.member_id ?? ""
        notes = draft?.notes ?? existing?.notes ?? ""
    }

    /// Save waits for an amount, zero or more. (The date can't be emptied: the date picker only
    /// picks one.)
    var valid: Bool {
        let t = amount.trimmedIns
        return !t.isEmpty && (num(t).map { $0 >= 0 } ?? false) &&
            (!reimbursable || reimbursed.trimmedIns.isEmpty || num(reimbursed) != nil)
    }

    /// Save's body; see `ClaimFields.body`.
    func body(editing: Bool, draftMode: Bool) -> MedicalExpenseCreate {
        func opt(_ v: String) -> String? {
            let t = v.trimmedIns
            return t.isEmpty ? (editing ? "" : nil) : t
        }
        return MedicalExpenseCreate(
            member_id: (draftMode || memberId.isEmpty) ? nil : memberId,
            policy_id: policyId.isEmpty ? nil : policyId,
            claim_id: claimId.isEmpty ? nil : claimId,
            expense_date: expenseDate,
            category: category,
            amount: num(amount) ?? 0.0,
            currency: opt(currency),
            paid_to: opt(paidTo),
            reimbursable: reimbursable,
            reimbursed_amount: reimbursable ? num(reimbursed) : nil,
            notes: opt(notes)
        )
    }
}

struct ExpenseDialog: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    @State private var submit = CreateSubmit()
    @State private var leaving = false
    let existing: MedicalExpenseOut?
    let policies: [InsurancePolicyOut]
    let claims: [InsuranceClaimOut]
    let members: [MemberDto]
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> Void
    let onSaved: () -> Void
    // A new expense opens on `defaultDate` (init): today in the account zone, or the email's date
    // when the Inbox opens it, with the amount left for the user. Draft mode (`onDraft`,
    // `draft`) is ClaimDialog's, and so is the one builder (`ExpenseFields.body`). TWIN: android
    // ui/InsuranceScreen.kt ExpenseDialog (`defaultDate`/`draft`/`onDraft`), web
    // components/insurance/MedicalExpenseDialog.tsx.
    let onDraft: ((MedicalExpenseCreate) -> Void)?
    private var draftMode: Bool { onDraft != nil }

    @State private var fields: ExpenseFields

    init(
        repo: DossierMDRepository, writeOwner: WriteOwner, isPresented: Binding<Bool>? = nil,
        existing: MedicalExpenseOut?,
        policies: [InsurancePolicyOut],
        claims: [InsuranceClaimOut],
        members: [MemberDto],
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (WriteSnapshot) async throws -> Void,
        onSaved: @escaping () -> Void,
        defaultDate: String = today(),
        draft: MedicalExpenseCreate? = nil,
        onDraft: ((MedicalExpenseCreate) -> Void)? = nil
    ) {
        self.repo = repo; self.writeOwner = writeOwner; self.isPresented = isPresented; self.onSaved = onSaved
        self.existing = existing
        self.policies = policies
        self.claims = claims
        self.members = members
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onDraft = onDraft
        _fields = State(initialValue: ExpenseFields(existing: existing, draft: draft, policies: policies,
                                                    claims: claims, defaultDate: defaultDate))
    }


    private func prepare(_ body: MedicalExpenseCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, failure: "Could not save this expense. Your details are still here.") { snapshot in
                try await onSave(snapshot)
                return .SYNCED
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error, fallback: result.fallback)
            if result.outcome == .SYNCED {
                if existing == nil {
                    fields = ExpenseFields(existing: nil, draft: nil, policies: policies, claims: claims, defaultDate: today())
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
        InsuranceDialogSheet(
            title: existing != nil ? "Edit expense" : "Add an expense",
            saveLabel: existing != nil ? "Save changes" : "Add expense",
            valid: fields.valid && !submit.editsLocked && (draftMode || !offline.offline),
            locked: submit.editsLocked, busy: submit.saving,
            onDismiss: close,
            onSave: {
                let expense = fields.body(editing: existing != nil, draftMode: draftMode)
                if let onDraft { onDraft(expense) } else { prepare(expense) }
            }
        ) {
            MutedText("Your medical data is encrypted with a key unique to your family.")
            MoneyField("Amount", text: $fields.amount)
            MutedText("Category")
            ChipRow(
                options: EXPENSE_CATEGORIES.map { ($0, expenseCategoryLabel($0)) },
                selected: fields.category
            ) { fields.category = $0 }
            DateField("Date", value: fields.expenseDate) { fields.expenseDate = $0 }
            Field("Paid to (optional)", text: $fields.paidTo)
            Field("Currency (e.g. USD)", text: $fields.currency)
            ToggleRow(label: "Claimable back (reimbursable)", checked: fields.reimbursable) { fields.reimbursable = $0 }
            if fields.reimbursable {
                MoneyField("Reimbursed so far (optional)", text: $fields.reimbursed)
            }
            MutedText("Policy")
            ChipRow(
                options: [("", "—")] + policies.map { ($0.id, $0.insurer) },
                selected: fields.policyId
            ) { fields.policyId = $0 }
            MutedText("Claim")
            ChipRow(
                options: [("", "—")] + claims.map { c in
                    (c.id, firstNonBlank(c.provider, c.claim_number) ?? "Claim")
                },
                selected: fields.claimId
            ) { fields.claimId = $0 }
            if !draftMode {
                MemberPicker(members: members, value: fields.memberId) { fields.memberId = $0 }
            }
            MultilineField("Notes (optional)", text: $fields.notes, minLines: 2)
        }
        .safeAreaInset(edge: .bottom) { recovery }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        .onChange(of: writeOwner) { _, _ in
            submit.clear(); fields = ExpenseFields(existing: nil, draft: nil, policies: policies, claims: claims, defaultDate: today())
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            submit.clear(); fields = ExpenseFields(existing: nil, draft: nil, policies: policies, claims: claims, defaultDate: today())
            isPresented?.wrappedValue = false
        }

    }
}

private func firstNonBlank(_ values: String?...) -> String? {
    for v in values {
        if let v, !v.trimmingCharacters(in: .whitespaces).isEmpty { return v }
    }
    return nil
}
