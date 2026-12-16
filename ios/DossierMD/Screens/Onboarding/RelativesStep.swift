import SwiftUI

// TWIN: web/src/components/onboarding/RelativesStep.tsx ↔ Android ui/onboarding/RelativesStep.kt.
// Body, choices, limit sentence and recap: Onboarding/OnboardingStepsLogic.swift.

fileprivate extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

/// Follow-up step: add close relatives, inline in the wizard. The person AND the relationship to the
/// signed-in user go in ONE keyed request (as the web step does), looping with "Add another" until
/// "Done". At the plan's person limit the step says so in one plain sentence and keeps the typed name.
struct RelativesStep: View {
    let scope: FollowUpScope

    init(scope: FollowUpScope) {
        self.scope = scope
        _write = ObservedObject(wrappedValue: scope.write ?? FollowUpWrite())
    }

    @State private var name = ""
    @State private var term = DEFAULT_RELATIVE
    @State private var birthYear = ""
    /// Names saved by this step so far (for "Added Rose. 2 relatives so far.").
    @State private var saved: [String] = []
    @State private var justSaved = false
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
    private var currentYear: Int { Calendar.current.component(.year, from: Date()) }
    private var year: (year: Int?, ok: Bool) { relativeBirthYear(birthYear, currentYear: currentYear) }
    /// Typed input not yet saved (the relationship alone is a default), or an attempt without an answer yet.
    private var dirty: Bool {
        !name.trimmed.isEmpty || !birthYear.isEmpty || term != DEFAULT_RELATIVE || submit.snapshot != nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if justSaved {
                Text(relativeSavedLine(name: saved.last ?? "", count: saved.count))
                    .accessibilityAddTraits(.updatesFrequently)
                HStack {
                    Button("Add another") { justSaved = false }.buttonStyle(.bordered)
                    Button("Done") { scope.onDone() }.buttonStyle(.borderedProminent)
                }
            } else {
                FormActionMessage(error: submit.error,
                    onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                    retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                Group {
                    Field("Their name", text: $name, placeholder: "e.g. Rose")
                    Text("Relationship to you").font(.subheadline)
                    ChipRow(options: RELATIVE_CHOICES.map { ($0.label, $0.label) } + [RELATIVE_NO_EDGE], selected: term) { term = $0 }
                    Field("Birth year (optional)", text: $birthYear, placeholder: "1960", keyboard: .numberPad)
                        .onChange(of: birthYear) { _, value in
                            let digits = value.filter(\.isNumber)
                            if digits != value { birthYear = digits }
                        }
                    if !year.ok { WriteErrorText(message: "Enter a year from 1850 to \(currentYear).") }
                }
                .disabled(submit.editsLocked)
                OnboardSaveButton(enabled: !name.trimmed.isEmpty && relativeTermReady(term) && year.ok && !submit.saving && !submit.editsLocked) { save() }
                if !saved.isEmpty { Button("Done") { scope.onDone() } }
            }
        }
        .onChange(of: dirty, initial: true) { _, isDirty in scope.markDirty(isDirty) }
        // The step leaving the screen hides a send still on the wire: it becomes UNKNOWN and its late
        // answer is ignored (the canonical in-flight rule).
        .onDisappear { submit.parkForPersonSwitch() }
    }

    private func save() {
        guard !name.trimmed.isEmpty, relativeTermReady(term), year.ok, !submit.saving, !submit.editsLocked else { return }
        let body = relativeCreateBody(name: name, choice: relativeChoice(term), birthYear: year.year, selfId: scope.selfId)
        do { dispatch(try formWriteSnapshot(body, owner: formWriteOwner(repo, scope.familyId, scope.selfId, "members"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the person.")) }
    }

    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        let fid = scope.familyId, repo = self.repo
        let billing = showsBillingEntryPoints(scope.session.usage)
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let created: MemberDto
                do {
                    created = try await repo.api.createMember(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                } catch {
                    // The plan's person limit: one plain sentence, the typed values stay.
                    if let limit = peopleLimitRefusal(error, billing: billing) { throw limit }
                    throw error
                }
                guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                await MainActor.run { if submit.snapshot == snapshot { savedId = created.id } }
                return .SYNCED
            }
            // Advance only once the person and the link are stored; a refusal keeps what was typed.
            guard fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil {
                let added = (try? frozen.decoded(FamilyMemberCreate.self).display_name) ?? name.trimmed
                scope.addRecap(relativeRecapItem(id: savedId, name: added))
                saved.append(added)
                justSaved = true
                name = ""; term = DEFAULT_RELATIVE; birthYear = ""
                MembersRefresh.shared.bump()
            }
        }
    }
}
