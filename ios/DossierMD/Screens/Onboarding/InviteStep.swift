import SwiftUI

// TWIN: web/src/components/onboarding/InviteStep.tsx ↔ Android ui/onboarding/InviteStep.kt.
// Roles, body, intro and recap: Onboarding/OnboardingStepsLogic.swift.

fileprivate extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

/// Follow-up step: give a partner or relative their own login (email + role), inline in the wizard,
/// through the same keyed `inviteMember` call as the Users screen, and show the shared invite result
/// (the link and a truthful delivery line). Sending an email is not proof of receipt.
struct InviteStep: View {
    let scope: FollowUpScope

    init(scope: FollowUpScope) {
        self.scope = scope
        _write = ObservedObject(wrappedValue: scope.write ?? FollowUpWrite())
    }

    @State private var email = ""
    @State private var role = "member"
    /// The invitation the server created; its result replaces the form.
    @State private var created: InvitationOut?
    // ONE retained keyed attempt: a lost answer locks the form as sent and Retry resends it (a retry
    // after a lost answer replays the invite instead of mailing it twice).
    // The wizard holds this write (`scope.write`), so an unconfirmed save outlives the step and the sheet.
    @ObservedObject private var write: FollowUpWrite
    /// An invite hands records to someone else: the sharing step-up wraps it, as on the Users screen.
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    private var submit: CreateSubmit {
        get { write.submit }
        nonmutating set { write.submit = newValue }
    }

    private var repo: DossierMDRepository { scope.vm.repo }
    /// Typed input not yet saved (the role alone is a default), or an attempt without an answer yet.
    private var dirty: Bool { created == nil && (!email.trimmed.isEmpty || role != "member" || submit.snapshot != nil) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let created {
                InviteLinkResult(invite: created)
                Button("Done") { scope.onDone() }.buttonStyle(.borderedProminent)
            } else {
                MutedText(inviteStepIntro(emailConfigured: scope.session.me.email_configured))
                FormActionMessage(error: submit.error,
                    onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                    retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                Group {
                    Field("Email", text: $email, placeholder: "name@example.com", keyboard: .emailAddress)
                    Text("Role").font(.subheadline)
                    ChipRow(options: inviteRoleOptions(isOwner: scope.session.role == "owner").map { ($0, roleLabel($0)) },
                            selected: role) { role = $0 }
                    MutedText(INVITE_ROLE_HINT)
                }
                .disabled(submit.editsLocked)
                OnboardSaveButton(enabled: !email.trimmed.isEmpty && !submit.saving && !submit.editsLocked, label: "Create invite") { create() }
            }
        }
        .sharingAuthHost(sharing, repo: repo, familyId: scope.familyId)
        .onChange(of: dirty, initial: true) { _, isDirty in scope.markDirty(isDirty) }
        // The step leaving the screen hides a send still on the wire: it becomes UNKNOWN and its late
        // answer is ignored (the canonical in-flight rule).
        .onDisappear { submit.parkForPersonSwitch() }
    }

    private func create() {
        guard !email.trimmed.isEmpty, !submit.saving, !submit.editsLocked else { return }
        let body = inviteCreateBody(email: email, role: role)
        do { dispatch(try formWriteSnapshot(body, owner: formWriteOwner(repo, scope.familyId, scope.selfId, "invitations"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the invite.")) }
    }

    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        let fid = scope.familyId, repo = self.repo
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, deadline: SHARING_WRITE_DEADLINE) { snapshot in
                let out = try await sharing.runSharing(repo) { stepUp in
                    try await repo.api.inviteMember(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson, stepUpToken: stepUp)
                }
                guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                await MainActor.run { if submit.snapshot == snapshot && submit.attempt == attempt { created = out } }
                return .SYNCED
            }
            // Show the result only once the invitation is stored; a refusal keeps what was typed.
            guard fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil, let out = created {
                scope.addRecap(inviteRecapItem(id: out.id, email: out.email))
                MembershipsRefresh.shared.bump()
                email = ""; role = "member"
            }
        }
    }
}
