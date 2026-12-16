import SwiftUI

// The 72-hour recovery on the device that started it. Rules and copy: `UI/RecoveryEscrow.swift`;
// the device record and the finish: `Data/RecoveryEscrowDevice.swift`.
// TWIN: web `pages/RecoveryEscrowPage.tsx` (none / waiting / ready / closed, test ids
// `recovery.*`), `components/RecoveryWaitingNotice.tsx` (`recovery.signin`) and the start offer in
// `components/OpaqueResetFlow.tsx` (`recovery.start`) ↔ Android `ui/RecoveryEscrow.kt`.

/// The line a failed recovery call shows. TWIN: web `RecoveryEscrowPage.tsx` `escrowError`
/// (a typed refusal's copy; this device's own sentence; DossierMD's own answer; else the
/// finish may have happened, so the person is told how to check).
func recoveryEscrowErrorMessage(_ error: Error) -> String {
    if let refusal = recoveryEscrowRefusal(error) { return refusal.message }
    if error is ServerNeedsNewerAppError { return SERVER_NEEDS_NEWER_APP }
    if error is RecoveryStartUnconfirmed { return RECOVERY_ESCROW_COPY.start_unconfirmed }
    // The released key failed the family's check: no phrase was typed, so not the phrase's copy.
    if let refusal = error as? OpaqueResetRefusal, refusal.message == RECOVERY_PHRASE_MISMATCH {
        return RECOVERY_ESCROW_COPY.error_key_mismatch
    }
    if let refusal = error as? OpaqueResetRefusal { return refusal.message }
    if error is RecoveryStorageUnavailable { return RECOVERY_ESCROW_COPY.error_storage }
    if let api = error as? ApiError, !outcomeUnknown(error), let detail = api.detail { return detail }
    return "We couldn't confirm the change. Try signing in with your new password. If that doesn't work, try recovering again."
}

/// TWIN: web `OpaqueResetFlow.tsx` `RESET_NEW_LINK`.
let RESET_NEW_LINK = "Request a new reset link"
/// The web's "I don't have my recovery phrase" toggle and its explanation (web `OpaqueResetFlow.tsx`).
/// TWIN: Android `ui/RecoveryEscrowScreen.kt`, same names and words.
let RESET_NO_PHRASE_TITLE = "I don't have my recovery phrase"
let RESET_NO_PHRASE_BODY =
    "Without the phrase, the only way back into records that nobody else can open is the 72-hour recovery. Nothing has been changed: your current password and your records are as they were."
let RECOVERY_RESET_LINK_LABEL = "Reset link from the email"
let RECOVERY_RESET_LINK_INVALID = "Paste the whole reset link from the email."
/// TWIN: web `opaqueAccount.ts` `newPasswordLengthError` (the server cannot see this password).
func newPasswordLengthError(_ password: String) -> String? {
    let count = password.utf16.count
    return count < 12 || count > 256 ? AuthMessages.PASSWORD_LENGTH_MESSAGE : nil
}

/// "A 72-hour recovery is waiting on this device." with the way back to it, on the sign-in
/// screen. Shows only when this device holds a request. TWIN: web `RecoveryWaitingNotice`.
struct RecoveryWaitingNotice: View {
    let onContinue: () -> Void
    @State private var waiting = false

    var body: some View {
        Group {
            if waiting {
                VStack(spacing: 4) {
                    Text(RECOVERY_ESCROW_COPY.signin_waiting)
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                    Button(RECOVERY_ESCROW_COPY.signin_continue, action: onContinue)
                        .font(.footnote.weight(.medium))
                }
                .multilineTextAlignment(.center)
                .frame(maxWidth: .infinity)
                .padding(12)
                .background(RoundedRectangle(cornerRadius: 10).fill(Color.brandMuted.opacity(0.5)))
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("recovery.signin")
            }
        }
        .onAppear { waiting = RecoveryEscrowDevice.loadRecoveryRequest() != nil }
    }
}

/// The 72-hour recovery screen (web `/recovery`). It reads the request kept on this device, so it
/// survives the app being closed: waiting until the release time, then a new password to finish.
/// It never shows a request it does not hold, and only the server decides that the wait is over
/// (a release before it answers 425 and the screen keeps waiting). Presented from the sign-in
/// screen; `onClose` returns there.
struct RecoveryEscrowScreen: View {
    let repo: DossierMDRepository
    let onClose: () -> Void

    private enum ViewState: Equatable {
        case loading, nothing, closed, done
        case request(RecoveryRequest)
    }

    /// How often the waiting screen re-reads the clock (the label counts minutes at its finest).
    private static let tickSeconds: UInt64 = 30

    @State private var screen: ViewState = .loading
    @State private var nowMs = RecoveryEscrowScreen.clockMs()
    @State private var password = ""
    @State private var passwordError: String?
    @State private var error: String?
    @State private var busy = false
    @State private var forgetOpen = false
    @State private var helpOpen = false
    @State private var pendingPin: VaultCustody.ServerPinStatus?
    /// A start whose answer never came back left its device key here (shown on the empty screen).
    @State private var unconfirmed = false
    @StateObject private var retry = AuthRetryState()

    private static func clockMs() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }

    private var waitingRequest: RecoveryRequest? {
        if case .request(let request) = screen, recoveryEscrowPhase(request.releaseAt, nowMs) == .waiting { return request }
        return nil
    }

    var body: some View {
        NavigationStack {
            content
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Back to sign in") { password = ""; onClose() }.disabled(busy)
                    }
                }
        }
        .onAppear {
            if case .loading = screen {
                if let request = RecoveryEscrowDevice.loadRecoveryRequest() {
                    screen = .request(request)
                } else {
                    screen = .nothing
                }
                unconfirmed = RecoveryEscrowDevice.hasUnconfirmedStart()
            }
        }
        .task(id: waitingRequest?.holdId) {
            guard waitingRequest != nil else { return }
            while !Task.isCancelled {
                do { try await Task.sleep(nanoseconds: Self.tickSeconds * 1_000_000_000) } catch { return }
                nowMs = Self.clockMs()
            }
        }
        .alert(RECOVERY_ESCROW_COPY.forget_button, isPresented: $forgetOpen) {
            Button(RECOVERY_ESCROW_COPY.forget_confirm_button, role: .destructive) { forget() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(RECOVERY_ESCROW_COPY.forget_confirm)
        }
        .alert(ServerKeyPromptCopy.TITLE, isPresented: Binding(
            get: { pendingPin != nil }, set: { if !$0 { pendingPin = nil } }
        )) {
            Button("Trust and continue") { confirmPin() }
            Button("Cancel", role: .cancel) { pendingPin = nil }
        } message: {
            if case .needsConfirmation(let origin, let fingerprint, _, _, let reason) = pendingPin {
                Text(MainViewModel.serverKeyPromptMessage(origin: origin, fingerprint: fingerprint, reason: reason))
            }
        }
        .sheet(isPresented: $helpOpen) {
            NavigationStack {
                HelpScreen(onNavigate: { _ in helpOpen = false }, initialSlug: "recovery-and-access")
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) { Button("Done") { helpOpen = false } }
                    }
            }
        }
    }

    @ViewBuilder private var content: some View {
        switch screen {
        case .loading:
            ScreenColumn(RECOVERY_ESCROW_COPY.page_title) { ProgressView() }
        case .nothing, .closed:
            let none = screen == .nothing
            ScreenColumn(none ? RECOVERY_ESCROW_COPY.none_title : RECOVERY_ESCROW_COPY.closed_title) {
                VStack(alignment: .leading, spacing: 8) {
                    MutedText(none ? RECOVERY_ESCROW_COPY.none_body : RECOVERY_ESCROW_COPY.closed_body)
                    if none && unconfirmed {
                        MutedText(RECOVERY_ESCROW_COPY.start_unconfirmed)
                            .accessibilityIdentifier("recovery.unconfirmed")
                    }
                    // A new reset link is requested from the sign-in screen (its "Email me a new
                    // reset link"); web links to /forgot.
                    Button(RESET_NEW_LINK) { onClose() }
                    Button(RECOVERY_ESCROW_COPY.help_link) { helpOpen = true }
                }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier(none ? "recovery.none" : "recovery.closed")
            }
        case .done:
            // TWIN: web `PasswordResetOutcome` with no hold.
            ScreenColumn("Password changed") {
                MutedText("Your password has been changed. Sign in with your new password.")
                Button("Sign in") { onClose() }.buttonStyle(.borderedProminent)
            }
        case .request(let request):
            if recoveryEscrowPhase(request.releaseAt, nowMs) == .waiting {
                waiting(request)
            } else {
                ready
            }
        }
    }

    private func releaseLabel(_ request: RecoveryRequest) -> String {
        fmtInstant(Int64(request.releaseAt) * 1000)
    }

    private func waiting(_ request: RecoveryRequest) -> some View {
        ScreenColumn(RECOVERY_ESCROW_COPY.waiting_title) {
            MutedText(withRelease(RECOVERY_ESCROW_COPY.waiting_body, releaseLabel(request)))
            SectionCard {
                VStack(alignment: .leading, spacing: 12) {
                    Text(timeRemainingLabel(remainingSeconds(request.releaseAt, nowMs)))
                        .font(.headline)
                        .accessibilityAddTraits(.updatesFrequently)
                    MutedText(RECOVERY_ESCROW_COPY.waiting_keep_browser)
                    MutedText(RECOVERY_ESCROW_COPY.waiting_cancel_note)
                    AuthRetryNotice(state: retry, action: "check")
                    if !retry.showsRetry("check"), let error { WriteErrorText(message: error) }
                    Button {
                        check(request)
                    } label: {
                        HStack {
                            if busy { ProgressView().accessibilityHidden(true) }
                            Text(retry.label("check", RECOVERY_ESCROW_COPY.check_button))
                        }
                    }
                    .buttonStyle(.bordered)
                    .disabled(busy || !retry.canRetry("check"))
                    forgetButton
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("recovery.waiting")
        }
    }

    private var forgetButton: some View {
        Button(RECOVERY_ESCROW_COPY.forget_button) { forgetOpen = true }
            .disabled(busy)
    }

    private var ready: some View {
        ScreenColumn(RECOVERY_ESCROW_COPY.ready_title) {
            MutedText(RECOVERY_ESCROW_COPY.ready_body)
            SectionCard {
                VStack(alignment: .leading, spacing: 12) {
                    SecureInput("New password", text: $password)
                        .textContentType(.newPassword)
                        .accessibilityHint(passwordError ?? AuthMessages.PASSWORD_HINT)
                        .onChange(of: password) { _, _ in passwordError = nil }
                    if let passwordError { WriteErrorText(message: passwordError) }
                    MutedText("Your new password is used on this device only. It is not sent to us.")
                    MutedText(RECOVERY_ESCROW_COPY.ready_effect)
                    MutedText(RECOVERY_ESCROW_COPY.ready_retry_note)
                    AuthRetryNotice(state: retry, action: "finish")
                    if !retry.showsRetry("finish"), let error { WriteErrorText(message: error) }
                    Button {
                        finish()
                    } label: {
                        HStack {
                            if busy { ProgressView().tint(Color.brandPrimaryFg).accessibilityHidden(true) }
                            Text(retry.label("finish", RECOVERY_ESCROW_COPY.finish_button))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(busy || !retry.canRetry("finish"))
                    forgetButton
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("recovery.ready")
        }
    }

    private func setReleaseAt(_ releaseAt: Int) {
        nowMs = Self.clockMs()
        if case .request(let request) = screen {
            screen = .request(RecoveryRequest(email: request.email, userId: request.userId, holdId: request.holdId,
                                            releaseAt: releaseAt, startedAt: request.startedAt))
        }
    }

    private func check(_ request: RecoveryRequest) {
        guard !busy, retry.canRetry("check") else { return }
        busy = true
        error = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                let answer = try await boundedFormWrite { [api = repo.rawApi] in
                    try await RecoveryEscrowDevice.checkRecoveryEscrow(api: api, request)
                }
                retry.clear("check")
                switch answer {
                case .closed: screen = .closed
                case .waiting(let at): setReleaseAt(at)
                // Released early (this device's clock was behind): the release time has passed.
                case .ready: setReleaseAt(Int(Date().timeIntervalSince1970))
                }
            } catch is CancellationError {
                return
            } catch {
                if !retry.record("check", error) { self.error = recoveryEscrowErrorMessage(error) }
            }
        }
    }

    /// The finish sends nothing until this server's keys are the pinned ones (web
    /// `startOpaqueReset` → `verifyServerKeys`); a first-use server asks first.
    private func finish() {
        guard !busy, retry.canRetry("finish") else { return }
        if let short = newPasswordLengthError(password) { passwordError = short; return }
        busy = true
        error = nil
        passwordError = nil
        let newPassword = password
        Task { @MainActor in
            defer { busy = false }
            do {
                let pin = try await boundedFormWrite { [repo] in try await repo.checkServerKeyPin() }
                switch pin {
                case .verified: break
                case .mismatch(let message): error = message; return
                case .needsConfirmation: pendingPin = pin; return
                }
                _ = try await boundedFormWrite(deadline: OfflinePolicy.longRequestDeadline) { [api = repo.rawApi] in
                    try await RecoveryEscrowDevice.finishRecoveryEscrow(api: api, newPassword: newPassword)
                }
                retry.clear("finish")
                password = ""
                screen = .done
            } catch is CancellationError {
                return
            } catch {
                if retry.record("finish", error) { return }
                if let refusal = recoveryEscrowRefusal(error) {
                    if refusal.outcome == .closed { password = ""; screen = .closed; return }
                    if refusal.outcome == .wait, let api = error as? ApiError,
                       let at = pendingReleaseAt(api.structuredDetail) { setReleaseAt(at) }
                }
                self.error = recoveryEscrowErrorMessage(error)
            }
        }
    }

    private func confirmPin() {
        guard case .needsConfirmation(let origin, _, let issuerPublicKey, let recoverySha256Hex, _) = pendingPin else { return }
        pendingPin = nil
        do {
            try VaultCustody.confirmServerKeyPin(origin: origin, issuerPublicKey: issuerPublicKey,
                                                 recoverySha256Hex: recoverySha256Hex)
            finish()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func forget() {
        RecoveryEscrowDevice.forgetRecoveryRequest()
        unconfirmed = RecoveryEscrowDevice.hasUnconfirmedStart()
        forgetOpen = false
        password = ""
        error = nil
        screen = .nothing
    }
}

/// Start a 72-hour recovery from an opened reset link (web: the `recovery.start` block inside the
/// reset form; Android `RecoveryStartSection`). iOS has no reset-link screen (reset links open on
/// the web), so the person pastes the link from the email here. A successful start spends the
/// link; a refused one leaves it usable. Offered unless the server says it doesn't run the
/// recovery (web `escrowServer !== false`): the per-family answer only comes with a reset ceremony.
struct RecoveryEscrowStartSection: View {
    let repo: DossierMDRepository
    let initialEmail: String
    let onStarted: () -> Void
    let onRequestNewLink: () -> Void

    @State private var email = ""
    @State private var link = ""
    @State private var busy = false
    @State private var error: String?
    @State private var newLink = false
    @State private var helpOpen = false
    /// Unknown (nil) until read; unknown does not hide the offer.
    @State private var serverEnabled: Bool?
    @StateObject private var retry = AuthRetryState()

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            MutedText(RESET_NO_PHRASE_BODY)
            if serverEnabled != false {
                VStack(alignment: .leading, spacing: 8) {
                    Text(RECOVERY_ESCROW_COPY.start_title).font(.subheadline.weight(.semibold))
                    MutedText(RECOVERY_ESCROW_COPY.entry_body)
                    ForEach(RECOVERY_ESCROW_COPY.start_points, id: \.self) { point in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text("\u{2022}").accessibilityHidden(true)
                            MutedText(point)
                        }
                    }
                    Field("Email", text: $email, keyboard: .emailAddress)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .disabled(busy)
                    Field(RECOVERY_RESET_LINK_LABEL, text: $link, keyboard: .URL)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .disabled(busy)
                    AuthRetryNotice(state: retry, action: "escrow")
                    if !retry.showsRetry("escrow"), let error { WriteErrorText(message: error) }
                    if newLink {
                        Button(RESET_NEW_LINK) { link = ""; newLink = false; error = nil; onRequestNewLink() }
                    }
                    Button {
                        start()
                    } label: {
                        HStack {
                            if busy { ProgressView().accessibilityHidden(true) }
                            Text(busy ? "Starting…" : retry.label("escrow", RECOVERY_ESCROW_COPY.start_button))
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(busy || email.trimmingCharacters(in: .whitespaces).isEmpty
                        || link.trimmingCharacters(in: .whitespaces).isEmpty || !retry.canRetry("escrow"))
                }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("recovery.start")
            } else {
                MutedText(RECOVERY_ESCROW_COPY.start_unavailable)
            }
            Button(RECOVERY_ESCROW_COPY.help_link) { helpOpen = true }
        }
        .onAppear { if email.isEmpty { email = initialEmail } }
        .onChange(of: email) { _, _ in error = nil }
        .onChange(of: link) { _, _ in error = nil; newLink = false }
        .task {
            serverEnabled = try? await repo.rawApi.vaultEpoch().recovery_escrow_enabled
        }
        .sheet(isPresented: $helpOpen) {
            NavigationStack {
                HelpScreen(onNavigate: { _ in helpOpen = false }, initialSlug: "recovery-and-access")
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) { Button("Done") { helpOpen = false } }
                    }
            }
        }
    }

    private func start() {
        guard !busy, retry.canRetry("escrow") else { return }
        guard let token = resetTokenFromLink(link) else {
            error = RECOVERY_RESET_LINK_INVALID
            return
        }
        busy = true
        error = nil
        newLink = false
        let address = email
        Task { @MainActor in
            defer { busy = false }
            do {
                _ = try await boundedFormWrite { [api = repo.rawApi] in
                    try await RecoveryEscrowDevice.startRecoveryEscrow(api: api, email: address, resetToken: token)
                }
                retry.clear("escrow")
                link = ""
                onStarted()
            } catch let unconfirmedStart as RecoveryStartUnconfirmed {
                // The server may have opened a hold: say so, keep the device key, and offer a new
                // link (the retry reuses the same key).
                _ = retry.record("escrow", unconfirmedStart.underlying)
                newLink = true
                self.error = recoveryEscrowErrorMessage(unconfirmedStart)
            } catch is CancellationError {
                return
            } catch {
                if retry.record("escrow", error) { return }
                if (error as? URLError)?.code == .timedOut {
                    // The form's deadline ended the wait: the start may still have landed.
                    newLink = true
                    self.error = RECOVERY_ESCROW_COPY.start_unconfirmed
                    return
                }
                newLink = recoveryEscrowRefusal(error)?.outcome == .new_link
                self.error = recoveryEscrowErrorMessage(error)
            }
        }
    }
}
