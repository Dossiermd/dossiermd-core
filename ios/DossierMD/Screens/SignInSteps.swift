import SwiftUI

// The signed-out steps after the sign-in form (`LoginScreen`), one short screen each.
// TWIN: Android ui/SignInSteps.kt (same steps, names and words) + ui/EnvironmentUi.kt `ServerStep`.

enum SignInStep { case form, otherWays, emailCode, phrase, forgot, resetLink, server }

let OTHER_WAYS_TO_SIGN_IN = "Other ways to sign in"
let GET_SIGNIN_CODE = "Get a sign-in code by email"
let SIGNIN_CODE_SENT = "If that email has an account, we've sent a code. It can take a minute to arrive."
let USE_RECOVERY_PHRASE = "Use your recovery phrase"
let USE_SECRET_KEY = "Use a Secret Key"
let PASTE_RESET_LINK = "Paste a reset link"

/// The less common ways in, each opening its own screen.
struct OtherWaysStep: View {
    let onBack: () -> Void
    let onSecretKey: () -> Void
    let onOpen: (SignInStep) -> Void

    var body: some View {
        AuthStep(OTHER_WAYS_TO_SIGN_IN, onBack: onBack) {
            VStack(spacing: 0) {
                choice(GET_SIGNIN_CODE, "Skip the wait after too many tries. You still need your password.") { onOpen(.emailCode) }
                line
                choice(USE_RECOVERY_PHRASE, "Recover your account and choose a new password.") { onOpen(.phrase) }
                    .accessibilityIdentifier("login.phrase-recovery")
                line
                choice(USE_SECRET_KEY, "For accounts that need a 31-character key as well as the password.", action: onSecretKey)
            }
            .background(RoundedRectangle(cornerRadius: 16).fill(Cover.raised))
            .overlay(RoundedRectangle(cornerRadius: 16).stroke(Cover.cream.opacity(0.46), lineWidth: 1))
        }
    }

    private var line: some View { Rectangle().fill(Cover.cream.opacity(0.46)).frame(height: 1) }

    private func choice(_ title: String, _ note: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(title).font(.headline).foregroundStyle(Cover.paper)
                    AuthNote(note)
                }
                .multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Image(systemName: "chevron.forward").foregroundStyle(Cover.muted).accessibilityHidden(true)
            }
            .padding(16)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityHint(note)
    }
}

/// Ask for a sign-in code, then enter it. An accepted code goes back to the form, which asks for the
/// password: the code only lifts a wait.
struct EmailCodeStep: View {
    let repo: DossierMDRepository
    @ObservedObject var state: SigninLinkState
    @Binding var email: String
    let onBack: () -> Void
    @State private var entryOpen = false

    var body: some View {
        AuthRetryScope(state: state.retries) {
            AuthStep(GET_SIGNIN_CODE,
                     intro: "A code lets you sign in without waiting after too many tries. You still need your password.",
                     onBack: onBack) {
                Field("Email", text: $email, keyboard: .emailAddress)
                    .textContentType(.username)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .disabled(state.busy)
                if entryOpen {
                    Field("Sign-in code", text: $state.code)
                        .textInputAutocapitalization(.characters).autocorrectionDisabled()
                        .disabled(state.busy)
                }
                AuthRetryNotice(state: state.retries, action: "request")
                AuthRetryNotice(state: state.retries, action: "exchange")
                // The shared notice names a passkey, which this app's sign-in form doesn't offer.
                if let message = state.message, !state.retries.showsRetry("request"), !state.retries.showsRetry("exchange") {
                    AuthNote(message == EMAIL_LINK_REQUESTED ? SIGNIN_CODE_SENT : message)
                }
                if entryOpen {
                    Button("Continue") { send(exchange: true) }
                        .buttonStyle(CoverButtonStyle())
                        .disabled(blank || state.busy || AuthMessages.normalizeSigninCode(state.code) == nil || !state.retries.canRetry("exchange"))
                    CoverLink("Send a new code") { send(exchange: false) }.disabled(!canSend)
                } else {
                    Button("Send code") { send(exchange: false) }
                        .buttonStyle(CoverButtonStyle())
                        .disabled(!canSend)
                    CoverLink("I already have a code") { entryOpen = true }.disabled(state.busy)
                }
            }
        }
        .onChange(of: state.message) { _, message in
            guard message == EMAIL_LINK_REQUESTED else { return }
            entryOpen = true
            AccessibilityNotification.Announcement(SIGNIN_CODE_SENT).post()
        }
    }

    private var blank: Bool { email.trimmingCharacters(in: .whitespaces).isEmpty }
    private var canSend: Bool { !blank && !state.busy && state.retries.canRetry("request") }

    private func send(exchange: Bool) {
        Task { await state.request(repo, email: email, stage: "primary", exchange: exchange) }
    }
}

/// Recovery with the phrase alone runs on the web app of the chosen server.
struct PhraseStep: View {
    let onBack: () -> Void
    @Environment(\.openURL) private var openURL

    var body: some View {
        AuthStep(USE_RECOVERY_PHRASE,
                 intro: "Your browser opens to recover your account and choose a new password. Then come back here to sign in.",
                 onBack: onBack) {
            Button("Continue in browser") {
                if let url = ApiEnvironment.recoveryUrl(baseUrl: ApiEnvironment.baseUrl()) {
                    openURL(url)
                    onBack()
                }
            }
            .buttonStyle(CoverButtonStyle())
        }
    }
}

/// Ask for a reset link by email. TWIN: Android `ForgotPasswordStep` (deadline copy).
struct ForgotPasswordStep: View {
    let repo: DossierMDRepository
    /// Owned by `LoginScreen`, so leaving this step never forgets a wait.
    @ObservedObject var retry: AuthRetryState
    @Binding var email: String
    let onPasteLink: () -> Void
    let onBack: () -> Void
    @State private var priorCode = ""
    @State private var message: String?
    @State private var sent = false
    @State private var busy = false
    @State private var revision = UUID()

    private var action: String { AuthMessages.resetRequestAction(priorCode) }

    var body: some View {
        AuthStep("Reset your password", intro: "We'll email you a link. Open it on this phone to choose a new password.", onBack: onBack) {
            Field("Email", text: $email, keyboard: .emailAddress)
                .textContentType(.username)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .disabled(busy)
            // A code from an earlier sign-in email gets past a wait, so it is asked for only then.
            if !priorCode.isEmpty || !retry.canRetry("reset") {
                Field("Prior sign-in code (optional)", text: $priorCode)
                    .textInputAutocapitalization(.characters).autocorrectionDisabled()
                    .disabled(busy)
            }
            AuthRetryNotice(state: retry, action: action)
            if sent || !retry.showsRetry(action), let message {
                if sent { AuthNote(message) } else { WriteErrorText(message: message) }
            }
            Button(busy ? "Requesting…" : action == "reset" ? retry.label("reset", "Send reset link") : "Email me a new reset link", action: request)
                .buttonStyle(CoverButtonStyle())
                .disabled(email.trimmingCharacters(in: .whitespaces).isEmpty || busy || !retry.canRetry(action)
                    || (!priorCode.isEmpty && AuthMessages.normalizeSigninCode(priorCode) == nil))
            CoverLink(PASTE_RESET_LINK, action: onPasteLink)
        }
        .onChange(of: email) { _, _ in revision = UUID(); busy = false; priorCode = ""; sent = false; message = nil }
        .onDisappear { revision = UUID(); priorCode = "" }
    }

    private func request() {
        let action = action
        guard !busy, retry.canRetry(action) else { return }
        let started = revision, generation = repo.tokens.displayGeneration()
        let address = email.trimmingCharacters(in: .whitespacesAndNewlines)
        let prior = AuthMessages.normalizeSigninCode(priorCode)
        busy = true
        message = nil; sent = false
        Task {
            defer { if started == revision { busy = false } }
            do {
                try await boundedFormWrite {
                    try await repo.api.requestReset(RequestResetRequest(email: address, prior_signin_code: prior))
                }
                guard revision == started, repo.tokens.displayGeneration() == generation else { return }
                retry.clear(action)
                priorCode = ""; sent = true
                message = "If that email has an account, we've sent a reset link. Open it on this phone to choose a new password."
            } catch {
                guard repo.tokens.displayGeneration() == generation else { return }
                // A wait counts even when the person has left this step meanwhile.
                retry.record(action, error)
                guard revision == started else { return }
                message = authErrorMessage(error) ?? ((error as? URLError)?.code == .timedOut
                    ? "DossierMD didn't answer in time. Try again."
                    : "Couldn't request a reset link. Your details are unchanged. Try again.")
            }
        }
    }
}

/// The link opens the app by itself on DossierMD's own servers; a self-hosted server's link (or a
/// copied one) is pasted here and opens the same screen.
struct ResetLinkStep: View {
    let onBack: () -> Void
    @State private var link = ""
    @State private var error: String?

    var body: some View {
        AuthStep(PASTE_RESET_LINK, intro: "Copy the whole link from the email and paste it here.", onBack: onBack) {
            Field(RECOVERY_RESET_LINK_LABEL, text: $link, keyboard: .URL)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .onChange(of: link) { _, _ in error = nil }
            if let error { WriteErrorText(message: error) }
            Button(RESET_USE_LINK) {
                switch pastedResetLink(link, serverUrl: ApiEnvironment.baseUrl()) {
                case .ready(let link): PendingReset.shared.open(link)
                case .refused(let message): error = message
                }
            }
            .buttonStyle(CoverButtonStyle())
            .disabled(link.trimmingCharacters(in: .whitespaces).isEmpty)
        }
    }
}

/// The step after a correct password on an account with a second factor: a code, or a passkey when
/// that is the account's only factor. TWIN: Android `SecondFactorStep`, web PasskeyFactorStep.tsx.
struct SecondFactorStep: View {
    @EnvironmentObject var vm: MainViewModel
    let onBack: () -> Void
    @State private var code = ""
    @State private var passkeys = StepUpPasskeys()

    private var byPasskey: Bool { vm.twofaChallenge == nil }

    var body: some View {
        AuthRetryScope(state: vm.authRetries) {
            AuthStep("Confirm it's you",
                     intro: byPasskey ? "Confirm it's you with your passkey to finish signing in."
                         : "Enter the 6-digit code from your authenticator app (or a recovery code).",
                     onBack: onBack) {
                if !byPasskey {
                    Field("Authentication code", text: $code, keyboard: .numberPad).textContentType(.oneTimeCode)
                }
                AuthRetryNotice(state: vm.authRetries, action: "factor")
                if !vm.authRetries.showsRetry("factor"), let error = vm.loginError { WriteErrorText(message: error) }
                Button(vm.loggingIn ? "Verifying…" : vm.authRetries.label("factor", byPasskey ? "Use a passkey" : "Verify")) {
                    if byPasskey { vm.completePasskeyFactor(passkeys) } else { vm.verifyTwofa(code) }
                }
                .buttonStyle(CoverButtonStyle())
                .disabled(vm.loggingIn || (!byPasskey && code.isEmpty) || !vm.authRetries.canRetry("factor"))
            }
        }
        .task(id: vm.passkeyChallenge) { if byPasskey, vm.passkeyChallenge != nil { vm.completePasskeyFactor(passkeys) } }
    }
}
