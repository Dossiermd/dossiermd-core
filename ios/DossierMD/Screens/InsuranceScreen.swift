import SwiftUI

// Port of android ui/InsuranceScreen.kt (the screen + tabs; the shared label/tracker math
// lives in Screens/InsuranceLogic.swift, the form dialogs in Screens/InsuranceDialogs.swift).

/// Days until a renewal date (negative = lapsed), computed on local calendar days.
/// TWIN: web `InsurancePage` `daysUntil`.
private func daysUntil(_ iso: String) -> Int {
    guard let target = LocalDate.parse(String(iso.prefix(10))) else { return 0 }
    return target.toEpochDay - LocalDate.now().toEpochDay
}

/// The dominant currency in a set of records (for the Overview header), else "".
private func primaryCurrency(_ currencies: [String?]) -> String {
    var counts: [String: Int] = [:]
    var order: [String] = []
    for c in currencies {
        let t = (c ?? "").trimmingCharacters(in: .whitespaces)
        if t.isEmpty { continue }
        if counts[t] == nil { order.append(t) }
        counts[t] = (counts[t] ?? 0) + 1
    }
    var best = ""
    var n = 0
    for c in order {
        let k = counts[c] ?? 0
        if k > n {
            best = c
            n = k
        }
    }
    return best
}

/**
 * Insurance hub — the care-admin "shoebox drawer" as four tabs (mirrors the web
 * `InsurancePage`): an Overview with the deductible/out-of-pocket tracker, Policies,
 * Claims and out-of-pocket Expenses. Only dates, claim status and expense category are
 * Tier-0 (the server never learns amounts/insurers); the tracker totals are computed
 * here, over the decrypted data.
 */
struct InsuranceScreen: View {
    let repo: DossierMDRepository
    let session: Session
    // A claim's or expense's attached file opens in the document detail, as Documents opens one.
    let onOpenDocument: (String) -> Void

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var tab = "overview"
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var policies: LoadState<[InsurancePolicyOut]> = .loading
    @State private var claims: LoadState<[InsuranceClaimOut]> = .loading
    @State private var expenses: LoadState<[MedicalExpenseOut]> = .loading
    /// Where each paged history stopped; "Load more" advances it.
    @State private var policiesMore = HistoryContinuationState()
    @State private var claimsMore = HistoryContinuationState()
    @State private var expensesMore = HistoryContinuationState()

    var body: some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session)
        let memberList = members.value ?? []
        let policyList = policies.value ?? []
        let claimList = claims.value ?? []
        let expenseList = expenses.value ?? []
        func memberName(_ id: String?) -> String {
            guard let id, !id.isEmpty else { return "Whole family" }
            return memberList.first { $0.id == id }?.display_name ?? "One person"
        }
        let onChanged: () -> Void = { refresh += 1 }

        return ScreenColumn("Insurance") {
            MutedText(
                "Policies, claims and out-of-pocket costs — with a deductible tracker, so the admin " +
                    "drawer is never a shoebox again."
            )
            ChipRow(
                options: [
                    ("overview", "Overview"), ("policies", "Policies"),
                    ("claims", "Claims"), ("expenses", "Expenses"),
                ],
                selected: tab
            ) { tab = $0 }
            HistoryContinuation(rows: $policies, state: $policiesMore, idOf: { $0.id }) { cursor in
                try await repo.api.insurancePolicyHistory(fid, cursor: cursor)
            }
            HistoryContinuation(rows: $claims, state: $claimsMore, idOf: { $0.id }) { cursor in
                try await repo.api.insuranceClaimHistory(fid, cursor: cursor)
            }
            HistoryContinuation(rows: $expenses, state: $expensesMore, idOf: { $0.id }) { cursor in
                try await repo.api.medicalExpenseHistory(fid, cursor: cursor)
            }
            // Retain tab owners while hidden: web forceMount / Android screen-owned memory.
            ZStack(alignment: .top) {
                PoliciesTab(
                    repo: repo, session: session, fid: fid, actions: actions, editable: editable,
                    policies: policyList, members: memberList, loading: policies.isLoading,
                    memberName: memberName, onChanged: onChanged
                )
                .frame(height: tab == "policies" ? nil : 0)
                .clipped()
                .opacity(tab == "policies" ? 1 : 0)
                .allowsHitTesting(tab == "policies")
                .accessibilityHidden(tab != "policies")
                ClaimsTab(
                    repo: repo, fid: fid, actions: actions, editable: editable, claims: claimList,
                    policies: policyList, knownPolicies: policies, members: memberList, loading: claims.isLoading,
                    memberName: memberName, onChanged: onChanged, onOpenDocument: onOpenDocument
                )
                .frame(height: tab == "claims" ? nil : 0)
                .clipped()
                .opacity(tab == "claims" ? 1 : 0)
                .allowsHitTesting(tab == "claims")
                .accessibilityHidden(tab != "claims")
                ExpensesTab(
                    repo: repo, fid: fid, actions: actions, editable: editable, expenses: expenseList,
                    policies: policyList, knownPolicies: policies, claims: claimList, knownClaims: claims, members: memberList,
                    loading: expenses.isLoading, memberName: memberName, onChanged: onChanged,
                    onOpenDocument: onOpenDocument
                )
                .frame(height: tab == "expenses" ? nil : 0)
                .clipped()
                .opacity(tab == "expenses" ? 1 : 0)
                .allowsHitTesting(tab == "expenses")
                .accessibilityHidden(tab != "expenses")
                OverviewTab(
                    policies: policyList,
                    claims: claimList,
                    expenses: expenseList,
                    loading: policies.isLoading || claims.isLoading || expenses.isLoading,
                    // Sums over every claim and expense: never over a prefix.
                    totalsComplete: policiesMore.complete && claimsMore.complete && expensesMore.complete
                )
                .frame(height: tab == "overview" ? nil : 0)
                .clipped()
                .opacity(tab == "overview" ? 1 : 0)
                .allowsHitTesting(tab == "overview")
                .accessibilityHidden(tab != "overview")
            }
        }
        .actionWriteErrors(actions)
        .loadTask(id: fid, into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)-\(refresh)", into: $policies) {
            let window = try await repo.api.insurancePolicyHistory(fid)
            await MainActor.run { if !Task.isCancelled { policiesMore = HistoryContinuationState(window) } }
            return window.items
        }
        .loadTask(id: "\(fid)-\(refresh)", into: $claims) {
            let window = try await repo.api.insuranceClaimHistory(fid)
            await MainActor.run { if !Task.isCancelled { claimsMore = HistoryContinuationState(window) } }
            return window.items
        }
        .loadTask(id: "\(fid)-\(refresh)", into: $expenses) {
            let window = try await repo.api.medicalExpenseHistory(fid)
            await MainActor.run { if !Task.isCancelled { expensesMore = HistoryContinuationState(window) } }
            return window.items
        }
    }
}

// --- Overview ----------------------------------------------------------------

private struct OverviewTab: View {
    let policies: [InsurancePolicyOut]
    let claims: [InsuranceClaimOut]
    let expenses: [MedicalExpenseOut]
    let loading: Bool
    var totalsComplete: Bool = true

    var body: some View {
        if loading {
            CenteredLoader()
        } else if !totalsComplete {
            // Sums over a prefix of the history would understate what was spent.
            MutedText(HISTORY_TOTALS_INCOMPLETE)
        } else if policies.isEmpty && claims.isEmpty && expenses.isEmpty {
            BlurredPreview(
                title: "Nothing tracked yet",
                description: "Add a policy, then log claims and out-of-pocket costs to see your " +
                    "deductible progress and what's owed back.",
                sample: .LIST,
                icon: "shield"
            )
        } else {
            let year = LocalDate.now().year
            let cur = primaryCurrency(
                expenses.map { $0.currency } + claims.map { $0.currency } + policies.map { $0.currency }
            )
            let ytd = ytdOutOfPocket(expenses, year)
            let owed = reimbursableOwed(expenses)
            let openClaims = claims.filter { $0.status != "paid" && $0.status != "closed" }.count
            let byStatus = claims.reduce(into: [String: Int]()) { counts, c in counts[c.status, default: 0] += 1 }
                .sorted { $0.key < $1.key }
            let trackable = policies.filter { $0.deductible != nil || $0.out_of_pocket_max != nil }

            let tiles: [(String, String, String)] = [
                ("Out-of-pocket \(year)", formatMoney(ytd, cur), "creditcard"),
                ("Reimbursable owed", formatMoney(owed, cur), "creditcard"),
                ("Open claims", String(openClaims), "doc.text"),
            ]
            let rows = stride(from: 0, to: tiles.count, by: 2).map { Array(tiles[$0..<min($0 + 2, tiles.count)]) }
            ForEach(Array(rows.enumerated()), id: \.offset) { _, rowTiles in
                HStack(alignment: .top, spacing: 12) {
                    ForEach(Array(rowTiles.enumerated()), id: \.offset) { _, tile in
                        StatCard(label: tile.0, value: tile.1, icon: tile.2)
                    }
                    if rowTiles.count == 1 { Spacer().frame(maxWidth: .infinity) }
                }
            }

            if !trackable.isEmpty {
                SectionCard("Deductible & out-of-pocket · \(year)") {
                    ForEach(Array(trackable.enumerated()), id: \.element.id) { i, p in
                        let prog = policyProgress(p, expenses, year)
                        VStack(alignment: .leading, spacing: 4) {
                            HStack {
                                Text(p.insurer + (p.coverage_type.map { " · \(coverageTypeLabel($0))" } ?? ""))
                                    .font(.subheadline)
                                    .fontWeight(.medium)
                                Spacer(minLength: 0)
                                MutedText("\(formatMoney(prog.ytd, p.currency ?? cur)) spent")
                            }
                            if let pct = prog.deductiblePct {
                                let label = "Deductible \(formatMoney(prog.ytd, p.currency ?? cur)) of " +
                                    "\(formatMoney(p.deductible, p.currency ?? cur)) · \(Int(pct * 100))%"
                                ProgressBar(pct: pct, color: .brandPrimary, description: label)
                                MutedText(label)
                            }
                            if let pct = prog.oopPct {
                                let label = "Out-of-pocket max \(formatMoney(prog.ytd, p.currency ?? cur)) of " +
                                    "\(formatMoney(p.out_of_pocket_max, p.currency ?? cur)) · \(Int(pct * 100))%"
                                ProgressBar(pct: pct, color: toneColor(.OCHRE), description: label)
                                MutedText(label)
                            }
                        }
                        if i != trackable.count - 1 {
                            Divider().overlay(Color.brandBorder).padding(.top, 2)
                        }
                    }
                }
            }

            if !claims.isEmpty {
                SectionCard("Claims by status") {
                    FlowRowLayout(spacing: 8) {
                        ForEach(byStatus, id: \.key) { pair in
                            ToneBadge(text: "\(claimStatusLabel(pair.key)) · \(pair.value)", tone: claimStatusTone(pair.key))
                        }
                    }
                }
            }
        }
    }
}

private struct ProgressBar: View {
    let pct: Double
    let color: Color
    let description: String

    var body: some View {
        ProgressView(value: pct)
            .tint(color)
            .frame(maxWidth: .infinity)
            .accessibilityLabel(description)
    }
}

/// A tone-coloured status/count pill. TWIN: web `StatusPill` / the status chips.
private struct ToneBadge: View {
    let text: String
    let tone: String

    var body: some View {
        let (fg, bg): (Color, Color) = {
            switch tone {
            case "good": return (toneColor(.SAGE), toneTint(.SAGE))
            case "warn": return (toneColor(.OCHRE), toneTint(.OCHRE))
            case "bad": return (.brandDestructive, Color.brandDestructive.opacity(0.10))
            default: return (.brandMutedFg, .brandMuted)
            }
        }()
        Text(text)
            .font(.caption2)
            .fontWeight(.semibold)
            .foregroundStyle(fg)
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Capsule().fill(bg))
    }
}

/// A claim's or expense's linked document: "Attached file" opens it in the document detail.
/// A read, so viewers see it too. TWIN: android ui/InsuranceScreen.kt `AttachedFileLink`, web
/// pages/InsurancePage.tsx `AttachedFileLink`.
private struct AttachedFileLink: View {
    let documentId: String
    let onOpen: (String) -> Void

    var body: some View {
        Button {
            onOpen(documentId)
        } label: {
            Label("Attached file", systemImage: "paperclip")
                .font(.subheadline)
        }
        .accessibilityLabel("Open attached file")
    }
}

// `FlowRowLayout` (the status pills' wrapping row) now lives once in UI/Common.swift, beside
// `ChipRow`, which is built on it.

// --- Policies ----------------------------------------------------------------

private struct PoliciesTab: View {
    let repo: DossierMDRepository
    let session: Session
    let fid: String
    @ObservedObject var actions: ActionWrites
    let editable: Bool
    let policies: [InsurancePolicyOut]
    let members: [MemberDto]
    let loading: Bool
    let memberName: (String?) -> String
    let onChanged: () -> Void

    @State private var addOpen = false
    @State private var editing: InsurancePolicyOut?
    @State private var confirmDelete: InsurancePolicyOut?
    @State private var toast: String?
    // A one-tap create keys on its tap target — the policy — and takes a fresh key once its
    // reminder lands: a tap retried after a lost answer replays instead of adding a second one
    // (twin of Android PoliciesTab's `reminderKeys`).
    @State private var reminderWrites: [String: CreateSubmit] = [:]

    private func addRenewalReminder(_ p: InsurancePolicyOut) {
        guard let renewal = p.renewal_date else { return }
        guard let mid = p.member_id ?? session.defaultPersonId ?? members.first?.id else { return }
        do {
            let create = EventCreate(member_id: mid, event_type: "other", scheduled_for: renewal,
                title: "Insurance renewal — \(p.insurer)", recurrence_interval: 1, recurrence_unit: "year", reminder_days_before: 14)
            let proposal = try formWriteSnapshot(create, owner: formWriteOwner(repo, fid, mid, "events", userId: session.me.id), submit: reminderWrites[p.id] ?? CreateSubmit())
            dispatchReminder(proposal, target: p.id)
        } catch {
            var write = reminderWrites[p.id] ?? CreateSubmit()
            write.end(formWriteFailureMessage(error, "Could not prepare the reminder.")); reminderWrites[p.id] = write
        }
    }
    private func dispatchReminder(_ proposal: WriteSnapshot, target: String) {
        var write = reminderWrites[target] ?? CreateSubmit()
        let started = write.begin(snapshot: proposal)
        reminderWrites[target] = write
        guard let frozen = started else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.createEvent(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard reminderWrites[target]?.snapshot == frozen, fid == frozen.owner.familyId,
                  formWriteCurrent(frozen, repo: repo) else { return }
            reminderWrites[target]?.end(outcome: result.outcome, error: result.error)
            if result.outcome != nil && result.error == nil {
                reminderWrites[target] = nil; toast = "Yearly renewal reminder added to the calendar"
            }
        }
    }

    @ViewBuilder private var addButton: some View {
        if editable {
            Button {
                addOpen = true
            } label: {
                Text("Add policy").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }

    var body: some View {
        Group {
            if loading {
                CenteredLoader()
            } else if policies.isEmpty {
                BlurredPreview(
                    title: "No policies yet",
                    description: "Keep policy and member numbers at hand, and get a nudge before each renewal.",
                    sample: .LIST,
                    icon: "shield"
                ) { addButton }
            } else {
                addButton
                SectionCard("Policies") {
                    ForEach(Array(policies.enumerated()), id: \.element.id) { i, p in
                        HStack(alignment: .top, spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 8) {
                                    Text(p.insurer).font(.body).fontWeight(.medium)
                                    if let ct = p.coverage_type, !ct.isEmpty {
                                        ToneBadge(text: coverageTypeLabel(ct), tone: "neutral")
                                    }
                                    RenewalBadge(policy: p)
                                }
                                MutedText(
                                    [
                                        filled(p.plan_name),
                                        filled(p.policy_number).map { "Policy \($0)" },
                                        filled(p.member_number).map { "Member \($0)" },
                                        memberName(p.member_id),
                                        p.deductible.map { "Deductible \(formatMoney($0, p.currency))" },
                                        p.out_of_pocket_max.map { "OOP max \(formatMoney($0, p.currency))" },
                                        p.premium.map { "Premium \(formatMoney($0, p.currency))" },
                                    ].compactMap { $0 }.joined(separator: " · ")
                                )
                                if let notes = filled(p.coverage_notes) { MutedText(notes) }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            if editable {
                                if p.renewal_date != nil {
                                    Button {
                                        addRenewalReminder(p)
                                    } label: {
                                        Image(systemName: "bell.badge")
                                    }
                                    .accessibilityLabel("Add a renewal reminder for \(p.insurer)")
                                    .disabled(reminderWrites[p.id]?.editsLocked == true)
                                    if let write = reminderWrites[p.id] {
                                        FormActionMessage(error: write.error,
                                            onRetry: write.canRetry ? { if let snapshot = write.snapshot { dispatchReminder(snapshot, target: p.id) } } : nil,
                                            retryEnabled: !write.saving, failureRevision: write.failureRevision,
                    onStartNewAfterReview: write.phase == .PARKED ? { reminderWrites[p.id]?.startNewAfterReview() } : nil)
                                    }
                                }
                                Button {
                                    editing = p
                                } label: {
                                    Image(systemName: "pencil")
                                }
                                .accessibilityLabel("Edit \(p.insurer)")
                                Button {
                                    confirmDelete = p
                                } label: {
                                    Image(systemName: "xmark")
                                }
                                .accessibilityLabel("Remove \(p.insurer)")
                            }
                        }
                        .padding(.vertical, 6)
                        if i != policies.count - 1 { Divider().overlay(Color.brandBorder) }
                    }
                }
            }
        }
        .toast(message: $toast)
        .onChange(of: fid) { _, _ in reminderWrites.removeAll() }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in reminderWrites.removeAll() }
        // TWIN: web separate create/edit instances / Android owner-only CreateFormMemory.
        .background {
            PolicyDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, "", "insurance-policies"),
                isPresented: $addOpen, existing: nil,
                members: members,
                onDismiss: { addOpen = false },
                onSave: { snapshot in
                    _ = try await repo.api.createInsurancePolicy(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                },
                onSaved: { addOpen = false; onChanged() }
            )
        }
        .sheet(item: $editing) { target in
            PolicyDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, "", "insurance-policies"),
                existing: target,
                members: members,
                onDismiss: { editing = nil },
                onSave: { snapshot in
                    let body = try JSONDecoder().decode(InsurancePolicyCreate.self, from: Data(snapshot.bodyJson.utf8))
                    _ = try await repo.api.updateInsurancePolicy(snapshot.owner.familyId, target.id, body)
                },
                onSaved: { editing = nil; onChanged() }
            )
        }
        .confirmDialog(
            "Remove this policy?",
            isPresented: Binding(
                get: { confirmDelete != nil },
                set: { if !$0 { confirmDelete = nil } }
            ),
            message: "The \(confirmDelete?.insurer ?? "") policy will be removed.",
            confirmLabel: "Remove"
        ) {
            if let p = confirmDelete {
                actions.run("delete|\(p.id)", "Could not remove this policy. Try again.", deleting: true) {
                    try await repo.api.deleteInsurancePolicy(fid, p.id)
                } onDone: { onChanged() }
            }
        }
    }
}

/// "Lapsed <date>" / "Renews today" / "Renews in N d" pill — amber when ≤30 days, red
/// when lapsed. TWIN: web `renewalBadge`.
private struct RenewalBadge: View {
    let policy: InsurancePolicyOut

    var body: some View {
        if let renewal = policy.renewal_date {
            let days = daysUntil(renewal)
            let (fg, bg): (Color, Color) = {
                if days < 0 { return (.brandDestructive, Color.brandDestructive.opacity(0.10)) }
                if days <= 30 { return (toneColor(.OCHRE), toneTint(.OCHRE)) }
                return (.brandMutedFg, .brandMuted)
            }()
            let label: String = {
                if days < 0 { return "Lapsed \(fmtDate(renewal))" }
                if days == 0 { return "Renews today" }
                return "Renews in \(days) d"
            }()
            Text(label)
                .font(.caption2)
                .fontWeight(.semibold)
                .foregroundStyle(fg)
                .padding(.horizontal, 8)
                .padding(.vertical, 2)
                .background(Capsule().fill(bg))
        }
    }
}

// --- Claims ------------------------------------------------------------------

private struct ClaimsTab: View {
    let repo: DossierMDRepository
    let fid: String
    @ObservedObject var actions: ActionWrites
    let editable: Bool
    let claims: [InsuranceClaimOut]
    let policies: [InsurancePolicyOut]
    let knownPolicies: LoadState<[InsurancePolicyOut]>
    let members: [MemberDto]
    let loading: Bool
    let memberName: (String?) -> String
    let onChanged: () -> Void
    let onOpenDocument: (String) -> Void

    @State private var addOpen = false
    @State private var editing: InsuranceClaimOut?
    @State private var confirmDelete: InsuranceClaimOut?

    private func policyName(_ id: String?) -> String? {
        policies.first { $0.id == id }?.insurer
    }

    @ViewBuilder private var addButton: some View {
        if editable {
            Button {
                addOpen = true
            } label: {
                Text("Add claim").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }

    var body: some View {
        Group {
            if loading {
                CenteredLoader()
            } else if claims.isEmpty {
                BlurredPreview(
                    title: "No claims yet",
                    description: "Track a claim from submission to payment — billed, allowed, insurer-paid and what you owe.",
                    sample: .LIST,
                    icon: "doc.text"
                ) { addButton }
            } else {
                addButton
                SectionCard("Claims") {
                    ForEach(Array(claims.enumerated()), id: \.element.id) { i, c in
                        HStack(alignment: .top, spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 8) {
                                    Text(claimLabel(c))
                                        .font(.body)
                                        .fontWeight(.medium)
                                    ToneBadge(text: claimStatusLabel(c.status), tone: claimStatusTone(c.status))
                                }
                                MutedText(
                                    [
                                        filled(c.service_date).map { fmtDate($0) },
                                        policyName(c.policy_id),
                                        memberName(c.member_id),
                                        filled(c.claim_number).map { "#\($0)" },
                                        c.billed_amount.map { "Billed \(formatMoney($0, c.currency))" },
                                        c.insurer_paid.map { "Insurer \(formatMoney($0, c.currency))" },
                                        c.patient_owes.map { "You owe \(formatMoney($0, c.currency))" },
                                    ].compactMap { $0 }.joined(separator: " · ")
                                )
                                if let notes = filled(c.notes) { MutedText(notes) }
                                if let documentId = filled(c.document_id) {
                                    AttachedFileLink(documentId: documentId, onOpen: onOpenDocument)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            if editable {
                                Button {
                                    editing = c
                                } label: {
                                    Image(systemName: "pencil")
                                }
                                .accessibilityLabel("Edit claim")
                                Button {
                                    confirmDelete = c
                                } label: {
                                    Image(systemName: "xmark")
                                }
                                .accessibilityLabel("Remove claim")
                            }
                        }
                        .padding(.vertical, 6)
                        if i != claims.count - 1 { Divider().overlay(Color.brandBorder) }
                    }
                }
            }
        }
        // TWIN: web separate create/edit instances / Android owner-only CreateFormMemory.
        .background {
            ClaimDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, "", "insurance-claims"),
                isPresented: $addOpen, existing: nil,
                policies: policies, members: members,
                onDismiss: { addOpen = false },
                onSave: { snapshot in
                    _ = try await repo.api.createInsuranceClaim(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                },
                onSaved: { addOpen = false; onChanged() }
            )
        }
        .sheet(item: $editing) { target in
            // Over a list still loading, or one that failed, a save would clear the record's link unseen.
            InsuranceListsGate(lists: insuranceChoiceLists(knownPolicies, nil), title: "Edit claim",
                               withClaims: false, onRetry: onChanged, onDismiss: { editing = nil }) { choices, _ in
                ClaimDialog(
                    repo: repo, writeOwner: formWriteOwner(repo, fid, "", "insurance-claims"),
                    existing: target,
                    policies: choices, members: members,
                    onDismiss: { editing = nil },
                    onSave: { snapshot in
                        let body = try JSONDecoder().decode(InsuranceClaimCreate.self, from: Data(snapshot.bodyJson.utf8))
                        let unseen = offered(target.policy_id, choices.map(\.id)).isEmpty ? Set(["policy_id"]) : []
                        _ = try await repo.api.updateInsuranceClaim(snapshot.owner.familyId, target.id,
                                                                    pageEditBody(claimUpdateBody(body), memberId: body.member_id, notOffered: unseen))
                    },
                    onSaved: { editing = nil; onChanged() }
                )
            }
        }
        .confirmDialog(
            "Remove this claim?",
            isPresented: Binding(
                get: { confirmDelete != nil },
                set: { if !$0 { confirmDelete = nil } }
            ),
            message: "The claim will be removed.",
            confirmLabel: "Remove"
        ) {
            if let c = confirmDelete {
                actions.run("delete|\(c.id)", "Could not remove this claim. Try again.", deleting: true) {
                    try await repo.api.deleteInsuranceClaim(fid, c.id)
                } onDone: { onChanged() }
            }
        }
    }
}

// --- Expenses ----------------------------------------------------------------

private struct ExpensesTab: View {
    let repo: DossierMDRepository
    let fid: String
    @ObservedObject var actions: ActionWrites
    let editable: Bool
    let expenses: [MedicalExpenseOut]
    let policies: [InsurancePolicyOut]
    let knownPolicies: LoadState<[InsurancePolicyOut]>
    let claims: [InsuranceClaimOut]
    let knownClaims: LoadState<[InsuranceClaimOut]>
    let members: [MemberDto]
    let loading: Bool
    let memberName: (String?) -> String
    let onChanged: () -> Void
    let onOpenDocument: (String) -> Void

    @State private var addOpen = false
    @State private var editing: MedicalExpenseOut?
    @State private var confirmDelete: MedicalExpenseOut?

    @ViewBuilder private var addButton: some View {
        if editable {
            Button {
                addOpen = true
            } label: {
                Text("Add expense").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }

    var body: some View {
        Group {
            if loading {
                CenteredLoader()
            } else if expenses.isEmpty {
                BlurredPreview(
                    title: "No expenses yet",
                    description: "Log copays, prescriptions and non-covered costs — and flag the ones you can claim back.",
                    sample: .LIST,
                    icon: "creditcard"
                ) { addButton }
            } else {
                addButton
                SectionCard("Out-of-pocket expenses") {
                    ForEach(Array(expenses.enumerated()), id: \.element.id) { i, e in
                        HStack(alignment: .top, spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 8) {
                                    Text(expenseLabel(e))
                                        .font(.body)
                                        .fontWeight(.medium)
                                    ToneBadge(text: expenseCategoryLabel(e.category), tone: "neutral")
                                    if e.reimbursable {
                                        Text(e.reimbursed_amount != nil ? "Reimbursed" : "Claimable")
                                            .font(.caption2)
                                            .fontWeight(.semibold)
                                            .foregroundStyle(toneColor(.STEEL))
                                            .padding(.horizontal, 8)
                                            .padding(.vertical, 2)
                                            .background(Capsule().fill(toneTint(.STEEL)))
                                    }
                                }
                                MutedText(
                                    [
                                        fmtDate(e.expense_date),
                                        filled(e.paid_to),
                                        memberName(e.member_id),
                                    ].compactMap { $0 }.joined(separator: " · ")
                                )
                                if let notes = filled(e.notes) { MutedText(notes) }
                                if let documentId = filled(e.document_id) {
                                    AttachedFileLink(documentId: documentId, onOpen: onOpenDocument)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            if editable {
                                Button {
                                    editing = e
                                } label: {
                                    Image(systemName: "pencil")
                                }
                                .accessibilityLabel("Edit expense")
                                Button {
                                    confirmDelete = e
                                } label: {
                                    Image(systemName: "xmark")
                                }
                                .accessibilityLabel("Remove expense")
                            }
                        }
                        .padding(.vertical, 6)
                        if i != expenses.count - 1 { Divider().overlay(Color.brandBorder) }
                    }
                }
            }
        }
        // TWIN: web separate create/edit instances / Android owner-only CreateFormMemory.
        .background {
            ExpenseDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, "", "medical-expenses"),
                isPresented: $addOpen, existing: nil,
                policies: policies, claims: claims, members: members,
                onDismiss: { addOpen = false },
                onSave: { snapshot in
                    _ = try await repo.api.createMedicalExpense(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                },
                onSaved: { addOpen = false; onChanged() }
            )
        }
        .sheet(item: $editing) { target in
            // Over a list still loading, or one that failed, a save would clear the record's link unseen.
            InsuranceListsGate(lists: insuranceChoiceLists(knownPolicies, knownClaims), title: "Edit expense",
                               withClaims: true, onRetry: onChanged, onDismiss: { editing = nil }) { choices, claimChoices in
                ExpenseDialog(
                    repo: repo, writeOwner: formWriteOwner(repo, fid, "", "medical-expenses"),
                    existing: target,
                    policies: choices, claims: claimChoices, members: members,
                    onDismiss: { editing = nil },
                    onSave: { snapshot in
                        let body = try JSONDecoder().decode(MedicalExpenseCreate.self, from: Data(snapshot.bodyJson.utf8))
                        var unseen = Set<String>()
                        if offered(target.policy_id, choices.map(\.id)).isEmpty { unseen.insert("policy_id") }
                        if offered(target.claim_id, claimChoices.map(\.id)).isEmpty { unseen.insert("claim_id") }
                        _ = try await repo.api.updateMedicalExpense(snapshot.owner.familyId, target.id,
                                                                    pageEditBody(expenseUpdateBody(body), memberId: body.member_id, notOffered: unseen))
                    },
                    onSaved: { editing = nil; onChanged() }
                )
            }
        }
        .confirmDialog(
            "Remove this expense?",
            isPresented: Binding(
                get: { confirmDelete != nil },
                set: { if !$0 { confirmDelete = nil } }
            ),
            message: "The expense will be removed.",
            confirmLabel: "Remove"
        ) {
            if let e = confirmDelete {
                actions.run("delete|\(e.id)", "Could not remove this expense. Try again.", deleting: true) {
                    try await repo.api.deleteMedicalExpense(fid, e.id)
                } onDone: { onChanged() }
            }
        }
    }
}
