import SwiftUI

// Choose a new password from an opened reset link.
// TWIN: web `pages/ResetPasswordPage.tsx` + `components/OpaqueResetFlow.tsx` +
// `components/PasswordResetOutcome.tsx` ↔ Android `ui/ResetPasswordScreen.kt` (same names and words).

let RESET_TITLE = "Choose a new password"
let RESET_SUBTITLE = "Enter your email and a new password. You'll need your recovery phrase to keep access to your records."
let RESET_PHRASE_HINT = "The 24 words you saved when this family's records were set up, separated by spaces."
let RESET_SOLE_HOLDER_NOTE =
    "You are the only person who can open this family's records, so resetting your password needs your recovery phrase."
let RESET_OPTIONAL_PHRASE_NOTE =
    "Without your recovery phrase you can still reset your password. You will then wait for another owner to share access to this family's records."
let RESET_MEMBER_NOTE =
    "After the reset, a family owner shares access to the records with you again. Until they do, you can sign in but the records stay closed."
let RESET_HELD_NOTE =
    "Your new password does not take effect straight away. We email you, and it starts working after a waiting period, unless you cancel it."
let RESET_HELD_TITLE = "Your password hasn't changed yet"
let RESET_HELD_CANCEL = "We've emailed you about this. If you didn't ask for it, use the link in that email to cancel it."
let RESET_OUTCOME_UNKNOWN =
    "We couldn't confirm the reset. It may already be waiting: check your email for the date it takes effect. Until then your current password works. If no email arrives, request a new link."
let RESET_NO_ANSWER = "DossierMD didn't answer. Nothing was changed. Try again."
/// A login from before the app's kind of password: only the web page can reset it.
let RESET_OPEN_IN_BROWSER = "If you've only just asked for this link, open it in your browser instead. This server may need it opened there."
/// The way back to a waiting recovery starts on the sign-in screen, which a signed-in app hides.
let RESET_RECOVERY_SIGNED_IN =
    "To finish the recovery on this device, sign out, then choose Continue the recovery on the sign-in screen."
/// The sign-in screen's button for a pasted link (phones only: the web opens the link itself).
let RESET_USE_LINK = "Use this link"

func resetHeldBody(_ release: String) -> String {
    "Your new password takes effect on \(release). Your current password keeps working until then."
}
/// A link for the other region: the token is sent to no server until the person moves there.
func resetOtherServer(_ region: String, signedIn: Bool) -> String {
    signedIn
        ? "This reset link is for an account in \(region), and you are signed in somewhere else. Sign out first, then open the link again."
        : "This reset link is for an account in \(region)."
}
func resetUseRegion(_ region: String) -> String { "Continue in \(region)" }
func resetWrongServer(_ host: String) -> String {
    "This reset link is for \(host). Go back to sign in, choose that server, then paste the link again."
}

/// An opened reset link. `env` is the official server the link names; nil for a pasted link, which
/// goes to the server chosen on the sign-in screen. The token stays in memory only.
struct ResetLink: Equatable, CustomStringConvertible {
    let id = UUID()
    let token: String
    let env: ApiEnv?
    var description: String { "ResetLink([redacted])" }
}

/// The reset link being used, held for the process and never saved. TWIN: Android `PendingReset`.
@MainActor final class PendingReset: ObservableObject {
    static let shared = PendingReset()
    @Published private(set) var link: ResetLink?
    /// A reset with the current link is under way, and not over: another opened link does not replace it.
    var started = false

    func open(_ next: ResetLink) {
        if link != nil && started { return }
        started = false
        link = next
    }

    func close() {
        link = nil
        started = false
    }
}

/// The reset link in an address the system handed us, or nil. Checked here again, whatever the
/// association file matched: an official server over https, exactly `/reset#token=…` and nothing
/// else. TWIN: Android `resetLinkFromUrl`, on the vectors in tests/fixtures/reset_links_v1.json.
func resetLinkFromUrl(_ url: String) -> ResetLink? {
    guard let parts = URLComponents(string: url), parts.scheme == "https",
          parts.user == nil, parts.password == nil, parts.port == nil,
          parts.percentEncodedPath == "/reset", parts.percentEncodedQuery == nil,
          let env = ApiEnv.regions.first(where: { $0.presetBaseUrl.flatMap { URLComponents(string: $0)?.host } == parts.host }),
          let fragment = parts.percentEncodedFragment, fragment.hasPrefix("token=") else { return nil }
    let token = String(fragment.dropFirst("token=".count))
    guard token.range(of: "\\A[A-Za-z0-9._~-]{1,2048}\\z", options: .regularExpression) != nil else { return nil }
    return ResetLink(token: token, env: env)
}

/// The host of an address, with its port unless that is https's own.
private func serverOf(_ url: String) -> String? {
    guard let parts = URLComponents(string: url), let host = parts.host?.lowercased(), !host.isEmpty else { return nil }
    guard let port = parts.port, port != 443 else { return host }
    return "\(host):\(port)"
}

/// A link pasted on the sign-in screen: ready to open, or why not. TWIN: Android `pastedResetLink`.
enum PastedResetLink: Equatable {
    case ready(ResetLink)
    case refused(String)
}

/// An official link keeps its region; any other link must name the chosen server (`serverUrl`),
/// because its token goes there. A bare token names no server and goes to the chosen one.
func pastedResetLink(_ text: String, serverUrl: String) -> PastedResetLink {
    let raw = text.trimmingCharacters(in: .whitespacesAndNewlines)
    if let link = resetLinkFromUrl(raw) { return .ready(link) }
    guard let token = resetTokenFromLink(raw) else { return .refused(RECOVERY_RESET_LINK_INVALID) }
    if raw.contains("://") {
        guard let named = serverOf(raw) else { return .refused(RECOVERY_RESET_LINK_INVALID) }
        if named != serverOf(serverUrl) { return .refused(resetWrongServer(named)) }
    }
    return .ready(ResetLink(token: token, env: nil))
}

/// The sentence for a refused step: DossierMD's own words, this device's, else `unknown`.
private func resetErrorMessage(_ error: Error, unknown: String) -> String {
    if error is ServerNeedsNewerAppError { return SERVER_NEEDS_NEWER_APP }
    if let clock = error as? VaultCustody.DeviceClockWrongError { return clock.localizedDescription }
    if let refusal = error as? OpaqueResetRefusal { return refusal.message }
    if let api = error as? ApiError, !outcomeUnknown(error), let detail = api.detail { return detail }
    return unknown
}

/// Two steps: the email and new password start the reset and build a new set of login keys here;
/// then each family's key is recovered with its recovery phrase and wrapped to the new keys. It
/// shows over whatever the app was showing, the app lock included, and uses nothing kept on this
/// device: a reset by link is only staged, so a session here is left exactly as it was.
struct ResetPasswordScreen: View {
    @EnvironmentObject var vm: MainViewModel
    let link: ResetLink
    let onClose: () -> Void

    private enum Outcome { case held(String), changed }

    @State private var email = ""
    @State private var password = ""
    @State private var passwordError: String?
    @State private var ceremony: OpaqueResetCeremony?
    @State private var phrases: [String: String] = [:]
    @State private var noPhrase = false
    @State private var busy = false
    @State private var error: String?
    @State private var openInBrowser = false
    @State private var outcome: Outcome?
    @State private var recovering = false
    @State private var pendingPin: VaultCustody.ServerPinStatus?
    @StateObject private var retry = AuthRetryState()

    private var signedOut: Bool {
        if case .LoggedOut = vm.auth, !vm.locked { return true }
        return false
    }
    private var opening: Bool {
        if case .Loading = vm.auth, !vm.locked, vm.restoreError == nil { return true }
        return false
    }
    private var backLabel: String { signedOut ? "Back to sign in" : "Close" }

    var body: some View {
        if recovering {
            RecoveryEscrowScreen(repo: vm.repo, onClose: onClose, backLabel: backLabel,
                                 note: signedOut ? nil : RESET_RECOVERY_SIGNED_IN)
        } else {
            NavigationStack {
                content
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button(backLabel) { onClose() }.disabled(busy)
                        }
                    }
                    .signInCover()
            }
            .accessibilityIdentifier("reset.screen")
            .serverPinPrompt($pendingPin, onConfirmed: begin, onFailed: { error = $0 })
            // Leaving ends the reset: the keys built for it are dropped, never kept.
            .onDisappear { ceremony?.discard() }
        }
    }

    @ViewBuilder private var content: some View {
        if let outcome {
            switch outcome {
            case .held(let release):
                ScreenColumn(RESET_HELD_TITLE) {
                    MutedText(resetHeldBody(fmtDateTime(release)))
                    MutedText(RESET_HELD_CANCEL)
                }
            case .changed:
                ScreenColumn("Password changed") {
                    MutedText("Your password has been changed. Sign in with your new password.")
                }
            }
        } else if let env = link.env, env != vm.apiEnv {
            // The session may still be opening: decide nothing about servers before it is known.
            if opening {
                CenteredLoader()
            } else {
                ScreenColumn(RESET_TITLE) {
                    MutedText(resetOtherServer(env.label, signedIn: !signedOut))
                    if signedOut {
                        Button(resetUseRegion(env.label)) { vm.switchEnvironment(env) }
                            .buttonStyle(CoverButtonStyle())
                    }
                }
            }
        } else if let ceremony {
            phraseStep(ceremony)
        } else {
            passwordStep
        }
    }

    private var passwordStep: some View {
        ScreenColumn(RESET_TITLE) {
            MutedText(RESET_SUBTITLE)
            Field("Email", text: $email, keyboard: .emailAddress)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .disabled(busy)
            SecureInput("New password", text: $password)
                .textContentType(.newPassword)
                .disabled(busy)
                .accessibilityHint(passwordError ?? AuthMessages.PASSWORD_HINT)
                .onChange(of: password) { _, _ in passwordError = nil }
            if let passwordError { WriteErrorText(message: passwordError) }
            MutedText("Your new password is used on this device only. It is not sent to us.")
            AuthRetryNotice(state: retry, action: "start")
            if !retry.showsRetry("start"), let error { WriteErrorText(message: error) }
            if openInBrowser { MutedText(RESET_OPEN_IN_BROWSER) }
            Button { begin() } label: {
                Text(busy ? "Checking…" : retry.label("start", "Continue")).frame(maxWidth: .infinity)
            }
            .buttonStyle(CoverButtonStyle())
            .disabled(busy || email.trimmingCharacters(in: .whitespaces).isEmpty || password.isEmpty || !retry.canRetry("start"))
            // A new link is asked for on the sign-in screen.
            if error != nil && signedOut { Button(RESET_NEW_LINK) { onClose() }.disabled(busy) }
        }
    }

    private func phraseStep(_ current: OpaqueResetCeremony) -> some View {
        let owned = current.families.filter { $0.recovery_wrapped != nil }
        let soleWithoutPhrase = current.families.contains {
            $0.sole_key_holder && (phrases[$0.family_id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        return ScreenColumn(RESET_TITLE) {
            ForEach(Array(owned.enumerated()), id: \.element.family_id) { index, family in
                MutedText(family.sole_key_holder ? RESET_SOLE_HOLDER_NOTE : RESET_OPTIONAL_PHRASE_NOTE)
                MultilineField(owned.count > 1 ? "Recovery phrase (family \(index + 1) of \(owned.count))" : "Recovery phrase",
                               text: Binding(get: { phrases[family.family_id] ?? "" }, set: { phrases[family.family_id] = $0 }))
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .disabled(busy)
                MutedText(RESET_PHRASE_HINT)
            }
            if owned.count < current.families.count { MutedText(RESET_MEMBER_NOTE) }
            MutedText(RESET_HELD_NOTE)
            AuthRetryNotice(state: retry, action: "finish")
            if !retry.showsRetry("finish"), let error { WriteErrorText(message: error) }
            Button { finish(current) } label: {
                Text(busy ? "Working…" : retry.label("finish", "Reset my password")).frame(maxWidth: .infinity)
            }
            .buttonStyle(CoverButtonStyle())
            .disabled(busy || soleWithoutPhrase || !retry.canRetry("finish"))
            if owned.contains(where: { $0.sole_key_holder || $0.recovery_escrow }) {
                Button(RESET_NO_PHRASE_TITLE) { noPhrase.toggle() }.disabled(busy)
            }
            if noPhrase {
                RecoveryEscrowStartSection(
                    repo: vm.repo, email: email, token: link.token, families: current.families, busy: $busy,
                    onStarted: {
                        // The recovery replaces this reset, of which nothing was sent.
                        current.discard()
                        ceremony = nil
                        phrases = [:]
                        PendingReset.shared.started = false
                        recovering = true
                    },
                    onRequestNewLink: signedOut ? onClose : nil
                )
            }
            Button("Start again") { restart(nil) }.disabled(busy)
        }
    }

    private func restart(_ message: String?) {
        ceremony?.discard()
        ceremony = nil
        phrases = [:]
        noPhrase = false
        error = message
        PendingReset.shared.started = false
    }

    /// Nothing is sent until this server's keys are the pinned ones; a first-use server asks first.
    private func begin() {
        guard !busy, retry.canRetry("start") else { return }
        if let short = newPasswordLengthError(password) { passwordError = short; return }
        busy = true
        PendingReset.shared.started = true
        error = nil
        openInBrowser = false
        passwordError = nil
        let newPassword = password, address = email, token = link.token
        Task { @MainActor in
            defer {
                busy = false
                if ceremony == nil { PendingReset.shared.started = false }
            }
            do {
                let pin = try await boundedFormWrite { [repo = vm.repo] in try await repo.checkServerKeyPin() }
                switch pin {
                case .verified: break
                case .mismatch(let message): error = message; return
                case .needsConfirmation: pendingPin = pin; return
                }
                let next = try await boundedFormWrite(deadline: OfflinePolicy.longRequestDeadline) { [api = vm.repo.rawApi] in
                    try await startOpaqueReset(api: api, email: address, authority: .resetToken(token), newPassword: newPassword)
                }
                retry.clear("start")
                // The new credential is built; the password is not needed again.
                password = ""
                ceremony = next
            } catch is CancellationError {
                return
            } catch {
                if retry.record("start", error) { return }
                self.error = resetErrorMessage(error, unknown: RESET_NO_ANSWER)
                // A server that still has logins only its web page can reset (`tno_mode` compat).
                if (error as? ApiError)?.structuredDetail?["code"] as? String == "reset_unavailable" {
                    openInBrowser = (try? await vm.repo.rawApi.vaultEpoch().tno_mode) == "compat"
                }
            }
        }
    }

    private func finish(_ current: OpaqueResetCeremony) {
        guard !busy, retry.canRetry("finish") else { return }
        busy = true
        error = nil
        let typed = phrases
        Task { @MainActor in
            defer { busy = false }
            do {
                let out = try await boundedFormWrite(deadline: OfflinePolicy.longRequestDeadline) {
                    try await current.finish(phrases: typed)
                }
                phrases = [:]
                ceremony = nil
                PendingReset.shared.started = false
                outcome = out.held ? .held(out.release_at ?? "") : .changed
            } catch is CancellationError {
                return
            } catch {
                if retry.record("finish", error) { return }
                let message = resetErrorMessage(error, unknown: RESET_OUTCOME_UNKNOWN)
                let code = (error as? ApiError)?.structuredDetail?["code"] as? String
                // A reset that can no longer finish goes back to the first step with the reason.
                if code == "stale_credential_version" || code == "reset_unavailable" { restart(message) } else { self.error = message }
            }
        }
    }
}
