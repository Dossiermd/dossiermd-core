import SwiftUI

// Port of android ui/AppRoot.kt — the root that layers theme → lock gate →
// auth switch → main shell, plus the login / lock screens and the one-time
// medical disclaimer gate.

struct AppRoot: View {
    @EnvironmentObject var vm: MainViewModel
    @State private var unreachableSignOut = false
    @ObservedObject private var clientUpgrade = ClientUpgradeState.shared
    @ObservedObject private var pendingReset = PendingReset.shared
    @ObservedObject private var welcome = WelcomeWizard.shared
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

    private var showsSetup: Bool {
        guard case .LoggedIn(let session) = vm.auth, !vm.locked else { return false }
        return welcome.isOpen(session.me)
    }

    /// The sign-in cover, first-run setup or a reset link opened over the app is on screen. Over a locked app the
    /// lock window shows the link instead (App/AppLockCover.swift).
    private var showsCover: Bool {
        !vm.lockedOverShell && !clientUpgrade.blocksApp && !(clientUpgrade.required && signedOut)
            && (signedOut || showsSetup || pendingReset.link != nil)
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
                                onReauthenticate: vm.refreshSignInRequired ? { vm.reauthenticate() } : nil,
                                retrying: vm.restoreRetrying
                            )
                            .signOutConfirm($unreachableSignOut, keepsEntries: { vm.repo.keepsEntriesWhenAbandoned() }) { vm.signOutUnreachable() }
                        } else {
                            CenteredLoader()
                        }
                    case .LoggedOut:
                        if vm.signupOpen { SignUpScreen() } else { LoginScreen() }
                    case .LoggedIn(let session):
                        Group {
                            if welcome.isOpen(session.me) {
                                WelcomeSetup(vm: vm, session: session)
                            } else {
                                MainShell(session: session)
                            }
                        }
                            // One-time "informational only, not medical advice" gate, over
                            // everything until acknowledged (recorded server-side, so it
                            // never reappears). App Store guideline 1.4.1 posture.
                            .overlay {
                                if session.me.disclaimer_acknowledged_at == nil {
                                    DisclaimerGate()
                                }
                            }
                            .background { ShellMark() }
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
        // The cover is dark in both themes: the status bar, keyboard and alerts follow it.
        .dossierMDTheme(mode: showsCover ? .DARK : vm.themeMode, accent: vm.accent, highContrast: vm.highContrast)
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
                .buttonStyle(.brandProminent)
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
                .buttonStyle(.brandProminent)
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
    var retrying = false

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
                Button("Sign in again", action: onReauthenticate).buttonStyle(.brandProminent)
            } else {
                Button(retrying ? "Retrying…" : "Try again", action: onRetry)
                    .buttonStyle(.brandProminent).disabled(retrying)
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
                .buttonStyle(.brandProminent)
                .disabled(!canSubmit)
            Button("Use password instead") { signOutAsked = true }
        }
        .padding(32)
        .signOutConfirm($signOutAsked) { vm.signInWithPassword() }
    }
}

/// The signed-out flow: one form that fits a phone, and one short screen per other step
/// (Screens/SignInSteps.swift). TWIN: Android ui/AuthScreens.kt `LoginScreen`.
struct LoginScreen: View {
    @EnvironmentObject var vm: MainViewModel
    @State private var step = SignInStep.form
    @State private var email = ""
    @State private var password = ""
    @State private var showSecretKey = false
    @State private var secretKey = ""
    @StateObject private var resetRetry = AuthRetryState()
    @StateObject private var signinLink = SigninLinkState()
    // The 72-hour recovery screen (web `/recovery`); its notice below only shows while this
    // device holds a request. `recoveryNoticeId` re-reads it when the screen closes.
    @State private var recoveryOpen = false
    @State private var recoveryNoticeId = UUID()

    var body: some View {
        // A real container: a Group would hand the modifiers below to each step, and their clean-up
        // would then run on every step change.
        ZStack {
            if vm.twofaChallenge != nil || vm.passkeyChallenge != nil {
                SecondFactorStep(onBack: { signinLink.clear(); vm.cancelTwofa() })
            } else {
                switch step {
                case .form: form
                case .otherWays:
                    OtherWaysStep(onBack: toForm, onSecretKey: { showSecretKey = true; toForm() }, onOpen: { step = $0 })
                case .emailCode:
                    EmailCodeStep(repo: vm.repo, state: signinLink, email: $email, onBack: { signinLink.clear(); toForm() })
                case .phrase: PhraseStep(onBack: toForm)
                case .forgot:
                    ForgotPasswordStep(repo: vm.repo, retry: resetRetry, email: $email, onPasteLink: { step = .resetLink }, onBack: toForm)
                case .resetLink: ResetLinkStep(onBack: { step = .forgot })
                case .server: ServerStep(onBack: toForm)
                }
            }
        }
        .signInCover()
        .fullScreenCover(isPresented: $recoveryOpen, onDismiss: { recoveryNoticeId = UUID() }) {
            RecoveryEscrowScreen(repo: vm.repo, onClose: { recoveryOpen = false })
        }
        // An accepted code only lifts the wait: the form asks for the password next.
        .onChange(of: signinLink.grant) { _, grant in if grant != nil && step == .emailCode { toForm() } }
        // Correcting the address starts a new sign-in attempt, but keeps the code already typed.
        .onChange(of: email) { _, _ in
            let typed = signinLink.code
            signinLink.clear()
            signinLink.code = typed
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged)) { notification in
            if (notification.object as? TokenStore) === vm.repo.tokens { signinLink.clear() }
        }
        .onDisappear { signinLink.clear(); password = "" }
    }

    private func toForm() { step = .form }

    /// Everything on it fits one phone screen. The rest is one tap away.
    private var form: some View {
        AuthRetryScope(state: vm.authRetries) {
            SigninLinkScope(state: signinLink) {
                GeometryReader { area in
                    ScrollView {
                        VStack(alignment: .leading, spacing: 16) {
                            HStack(spacing: 12) {
                                // Decorative: the "DossierMD" beside it names it for VoiceOver.
                                BrandMark(height: 40, variant: .reversed, boxed: true)
                                Text("DossierMD").font(.title3.weight(.semibold))
                            }
                            (Text("Your health.\n") + Text("In one record.").foregroundColor(Cover.sand))
                                .font(.system(size: headline, design: .serif))
                                .minimumScaleFactor(0.7)
                                .accessibilityLabel("Your health. In one record.")
                                .accessibilityAddTraits(.isHeader)
                                .padding(.top, 16)
                                .padding(.bottom, 8)
                            fields
                            buttons
                            // TWIN: web `RecoveryWaitingNotice` on the sign-in and forgot-password pages.
                            RecoveryWaitingNotice(onContinue: { recoveryOpen = true })
                                .id(recoveryNoticeId)
                            Spacer(minLength: 0)
                            ServerLine(onChange: { step = .server })
                        }
                        .frame(maxWidth: 420, alignment: .leading)
                        .padding(.horizontal, 24)
                        .padding(.top, 20)
                        .padding(.bottom, 8)
                        // The height left between the bars, so the server line sits at the bottom.
                        .frame(maxWidth: .infinity, minHeight: area.size.height)
                    }
                    .scrollDismissesKeyboard(.interactively)
                }
            }
        }
    }

    @ScaledMetric(relativeTo: .largeTitle) private var headline: CGFloat = 44

    private var waiting: Bool { !signinLink.hasGrant && !vm.authRetries.canRetry("signin") }

    @ViewBuilder private var fields: some View {
        Field("Email", text: $email, keyboard: .emailAddress)
            .textContentType(.username)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
        VStack(alignment: .trailing, spacing: 0) {
            SecureInput("Password", text: $password)
                .textContentType(.password)
            Button(vm.loginError == INVALID_SIGNIN || waiting ? "Reset password" : "Forgot password?") { step = .forgot }
                .font(.subheadline.weight(.medium))
                .frame(minHeight: 44)
                .disabled(vm.loggingIn)
        }
        if showSecretKey {
            SecureInput("Secret Key", text: $secretKey)
                .textInputAutocapitalization(.characters)
                .autocorrectionDisabled()
        }
        AuthRetryNotice(state: vm.authRetries, action: "signin")
        if !vm.authRetries.showsRetry("signin"), let error = vm.loginError { WriteErrorText(message: error) }
        if signinLink.hasGrant, let message = signinLink.message { AuthNote(message) }
    }

    @ViewBuilder private var buttons: some View {
        Button {
            vm.login(email, password, proof: signinLink.takeProof(vm.repo), secretKey: secretKey)
        } label: {
            if vm.loggingIn {
                ProgressView().tint(Cover.cream)
            } else {
                Text(vm.authRetries.label("signin", "Sign in"))
            }
        }
        .buttonStyle(CoverButtonStyle())
        .disabled(vm.loggingIn || email.isEmpty || password.isEmpty || !signinLink.canSubmit(vm.authRetries, "signin"))
        // The round is bounded, but only Cancel gives the form back at once on a degraded
        // network. Twin: Android AuthScreens.kt `cancelSignIn`.
        if vm.loggingIn {
            CoverLink("Cancel") { signinLink.clear(); vm.cancelSignIn() }
        } else {
            // The emailed code is what gets past a wait, so it is offered right there.
            if waiting { CoverLink(GET_SIGNIN_CODE) { step = .emailCode } }
            // TWIN: Android AuthScreens.kt `openSignup`.
            Button("Create account") { vm.openSignup() }
                .buttonStyle(CoverOutlineButtonStyle())
            CoverLink(OTHER_WAYS_TO_SIGN_IN) { step = .otherWays }
        }
    }
}
