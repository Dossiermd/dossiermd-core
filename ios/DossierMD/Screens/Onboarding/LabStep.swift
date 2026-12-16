import SwiftUI

// TWIN: web/src/components/onboarding/LabStep.tsx ↔ Android ui/onboarding/LabStep.kt.
// Body, key rules and recap: Onboarding/OnboardingStepsLogic.swift.

fileprivate extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

/// Quick-add of ONE lab result for the signed-in person, inline in the wizard. It is saved as a
/// one-result panel through the same keyed `createLabPanel` call as `AddLabPanelDialog` (panel type
/// "custom", today's date); the full report is added later from Labs. The flag shown is the dialog's
/// `previewFlag` (the range comparison only) — a preview: the server stores the flag it resolves.
/// When a suggested range will be saved, the step says so first (`labQuickRangeNote`).
struct LabStep: View {
    let scope: FollowUpScope

    init(scope: FollowUpScope) {
        self.scope = scope
        _write = ObservedObject(wrappedValue: scope.write ?? FollowUpWrite())
    }

    @State private var name = ""
    @State private var value = ""
    @State private var unit = ""
    @State private var unitTouched = false
    // The catalogue only helps (suggestions, unit, reference range); a name it lacks still saves.
    @State private var catalog: LoadState<LabCatalog> = .loading
    // ONE retained keyed attempt: a lost answer locks the form as sent and Retry resends it.
    // The wizard holds this write (`scope.write`), so an unconfirmed save outlives the step and the sheet.
    @ObservedObject private var write: FollowUpWrite
    private var submit: CreateSubmit {
        get { write.submit }
        nonmutating set { write.submit = newValue }
    }
    /// The id the server stored for the frozen attempt, for the recap.
    @State private var savedId = ""

    private var repo: DossierMDRepository { scope.vm.repo }
    private var typed: String { name.trimmed }
    private var analytes: [AnalyteCatalogEntry] { catalog.value?.analytes ?? [] }
    private var entry: AnalyteCatalogEntry? { labAnalyteMatch(analytes, typed: typed) }
    private var number: Double? { labNumber(value) }
    private var valueError: String? { !value.trimmed.isEmpty && number == nil ? LAB_VALUE_ERROR : nil }
    private var valid: Bool { labQuickValid(typed: typed, value: number) }
    /// Typed input not yet saved, or an attempt without an answer yet.
    private var dirty: Bool { !typed.isEmpty || !value.trimmed.isEmpty || !unit.trimmed.isEmpty || submit.snapshot != nil }

    var body: some View {
        let fid = scope.familyId, repo = self.repo
        let range = labQuickRange(entry, unit: unit)
        let flag = number == nil ? "—" : previewFlag(number, range?.low, range?.high)
        let rangeNote = labQuickRangeNote(entry, unit: unit)
        VStack(alignment: .leading, spacing: 12) {
            FormActionMessage(error: submit.error,
                onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            Group {
                Field("Test name", text: Binding(get: { name }, set: { onName($0) }), placeholder: "e.g. HbA1c")
                MutedText("Pick from the list, or type your own.")
                ForEach(labSuggestions(analytes, typed: typed), id: \.key) { analyte in
                    Button { onName(analyte.label) } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(analyte.label)
                            if let analyteUnit = analyte.unit, !analyteUnit.isEmpty { MutedText(analyteUnit) }
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                DecimalField("Result", text: $value, error: valueError) { _, _ in }
                Field("Unit", text: Binding(get: { unit }, set: { unit = $0; unitTouched = true }))
            }
            .disabled(submit.editsLocked)
            if flag != "—" {
                // "Abnormal" is the point of a flag — it must not preview in the same neutral tint as a normal result.
                Text(flag)
                    .font(.caption)
                    .foregroundStyle(["Low", "High", "Abnormal", "Critical low", "Critical high"].contains(flag)
                        ? Color.brandDestructive : Color.brandMutedFg)
            }
            // Shown only when a range will be sent with the result.
            if let rangeNote { MutedText(rangeNote) }
            MutedText(LAB_LATER_NOTE)
            OnboardSaveButton(enabled: valid && !submit.saving && !submit.editsLocked, label: "Save result") { save() }
        }
        .loadTask(id: "\(fid)|lab-catalog", into: $catalog) {
            // The catalogue is a labs read: with the page switched off there is nothing to suggest.
            if scope.session.flag("labs") { return try await repo.api.labCatalog(fid) }
            return LabCatalog()
        }
        .onChange(of: dirty, initial: true) { _, isDirty in scope.markDirty(isDirty) }
        // The step leaving the screen hides a send still on the wire: it becomes UNKNOWN and its late
        // answer is ignored (the canonical in-flight rule).
        .onDisappear { submit.parkForPersonSwitch() }
    }

    /// Typing a listed name fills its unit, until the user has typed a unit of their own.
    private func onName(_ next: String) {
        name = next
        if unitTouched { return }
        unit = labAnalyteMatch(analytes, typed: next)?.unit ?? ""
    }

    private func save() {
        guard valid, let number, !submit.saving, !submit.editsLocked else { return }
        let body = labQuickBody(
            memberId: scope.selfId, typed: typed, entry: entry, value: number, unit: unit,
            collectedOn: today(), keepPrivate: scope.session.usage?.default_private)
        do { dispatch(try formWriteSnapshot(body, owner: formWriteOwner(repo, scope.familyId, scope.selfId, "lab-panels"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the result.")) }
    }

    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        let fid = scope.familyId, repo = self.repo
        // The recap line is what was typed, frozen with the attempt.
        let shown = labRecapLabel(panelName: (try? frozen.decoded(LabPanelCreate.self).panel_name) ?? typed, rawValue: value, unit: unit)
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let created = try await repo.api.createLabPanel(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                await MainActor.run { if submit.snapshot == snapshot { savedId = created.id } }
                return .SYNCED
            }
            // Advance only once the result is stored; a refusal keeps what was typed, with the reason.
            guard fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil {
                scope.addRecap(labRecapItem(id: savedId, label: shown))
                scope.onDone()
            }
        }
    }
}
