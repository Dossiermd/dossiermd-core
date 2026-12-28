import SwiftUI

// TWIN: web/src/lib/securityActivity.ts ↔ android ui/SecurityActivity.kt.
// Exact copy: tests/fixtures/security_activity_v1.json. An action a newer server adds reads as the
// fallback, never as its raw name.
let SECURITY_ACTIVITY_FALLBACK = "Account activity"
let SECURITY_ACTIVITY_LABELS: [String: String] = [
    "login": "Signed in",
    "login_unknown_device": "Signed in on a new device",
    "login_failed": "Failed sign-in attempt",
    "twofa_verify_failed": "Failed second sign-in step",
    "twofa_enable": "Turned on authenticator app",
    "twofa_disable": "Turned off authenticator app",
    "twofa_recovery_reissue": "Created new recovery codes",
    "passkey_create": "Added a passkey",
    "passkey_delete": "Removed a passkey",
    "logout": "Signed out",
    "device_revoke": "Signed out a device",
    "session_reuse": "Signed out for your safety",
    "password_change": "Changed password",
    "email_change": "Changed email address",
    "password_reset_held": "Password reset put on hold",
    "password_reset_hold_released": "Held password reset took effect",
    "password_reset_hold_cancelled": "Cancelled a password reset",
    "account_rescued": "Secured account from an email link",
    "api_token_create": "Created an API token",
    "api_token_revoke": "Removed an API token",
    "invitation_create": "Invited someone to your family",
    "invitation_resend": "Sent an invitation again",
    "share_link_create": "Shared a document link",
    "report_link_create": "Shared a report link",
    "intake_link_create": "Created a form link",
    "report_schedule_create": "Scheduled a report email",
    "share_create": "Shared a record with another family",
    "connection_request": "Asked to connect with a family",
    "connection_respond": "Answered a connection request",
    "claim_grant_create": "Let someone claim a person",
    "break_glass_grant": "Set up emergency access",
]

func securityActivityLabel(_ action: String) -> String {
    SECURITY_ACTIVITY_LABELS[action] ?? SECURITY_ACTIVITY_FALLBACK
}

let SECURITY_ACTIVITY_PAGE = 50

/// The `before` cursor of the page after this one; nil when this was the last. A short page ends
/// the history. TWIN: web SecurityActivityCard getNextPageParam ↔ Android securityActivityCursor.
func securityActivityCursor(_ page: [SecurityActivityOut]) -> String? {
    page.count >= SECURITY_ACTIVITY_PAGE ? page.last?.id : nil
}

/// What a row says under its label: the time in the account's format, then client, then IP.
func securityActivityLines(_ row: SecurityActivityOut) -> [String] {
    [
        fmtDateTime(row.at),
        row.client.flatMap { $0.isEmpty ? nil : $0 },
        row.ip.flatMap { $0.isEmpty ? nil : deviceIpLine($0, "direct") },
    ].compactMap { $0 }
}

/// The person's own account history. TWIN: web SecurityCards.tsx ↔ Android ui/SecurityActivity.kt.
struct SecurityActivityCard: View {
    let repo: DossierMDRepository
    let accountId: String

    @State private var first: LoadState<[SecurityActivityOut]> = .loading
    @State private var more: [SecurityActivityOut] = []
    @State private var cursor: String?
    @State private var moreBusy = false
    @State private var moreFailed = false
    @State private var retry = 0

    private func loadMore() {
        guard let before = cursor, !moreBusy else { return }
        moreBusy = true
        moreFailed = false
        Task { @MainActor in
            defer { moreBusy = false }
            let result = await LoadState<[SecurityActivityOut]>.bounded { [repo] in
                try await repo.api.securityActivity(limit: SECURITY_ACTIVITY_PAGE, before: before)
            }
            guard let page = result?.value else {
                if result != nil { moreFailed = true }
                return
            }
            more += page
            cursor = securityActivityCursor(page)
        }
    }

    var body: some View {
        SectionCard("Recent activity") {
            MutedText("Sign-ins and changes to your account. If you don't recognise one, change your password and review your devices.")
            Group {
                ListState(state: first, empty: "No activity recorded yet.",
                          failed: "Couldn't load your account activity. Nothing has been lost — this only reads what is already saved.",
                          onRetry: { retry += 1 }) { rows in
                    ForEach(rows + more) { row in
                        RowItem(title: securityActivityLabel(row.action),
                                subtitle: securityActivityLines(row).joined(separator: "\n"))
                    }
                    if moreFailed {
                        WriteErrorText(message: "Couldn't load more activity.")
                        Button("Try again", action: loadMore)
                    } else if cursor != nil {
                        Button(action: loadMore) { Text("Show more").frame(maxWidth: .infinity) }
                            .buttonStyle(.bordered)
                            .disabled(moreBusy)
                    }
                }
            }
        }
        .loadTask(id: "\(accountId)|\(retry)", into: $first) { [repo] in
            try await repo.api.securityActivity(limit: SECURITY_ACTIVITY_PAGE)
        }
        .onChange(of: first.value?.map(\.id), initial: true) { _, _ in
            more = []
            moreFailed = false
            cursor = first.value.flatMap(securityActivityCursor)
        }
    }
}

/// A 72-hour recovery gave a device this person's family keys. It stays until the keys change: no
/// cancel, and no finished reset, takes the copy back. So it has no "dismiss".
/// TWIN: web SecurityCards.tsx ↔ Android ui/SecurityActivity.kt.
struct KeysReleasedNotice: View {
    let session: Session

    var body: some View {
        ForEach(session.me.keys_released, id: \.family_id) { row in
            SectionCard { Text(text(row)) }
        }
    }

    func text(_ row: KeysReleasedOut) -> String {
        keysReleasedNotice(
            date: fmtDate(row.released_at),
            family: session.me.units.first { $0.id == row.family_id }?.name ?? "your family",
            active: row.family_id == session.activeFamilyId,
            canChange: row.can_change,
            changeOff: session.flagResolution == .resolved && !session.operatorFlag(FamilyKeyChange.FLAG))
    }
}

/// A held password reset, and the one way to stop it from here. The rescue link in the mail opens
/// on the web. Cancelling proves it's you: the password, or a passkey older than the
/// reset, through the canonical re-auth prompt. TWIN: web SecurityCards.tsx ↔ Android ui/SecurityActivity.kt.
struct ResetHoldBanner: View {
    @ObservedObject var vm: MainViewModel
    /// `/me` `reset_hold_kind` ("reset" | "recovery" | "recovery_ready"); nil from an older
    /// server, whose release time alone means a reset hold.
    let kind: String?
    let releaseAt: String?
    /// The cancelled toast's text (a `cancelled_*` string); the host owns the
    /// toast because this banner leaves the screen once `/me` says nothing is waiting.
    var onCancelled: (String) -> Void = { _ in }

    /// The hold's sentence and button (UI/RecoveryEscrow.swift `holdBanner`, web `ResetHoldBanner`).
    static func banner(kind: String?, releaseAt: String?) -> (text: String, button: String)? {
        let effective = kind ?? (releaseAt != nil ? "reset" : nil)
        return holdBanner(effective, releaseAt.map { fmtDateTime($0) })
    }

    @ObservedObject private var offline = OfflineState.shared
    @State private var busy = false
    @State private var error: String?
    @State private var proving = false
    @State private var passkeys = StepUpPasskeys()
    @StateObject private var ownerCode = SigninLinkState()

    /// The owner admission is taken after the passkey ceremony (in `body`), as web's `owner.take()`.
    private func cancel(_ body: @escaping @MainActor () async throws -> ResetHoldCancelRequest) {
        guard !busy else { return }
        busy = true
        error = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                let request = try await body()
                let repo = vm.repo
                let out = try await ownerCode.perform(repo, request) { sending in
                    try await boundedFormWrite { try await repo.api.cancelResetHold(sending) }
                }
                ownerCode.clear()
                proving = false
                // `KeysReleasedNotice` stays on the page with the next step.
                onCancelled(out.keys_released ? RECOVERY_ESCROW_COPY.cancelled_keys_released
                            : (kind ?? "reset") == "reset" ? RECOVERY_ESCROW_COPY.cancelled_reset
                            : RECOVERY_ESCROW_COPY.cancelled_recovery)
            } catch is CancellationError {
                return
            } catch {
                self.error = reauthRefusalMessage(error) ?? formWriteFailureMessage(error, RESET_HOLD_CANCEL_FAILED)
            }
            // Either way /me knows whether a hold is still waiting.
            vm.reloadSession()
        }
    }

    private func familyId() -> String? {
        if case .LoggedIn(let session) = vm.auth { return session.activeFamilyId }
        return nil
    }

    var body: some View {
        Group {
            if let banner = Self.banner(kind: kind, releaseAt: releaseAt) {
                SectionCard {
                    Text(banner.text)
                    if !proving, let error { WriteErrorText(message: error) }
                    Button { error = nil; proving = true } label: { Text(banner.button).frame(maxWidth: .infinity) }
                        .buttonStyle(.bordered)
                        .disabled(busy || offline.offline)
                }
            }
        }
        .sheet(isPresented: $proving) {
            RecentAuthDialog(
                factorRequired: false, busy: busy, error: error,
                passwordEnabled: !ownerCode.busy, passkeyEnabled: !ownerCode.busy,
                onPassword: { password, _ in
                    cancel {
                        return ResetHoldCancelRequest(current_password: password)
                    }
                },
                onPasskey: { _ in
                    cancel {
                        guard let family = familyId() else { throw ReauthPasskeyRefusal(message: RECENT_AUTH_FAILED) }
                        let proof = try await reauthPasskeyProof(vm.repo.api, familyId: family, passkeys: passkeys)
                        return ResetHoldCancelRequest(passkey_handle: proof.handle, passkey_assertion: proof.assertion)
                    }
                },
                onCancel: { if !busy { error = nil; ownerCode.clear(); proving = false } },
                ownerCode: ownerCode, repo: vm.repo,
                description: RESET_HOLD_PROOF_REQUIRED
            )
            .interactiveDismissDisabled(busy)
        }
    }
}
