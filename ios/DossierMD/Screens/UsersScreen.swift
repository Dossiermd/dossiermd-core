import SwiftUI

// Port of android ui/UsersScreen.kt. Kotlin names verbatim (ios/PORTING.md).
// Form dialogs are `.sheet`s. The rows, their mutations and confirms live in
// UI/FamilyAccessInventory.swift, shared with Sharing & access.

// Patient-friendly labels come from the shared roleLabel in UI/Roles.swift (web twin:
// lib/roles.ts). Only an owner may grant the "owner" role — mirrors web `canGrantOwner`.
private let ROLES = ["owner", "admin", "member", "viewer"]

func grantableRoles(_ session: Session) -> [String] {
    session.role == "owner" ? ROLES : ROLES.filter { $0 != "owner" }
}

/// True once an invite's link is past its expiry window — the invitee never responded
/// in time and it should be resent. Mirrors the web `expires_at < now` check.
func inviteExpired(_ iso: String?) -> Bool {
    guard let iso, let millis = isoMillis(iso) else { return false }
    return millis < Int64(Date().timeIntervalSince1970 * 1000)
}

/**
 * Mirrors the web Users page: the logins that can access THIS family plus the pending
 * invitations, rendered by the canonical `FamilyAccessInventory` (shared with Sharing & access).
 * This screen keeps its chrome, the role explanation and invitation CREATE. A managed person
 * (a FamilyMember with no login yet) can be attached to an invite so the invitee claims that
 * exact person on accept.
 */
struct UsersScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var onOpenPerson: (String) -> Void = { _ in }
    var onOpenHelp: () -> Void = {}
    var onOpenPlan: () -> Void = {}
    let onOpenSecurity: () -> Void

    @StateObject private var inviteSharing = RecentAuthState(purpose: "sharing")
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var inviting = false
    @State private var inviteDraftRevision = 0
    @State private var lastInvitation: InvitationOut?
    // The open invite form's Idempotency-Key + busy + error: minted when the sheet opens, re-sent by
    // a retry (a lost response then replays the first invite, no second email), kept across edits.
    @State private var inviteSubmit = CreateSubmit()

    var body: some View {
        let fid = session.activeFamilyId

        ScreenColumn("Users") {
            FamilyAccessInventory(repo: repo, session: session, onOpenPerson: onOpenPerson,
                                  onOpenHelp: onOpenHelp, onOpenSecurity: onOpenSecurity)

            // Inviting is an admin/owner action.
            if canManage(session) {
                SectionCard("Invite someone") {
                    MutedText("Invite a relative to log in and share this family's records.")
                    Button {
                        inviting = true
                    } label: {
                        Text("Invite").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    if let invite = lastInvitation {
                        InviteLinkResult(invite: invite)
                    }
                }

                SectionCard("Roles") {
                    MutedText(
                        "Owner manages users and all records. Can edit adds and changes records " +
                        "for any family member. View only can read but not change."
                    )
                    Button("Plan & limits", action: onOpenPlan).buttonStyle(.bordered)
                }
            }
        }
        .loadTask(id: "\(fid)|members", into: $members) {
            try await repo.api.members(fid)
        }
        .background {
            InviteDialog(
                isPresented: $inviting,
                // Only managed people with NO login can be claimed via an invite. Exclude
                // linked (shared-in) people — they already have their own account.
                managed: (members.value ?? []).filter { $0.user_id == nil && $0.linked_unit_name == nil },
                roles: grantableRoles(session),
                sharing: inviteSharing,
                repo: repo,
                familyId: fid,
                write: inviteSubmit,
                onRetry: inviteSubmit.canRetry ? { if let snapshot = inviteSubmit.snapshot { sendInvite(snapshot) } } : nil,
                onStartNewAfterReview: { inviteSubmit.startNewAfterReview() },
                onDismiss: { inviting = false },
                onInvite: { email, role, memberId in
                    // The sheet stays open until the invite answers; a failure keeps the fields
                    // and shows why, for a retry under the same key.
                    let create = InvitationCreate(email: email, role: role, member_id: memberId)
                    do { sendInvite(try formWriteSnapshot(create, owner: formWriteOwner(repo, fid, memberId ?? "invitation", "invitations", userId: session.me.id), submit: inviteSubmit)) }
                    catch { inviteSubmit.end(formWriteFailureMessage(error, "Could not prepare the invite.")) }
                }
            )
            // A send in flight can't be swiped away (Android guards its dismiss the same way); it is
            // bounded by runFormWrite, so this never holds the sheet for long.
            .id("\(session.me.id)|\(fid)|invite|\(inviteDraftRevision)")
        }
        .onChange(of: fid) { _, _ in inviteSubmit.clear(); inviting = false; lastInvitation = nil; inviteDraftRevision += 1 }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            inviteSubmit.clear(); inviting = false; lastInvitation = nil; inviteDraftRevision += 1
        }
    }

    private func sendInvite(_ proposed: WriteSnapshot) {
        guard let frozen = inviteSubmit.begin(snapshot: proposed) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen, deadline: SHARING_WRITE_DEADLINE) { snapshot in
                let out = try await inviteSharing.runSharing(repo) { stepUp in
                    try await repo.api.inviteMember(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson, stepUpToken: stepUp)
                }
                guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                await MainActor.run { if inviteSubmit.snapshot == snapshot && session.activeFamilyId == snapshot.owner.familyId { lastInvitation = out } }
                return .SYNCED
            }
            guard inviteSubmit.snapshot == frozen, session.activeFamilyId == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo) else { return }
            inviteSubmit.end(outcome: result.outcome, error: result.error)
            // The inventory's invitation list re-reads on this signal.
            if result.outcome != nil && result.error == nil { inviting = false; inviteDraftRevision += 1; MembershipsRefresh.shared.bump() }
        }
    }
}

private struct InviteDialog: View {
    var isPresented: Binding<Bool>? = nil
    private var unresolved: Bool { write.snapshot != nil }
    @State private var leaving = false
    let managed: [MemberDto]
    let roles: [String]
    @ObservedObject var sharing: RecentAuthState
    let repo: DossierMDRepository
    let familyId: String
    let write: CreateSubmit
    private var busy: Bool { write.saving }
    private var error: String? { write.error }
    private var editsLocked: Bool { write.editsLocked }
    var onRetry: (() -> Void)? = nil
    var onStartNewAfterReview: (() -> Void)? = nil
    private var failureRevision: Int { write.failureRevision }
    let onDismiss: () -> Void
    let onInvite: (_ email: String, _ role: String, _ memberId: String?) -> Void

    @State private var email = ""
    @State private var role = "member"
    @State private var memberId: String?

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        FormActionMessage(error: error, onRetry: onRetry, retryEnabled: !busy, failureRevision: failureRevision,
                            onStartNewAfterReview: write.phase == .PARKED ? onStartNewAfterReview : nil)
                        if !managed.isEmpty {
                            MutedText("Optionally attach to an existing person, so they claim that profile on accept.")
                            ChipRow(
                                options: [("", "New person")] + managed.map { ($0.id, $0.display_name) },
                                selected: memberId ?? ""
                            ) { memberId = $0.isEmpty ? nil : $0 }
                            .disabled(editsLocked)
                        }
                        Field("Email", text: $email, keyboard: .emailAddress).disabled(editsLocked)
                        MutedText("Role")
                        ChipRow(
                            options: roles.map { ($0, roleLabel($0)) },
                            selected: role
                        ) { role = $0 }
                        .disabled(editsLocked)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Invite someone")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { if unresolved { leaving = true } else { onDismiss() } }
                        .disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "Sending…" : "Send invite") {
                        onInvite(email.trimmingCharacters(in: .whitespaces), role, memberId)
                    }
                    .fontWeight(.semibold)
                    .disabled(busy || editsLocked || email.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
        .sharingAuthHost(sharing, repo: repo, familyId: familyId)
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(busy || unresolved)
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Keep editing", role: .cancel) {}
            Button("Leave form", role: .destructive, action: onDismiss)
        } message: { Text("Check your saved history before starting a new entry.") }
        .formPresentation(isPresented)
    }
}
