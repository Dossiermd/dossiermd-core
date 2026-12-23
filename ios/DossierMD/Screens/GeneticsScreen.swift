import SwiftUI

// Port of android ui/GeneticsScreen.kt — keep in lockstep (see ios/PORTING.md).
//
// Shared genetics presentation helpers. TWIN: web/src/lib/genetics.ts
// (CLASSIFICATIONS / ZYGOSITIES / classificationTone). Genetics data is Tier-2 by
// default and never leaves the owner's device except via their own portable archive.

/// ACMG 5-tier classification suggestions (free text is still allowed).
let CLASSIFICATIONS = [
    "Pathogenic",
    "Likely pathogenic",
    "Uncertain significance",
    "Likely benign",
    "Benign",
]

let ZYGOSITIES = ["Heterozygous", "Homozygous", "Hemizygous", "Compound heterozygous"]

/// Tone for a classification chip — pathogenic reads as concern, benign as reassuring.
/// Matching on a lowercased prefix so free-text variants still colour sensibly.
func classificationTone(_ classification: String?) -> Tone {
    let c = (classification ?? "").lowercased()
    if c.hasPrefix("pathogenic") { return .CLAY }
    if c.hasPrefix("likely pathogenic") { return .OCHRE }
    if c.contains("uncertain") { return .MUTED }
    if c.contains("benign") { return .SAGE }
    return .MUTED
}

/**
 Structured genetics — variant-level results (gene, classification, zygosity). The most
 identifying data class in the app: everything clinical is encrypted, variants are Tier-2
 by default (no agent/report/share path reads them), and they leave your device only via
 your own portable archive. Person-scoped via the top-bar person switcher (`ActivePerson`).
 */
struct GeneticsScreen: View {
    let repo: DossierMDRepository
    let session: Session

    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var membersRefresh = MembersRefresh.shared

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var addOpen = false
    @State private var editing: GeneticVariantOut? = nil
    @State private var confirmDelete: GeneticVariantOut? = nil

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var variants: LoadState<[GeneticVariantOut]> = .loading
    /// Where the paged variant list stopped; "Load more" advances it.
    @State private var variantsMore = HistoryContinuationState()

    init(repo: DossierMDRepository, session: Session) {
        self.repo = repo
        self.session = session
    }

    var body: some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session) // read-only viewers get no write affordances
        let memberList = members.value ?? []
        // The person comes from the top-bar switcher (ActivePerson); fall back to self.
        let memberId = activePerson.memberId
            ?? session.selfMemberId
            ?? memberList.first { $0.is_self }?.id
            ?? memberList.first?.id
        let person = memberList.first { $0.id == memberId }

        ScreenColumn("Genetics") {
            MutedText(
                person.map { "Genetic test results for \($0.display_name)." }
                    ?? "Structured genetic test results."
            )

            // Privacy note — mirrors the web page's lock callout.
            SectionCard {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "lock")
                        .font(.system(size: 14))
                        .foregroundStyle(Color.brandMutedFg)
                        .padding(.top, 2)
                        .accessibilityHidden(true)
                    MutedText(
                        "Genetic results are the most identifying data you can store. They're " +
                            "encrypted, kept out of the assistant and any shared report by default, " +
                            "and never leave your device except in your own encrypted archive."
                    )
                }
            }

            if memberId != nil && editable {
                Button {
                    addOpen = true
                } label: {
                    Text("Add variant").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }

            ListState(
                state: variants,
                empty: "",
                onRetry: { refresh += 1 },
                emptyContent: {
                    BlurredPreview(
                        title: "No variants recorded",
                        description: "Record variant-level results from a clinical panel or a " +
                            "consumer test — gene, classification and zygosity — kept strictly private.",
                        sample: .LIST,
                        icon: "testtube.2"
                    )
                }
            ) { list in
                SectionCard("Variants") {
                    ForEach(Array(list.enumerated()), id: \.element.id) { i, v in
                        HStack(alignment: .top, spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 8) {
                                    Text(v.gene)
                                        .font(.system(.body, design: .monospaced))
                                        .fontWeight(.semibold)
                                    if let variant = v.variant, !variant.isEmpty {
                                        Text(variant)
                                            .font(.system(.footnote, design: .monospaced))
                                            .foregroundStyle(Color.brandMutedFg)
                                    }
                                }
                                HStack(spacing: 6) {
                                    if let classification = v.classification, !classification.isEmpty {
                                        ClassificationChip(text: classification)
                                    }
                                    if !v.exclude_from_processing {
                                        Pill(text: "Processing enabled", tone: .OCHRE)
                                    }
                                }
                                MutedText(
                                    [
                                        v.zygosity.flatMap { $0.isEmpty ? nil : $0 },
                                        v.condition.flatMap { $0.isEmpty ? nil : $0 },
                                        v.lab.flatMap { $0.isEmpty ? nil : $0 },
                                        v.tested_on.flatMap { $0.isEmpty ? nil : "Tested \(fmtDate($0))" },
                                    ].compactMap { $0 }.joined(separator: " · ")
                                )
                                if let notes = v.notes, !notes.isEmpty { MutedText(notes) }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            if editable {
                                Button {
                                    editing = v
                                } label: {
                                    Image(systemName: "pencil")
                                        .foregroundStyle(Color.brandMutedFg)
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("Edit \(v.gene)")
                                Button {
                                    confirmDelete = v
                                } label: {
                                    Image(systemName: "xmark")
                                        .foregroundStyle(Color.brandMutedFg)
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("Remove \(v.gene)")
                            }
                        }
                        .padding(.vertical, 6)
                        if i != list.count - 1 {
                            Divider().overlay(Color.brandBorder)
                        }
                    }
                }
                if let memberId {
                    HistoryContinuation(rows: $variants, state: $variantsMore, idOf: { $0.id }) { cursor in
                        try await repo.api.geneticVariantHistory(fid, memberId: memberId, cursor: cursor)
                    }
                }
            }

            MedicalDisclaimer(
                "A classification (e.g. \"pathogenic\") reflects a lab's interpretation at the time " +
                    "of testing and can change. Discuss any genetic result with a clinician or genetic " +
                    "counsellor."
            )
        }
        .actionWriteErrors(actions)
        .loadTask(id: "\(fid)|\(membersRefresh.version)", session: session, flags: ["genetics"], into: $members) {
            try await repo.api.members(fid)
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)", session: session, flags: ["genetics"], into: $variants) {
            guard let memberId else { return [] }
            let window = try await repo.api.geneticVariantHistory(fid, memberId: memberId)
            await MainActor.run { if !Task.isCancelled { variantsMore = HistoryContinuationState(window) } }
            return window.items
        }
        // TWIN: web separate create/edit instances / Android owner-only CreateFormMemory.
        .background {
            VariantDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, memberId ?? "", "genetic-variants"),
                isPresented: $addOpen, existing: nil,
                onDismiss: { addOpen = false },
                onSave: { snapshot in
                    _ = try await repo.api.createGeneticVariant(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                },
                onSaved: { addOpen = false; refresh += 1 }
            )
        }
        .sheet(item: $editing) { target in
            VariantDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, target.member_id, "genetic-variants"),
                existing: target,
                onDismiss: { editing = nil },
                onSave: { snapshot in
                    let body = try JSONDecoder().decode(GeneticVariantCreate.self, from: Data(snapshot.bodyJson.utf8))
                    _ = try await repo.api.updateGeneticVariant(snapshot.owner.familyId, target.id, body)
                },
                onSaved: { editing = nil; refresh += 1 }
            )
        }
        .alert(
            "Remove this variant?",
            isPresented: Binding(get: { confirmDelete != nil }, set: { if !$0 { confirmDelete = nil } }),
            presenting: confirmDelete
        ) { v in
            Button("Remove", role: .destructive) {
                actions.run("delete|\(v.id)", "Could not remove this variant. Try again.", deleting: true) {
                    try await repo.api.deleteGeneticVariant(fid, v.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { v in
            Text("The \(v.gene) variant will be removed.")
        }
    }
}

/// A classification pill, coloured by [classificationTone] (twin: web classificationTone).
struct ClassificationChip: View {
    let text: String

    var body: some View {
        Pill(text: text, tone: classificationTone(text))
    }
}

/// A small tinted pill (rounded, tone-coloured), also reused by BetaBadge.
struct Pill: View {
    let text: String
    let tone: Tone
    var foreground: Color? = nil

    var body: some View {
        Text(text)
            .font(.caption2)
            .fontWeight(.semibold)
            .foregroundStyle(foreground ?? toneColor(tone))
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Capsule().fill(toneTint(tone)))
    }
}

private struct VariantDialog: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { existing?.id ?? "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    @State private var leaving = false
    let existing: GeneticVariantOut?
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> Void
    let onSaved: () -> Void

    @State private var gene: String
    @State private var variant: String
    @State private var zygosity: String
    @State private var classification: String
    @State private var condition: String
    @State private var lab: String
    @State private var notes: String
    @State private var testedOn: String
    // Off by default (recommended); when off the variant stays Tier-2.
    @State private var allowProcessing: Bool

    init(
        repo: DossierMDRepository, writeOwner: WriteOwner, isPresented: Binding<Bool>? = nil,
        existing: GeneticVariantOut?,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (WriteSnapshot) async throws -> Void,
        onSaved: @escaping () -> Void
    ) {
        self.repo = repo; self.writeOwner = writeOwner; self.isPresented = isPresented; self.onSaved = onSaved
        self.existing = existing
        self.onDismiss = onDismiss
        self.onSave = onSave
        self._gene = State(initialValue: existing?.gene ?? "")
        self._variant = State(initialValue: existing?.variant ?? "")
        self._zygosity = State(initialValue: existing?.zygosity ?? "")
        self._classification = State(initialValue: existing?.classification ?? "")
        self._condition = State(initialValue: existing?.condition ?? "")
        self._lab = State(initialValue: existing?.lab ?? "")
        self._notes = State(initialValue: existing?.notes ?? "")
        self._testedOn = State(initialValue: existing?.tested_on ?? "")
        self._allowProcessing = State(
            initialValue: existing != nil && !(existing?.exclude_from_processing ?? true)
        )
    }

    private var valid: Bool {
        !gene.trimmingCharacters(in: .whitespaces).isEmpty
    }

    /// On UPDATE the server pops empty values, so "" (not nil) clears an optional field.
    private func opt(_ v: String) -> String? {
        let t = v.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { return existing != nil ? "" : nil }
        return t
    }

    private func save() {
        prepare(
            GeneticVariantCreate(
                member_id: existing?.member_id ?? writeOwner.subjectId,
                gene: gene.trimmingCharacters(in: .whitespaces),
                variant: opt(variant),
                zygosity: opt(zygosity),
                classification: opt(classification),
                condition: opt(condition),
                lab: opt(lab),
                // tested_on is a date column the server sets directly — send nil
                // (not "") when empty so a bad "" never lands in a date field.
                tested_on: testedOn.isEmpty ? nil : testedOn,
                notes: opt(notes),
                exclude_from_processing: !allowProcessing
            )
        )
    }


    private func prepare(_ body: GeneticVariantCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, failure: "Could not save this variant. Your details are still here.") { snapshot in
                try await onSave(snapshot)
                return .SYNCED
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED {
                if existing == nil {
                    gene = existing?.gene ?? ""
                    variant = existing?.variant ?? ""
                    zygosity = existing?.zygosity ?? ""
                    classification = existing?.classification ?? ""
                    condition = existing?.condition ?? ""
                    lab = existing?.lab ?? ""
                    notes = existing?.notes ?? ""
                    testedOn = existing?.tested_on ?? ""
                    allowProcessing = false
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
    /// A restored attempt (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(GeneticVariantCreate.self) else { return false }
        gene = sent.gene; variant = sent.variant ?? ""; zygosity = sent.zygosity ?? ""
        classification = sent.classification ?? ""; condition = sent.condition ?? ""; lab = sent.lab ?? ""
        notes = sent.notes ?? ""; testedOn = sent.tested_on ?? ""; allowProcessing = !sent.exclude_from_processing
        return true
    }
    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(
                            "A structured genetic result. Everything here is encrypted and kept out of " +
                                "any shared report or the assistant by default."
                        )
                        Field("Gene", text: $gene, placeholder: "e.g. BRCA1")
                        Field("Variant (optional — HGVS / rsID)", text: $variant)
                        Field("Classification (optional)", text: $classification)
                        ChipRow(
                            options: CLASSIFICATIONS.map { ($0, $0) },
                            selected: classification
                        ) { classification = $0 }
                        Field("Zygosity (optional)", text: $zygosity)
                        ChipRow(
                            options: ZYGOSITIES.map { ($0, $0) },
                            selected: zygosity
                        ) { zygosity = $0 }
                        Field("Associated condition (optional)", text: $condition)
                        Field("Testing lab / product (optional)", text: $lab)
                        DateField("Tested on (optional)", value: testedOn) { testedOn = $0 }
                        MultilineField("Notes (optional)", text: $notes)
                        ToggleRow(
                            label: "Allow processing (off = Tier-2, recommended)",
                            checked: allowProcessing
                        ) { allowProcessing = $0 }
                    }
                    .padding(16)
                }
                .disabled(submit.editsLocked)
            }
            .background(Color.brandBackground)
            .navigationTitle(existing != nil ? "Edit variant" : "Add a variant")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(existing != nil ? "Save changes" : "Add variant", action: save)
                        .fontWeight(.semibold)
                        .disabled(!valid || submit.editsLocked || offline.offline)
                }
            }
        }

        .safeAreaInset(edge: .bottom) { recovery }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        // A person switch hides the attempt (CreateSubmitStore); the shown person's own attempt
        // reseeds the form, else it starts afresh.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            gene = ""; variant = ""; zygosity = ""; classification = ""; condition = ""; lab = ""; notes = ""; testedOn = ""; allowProcessing = false
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            gene = ""; variant = ""; zygosity = ""; classification = ""; condition = ""; lab = ""; notes = ""; testedOn = ""; allowProcessing = false; isPresented?.wrappedValue = false
        }
        .presentationDetents([.medium, .large])
    }
}

// --- Person-page section (compact summary) -----------------------------------

/**
 Compact genetics summary on the person page — variants with their classification chips.
 Read-only; the editor lives on the Genetics screen. Renders nothing when empty (like the
 web GeneticsCard). TWIN: web components/GeneticsCard.tsx.
 */
struct GeneticsPersonSection: View {
    let repo: DossierMDRepository
    let session: Session
    let memberId: String
    let currentSession: () -> Session?
    private var fid: String { session.activeFamilyId }

    @Environment(\.refreshFeatureAvailability) private var refreshAvailability
    @State private var policyRefusalScope: String?
    @State private var refresh = 0
    @State private var variants: LoadState<[GeneticVariantOut]> = .loading

    var body: some View {
        let list = session.flag("genetics") ? variants.value ?? [] : []
        // The zero-height anchor keeps the load task alive while the section renders nothing.
        ZStack(alignment: .leading) {
            Color.clear.frame(height: 0)
            if session.flag("genetics"), variants.error != nil {
                SectionCard("Genetics") {
                    MutedText("Couldn't load genetics information")
                    Button("Try again") {
                        guard session.permitsCurrentRead(["genetics"], currentSession: currentSession) else { return }
                        refresh += 1
                    }
                }
            }
            if !list.isEmpty {
                SectionCard("Genetics") {
                    ForEach(list.prefix(5)) { v in
                        HStack(spacing: 8) {
                            Image(systemName: "testtube.2")
                                .font(.system(size: 16))
                                .foregroundStyle(Color.brandMutedFg)
                                .accessibilityHidden(true)
                            Text(v.gene)
                                .font(.system(.subheadline, design: .monospaced))
                                .fontWeight(.semibold)
                            if let classification = v.classification, !classification.isEmpty {
                                ClassificationChip(text: classification)
                            }
                            if let condition = v.condition, !condition.isEmpty {
                                MutedText(condition)
                            }
                        }
                        .padding(.vertical, 4)
                    }
                }
            }
        }
        .onChange(of: variants.error) { _, error in
            if error == "feature not available", policyRefusalScope != session.featureReadKey {
                policyRefusalScope = session.featureReadKey
                refreshAvailability()
            }
        }
        .loadTask(id: "\(memberId)|\(refresh)", session: session, flags: ["genetics"], currentSession: currentSession, into: $variants) {
            // The card shows the newest; the first pages hold them.
            try await repo.api.geneticVariantHistory(fid, memberId: memberId).items
        }
    }
}
