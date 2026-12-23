import SwiftUI

// The ONE "Logins and invitations" inventory: the canonical membership and
// invitation rows, their reads (memberships for everyone; invitations ONLY for a manager), their
// mutations (role edit, remove behind its confirmation, pending-role confirm/decline, resend with
// the shared InviteLinkResult, cancel) and result surfaces. MOVED out of Screens/UsersScreen.swift,
// never copied: the Users screen and Sharing & access both render it. Creating an invitation
// stays on Users. Kotlin names verbatim (ios/PORTING.md).
// TWIN: android ui/FamilyAccessInventory.kt ↔ web components/FamilyAccessInventory.tsx.

let LOGINS_READ_HEADING = "Couldn't load the logins for this family."
let LOGINS_READ_ERROR = "We couldn't check who can sign in to this family. Nothing has changed."
let INVITATIONS_READ_HEADING = "Couldn't load invitations."
let INVITATIONS_READ_ERROR = "We couldn't check pending invitations. Nothing has changed."

/// Invitations are a manager's read: guarded at the request AND at the rows.
/// TWIN: Android familyAccessReadsInvitations.
func familyAccessReadsInvitations(_ session: Session) -> Bool { canManage(session) }

/// The inventory's identity: a new login generation, user, family, role or session boundary is a
/// new inventory, so the previous owner's reads, sheets and results never carry over.
func familyAccessOwnerKey(repo: AnyObject, generation: Int?, session: Session, boundary: Int) -> String {
    "\(ObjectIdentifier(repo))|\(generation ?? -1)|\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(boundary)"
}

/// One of the four access distinctions (ACCESS_KINDS) as a labelled introduction.
/// TWIN: Android AccessKindNote.
struct AccessKindNote: View {
    let key: String

    var body: some View {
        if let kind = ACCESS_KINDS.first(where: { $0.key == key }) {
            VStack(alignment: .leading, spacing: 2) {
                Text(kind.label).font(.subheadline).fontWeight(.semibold)
                MutedText(kind.copy)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct FamilyAccessInventory: View {
    let repo: DossierMDRepository
    let session: Session
    let onOpenPerson: (String) -> Void
    let onOpenHelp: () -> Void
    let onOpenSecurity: () -> Void
    @State private var boundary = 0

    var body: some View {
        let generation = repo.tokens.refreshOwner()?.generation
        FamilyAccessContent(repo: repo, session: session, tokenGeneration: generation,
                            onOpenPerson: onOpenPerson, onOpenHelp: onOpenHelp, onOpenSecurity: onOpenSecurity)
            .id(familyAccessOwnerKey(repo: repo, generation: generation, session: session, boundary: boundary))
            .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
                boundary += 1
            }
    }
}

private struct FamilyAccessContent: View {
    let repo: DossierMDRepository
    let session: Session
    let tokenGeneration: Int?
    let onOpenPerson: (String) -> Void
    let onOpenHelp: () -> Void
    let onOpenSecurity: () -> Void

    @StateObject private var resendSharing = RecentAuthState(purpose: "sharing")
    @ObservedObject private var membershipsRefresh = MembershipsRefresh.shared
    @State private var roleBusy = false
    @State private var roleError: String?
    // An admin's raise is sent to an owner to confirm, not applied.
    @State private var roleNote: String?
    @State private var refresh = 0
    @State private var membershipRetry = 0
    @State private var invitationRetry = 0
    @State private var memberships: LoadState<[MembershipOut]> = .loading
    @State private var landedMemberships: [MembershipOut]?
    @State private var invitations: LoadState<[InvitationOut]> = .loading
    @State private var editing: MembershipOut?
    @State private var removing: MembershipOut?
    @State private var cancelling: InvitationOut?
    @State private var resent: InvitationOut?
    @State private var visible = false
    @State private var operations: [Task<Void, Never>] = []

    /// Results publish only into the inventory that started them (twin: Android key(...)).
    private var currentOwner: Bool { visible && repo.tokens.refreshOwner()?.generation == tokenGeneration }

    private var manageableEditing: MembershipOut? {
        guard let editing, let current = (memberships.value ?? landedMemberships)?.first(where: { $0.user_id == editing.user_id }),
              !current.is_self, canManageMembership(session.role, current.role) else { return nil }
        return current
    }

    private func manageable(_ userId: String) -> MembershipOut? {
        guard let current = (memberships.value ?? landedMemberships)?.first(where: { $0.user_id == userId }),
              !current.is_self, canManageMembership(session.role, current.role) else { return nil }
        return current
    }

    /// One bounded mutation on THIS family (captured at the start, never re-read from a live unit).
    private func act(_ fallback: String, onSuccess: @escaping () -> Void = {}, _ block: @escaping @Sendable () async throws -> Void) {
        guard currentOwner else { return }
        roleError = nil
        let task = Task { @MainActor in
            do {
                try await boundedFormWrite { try await block() }
                guard currentOwner, !Task.isCancelled else { return }
                onSuccess()
            } catch is CancellationError {
                return
            } catch {
                guard currentOwner, !Task.isCancelled else { return }
                roleError = formWriteOutcomeUnknown(error) ? UNCONFIRMED_WRITE_MESSAGE : formWriteFailureMessage(error, fallback)
            }
            refresh += 1
        }
        operations.append(task)
    }

    private func resolveRole(_ membership: MembershipOut, confirm: Bool) {
        guard !roleBusy, currentOwner else { return }
        let fid = session.activeFamilyId
        let userId = membership.user_id
        roleBusy = true
        roleError = nil
        let task = Task { @MainActor in
            do {
                try await boundedFormWrite { [repo] in
                    if confirm {
                        _ = try await repo.api.confirmMembershipRole(fid, userId)
                    } else {
                        _ = try await repo.api.declineMembershipRole(fid, userId)
                    }
                }
            } catch is CancellationError {
                return
            } catch {
                if currentOwner { roleError = pendingRoleWriteError(error) }
            }
            guard currentOwner, !Task.isCancelled else { return }
            roleBusy = false
            refresh += 1
        }
        operations.append(task)
    }

    var body: some View {
        let fid = session.activeFamilyId
        let manager = familyAccessReadsInvitations(session)

        SectionCard(DoctorSharingCopy.INVENTORY_HEADING) {
            MutedText(ACCESS_KINDS.first { $0.key == "logins" }?.copy ?? "")
            FamilyKeyChangeOffer(repo: repo, session: session, refresh: "\(refresh)|\(membershipsRefresh.version)",
                                 onOpenSecurity: onOpenSecurity)
            if let roleError { WriteErrorText(message: roleError) }
            if let roleNote { MutedText(roleNote) }
            Text("People with access").font(.subheadline).fontWeight(.semibold)
            switch memberships {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                // A failed read names its group and offers the retry; it never reads as "no users".
                Text(LOGINS_READ_HEADING).font(.subheadline).fontWeight(.semibold)
                PollReadError(message: LOGINS_READ_ERROR, checking: false, retryLabel: "Try again", onRetry: { membershipRetry += 1 })
            case .loaded(let list):
                if list.isEmpty { MutedText("No users yet.") }
                ForEach(list) { m in membershipRow(m) }
            }

            // Inviting + invitation management are admin/owner actions; nothing renders otherwise.
            if manager {
                Text("Pending invitations").font(.subheadline).fontWeight(.semibold).padding(.top, 8)
                if let invite = resent { InviteLinkResult(invite: invite) }
                switch invitations {
                case .loading:
                    ProgressView().controlSize(.small)
                case .failed:
                    Text(INVITATIONS_READ_HEADING).font(.subheadline).fontWeight(.semibold)
                    PollReadError(message: INVITATIONS_READ_ERROR, checking: false, retryLabel: "Try again", onRetry: { invitationRetry += 1 })
                case .loaded(let list):
                    let pending = list.filter { $0.status == "pending" }
                    if pending.isEmpty {
                        MutedText("No pending invitations.")
                    } else {
                        ForEach(pending) { inv in invitationRow(inv) }
                    }
                }
            }
            Button("Learn more about members, logins & invites", action: onOpenHelp)
                .buttonStyle(.plain)
                .foregroundStyle(Color.brandPrimary)
        }
        .loadTask(id: "\(fid)|\(refresh)|\(membershipRetry)|\(membershipsRefresh.version)|memberships", into: $memberships) {
            try await repo.api.memberships(fid)
        }
        // No manager, no request: the read answers locally without reaching the server.
        .loadTask(id: "\(fid)|\(refresh)|\(invitationRetry)|\(membershipsRefresh.version)|\(manager)|invitations", into: $invitations) {
            guard familyAccessReadsInvitations(session) else { return [] }
            return try await repo.api.invitations(fid)
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            operations.forEach { $0.cancel() }; operations = []
            editing = nil; removing = nil; cancelling = nil; resent = nil
        }
        .onChange(of: memberships.value) { _, roster in
            // Only a landed roster can retire an open editor after remote promotion/removal.
            if let roster {
                landedMemberships = roster
                if editing != nil, manageableEditing == nil { editing = nil }
                if let pending = removing, manageable(pending.user_id) == nil { removing = nil }
            }
        }
        .onChange(of: session.role) { _, _ in
            if editing != nil, manageableEditing == nil { editing = nil }
        }
        .sheet(item: $editing) { m in
            EditMembershipDialog(
                membership: manageableEditing ?? m,
                roles: grantableRoles(session),
                onDismiss: { editing = nil },
                onSetRole: { role in
                    guard let current = manageableEditing else { editing = nil; return }
                    roleError = nil
                    roleNote = nil
                    let task = Task { @MainActor in
                        do {
                            let result = try await boundedFormWrite { [repo] in
                                try await repo.api.updateMembership(fid, current.user_id, MembershipUpdate(role: role))
                            }
                            guard currentOwner, !Task.isCancelled else { return }
                            roleNote = roleChangeMessage(result.pending_role)
                        } catch is CancellationError {
                            return
                        } catch {
                            guard currentOwner, !Task.isCancelled else { return }
                            // An owner raising someone whose email isn't verified yet.
                            if let api = error as? ApiError, let message = pendingRoleError(api.status, api.body) { roleError = message }
                            else { roleError = formWriteOutcomeUnknown(error) ? UNCONFIRMED_WRITE_MESSAGE : formWriteFailureMessage(error, "Could not save this change. Try again.") }
                        }
                        refresh += 1
                    }
                    operations.append(task)
                    editing = nil
                },
                onRemove: {
                    guard let current = manageableEditing else { editing = nil; return }
                    // Removing a login asks first (twin: Android ConfirmDialog); Keep access sends nothing.
                    editing = nil
                    removing = current
                }
            )
        }
        .alert(
            removing.map { "Remove \($0.display_name)'s access?" } ?? "Remove access?",
            isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }),
            presenting: removing
        ) { m in
            Button("Remove access", role: .destructive) {
                removing = nil
                guard let target = manageable(m.user_id) else { return }
                // Only the login goes; the person and their records stay (never remove_placeholder).
                act("Could not save this change. Try again.", onSuccess: { roleNote = "\(target.display_name) no longer has access." }) { [repo] in
                    try await repo.api.removeMembership(fid, target.user_id)
                }
            }
            Button("Keep access", role: .cancel) { removing = nil }
        } message: { m in
            Text("\(m.display_name) (\(m.email)) will no longer be able to sign in to this family. Records they added stay. You can invite them again later.")
        }
        .sharingAuthHost(resendSharing, repo: repo, familyId: fid)
        .alert(
            "Cancel invitation?",
            isPresented: Binding(get: { cancelling != nil }, set: { if !$0 { cancelling = nil } }),
            presenting: cancelling
        ) { inv in
            Button("Cancel invitation", role: .destructive) {
                cancelling = nil
                guard manager, canManageInvitation(session.role, inv.role) else { return }
                act("Could not save this change. Try again.", onSuccess: { roleNote = "Invitation cancelled." }) { [repo] in
                    try await repo.api.cancelInvitation(fid, inv.id)
                }
            }
            Button("Keep", role: .cancel) { cancelling = nil }
        } message: { inv in
            Text("The invite to \(inv.email) will no longer be usable.")
        }
    }

    @ViewBuilder
    private func membershipRow(_ m: MembershipOut) -> some View {
        let title = m.display_name + (m.is_self ? " (you)" : "")
        let subtitle = m.email + " · " + roleLabel(m.role)
        // Tapping the row opens that person's profile; "Manage" edits their role.
        // Role changes are admin/owner-only (mirrors the backend guard).
        if m.is_self || !canManageMembership(session.role, m.role) {
            RowItem(
                title: title,
                subtitle: subtitle,
                onClick: m.member_id.map { mid in { onOpenPerson(mid) } }
            )
        } else {
            RowItem(
                title: title,
                subtitle: subtitle,
                onClick: m.member_id.map { mid in { onOpenPerson(mid) } },
                trailing: {
                    Button("Manage") { editing = m }
                        .buttonStyle(.plain)
                        .foregroundStyle(Color.brandPrimary)
                        .accessibilityLabel("Manage \(m.display_name)")
                }
            )
        }
        if let note = pendingRoleNote(m.pending_role) {
            MutedText(note)
            if let emailNote = pendingRoleEmailNote(m.pending_role, m.is_self ? session.me.email_status : m.email_status, isSelf: m.is_self, actorRole: session.role) {
                if canVerifyPendingRoleEmail(m.pending_role, session.me.email_status, isSelf: m.is_self) {
                    Button(emailNote, action: onOpenSecurity)
                        .buttonStyle(.plain).foregroundStyle(Color.brandPrimary)
                } else { MutedText(emailNote) }
            }
            if canResolvePendingRole(session.role, m.pending_role) {
                HStack {
                    Button("Confirm") { resolveRole(m, confirm: true) }
                        .accessibilityLabel("Confirm role for \(m.display_name)")
                        .disabled(!canConfirmPendingRole(session.role, m.pending_role, m.email_status))
                    Button("Decline") { resolveRole(m, confirm: false) }
                        .accessibilityLabel("Decline role for \(m.display_name)")
                }
                .disabled(roleBusy)
            }
        }
    }

    @ViewBuilder
    private func invitationRow(_ inv: InvitationOut) -> some View {
        let expired = inviteExpired(inv.expires_at)
        let status = expired
            ? "link expired " + fmtDate(inv.expires_at)
            : "awaiting acceptance · sent " + fmtDate(inv.created_at)
        RowItem(
            title: inv.email,
            subtitle: roleLabel(inv.role) + " · " + status,
            trailing: {
                if canManageInvitation(session.role, inv.role) {
                    HStack(spacing: 4) {
                        Button("Resend") { resend(inv) }
                            .buttonStyle(.plain)
                            .foregroundStyle(Color.brandPrimary)
                            .accessibilityLabel("Resend invite to \(inv.email)")
                        Button("Cancel") { cancelling = inv }
                            .buttonStyle(.plain)
                            .foregroundStyle(Color.brandPrimary)
                            .accessibilityLabel("Cancel invite to \(inv.email)")
                    }
                }
            }
        )
    }

    /// Resend mints a fresh link, so it is a share; the fresh link is kept for this inventory only.
    private func resend(_ invitation: InvitationOut) {
        guard currentOwner, familyAccessReadsInvitations(session), canManageInvitation(session.role, invitation.role) else { return }
        let fid = session.activeFamilyId
        roleError = nil
        let task = Task { @MainActor in
            do {
                let fresh = try await resendSharing.runSharing(repo) { [repo] stepUp in
                    try await repo.api.resendInvitation(fid, invitation.id, stepUpToken: stepUp)
                }
                guard currentOwner, !Task.isCancelled else { return }
                resent = fresh
            } catch is CancellationError { return
            } catch {
                guard currentOwner, !Task.isCancelled else { return }
                roleError = friendlyWriteError(error, "Could not resend the invite. Try again.")
            }
            refresh += 1
        }
        operations.append(task)
    }
}

private struct EditMembershipDialog: View {
    let membership: MembershipOut
    let roles: [String]
    let onDismiss: () -> Void
    let onSetRole: (String) -> Void
    let onRemove: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(membership.email)
                        if let note = pendingRoleNote(membership.pending_role) {
                            MutedText(note)
                        } else {
                            MutedText("Role")
                            ChipRow(
                                options: roles.map { ($0, roleLabel($0)) },
                                selected: membership.role
                            ) { onSetRole($0) }
                        }
                        if !membership.is_self {
                            Button("Remove from family", role: .destructive, action: onRemove)
                                .buttonStyle(.plain)
                                .foregroundStyle(Color.brandDestructive)
                                .padding(.top, 8)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(membership.display_name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done", action: onDismiss)
                        .fontWeight(.semibold)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
