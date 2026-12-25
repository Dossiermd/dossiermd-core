import CoreImage.CIFilterBuiltins
import SwiftUI
import UIKit

// Port of android ui/TwoFactorSettings.kt, and ui/Screens.kt qrBitmap. The Android ZXing QR
// encoder becomes CoreImage's CIFilter.qrCodeGenerator (on-device — no network).
// Internal (not private like the Kotlin) because it lives in its own file per the port
// plan and is composed by SignInProtection.swift.

// TWIN: Android ui/Screens.kt twofaEnableError ↔ web components/SecurityCards.tsx.
func twofaEnableError(_ error: Error) -> String {
    if let message = authErrorMessage(error) { return message }
    if let notSaved = error as? ChangeNotSaved { return notSaved.message }
    if formWriteOutcomeUnknown(error) { return UNCONFIRMED_WRITE_MESSAGE }
    if error is KnownOfflineError { return isAppLocked(error) ? APP_LOCKED_WRITE_MESSAGE : OFFLINE_WRITE_MESSAGE }
    if let http = error as? ApiError {
        if http.status == 422 {
            return "Enter your current password and the 6-digit code from your app."
        }
        if let detail = http.detail { return detail }
    }
    return "Could not enable two-factor authentication."
}

// TWIN: Android ui/Screens.kt twofaDisableError ↔ web components/SecurityCards.tsx.
func twofaDisableError(_ error: Error) -> String {
    if let message = authErrorMessage(error) { return message }
    if let notSaved = error as? ChangeNotSaved { return notSaved.message }
    if formWriteOutcomeUnknown(error) { return UNCONFIRMED_WRITE_MESSAGE }
    if error is KnownOfflineError { return isAppLocked(error) ? APP_LOCKED_WRITE_MESSAGE : OFFLINE_WRITE_MESSAGE }
    if let http = error as? ApiError {
        if http.status == 422 {
            return "Enter the 6-digit code from your app or a recovery code."
        }
        if let detail = http.detail { return detail }
    }
    return "Invalid code."
}

// TWIN: Android ui/Screens.kt ↔ web components/SecurityCards.tsx.
let TWOFA_STATUS_UNAVAILABLE = "Two-factor status couldn't be checked. Connect to the internet and try again."
func twofaEnableRecoveryNote(_ enabled: Bool) -> String {
    enabled ? "Two-factor authentication is on, but the recovery codes weren't received. Press Get recovery codes to replace them and see the codes that work."
        : "Two-factor authentication is off. Press Confirm & enable to try again."
}

/// Two refreshes that may settle an earlier change, the change's own deadline, then the two that may
/// ask what became of it (`DossierMDRepository.replaceSession`). Ending earlier would drop recovery
/// codes that did arrive.
/// TWIN: Android ui/TwoFactorSettings.kt FACTOR_CHANGE_DEADLINE_MS.
private let factorChangeDeadline = OfflinePolicy.formWriteDeadline + 4 * OfflinePolicy.readDeadline

// Setup copy. TWIN: Android ui/TwoFactorSettings.kt; tests/test_sign_in_protection_copy.py
// compares the two files.
let TOTP_SETUP = "Set up authenticator app"
let TOTP_STEP_PASSWORD = "Step 1 of 3: Confirm it's you"
let TOTP_STEP_APP = "Step 2 of 3: Add DossierMD to your authenticator app"
let TOTP_STEP_CODE = "Step 3 of 3: Enter the code"
let TOTP_OPEN_APP = "Open authenticator app"
let TOTP_NO_APP = "No authenticator app opened. Install one, such as Google Authenticator or 1Password, or use the setup key below."
let TOTP_KEY_HELP = "If that doesn't work, copy this setup key into your authenticator app."
let TOTP_COPY_KEY = "Copy setup key"
let TOTP_KEY_COPIED = "Setup key copied"
let TOTP_SHOW_QR = "Show QR code for another device"
let TOTP_QR_HELP = "Scan this with the authenticator app on your other device."
let TOTP_ADDED = "I've added it"
let TOTP_CODE_HELP = "Your authenticator app now shows a 6-digit code for DossierMD. Type it here."
let TOTP_BACK = "Back"
let TOTP_COPY_CODES = "Copy codes"
let TOTP_CODES_COPIED = "Recovery codes copied"
let TOTP_TURN_OFF = "Turn off"

/// The setup link, only when it is an authenticator link: a server-supplied link of any other
/// kind is never opened. TWIN: Android ui/TwoFactorSettings.kt openAuthenticatorApp.
func authenticatorURL(_ uri: String) -> URL? {
    uri.lowercased().hasPrefix("otpauth://totp/") ? URL(string: uri) : nil
}

/// One form at a time: setup is three short steps, and an enabled factor offers two actions.
private enum TotpForm { case none, password, app, code, reissue, disable }

/// Two-factor (TOTP) enrolment/management — twin of the web TwoFactorCard and Android
/// ui/TwoFactorSettings.kt. `onActive`: a form or unsaved recovery codes are on screen, so the host
/// can put everything else away. `onChanged`: the factor changed on the server.
struct TwoFactorSettings: View {
    let repo: DossierMDRepository
    var onActive: (Bool) -> Void = { _ in }
    var onChanged: () -> Void = {}

    @Environment(\.openURL) private var openURL
    @State private var refresh = 0
    @State private var status: LoadState<TwoFAStatus> = .loading
    @State private var form = TotpForm.none
    // Kept at a lock: the person leaves for their authenticator app with it, and it does nothing
    // until the password confirms it.
    @State private var setup: TwoFASetupResponse?
    @UntilLock private var code = ""
    // Typed once, in step 1, and carried to step 3. A lock clears it, and then step 3 asks again.
    @UntilLock private var password = ""
    @State private var askPassword = false
    @State private var noApp = false
    @State private var showQr = false
    @State private var keyCopied = false
    // ↔ web lib/twoFactorRecovery.ts ↔ Android ui/TwoFactorRecovery.kt: codes and generation live
    // only here, after the replacement session published.
    @State private var recovery: RecoveryStep?
    @State private var acknowledging = false
    @State private var msg: String?
    @State private var failure: String?
    @State private var busy = false
    @State private var enableUnknown = false
    @State private var checkedEnableStatus: LoadState<Bool> = .loading
    @StateObject private var retries = AuthRetryState()
    @StateObject private var ownerCode = SigninLinkState()

    private var active: Bool { form != .none || recovery?.codes.isEmpty == false }
    private var trimmedCode: String { code.trimmingCharacters(in: .whitespaces) }

    private func open(_ next: TotpForm) { msg = nil; failure = nil; code = ""; form = next }
    private func close() {
        ownerCode.clear(); retries.clearAll()
        setup = nil; code = ""; password = ""; askPassword = false; noApp = false; showQr = false; keyCopied = false
        msg = nil; failure = nil; form = .none
    }
    private func landed(_ message: String?) {
        close(); enableUnknown = false; msg = message; refresh += 1; onChanged()
    }

    // TWIN: Android ui/TwoFactorSettings.kt checkEnableStatus; web SecurityCards.tsx enable proof.
    private func checkEnableStatus() {
        checkedEnableStatus = .loading
        Task {
            if let checked = await LoadState<Bool>.bounded(within: OfflinePolicy.sessionDeadline, {
                try await repo.rawApi.twofaStatus().enabled
            }) { checkedEnableStatus = checked }
        }
    }

    // Explicit acknowledgement of exactly the shown generation, with the published session.
    private func finishRecovery() {
        guard let step = recovery, let body = acknowledgeBody(step) else { return }
        acknowledging = true
        recovery?.phase = .sending
        Task {
            var status = 0
            do {
                try await repo.api.twofaAcknowledge(body)
                status = 204
            } catch is CancellationError { acknowledging = false; return
            } catch let api as ApiError {
                status = api.status
            } catch {
                status = 0
            }
            acknowledging = false
            let next = recovery.map { afterAcknowledge($0, status: status) }
            recovery = next?.phase == .done ? nil : next
            if status == 204 { msg = nil }
            if status == 204 || status == 409 { refresh += 1 }
        }
    }

    private func begin() {
        guard !busy, !password.isEmpty, retries.canRetry("setup") else { return }
        let entered = password
        busy = true; failure = nil
        Task {
            defer { busy = false }
            do {
                setup = try await boundedFormWrite { try await repo.twofaSetup(TwoFASetupRequest(current_password: entered)) }
                retries.clear("setup")
                open(.app)
            } catch is CancellationError { return
            } catch {
                retries.record("setup", error)
                failure = retries.showsRetry("setup") ? nil : (formWriteOutcomeUnknown(error) ? UNCONFIRMED_WRITE_MESSAGE
                    : formWriteFailureMessage(error, "Could not start setup."))
            }
        }
    }

    /// Turns the factor on ("enable"), or replaces its recovery codes ("reissue"): one route.
    private func enable(_ action: String) {
        guard sendable(action) else { return }
        let request = TwoFAEnableRequest(code: trimmedCode, current_password: password)
        busy = true; failure = nil
        Task {
            defer { busy = false }
            do {
                let r = try await ownerCode.perform(repo, request) { body in
                    try await boundedFormWrite(deadline: factorChangeDeadline) { try await repo.twofaEnable(body) }
                }
                recovery = r.map { recoveryStepFrom($0.recovery_codes, $0.recovery_generation) } ?? recoveryStepNotShown()
                landed(action == "enable" ? "Enabled." : nil)
            } catch is CancellationError { return
            } catch {
                retries.record(action, error)
                let message = twofaEnableError(error)
                failure = retries.showsRetry(action) ? nil : message
                // A refused password must be typed again; a refused code leaves it alone.
                if message.range(of: "password", options: .caseInsensitive) != nil { askPassword = true }
                if action == "enable", formWriteOutcomeUnknown(error) { enableUnknown = true; checkEnableStatus() }
            }
        }
    }

    private func disable() {
        guard sendable("disable") else { return }
        let request = TwoFACodeRequest(code: trimmedCode, current_password: password)
        busy = true; failure = nil
        Task {
            defer { busy = false }
            do {
                try await ownerCode.perform(repo, request) { body in
                    try await boundedFormWrite(deadline: factorChangeDeadline) { try await repo.twofaDisable(body) }
                }
                recovery = nil
                landed("Disabled.")
            } catch is CancellationError { return
            } catch {
                retries.record("disable", error)
                failure = retries.showsRetry("disable") ? nil : twofaDisableError(error)
                if formWriteOutcomeUnknown(error) { refresh += 1 }
            }
        }
    }

    private func sendable(_ action: String) -> Bool {
        !busy && !trimmedCode.isEmpty && !password.isEmpty && ownerCode.canSubmit(retries, action)
    }

    @ViewBuilder private func problem(_ action: String) -> some View {
        AuthRetryNotice(state: retries, action: action)
        if let failure { WriteErrorText(message: failure) }
        if action != "setup" {
            WaitSigninCode(repo: repo, state: ownerCode, waiting: !retries.canRetry(action), disabled: busy)
        }
    }

    var body: some View {
        // One container, so the lifecycle hooks below run once and not once per row.
        VStack(alignment: .leading, spacing: 8) {
            if let msg { MutedText(msg) }
            if let step = recovery {
                if step.phase == .replaced { MutedText(RECOVERY_REPLACED) }
                if step.phase == .notShown { MutedText(RECOVERY_NOT_SHOWN) }
            }
            if let step = recovery, !step.codes.isEmpty { recoveryCodes(step) } else { currentForm }
        }
        .onChange(of: active) { _, value in onActive(value) }
        // A turn-off whose answer was lost: the status read after it says it happened.
        .onChange(of: status.value?.enabled) { _, on in if form == .disable, on == false { landed("Disabled.") } }
        .onDisappear { ownerCode.clear(); password = ""; code = "" }
        .loadTask(id: refresh, into: $status) { try await repo.api.twofaStatus() }
    }

    @ViewBuilder private func recoveryCodes(_ step: RecoveryStep) -> some View {
        StepTitle("Save your recovery codes")
        MutedText("Each works once if you lose your device — store them safely; shown only now.")
        ForEach(step.codes, id: \.self) { c in
            Text(c)
                .font(.subheadline)
                .monospaced()
        }
        Button {
            copyShareText(step.codes.joined(separator: "\n"), sensitive: true)
            msg = TOTP_CODES_COPIED
        } label: { Text(TOTP_COPY_CODES).frame(maxWidth: .infinity) }
        .buttonStyle(.bordered)
        Toggle(RECOVERY_SAVED_LABEL, isOn: Binding(
            get: { recovery?.saved ?? false },
            set: { recovery?.saved = $0 }
        ))
        .disabled(step.phase == .sending)
        if step.phase == .retry { WriteErrorText(message: RECOVERY_ACK_RETRY) }
        Button(action: finishRecovery) { Text(RECOVERY_FINISH).frame(maxWidth: .infinity) }
            .buttonStyle(.brandProminent)
            .disabled(!canFinish(step) || acknowledging)
    }

    @ViewBuilder private var currentForm: some View {
        switch form {
        case .password: passwordStep
        case .app: if let setup { appStep(setup) }
        case .code: codeStep
        case .reissue:
            StepTitle(RECOVERY_GET_NEW)
            MutedText(RECOVERY_REISSUE_WARNING)
            Field("Code from your authenticator app", text: $code, keyboard: .numberPad).disabled(busy)
            SecureInput("Current password", text: $password).disabled(busy)
            problem("reissue")
            FormButtons(label: retries.label("reissue", RECOVERY_GET_NEW), enabled: sendable("reissue"), busy: busy,
                        onConfirm: { enable("reissue") }, onCancel: close)
        case .disable:
            StepTitle("Turn off the authenticator app")
            // A recovery code can hold letters, so this keyboard is the full one.
            Field("Authenticator or recovery code", text: $code)
                .textInputAutocapitalization(.never).autocorrectionDisabled().disabled(busy)
            SecureInput("Current password", text: $password).disabled(busy)
            problem("disable")
            FormButtons(label: retries.label("disable", TOTP_TURN_OFF), enabled: sendable("disable"), busy: busy,
                        onConfirm: disable, onCancel: close)
        case .none: overview
        }
    }

    @ViewBuilder private var overview: some View {
        if status.isLoading {
            ProgressView().controlSize(.small)
        } else if status.error != nil {
            WriteErrorText(message: TWOFA_STATUS_UNAVAILABLE)
            Button("Retry") { refresh += 1 }.buttonStyle(.bordered)
        } else if status.value?.enabled == true {
            Text("On — codes are required at sign-in.").font(.subheadline)
            Button { open(.reissue) } label: { Text(RECOVERY_GET_NEW).frame(maxWidth: .infinity) }.buttonStyle(.bordered)
            Button(TOTP_TURN_OFF) { open(.disable) }
        } else {
            Button { open(.password) } label: { Text(TOTP_SETUP).frame(maxWidth: .infinity) }.buttonStyle(.brandProminent)
        }
    }

    @ViewBuilder private var passwordStep: some View {
        StepTitle(TOTP_STEP_PASSWORD)
        SecureInput("Current password", text: $password).disabled(busy)
        problem("setup")
        FormButtons(label: retries.label("setup", "Continue"),
                    enabled: !busy && !password.isEmpty && retries.canRetry("setup"), busy: busy,
                    onConfirm: begin, onCancel: close)
    }

    @ViewBuilder private func appStep(_ setup: TwoFASetupResponse) -> some View {
        StepTitle(TOTP_STEP_APP)
        Button {
            guard let url = authenticatorURL(setup.uri) else { noApp = true; return }
            // Back from the authenticator app, the person meets the field its code goes in.
            openURL(url) { opened in if opened { open(.code) } else { noApp = true } }
        } label: { Text(TOTP_OPEN_APP).frame(maxWidth: .infinity) }
        .buttonStyle(.brandProminent)
        if noApp { WriteErrorText(message: TOTP_NO_APP) }
        MutedText(TOTP_KEY_HELP)
        Text(groupedKey(setup.secret))
            .font(.subheadline)
            .monospaced()
            .textSelection(.disabled)
        // ↔ Android ui/TwoFactorSettings.kt: the secret has only the protected Copy path.
        Button {
            copyShareText(setup.secret, sensitive: true)
            keyCopied = true
        } label: { Text(keyCopied ? TOTP_KEY_COPIED : TOTP_COPY_KEY).frame(maxWidth: .infinity) }
        .buttonStyle(.bordered)
        if showQr {
            MutedText(TOTP_QR_HELP)
            if let qr = qrBitmap(setup.uri) {
                Image(uiImage: qr)
                    .interpolation(.none)
                    .resizable()
                    .scaledToFit()
                    .frame(width: 200, height: 200)
                    .padding(.vertical, 4)
                    .accessibilityLabel("Two-factor QR code")
            }
        } else {
            Button(TOTP_SHOW_QR) { showQr = true }
        }
        FormButtons(label: TOTP_ADDED, enabled: true, busy: false, prominent: false,
                    onConfirm: { open(.code) }, onCancel: close)
    }

    @ViewBuilder private var codeStep: some View {
        StepTitle(TOTP_STEP_CODE)
        MutedText(TOTP_CODE_HELP)
        Field("6-digit code", text: $code, keyboard: .numberPad)
            .textContentType(.oneTimeCode)
            .disabled(busy)
        // A lock while the person was in the authenticator app cleared the password.
        if askPassword || password.isEmpty {
            SecureInput("Current password", text: $password).disabled(busy).onAppear { askPassword = true }
        }
        problem("enable")
        if enableUnknown {
            switch checkedEnableStatus {
            case .loading: ProgressView().controlSize(.small)
            case .failed:
                WriteErrorText(message: TWOFA_STATUS_UNAVAILABLE)
                Button("Retry", action: checkEnableStatus).buttonStyle(.bordered).disabled(busy)
            case .loaded(let enabled): WriteErrorText(message: twofaEnableRecoveryNote(enabled))
            }
        }
        FormButtons(label: retries.label("enable", enableUnknown && checkedEnableStatus.value == true ? "Get recovery codes" : "Confirm & enable"),
                    enabled: sendable("enable"), busy: busy || enableUnknown,
                    onConfirm: { enable("enable") }, onCancel: close)
        if !enableUnknown { Button(TOTP_BACK) { open(.app) }.disabled(busy) }
    }

    /// Four characters at a time, so the key can be typed by hand.
    private func groupedKey(_ secret: String) -> String {
        stride(from: 0, to: secret.count, by: 4).map { String(secret.dropFirst($0).prefix(4)) }.joined(separator: " ")
    }
}

/// The heading of one step, so VoiceOver can jump to it. TWIN: Android ui/TwoFactorSettings.kt.
struct StepTitle: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View { Text(text).font(.headline).accessibilityAddTraits(.isHeader) }
}

/// One form's confirm beside its Cancel. TWIN: Android ui/TwoFactorSettings.kt.
struct FormButtons: View {
    let label: String
    let enabled: Bool
    let busy: Bool
    var prominent = true
    let onConfirm: () -> Void
    let onCancel: () -> Void
    var body: some View {
        HStack(spacing: 8) {
            if prominent {
                Button(action: onConfirm) { Text(label).frame(maxWidth: .infinity) }.buttonStyle(.brandProminent).disabled(!enabled)
            } else {
                Button(action: onConfirm) { Text(label).frame(maxWidth: .infinity) }.buttonStyle(.bordered).disabled(!enabled)
            }
            Button("Cancel", action: onCancel).disabled(busy)
        }
    }
}

/// `SigninCodeEntry` once a wait has started: the emailed code lifts the wait and never replaces the
/// password. It then stays, so the code can still be typed when the wait runs out.
/// TWIN: Android ui/TwoFactorSettings.kt.
struct WaitSigninCode: View {
    let repo: DossierMDRepository
    let state: SigninLinkState
    let waiting: Bool
    let disabled: Bool
    @State private var shown = false
    var body: some View {
        if waiting || shown {
            SigninCodeEntry(repo: repo, state: state, disabled: disabled).onAppear { shown = true }
        }
    }
}

/// Generate a QR image for a string (e.g. an otpauth:// URI) on-device — no network.
/// CoreImage substitution for the Android ZXing QRCodeWriter.
func qrBitmap(_ content: String, size: CGFloat = 480) -> UIImage? {
    let filter = CIFilter.qrCodeGenerator()
    filter.message = Data(content.utf8)
    filter.correctionLevel = "M"
    guard let output = filter.outputImage, output.extent.width > 0 else { return nil }
    let scale = size / output.extent.width
    let scaled = output.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
    let context = CIContext()
    guard let cg = context.createCGImage(scaled, from: scaled.extent) else { return nil }
    return UIImage(cgImage: cg)
}
