import SwiftUI

// Port of android ui/AppRoot.kt — the root that layers theme → lock gate →
// auth switch → main shell, plus the login / lock screens and the one-time
// medical disclaimer gate.

struct AppRoot: View {
    @EnvironmentObject var vm: MainViewModel
    @State private var unreachableSignOut = false
    @ObservedObject private var clientUpgrade = ClientUpgradeState.shared
    @Environment(\.scenePhase) private var scenePhase

    /// Signed out: there is no offline copy to view, so the blocking screen comes back.
    private var signedOut: Bool {
        if case .LoggedOut = vm.auth, !vm.locked { return true }
        return false
    }

    private var showsShell: Bool {
        guard case .LoggedIn = vm.auth else { return false }
        return !vm.locked || vm.keepsShellBehindLock
    }

    var body: some View {
        ZStack {
            // A themed surface behind everything so the login / lock / loading screens
            // paint the app's background colour.
            Color.brandBackground.ignoresSafeArea()
            // While the lock covers the signed-in screens, its own window shows the gates and the
            // lock screen (App/AppLockCover.swift), and MainShell stays at this one place in the
            // tree: that is what brings the person back to the page and the text they left.
            AppGates(open: vm.lockedOverShell, signedOut: signedOut) {
                if vm.locked && !vm.keepsShellBehindLock {
                    if !vm.lockedOverShell { LockScreen() }
                } else {
                    switch vm.auth {
                    case .Loading:
                        // A cold start that couldn't reach the server AND has no offline snapshot to
                        // open instead: say so and offer a retry. Nothing has been signed out.
                        if let message = vm.restoreError {
                            UnreachableScreen(
                                message: message,
                                onRetry: { vm.retryRestore() },
                                onSignOut: { unreachableSignOut = true },
                                onReauthenticate: vm.refreshSignInRequired ? { vm.reauthenticate() } : nil
                            )
                            .signOutConfirm($unreachableSignOut, keepsEntries: { vm.repo.keepsEntriesWhenAbandoned() }) { vm.signOutUnreachable() }
                        } else {
                            CenteredLoader()
                        }
                    case .LoggedOut:
                        if vm.signupOpen { SignUpScreen() } else { LoginScreen() }
                    case .LoggedIn(let session):
                        MainShell(session: session)
                            // One-time "informational only, not medical advice" gate, over
                            // everything until acknowledged (recorded server-side, so it
                            // never reappears). App Store guideline 1.4.1 posture.
                            .overlay {
                                if session.me.disclaimer_acknowledged_at == nil {
                                    DisclaimerGate()
                                }
                            }
                    }
                }
            }
        }
        .background { AppLockCover(vm: vm, showsShell: showsShell) }
        .overlay { LeaveFamilyResultHost(vm: vm) }
        // The minimum-version check: once at launch and on each return to the foreground, in the
        // background. Any failure does nothing, and nothing waits on it.
        // A session that ended while its offline copy was on screen leaves the mode.
        .onChange(of: signedOut) { _, out in
            if out { clientUpgrade.leaveOffline() }
        }
        .task(id: scenePhase == .active) {
            guard scenePhase == .active else { return }
            await clientUpgrade.checkAtStart { [repo = vm.repo] in await repo.checkClientPolicy() }
        }
        .alert(
            ServerKeyPromptCopy.TITLE,
            isPresented: Binding(
                get: { vm.pendingServerKeyConfirmation != nil },
                set: { if !$0 { vm.cancelPendingServerKeyPin() } }
            ),
            presenting: vm.pendingServerKeyConfirmation
        ) { _ in
            Button("Trust and continue") { vm.confirmPendingServerKeyPin() }
            Button("Cancel", role: .cancel) { vm.cancelPendingServerKeyPin() }
        } message: { pending in
            Text(MainViewModel.serverKeyPromptMessage(origin: pending.origin, fingerprint: pending.fingerprint,
                                                      reason: pending.reason))
        }
        .dossierMDTheme(mode: vm.themeMode, accent: vm.accent, highContrast: vm.highContrast)
    }
}

/// What stands in front of the whole app, the lock included. `open` lets the content through whatever
/// they say: the lock window shows them then.
struct AppGates<Content: View>: View {
    var open = false
    var signedOut = false
    @ViewBuilder let content: Content
    @EnvironmentObject var vm: MainViewModel
    @ObservedObject private var clientUpgrade = ClientUpgradeState.shared
    @ObservedObject private var pendingReset = PendingReset.shared

    var body: some View {
        if !open && (clientUpgrade.blocksApp || (clientUpgrade.required && signedOut)) {
            // ADR-0062: this build is below the server's minimum version. Shown INSTEAD of
            // everything else; the session, vault and queued entries are untouched.
            // "View offline copy" falls through to the tree below, so the lock screen and
            // the session checks still come first.
            UpdateRequiredScreen(canViewOffline: vm.repo.canViewOfflineCopy()) { [repo = vm.repo] in
                await repo.checkClientPolicy()
            }
        } else if !open, let link = pendingReset.link {
            // An opened reset link covers the app, the lock included: it reads nothing kept here.
            ResetPasswordScreen(link: link, onClose: { pendingReset.close() }).id(link.id)
        } else {
            content
        }
    }
}

/// One-time, non-dismissible "informational only — not medical advice / not a medical
/// device" acknowledgment, shown over the app on first authenticated load until accepted.
/// The acceptance is recorded server-side (User.disclaimer_acknowledged_at) so it never
/// reappears across devices. Twin of the web `DisclaimerGate`.
struct DisclaimerGate: View {
    @EnvironmentObject var vm: MainViewModel
    @ObservedObject private var offlineState = OfflineState.shared
    @State private var agreed = false
    @State private var saving = false
    /// Why the last acknowledgement did not land. The button stays enabled, so it is the Retry.
    @State private var failed: String?
    @State private var signOutAsked = false

    var body: some View {
        ZStack {
            Color.black.opacity(0.5).ignoresSafeArea()
            VStack(alignment: .leading, spacing: 16) {
                Text("Before you start")
                    .font(.title3.weight(.semibold))
                Text(
                    "DossierMD is a personal health record-keeping tool. It is not a medical " +
                    "device and does not provide medical advice, diagnosis, or treatment. " +
                    "Reference ranges, categories, risk indicators, and screening scores are " +
                    "informational only and are not a substitute for professional care. Always " +
                    "consult a qualified healthcare professional for any medical decision, and " +
                    "contact your local emergency number in an emergency."
                )
                .font(.subheadline)
                Toggle(isOn: $agreed) {
                    Text(
                        "I understand DossierMD does not provide medical advice and is not a " +
                        "substitute for professional care."
                    )
                    .font(.footnote)
                }
                .toggleStyle(CheckboxToggleStyle())
                .disabled(saving)
                if offlineState.offline {
                    Text(
                        "You're offline. Recording this needs a connection, so it will not go " +
                        "through until you are back on. You can sign out instead."
                    )
                    .font(.subheadline)
                }
                if let failed { WriteErrorText(message: failed) }
                // Only a SERVER receipt closes the gate, so a swallowed or unbounded PATCH left a new
                // user behind a disabled button with no way out. Bounded, said
                // when it fails, and `saving` always resets. Twin: Android ui/DisclaimerGate.kt.
                Button {
                    saving = true
                    failed = nil
                    Task {
                        defer { saving = false }
                        do {
                            try await boundedFormWrite { [repo = vm.repo] in
                                _ = try await repo.api.updateProfile(ProfileUpdate(acknowledge_disclaimer: true))
                            }
                            vm.reloadSession()
                        } catch {
                            failed = "Your acknowledgement could not be confirmed. " +
                                formWriteFailureMessage(error, "Could not save your acknowledgement. Please try again.")
                        }
                    }
                } label: {
                    Text(saving ? "Saving…" : "I understand — continue")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(!agreed || saving)
                Button("Sign out") { signOutAsked = true }
                    .frame(maxWidth: .infinity)
                    .disabled(saving)
            }
            .padding(24)
            .background(Color.brandCard, in: RoundedRectangle(cornerRadius: 18))
            .frame(maxWidth: 480)
            .padding(24)
        }
        .signOutConfirm($signOutAsked) { vm.logout() }
    }
}

/// The gate shown over everything when `MainViewModel.locked`. PIN lock (with duress)
/// and biometric lock are mutually exclusive.
struct LockScreen: View {
    @EnvironmentObject var vm: MainViewModel

    var body: some View {
        if vm.pinLockEnabled {
            PinLockScreen()
        } else {
            BiometricLockScreen()
        }
    }
}

struct BiometricLockScreen: View {
    @EnvironmentObject var vm: MainViewModel
    @State private var confirmPassword = false
    /// The unsent entries the password confirm would delete, read when it is asked for.
    @State private var unsent: String?

    var body: some View {
        VStack(spacing: 16) {
            ZStack {
                Circle()
                    .fill(toneTint(.TEAL))
                    .frame(width: 72, height: 72)
                Image(systemName: "faceid")
                    .font(.system(size: 34))
                    .foregroundStyle(Color.brandPrimary)
            }
            .accessibilityHidden(true)
            Text("DossierMD is locked")
                .font(.title2.weight(.semibold))
                .fontDesign(.serif)
            Text("Unlock with Face ID or Touch ID to continue.")
                .font(.subheadline)
                .foregroundStyle(Color.brandMutedFg)
            if let error = vm.lockError {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Color.brandDestructive)
            }
            // Without this the post-Face-ID session restore looked identical to "nothing
            // happened" — a static screen with a dead button.
            UnlockProgress(unlocking: vm.unlocking)
            Button("Unlock") { vm.unlock() }
                .buttonStyle(.borderedProminent)
                .disabled(vm.unlocking)
            Button("Use password instead") {
                Task {
                    unsent = await vm.signOutQueueLine()
                    confirmPassword = true
                }
            }
        }
        .padding(32)
        // Auto-trigger the prompt once when the lock screen is in front (a cancel doesn't
        // re-prompt — the user taps Unlock to retry). An instant lock shows this screen while the app
        // is still in the background, where Face ID can't ask.
        .task(id: vm.foreground) {
            guard vm.foreground, (try? await Task.sleep(nanoseconds: 250_000_000)) != nil else { return }
            if vm.locked, !vm.unlocking { vm.unlock() }
        }
        .alert("Sign in with password?", isPresented: $confirmPassword) {
            Button("Sign out", role: .destructive) { vm.signInWithPassword() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(passwordConfirmMessage)
        }
    }

    /// The password confirm's message, plus what it would delete. Twin: Android
    /// AuthScreens.kt's lock-screen password confirm.
    private var passwordConfirmMessage: String {
        let message = "This turns off biometric unlock, signs you out, and deletes the offline copy " +
            "on this device. Your data stays safe on the server — but you'll need a " +
            "connection to sign back in."
        guard let unsent else { return message }
        return message + "\n\n" + unsent
    }
}

/// The one "working on it" affordance both lock screens use while the session is being restored.
/// Bounded by `OfflinePolicy.sessionDeadline`, after which the app opens from the offline vault —
/// so this is a short wait, never the old open-ended freeze. Twin: Android `UnlockProgress`.
struct UnlockProgress: View {
    let unlocking: Bool

    var body: some View {
        if unlocking {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("Connecting…")
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
            }
        }
    }
}

/// Shown when the app can't reach DossierMD on a cold start and has no offline snapshot to open
/// instead. Retry is the primary action — offline, a signed-out user is stuck — but sign-out has
/// to stay reachable, or a session pointed at a host that is permanently gone is a dead end.
/// Twin: Android `UnreachableScreen`.
struct UnreachableScreen: View {
    let message: String
    let onRetry: () -> Void
    let onSignOut: () -> Void
    var onReauthenticate: (() -> Void)? = nil

    var body: some View {
        VStack(spacing: 16) {
            ZStack {
                Circle()
                    .fill(toneTint(.TEAL))
                    .frame(width: 72, height: 72)
                Image(systemName: "icloud.slash")
                    .font(.system(size: 34))
                    .foregroundStyle(Color.brandPrimary)
            }
            .accessibilityHidden(true)
            Text("Can't connect")
                .font(.title2.weight(.semibold))
                .fontDesign(.serif)
            Text(message)
                .font(.subheadline)
                .foregroundStyle(Color.brandMutedFg)
                .multilineTextAlignment(.center)
            if let onReauthenticate {
                Button("Sign in again", action: onReauthenticate).buttonStyle(.borderedProminent)
            } else {
                Button("Try again", action: onRetry).buttonStyle(.borderedProminent)
            }
            Button("Sign out", action: onSignOut)
        }
        .padding(32)
    }
}

/// The ONE confirmation every voluntary sign-out goes through: signing out
/// wipes the vault, and the offline write queue lives under it, so entries captured offline went
/// with it without a count or a question. The count is read when the sign-out is asked for (never a
/// stale one from when the screen appeared), and the dialog shows ONLY when something would be lost:
/// with an empty queue sign-out stays one tap. Twin: Android `SignOutConfirmDialog` (AuthScreens.kt).
struct SignOutConfirm: ViewModifier {
    @EnvironmentObject var vm: MainViewModel
    @Binding var asked: Bool
    /// This sign-out holds the entries for the same person's next sign-in.
    let keepsEntries: () -> Bool
    let signOut: () -> Void
    @State private var copy: String?
    @State private var kept = false

    func body(content: Content) -> some View {
        content
            .task(id: asked) {
                guard asked else { return }
                // A queue that cannot be opened is not an empty one: the sign-out still asks.
                kept = keepsEntries()
                let line = await vm.signOutQueueLine(kept: kept)
                // A screen that went away meanwhile signs nobody out, now or when it comes back.
                let abandoned = Task.isCancelled
                asked = false
                if abandoned { return }
                if let line { copy = line } else { signOut() }
            }
            .confirmationDialog(
                "Sign out?",
                isPresented: Binding(get: { copy != nil }, set: { if !$0 { copy = nil } }),
                titleVisibility: .visible
            ) {
                Button("Sign out", role: .destructive) { signOut() }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text(
                    (kept ? "" : "Signing out deletes the offline copy on this device. ") + "Your data stays safe on " +
                    "the server — but you'll need a connection to sign back in.\n\n" + (copy ?? "")
                )
            }
    }
}

extension View {
    /// Setting [asked] runs a voluntary sign-out through ``SignOutConfirm``.
    func signOutConfirm(_ asked: Binding<Bool>, keepsEntries: @escaping () -> Bool = { false },
                        signOut: @escaping () -> Void) -> some View {
        modifier(SignOutConfirm(asked: asked, keepsEntries: keepsEntries, signOut: signOut))
    }
}

/// PIN unlock (with duress). Deliberately shows NO hint that a duress PIN exists — a
/// duress PIN just opens an empty/logged-out app. See Data/PinLock.swift.
struct PinLockScreen: View {
    @EnvironmentObject var vm: MainViewModel
    @State private var pin = ""
    @State private var signOutAsked = false

    // The UNLOCK gate stays at four — see PIN_MIN_UNLOCK_DIGITS.
    private var canSubmit: Bool { pin.count >= PIN_MIN_UNLOCK_DIGITS && !vm.unlocking }

    private func submit() {
        guard canSubmit else { return }
        vm.unlockWithPin(pin)
        pin = ""
    }

    var body: some View {
        VStack(spacing: 16) {
            ZStack {
                Circle()
                    .fill(toneTint(.TEAL))
                    .frame(width: 72, height: 72)
                Image(systemName: "lock")
                    .font(.system(size: 34))
                    .foregroundStyle(Color.brandPrimary)
            }
            .accessibilityHidden(true)
            Text("DossierMD is locked")
                .font(.title2.weight(.semibold))
                .fontDesign(.serif)
            Text("Enter your PIN to continue.")
                .font(.subheadline)
                .foregroundStyle(Color.brandMutedFg)
            SecureField("PIN", text: $pin)
                .keyboardType(.numberPad)
                .textFieldStyle(.roundedBorder)
                .frame(maxWidth: 220)
                .onChange(of: pin) { _, v in
                    pin = String(v.filter(\.isNumber).prefix(12))
                }
                .onSubmit { submit() }
            if let error = vm.pinError {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Color.brandDestructive)
            }
            UnlockProgress(unlocking: vm.unlocking)
            Button("Unlock") { submit() }
                .buttonStyle(.borderedProminent)
                .disabled(!canSubmit)
            Button("Use password instead") { signOutAsked = true }
        }
        .padding(32)
        .signOutConfirm($signOutAsked) { vm.signInWithPassword() }
    }
}

struct LoginScreen: View {
    @EnvironmentObject var vm: MainViewModel
    @State private var email = ""
    @State private var password = ""
    @State private var showSecretKey = false
    @State private var secretKey = ""
    @State private var resetMsg: String?
    @State private var resetSucceeded = false
    @State private var code = ""
    @State private var resetting = false
    @StateObject private var resetRetry = AuthRetryState()
    @StateObject private var signinLink = SigninLinkState()
    @State private var passkeys = StepUpPasskeys()
    @State private var priorSigninCode = ""
    @State private var resetGeneration = UUID()
    // The 72-hour recovery screen (web `/recovery`); its notice below only shows while this
    // device holds a request. `recoveryNoticeId` re-reads it when the screen closes.
    @State private var recoveryOpen = false
    @State private var recoveryNoticeId = UUID()
    @State private var resetLink = ""
    @State private var resetLinkError: String?
    @State private var phraseRecoveryOpen = false
    @Environment(\.openURL) private var openURL

    var body: some View {
        let resetAction = AuthMessages.resetRequestAction(priorSigninCode)
        AuthRetryScope(state: vm.authRetries) {
        ScrollView {
            VStack(spacing: 16) {
                // Brand mark: the boxed D at the old letter box's 64 pt (a teal box on light, a paper
                // one on dark). Hidden from VoiceOver — it has no accessibilityName, and the
                // "DossierMD" wordmark below names it.
                BrandMark(height: 64, boxed: true)
                HStack(spacing: 0) {
                    Text("Dossier").font(.title.weight(.bold)).fontDesign(.serif)
                    Text("MD").font(.title.weight(.bold)).fontDesign(.serif)
                        .foregroundStyle(Color.brandPrimary)
                }
                Text("Sign in to your private health space.")
                    .font(.subheadline)
                    .foregroundStyle(Color.brandMutedFg)

                if vm.twofaChallenge != nil {
                    // 2FA step: after a password login on a 2FA account, ask for the code.
                    Text("Enter the 6-digit code from your authenticator app (or a recovery code).")
                        .font(.subheadline)
                        .foregroundStyle(Color.brandMutedFg)
                    TextField("Authentication code", text: $code)
                        .textFieldStyle(.roundedBorder)
                        .keyboardType(.numberPad)
                        .textContentType(.oneTimeCode)
                    AuthRetryNotice(state: vm.authRetries, action: "factor")
                    if !vm.authRetries.showsRetry("factor"), let error = vm.loginError {
                        Text(error).font(.footnote).foregroundStyle(Color.brandDestructive)
                    }
                    Button {
                        vm.verifyTwofa(code)
                    } label: {
                        Text(vm.loggingIn ? "Verifying…" : vm.authRetries.label("factor", "Verify"))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(vm.loggingIn || code.isEmpty || !vm.authRetries.canRetry("factor"))
                    Button("Back") { signinLink.clear(); code = ""; vm.cancelTwofa() }
                } else if let challenge = vm.passkeyChallenge {
                    // Passkey step: a correct password on an account whose only factor is a passkey.
                    // TWIN: web PasskeyFactorStep.tsx ↔ Android ui/AuthScreens.kt LoginScreen.
                    Text("Confirm it's you with your passkey to finish signing in.")
                        .font(.subheadline)
                        .foregroundStyle(Color.brandMutedFg)
                    AuthRetryNotice(state: vm.authRetries, action: "factor")
                    if !vm.authRetries.showsRetry("factor"), let error = vm.loginError {
                        Text(error).font(.footnote).foregroundStyle(Color.brandDestructive)
                    }
                    Button {
                        vm.completePasskeyFactor(passkeys)
                    } label: {
                        Text(vm.loggingIn ? "Verifying…" : vm.authRetries.label("factor", "Use a passkey"))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(vm.loggingIn || !vm.authRetries.canRetry("factor"))
                    Button("Back") { signinLink.clear(); vm.cancelTwofa() }
                        .task(id: challenge) { vm.completePasskeyFactor(passkeys) }
                } else {
                    TextField("Email", text: $email)
                        .textFieldStyle(.roundedBorder)
                        .keyboardType(.emailAddress)
                        .textContentType(.username)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    SecureField("Password", text: $password)
                        .textFieldStyle(.roundedBorder)
                        .textContentType(.password)
                    if !showSecretKey && secretKey.isEmpty {
                        Button("Have a 31-character Secret Key?") { showSecretKey = true }
                            .font(.footnote)
                            .disabled(vm.loggingIn || resetting)
                    } else {
                        SecureField("Secret Key (strict mode)", text: $secretKey)
                            .textFieldStyle(.roundedBorder)
                            .textInputAutocapitalization(.characters)
                            .autocorrectionDisabled()
                    }
                    AuthRetryNotice(state: vm.authRetries, action: "signin")
                    if !vm.authRetries.showsRetry("signin"), let error = vm.loginError {
                        Text(error).font(.footnote).foregroundStyle(Color.brandDestructive)
                    }
                    Button {
                        vm.login(email, password, proof: signinLink.takeProof(vm.repo), secretKey: secretKey)
                    } label: {
                        Group {
                            if vm.loggingIn {
                                ProgressView().tint(Color.brandPrimaryFg)
                            } else {
                                Text(vm.authRetries.label("signin", "Sign in"))
                            }
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(vm.loggingIn || email.isEmpty || password.isEmpty || !signinLink.canSubmit(vm.authRetries, "signin"))
                    // TWIN: Android AuthScreens.kt `openSignup`.
                    Button("New to DossierMD? Create account") { vm.openSignup() }
                        .font(.footnote)
                        .disabled(vm.loggingIn || resetting)
                    // Recovery with the phrase alone runs on the web app of the chosen server.
                    // TWIN: Android AuthScreens.kt `recoveryOpen` / `loginRecoveryUrl`.
                    Button("Sign in with your recovery phrase") { phraseRecoveryOpen = true }
                        .font(.footnote)
                        .disabled(vm.loggingIn)
                        .accessibilityIdentifier("login.phrase-recovery")
                    // The round is bounded, but only Cancel gives the form back at once on a degraded
                    // network. Twin: Android AuthScreens.kt `cancelSignIn`.
                    if vm.loggingIn {
                        Button("Cancel") { signinLink.clear(); vm.cancelSignIn() }
                    }
                    SigninCodeEntry(repo: vm.repo, state: signinLink, email: email, stage: "primary", disabled: vm.loggingIn || resetting)
                    Field("Prior sign-in code (optional)", text: $priorSigninCode)
                        .textInputAutocapitalization(.characters).autocorrectionDisabled()
                        .disabled(resetting || vm.loggingIn)
                    Button("Email me a new reset link") {
                        guard !resetting, !vm.loggingIn, resetRetry.canRetry(resetAction), !email.isEmpty else { return }
                        let priorCode = AuthMessages.normalizeSigninCode(priorSigninCode)
                        guard priorSigninCode.isEmpty || priorCode != nil else {
                            resetMsg = "Enter the complete sign-in code from your email."; return
                        }
                        let revision = resetGeneration, generation = vm.repo.tokens.displayGeneration()
                        let address = email.trimmingCharacters(in: .whitespacesAndNewlines)
                        resetting = true
                        resetMsg = nil; resetSucceeded = false
                        Task {
                            defer { if revision == resetGeneration { resetting = false } }
                            do {
                                try await boundedFormWrite {
                                    try await vm.repo.api.requestReset(
                                        RequestResetRequest(email: address, prior_signin_code: priorCode))
                                }
                                guard resetGeneration == revision, vm.repo.tokens.displayGeneration() == generation else { return }
                                resetRetry.clear(resetAction)
                                priorSigninCode = ""; resetSucceeded = true
                                resetMsg = "If that email has an account, we've sent a reset link. " +
                                    "Open it on this phone to choose a new password."
                            } catch {
                                guard resetGeneration == revision, vm.repo.tokens.displayGeneration() == generation else { return }
                                resetRetry.record(resetAction, error)
                                // TWIN: Android AuthScreens.LoginScreen reset deadline copy.
                                resetMsg = authErrorMessage(error) ?? ((error as? URLError)?.code == .timedOut
                                    ? "DossierMD didn't answer in time. Try again."
                                    : "Couldn't request a reset link. Your details are unchanged. Try again.")
                            }
                        }
                    }
                    .disabled(email.isEmpty || resetting || vm.loggingIn || signinLink.busy || !resetRetry.canRetry(resetAction))
                    AuthRetryNotice(state: resetRetry, action: resetAction)
                    if resetSucceeded || !resetRetry.showsRetry(resetAction), let resetMsg {
                        Text(resetMsg)
                            .font(.footnote)
                            .foregroundStyle(Color.brandMutedFg)
                    }
                    // The link opens the app by itself on DossierMD's own servers; a self-hosted
                    // server's link (or a copied one) is pasted here and opens the same screen.
                    // TWIN: Android AuthScreens.LoginScreen `resetLink`.
                    Field(RECOVERY_RESET_LINK_LABEL, text: $resetLink, keyboard: .URL)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .disabled(vm.loggingIn)
                        .onChange(of: resetLink) { _, _ in resetLinkError = nil }
                    if let resetLinkError { WriteErrorText(message: resetLinkError) }
                    Button(RESET_USE_LINK) {
                        switch pastedResetLink(resetLink, serverUrl: ApiEnvironment.baseUrl()) {
                        case .ready(let link): PendingReset.shared.open(link)
                        case .refused(let message): resetLinkError = message
                        }
                    }
                    .disabled(vm.loggingIn || resetLink.trimmingCharacters(in: .whitespaces).isEmpty)
                }

                // TWIN: web `RecoveryWaitingNotice` on the sign-in and forgot-password pages.
                RecoveryWaitingNotice(onContinue: { recoveryOpen = true })
                    .id(recoveryNoticeId)

                // The server choice: a hosted region or the person's own server.
                ServerChoiceSection()

                // Reassurance footer.
                HStack(spacing: 6) {
                    Image(systemName: "lock")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityHidden(true)
                    Text("Encrypted with a key unique to your family")
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityHint("DossierMD's service can decrypt data to run features you use. Access goes through an audited boundary. Keep-private items are excluded from sharing and the assistant.")
                }
            }
            .frame(maxWidth: 420)
            .padding(24)
            .frame(maxWidth: .infinity)
        }
        .scrollDismissesKeyboard(.interactively)
        .fullScreenCover(isPresented: $recoveryOpen, onDismiss: { recoveryNoticeId = UUID() }) {
            RecoveryEscrowScreen(repo: vm.repo, onClose: { recoveryOpen = false })
        }
        .alert("Use your recovery phrase", isPresented: $phraseRecoveryOpen) {
            Button("Continue in browser") {
                if let url = ApiEnvironment.recoveryUrl(baseUrl: ApiEnvironment.baseUrl()) { openURL(url) }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Continue in your browser to recover your account and choose a new password. Then return here to sign in. Your selected region is preserved.")
        }
        .onChange(of: email) { _, _ in resetGeneration = UUID(); resetting = false; priorSigninCode = ""; resetSucceeded = false; resetMsg = nil }
        .onDisappear {
            signinLink.clear(); resetGeneration = UUID(); priorSigninCode = ""; password = ""; code = ""
        }
        }
    }
}
