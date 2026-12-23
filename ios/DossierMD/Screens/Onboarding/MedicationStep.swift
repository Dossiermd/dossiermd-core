import SwiftUI

// TWIN: web/src/components/onboarding/MedicationStep.tsx ↔ Android ui/onboarding/MedicationStep.kt.
// Body, name rules and recap: Onboarding/OnboardingStepsLogic.swift.


/// Quick-add of one REAL medication (`kind: "medication"`) for the signed-in person, inline in the
/// wizard: a name from the same catalogue typeahead as the Medications page, and a schedule from the
/// dose-schedule presets. It makes the same keyed `addSupplement` call as `AddSupplementDialog`;
/// everything the quick-add does not ask for takes the dialog's default. The wizard's record step shows
/// it for its Medication type, over the name typed there (`name`).
struct MedicationStep: View {
    let scope: FollowUpScope

    init(scope: FollowUpScope, name: Binding<String>? = nil) {
        self.scope = scope
        hostName = name
        _write = ObservedObject(wrappedValue: scope.write ?? FollowUpWrite())
    }

    private let hostName: Binding<String>?
    @State private var ownName = ""
    private var nameBinding: Binding<String> { hostName ?? $ownName }
    private var name: String {
        get { nameBinding.wrappedValue }
        nonmutating set { nameBinding.wrappedValue = newValue }
    }
    @State private var preset = SCHEDULE_PRESETS[0].key
    @State private var search = CatalogueSearch<SupplementCatalogItemOut>()
    // ONE retained keyed attempt: a lost answer locks the form as sent and Retry resends it.
    // The wizard holds this write (`scope.write`), so an unconfirmed save outlives the step and the sheet.
    @ObservedObject private var write: FollowUpWrite
    private var submit: CreateSubmit {
        get { write.submit }
        nonmutating set { write.submit = newValue }
    }
    /// The id the server stored for the frozen attempt, for the recap.
    @State private var savedId = ""
    /// Read only once a possible duplicate has to name its person.
    @State private var members: LoadState<[MemberDto]> = .loading

    private var repo: DossierMDRepository { scope.vm.repo }
    private var typed: String { name.trimmed }
    /// Typed input not yet saved (the preset alone is a default), or an attempt without an answer yet.
    private var dirty: Bool { !typed.isEmpty || preset != SCHEDULE_PRESETS[0].key || submit.snapshot != nil }

    var body: some View {
        let fid = scope.familyId, repo = self.repo
        VStack(alignment: .leading, spacing: 12) {
            FormActionMessage(error: submit.error,
                onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            Group {
                Field("Medication", text: nameBinding, placeholder: "e.g. Metformin")
                MutedText("Pick from the list, or type your own.")
                CatalogueSearchNotice(search: $search)
                if typed.count >= CATALOGUE_MIN_QUERY {
                    ForEach(Array(search.items.prefix(8))) { item in
                        Button { name = item.name } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(item.name)
                                MutedText(item.default_dose.map { "\($0.formatted()) \(item.default_unit ?? "")".trimmed } ?? "Medication")
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
                CatalogueScopeNote(search: search, query: name)
                Text("How often").font(.subheadline)
                ChipRow(options: SCHEDULE_PRESETS.map { ($0.key, $0.label) }, selected: preset) { preset = $0 }
            }
            .disabled(submit.editsLocked)
            OnboardSaveButton(enabled: !typed.isEmpty && !submit.saving && !submit.editsLocked, label: "Add medication") { save() }
        }
        // The shared catalogue typeahead (250 ms pause, 2-character floor, failed kept apart from empty).
        .catalogueSearch($search, query: name, scope: "\(fid)|medication") { [repo, fid] q in
            try await repo.api.supplementCatalog(fid, q: q, kind: "medication")
        }
        .onChange(of: dirty, initial: true) { _, isDirty in scope.markDirty(isDirty) }
        // The step leaving the screen hides a send still on the wire: it becomes UNKNOWN and its late
        // answer is ignored (the canonical in-flight rule).
        .onDisappear { submit.parkForPersonSwitch() }
        .task(id: isDuplicateRefusal(submit.lastFailure)) { [repo, fid] in
            guard isDuplicateRefusal(submit.lastFailure), members.value == nil else { return }
            if let read = await LoadState.bounded({ try await repo.api.members(fid) }) { members = read }
        }
        .createDuplicateReview(submit, personOf: { id in members.value?.first { $0.id == id }?.display_name },
                               personLoading: members.isLoading, onConfirm: sendFrozen, onBack: { submit.reopen() })
    }

    private func save() {
        guard !typed.isEmpty, !submit.saving, !submit.editsLocked else { return }
        let body = medicationCreateBody(
            memberId: scope.selfId, typed: typed, picked: pickedCatalogueItem(search.items, typed: typed),
            presetKey: preset, tz: resolvedTimeZone(), startedOn: today(),
            keepPrivate: scope.session.usage?.default_private)
        sendFrozen(body)
    }

    /// `body` under this step's key: the first save, a correction or a confirmed duplicate.
    private func sendFrozen(_ body: SupplementCreate) {
        do { dispatch(try formWriteSnapshot(body, owner: formWriteOwner(repo, scope.familyId, scope.selfId, "supplements"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the medication.")) }
    }

    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        let fid = scope.familyId, repo = self.repo
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let created = try await sendRegimen(snapshot) { body in
                    try await repo.api.addSupplement(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: body)
                }
                guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                await MainActor.run { if submit.snapshot == snapshot { savedId = created.id } }
                return .SYNCED
            }
            // Advance only once the medication is stored; a refusal keeps what was typed, with the reason.
            guard fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil {
                let saved = (try? frozen.decoded(SupplementCreate.self).name) ?? typed
                scope.addRecap(medicationRecapItem(id: savedId, name: saved))
                SupplementsRefresh.shared.bump()
                scope.onDone()
            }
        }
    }
}
