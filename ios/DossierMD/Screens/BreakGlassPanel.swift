import SwiftUI

// Port of android ui/BreakGlassPanel.kt. Kotlin names verbatim (ios/PORTING.md).
// The grant editor is a form dialog → `.sheet`; the grant-removal confirm is `.alert`.

/**
 * Break-glass emergency access, per accepted connection — the iOS twin of the web
 * `components/BreakGlassPanel.tsx` / Android ui/BreakGlassPanel.kt. Two sides, mounted
 * inside the accepted-connection card:
 * - Owner: grant a connected family the standing right to request an emergency copy of a
 *   person's chosen report sections, after a veto window, optionally including private
 *   (Tier-2) items — the explicit opt-in that is never silent.
 * - Grantee: see what you've been pre-authorised for, request it, and (after the window,
 *   if not vetoed) open the released report link.
 * Mounted only when `session.flag("break_glass")` is on.
 */
struct BreakGlassPanel: View {
    let repo: DossierMDRepository
    let session: Session
    let connection: ConnectionOut

    var body: some View {
        if connection.status == "accepted" {
            Divider().overlay(Color.brandBorder)
            HStack(spacing: 6) {
                Image(systemName: "shield")
                    .font(.system(size: 14))
                    .foregroundStyle(toneColor(.OCHRE))
                    .accessibilityHidden(true)
                SectionLabel("Emergency access")
            }
            OwnerGrants(repo: repo, session: session, connection: connection)
            // Its own view per family: one person can open the same connection from either side, and a
            // released link held for one family must never show in the other. TWIN: web, Android.
            GranteeRequests(repo: repo, session: session, connection: connection)
                .id("\(session.activeFamilyId)|\(connection.id)")
        }
    }
}

/** Owner side (admin/owner only): list this connection's standing grants, add + remove them. */
private struct OwnerGrants: View {
    let repo: DossierMDRepository
    let session: Session
    let connection: ConnectionOut

    @State private var refresh = 0
    @State private var showGrant = false
    @State private var confirmDelete: BreakGlassGrantOut?
    // KEPT across a failed refresh ([PolledRead]), as in GranteeRequests. `value ?? []` over a
    // LoadState rendered a failed read as "nothing granted" under a live Grant button.
    @State private var grants = PolledRead<[BreakGlassGrantOut]>()
    // A failed Remove's line: the grant still stands.
    @State private var removeError: String?
    // A save that stored the grant but could not prepare its copy (`EMERGENCY_COPY_NOT_PREPARED`).
    @State private var grantNotice: String?
    // The grant opened for Review, and the contact family's vault key as the server
    // names it (read once per connection; its safety code shows on each row).
    @State private var reviewing: BreakGlassGrantOut?
    @State private var contactKey: EmergencyContactKeyOut?

    // Admins list this connection's grants, add and remove them. Anyone else sees only the grants
    // about their own person (the server filters) and may remove them.
    var body: some View {
        Group {
            let manage = canManage(session)
            let fid = session.activeFamilyId
            let mine = (grants.value ?? []).filter { $0.connection_id == connection.id }
            let readError: Bool = {
                switch breakGlassSection(hasRows: !mine.isEmpty, failed: grants.failure != nil) {
                case .readError, .rows(readError: true): return true
                case .hidden, .rows(readError: false): return false
                }
            }()

            VStack(alignment: .leading, spacing: 6) {
                if manage || !mine.isEmpty || readError || removeError != nil {
                HStack {
                    Text(manage ? "What \(connection.other_family_name) may request in an emergency" : BREAK_GLASS_ABOUT_YOU)
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    // Not until a read has answered: over a list nobody has seen, Grant invites a
                    // second grant for someone who already has one.
                    if manage, grants.value != nil {
                        Button {
                            grantNotice = nil
                            showGrant = true
                        } label: {
                            HStack(spacing: 6) {
                                Image(systemName: "shield")
                                    .font(.system(size: 14))
                                    .accessibilityHidden(true)
                                Text("Grant")
                            }
                        }
                        .buttonStyle(.bordered)
                    }
                }
                }

                // This family's own safety code, from the vault key this device holds.
                if manage, OutwardShares.sealsOnDevice(fid), let own = OutwardShares.ownSafetyCode(fid) {
                    SafetyCodeLine(code: own, hint: OutwardSharingCopy.SAFETY_CODE_OWN_HINT)
                }

                // Instead of the rows when none loaded, above them when some did. Twin of web
                // BreakGlassPanel.tsx (same copy) and Android `OwnerGrants`.
                if readError {
                    PollReadError(
                        message:
                            "Couldn't check the emergency access you've granted. Anything already granted still stands — try again to see it.",
                        checking: grants.loading,
                        onRetry: { retryRead { refresh += 1 } }
                    )
                }

                ForEach(mine) { g in
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(g.member_name ?? "Someone")
                                    .font(.subheadline)
                                    .fontWeight(.medium)
                                if g.include_private { PrivateChip() }
                            }
                            MutedText(
                                (g.sections.isEmpty ? "all sections" : "\(g.sections.count) sections") +
                                ", after \(g.delay_hours)h"
                            )
                            // A device-held family's emergency copy is made on a device (ADR-0061).
                            if OutwardShares.sealsOnDevice(fid) {
                                if OutwardShares.needsReview(g, familyId: fid, contact: contactKey,
                                                             knownContactFamilyId: connection.other_family_id,
                                                             userId: session.me.id) {
                                    Text(OutwardSharingCopy.emergencyReviewRequired(g.member_name ?? "this person"))
                                        .font(.footnote)
                                        .foregroundStyle(toneColor(.OCHRE))
                                } else {
                                    MutedText(ownerEmergencyLine(g))
                                }
                                if let code = contactCode {
                                    MutedText("\(OutwardSharingCopy.SAFETY_CODE_LABEL): \(code)")
                                        .accessibilityLabel("\(connection.other_family_name)'s \(OutwardSharingCopy.SAFETY_CODE_LABEL): \(code)")
                                }
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        // Only the grant's creator may set its keys (`can_set_keys`):
                        // anyone else reads the review line without the button.
                        if manage, g.can_set_keys, OutwardShares.sealsOnDevice(fid),
                           OutwardShares.needsReview(g, familyId: fid, contact: contactKey,
                                                     knownContactFamilyId: connection.other_family_id,
                                                     userId: session.me.id) {
                            Button(OutwardSharingCopy.EMERGENCY_REVIEW_ACTION) { reviewing = g }
                                .buttonStyle(.bordered)
                                .accessibilityLabel("Review emergency access for \(g.member_name ?? "this person")")
                        }
                        if canEdit(session) { Button {
                            confirmDelete = g
                        } label: {
                            Image(systemName: "trash")
                                .font(.system(size: 15))
                                .foregroundStyle(Color.brandMutedFg)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Remove emergency grant for \(g.member_name ?? "this person")") }
                    }
                    .padding(.vertical, 2)
                }
                if let removeError { WriteErrorText(message: removeError) }
                if let grantNotice { WriteErrorText(message: grantNotice) }
            }
            .settledPoll(id: fid, refresh: refresh, into: $grants, next: { _ in nil }) { [repo] in
                try await repo.api.breakGlassGrants(fid)
            }
            // Re-read on EVERY dismissal — Cancel and a swipe-down included, not only a confirmed
            // Grant: `create_grant` is an upsert, and one that timed out may still have committed.
            .sheet(isPresented: $showGrant, onDismiss: { refresh += 1 }) {
                GrantDialog(
                    repo: repo,
                    session: session,
                    connection: connection,
                    existing: mine,
                    editing: nil,
                    onDismiss: { showGrant = false },
                    onGranted: { notice in grantNotice = notice; showGrant = false }
                )
            }
            // Review: the edit form for a grant whose keys wait for a person's
            // approval; saving there is the new approval.
            .sheet(item: $reviewing, onDismiss: { refresh += 1 }) { g in
                GrantDialog(
                    repo: repo,
                    session: session,
                    connection: connection,
                    existing: mine,
                    editing: g,
                    onDismiss: { reviewing = nil },
                    onGranted: { notice in grantNotice = notice; reviewing = nil }
                )
            }
            // The contact family's key, read for its safety code (a device-held family only).
            .task(id: "\(fid)|\(connection.id)|\(refresh)") {
                guard manage, OutwardShares.sealsOnDevice(fid) else { return }
                if let key = try? await repo.api.emergencyContactKey(fid, connection.id) { contactKey = key }
            }
            .alert(
                "Remove this emergency grant?",
                isPresented: Binding(get: { confirmDelete != nil }, set: { if !$0 { confirmDelete = nil } }),
                presenting: confirmDelete
            ) { g in
                Button("Remove", role: .destructive) {
                    remove(g)
                    confirmDelete = nil
                }
                Button("Cancel", role: .cancel) { confirmDelete = nil }
            } message: { _ in
                Text(
                    "The family will no longer be able to request emergency access to this person. " +
                    "Any pending request is cancelled."
                )
            }
        }
    }

    /// The contact family's safety code, only for a key answer naming the connection's other family.
    private var contactCode: String? {
        contactKey.flatMap {
            OutwardShares.contactSafetyCode($0, familyId: session.activeFamilyId, knownContactFamilyId: connection.other_family_id)
        }
    }

    /// None yet, stale, or "As of …" for the grant's current emergency copy.
    private func ownerEmergencyLine(_ g: BreakGlassGrantOut) -> String {
        let asOf = g.snapshot_as_of.flatMap(isoMillis).map { Date(timeIntervalSince1970: TimeInterval($0) / 1000) }
        return OutwardSharingCopy.ownerEmergencyLine(
            asOf: asOf, now: Date(),
            formatDate: { fmtDay(Int64($0.timeIntervalSince1970 * 1000)) },
            formatDateTime: { fmtInstant(Int64($0.timeIntervalSince1970 * 1000)) }
        )
    }

    /// Withdraw one grant. A failure is said beside the rows — this was `try?`, and offline the
    /// delete failed, the re-read failed, and the owner believed emergency access was revoked while
    /// it still stood. The list is re-read either way; a Remove that got no answer may have landed,
    /// so that one says it is unconfirmed ([formWriteFailureMessage]) rather than "it still stands".
    @MainActor
    private func remove(_ g: BreakGlassGrantOut) {
        let fid = session.activeFamilyId
        let grantId = g.id
        removeError = nil
        Task { [repo] in
            do {
                try await boundedFormWrite { try await repo.api.deleteBreakGlassGrant(fid, grantId) }
            } catch {
                removeError = breakGlassOff(error) ? BREAK_GLASS_OFF_MESSAGE
                    : formWriteFailureMessage(error, "Couldn't remove this grant — it still stands.")
            }
            refresh += 1
        }
    }
}

/** Grant dialog: whose profile, which sections (none = all), veto window, link validity,
 *  and the explicit "include private" opt-in (off by default). */
private struct GrantDialog: View {
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    let repo: DossierMDRepository
    let session: Session
    let connection: ConnectionOut
    /// This connection's grants as last read: a person who already has one is edited, not
    /// created again (a device-held family's edit carries its new keys).
    let existing: [BreakGlassGrantOut]
    /// The grant opened for Review, or nil for the Grant form.
    let editing: BreakGlassGrantOut?
    let onDismiss: () -> Void
    /// Closes the sheet; the notice is `EMERGENCY_COPY_NOT_PREPARED` when the grant was saved but
    /// its copy was not prepared, else nil.
    let onGranted: (String?) -> Void

    // A grant this dialog created whose keys did not follow: a retry edits it (with keys).
    @State private var saved: BreakGlassGrantOut?
    @State private var prefilled = false
    // The key shown is the key used: the contact key this form read ONCE for its
    // safety code. The save is bound to its SHA-256 and never refetches a different key; only a
    // failed read is retried, and only by the person.
    @State private var shownKey: EmergencyContactKeyOut?
    @State private var keyReadFailed = false
    @State private var keyRead = 0

    @State private var confirmEnd = false
    // Saving over a grant whose released link goes beyond the new terms ends that link, so
    // the decision needs the grants as they are NOW: read on open, Save off until it lands. The
    // panel's list is not polled and may predate a release. Twin of Android GrantDialog.
    @State private var grantsState: LoadState<[BreakGlassGrantOut]> = .loading
    @State private var grantsRefresh = 0
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var membersRefresh = 0
    @State private var memberId = ""
    @State private var sections: [String] = []
    @State private var delayHours = "24"
    @State private var expiresDays = "7"
    @State private var includePrivate = false
    @State private var busy = false
    @State private var grantError: String?

    var body: some View {
        let fid = session.activeFamilyId
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(editing == nil ? "Grant emergency access" : "Review emergency access").font(.headline)
                    Spacer(minLength: 0)
                    Button("Cancel", action: onDismiss)
                }
                if let grantError {
                    Text(grantError)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                // Same copy as the panel's read error (web/Android twins).
                if grantsState.error != nil {
                    PollReadError(
                        message:
                            "Couldn't check the emergency access you've granted. Anything already granted still stands — try again to see it.",
                        checking: false,
                        onRetry: { retryRead { grantsRefresh += 1 } }
                    )
                }
                MutedText(
                    "Let \(connection.other_family_name) request an emergency copy of a person's " +
                    "profile. You get a veto window before anything is released, and every " +
                    "request is recorded in your activity log."
                )
                // The contact's safety code: checked out of band before saving.
                if OutwardShares.sealsOnDevice(fid), let code = shownCode {
                    SafetyCodeLine(code: code, hint: OutwardSharingCopy.safetyCodeContactHint(connection.other_family_name))
                } else if OutwardShares.sealsOnDevice(fid), keyReadFailed {
                    PollReadError(
                        message: "Couldn't load \(connection.other_family_name)'s safety code.",
                        checking: false,
                        onRetry: { retryRead { keyReadFailed = false; keyRead += 1 } }
                    )
                }
                MutedText("Whose profile")
                // A failed read is not "nobody to grant access to".
                if let editing {
                    Text(editing.member_name ?? "Someone").font(.subheadline)
                } else if membersState.error != nil {
                    PollReadError(
                        message: "Couldn't load who you can grant access to.",
                        // A retry swaps this line for the (loading) picker at once.
                        checking: false,
                        onRetry: { retryRead { membersRefresh += 1 } }
                    )
                } else if let members = membersState.value {
                    ChipRow(
                        options: members.map { ($0.id, $0.display_name + ($0.is_self ? " (you)" : "")) },
                        selected: memberId
                    ) { memberId = $0 }
                }
                MutedText("Sections")
                SectionChips(selected: $sections, available: availableReportSections(session.operatorFlag))
                MutedText("None selected = all sections.")
                Field("Veto window (hours)", text: Binding(
                    get: { delayHours },
                    set: { delayHours = $0.filter(\.isNumber) }
                ), keyboard: .numberPad)
                Field("Link valid (days)", text: Binding(
                    get: { expiresDays },
                    set: { expiresDays = $0.filter(\.isNumber) }
                ), keyboard: .numberPad)
                // Only the person a grant covers can include their own private records.
                if let subject = membersState.value?.first(where: { $0.id == memberId }), privateNeedsSubject(subject) {
                    MutedText(includePrivateSubjectOnly(subject.display_name))
                } else {
                    ToggleRow(label: "Include private items", checked: includePrivate) { includePrivate = $0 }
                    MutedText(
                        "Off by default. When on, records and documents you marked private (Tier-2) " +
                        "are included in the emergency report. Genetic data is never included."
                    )
                }
                Button {
                    // Ask first when this save ends a released link. Twin of web/Android GrantDialog.
                    let grant = nextGrant()
                    switch grantEndsReleasedLink(
                        grantsState.value,
                        connectionId: connection.id,
                        memberId: memberId,
                        next: BreakGlassTerms(sections: grant.sections, includePrivate: grant.include_private)
                    ) {
                    case .some(true): confirmEnd = true
                    case .some(false): submit(grant)
                    case .none: break
                    }
                } label: {
                    Text(editing == nil ? "Grant access" : "Save").frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                // A save that makes keys waits for the safety code it is bound to.
                .disabled(memberId.isEmpty || busy || grantsState.value == nil || (makesKeys && shownSha256 == nil))
                .accessibilityLabel(editing == nil ? "Grant emergency access" : "Save emergency access settings")
            }
            .padding(16)
        }
        .sharingAuthHost(sharing, repo: repo, familyId: session.activeFamilyId)
        .alert(BREAK_GLASS_END_LINK_TITLE, isPresented: $confirmEnd) {
            Button(BREAK_GLASS_END_LINK_CONFIRM, role: .destructive) { submit(nextGrant()) }
            Button(BREAK_GLASS_END_LINK_CANCEL, role: .cancel) {}
        } message: {
            Text(breakGlassEndLinkBody(connection.other_family_name))
        }
        .presentationDetents([.medium, .large])
        .loadTask(id: "\(fid)|\(membersRefresh)", into: $membersState) {
            try await repo.api.members(fid)
        }
        .loadTask(id: "\(fid)|\(grantsRefresh)", into: $grantsState) {
            try await repo.api.breakGlassGrants(fid)
        }
        .onChange(of: membersState.value?.count ?? 0) { _, _ in
            if memberId.isEmpty, let members = membersState.value {
                memberId = members.first { $0.is_self }?.id ?? members.first?.id ?? ""
            }
        }
        .task(id: keyRead) {
            guard OutwardShares.sealsOnDevice(fid), shownKey == nil else { return }
            do {
                shownKey = try await repo.api.emergencyContactKey(fid, connection.id)
            } catch is CancellationError {
            } catch {
                keyReadFailed = true
            }
        }
        .onAppear {
            // Review opens on the grant's current settings.
            guard let editing, !prefilled else { return }
            prefilled = true
            memberId = editing.member_id
            sections = editing.sections
            delayHours = String(editing.delay_hours)
            expiresDays = String(editing.link_expires_days)
            includePrivate = editing.include_private
        }
    }

    /// The safety code this form shows, only for a key answer naming the connection's other family.
    private var shownCode: String? {
        shownKey.flatMap {
            OutwardShares.contactSafetyCode($0, familyId: session.activeFamilyId, knownContactFamilyId: connection.other_family_id)
        }
    }

    /// SHA-256 of the contact key whose safety code is on screen (nil while none is shown).
    private var shownSha256: String? {
        guard shownCode != nil, let key = shownKey, let pub = try? TnoCrypto.b64uDecode(key.pub_vault) else { return nil }
        return OutwardSeal.contactKeySha256(pub)
    }

    /// The grant this save edits: the one under Review, the one this dialog created, or the
    /// person's existing grant on this connection.
    private func target(_ memberId: String) -> BreakGlassGrantOut? {
        editing ?? saved ?? existing.first {
            $0.member_id.lowercased() == memberId.lowercased() && $0.connection_id == connection.id
        }
    }

    /// Whether this save makes emergency keys: a device-held family, unless it edits a grant whose
    /// keys only its creator may set (`can_set_keys`).
    private var makesKeys: Bool {
        OutwardShares.sealsOnDevice(session.activeFamilyId) && (target(memberId)?.can_set_keys ?? true)
    }

    /// A device-held family's save (ADR-0061): keys are made only for the
    /// settings the person submitted here. A person who already has a grant on this connection is
    /// edited (settings and keys in one update); a new grant is created with none, then its keys
    /// follow once the server's answer is checked against what was submitted. A mismatch makes no
    /// keys and says `EMERGENCY_SETTINGS_MISMATCH`. The copy is then prepared; its failure leaves
    /// the next foreground pass to retry. Returns `EMERGENCY_COPY_NOT_PREPARED` when the grant was
    /// saved but its copy was not, else nil. TWIN: Android `GrantDialog` / web `prepareEmergencyCopy`.
    @MainActor
    private func saveSealed(_ grant: BreakGlassGrantCreate) async throws -> String? {
        let fid = session.activeFamilyId
        let owner = OutwardShares.GrantOwner(userId: session.me.id, email: session.me.email)
        let known = connection.other_family_id
        let current = target(grant.member_id)
        let shown = shownSha256
        let keyed: BreakGlassGrantOut
        if let current, !current.can_set_keys {
            // Not this login's grant to key: the settings alone (the server keeps one grant per
            // person and connection, and refuses a change that would need new keys).
            _ = try await sharing.runSharing(repo) { stepUp in
                try await repo.api.createBreakGlassGrant(fid, grant, stepUpToken: stepUp)
            }
            return nil
        } else if let current {
            keyed = try await sharing.runSharing(repo) { stepUp in
                try await OutwardShares.editEmergencyGrant(
                    repo.api, familyId: fid, grant: current, sections: grant.sections, delayHours: grant.delay_hours,
                    includePrivate: grant.include_private, linkExpiresDays: grant.link_expires_days, owner: owner,
                    knownContactFamilyId: known, shownContactKeySha256: shown, stepUpToken: stepUp)
            }
        } else {
            let created = try await sharing.runSharing(repo) { stepUp in
                try await repo.api.createBreakGlassGrant(fid, grant, stepUpToken: stepUp)
            }
            saved = created
            // An upsert that answered with a grant this login may not key (`can_set_keys`) makes none.
            guard created.can_set_keys else { return nil }
            let submitted = OutwardSeal.GrantSettings(grantId: created.id, connectionId: grant.connection_id,
                                                      memberId: grant.member_id, delayHours: grant.delay_hours,
                                                      includePrivate: grant.include_private)
            // The grant is saved: a key or copy failure is said (`EMERGENCY_COPY_NOT_PREPARED`),
            // never shown as success. A mismatch and a cancellation keep their own handling.
            return try await emergencyCopyNotice {
                let keyed = try await OutwardShares.rekeyEmergencyGrant(repo.api, familyId: fid, grant: created, owner: owner,
                                                                        knownContactFamilyId: known, submitted: submitted,
                                                                        shownContactKeySha256: shown)
                saved = keyed
                try await OutwardShares.refreshEmergencySnapshot(repo.api, familyId: fid, grantId: keyed.id, userId: owner.userId)
            }
        }
        saved = keyed
        return try await emergencyCopyNotice {
            try await OutwardShares.refreshEmergencySnapshot(repo.api, familyId: fid, grantId: keyed.id, userId: owner.userId)
        }
    }

    /// What Grant access would save, from the dialog's current fields.
    private func nextGrant() -> BreakGlassGrantCreate {
        let picked = membersState.value?.first(where: { $0.id == memberId })
        return BreakGlassGrantCreate(
            member_id: memberId,
            connection_id: connection.id,
            sections: sections.filter { availableReportSections(session.operatorFlag).contains($0) },
            delay_hours: max(Int(delayHours) ?? 0, 0),
            include_private: includePrivate && !(picked.map(privateNeedsSubject) ?? false),
            link_expires_days: max(Int(expiresDays) ?? 7, 1)
        )
    }

    @MainActor
    private func submit(_ grant: BreakGlassGrantCreate) {
        let fid = session.activeFamilyId
        busy = true
        grantError = nil
        let picked = membersState.value?.first(where: { $0.id == memberId })
        Task { [repo] in
            do {
                var notice: String? = nil
                if OutwardShares.sealsOnDevice(fid) {
                    notice = try await saveSealed(grant)
                } else {
                    // Bounded: the Grant button stays disabled while this is in flight.
                    // The server keeps one grant per person and connection, so a retry
                    // after a lost answer updates it rather than adding a second.
                    _ = try await sharing.runSharing(repo) { stepUp in
                        try await repo.api.createBreakGlassGrant(fid, grant, stepUpToken: stepUp)
                    }
                }
                busy = false
                onGranted(notice)
            } catch is CancellationError {
                busy = false
            } catch {
                // Closes only on success. This was `try?` followed by `onGranted()`,
                // so a failed grant closed the sheet exactly like a successful one and
                // the owner believed access was granted. Twin: Android `GrantDialog`.
                busy = false
                if let refusal = error as? LocalWriteRefusal {
                    grantError = refusal.message
                } else if error is OutwardShares.EmergencyReviewRequired {
                    grantError = OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH
                } else if let api = error as? ApiError, api.structuredDetail?["code"] as? String == "include_private_subject_only" {
                    grantError = includePrivateSubjectOnly(picked?.display_name ?? "this person")
                } else {
                    grantError = grantFailureMessage(error)
                }
            }
        }
    }
}

/// The emergency copy of a grant already saved (`prepare`: its keys and/or snapshot): nil when it
/// was prepared, else `EMERGENCY_COPY_NOT_PREPARED`, never a plain success. Cancellation and a
/// settings mismatch propagate. TWIN: Android `emergencyCopyNotice`, web "not_prepared".
@MainActor
func emergencyCopyNotice(_ prepare: () async throws -> Void) async throws -> String? {
    do {
        try await prepare()
        return nil
    } catch is CancellationError {
        throw CancellationError()
    } catch let refusal as LocalWriteRefusal where refusal.message == OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH {
        throw refusal
    } catch {
        return OutwardSharingCopy.EMERGENCY_COPY_NOT_PREPARED
    }
}

/// Memory-only store behind `keepReleases`: one per grantee section, for the screen's life.
final class KeptReleases {
    var byId: [String: BreakGlassRequestOut] = [:]
}

/// The grantee's requests with each released one's link or sealed block as first seen: the server
/// sends them only in the answer that released them, so they are kept in `kept` (memory only, by
/// request id) and filled back in on later reads. The kept copy wins: after "Get a new link" the
/// list on screen may still carry the link that was replaced. A request no longer listed as released drops its
/// kept copy. TWIN: Android `keepReleases`, web `keptUrls`/`reconcileUrls`.
func keepReleases(_ kept: KeptReleases, _ reqs: [BreakGlassRequestOut]) -> [BreakGlassRequestOut] {
    let released = Set(reqs.filter { $0.status == "released" }.map(\.id))
    kept.byId = kept.byId.filter { released.contains($0.key) }
    return reqs.map { r in
        guard r.status == "released" else { return r }
        let prev = kept.byId[r.id]
        var merged = r
        if let url = prev?.url, !url.isEmpty { merged.url = url }
        if let emergency = prev?.emergency { merged.emergency = emergency }
        if merged.url != nil || merged.emergency != nil { kept.byId[r.id] = merged }
        return merged
    }
}

/// What the grantee's row for one person says or offers. TWIN: Android `BreakGlassRow`, web `GranteeRequests`.
enum BreakGlassRow: Equatable { case unknown, open, noCopy, linkLost, pending, readyForAdmin, request, askAdmin }

/// The row for a person whose live (pending or released) request is `req`. `requestsKnown` is false
/// until the requests have been read once: a Request there could start a new veto window over a
/// report that is already released. A released request without a link this screen can open is
/// `.linkLost`; only an owner or admin may request, or replace a link. A viewer's read never
/// releases, so a window that has passed waits for an admin. TWIN: Android `breakGlassRow`.
func breakGlassRow(_ req: BreakGlassRequestOut?, requestsKnown: Bool, canManage: Bool, now: Date = Date()) -> BreakGlassRow {
    guard requestsKnown else { return .unknown }
    if let req, req.status == "released" {
        if let release = req.emergency { return release.snapshot == nil ? .noCopy : .open }
        // A server-supplied link opens only as https (the same guard as OAuth links).
        if let releasedUrl = req.url, safeAuthorizeUrl(releasedUrl) != nil { return .open }
        return .linkLost
    }
    if let req, req.status == "pending" {
        if !canManage, let deadline = isoMillis(req.veto_deadline),
           Date(timeIntervalSince1970: TimeInterval(deadline) / 1000) <= now { return .readyForAdmin }
        return .pending
    }
    return canManage ? .request : .askAdmin
}

/// The newest link this screen still holds for a person whose latest request has nothing to open
/// here (waiting, no copy, or a link issued elsewhere): it may be the only way in. TWIN: Android `earlierRelease`, web `earlier`.
func earlierRelease(_ reqs: [BreakGlassRequestOut], memberId: String) -> BreakGlassRequestOut? {
    reqs.first {
        $0.member_id == memberId && $0.status == "released"
            && breakGlassRow($0, requestsKnown: true, canManage: true) == .open
    }
}

// TWIN: Android ui/BreakGlassPanel.kt (same names, copy), web BreakGlassPanel.tsx.
let BREAK_GLASS_READY_FOR_ADMIN = "Ready — an owner or admin can open it."
let BREAK_GLASS_ASK_ADMIN = "An owner or admin can request this."
/// The one 404 for a caller who may no longer act on this connection: it says nothing about the link.
let BREAK_GLASS_NO_ACCESS =
    "This connection has ended or your role has changed. Ask an owner or admin of your family."
let BREAK_GLASS_NEW_LINK = "Get a new link"
let BREAK_GLASS_REQUEST_AGAIN = "Request again"
let BREAK_GLASS_REQUEST_FAILED = "Couldn't send the request — try again."
let BREAK_GLASS_NEW_LINK_FAILED = "Could not get a new link."
let BREAK_GLASS_NEW_LINK_UNCONFIRMED = "We couldn't confirm the new link. Press Get a new link again."
let BREAK_GLASS_REPLACE_TITLE = "Get a new link?"
let BREAK_GLASS_REPLACE_BODY =
    "The current link stops working for everyone who has it. The new one opens the same report and expires at the same time."
let BREAK_GLASS_REPLACE_CANCEL = "Keep this link"
let BREAK_GLASS_NOT_REPLACED =
    "A new link isn't available. The current one may still open. If it doesn't, request access again."
func breakGlassEarlierLink(_ releasedOn: String?) -> String {
    releasedOn.map { "Earlier link, released \($0)." } ?? "Earlier link."
}
func breakGlassLinkIssued(_ releasedAt: String?) -> String {
    "Released\(releasedAt.map { " \(fmtDateTime($0))" } ?? "") — the one-time link was already issued."
}

/// What a failed "Get a new link" says. Only a lost answer or a server failure is "unconfirmed":
/// the old link may already have stopped working, and asking again replaces it once more.
/// TWIN: Android `breakGlassNewLinkFailure`.
func breakGlassNewLinkFailure(_ error: Error) -> String {
    breakGlassFailure(error, failed: BREAK_GLASS_NEW_LINK_FAILED, unconfirmed: BREAK_GLASS_NEW_LINK_UNCONFIRMED)
}

/// What a failed emergency request says: the server's own reason when it refused, because a retry
/// cannot get past a refusal. TWIN: Android `breakGlassRequestFailure`.
func breakGlassRequestFailure(_ error: Error) -> String {
    breakGlassFailure(error, failed: BREAK_GLASS_REQUEST_FAILED, unconfirmed: BREAK_GLASS_REQUEST_FAILED)
}

private func breakGlassFailure(_ error: Error, failed: String, unconfirmed: String) -> String {
    if breakGlassOff(error) { return BREAK_GLASS_OFF_MESSAGE }
    if let api = error as? ApiError, api.status == 404, api.detail == "connection not found" { return BREAK_GLASS_NO_ACCESS }
    if let refused = reportRefusal(error) { return refused.message }
    if let wait = authErrorMessage(error) { return wait }
    if passwordWriteOutcomeUnknown(error) { return unconfirmed }
    return friendlyWriteError(error, failed)
}

/** A safety code and what to do with it: the digits in a monospaced, selectable line. */
private struct SafetyCodeLine: View {
    let code: String
    let hint: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("\(OutwardSharingCopy.SAFETY_CODE_LABEL): \(code)")
                .font(.system(.subheadline, design: .monospaced))
                .textSelection(.enabled)
                .accessibilityLabel("\(OutwardSharingCopy.SAFETY_CODE_LABEL): \(code)")
            MutedText(hint)
        }
        .accessibilityElement(children: .combine)
    }
}

/** Multi-select report-section chips (reuses the shared [REPORT_SECTIONS] twin). */
private struct SectionChips: View {
    @Binding var selected: [String]
    // Only sections this unit's flags allow are offered.
    let available: [String]

    var body: some View {
        MultiChipRow(
            options: REPORT_SECTIONS.filter { available.contains($0.0) },
            selected: Set(selected)
        ) { key in
            if let i = selected.firstIndex(of: key) {
                selected.remove(at: i)
            } else {
                selected.append(key)
            }
        }
    }
}

/** The small red "incl. private" badge on a grant that carries Tier-2 items. */
private struct PrivateChip: View {
    var body: some View {
        Text("incl. private")
            .font(.caption2)
            .fontWeight(.semibold)
            .foregroundStyle(Color.brandDestructive)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(RoundedRectangle(cornerRadius: 6).fill(Color.brandDestructive.opacity(0.12)))
    }
}

/** Grantee side (any member): what the other family granted you + request/open-report. */
private struct GranteeRequests: View {
    let repo: DossierMDRepository
    let session: Session
    let connection: ConnectionOut

    @State private var refresh = 0
    // Both KEPT across a failed refresh ([PolledRead]). `value ?? []` over a LoadState turned one
    // failed poll into "nothing granted, nothing requested": the section — the countdown, the
    // released link, the Request button — vanished, and the poll keyed on that emptied list stopped.
    @State private var available = PolledRead<[BreakGlassGrantOut]>()
    @State private var outgoing = PolledRead<[BreakGlassRequestOut]>()
    // One request or new link at a time on this connection: the member whose request is being
    // sent, or the request whose link is being replaced. A failure's line is per request, or per member while there is none.
    @State private var requesting: String?
    @State private var replacing: String?
    // A held link the person asked to replace, waiting for their confirmation: it may still work
    // for someone else. And the held links the server would not replace: only these offer a new request.
    @State private var confirmReplace: BreakGlassRequestOut?
    @State private var notReplaced: Set<String> = []
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    @State private var requestErrors: [String: String] = [:]
    // A sealed release this device could not open (no vault seed, or shares that don't open).
    @State private var openErrors: [String: String] = [:]
    // Released links and sealed blocks are sent once; kept in memory for this screen's life so a
    // later poll cannot drop a copy nobody has opened yet (TWIN: web `keptUrls`, Android `keepReleases`).
    @State private var keptReleases = KeptReleases()
    @Environment(\.openURL) private var openURL

    var body: some View {
        let connectionId = connection.id
        let fid = session.activeFamilyId
        let grants = available.value ?? []
        let reqs = keepReleases(keptReleases, outgoing.value ?? [])
        let failed = available.failure != nil || outgoing.failure != nil
        let manage = canManage(session)
        let sending = requesting != nil || replacing != nil
        // Not while something is being sent, nor while the list is re-read: the rows kept from the
        // last read do not have a new request in them yet.
        let canRequest = !sending && !outgoing.loading

        // A VStack, not a Group: a modifier on a Group is applied to each of its children, and a
        // hidden section has none — so the reads below, attached to an empty Group, never ran and
        // the section could never appear.
        VStack(alignment: .leading, spacing: 8) {
            if breakGlassSection(hasRows: !grants.isEmpty || !reqs.isEmpty, failed: failed) != .hidden {
                Divider().overlay(Color.brandBorder)
                MutedText("Emergency access \(connection.other_family_name) has granted you")
                if failed {
                    PollReadError(
                        message: "Couldn't check emergency access just now. A request already made " +
                            "still stands — try again to see where it is.",
                        // Checking only while every list that FAILED is being re-read: the poll
                        // re-reads the requests alone, and must not swallow a retry of the grants.
                        checking: (available.failure == nil || available.loading) &&
                            (outgoing.failure == nil || outgoing.loading)
                    ) {
                        if (available.failure != nil && !available.loading) ||
                            (outgoing.failure != nil && !outgoing.loading) {
                            refresh += 1
                        }
                    }
                }

                ForEach(grants) { g in
                    let req = reqs.first {
                        $0.member_id == g.member_id && ($0.status == "pending" || $0.status == "released")
                    }
                    let row = breakGlassRow(req, requestsKnown: outgoing.value != nil, canManage: manage)
                    // A failure is said while the row stands for the same request.
                    let errorKey = req?.id ?? g.member_id
                    // What Open report opens: this request's link, or an earlier one while this one has none.
                    let opens = row == .open ? req
                        : req != nil ? earlierRelease(reqs, memberId: g.member_id) : nil
                    let refused = row == .open && req.map { notReplaced.contains($0.id) } == true
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(g.member_name ?? "Someone")
                                    .font(.subheadline)
                                    .fontWeight(.medium)
                                MutedText(
                                    (g.sections.isEmpty ? "all" : "\(g.sections.count) sections") +
                                    ", \(g.delay_hours)h delay"
                                )
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            if let opens {
                                openButton(opens)
                            } else if row == .request {
                                Button(requesting == g.member_id ? "Requesting…" : "Request") { request(g, errorKey: errorKey) }
                                    .buttonStyle(.bordered)
                                    .disabled(!canRequest)
                            }
                        }
                        // An older release than the row's own, so it says how old: it may not be the latest record.
                        if let opens, opens.id != req?.id {
                            MutedText(breakGlassEarlierLink(opens.released_at.map { fmtDate($0) }))
                            openErrorLine(opens)
                        }
                        rowNote(row, req)
                        if row == .open || row == .linkLost, manage, let req {
                            if refused {
                                Text(BREAK_GLASS_NOT_REPLACED)
                                    .font(.footnote)
                                    .foregroundStyle(Color.brandDestructive)
                            }
                            HStack(spacing: 8) {
                                Button(BREAK_GLASS_NEW_LINK) {
                                    if row == .open { confirmReplace = req } else { newLink(req, held: false) }
                                }
                                .disabled(sending)
                                if row == .linkLost || refused {
                                    Button(BREAK_GLASS_REQUEST_AGAIN) { request(g, errorKey: errorKey) }
                                        .disabled(!canRequest)
                                }
                            }
                            .buttonStyle(.bordered)
                        }
                        if row == .open || row == .linkLost || row == .request, let error = requestErrors[errorKey] {
                            Text(error)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                    }
                    .padding(.vertical, 2)
                }

                // The rows above hang off the grants, so while those have never been read a
                // released report has no row to sit in: show the live requests by name until they are.
                if available.value == nil {
                    ForEach(reqs.filter { $0.status == "released" || $0.status == "pending" }) { r in
                        let row = breakGlassRow(r, requestsKnown: true, canManage: manage)
                        if row != .linkLost {
                            VStack(alignment: .leading, spacing: 4) {
                                HStack(spacing: 8) {
                                    Text(r.member_name ?? "Someone")
                                        .font(.subheadline)
                                        .fontWeight(.medium)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                    if row == .open { openButton(r) }
                                }
                                rowNote(row, r)
                            }
                            .padding(.vertical, 2)
                        }
                    }
                }

                ForEach(reqs.filter { $0.status == "vetoed" || $0.status == "cancelled" }) { r in
                    MutedText(
                        "Request for \(r.member_name ?? "this person") was " +
                        (r.status == "vetoed" ? "declined" : "withdrawn") + "."
                    )
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .settledPoll(id: connectionId, refresh: refresh, into: $available, next: { _ in nil }) { [repo] in
            try await repo.api.availableBreakGlass(connectionId, familyId: fid)
        }
        // Re-check the requests while one is pending, so the released link appears when the
        // window elapses (the web's 30 s refetchInterval) — each check only after the last one
        // settled, and through a failed one ([breakGlassOutgoingPollNext]).
        .settledPoll(id: connectionId, refresh: refresh, into: $outgoing, next: breakGlassOutgoingPollNext) { [repo] in
            try await repo.api.breakGlassOutgoing(connectionId, familyId: fid)
        }
        .alert(
            BREAK_GLASS_REPLACE_TITLE,
            isPresented: Binding(get: { confirmReplace != nil }, set: { if !$0 { confirmReplace = nil } }),
            presenting: confirmReplace
        ) { r in
            Button(BREAK_GLASS_NEW_LINK) { newLink(r, held: true) }
            Button(BREAK_GLASS_REPLACE_CANCEL, role: .cancel) {}
        } message: { _ in
            Text(BREAK_GLASS_REPLACE_BODY)
        }
        .sharingAuthHost(sharing, repo: repo, familyId: session.activeFamilyId)
    }

    private func openButton(_ r: BreakGlassRequestOut) -> some View {
        Button("Open report") {
            // A device-sealed release: the key is derived here from both shares, and only that
            // device-built URL is used, never a server-supplied one.
            if r.emergency != nil {
                openSealed(r)
            } else if let releasedUrl = r.url, let safe = safeAuthorizeUrl(releasedUrl), let u = URL(string: safe) {
                openURL(u)
            }
        }
        .buttonStyle(.plain)
        .foregroundStyle(Color.brandPrimary)
    }

    /// The line under a row: where its request stands, in web's words.
    @ViewBuilder
    private func rowNote(_ row: BreakGlassRow, _ r: BreakGlassRequestOut?) -> some View {
        switch row {
        case .open:
            if r?.emergency != nil, let at = r?.released_at {
                MutedText(OutwardSharingCopy.emergencyReleasedNote(fmtDate(at)))
            }
        case .noCopy: MutedText(OutwardSharingCopy.emergencyNoneContact(connection.other_family_name))
        case .linkLost: MutedText(breakGlassLinkIssued(r?.released_at))
        case .pending: MutedText("Pending until \(fmtDateTime(r?.veto_deadline))")
        case .readyForAdmin: MutedText(BREAK_GLASS_READY_FOR_ADMIN)
        case .askAdmin: MutedText(BREAK_GLASS_ASK_ADMIN)
        case .unknown, .request: EmptyView()
        }
        if let r { openErrorLine(r) }
    }

    /// Why this device could not open a released copy.
    @ViewBuilder
    private func openErrorLine(_ r: BreakGlassRequestOut) -> some View {
        if let error = openErrors[r.id] {
            Text(error).font(.footnote).foregroundStyle(Color.brandDestructive)
        }
    }

    /// Replace a lost or dead one-time link: same scope and expiry, and the old link stops working. The
    /// answer goes straight into the kept releases, and clearing `replacing` redraws the rows from
    /// them. Never through `keepReleases`, which reads its list as every release that still stands
    /// and would drop the other people's links.
    @MainActor
    private func newLink(_ r: BreakGlassRequestOut, held: Bool) {
        guard requesting == nil, replacing == nil else { return }
        let connectionId = connection.id
        let fid = session.activeFamilyId
        let requestId = r.id
        let kept = keptReleases
        let login = repo.tokens.loginGeneration()
        replacing = requestId
        requestErrors[requestId] = nil
        Task { @MainActor [repo] in
            defer { replacing = nil }
            do {
                let fresh = try await sharing.runSharing(repo) { [repo] stepUp in try await repo.api.reissueBreakGlass(connectionId, familyId: fid, requestId, stepUpToken: stepUp) }
                // An answer that outlived its login is not the next person's to open.
                guard repo.tokens.loginGeneration() == login else { return }
                kept.byId[requestId] = fresh
                notReplaced.remove(requestId)
                openErrors[requestId] = nil
                if breakGlassRow(fresh, requestsKnown: true, canManage: true) == .linkLost {
                    requestErrors[requestId] = BREAK_GLASS_NEW_LINK_FAILED
                }
            } catch {
                // The one refusal does not say the held link is dead (a sealed copy still opens
                // after its owner made new keys): the row keeps it and offers a new request.
                let failure = breakGlassNewLinkFailure(error)
                if held, failure == REPORT_UNAVAILABLE_MESSAGE { notReplaced.insert(requestId) } else { requestErrors[requestId] = failure }
            }
        }
    }

    /// Unwrap both shares with this family's vault seed, derive the owner's emergency key and open
    /// the copy in the browser with the key in the URL fragment (never in a request or a log).
    @MainActor
    private func openSealed(_ r: BreakGlassRequestOut) {
        guard let release = r.emergency else { return }
        openErrors[r.id] = nil
        do {
            guard let url = try OutwardShares.contactReleaseUrl(
                myFamilyId: session.activeFamilyId, ownerFamilyId: connection.other_family_id,
                grantId: r.grant_id, release: release
            ), let u = URL(string: url) else {
                openErrors[r.id] = OutwardShares.familyKeysLocked
                return
            }
            openURL(u)
        } catch {
            openErrors[r.id] = OutwardSharingCopy.EMERGENCY_OPEN_FAILED
        }
    }

    /// Ask for one emergency copy. A failure is said on the row — it used to be `try?`, which left
    /// the Request button looking as if nothing had been tapped — and the list is re-read either
    /// way: an answer that was lost may still have created the request, and the server reuses a
    /// pending one, so a retry does not open a second. Bounded ([boundedFormWrite]): every Request
    /// on the connection is disabled while one is sending.
    @MainActor
    private func request(_ g: BreakGlassGrantOut, errorKey: String) {
        guard requesting == nil, replacing == nil else { return }
        let memberId = g.member_id
        let connectionId = connection.id
        let fid = session.activeFamilyId
        requesting = memberId
        requestErrors[errorKey] = nil
        Task { [repo] in
            do {
                try await boundedFormWrite {
                    _ = try await repo.api.requestBreakGlass(
                        connectionId, familyId: fid, BreakGlassRequestCreate(member_id: memberId, reason: nil)
                    )
                }
            } catch {
                requestErrors[errorKey] = breakGlassRequestFailure(error)
            }
            requesting = nil
            refresh += 1
        }
    }
}

/**
 * Owner-side page-level card: pending emergency-access requests you can still veto during
 * the window. Mounted once on the Connections screen (admin/owner only). Twin of the web
 * `IncomingBreakGlassCard`.
 */
struct IncomingBreakGlassCard: View {
    let repo: DossierMDRepository
    let session: Session

    @State private var refresh = 0
    // KEPT across a failed refresh ([PolledRead]): a failed poll keeps the rows it last saw, and
    // their Decline, under the error.
    @State private var reqState = PolledRead<[BreakGlassRequestOut]>()
    // Per request: a Decline in flight, and a Decline that failed.
    @State private var declining: Set<String> = []
    @State private var declineErrors: [String: String] = [:]

    var body: some View {
        let fid = session.activeFamilyId
        let rows = incomingBreakGlassRows(reqState.value ?? [], declineErrors: declineErrors)

        // A VStack, not a Group — see GranteeRequests: the read attached to an empty Group never
        // ran, so this card, the only Decline control in the app, could never appear.
        VStack(spacing: 0) {
            // A failed read is not "no requests". The row below says "Releases <deadline> unless
            // you decline" — doing nothing releases — so an empty card over a failed check is a
            // dead end on a privacy control.
            switch breakGlassSection(hasRows: !rows.isEmpty, failed: reqState.failure != nil) {
            case .hidden:
                EmptyView()
            case .readError:
                SectionCard("Emergency access requests") { readError }
            case .rows(let showError):
                SectionCard("Emergency access requests") {
                    if showError { readError }
                    ForEach(rows) { r in
                        let busy = declining.contains(r.id)
                        // The Decline came too late: the re-read says released, or — when that
                        // re-read failed and the row is still the pending one — the veto's answer
                        // did. Nothing is left to decline, and nothing to retry.
                        let tooLate = r.status == "released" || declineErrors[r.id] == DECLINE_TOO_LATE_MESSAGE
                        let releasedAt: String = r.released_at.map { " " + fmtDateTime($0) } ?? ""
                        let timing: String = tooLate
                            ? "Released\(releasedAt)."
                            : "Releases \(fmtDateTime(r.veto_deadline)) unless you decline."
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 8) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(
                                        "\(r.requester_family_name ?? "A connected family") requested emergency " +
                                        "access to \(r.member_name ?? "someone")"
                                    )
                                    .font(.subheadline)
                                    .fontWeight(.medium)
                                    MutedText(
                                        (r.include_private ? "Includes private items. " : "") + timing +
                                        (r.reason.map { " — \"\($0)\"" } ?? "")
                                    )
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                // A viewer may see a request about themself, but the server
                                // refuses their veto.
                                if !tooLate && canEdit(session) {
                                    Button(busy ? "Declining…" : "Decline") { decline(r) }
                                        .buttonStyle(.bordered)
                                        .disabled(busy)
                                }
                            }
                            // Persistent, beside its own Retry: this was `try?`, so a Decline that
                            // failed on a flaky connection showed nothing and the next poll
                            // repainted the row as before. The owner believed they had declined; at
                            // the deadline the server released the report.
                            if tooLate {
                                Text(DECLINE_TOO_LATE_MESSAGE)
                                    .font(.footnote)
                                    .foregroundStyle(Color.brandDestructive)
                            } else if canEdit(session), let error = declineErrors[r.id] {
                                HStack(alignment: .firstTextBaseline, spacing: 8) {
                                    Text(error)
                                        .font(.footnote)
                                        .foregroundStyle(Color.brandDestructive)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                    Button("Retry") { decline(r) }
                                        .buttonStyle(.plain)
                                        .foregroundStyle(Color.brandPrimary)
                                        .disabled(busy)
                                        .accessibilityLabel(
                                            "Retry declining the request for \(r.member_name ?? "this person")"
                                        )
                                }
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            }
        }
        .settledPoll(id: fid, refresh: refresh, into: $reqState, next: incomingBreakGlassPollNext) { [repo] in
            try await repo.api.breakGlassRequests(fid)
        }
    }

    @MainActor
    private var readError: some View {
        PollReadError(
            message: "Couldn't check for emergency-access requests. If one is open, its veto " +
                "window is still running.",
            checking: reqState.loading
        ) {
            if !reqState.loading { refresh += 1 }
        }
    }

    /// Decline one request, then re-read. Only a SUCCESSFUL re-read removes the row: the card
    /// shows the request until the server's own list no longer has it pending — never on the
    /// strength of the veto call alone, and never because a read failed. A veto answered with
    /// `released` keeps the row ([incomingBreakGlassRows]).
    @MainActor
    private func decline(_ r: BreakGlassRequestOut) {
        guard !declining.contains(r.id) else { return }
        let fid = session.activeFamilyId
        let requestId = r.id
        declining.insert(requestId)
        declineErrors[requestId] = nil
        Task { [repo] in
            let failure = await declineBreakGlass { try await repo.api.vetoBreakGlassRequest(fid, requestId).status }
            declining.remove(requestId)
            declineErrors[requestId] = failure
            refresh += 1
        }
    }
}

// MARK: - Poll and decline decisions — pure, pinned by PollDecisionTests

/// How often the break-glass lists re-check. Twin: the web's 30 s `refetchInterval`, Android.
let BREAK_GLASS_POLL_INTERVAL: TimeInterval = 30

/// Grantee: re-check the requests while one is pending, so the released link appears when the
/// veto window elapses. Decided from the RETAINED rows, so a failed check keeps checking.
func breakGlassOutgoingPollNext(_ read: PolledRead<[BreakGlassRequestOut]>) -> TimeInterval? {
    settledPollDelay(
        wanted: read.value?.contains { $0.status == "pending" } == true,
        failed: read.failure != nil,
        interval: BREAK_GLASS_POLL_INTERVAL
    )
}

/// Owner: always re-check. A request can ARRIVE while the screen is open, and a failed check must
/// not end the checking — the old loop was keyed on the pending list, so one failed read emptied it
/// and stopped the poll. Twin: Android `IncomingBreakGlassCard` (`wanted = true`).
func incomingBreakGlassPollNext(_ read: PolledRead<[BreakGlassRequestOut]>) -> TimeInterval? {
    settledPollDelay(wanted: true, failed: read.failure != nil, interval: BREAK_GLASS_POLL_INTERVAL)
}

/// What a break-glass section shows.
enum BreakGlassSection: Equatable {
    /// A successful read found nothing — or the first read has not answered yet.
    case hidden
    /// Nothing loaded and the last read failed: the error IS the section.
    case readError
    /// The rows last loaded, with the error above them when the last read failed.
    case rows(readError: Bool)
}

/// Only a successful read that found nothing hides a section. A failed read used to render as
/// `EmptyView`, which on the owner's card hid a request that releases if nobody declines it.
func breakGlassSection(hasRows: Bool, failed: Bool) -> BreakGlassSection {
    if hasRows { return .rows(readError: failed) }
    return failed ? .readError : .hidden
}

/// What a failed Decline leaves on its row: a veto that did not land means the request is still
/// running toward its release.
let DECLINE_FAILED_MESSAGE = "Couldn't decline — the request is still pending."

/// What a Decline that came too late leaves on its row: the grantee had already retrieved the
/// report, so the veto changed nothing.
let DECLINE_TOO_LATE_MESSAGE = "This request was already released — it could not be declined."

/// Send one Decline (veto) and say what its row must show. [veto] answers with the status the
/// server stored. A 200 is not a decline: the server's veto is a no-op on a request that is no
/// longer pending and answers with that request's status — `released` when the grantee already
/// retrieved the report. So nil only when the answer says nothing will be released (`vetoed`, or
/// `cancelled` — its grant was withdrawn first); [DECLINE_TOO_LATE_MESSAGE] for `released`; and
/// [DECLINE_FAILED_MESSAGE] otherwise, including when it did not answer within
/// `OfflinePolicy.formWriteDeadline`. The veto is idempotent on the server, so Retry is safe even
/// when the answer that was lost was a success.
func declineBreakGlass(_ veto: @escaping @Sendable () async throws -> String) async -> String? {
    do {
        switch try await boundedFormWrite(veto) {
        case "vetoed", "cancelled": return nil
        case "released": return DECLINE_TOO_LATE_MESSAGE
        default: return DECLINE_FAILED_MESSAGE
        }
    } catch {
        return DECLINE_FAILED_MESSAGE
    }
}

/// What a Grant that got no answer leaves in its dialog. `create_grant` is an upsert that may have
/// committed, so this must not read as "that failed, press it again".
let GRANT_UNCONFIRMED_MESSAGE =
    "We couldn't confirm whether access was granted. Close this and check the list before granting again."

/// The line a failed Grant shows: [GRANT_UNCONFIRMED_MESSAGE] when it got no answer — its deadline
/// (`boundedFormWrite`), no network, or a proxy's 5xx (`OfflinePolicy.isUnreachable`) — and
/// otherwise DossierMD's own reason. Closing the dialog re-reads the list, which says whether it
/// landed. Twin: Android `GrantDialog` (same copy).
func grantFailureMessage(_ error: Error) -> String {
    if breakGlassOff(error) { return BREAK_GLASS_OFF_MESSAGE }
    if (error as? URLError)?.code == .timedOut || OfflinePolicy.isUnreachable(error) {
        return GRANT_UNCONFIRMED_MESSAGE
    }
    return friendlyWriteError(error, "Couldn't grant access")
}

/// The owner card's rows: every request still pending, plus one the owner tried to decline that
/// RELEASED instead. The card lists pending requests only, so that one would vanish on the next
/// read exactly as a Decline that worked does; it stays, saying [DECLINE_TOO_LATE_MESSAGE].
func incomingBreakGlassRows(
    _ requests: [BreakGlassRequestOut],
    declineErrors: [String: String]
) -> [BreakGlassRequestOut] {
    requests.filter { $0.status == "pending" || ($0.status == "released" && declineErrors[$0.id] != nil) }
}

// The server enforces the break_glass flag with 404 "feature not available"; never retried.
// Only the covered person may include their private records; they can see, decline and
// remove emergency access about themselves. TWIN: Android ui/BreakGlassPanel.kt (same names, copy).
let BREAK_GLASS_OFF_MESSAGE = "Emergency access is turned off."
let BREAK_GLASS_ABOUT_YOU = "Emergency access about you"
func breakGlassOff(_ error: Error) -> Bool {
    guard let api = error as? ApiError, api.status == 404 else { return false }
    return api.detail == "feature not available"
}
func includePrivateSubjectOnly(_ name: String) -> String { "Only \(name) can include their private records." }
/// A person with their own login that is not the caller's: only they can include their private records.
func privateNeedsSubject(_ member: MemberDto) -> Bool { member.user_id != nil && !member.is_self }
