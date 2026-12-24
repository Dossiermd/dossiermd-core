import CoreImage.CIFilterBuiltins
import SwiftUI
import UIKit

// Port of android ui/Screens.kt — TwoFactorSettings + qrBitmap. The Android ZXing QR
// encoder becomes CoreImage's CIFilter.qrCodeGenerator (on-device — no network).
// Internal (not private like the Kotlin) because it lives in its own file per the port
// plan and is composed by SecurityScreen.swift.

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
/// TWIN: Android ui/Screens.kt FACTOR_CHANGE_DEADLINE_MS.
private let factorChangeDeadline = OfflinePolicy.formWriteDeadline + 4 * OfflinePolicy.readDeadline

/// Two-factor (TOTP) enrolment/management — twin of the web Settings TwoFactorCard.
struct TwoFactorSettings: View {
    let repo: DossierMDRepository

    @State private var refresh = 0
    @State private var status: LoadState<TwoFAStatus> = .loading
    @State private var setup: TwoFASetupResponse?
    @UntilLock private var code = ""
    @UntilLock private var password = ""
    // ↔ web lib/twoFactorRecovery.ts ↔ Android ui/TwoFactorRecovery.kt: codes and generation live
    // only here, after the replacement session published.
    @State private var recovery: RecoveryStep?
    @UntilLock private var reissueCode = ""
    @State private var acknowledging = false
    @State private var msg: String?
    @State private var messageFailure = false
    @State private var busy = false
    @State private var enableUnknown = false
    @State private var checkedEnableStatus: LoadState<Bool> = .loading
    @StateObject private var retries = AuthRetryState()
    @StateObject private var ownerCode = SigninLinkState()

    // TWIN: Android ui/Screens.kt checkEnableStatus; web SecurityCards.tsx enable proof.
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
            if status == 204 || status == 409 { refresh += 1 }
        }
    }

    var body: some View {
        let enabled = status.value?.enabled == true

        Text("Two-factor authentication").font(.body)
        MutedText("Require a one-time code from an authenticator app at sign-in.")
        AuthRetryNotice(state: retries, action: "setup")
        AuthRetryNotice(state: retries, action: "enable")
        AuthRetryNotice(state: retries, action: "disable")
        AuthRetryNotice(state: retries, action: "reissue")
        if let msg {
            if messageFailure { WriteErrorText(message: msg) } else { MutedText(msg) }
        }

        if enableUnknown {
            switch checkedEnableStatus {
            case .loading: ProgressView().controlSize(.small)
            case .failed:
                WriteErrorText(message: TWOFA_STATUS_UNAVAILABLE)
                Button("Retry", action: checkEnableStatus).buttonStyle(.bordered).disabled(busy)
            case .loaded(let enabled): WriteErrorText(message: twofaEnableRecoveryNote(enabled))
            }
        }

        if let step = recovery {
            if step.phase == .replaced { MutedText(RECOVERY_REPLACED) }
            if step.phase == .notShown { MutedText(RECOVERY_NOT_SHOWN) }
            if !step.codes.isEmpty {
                SectionCard("Save your recovery codes") {
                    MutedText("Each works once if you lose your device — store them safely; shown only now.")
                    ForEach(step.codes, id: \.self) { c in
                        Text(c)
                            .font(.subheadline)
                            .monospaced()
                    }
                    Toggle(RECOVERY_SAVED_LABEL, isOn: Binding(
                        get: { recovery?.saved ?? false },
                        set: { recovery?.saved = $0 }
                    ))
                    .disabled(step.phase == .sending)
                    if step.phase == .retry { WriteErrorText(message: RECOVERY_ACK_RETRY) }
                    Button(RECOVERY_FINISH, action: finishRecovery)
                        .buttonStyle(.bordered)
                        .disabled(!canFinish(step) || acknowledging)
                }
            }
        }

        Group {
            if status.isLoading && setup == nil {
                ProgressView().controlSize(.small)
            } else if status.error != nil && setup == nil {
                WriteErrorText(message: TWOFA_STATUS_UNAVAILABLE)
                Button("Retry") { refresh += 1 }.buttonStyle(.bordered).disabled(busy)
            } else if enabled && !enableUnknown && setup == nil {
                Text("On — codes are required at sign-in.").font(.subheadline)
                SecureInput("Current password", text: $password).disabled(busy)
                SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                Field("Enter a current code to disable", text: $code, keyboard: .numberPad)
                    .disabled(busy)
                Button {
                    guard !busy, ownerCode.canSubmit(retries, "disable"), !password.isEmpty else { return }
                    busy = true
                    msg = nil
                    messageFailure = false
                    Task {
                        defer { busy = false }
                        do {
                            let request = TwoFACodeRequest(code: code.trimmingCharacters(in: .whitespaces),
                                current_password: password)
                            try await ownerCode.perform(repo, request) { body in
                                try await boundedFormWrite(deadline: factorChangeDeadline) { try await repo.twofaDisable(body) }
                            }
                            retries.clear("disable")
                            code = ""
                            password = ""
                            recovery = nil
                            refresh += 1
                            msg = "Disabled."
                        } catch is CancellationError { return
                        } catch {
                            messageFailure = true
                            retries.record("disable", error)
                            msg = retries.showsRetry("disable") ? nil : twofaDisableError(error)
                            if formWriteOutcomeUnknown(error) { refresh += 1 }
                        }
                    }
                } label: {
                    Text(retries.label("disable", "Disable")).frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy || code.trimmingCharacters(in: .whitespaces).isEmpty || password.isEmpty || !ownerCode.canSubmit(retries, "disable"))
                // "Get new recovery codes": a new explicit mutation with fresh password + factor
                // proof, never a retry of an earlier enable. ↔ web SecurityCards ↔ Android.
                MutedText(RECOVERY_REISSUE_WARNING)
                Field("Code for new recovery codes", text: $reissueCode, keyboard: .numberPad)
                    .disabled(busy)
                Button {
                    guard !busy, ownerCode.canSubmit(retries, "reissue"), !password.isEmpty else { return }
                    busy = true
                    msg = nil
                    messageFailure = false
                    Task {
                        defer { busy = false }
                        do {
                            let request = TwoFAEnableRequest(code: reissueCode.trimmingCharacters(in: .whitespaces), current_password: password)
                            let r = try await ownerCode.perform(repo, request) { body in
                                try await boundedFormWrite(deadline: factorChangeDeadline) { try await repo.twofaEnable(body) }
                            }
                            retries.clear("reissue")
                            recovery = r.map { recoveryStepFrom($0.recovery_codes, $0.recovery_generation) } ?? recoveryStepNotShown()
                            reissueCode = ""
                            password = ""
                            refresh += 1
                        } catch is CancellationError { return
                        } catch {
                            messageFailure = true
                            retries.record("reissue", error)
                            msg = retries.showsRetry("reissue") ? nil : twofaEnableError(error)
                        }
                    }
                } label: {
                    Text(retries.label("reissue", RECOVERY_GET_NEW)).frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy || reissueCode.trimmingCharacters(in: .whitespaces).isEmpty || password.isEmpty || !ownerCode.canSubmit(retries, "reissue"))
            } else if let setup {
                MutedText("Scan this with your authenticator app, then enter the 6-digit code. Or type the secret in manually.")
                if let qr = qrBitmap(setup.uri) {
                    Image(uiImage: qr)
                        .interpolation(.none)
                        .resizable()
                        .scaledToFit()
                        .frame(width: 200, height: 200)
                        .padding(.vertical, 4)
                        .accessibilityLabel("Two-factor QR code")
                }
                Text(setup.secret)
                    .font(.subheadline)
                    .monospaced()
                    .textSelection(.disabled)
                // ↔ Android ui/Screens.kt: the secret has only the protected Copy path.
                Button("Copy") {
                    copyShareText(setup.secret, sensitive: true)
                    messageFailure = false
                    msg = "Secret copied"
                }
                .buttonStyle(.bordered)
                .accessibilityLabel("Copy setup secret")
                .disabled(busy)
                Field("Code from app", text: $code, keyboard: .numberPad)
                    .disabled(busy)
                SecureInput("Current password", text: $password)
                    .disabled(busy)
                SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                HStack(spacing: 8) {
                    Button {
                        guard !busy, ownerCode.canSubmit(retries, "enable") else { return }
                        busy = true
                        msg = nil
                        messageFailure = false
                        Task {
                            defer { busy = false }
                            do {
                                let request = TwoFAEnableRequest(code: code.trimmingCharacters(in: .whitespaces), current_password: password)
                                let r = try await ownerCode.perform(repo, request) { body in
                                    try await boundedFormWrite(deadline: factorChangeDeadline) { try await repo.twofaEnable(body) }
                                }
                                retries.clear("enable")
                                recovery = r.map { recoveryStepFrom($0.recovery_codes, $0.recovery_generation) } ?? recoveryStepNotShown()
                                self.setup = nil
                                enableUnknown = false
                                code = ""
                                password = ""
                                refresh += 1
                                msg = "Enabled."
                            } catch is CancellationError { return
                            } catch {
                                messageFailure = true
                                retries.record("enable", error)
                                msg = retries.showsRetry("enable") ? nil : twofaEnableError(error)
                                if formWriteOutcomeUnknown(error) { enableUnknown = true; checkEnableStatus() }
                            }
                        }
                    } label: {
                        Text(retries.label("enable", enableUnknown && checkedEnableStatus.value == true ? "Get recovery codes" : "Confirm & enable")).frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(busy || code.trimmingCharacters(in: .whitespaces).isEmpty || password.isEmpty || !ownerCode.canSubmit(retries, "enable"))
                    Button("Cancel") {
                        ownerCode.clear()
                        retries.clearAll()
                        self.setup = nil
                        code = ""
                        password = ""
                        enableUnknown = false
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandPrimary)
                    .disabled(busy || enableUnknown)
                }
            } else {
                // Setup needs the current password; it writes only a pending secret.
                SecureInput("Current password", text: $password).disabled(busy)
                Button {
                    guard !busy, !password.isEmpty, retries.canRetry("setup") else { return }
                    busy = true
                    msg = nil
                    messageFailure = false
                    Task {
                        defer { busy = false }
                        do {
                            setup = try await boundedFormWrite { try await repo.twofaSetup(TwoFASetupRequest(current_password: password)) }
                            retries.clear("setup")
                            msg = nil
                        } catch is CancellationError { return
                        } catch {
                            messageFailure = true
                            retries.record("setup", error)
                            msg = retries.showsRetry("setup") ? nil : (formWriteOutcomeUnknown(error) ? UNCONFIRMED_WRITE_MESSAGE
                                : formWriteFailureMessage(error, "Could not start setup."))
                        }
                    }
                } label: {
                    Text(retries.label("setup", "Set up two-factor authentication")).frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy || password.isEmpty || !retries.canRetry("setup"))
            }
        }
        .onDisappear { ownerCode.clear(); password = ""; code = "" }
        .loadTask(id: refresh, into: $status) { try await repo.api.twofaStatus() }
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
