import SwiftUI

/// Fallback copy, byte-identical to web RegisterPage / EmailCodeStep and Android SignUpScreen.kt.
let SIGNUP_FAILED = "Could not create your account."

/// A code that no longer works because a newer sign-up for the address replaced this one.
/// TWIN: web pages/RegisterPage.tsx ↔ Android ui/SignUpScreen.kt.
let SIGNUP_REPLACED =
    "A newer sign-up for this address replaced yours, so that code no longer works. Select Create account to get a new code."

/// Shown under the password after a code step refused it. Byte-identical to web.
let SIGNUP_RESTART_HINT = "Choose a different password, then restart signup to get a new code."

/// After the recovery phrase of an account this device could not keep signed in. TWIN: Android
/// ui/SignUpScreen.kt `SIGNUP_SIGN_IN_AFTER`.
let SIGNUP_SIGN_IN_AFTER = "Your account was created. Sign in to continue."

/// What a refused sign-up says, and whether the code step is over. Read from DossierMD's own
/// refusal by `detail.code`, never by its words. TWIN: web pages/RegisterPage.tsx ↔ Android
/// ui/SignUpScreen.kt `signUpFailure`.
struct SignUpFailure: Equatable {
    /// The form-level line, or nil when the failure belongs to a field.
    var message: String?
    /// The pending sign-up is spent or no longer this form's: back to the form.
    var restart = false
    /// A refused password: shown under the password field.
    var passwordIssue: String? = nil
    /// The terms changed since the form loaded them: read them again before another try.
    var reloadPolicy = false
}

private func detailMessage(_ error: ApiError) -> String? {
    if let message = error.structuredDetail?["message"] as? String { return message }
    guard let data = error.body.data(using: .utf8),
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
    return object["detail"] as? String
}

func signUpFailure(_ error: Error, atCodeStep: Bool) -> SignUpFailure {
    if let wait = authErrorMessage(error) { return SignUpFailure(message: wait) }
    guard let http = (error as? ApiError)?.httpError else {
        return SignUpFailure(message: OfflinePolicy.isUnreachable(error) ? MainViewModel.cannotReach : SIGNUP_FAILED)
    }
    if let issue = AuthMessages.passwordPolicyError(error) {
        return SignUpFailure(message: nil, restart: atCodeStep, passwordIssue: issue.message)
    }
    if OfflinePolicy.isUnreachable(error) { return SignUpFailure(message: MainViewModel.cannotReach) }
    if http.status == 400 {
        switch errorDetailCode(http) {
        case "account_policy_changed":
            return SignUpFailure(message: detailMessage(http) ?? SIGNUP_FAILED, restart: atCodeStep, reloadPolicy: true)
        case "password_mismatch":
            return SignUpFailure(message: SIGNUP_REPLACED, restart: true)
        case "signup_unavailable", "email_code_required":
            return SignUpFailure(message: detailMessage(http) ?? SIGNUP_FAILED, restart: true)
        default: break
        }
    }
    if atCodeStep { return SignUpFailure(message: codeErrorMessage(error) ?? SIGNUP_FAILED) }
    return SignUpFailure(message: detailMessage(http) ?? SIGNUP_FAILED)
}

/// "Create account": the form, the emailed code and the recovery phrase, shown once. The
/// account's keys and the recovery phrase are made on this device and the password is never sent
/// (`DossierMDRepository.startSignup`). The terms come live from `GET /auth/account-policy`; a
/// server that takes invitations only says so instead of asking.
/// TWIN: web pages/RegisterPage.tsx + components/AccountAcceptanceFields.tsx ↔ Android
/// ui/SignUpScreen.kt.
struct SignUpScreen: View {
    @EnvironmentObject var vm: MainViewModel
    @StateObject private var retries = AuthRetryState()
    @Environment(\.openURL) private var openURL
    @State private var policy: AccountPolicyOut?
    @State private var policyError = false
    @State private var policyRead = 0
    @State private var name = ""
    @State private var space = ""
    @State private var country = ""
    @State private var email = ""
    @State private var password = ""
    @State private var age = false
    @State private var terms = false
    @State private var health = false
    @State private var busy = false
    @State private var error: String?
    @State private var passwordIssue: String?
    @State private var restartHint = false
    @State private var pending: DossierMDRepository.PendingSignup?
    @State private var code = ""
    @State private var resent = false
    @State private var done: DossierMDRepository.OpaqueRegisterOutcome?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let done {
                    Text("Save your recovery phrase").font(.headline)
                    MutedText("Save this recovery phrase. If you forget your password and have no other signed-in device, you need it to reset your password and keep your records. It won't be shown again.")
                    PhraseBlock(phrase: done.recoveryPhrase)
                    Button("Copy recovery phrase") { copyShareText(done.recoveryPhrase, sensitive: true) }
                        .buttonStyle(.bordered)
                    Button("I've written it down") { vm.signedUp(done) }
                        .buttonStyle(.borderedProminent)
                        .accessibilityIdentifier("signup.done")
                } else if let step = pending {
                    codeStep(step)
                } else {
                    form
                }
            }
            .frame(maxWidth: 420)
            .padding(24)
            .frame(maxWidth: .infinity)
        }
        .scrollDismissesKeyboard(.interactively)
        .task(id: policyRead) { await loadPolicy() }
    }

    @ViewBuilder private func codeStep(_ step: DossierMDRepository.PendingSignup) -> some View {
        Text("Check your email").font(.title2.weight(.semibold))
        Text(codeSentCopy(step.email))
        Field("Code", text: $code, keyboard: .numberPad)
            .textContentType(.oneTimeCode)
            .onChange(of: code) { _, value in
                let clean = String(normalizeCode(value).prefix(CODE_LENGTH))
                if clean != value { code = clean }
                error = nil
            }
            .disabled(busy)
            .accessibilityIdentifier("signup.code")
        if let error { errorLine(error) }
        AuthRetryNotice(state: retries, action: "confirm")
        Button {
            confirm(step)
        } label: {
            Text(retries.label("confirm", "Continue")).frame(maxWidth: .infinity)
        }
        .buttonStyle(.borderedProminent)
        .disabled(busy || !isCompleteCode(code) || !retries.canRetry("confirm"))
        .accessibilityIdentifier("signup.confirm")
        Button(resent ? "Sent." : RESEND_COPY) { resend(step) }
            .disabled(busy || resent)
        Button("Use a different email") { back() }
            .disabled(busy)
    }

    @ViewBuilder private var form: some View {
        Text("Create your space").font(.title2.weight(.semibold))
        MutedText("Your medical data is encrypted with a key unique to your family.")
        if let policy {
            if let closed = policy.signup_closed_message {
                Text(closed).accessibilityIdentifier("signup.closed")
            } else {
                fields(policy)
            }
        } else if policyError {
            errorLine(MainViewModel.cannotReach)
            Button("Try again") { policyRead += 1 }
        } else {
            MutedText("Loading…")
        }
        Button("Already have an account? Sign in") { vm.signupOpen = false }
            .font(.footnote)
            .disabled(busy)
    }

    @ViewBuilder private func fields(_ policy: AccountPolicyOut) -> some View {
        Group {
            Field("Your name", text: $name)
            Field("What should we call your space?", text: $space)
            MutedText("e.g. your surname or “The Marshalls”. You can add more later.")
            SearchablePickerField(label: "Country", value: country, options: COUNTRIES, onPick: { country = $0 },
                                  placeholder: "Search countries…",
                                  supportingText: "Where you live. Affects regional defaults and which features are available.",
                                  keywords: COUNTRY_ALIASES)
            Field("Email", text: $email, keyboard: .emailAddress)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
            SecureInput("Password", text: $password)
                .textContentType(.newPassword)
                .onChange(of: password) { _, _ in passwordIssue = nil }
            Text(passwordIssue ?? AuthMessages.PASSWORD_HINT)
                .font(.footnote)
                .foregroundStyle(passwordIssue != nil ? Color.red : Color.brandMutedFg)
            if restartHint { MutedText(SIGNUP_RESTART_HINT) }
        }
        .disabled(busy)
        Toggle(policy.age_statement, isOn: $age).disabled(busy)
        Toggle(policy.terms_statement, isOn: $terms).disabled(busy)
        Toggle(policy.health_consent_statement, isOn: $health).disabled(busy)
        HStack {
            if let raw = policy.terms_url, let safe = safeAuthorizeUrl(raw), let url = URL(string: safe) {
                Button("Terms") { openURL(url) }
            }
            if let raw = policy.privacy_url, let safe = safeAuthorizeUrl(raw), let url = URL(string: safe) {
                Button("Privacy policy") { openURL(url) }
            }
        }
        .font(.footnote)
        if let error { errorLine(error) }
        if let keyError = vm.loginError { errorLine(keyError) }
        AuthRetryNotice(state: retries, action: "register")
        let acceptance = accountAcceptance(policy, ageConfirmed: age, termsAccepted: terms, healthDataConsent: health)
        let ready = !name.trimmingCharacters(in: .whitespaces).isEmpty && !space.trimmingCharacters(in: .whitespaces).isEmpty
            && !country.isEmpty && !email.trimmingCharacters(in: .whitespaces).isEmpty && !password.isEmpty && acceptance != nil
        Button {
            if let acceptance { submit(acceptance) }
        } label: {
            Text(retries.label("register", restartHint ? "Restart signup" : "Create account")).frame(maxWidth: .infinity)
        }
        .buttonStyle(.borderedProminent)
        .disabled(!ready || busy || !retries.canRetry("register"))
        .accessibilityIdentifier("signup.submit")
    }

    private func errorLine(_ text: String) -> some View {
        Text(text).font(.footnote).foregroundStyle(.red)
            .accessibilityAddTraits(.updatesFrequently)
    }

    private func loadPolicy() async {
        policyError = false
        do {
            let read = try await vm.repo.rawApi.accountPolicy()
            // New versions are new statements: they are agreed to afresh.
            if policy != nil && policy != read { age = false; terms = false; health = false }
            policy = read
        } catch is CancellationError {
        } catch {
            policyError = true
        }
    }

    private func back() {
        pending = nil
        code = ""
        resent = false
    }

    private func apply(_ failure: SignUpFailure) {
        if failure.restart { back() }
        if failure.reloadPolicy { policyRead += 1 }
        if let issue = failure.passwordIssue {
            passwordIssue = issue
            restartHint = failure.restart
        }
        error = failure.message
    }

    private func submit(_ acceptance: AccountAcceptanceRequest) {
        busy = true
        error = nil
        passwordIssue = nil
        Task {
            defer { busy = false }
            // Before anything is sent: the same server-key check (and first-use prompt) sign-in uses.
            guard await vm.signUpKeysVerified(retry: { submit(acceptance) }) else { return }
            do {
                let started = try await vm.repo.startSignup(email: email, password: password, displayName: name,
                                                            familyName: space, country: country, acceptance: acceptance)
                retries.clear("register")
                restartHint = false
                if started.needsCode {
                    pending = started
                } else {
                    done = try await vm.repo.finishSignup(started, emailCode: nil)
                }
            } catch is CancellationError {
            } catch {
                if !retries.record("register", error) { apply(signUpFailure(error, atCodeStep: false)) }
            }
        }
    }

    private func confirm(_ step: DossierMDRepository.PendingSignup) {
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                let outcome = try await vm.repo.finishSignup(step, emailCode: code)
                retries.clear("confirm")
                pending = nil
                done = outcome
            } catch is CancellationError {
            } catch {
                if !retries.record("confirm", error) { apply(signUpFailure(error, atCodeStep: true)) }
            }
        }
    }

    private func resend(_ step: DossierMDRepository.PendingSignup) {
        busy = true
        Task {
            defer { busy = false }
            do {
                _ = try await vm.repo.rawApi.resendSignup(ResendSignupRequest(email: step.email))
                resent = true
                error = nil
            } catch is CancellationError {
            } catch {
                self.error = codeErrorMessage(error) ?? SIGNUP_FAILED
            }
        }
    }
}
