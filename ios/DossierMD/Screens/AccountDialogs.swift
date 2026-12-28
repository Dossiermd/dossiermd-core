import SwiftUI
import UIKit

// Port of android ui/Screens.kt — the account-level dialogs: ChangePasswordDialog,
// ChangeEmailDialog, CloseAccountDialog, FeedbackDialog, IntimacyDialog. Kotlin names
// verbatim (ios/PORTING.md); Compose AlertDialog forms → `.sheet` content views.

struct ErrorText: View {
    let text: String

    init(_ text: String) {
        self.text = text
    }

    var body: some View {
        Text(text)
            .font(.footnote)
            .foregroundStyle(Color.brandDestructive)
    }
}

// --- Change password ---------------------------------------------------------

/// Change the signed-in user's password (verifies the current one server-side).
struct ChangePasswordDialog: View {
    let repo: DossierMDRepository
    /// Any family of the caller, for the passkey ceremony; the assertion is account-level.
    var familyId: String? = nil
    var me: Me? = nil
    /// The password changed but this phone's sign-in ended with it: sign out to the sign-in screen.
    let onSignInAgain: () -> Void
    let onDismiss: () -> Void

    @StateObject private var reauth = ReauthPasskeyState()
    @State private var twoFactorEnabled: Bool?

    @UntilLock private var current = ""
    @UntilLock private var next = ""
    @State private var error: String?
    @State private var passwordError: String?
    @FocusState private var passwordFocused: Bool
    @AccessibilityFocusState private var passwordAccessibilityFocused: Bool
    @State private var busy = false
    @StateObject private var retries = AuthRetryState()
    @StateObject private var ownerCode = SigninLinkState()
    @UntilLock private var factorCode = ""
    // A 204: the change is done and nothing here can be sent again. Only signing in again is left.
    @State private var signInAgain = false
    @State private var askSignOut = false

    var body: some View {
        let valid = !current.trimmingCharacters(in: .whitespaces).isEmpty && !next.isEmpty
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        SecureInput("Current password", text: $current)
                        Field("Authenticator or recovery code (if enabled)", text: $factorCode)
                            .textContentType(.oneTimeCode)
                        ReauthPasskeyNote(reauth: reauth)
                        SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                        SecureInput("New password", text: $next)
                            .textContentType(.newPassword)
                            .focused($passwordFocused)
                            .accessibilityFocused($passwordAccessibilityFocused)
                            .accessibilityHint(passwordError ?? AuthMessages.PASSWORD_HINT)
                            .onChange(of: next) { _, _ in passwordError = nil }
                        if let passwordError { ErrorText(passwordError) }
                        else { Text(AuthMessages.PASSWORD_HINT).font(.footnote).foregroundStyle(Color.brandMutedFg) }
                        AuthRetryNotice(state: retries, action: "password")
                        if !retries.showsRetry("password"), let error { ErrorText(error) }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Change password")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    if !signInAgain {
                        Button("Cancel") { ownerCode.clear(); onDismiss() }
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    if signInAgain {
                        Button("Sign in again") { askSignOut = true }
                            .fontWeight(.semibold)
                    } else {
                        saveButton(valid: valid)
                    }
                }
            }
        }
        // Asks first when entries are waiting to be sent, because signing out deletes them.
        .signOutConfirm($askSignOut) { onSignInAgain() }
        .interactiveDismissDisabled(signInAgain)
        .presentationDetents([.medium, .large])
        .task(id: me?.mfa_enrolled == true) {
            if me?.mfa_enrolled == true { twoFactorEnabled = (try? await repo.api.twofaStatus())?.enabled }
        }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: twoFactorEnabled)
        .onDisappear { ownerCode.clear(); current = ""; factorCode = "" }
    }

    private func saveButton(valid: Bool) -> some View {
        Button(retries.label("password", "Save")) {
            guard !busy, ownerCode.canSubmit(retries, "password") else { return }
            busy = true
            error = nil
            passwordError = nil
            // Unstructured, so dismissing the sheet cannot cancel the change half-way.
            // The repository keeps the session on the change's new pair.
            // Read once: a lock empties the fields while this runs.
            let (current, next, code) = (current, next, factorCode)
            Task {
                do {
                    if VaultCustody.isZeroKnowledgeSession() {
                        // Proven by an exchange on this device; the enrolled factor
                        // rides the finish.
                        let email: String
                        if let known = me?.email { email = known } else { email = try await repo.api.me().email }
                        let (api, reauth, familyId) = (repo.api, reauth, familyId)
                        try await repo.changeOpaquePassword(email: email, current: current, next: next) {
                            try await reauth.secondFactor(api, familyId: familyId, totpCode: code)
                        }
                    } else {
                        let request = ChangePasswordRequest(current_password: current, new_password: next,
                            totp_code: code.isEmpty ? nil : code)
                        try await ownerCode.perform(repo, request) { try await repo.changePassword($0) }
                    }
                    busy = false
                    retries.clear("password")
                    onDismiss()
                } catch is CancellationError { busy = false; return
                } catch is PasswordChangedWithoutTokens {
                    busy = false
                    retries.clear("password")
                    error = PASSWORD_CHANGED_SIGN_IN_AGAIN
                    signInAgain = true
                    askSignOut = true
                } catch {
                    busy = false
                    retries.record("password", error)
                    reauth.learn(error)
                    if let issue = AuthMessages.passwordPolicyError(error) {
                        passwordError = issue.message
                        passwordFocused = true
                        passwordAccessibilityFocused = true
                        announce(issue.message)
                    } else {
                        self.error = changePasswordFailureMessage(error)
                    }
                }
            }
        }
        .fontWeight(.semibold)
        .disabled(!valid || busy || !ownerCode.canSubmit(retries, "password"))
    }
}

/// Whether a failed password change or recovery-phrase reissue may have happened anyway — twin of
/// the web SecurityCards `outcomeUnknown`. Both commit BEFORE they answer, so a lost answer (no
/// network, a timeout, a 5xx, an appliance's HTML 401/403, a 2xx that is not DossierMD's body) says
/// nothing about the change; calling it "check your password" sent people back to a password, or a
/// recovery phrase, the server had already retired. Only DossierMD's own 4xx refuses up front.
func outcomeUnknown(_ error: Error) -> Bool {
    if error is ChangeNotSaved || authRetry(error) != nil { return false }
    guard let api = error as? ApiError, (400..<500).contains(api.status) else { return true }
    return OfflinePolicy.isUnreachable(api)
}

/// TWIN: web `PASSWORD_NOT_CHANGED` (shared browserSession.ts) ↔ Android `PASSWORD_NOT_CHANGED`.
let passwordNotChangedMessage = "Your password wasn't changed. Check your connection and try again."

/// TWIN: Android ui/Screens.kt `PASSWORD_CHANGED_SIGN_IN_AGAIN`.
let PASSWORD_CHANGED_SIGN_IN_AGAIN = "Your password was changed. Sign in again with your new password."

/// What a failed password change says. "Check your current one" only when
/// DossierMD refused the change; a lost answer may have changed the password.
func changePasswordFailureMessage(_ error: Error) -> String {
    if let notSaved = error as? ChangeNotSaved { return notSaved.message }
    if let refusal = error as? OpaqueAccount.Refusal { return refusal.message }
    if let refusal = error as? ReauthPasskeyRefusal { return refusal.message }
    if let factor = reauthFactorMessage(error) { return factor }
    if let issue = AuthMessages.passwordPolicyError(error) { return issue.message }
    if let message = authErrorMessage(error) { return message }
    // An older server's 204: it changed the password and revoked this phone's tokens.
    if error is PasswordChangedWithoutTokens {
        return PASSWORD_CHANGED_SIGN_IN_AGAIN
    }
    if outcomeUnknown(error) {
        return "We couldn't confirm the change. If you get signed out, sign in with your new password; " +
            "otherwise try again."
    }
    return "Couldn't change password — check your current one."
}

/// What a failed email change says. The change commits before it answers,
/// so a lost answer may have changed the address; only DossierMD's own refusal blames the password.
/// TWIN: Android ui/Screens.kt `ChangeEmailDialog` (same strings).
func changeEmailFailureMessage(_ error: Error) -> String {
    if let refusal = error as? ReauthPasskeyRefusal { return refusal.message }
    if let refusal = error as? OpaqueAccount.Refusal { return refusal.message }
    if let factor = reauthFactorMessage(error) { return factor }
    if let message = authErrorMessage(error) { return message }
    if let held = securityHoldMessage(error) { return held }
    if outcomeUnknown(error) {
        return "We couldn't confirm the change. If you get signed out, sign in with your new email; " +
            "otherwise try again."
    }
    return "Couldn't change email — check your password, or it may be in use."
}

// --- Change email --------------------------------------------------------------

/// One code-entry surface for verifying the current address and confirming an email change.
/// TWIN: Android ui/Screens.kt `EmailCodeField`.
struct EmailCodeField: View {
    let repo: DossierMDRepository
    let email: String
    let enabled: Bool
    let changingEmail: Bool
    let onConfirmed: () async throws -> Void
    var onBack: (() -> Void)? = nil
    var onIssued: () -> Void = {}

    @ObservedObject private var offline = OfflineState.shared
    @UntilLock private var code = ""
    @State private var busy = false
    @State private var error: String?
    @State private var cooldown = false
    @State private var sent = false
    @StateObject private var retries = AuthRetryState()

    var body: some View {
        let writable = enabled && !offline.offline
        VStack(alignment: .leading, spacing: 8) {
            MutedText(changingEmail ? changeCodeSentCopy(email) : codeSentCopy(email))
            Field("Code", text: $code, keyboard: .numberPad)
                .textContentType(.oneTimeCode)
                .accessibilityLabel("6-digit code")
                .disabled(!writable || busy)
            AuthRetryNotice(state: retries, action: "confirm")
            AuthRetryNotice(state: retries, action: "resend")
            if let error { ErrorText(error) }
            Button(retries.label("confirm", "Confirm")) {
                guard writable, !busy, retries.canRetry("confirm"), isCompleteCode(code) else { return }
                let submitted = normalizeCode(code)
                busy = true
                error = nil
                Task {
                    defer { busy = false }
                    do {
                        try await repo.api.confirmEmail(ConfirmEmailRequest(code: submitted))
                        try await onConfirmed()
                        retries.clear("confirm")
                    } catch is CancellationError {
                        return
                    } catch {
                        retries.record("confirm", error)
                        self.error = retries.showsRetry("confirm") ? nil : (codeErrorMessage(error) ?? (
                            changingEmail && outcomeUnknown(error)
                                ? changeEmailFailureMessage(error)
                                : "Couldn't confirm the code. Try again."
                        ))
                    }
                }
            }
            .buttonStyle(.brandProminent)
            .disabled(!writable || busy || !isCompleteCode(code) || !retries.canRetry("confirm"))
            Button(retries.label("resend", RESEND_COPY)) {
                guard writable, !busy, !cooldown, retries.canRetry("resend") else { return }
                busy = true
                sent = false
                error = nil
                Task {
                    defer { busy = false }
                    do {
                        _ = try await repo.api.resendEmailCode()
                        retries.clear("resend")
                        cooldown = true
                        onIssued()
                        sent = true
                    } catch is CancellationError {
                        return
                    } catch {
                        retries.record("resend", error)
                        self.error = retries.showsRetry("resend") ? nil
                            : (codeErrorMessage(error) ?? "Couldn't send a new code. Try again.")
                    }
                }
            }
            .disabled(!writable || busy || cooldown || !retries.canRetry("resend"))
            if sent { Text("Sent.") }
            if let onBack {
                Button("Use a different email", action: onBack)
                    .disabled(busy)
            }
        }
        .task(id: cooldown) {
            guard cooldown else { return }
            do { try await Task.sleep(nanoseconds: 30_000_000_000) } catch { return }
            cooldown = false
        }
        .onChange(of: sent) { _, sent in
            if sent { announce("Sent.") }
        }
    }
}

struct VerifyEmailDialog: View {
    let repo: DossierMDRepository
    let email: String
    let enabled: Bool
    let onVerified: () async throws -> Void
    let onDismiss: () -> Void
    var onIssued: () -> Void = {}

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    EmailCodeField(repo: repo, email: email, enabled: enabled, changingEmail: false, onConfirmed: onVerified, onIssued: onIssued)
                        .id(email)
                        .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Verify email")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

/// Change the account (sign-in) email — twin of the web SecurityCards EmailCard.
/// On success the caller signs out (token_version was bumped); the user re-logs in with the
/// new address. Both old + new addresses are emailed by the server.
struct ChangeEmailDialog: View {
    let repo: DossierMDRepository
    /// Entries not yet sent: a change signs out, which deletes them, so the dialog warns first
    /// (`MainViewModel.signOutQueueLine`).
    let unsentWarning: String?
    let onChanged: () -> Void
    let onDismiss: () -> Void
    var enabled: Bool = true
    let onIssued: () -> Void
    /// Any family of the caller, for the passkey ceremony; the assertion is account-level.
    let familyId: String?
    let me: Me?

    @ObservedObject private var offline = OfflineState.shared
    @StateObject private var reauth = ReauthPasskeyState()
    @State private var twoFactorEnabled: Bool?
    @State private var email = ""
    @UntilLock private var current = ""
    @State private var error: String?
    @State private var busy = false
    @State private var pending: String?
    @StateObject private var retries = AuthRetryState()
    @StateObject private var ownerCode = SigninLinkState()
    @UntilLock private var factorCode = ""

    init(
        repo: DossierMDRepository, unsentWarning: String?, onChanged: @escaping () -> Void,
        onDismiss: @escaping () -> Void, pendingEmail: String? = nil, enabled: Bool = true,
        onIssued: @escaping () -> Void = {}, familyId: String? = nil, me: Me? = nil
    ) {
        self.repo = repo
        self.familyId = familyId
        self.me = me
        self.unsentWarning = unsentWarning
        self.onChanged = onChanged
        self.onDismiss = onDismiss
        self.enabled = enabled
        self.onIssued = onIssued
        _pending = State(initialValue: pendingEmail)
    }

    var body: some View {
        let writable = enabled && !offline.offline
        let valid = writable && !email.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !current.trimmingCharacters(in: .whitespaces).isEmpty
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(
                            "You'll be signed out; sign back in with the new address. Both your old and " +
                            "new addresses are emailed to confirm."
                        )
                        if let pending {
                            if let unsentWarning {
                                ErrorText(unsentWarning)
                            }
                            EmailCodeField(
                                repo: repo, email: pending, enabled: enabled, changingEmail: true,
                                onConfirmed: { onChanged() },
                                onBack: { self.pending = nil; error = nil; onIssued() },
                                onIssued: onIssued
                            )
                            .id(pending)
                        } else {
                            Field("New email address", text: $email, keyboard: .emailAddress)
                            SecureInput("Current password", text: $current)
                            Field("Authenticator or recovery code (if enabled)", text: $factorCode)
                                .textContentType(.oneTimeCode)
                            ReauthPasskeyNote(reauth: reauth)
                            SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                            if let unsentWarning {
                                ErrorText(unsentWarning)
                            }
                            AuthRetryNotice(state: retries, action: "email")
                            if !retries.showsRetry("email"), let error { ErrorText(error) }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Change email")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { ownerCode.clear(); onDismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    if pending == nil {
                        Button(retries.label("email", "Save")) {
                            guard valid, !busy, ownerCode.canSubmit(retries, "email") else { return }
                            busy = true
                            error = nil
                            Task {
                                defer { busy = false }
                                do {
                                    let request = ChangeEmailRequest(new_email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                                        current_password: current, totp_code: factorCode.isEmpty ? nil : factorCode)
                                    // A passkey-only account confirms with its passkey too.
                                    let response = try await reauth.send(repo.api, familyId: familyId) { proof in
                                        var sending = request
                                        sending.passkey_handle = proof?.handle
                                        sending.passkey_assertion = proof?.assertion
                                        return try await ownerCode.perform(repo, sending) { body in
                                            try await boundedFormWrite {
                                                // A login whose password is never sent proves it and
                                                // rebuilds its record under the new address here.
                                                if VaultCustody.isZeroKnowledgeSession() {
                                                    let current: String
                                                    if let known = me?.email { current = known } else { current = try await repo.api.me().email }
                                                    return try await repo.opaqueEmailChange(email: current, body)
                                                }
                                                return try await repo.api.changeEmail(body)
                                            }
                                        }
                                    }
                                    retries.clear("email")
                                    if let response {
                                        pending = response.pending_email
                                        current = ""
                                        onIssued()
                                    } else {
                                        onChanged()
                                    }
                                } catch is CancellationError {
                                    return
                                } catch {
                                    retries.record("email", error)
                                    self.error = changeEmailFailureMessage(error)
                                }
                            }
                        }
                        .fontWeight(.semibold)
                        .disabled(!valid || busy || !ownerCode.canSubmit(retries, "email"))
                    }
                }
            }
        }
        .presentationDetents([.medium, .large])
        .task(id: me?.mfa_enrolled == true) {
            if me?.mfa_enrolled == true { twoFactorEnabled = (try? await repo.api.twofaStatus())?.enabled }
        }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: twoFactorEnabled)
        .onDisappear { ownerCode.clear(); current = ""; factorCode = "" }
    }
}

/// The one refusal shape that means "closing this account would erase a solely-owned family" —
/// The `CloseAccountRequest.password` gate. A plain DossierMD 400 with this exact detail, never
/// inferred from any other status. Twin: Android `CloseAccountDialog.kt`'s
/// `httpDetail(e) == "password_required"` check.
func closeAccountNeedsPassword(_ error: ApiError) -> Bool {
    error.status == 400 && error.detail == "password_required"
}

// --- Close account ---------------------------------------------------------------

// TWIN: Android CloseAccountDialog.kt closeMembership ↔ web SettingsPage.closeMembership.
// Names/counts/order are not membership changes; successor/role changes are.
private struct CloseMembership: Equatable {
    struct Shared: Equatable {
        let isLastOwner: Bool
        let leftWithoutOwner: Bool
        let candidates: Set<String>
    }
    let erase: Set<String>
    let shared: [String: Shared]
}

private func closeMembership(_ preview: ClosePreviewOut) -> CloseMembership {
    CloseMembership(erase: Set(preview.erase.map(\.family_id)), shared: Dictionary(uniqueKeysWithValues: preview.shared.map {
        ($0.family_id, CloseMembership.Shared(isLastOwner: $0.is_last_owner, leftWithoutOwner: $0.left_without_owner,
                                               candidates: Set($0.candidates.map(\.user_id))))
    }))
}

func closePreviewCounts(_ family: ClosePreviewFamily) -> String {
    "\(family.members) \(family.members == 1 ? "person" : "people") · " +
        "\(family.records) \(family.records == 1 ? "record" : "records") · " +
        "\(family.documents) \(family.documents == 1 ? "document" : "documents")"
}

/// The dialog's @State, like CreateSubmit: pure state transitions make exact-retry and refusal
/// behavior testable without a SwiftUI test harness. TWIN: Android CloseAccountDialog.kt state.
struct CloseAccountChoices {
    var selectedMode: String?
    var choices: [String: SharedFamilyChoice] = [:]
    private(set) var serverNeedsPassword = false
    private(set) var submitted: CloseAccountRequest?
    private var submittedMembership: CloseMembership?
    private(set) var error: String?

    init() {}

    func sharedChoices(_ preview: ClosePreviewOut?) -> [SharedFamilyChoice] {
        (preview?.shared ?? []).map { family in
            var choice = choices[family.family_id] ?? SharedFamilyChoice(family_id: family.family_id, stays: "everything", new_owner_user_id: nil)
            if !family.is_last_owner { choice.new_owner_user_id = nil }
            choice.accept_no_owner = family.left_without_owner
            return choice
        }
    }

    func needsPassword(_ preview: ClosePreviewOut?) -> Bool {
        true // Every closure requires current credentials; TWIN: Android CloseAccountDialog.
    }

    func missingOwner(_ preview: ClosePreviewOut?) -> Bool {
        zip(preview?.shared ?? [], sharedChoices(preview)).contains { family, choice in
            family.is_last_owner && !family.candidates.contains { $0.user_id == choice.new_owner_user_id }
        }
    }

    mutating func selectMode(_ mode: String) {
        selectedMode = mode
        error = nil
    }

    mutating func begin(_ preview: ClosePreviewOut?, mode: String, password: String, totpCode: String) -> CloseAccountRequest? {
        // An unknown result retries the EXACT original payload, including credentials.
        if let submitted { return submitted }
        guard let preview, !missingOwner(preview) else { return nil }
        let needsPassword = needsPassword(preview)
        if needsPassword && password.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return nil }
        let code = totpCode.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = CloseAccountRequest(confirm: true, shared_data: mode, password: needsPassword ? password : nil,
                                          totp_code: needsPassword && !code.isEmpty ? code : nil, shared_families: sharedChoices(preview))
        submitted = request
        submittedMembership = closeMembership(preview)
        error = nil
        return request
    }

    /// True asks the view to reload its preview and show editable family choices.
    @discardableResult mutating func failed(_ failure: Error) -> Bool {
        // Security review: the passkey prompt failed before anything was sent; keep the payload.
        if let refusal = failure as? ReauthPasskeyRefusal { error = refusal.message; return false }
        guard let e = failure as? ApiError, !outcomeUnknown(failure) else {
            error = "We couldn't confirm whether your account closed. You can try the same choice again. If you can no longer sign in, account closure may already have completed."
            return false
        }
        submitted = nil
        submittedMembership = nil
        let detail = e.detail ?? ""
        if isPasskeyRequired(e) {
            error = PASSKEY_REQUIRED
        } else if closeAccountNeedsPassword(e) {
            serverNeedsPassword = true
            error = "Enter your password to close your account, even when your family keeps its data."
        } else if [400, 403].contains(e.status) && detail.localizedCaseInsensitiveContains("password") {
            error = "That password didn't match."
        } else if let message = reauthFactorMessage(e) {
            error = message
        } else if e.status == 429 {
            error = "Too many security checks. Try again later."
        } else if e.status == 409 && (detail.contains("reauth_changed") || detail.contains("reauthentication_required")) {
            error = "Your sign-in settings changed. Enter your password and code again."
        } else if e.status == 409 || e.status == 422 {
            selectedMode = nil
            if detail.contains("new_owner_required") { error = "Choose a new owner for each family where you are the last owner." }
            else if detail.contains("no_owner_left") { error = ErasureCopy.noOwnerLeft }
            else if detail.contains("membership_changed") { error = "Your family memberships changed. Review the updated choices and confirm again." }
            else { error = detail.isEmpty ? "Review your choices and confirm again." : detail }
            return true
        } else { error = detail.isEmpty ? "Couldn't close your account. Try again." : detail }
        return false
    }

    /// The unconfirmed request holds the password, so after an app lock the person confirms again.
    mutating func appLocked() {
        submitted = nil
        submittedMembership = nil
    }

    mutating func receivePreview(_ preview: ClosePreviewOut) {
        guard submitted != nil, error != nil, closeMembership(preview) != submittedMembership else { return }
        submitted = nil
        submittedMembership = nil
        selectedMode = nil
        error = "Your family memberships changed. Review the updated choices and confirm again."
    }
}

/// Preview → explicit family choices → typed irreversible confirmation. App Store 5.1.1(v):
/// always reachable from Settings. TWIN: Android CloseAccountDialog.kt ↔ web AccountActions.
struct CloseAccountDialog: View {
    let repo: DossierMDRepository
    let onDismiss: () -> Void
    let onClosed: () -> Void
    /// The signed-in `/me`, so a passkey-only account knows up front (`passkeyNeededUpFront`).
    var me: Me? = nil

    @State private var busy = false
    @State private var active = true
    @State private var preview: LoadState<ClosePreviewOut> = .loading
    @State private var previewRefresh = 0
    @State private var state = CloseAccountChoices()
    @UntilLock private var password = ""
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var reauth = ReauthPasskeyState()
    @UntilLock private var totpCode = ""
    @State private var totpStatus: LoadState<TwoFAStatus> = .loading
    @State private var factorInFlight = true
    @State private var factorRefresh = 0
    @State private var retrySeconds = 0.0
    @State private var typed = ""

    private var needsPassword: Bool { state.needsPassword(preview.value) }
    private var totpEnabled: Bool { totpStatus.value?.enabled == true }
    private var ambiguous: Bool { !busy && state.submitted != nil && state.error != nil }
    private var confirmEnabled: Bool {
        !busy && !ownerCode.busy && (retrySeconds <= 0 || ownerCode.hasGrant) && typed.trimmingCharacters(in: .whitespacesAndNewlines) == "CLOSE" &&
            (state.submitted != nil || (preview.value != nil && preview.error == nil && !factorInFlight && totpStatus.value != nil && totpStatus.error == nil && !state.missingOwner(preview.value) &&
                (!needsPassword || (!password.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                    (!totpEnabled || !totpCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)))))
    }

    private func close(_ mode: String) {
        guard confirmEnabled, let request = state.begin(preview.value, mode: mode, password: password, totpCode: totpCode) else { return }
        busy = true
        Task {
            defer { busy = false }
            do {
                // Security review: a passkey-only account confirms with its passkey too. The ceremony
                // is begun under any family of the caller; the assertion is account-level.
                let ceremonyFamily = preview.value?.erase.first?.family_id ?? preview.value?.shared.first?.family_id
                let response = try await reauth.send(repo.api, familyId: ceremonyFamily) { proof in
                    var sending = request
                    sending.passkey_handle = proof?.handle
                    sending.passkey_assertion = proof?.assertion
                    return try await ownerCode.perform(repo, sending) { body in
                        try await boundedFormWrite { [repo] in try await repo.rawApi.closeAccount(body) }
                    }
                }
                guard active else { return }
                guard response.closed else { _ = state.failed(RepositoryError("unconfirmed closure")); return }
                password = ""; totpCode = ""
                onDismiss()
                onClosed()
            } catch is CancellationError { return
            } catch {
                guard active else { return }
                retrySeconds = max(0, (error as? ApiError)?.retryAfterSeconds ?? 0)
                if state.failed(error) { preview = .loading; previewRefresh += 1; typed = "" }
                // passkey_required keeps what was typed: the next Close adds the passkey to it.
                if let e = error as? ApiError, !isPasskeyRequired(e), [400, 403].contains(e.status) || (e.detail ?? "").contains("reauth") {
                    password = ""; totpCode = ""; factorRefresh += 1
                }
            }
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 16) {
                        if let mode = state.selectedMode {
                            Text("You won't be able to sign in again. Families only you can sign into will be deleted. " +
                                 "Your choices decide what stays in shared families, and " +
                                 (mode == "keep" ? "relatives keep the family history you shared with them." : "relatives lose access to everything you shared with them."))
                            credentials
                            Field("Type CLOSE to confirm", text: $typed).disabled(busy)
                            if busy { MutedText("Closing account…") }
                            if ambiguous {
                                MutedText("Your choice: " + (mode == "keep" ? "leave shared copies in place." : "revoke everything you shared."))
                            }
                            if let error = state.error { ErrorText(error) }
                            Button(state.error == nil ? "Close account" : "Try again", role: .destructive) { close(mode) }
                                .buttonStyle(.brandProminent).disabled(!confirmEnabled)
                        } else {
                            Text("You won't be able to sign in again. Families only you can sign into will be deleted. " +
                                 "Choose what stays in shared families and what happens to copies you shared with relatives.")
                            if let loaded = preview.value {
                                if !loaded.erase.isEmpty {
                                    Text("Families to be deleted").font(.headline)
                                    ForEach(loaded.erase, id: \.family_id) { family in
                                        Text(family.name)
                                        MutedText(closePreviewCounts(family))
                                    }
                                }
                                ForEach(loaded.shared, id: \.family_id) { family in
                                    let choice = state.choices[family.family_id] ?? SharedFamilyChoice(family_id: family.family_id, stays: "everything", new_owner_user_id: nil)
                                    Text(family.name).font(.headline)
                                    StaysChooser(selected: choice.stays, onSelect: { stays in
                                        var next = choice; next.stays = stays; state.choices[family.family_id] = next
                                    }, enabled: !busy)
                                    if family.left_without_owner { Text(noOwnerWarning(family.name)) }
                                    if family.is_last_owner {
                                        NewOwnerPicker(candidates: family.candidates, selected: choice.new_owner_user_id, enabled: !busy) { owner in
                                            var next = choice; next.new_owner_user_id = owner; state.choices[family.family_id] = next
                                        }
                                    }
                                }
                                credentials
                                MutedText(ErasureCopy.notReached)
                                modeButton("keep", "Leave shared copies in place", "Copies shared from families used by other logins stay. Shares from families only you used are removed.")
                                modeButton("revoke", "Revoke everything I shared", "Relatives lose access to what you shared.")
                            } else if preview.error != nil {
                                MutedText("Couldn't preview account closure.")
                                Button("Retry") { retryRead { previewRefresh += 1 } }
                            } else { ProgressView() }
                            if let error = state.error { ErrorText(error) }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Close your account?")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { ownerCode.clear(); onDismiss() }.disabled(busy) }
            }
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(busy)
        .loadTask(id: previewRefresh, into: $preview) { try await repo.api.closeAccountPreview() }
        .task(id: retrySeconds) {
            if retrySeconds > 0 { try? await Task.sleep(for: .seconds(retrySeconds)); if !Task.isCancelled { retrySeconds = 0 } }
        }
        .loadTask(id: factorRefresh, into: $totpStatus, inFlight: $factorInFlight) { try await repo.api.twofaStatus() }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: factorInFlight ? nil : totpStatus.value?.enabled)
        .onAppear { active = true }
        .onDisappear { ownerCode.clear(); active = false; password = ""; totpCode = ""; state = CloseAccountChoices() }
        .onChange(of: preview.value) { _, value in
            if !busy, let value { state.receivePreview(value) }
        }
        .onChange(of: ambiguous) { _, ambiguous in
            // A refreshed preview may have arrived during the submitted write. Review it
            // when that write becomes ambiguous too (Android's LaunchedEffect twin).
            if ambiguous, let value = preview.value { state.receivePreview(value) }
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens)
            .receive(on: DispatchQueue.main)) { _ in state.appLocked() }
    }

    @ViewBuilder private var credentials: some View {
        MutedText("Enter your password to close your account, even when your family keeps its data.")
        SecureInput("Your password", text: $password).disabled(busy || ambiguous)
        ReauthPasskeyNote(reauth: reauth)
        SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy || ambiguous)
        if totpStatus.error != nil {
            MutedText("Couldn't check two-factor authentication. Try again.")
            Button("Try again") { factorRefresh += 1 }
        } else if factorInFlight || totpStatus.value == nil { MutedText("Checking two-factor authentication…") }
        else if totpEnabled {
            Field("Authentication code", text: $totpCode).disabled(busy || ambiguous)
            MutedText("Use an authenticator code or an unused recovery code.")
        }
    }

    private func modeButton(_ mode: String, _ label: String, _ description: String) -> some View {
        Button {
            state.selectMode(mode)
            typed = ""
        } label: {
            VStack(alignment: .leading, spacing: 2) {
                Text(label).foregroundStyle(mode == "revoke" ? Color.brandDestructive : Color.brandPrimary)
                MutedText(description)
            }.frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(.bordered)
        .disabled(busy || state.missingOwner(preview.value))
    }
}

// --- Delete family (whole-family erasure) ---------------------------------------------

/// The destruction-summary sentence for the delete-family confirm dialog — a pure function of the
/// erase-preview counts so it is unit-testable without rendering the dialog (no XCUITest harness
/// here). Twin: Android `DeleteFamilyDialog.kt`'s inline `body` construction — keep the wording in
/// step.
func deleteFamilyBodyCopy(_ preview: FamilyErasePreviewOut) -> String {
    var s = "This removes \(preview.members) \(preview.members == 1 ? "person" : "people"), " +
        "\(preview.records) records, \(preview.documents) documents and every share link"
    if preview.shares_revoked > 0 { s += " (\(preview.shares_revoked))" }
    s += ". "
    let otherLogins = preview.logins_affected - 1
    if otherLogins > 0 {
        s += "\(otherLogins) other login\(otherLogins == 1 ? "" : "s") will lose access. "
    }
    s += "It cannot be undone, and support cannot recover it."
    return s
}

func deleteFamilyFailureMessage(_ error: Error) -> String {
    // A passkey prompt that failed sent nothing (security review: passkey-only accounts).
    if let refusal = error as? ReauthPasskeyRefusal { return refusal.message }
    return reauthFactorMessage(error) ?? formWriteFailureMessage(error, "Couldn't confirm whether this family was deleted.")
}

/// Whether the delete-family confirm gate should be enabled — a pure function so the disabled
/// state (typed word + non-blank password) is unit-tested without rendering the dialog.
/// Twin: Android `DeleteFamilyDialog.kt`'s `confirmEnabled` (folded into the shared
/// `ConfirmDialog`'s `confirmEnabled` param there).
func deleteFamilyConfirmEnabled(typed: String, password: String, busy: Bool) -> Bool {
    !busy && typed.trimmingCharacters(in: .whitespaces) == "DELETE" && !password.isEmpty
}

/// Whole-family erasure — owner-only, immediate and irreversible
/// (crypto-shred). Loads the destruction preview first (Tier-0 counts of what goes), then gates
/// the confirm behind password (+TOTP when 2FA is on) and a typed "DELETE" gate. Twin: Android
/// `ui/DeleteFamilyDialog.kt`. Only reached from the "Delete this family" card, itself owner-only
/// (`DataExportScreen`).
struct DeleteFamilyDialog: View {
    @ObservedObject var vm: MainViewModel
    let familyId: String
    let onDismiss: () -> Void
    let onErased: () -> Void

    @State private var preview: FamilyErasePreviewOut?
    @State private var previewFailed = false
    @State private var totpEnabled = false
    /// The 2FA status as read (nil when the read failed), for `passkeyNeededUpFront`.
    @State private var twoFactorEnabled: Bool?
    @UntilLock private var password = ""
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var retries = AuthRetryState()
    @StateObject private var reauth = ReauthPasskeyState()
    @UntilLock private var totpCode = ""
    @State private var typed = ""
    @State private var busy = false
    @State private var error: String?
    @State private var requestId: String?

    private var repo: DossierMDRepository { vm.repo }

    private func loadPreview() async {
        do {
            preview = try await repo.api.familyErasePreview(familyId)
        } catch {
            previewFailed = true
        }
        twoFactorEnabled = (try? await repo.api.twofaStatus())?.enabled
        totpEnabled = twoFactorEnabled ?? false
    }

    private var bodyCopy: String { preview.map(deleteFamilyBodyCopy) ?? "" }

    private var confirmEnabled: Bool {
        requestId == nil && ownerCode.canSubmit(retries, "erase") && deleteFamilyConfirmEnabled(typed: typed, password: password, busy: busy)
    }

    private func confirmErase() {
        guard confirmEnabled else { return }
        busy = true
        error = nil
        Task {
            do {
                let request = FamilyEraseRequest(password: password, totp_code: totpCode.isEmpty ? nil : totpCode, confirm: "DELETE")
                // Security review: a passkey-only account confirms with its passkey too.
                let response = try await reauth.send(repo.api, familyId: familyId) { proof in
                    var sending = request
                    sending.passkey_handle = proof?.handle
                    sending.passkey_assertion = proof?.assertion
                    return try await ownerCode.perform(repo, sending) { body in
                        try await boundedFormWrite { try await repo.api.eraseFamily(familyId, body) }
                    }
                }
                // The server accepted erasure — everything from here is best-effort
                // local cleanup. A hiccup in any of it must never read as "did this actually
                // delete?": a retry would re-POST erase against a family the caller is no longer
                // a member of, which 404s by design (anti-enumeration/IDOR).
                repo.wipeOfflineVault()
                WidgetRefresh.clear()
                try? await vm.adoptErasedFamilySession()
                // TWIN: Android standalone status waits for replacement-session adoption.
                requestId = response.request_id
                busy = false
                // Older servers have no request id. Keep their immediate-dismiss behavior.
                if response.request_id == nil { onErased() }
            } catch is CancellationError { busy = false; return
            } catch {
                retries.record("erase", error)
                busy = false
                self.error = deleteFamilyFailureMessage(error)
            }
        }
    }

    var body: some View {
        if let requestId {
            ErasureStatusDialog(requestId: requestId, pendingTitle: "This family is being deleted",
                                completedTitle: "This family has been deleted", load: repo.rawApi.erasureRequest,
                                onDismiss: { completed in if completed { onErased() } else { onDismiss() } })
        } else {
            NavigationStack {
                ScrollView {
                    ContentColumn {
                        if let preview {
                            VStack(alignment: .leading, spacing: 12) {
                                Text(bodyCopy)
                                MutedText("Consider exporting your data first — Your data → Portable archive.")
                                SecureInput("Password", text: $password)
                                ReauthPasskeyNote(reauth: reauth)
                                SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                                AuthRetryNotice(state: retries, action: "erase")
                                if totpEnabled {
                                    Field("Authenticator code", text: $totpCode, keyboard: .numberPad)
                                }
                                Field("Type DELETE to confirm", text: $typed)
                                if let error { ErrorText(error) }
                            }
                            .padding(16)
                        } else if previewFailed {
                            MutedText("Couldn't load what this would remove. Check your connection and try again.")
                                .padding(16)
                        } else {
                            ProgressView().padding(16)
                        }
                    }
                }
                .background(Color.brandBackground)
                .navigationTitle("Delete this family's record?")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { ownerCode.clear(); onDismiss() }.disabled(busy)
                    }
                    if preview != nil {
                        ToolbarItem(placement: .confirmationAction) {
                            Button(busy ? ErasureCopy.deleting : "Delete everything", role: .destructive) {
                                confirmErase()
                            }
                            .disabled(!confirmEnabled)
                        }
                    }
                }
            }
            .presentationDetents([.medium, .large])
            .interactiveDismissDisabled(busy)
            .task { await loadPreview() }
            .reauthPasskeyUpFront(reauth, me: signedInMe(vm), twoFactorEnabled: twoFactorEnabled)
            .onDisappear { ownerCode.clear(); password = ""; totpCode = "" }
        }
    }
}

// --- Feedback --------------------------------------------------------------------

/// In-app feedback → operator console. Twin of the web FeedbackDialog. Not encrypted (the
/// team reads it), so no PHI should be entered — the copy stays generic.
struct FeedbackDialog: View {
    let repo: DossierMDRepository
    let page: String?
    let onDismiss: () -> Void

    @State private var category = "bug"
    @State private var message = ""
    @State private var busy = false
    @State private var done = false
    @State private var error: String?

    private let categories: [(String, String)] = [
        ("bug", "Bug"), ("idea", "Idea"), ("praise", "Praise"), ("other", "Other"),
    ]

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        if done {
                            MutedText("Your feedback was sent to the team. Thank you!")
                        } else {
                            MutedText("Report a bug, suggest an idea, or tell us what's working.")
                            ChipRow(options: categories, selected: category) { category = $0 }
                            MultilineField("Your message", text: $message)
                            if let error { WriteErrorText(message: error) }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(done ? "Thanks!" : "Send feedback")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if !done {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel", action: onDismiss)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Send") {
                            busy = true
                            error = nil
                            Task {
                                do {
                                    try await repo.api.submitFeedback(
                                        FeedbackCreate(
                                            category: category,
                                            message: message.trimmingCharacters(in: .whitespacesAndNewlines),
                                            page: page
                                        )
                                    )
                                    done = true
                                } catch {
                                    self.error = formWriteFailureMessage(error, "Could not send your feedback. Try again.")
                                }
                                busy = false
                            }
                        }
                        .fontWeight(.semibold)
                        .disabled(message.trimmingCharacters(in: .whitespaces).isEmpty || busy)
                    }
                } else {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Done", action: onDismiss)
                            .fontWeight(.semibold)
                    }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

// --- Intimacy quick-log --------------------------------------------------------------

// TWIN: Android ui/Screens.kt intimacyRefusals. Persistent review stays with its original person.
func intimacyRefusals(_ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String) -> [OfflineQueue.PendingWrite] {
    writes.filter {
        $0.familyId == familyId && $0.kind == "intimacy" && $0.failureStatus != nil &&
            (try? JSONDecoder().decode(IntimacyLogCreate.self, from: Data($0.bodyJson.utf8)))?.member_id == memberId
    }
}

// TWIN: Android ui/Screens.kt refusalToSupersede. The refusal under review, else one for the SAME
// day, so a fresh open that never tapped Review cannot leave the refused copy beside a duplicate.
func refusalToSupersede(_ refusals: [OfflineQueue.PendingWrite], _ receiptKey: String?, _ date: String) -> OfflineQueue.PendingWrite? {
    refusals.first { $0.idempotencyKey == receiptKey } ?? refusals.first {
        (try? JSONDecoder().decode(IntimacyLogCreate.self, from: Data($0.bodyJson.utf8)))?.logged_on == date
    }
}

/// Standalone intimacy quick-log — record sexual activity for a day with no period/cycle
/// context. Twin of the web LogIntimacyDialog; posts only the `sexual_activity` field.
/// Presented by MainShell inside a `.sheet`; dismisses itself via the environment.
struct IntimacyDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    var onViewHistory: (() -> Void)? = nil
    /// The shell's flag when the dialog is retained behind it, so one keyed attempt survives a close.
    var isPresented: Binding<Bool>? = nil

    @Environment(\.dismiss) private var dismiss
    @State private var date = today()
    @State private var choice: String?
    @State private var submit = CreateSubmit()
    @State private var leaving = false
    @StateObject private var captures = PendingCaptures()
    @State private var receipt: CaptureReceipt?

    private func close() { if let isPresented { isPresented.wrappedValue = false } else { dismiss() } }
    /// Neither Cancel nor a swipe abandons a write in flight, and an unresolved one asks first.
    private func leave() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { close() }
    }

    // A quick log through ONE retained keyed attempt: the day and choice
    // freeze once tapped, and Retry resends that exact entry. A reviewed refusal is replaced by this
    // new intent (its own key), never re-keyed. TWIN: Android Screens.kt IntimacyDialog.
    private func log(_ activity: String) {
        guard !submit.editsLocked else { return }
        choice = activity
        let body = IntimacyLogCreate(member_id: memberId, logged_on: date, sexual_activity: activity)
        do { send(try formWriteSnapshot(body, owner: formWriteOwner(repo, familyId, memberId, "intimacy-log"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Couldn't log this. Your day is still here.")) }
    }
    /// The one sender for both choices and Retry (a closure, so its keyed write is this dialog's own).
    private var send: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let superseded = refusalToSupersede(intimacyRefusals(captures.current(repo).writes, familyId, memberId), receipt?.key, date)
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                do {
                    return try await replaceReviewed(repo, superseded) {
                        try await repo.logIntimacy(snapshot.owner.familyId, try snapshot.decoded(IntimacyLogCreate.self), idempotencyKey: snapshot.key)
                    }
                } catch where isCycleDayPrivate(error) {
                    throw LocalWriteRefusal(message: CYCLE_DAY_PRIVATE)
                }
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error)
            // Captured offline: this dialog is a shell overlay with no list behind it to carry the
            // receipt, so it stays open to say where the entry went.
            if let outcome = result.outcome { receipt = CaptureReceipt(key: frozen.key, outcome: outcome) }
        }
    } }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText("Record sexual activity for a day.")
                        MutedText("Saved in Intimacy, and never included in reports or shares.")
                        if let onViewHistory {
                            Button("View intimacy history", action: onViewHistory).disabled(submit.saving)
                        }
                        let current = captures.current(repo).writes
                        let refusals = intimacyRefusals(current, familyId, memberId)
                        let refused = refusalToSupersede(refusals, receipt?.key, date)
                        if let text = receipt?.text(current) { MutedText(text) }
                        ForEach(refusals, id: \.idempotencyKey) { refused in
                            if let draft = try? JSONDecoder().decode(IntimacyLogCreate.self, from: Data(refused.bodyJson.utf8)) {
                                RefusedCaptureReceipt(repo: repo, write: refused, title: "Intimacy refused", noun: "entry",
                                    reviewLabel: "Review entry", onReview: {
                                        guard !submit.editsLocked else { return }
                                        date = draft.logged_on; choice = draft.sexual_activity
                                        receipt = CaptureReceipt(key: refused.idempotencyKey, outcome: .CAPTURED)
                                    })
                                MutedText("Recorded choice: \(draft.sexual_activity ?? "") · \(fmtDate(draft.logged_on))")
                            }
                        }
                        DateField("Date", value: date, max: today()) { date = $0 }
                            .disabled(submit.editsLocked || (receipt != nil && refused == nil))
                        FormActionMessage(error: submit.error,
                            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { send(snapshot) } } : nil,
                            retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                        HStack(spacing: 8) {
                            Button {
                                log("protected")
                            } label: {
                                Text(submit.saving && choice == "protected" ? "Saving…" : "Protected").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.brandProminent)
                            .disabled(submit.editsLocked || (receipt != nil && refused == nil))
                            Button {
                                log("unprotected")
                            } label: {
                                Text(submit.saving && choice == "unprotected" ? "Saving…" : "Unprotected").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            .disabled(submit.editsLocked || (receipt != nil && refused == nil))
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Log intimacy")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(receipt == nil ? "Cancel" : "Done") { receipt == nil ? leave() : close() }.disabled(submit.saving)
                }
            }
        }
        .leaveFormPrompt($leaving, onLeave: close)
        .interactiveDismissDisabled(submit.saving || submit.snapshot != nil)
        .observeCaptures(repo, captures, "\(familyId)|\(memberId)")
        .onChange(of: captures.writes.map(\.idempotencyKey)) { _, _ in
            let current = captures.current(repo)
            if current.ready, let receipt, receipt.outcome != .SYNCED,
               !current.writes.contains(where: { $0.idempotencyKey == receipt.key }) { self.receipt = nil }
        }
        .presentationDetents([.medium, .large])
        // A closed dialog with no retained attempt opens fresh next time; an unresolved one keeps
        // its frozen day and choice (TWIN: Android rememberCreateFormWrite).
        .onChange(of: isPresented?.wrappedValue ?? true) { _, open in
            if !open && submit.snapshot == nil { receipt = nil; choice = nil; date = today() }
        }
        .formPresentation(isPresented)
    }
}
