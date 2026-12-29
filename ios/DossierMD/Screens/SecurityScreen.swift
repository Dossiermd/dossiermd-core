import SwiftUI
import UIKit

// Port of android ui/Screens.kt — SecurityScreen + its private helpers
// (BiometricLockSettings, PinSetupDialog, PinField, ReissueRecoveryDialog).
// Kotlin names verbatim (ios/PORTING.md). Form dialogs are `.sheet`s.

/**
 * Security — the one home for account protection: password, second checks (on their own screen,
 * SignInProtection.swift), app lock and the
 * encryption-key explainer (parity with the web Security page). Reached from the drawer's
 * System group and from a pointer in Settings.
 */
struct SecurityScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    var onOpenData: () -> Void = {}
    var onOpenHelp: () -> Void = {}
    var onOpenProtection: () -> Void = {}

    @State private var changePwOpen = false
    @State private var holdToast: String?
    @State private var changeEmailOpen = false
    @State private var verifyEmailOpen = false
    /// The new address, once the open verify sheet asks for the code of a change instead.
    @State private var verifyBecameChange: String?
    @State private var pendingEmailCode: String?
    @State private var emailBusy = false
    @State private var emailError: String?
    @State private var emailNote: String?
    @ObservedObject private var offline = OfflineState.shared
    // Unsent entries, for the change-email warning: a change signs out, which deletes them.
    @State private var unsentWarning: String?
    @State private var reissueOpen = false
    // Units whose reissue answer was lost ([reissueUnconfirmed]): kept here, not in the dialog, so
    // closing the dialog does not drop the warning.
    @State private var reissueUnconfirmedUnits: Set<String> = []
    // Recovery-phrase check (redemption path): read-only, so any member can confirm their saved
    // phrase still unwraps the key.
    @UntilLock private var checkPhrase = ""
    @State private var checkResult: Bool?
    @State private var checking = false
    @State private var checkError: String?
    @StateObject private var retries = AuthRetryState()

    /// A new read of `/me`, never one already under way: that one may still name an address another
    /// device has replaced. TWIN: Android ui/Screens.kt `refreshEmail`.
    private func refreshEmail() {
        Task {
            do { _ = try await vm.refreshProfile() } catch { vm.reloadSession() }
        }
    }

    private func changeEmailDialog(_ pending: String?, close: @escaping () -> Void) -> some View {
        ChangeEmailDialog(
            repo: vm.repo,
            unsentWarning: unsentWarning,
            // Changing the email bumps token_version — every session is invalidated, so sign out.
            onChanged: { close(); vm.logout() },
            onDismiss: close,
            pendingEmail: pending,
            enabled: !offline.offline,
            onIssued: refreshEmail,
            familyId: session.activeFamilyId,
            me: session.me
        )
        .task { unsentWarning = await vm.signOutQueueLine() }
    }

    var body: some View {
        let repo = vm.repo
        // Reissuing the recovery phrase rotates the unit key's recovery wrap — a family-management
        // action, so it's owner/admin only (matches the server guard + the web surface).
        let canReissue = canManage(session)
        let emailEditable = !offline.offline
        let emailStatus = session.me.email_status
        ScreenColumn("Security") {
            // reset / recovery / released recovery (UI/RecoveryEscrow.swift `holdBanner`); a
            // released recovery has no release time left. TWIN: web SecurityCards `ResetHoldBanner`.
            if ResetHoldBanner.banner(kind: session.me.reset_hold_kind, releaseAt: session.me.reset_hold_release_at) != nil {
                ResetHoldBanner(vm: vm, kind: session.me.reset_hold_kind, releaseAt: session.me.reset_hold_release_at,
                                onCancelled: { holdToast = $0 })
            }
            KeysReleasedNotice(session: session)
            SignInProtectionCard(repo: repo, offline: offline.offline, onOpen: onOpenProtection)
            SectionCard("Email address") {
                MutedText(
                    "The email you sign in with — currently \(session.me.email). Changing it signs you " +
                    "out of every device; sign back in with the new address."
                )
                if let badge = emailBadge(emailStatus) {
                    let tone: Tone = emailStatus == "verified" ? .SAGE : .OCHRE
                    Text(badge)
                        .font(.caption)
                        .foregroundStyle(toneColor(tone))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(toneTint(tone)))
                }
                if canVerify(emailStatus) {
                    Button(retries.label("verify", "Verify")) {
                        guard emailEditable, !emailBusy, retries.canRetry("verify") else { return }
                        emailBusy = true
                        emailError = nil
                        Task {
                            defer { emailBusy = false }
                            do {
                                _ = try await repo.api.startEmailVerify()
                                retries.clear("verify")
                                refreshEmail()
                                verifyBecameChange = nil
                                verifyEmailOpen = true
                            } catch is CancellationError {
                                return
                            } catch {
                                retries.record("verify", error)
                                emailError = retries.showsRetry("verify") ? nil
                                    : friendlyWriteError(error, "Could not start email verification.")
                            }
                        }
                    }
                    .disabled(!emailEditable || emailBusy || !retries.canRetry("verify"))
                }
                if let pending = session.me.pending_email {
                    MutedText("\(PENDING_COPY): \(pending)")
                    Button("Enter code") {
                        pendingEmailCode = pending
                        changeEmailOpen = true
                    }
                    .disabled(!emailEditable || emailBusy)
                    Button(retries.label("resend", RESEND_COPY)) {
                        guard emailEditable, !emailBusy, retries.canRetry("resend") else { return }
                        emailBusy = true
                        emailError = nil
                        emailNote = nil
                        Task {
                            defer { emailBusy = false }
                            do {
                                _ = try await repo.api.resendEmailCode()
                                retries.clear("resend")
                                refreshEmail()
                                emailNote = "Sent."
                            } catch is CancellationError {
                                return
                            } catch {
                                retries.record("resend", error)
                                emailError = retries.showsRetry("resend") ? nil
                                    : friendlyWriteError(error, "Couldn't send a new code. Try again.")
                            }
                        }
                    }
                    .disabled(!emailEditable || emailBusy || !retries.canRetry("resend"))
                    Button(retries.label("cancel", CANCEL_CHANGE_COPY)) {
                        guard emailEditable, !emailBusy, retries.canRetry("cancel") else { return }
                        emailBusy = true
                        emailError = nil
                        emailNote = nil
                        Task {
                            defer { emailBusy = false }
                            do {
                                try await repo.api.cancelEmailChange()
                                retries.clear("cancel")
                                refreshEmail()
                                emailNote = CHANGE_CANCELLED_COPY
                            } catch is CancellationError {
                                return
                            } catch {
                                retries.record("cancel", error)
                                emailError = retries.showsRetry("cancel") ? nil
                                    : friendlyWriteError(error, CANCEL_CHANGE_FAILED_COPY)
                            }
                        }
                    }
                    .disabled(!emailEditable || emailBusy || !retries.canRetry("cancel"))
                }
                if let emailNote { Text(emailNote) }
                AuthRetryNotice(state: retries, action: "verify")
                AuthRetryNotice(state: retries, action: "resend")
                AuthRetryNotice(state: retries, action: "cancel")
                if let emailError {
                    Text(emailError)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                if offline.offline { MutedText("Connect to the internet to change your email.") }
                Button {
                    pendingEmailCode = nil
                    emailNote = nil
                    changeEmailOpen = true
                } label: {
                    Text("Change email").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(!emailEditable || emailBusy)
            }
            SectionCard("Password") {
                Button {
                    changePwOpen = true
                } label: {
                    Text("Change password").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            SectionCard("App lock") { BiometricLockSettings(vm: vm) }
            SectionCard("Devices") { DevicesCard(vm: vm, session: session) }
            SecurityActivityCard(repo: repo, accountId: session.me.id)
            SectionCard("Encryption keys") {
                MutedText(
                    "Your medical data is encrypted with a key unique to your family. " +
                    "DossierMD's service can decrypt data to run features you use. " +
                    "Access goes through an audited boundary. " +
                    "Keep-private items are excluded from sharing and the assistant. " +
                    "Your recovery phrase is a last-resort way to restore access."
                )
                MutedText(
                    "Your recovery phrase was shown once when you created your account. For your " +
                    "security it isn't stored anywhere we can read, so it can't be shown again — " +
                    "keep the copy you saved somewhere safe."
                )
                // Redemption path: confirm the saved phrase actually unwraps the key (read-only).
                MultilineField("Check your recovery phrase", text: $checkPhrase, minLines: 2)
                    .onChange(of: checkPhrase) { _, _ in checkResult = nil }
                Button {
                    guard !checking, retries.canRetry("check") else { return }
                    checking = true
                    checkError = nil
                    Task {
                        defer { checking = false }
                        do {
                            checkResult = try await checkRecoveryPhrase(
                                api: repo.api,
                                familyId: session.activeFamilyId,
                                phrase: checkPhrase.trimmingCharacters(in: .whitespacesAndNewlines))
                            retries.clear("check")
                        } catch {
                            retries.record("check", error)
                            checkError = authErrorMessage(error) ?? "Couldn't check your recovery phrase. Try again."
                        }
                    }
                } label: {
                    Text(checking ? "Checking…" : retries.label("check", "Check phrase")).frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(checkPhrase.trimmingCharacters(in: .whitespaces).isEmpty || checking || !retries.canRetry("check"))
                AuthRetryNotice(state: retries, action: "check")
                if !retries.showsRetry("check"), let checkError { WriteErrorText(message: checkError) }
                if let valid = checkResult {
                    Text(
                        valid
                            ? "✓ That's the correct phrase — it unlocks this family's key."
                            : "✗ That phrase doesn't match this family. Check for a mistyped or missing word."
                    )
                    .font(.footnote)
                    .foregroundStyle(valid ? Color.brandPrimary : Color.brandDestructive)
                }
                if canReissue {
                    Button {
                        reissueOpen = true
                    } label: {
                        Text("Reissue recovery phrase").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    MutedText(
                        "Lost or exposed your phrase? Generate a fresh one — the old phrase stops " +
                        "working immediately, and your data is untouched."
                    )
                    if reissueUnconfirmedUnits.contains(session.activeFamilyId) {
                        Text(REISSUE_UNCONFIRMED_NOTICE)
                            .font(.footnote)
                            .foregroundStyle(Color.brandDestructive)
                    }
                }
                Button(action: onOpenData) {
                    Text("Download a portable copy of your data").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                Button(action: onOpenHelp) {
                    Text("How your encryption works").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            ZeroKnowledgeCustodyCard(repo: repo, familyId: session.activeFamilyId, userEmail: session.me.email, canManage: canReissue, me: session.me)
            FamilyKeyChangeCard(repo: repo, session: session, onPhraseSaved: { vm.reloadSession() })
                .id(session.activeFamilyId)
        }
        .toast(message: $holdToast)
        .sheet(isPresented: $changePwOpen) {
            ChangePasswordDialog(
                repo: repo,
                familyId: session.activeFamilyId,
                me: session.me,
                onDismiss: { changePwOpen = false }
            )
        }
        // Captured on purpose: nothing else in `body` reads it, so without the capture the sheet would
        // open on the value from before the tap, and "Enter code" would ask for a new address.
        .sheet(isPresented: $changeEmailOpen, onDismiss: refreshEmail) { [pendingEmailCode] in
            changeEmailDialog(pendingEmailCode) { changeEmailOpen = false }
        }
        .sheet(isPresented: $verifyEmailOpen, onDismiss: refreshEmail) {
            if let pending = verifyBecameChange {
                changeEmailDialog(pending) { verifyEmailOpen = false }
            } else {
                VerifyEmailDialog(
                    repo: repo,
                    email: session.me.email,
                    enabled: emailEditable,
                    onVerified: { refreshEmail(); verifyEmailOpen = false },
                    onDismiss: { verifyEmailOpen = false },
                    onIssued: refreshEmail
                )
            }
        }
        // The code being entered is now for a change started on another device; without one, the
        // sheet asks for the verify code again. TWIN: Android.
        .onChange(of: session.me.pending_email) { _, pending in
            if verifyEmailOpen { verifyBecameChange = pending }
        }
        .onChange(of: "\(session.me.id)|\(session.activeFamilyId)", initial: true) { _, owner in retries.changeOwner(owner) }
        .onChange(of: emailNote) { _, note in
            if let note { announce(note) }
        }
        .sheet(isPresented: $reissueOpen) {
            ReissueRecoveryDialog(
                repo: repo,
                familyId: session.activeFamilyId,
                unconfirmed: $reissueUnconfirmedUnits,
                onDismiss: { reissueOpen = false },
                me: session.me,
                onReissued: { vm.reloadSession() } // Me stops asking for a phrase.
            )
        }
    }
}

// --- App lock -----------------------------------------------------------------

private struct BiometricLockSettings: View {
    @ObservedObject var vm: MainViewModel

    @State private var showPinSetup = false

    var body: some View {
        // iOS cannot block screenshots; the switcher cover mirrors Android's Recents protection.
        MutedText(
            "DossierMD always hides app contents in the app switcher. This does not block screenshots."
        )
        MutedText(
            "While the app lock is on and DossierMD is locked, Lock Screen widgets show nothing. " +
            "Home Screen widgets keep showing their last values. Today View counts as the Home Screen, and iOS " +
            "can open it on a locked phone: to stop that, turn off Today View and Search under " +
            "Allow Access When Locked in the phone's settings."
        )

        // Biometric lock — hidden while the PIN lock is on (the two are mutually exclusive).
        let canUse = vm.biometricCapability == AppLock.Capability.AVAILABLE
        if !vm.pinLockEnabled {
            if canUse || vm.biometricEnabled {
                ToggleRow(label: "Biometric app lock", checked: vm.biometricEnabled) { on in
                    if on { vm.enableBiometric() } else { vm.disableBiometric() }
                }
                MutedText(
                    "Require Face ID or Touch ID to open DossierMD. Your session is " +
                    "encrypted on this device and can only be unlocked by you — your password " +
                    "isn't stored."
                )
            } else {
                MutedText(
                    vm.biometricCapability == .NONE_ENROLLED
                        ? "Set up Face ID or Touch ID in your device settings to enable app lock."
                        : "This device has no Face ID or Touch ID, so app lock isn't available."
                )
            }
        }

        // PIN lock with an OPTIONAL duress PIN. Needs no biometric hardware, and — unlike
        // Face ID, which a coercer can force — a duress PIN can open an empty decoy.
        if !vm.biometricEnabled {
            ToggleRow(label: "PIN app lock", checked: vm.pinLockEnabled) { on in
                if on { showPinSetup = true } else { vm.disablePinLock() }
            }
            MutedText(
                "Open DossierMD with a numeric PIN. You can also set a separate duress PIN that " +
                "opens an empty, logged-out app — for when you're forced to unlock. Your real " +
                "data stays sealed on the device and reappears when you enter your real PIN."
            )
        }

        // Shared auto-lock timeout — applies to whichever lock is on.
        if vm.biometricEnabled || vm.pinLockEnabled {
            Text("Auto-lock")
                .font(.footnote)
                .fontWeight(.semibold)
            ChipRow(
                options: [("0", "Instant"), ("1", "1 min"), ("5", "5 min"), ("15", "15 min")],
                selected: String(vm.lockTimeoutMinutes)
            ) { v in
                vm.setLockTimeout(Int(v) ?? 1)
            }
        }
        if let err = vm.lockError ?? vm.pinError {
            Text(err)
                .font(.footnote)
                .foregroundStyle(Color.brandDestructive)
        }

        // Present the PIN set-up as a sheet (form dialog); anchoring it here keeps
        // the whole lock settings block one drop-in view like the Kotlin composable.
        Color.clear
            .frame(height: 0)
            .sheet(isPresented: $showPinSetup) {
                PinSetupDialog(
                    onDismiss: { showPinSetup = false },
                    onConfirm: { real, duress in
                        vm.enablePinLock(real, duress)
                        showPinSetup = false
                    }
                )
            }
    }
}

/// Set-up dialog for the PIN lock (+ optional duress PIN). Numeric fields, all validated locally
/// before [onConfirm]; the actual sealing happens in [MainViewModel.enablePinLock].
private struct PinSetupDialog: View {
    let onDismiss: () -> Void
    let onConfirm: (String, String?) -> Void

    @UntilLock private var pin = ""
    @UntilLock private var confirm = ""
    @UntilLock private var duress = ""
    @State private var error: String?

    private func digits(_ v: String) -> String { String(v.filter(\.isNumber).prefix(12)) }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        PinField(label: "PIN (min 4 digits)", value: pin) { pin = digits($0) }
                        PinField(label: "Confirm PIN", value: confirm) { confirm = digits($0) }
                        MutedText(
                            "Optional duress PIN — entering it opens an empty, logged-out app instead of " +
                            "your data. Leave blank to skip."
                        )
                        PinField(label: "Duress PIN (optional)", value: duress) { duress = digits($0) }
                        MutedText(
                            "Home screen widgets keep showing your last values while DossierMD is locked, and " +
                            "go blank when you enter the duress PIN. Someone watching could tell that the " +
                            "empty app is a decoy. To avoid that, remove the DossierMD widgets."
                        )
                        MutedText(
                            "A filler blob is stored either way, so what's on disk never reveals whether " +
                            "a duress PIN is armed."
                        )
                        if let error {
                            Text(error)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Set a PIN")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Enable") {
                        error = pin.count < PIN_MIN_DIGITS
                            ? "Use at least \(PIN_MIN_DIGITS) digits."
                            : pin != confirm
                                ? "PINs don't match."
                                : (!duress.isEmpty && duress == pin)
                                    ? "The duress PIN must differ from your PIN."
                                    : (!duress.isEmpty && duress.count < PIN_MIN_DIGITS)
                                        ? "The duress PIN needs at least \(PIN_MIN_DIGITS) digits."
                                        : nil
                        if error == nil { onConfirm(pin, duress.isEmpty ? nil : duress) }
                    }
                    .fontWeight(.semibold)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

private struct PinField: View {
    let label: String
    let value: String
    let onChange: (String) -> Void

    var body: some View {
        SecureInput(label, text: Binding(get: { value }, set: onChange), keyboard: .numberPad)
    }
}

// --- Signed-in devices ---------------------------------------------------------

/**
 * Signed-in devices (sessions): every install that has signed in to this account, with
 * per-device sign-out — twin of the web Security page's DevicesCard. New-device sign-ins
 * email an alert + drop a bell notification; revoking a device kills its session
 * immediately. "Sign out everywhere" also kills THIS session, so
 * on success it clears the local session and returns to login (vm.logout).
 */
// Twins: web DevicesCard ↔ Android DevicesUiOwner. No install identifier enters this key.
struct DevicesHistoryOwner: Hashable {
    var repository: ObjectIdentifier
    var sessionGeneration: Int?
    var accountId: String
    var familyId: String
    var role: String

    init(repository: ObjectIdentifier, sessionGeneration: Int?, accountId: String, familyId: String, role: String) {
        self.repository = repository
        self.sessionGeneration = sessionGeneration
        self.accountId = accountId
        self.familyId = familyId
        self.role = role
    }

    init(repo: DossierMDRepository, session: Session) {
        self.init(repository: ObjectIdentifier(repo), sessionGeneration: repo.tokens.refreshOwner()?.generation,
                  accountId: session.me.id, familyId: session.activeFamilyId, role: session.role)
    }
}

// Owns only this card's transient state. The existing token store supplies session identity.
@MainActor
final class DevicesHistoryState: ObservableObject {
    let owner: DevicesHistoryOwner
    @Published var devices: LoadState<[DeviceOut]> = .loading
    @Published var confirmAll = false
    @Published var busy = false
    @Published var message: String?
    @Published var apiTokens: [ApiTokenOut]?
    @Published var refresh = 0
    private var visible = false
    private var generation = 0

    init(owner: DevicesHistoryOwner) { self.owner = owner }
    func appear() { visible = true }
    func disappear() {
        visible = false
        generation += 1
        devices = .loading
        confirmAll = false
        busy = false
        message = nil
        apiTokens = nil
    }
    private func current(_ capture: Int, _ live: DevicesHistoryOwner?) -> Bool {
        visible && generation == capture && owner.sessionGeneration != nil && live == owner && !Task.isCancelled
    }

    func load(currentOwner: () -> DevicesHistoryOwner?, request: @escaping () async throws -> [DeviceOut]) async {
        let capture = generation
        guard current(capture, currentOwner()) else { return }
        devices = .loading
        let result = await LoadState<[DeviceOut]>.bounded(request)
        guard current(capture, currentOwner()), let result else { return }
        devices = result
    }

    func loadKeys(currentOwner: () -> DevicesHistoryOwner?, request: @escaping () async throws -> [ApiTokenOut]) async {
        let capture = generation
        guard current(capture, currentOwner()) else { return }
        apiTokens = nil
        let result = await LoadState<[ApiTokenOut]>.bounded(request)
        guard current(capture, currentOwner()) else { return }
        apiTokens = result?.value
    }

    func revoke(all: Bool, currentOwner: () -> DevicesHistoryOwner?, request: () async throws -> Void,
                logout: () -> Void) async {
        let capture = generation
        guard !busy, current(capture, currentOwner()) else { return }
        busy = true
        message = nil
        do {
            try await request()
            guard current(capture, currentOwner()) else { return }
            busy = false
            if all { logout() } else {
                message = "Device signed out."
                refresh += 1
            }
        } catch {
            guard current(capture, currentOwner()) else { return }
            busy = false
            if OfflinePolicy.isSessionRejected(error) {
                generation += 1
                devices = .failed("Access to signed-in devices was rejected. Retry before showing protected device details again.")
                confirmAll = false
                apiTokens = nil
            } else {
                message = securityHoldMessage(error) ?? (all ? "Could not sign out everywhere." : "Could not sign out the device.")
            }
        }
    }
}

// Actual row presentation, exercised by DevicesHistoryTests with the canonical date helpers.
// Twins: web SecurityCards.tsx ↔ Android DevicesScreen.kt.
func deviceHistoryLines(_ device: DeviceOut, _ rows: [DeviceOut]) -> [String] {
    [
        platformName(device.platform),
        deviceRowReference(device, rows).map { "Device reference \($0)" },
        deviceSoftwareLine(device.os_name, device.browser_name),
        "First seen \(fmtDateTime(device.created_at))",
        "Last active \(fmtDateTime(device.last_seen_at))",
        deviceIpLine(device.last_ip, device.ip_source),
    ].compactMap { $0 }
}

private struct DevicesCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session

    var body: some View {
        if !vm.locked, case .LoggedIn = vm.auth {
            let owner = DevicesHistoryOwner(repo: vm.repo, session: session)
            DevicesCardContent(vm: vm, session: session, owner: owner).id(owner)
        }
    }
}

private struct DevicesCardContent: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @StateObject private var state: DevicesHistoryState
    @ObservedObject private var offline = OfflineState.shared
    @State private var unsent: String?

    init(vm: MainViewModel, session: Session, owner: DevicesHistoryOwner) {
        self.vm = vm
        self.session = session
        _state = StateObject(wrappedValue: DevicesHistoryState(owner: owner))
    }

    private func currentOwner() -> DevicesHistoryOwner? {
        guard !vm.locked, case .LoggedIn(let live) = vm.auth else { return nil }
        return DevicesHistoryOwner(repo: vm.repo, session: live)
    }

    private func revoke(_ id: String) {
        let repo = vm.repo
        Task { @MainActor in
            await state.revoke(all: false, currentOwner: currentOwner,
                               request: { try await repo.revokeDevice(id) }, logout: {})
        }
    }

    private func revokeAll() {
        let repo = vm.repo
        Task { @MainActor in
            await state.revoke(all: true, currentOwner: currentOwner,
                               request: { try await repo.revokeAllDevices() }, logout: { vm.logout() })
        }
    }

    /// The "Sign out everywhere?" message: what survives a sign-out and what it deletes, said only
    /// when it applies.
    private var signOutAllMessage: String {
        var message = "Every device — including this one — is signed out immediately. You'll need to sign in again."
        if session.flag("public_api"),
           state.apiTokens?.contains(where: { $0.revoked_at == nil && !isApiTokenExpired($0) }) == true {
            message += " This doesn't revoke your API keys — you can revoke them in Settings."
        }
        if session.flag("mcp_connector") { message += " " + SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE }
        if let unsent { message += "\n\n" + unsent }
        return message
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            MutedText(
                "Where you're signed in. We email you when a device we haven't seen before signs " +
                "in — if one of these isn't yours, sign it out and change your password."
            )
            if let message = state.message { MutedText(message) }
            Group {
                ListState(state: state.devices, empty: "No signed-in devices recorded yet.",
                          failed: "Could not load devices. \(state.devices.error ?? "")",
                          onRetry: { state.refresh += 1 }) { list in
                    ForEach(list) { d in
                        RowItem(
                            title: d.label,
                            subtitle: deviceHistoryLines(d, list).joined(separator: "\n"),
                            trailing: {
                                if d.current == true {
                                    Text("This device")
                                        .font(.caption2).fontWeight(.semibold)
                                        .foregroundStyle(Color.brandPrimary)
                                        .padding(.horizontal, 8).padding(.vertical, 2)
                                        .background(Capsule().fill(Color.brandPrimary.opacity(0.1)))
                                } else {
                                    Button("Sign out") { revoke(d.id) }
                                        .disabled(state.busy)
                                        .accessibilityLabel("Sign out \(d.label)" +
                                            (deviceRowReference(d, list).map { ", Device reference \($0)" } ?? ""))
                                }
                            }
                        )
                    }
                }
            }
            Button {
                Task {
                    unsent = await vm.signOutQueueLine()
                    state.confirmAll = true
                }
            } label: {
                Text("Sign out everywhere").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(state.busy)
            .confirmDialog(
                "Sign out everywhere?", isPresented: $state.confirmAll,
                message: signOutAllMessage,
                confirmLabel: "Sign out everywhere", onConfirm: revokeAll
            )
        }
        .onAppear { state.appear() }
        .onDisappear { state.disappear() }
        .task(id: "\(state.refresh)|\(offline.recoveryVersion)") {
            let repo = vm.repo
            await state.load(currentOwner: currentOwner) { try await repo.devices() }
        }
        .task(id: state.confirmAll && session.flag("public_api")) {
            state.apiTokens = nil
            guard state.confirmAll, session.flag("public_api") else { return }
            let repo = vm.repo
            // Twins: web SecurityCards.tsx and Android DevicesScreen.kt; failures only omit the note.
            await state.loadKeys(currentOwner: currentOwner) { try await repo.apiTokens() }
        }
    }
}

/// Human name for a device's platform tag (mirrors the web DevicesCard).
private func platformName(_ p: String?) -> String? {
    switch p {
    case "android": return "Android"
    case "ios": return "iPhone / iPad"
    case "web": return "Web"
    default: return nil
    }
}

// --- Recovery-phrase reissue -----------------------------------------------------

/// Said while a unit's reissue outcome is unknown (twin of the web
/// RecoveryPhraseCard notice). The server voids the old phrase and commits BEFORE it answers with the
/// only copy of the new one, so when the answer is lost the old phrase may already be dead — "check
/// your password" there sent the user away still trusting it.
let REISSUE_UNCONFIRMED_NOTICE = "We couldn't confirm the reissue. Your previous recovery phrase may no longer work — " +
    "verify it with \u{201C}Check your recovery phrase\u{201D} on the Security page. If it doesn't " +
    "work, reissue again to get a new one."

/// The units whose reissue answer was lost, after an attempt for [familyId] ended ([failure] nil =
/// a new phrase was shown). Twin of the web RecoveryPhraseCard `unconfirmed`: sticky until a reissue
/// for that unit lands, because a later refusal (a mistyped password, a 429) is only the RETRY being
/// refused and says nothing about the lost attempt. Replacing the warning with that refusal had the
/// user cancel believing nothing changed while the old phrase was void.
func reissueUnconfirmed(_ units: Set<String>, familyId: String, failure: Error?) -> Set<String> {
    guard let failure else { return units.subtracting([familyId]) }
    if failure is ReauthPasskeyRefusal { return units } // the passkey prompt failed; nothing was sent
    return outcomeUnknown(failure) ? units.union([familyId]) : units
}

/// What a failed reissue attempt says under the password: only DossierMD's own refusal, which changed
/// nothing. A lost answer is [REISSUE_UNCONFIRMED_NOTICE]'s to say (nil here).
func reissueFailureMessage(_ error: Error) -> String? {
    if let message = authErrorMessage(error) { return message }
    if let held = securityHoldMessage(error) { return held }
    if let refusal = error as? ReauthPasskeyRefusal { return refusal.message }
    if let factor = reauthFactorMessage(error) { return factor }
    if outcomeUnknown(error) { return nil }
    return "Couldn't reissue — check your password."
}

/// A new recovery phrase, shown once.
struct NewRecoveryPhrase: View {
    let phrase: String

    var body: some View {
        Text(
            "Write this down and store it somewhere safe. For your security it won't " +
            "be shown again."
        )
        .font(.subheadline)
        .fontWeight(.semibold)
        Text(phrase)
            .font(.headline)
            .fontWeight(.medium)
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandMuted))
        MutedText(
            "Anyone with this phrase can restore your data — treat it like a password."
        )
    }
}

/**
 * Reissue the unit's recovery phrase: re-auth with the current login password, then show the
 * fresh 24-word phrase ONCE (it can't be shown again) — same framing as registration. Twin of
 * the web Security page's reissue surface.
 */
private struct ReissueRecoveryDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    /// The screen's lost-reissue units ([reissueUnconfirmed]); the warning outlives this dialog.
    @Binding var unconfirmed: Set<String>
    let onDismiss: () -> Void
    /// The signed-in `/me`, so a passkey-only account knows up front (`passkeyNeededUpFront`).
    var me: Me? = nil
    var onReissued: () -> Void = {}

    @UntilLock private var password = ""
    @State private var phrase: String?
    /// Only an enrolled account can be passkey-only, so only it reads the 2FA status (as web).
    @State private var twoFactorEnabled: Bool?
    @State private var error: String?
    @State private var busy = false
    @StateObject private var retries = AuthRetryState()
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var reauth = ReauthPasskeyState()
    @UntilLock private var factorCode = ""

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        if let p = phrase {
                            NewRecoveryPhrase(phrase: p)
                        } else {
                            MutedText(
                                "This replaces your recovery phrase. The current one stops working " +
                                "immediately. Confirm your password to continue."
                            )
                            SecureInput("Current password", text: $password)
                            Field("Authenticator or recovery code (if enabled)", text: $factorCode)
                                .textContentType(.oneTimeCode)
                            ReauthPasskeyNote(reauth: reauth)
                            SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                            // Beside, never replaced by, a later attempt's refusal.
                            if unconfirmed.contains(familyId) {
                                Text(REISSUE_UNCONFIRMED_NOTICE)
                                    .font(.footnote)
                                    .foregroundStyle(Color.brandDestructive)
                            }
                            AuthRetryNotice(state: retries, action: "reissue")
                            if !retries.showsRetry("reissue"), let error {
                                Text(error)
                                    .font(.footnote)
                                    .foregroundStyle(Color.brandDestructive)
                            }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(phrase == nil ? "Reissue recovery phrase" : "Your new recovery phrase")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if phrase == nil {
                    ToolbarItem(placement: .cancellationAction) {
                        // Not while the reissue is on the wire: the old phrase is already void, and
                        // a new one landing in a closed sheet is lost (Android RecoveryPhraseScreen).
                        Button("Cancel") { ownerCode.clear(); onDismiss() }
                            .disabled(busy)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button(busy ? "Working…" : retries.label("reissue", "Reissue")) {
                            guard !busy, ownerCode.canSubmit(retries, "reissue") else { return }
                            busy = true
                            error = nil
                            Task {
                                do {
                                    let request = RecoveryReissueRequest(password: password, totp_code: factorCode.isEmpty ? nil : factorCode)
                                    // Security review: a passkey-only account confirms with its passkey too.
                                    let fresh = try await reauth.send(repo.api, familyId: familyId) { proof in
                                        var sending = request
                                        sending.passkey_handle = proof?.handle
                                        sending.passkey_assertion = proof?.assertion
                                        return try await ownerCode.perform(repo, sending) { body in
                                            try await boundedFormWrite { try await repo.api.reissueRecoveryPhrase(familyId, body).recovery_phrase }
                                        }
                                    }
                                    retries.clear("reissue")
                                    phrase = fresh
                                    password = ""
                                    unconfirmed = reissueUnconfirmed(unconfirmed, familyId: familyId, failure: nil)
                                } catch is CancellationError { busy = false; return
                                } catch {
                                    retries.record("reissue", error)
                                    self.error = reissueFailureMessage(error)
                                    unconfirmed = reissueUnconfirmed(unconfirmed, familyId: familyId, failure: error)
                                }
                                busy = false
                            }
                        }
                        .fontWeight(.semibold)
                        .disabled(password.trimmingCharacters(in: .whitespaces).isEmpty || busy || !ownerCode.canSubmit(retries, "reissue"))
                    }
                } else {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("I've saved it") { onDismiss(); onReissued() }
                            .fontWeight(.semibold)
                    }
                }
            }
        }
        // No swipe-dismiss mid-reissue either (Android: `onDismissRequest = { if (!busy) … }`).
        .interactiveDismissDisabled(busy)
        .presentationDetents([.medium, .large])
        .task(id: me?.mfa_enrolled == true) {
            if me?.mfa_enrolled == true { twoFactorEnabled = (try? await repo.api.twofaStatus())?.enabled }
        }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: twoFactorEnabled)
        .onDisappear { ownerCode.clear(); password = ""; factorCode = "" }
    }
}

// Re-enabling 72-hour recovery stores a copy of the family key sealed on this device, so it needs
// the keys unlocked here. Byte-identical to Android `ui/StrictModeToggle.kt` STRICT_RECOVERY_LOCKED
// and web `SecurityCards.tsx` STRICT_RECOVERY_LOCKED.
let STRICT_RECOVERY_LOCKED =
    "Your encryption keys aren't unlocked on this device. Sign in again, then turn on 72-hour recovery."
// The server offers no recovery key to seal the copy to. Byte-identical to Android
// STRICT_RECOVERY_UNAVAILABLE and web `SecurityCards.tsx` STRICT_RECOVERY_UNAVAILABLE.
let STRICT_RECOVERY_UNAVAILABLE = "72-hour recovery is not available on this server."
// What the "Getting back into your account" card says. "Strict mode" is the server's name for
// recovery turned off (`strict_tno`) and never appears on screen. TWIN, byte-identical: Android
// `ui/StrictModeToggle.kt` ↔ web `SecurityCards.tsx`.
let CUSTODY_STANDARD_NOTE = "If you forget your password, use another signed-in device or your 24-word recovery phrase. The people who run this server can't recover your records for you."
let CUSTODY_RECOVERY_ACTIVE = "72-hour recovery is on"
let CUSTODY_RECOVERY_ACTIVE_NOTE = "If the family owner forgets their password and doesn't have the recovery phrase, they can ask for recovery by email. A warning email goes out first. If nobody cancels within 72 hours, they get the standard records back, but not private records or a personal diary."
let CUSTODY_RECOVERY_OFF = "72-hour recovery is off"
let CUSTODY_RECOVERY_OFF_NOTE = "If you forget your password, use another signed-in device or your 24-word recovery phrase. AI assistants that connect by signing in are blocked while this is off."
let CUSTODY_TURN_OFF_RECOVERY = "Turn off 72-hour recovery"
let CUSTODY_TURN_ON_RECOVERY = "Turn on 72-hour recovery"
let CUSTODY_ALLOW_ASSISTANTS = "Allow AI assistants again"
let STRICT_PROMPT_DESCRIPTION_ON = "This changes your whole family. It also stops scheduled email reports, turns off emergency access and disconnects AI assistants that connect by signing in. You can set up reports and emergency access again afterwards. AI assistants stay blocked until you turn 72-hour recovery back on."
let STRICT_PROMPT_DESCRIPTION_OFF = "This device seals a recovery copy of the key to your standard records. It can never restore private records or a personal diary. If AI assistants were blocked, they can connect again."
let STRICT_PROMPT_DESCRIPTION_ALLOW = "This server doesn't offer 72-hour recovery, so only the block on AI assistants changes."
let STRICT_PROMPT_PROOF = "Enter your current password to confirm. It is checked on this device and is never sent to the server."
let SECRET_KEY_TITLE = "Ask for an extra key at sign-in"
let SECRET_KEY_ON = "Your Secret Key is on"
let SECRET_KEY_NOTE = "A Secret Key is a 31-character code you enter with your password when you sign in, so a guessed password isn't enough. If you lose it, you need your 24-word recovery phrase to get back in. While it's on, the phone apps can't change your password or email, or confirm actions with your password. Use the web app for those."
let SECRET_KEY_ADD = "Add a Secret Key"
let SECRET_KEY_REPLACE = "Replace your Secret Key"
// The strict-mode confirmation's refusals. Byte-identical to Android `ui/StrictModeToggle.kt` and the
// web card.
let STRICT_WRONG_PASSWORD = "Incorrect current password."
let STRICT_WRONG_PASSWORD_OR_KEY = "Incorrect current password or Secret Key."
let STRICT_UPDATE_FAILED = "Could not save this change. Try again."

/// Re-enabling 72-hour recovery could not build its recovery copy here (keys locked, or no recovery
/// key on this server). Found on this device, so the change itself was never sent.
/// TWIN: Android `StrictModeRecoveryException`.
struct StrictModeRecoveryError: Error, Equatable {
    let message: String
}

/// The current password (or Secret Key) typed into the strict-mode confirmation was wrong: the
/// server's answer did not verify on this device, so the change itself was never sent.
/// TWIN: Android `StrictModeProofException`.
struct StrictModeProofError: Error, Equatable {
    let message: String
}

/// Turn strict mode on or off, proving the current password without sending it: `challenge` sends
/// only `rebind_ke1` and the server answers `rebind_ceremony_id` + `rebind_ke2`; `apply` sends the
/// change with `rebind_ke3`, which only the right password (and Secret Key) yields.
///
/// The server charges a sign-in attempt when the proof starts, and only `apply` settles it. So the
/// local work that can fail without the server's answer runs BEFORE `challenge`: the recovery copy
/// re-enabling stores (`unlockKeys` first opens locked keys in place with the same password and
/// settles its own attempt; then `sealRecoveryCopy`, which may throw on a missing recovery key, a pin
/// mismatch or a failed seal). The password stretch (Argon2id) cannot move there: it runs inside
/// `TnoCrypto.opaqueClientFinishLogin`, which needs the server's `rebind_ke2`, so it runs AFTER
/// `challenge`. A stretch that fails there is reported like a wrong password and, like any stop
/// short of `apply` after the start (a wrong password, an unreadable `rebind_ke2`, cancellation),
/// still costs one of the account's sign-in attempts. Re-enabling never goes without its copy: a
/// nil copy (keys locked here) throws `StrictModeRecoveryError` with `STRICT_RECOVERY_LOCKED`, and
/// a server with no recovery key is refused by `sealRecoveryCopy` with
/// `STRICT_RECOVERY_UNAVAILABLE`; either way nothing is sent, as on Android. With `noServerRecovery`
/// (the server said it has no recovery) no copy is made: the change only lifts the AI assistant block.
/// An account with no
/// sign-in record gets no challenge; the change then goes without a proof and the server applies
/// its own recent-sign-in rule, as on Android and web. `secondFactor` supplies the enrolled
/// authenticator code or passkey, sent with `apply` beside the proof.
/// TWIN: Android ui/StrictModeToggle.kt `changeStrictMode` ↔ web SecurityCards.tsx `toggleStrict`.
func changeStrictMode(
    familyId: String,
    nextStrict: Bool,
    email: String,
    password: String,
    secretKey: String?,
    unlockKeys: () async throws -> Bool,
    sealRecoveryCopy: () async throws -> String?,
    challenge: (StrictTnoIn) async throws -> StrictTnoOut,
    apply: (StrictTnoIn) async throws -> StrictTnoOut,
    secondFactor: () async throws -> SecondFactor = { SecondFactor(totpCode: nil, passkey: nil) },
    noServerRecovery: Bool = false
) async throws -> StrictTnoOut {
    // Asked for first: a cancelled passkey prompt spends no attempt and no mailed code.
    let factor = try await secondFactor()
    var recoveryCopy: String?
    let wrongPassword = secretKey != nil ? STRICT_WRONG_PASSWORD_OR_KEY : STRICT_WRONG_PASSWORD
    if !nextStrict && !noServerRecovery {
        let unlocked: Bool
        do {
            unlocked = try await unlockKeys()
        } catch where isWrongPassword(error) {
            throw StrictModeProofError(message: wrongPassword)
        }
        guard unlocked else { throw StrictModeRecoveryError(message: STRICT_RECOVERY_LOCKED) }
        guard let copy = try await sealRecoveryCopy() else {
            throw StrictModeRecoveryError(message: STRICT_RECOVERY_LOCKED)
        }
        recoveryCopy = copy
    }
    let st = try TnoCrypto.opaqueClientStartLogin(password: password, userIdentity: email, secretKey: secretKey)
    let step1 = try await challenge(StrictTnoIn(family_id: familyId, rebind_ke1: TnoCrypto.b64uEncode(st.ke1)))
    var ceremonyId: String?
    var ke3: String?
    if let rCid = step1.rebind_ceremony_id, !rCid.isEmpty,
       let rKe2 = step1.rebind_ke2, !rKe2.isEmpty {
        // Any failure to verify the server's answer is the wrong-password refusal, as Android's
        // IllegalArgumentException and web's catch: the change is never sent.
        do {
            let fin = try TnoCrypto.opaqueClientFinishLogin(st, ke2: try TnoCrypto.b64uDecode(rKe2))
            ke3 = TnoCrypto.b64uEncode(fin.ke3)
        } catch is TnoCryptoError {
            throw StrictModeProofError(message: wrongPassword)
        }
        ceremonyId = rCid
    }
    let body = StrictTnoIn(
        family_id: familyId,
        strict_tno: nextStrict,
        rebind_ceremony_id: ceremonyId,
        rebind_ke3: ke3,
        recovery_hsm_wrapped: recoveryCopy
    )
    // The proof shows the password only: the enrolled second factor rides the change, never the
    // challenge. With no proof the server's recent-sign-in rule applies instead.
    guard ke3 != nil else { return try await apply(body) }
    return try await apply(factor.on(body))
}

/// What the strict-mode confirmation shows for `error`: the wrong-password sentence, the
/// recovery-copy refusal, the pin refusal's own sentence, else the fixed fallback. Never a server's
/// or an error's raw text. TWIN: Android `strictModeFailureMessage`.
func strictModeFailureMessage(_ error: Error) -> String {
    switch error {
    case let proof as StrictModeProofError: return proof.message
    case let recovery as StrictModeRecoveryError: return recovery.message
    case let pin as VaultPinError: return pin.localizedDescription
    case let refusal as ReauthPasskeyRefusal: return refusal.message
    default: return reauthFactorMessage(error) ?? STRICT_UPDATE_FAILED
    }
}

/// `sent`: the request that binds the new key went out, so a lost answer may have bound it.
/// TWIN: Android ui/Screens.kt secretKeyFailureMessage.
func secretKeyFailureMessage(_ error: Error, sent: Bool) -> String {
    if let notSaved = error as? ChangeNotSaved { return notSaved.message }
    if let refusal = error as? ReauthPasskeyRefusal { return refusal.message }
    if sent && outcomeUnknown(error) { return SECRET_KEY_UNCONFIRMED }
    return reauthFactorMessage(error) ?? "Could not activate Secret Key — check your password."
}

/// Key custody card: parity with web `SecurityCards.tsx` and Android `Screens.kt`.
/// The visible copy is the web card's; keep the strings identical.
private struct ZeroKnowledgeCustodyCard: View {
    let repo: DossierMDRepository
    let familyId: String
    let userEmail: String
    let canManage: Bool
    let me: Me?

    @StateObject private var reauth = ReauthPasskeyState()
    @State private var twoFactorEnabled: Bool?
    @UntilLock private var factorCode = ""
    @State private var vaultKeys: LoadState<VaultKeysOut> = .loading
    /// A re-read must not hide a new Secret Key the server may already require.
    @State private var lastKeys: VaultKeysOut?
    @State private var epochState: LoadState<VaultEpochOut> = .loading
    @State private var refreshTick = 0
    @State private var busy = false
    @State private var pendingStrictToggle: Bool?
    @UntilLock private var strictConfirmPassword = ""
    @UntilLock private var strictConfirmSecretKey = ""
    @State private var previewSecretKey: String?
    /// An activation of that key has no known outcome: the account may already need it.
    @State private var keyUnconfirmed = false
    @State private var copiedSecretKey = false
    @UntilLock private var currentSecretKey = ""
    @UntilLock private var confirmPassword = ""
    @State private var errorMsg: String?
    /// A mailed sign-in code goes with the start of the exchange, the step that waits.
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var retries = AuthRetryState()

    /// The server answered and has no recovery key: leaving strict mode only unblocks AI assistants.
    private var noServerRecovery: Bool {
        guard let epoch = epochState.value else { return false }
        return epoch.pub_recovery?.isEmpty != false
    }

    private func strictLabel(_ nextStrict: Bool) -> String {
        nextStrict ? CUSTODY_TURN_OFF_RECOVERY
            : noServerRecovery ? CUSTODY_ALLOW_ASSISTANTS : CUSTODY_TURN_ON_RECOVERY
    }

    var body: some View {
        Group {
            if let vk = vaultKeys.value ?? (previewSecretKey == nil ? nil : lastKeys),
               let fk = (vk.family_keys ?? []).first(where: { $0.family_id == familyId }) {
                SectionCard("Getting back into your account") {
                    if fk.strict_tno || fk.recovery_escrow_active {
                        Text(fk.strict_tno ? CUSTODY_RECOVERY_OFF : CUSTODY_RECOVERY_ACTIVE)
                            .font(.subheadline)
                            .fontWeight(.semibold)
                    }
                    MutedText(
                        fk.strict_tno ? CUSTODY_RECOVERY_OFF_NOTE
                            : fk.recovery_escrow_active ? CUSTODY_RECOVERY_ACTIVE_NOTE
                            : CUSTODY_STANDARD_NOTE
                    )
                    if fk.recovery_escrow_stale == true {
                        Text(RECOVERY_ESCROW_COPY.escrow_stale)
                            .font(.footnote)
                            .fontWeight(.medium)
                    }
                    if canManage && (fk.strict_tno || fk.recovery_escrow_active || epochState.value?.pub_recovery?.isEmpty == false) {
                        if let nextStrict = pendingStrictToggle {
                            Text("\(strictLabel(nextStrict))?")
                                .font(.subheadline)
                                .fontWeight(.semibold)
                            MutedText(
                                (nextStrict ? STRICT_PROMPT_DESCRIPTION_ON
                                    : noServerRecovery ? STRICT_PROMPT_DESCRIPTION_ALLOW
                                    : STRICT_PROMPT_DESCRIPTION_OFF) + " " + STRICT_PROMPT_PROOF
                            )
                            if vk.has_secret_key {
                                TextField("Current Secret Key", text: $strictConfirmSecretKey)
                                    .textFieldStyle(.roundedBorder)
                                    .textInputAutocapitalization(.characters)
                                    .autocorrectionDisabled()
                            }
                            SecureField("Confirm current password", text: $strictConfirmPassword)
                                .textFieldStyle(.roundedBorder)
                            SecondFactorFields(totpEnabled: twoFactorEnabled == true, code: $factorCode, reauth: reauth)
                                .textFieldStyle(.roundedBorder)
                            WaitSigninCode(repo: repo, state: ownerCode, waiting: !retries.canRetry("proof"), disabled: busy)
                            Button {
                                guard !busy, ownerCode.canSubmit(retries, "proof"), !strictConfirmPassword.isEmpty,
                                      (!vk.has_secret_key || !strictConfirmSecretKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) else { return }
                                busy = true
                                errorMsg = nil
                                // Read once: a lock empties the fields while this runs.
                                let (password, code) = (strictConfirmPassword, factorCode)
                                Task {
                                    defer { busy = false }
                                    do {
                                        let cleanEmail = userEmail.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                                        let secretKey = vk.has_secret_key ? strictConfirmSecretKey.trimmingCharacters(in: .whitespacesAndNewlines) : nil
                                        _ = try await changeStrictMode(
                                            familyId: familyId,
                                            nextStrict: nextStrict,
                                            email: cleanEmail,
                                            password: password,
                                            secretKey: secretKey,
                                            unlockKeys: {
                                                if VaultCustody.getUnlockedTier1ForEscrow(familyId) != nil { return true }
                                                return try await repo.unlockVaultInPlace(
                                                    familyId: familyId, email: cleanEmail, password: password, secretKey: secretKey,
                                                    admission: { [repo, ownerCode] in ownerCode.takeProof(repo) })
                                            },
                                            sealRecoveryCopy: {
                                                // The epoch as loaded, else read now (web `toggleStrict` does the
                                                // same), so a read still loading is never "not available".
                                                let epoch: VaultEpochOut
                                                if let loaded = epochState.value {
                                                    epoch = loaded
                                                } else {
                                                    epoch = try await repo.api.vaultEpoch()
                                                }
                                                guard let pubRec = epoch.pub_recovery, !pubRec.isEmpty else {
                                                    throw StrictModeRecoveryError(message: STRICT_RECOVERY_UNAVAILABLE)
                                                }
                                                let pubRecBytes = try TnoCrypto.b64uDecode(pubRec)
                                                try VaultCustody.verifyRecoveryKeyAgainstPin(pubRecBytes, baseURL: repo.rawApi.resolvedBaseURL)
                                                guard let tier1 = VaultCustody.getUnlockedTier1ForEscrow(familyId) else { return nil }
                                                let sealed = try TnoCrypto.sealTier1ToRecovery(
                                                    pubRecovery: pubRecBytes,
                                                    familyId: familyId,
                                                    ownerUserId: vk.user_id,
                                                    ownerEmail: cleanEmail,
                                                    dkStandard: tier1.dkStandard,
                                                    privVaultSeed: tier1.privVaultSeed
                                                )
                                                return TnoCrypto.b64uEncode(sealed)
                                            },
                                            challenge: { body in
                                                try await repo.api.setStrictTno(ownerCode.takeProof(repo)?.applying(to: body) ?? body)
                                            },
                                            apply: { try await repo.setStrictTno($0) },
                                            secondFactor: {
                                                try await reauth.secondFactor(repo.api, familyId: familyId, totpCode: code)
                                            },
                                            noServerRecovery: noServerRecovery
                                        )
                                        strictConfirmPassword = ""
                                        strictConfirmSecretKey = ""
                                        factorCode = ""
                                        pendingStrictToggle = nil
                                        ownerCode.clear()
                                        retries.clearAll()
                                        refreshTick += 1
                                    } catch {
                                        reauth.learn(error)
                                        retries.record("proof", error)
                                        errorMsg = strictModeFailureMessage(error)
                                    }
                                }
                            } label: {
                                Text(busy ? "Saving…" : "Confirm change").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.brandProminent)
                            .disabled(
                                busy || !ownerCode.canSubmit(retries, "proof") || strictConfirmPassword.isEmpty || factorMissing ||
                                    (vk.has_secret_key && strictConfirmSecretKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                            )
                            Button {
                                pendingStrictToggle = nil
                                strictConfirmPassword = ""
                                strictConfirmSecretKey = ""
                                factorCode = ""
                                ownerCode.clear()
                                errorMsg = nil
                            } label: {
                                Text("Cancel").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            .disabled(busy)
                        } else {
                            Button {
                                errorMsg = nil
                                pendingStrictToggle = fk.recovery_escrow_active
                            } label: {
                                Text(strictLabel(fk.recovery_escrow_active)).frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            .disabled(busy)
                        }
                    }
                    if canManage {
                        DisclosureGroup("Advanced") {
                            VStack(alignment: .leading, spacing: 8) {
                                Text(vk.has_secret_key ? SECRET_KEY_ON : SECRET_KEY_TITLE)
                                    .font(.subheadline)
                                    .fontWeight(.semibold)
                                MutedText(SECRET_KEY_NOTE)
                                if previewSecretKey == nil {
                                    Button {
                                        errorMsg = nil
                                        previewSecretKey = TnoCrypto.generateClientSecretKey()
                                        copiedSecretKey = false
                                    } label: {
                                        Text(vk.has_secret_key ? SECRET_KEY_REPLACE : SECRET_KEY_ADD)
                                            .frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(.bordered)
                                    .disabled(busy)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    if let sk = previewSecretKey {
                        MutedText("Save this Secret Key somewhere safe before activating it. You will need it with your password when you sign in:")
                        Text(sk).font(.system(.caption, design: .monospaced))
                        // ↔ Android ui/Screens.kt: the key is not selectable, so this protected Copy is its only copy path.
                        Button(copiedSecretKey ? "Secret Key copied" : "Copy Secret Key") {
                            copyShareText(sk, sensitive: true)
                            copiedSecretKey = true
                        }
                        .buttonStyle(.bordered)
                        // The copy is gone after a minute, so the button must stop saying it was copied.
                        .task(id: copiedSecretKey) {
                            guard copiedSecretKey, (try? await Task.sleep(for: .seconds(60))) != nil else { return }
                            copiedSecretKey = false
                        }
                        // The key is gone after activation, so the copy's one-minute life must be said first.
                        MutedText("The copy lasts one minute and stays on this device. Paste it somewhere safe before activating.")
                        if keyUnconfirmed && errorMsg != SECRET_KEY_UNCONFIRMED { MutedText(SECRET_KEY_UNCONFIRMED) }
                        if vk.has_secret_key {
                            TextField("Current Secret Key", text: $currentSecretKey)
                                .textFieldStyle(.roundedBorder)
                                .textInputAutocapitalization(.characters)
                                .autocorrectionDisabled()
                        }
                        SecureField("Confirm current password", text: $confirmPassword)
                            .textFieldStyle(.roundedBorder)
                        SecondFactorFields(totpEnabled: twoFactorEnabled == true, code: $factorCode, reauth: reauth)
                            .textFieldStyle(.roundedBorder)
                        WaitSigninCode(repo: repo, state: ownerCode, waiting: !retries.canRetry("proof"), disabled: busy)
                        Button {
                            guard !busy, ownerCode.canSubmit(retries, "proof"), !confirmPassword.isEmpty,
                                  (!vk.has_secret_key || !currentSecretKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) else { return }
                            busy = true
                            errorMsg = nil
                            // Read once: a lock empties the fields while this runs, and an empty password
                            // here would become the account's password.
                            let (password, code) = (confirmPassword, factorCode)
                            let oldSecretKey = vk.has_secret_key ? currentSecretKey.trimmingCharacters(in: .whitespacesAndNewlines) : nil
                            Task {
                                defer { busy = false }
                                var sent = false
                                do {
                                    // Asked for first, as in `changeStrictMode`.
                                    let factor = try await reauth.secondFactor(repo.api, familyId: familyId, totpCode: code)
                                    let st = try TnoCrypto.opaqueClientStartLogin(
                                        password: password,
                                        userIdentity: userEmail.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
                                        secretKey: oldSecretKey
                                    )
                                    let (blindScalar, blindedElem) = try TnoCrypto.oprfBlindRandom(password: password, secretKey: sk)
                                    let start = StrictTnoIn(
                                        family_id: familyId,
                                        rebind_blinded_element: TnoCrypto.b64uEncode(blindedElem),
                                        rebind_ke1: TnoCrypto.b64uEncode(st.ke1)
                                    )
                                    let step1 = try await repo.api.setStrictTno(ownerCode.takeProof(repo)?.applying(to: start) ?? start)
                                    guard let rKe2 = step1.rebind_ke2, !rKe2.isEmpty,
                                          let rCid = step1.rebind_ceremony_id, !rCid.isEmpty else {
                                        throw TnoCryptoError.authenticationFailed
                                    }
                                    let fin = try TnoCrypto.opaqueClientFinishLogin(st, ke2: try TnoCrypto.b64uDecode(rKe2))
                                    guard let evalElem = step1.rebind_evaluated_element,
                                          let srvPub = step1.rebind_server_public_key,
                                          let credVer = step1.rebind_cred_version else {
                                        throw TnoCryptoError.invalidInput("Missing OPRF evaluation")
                                    }
                                    let rebindBody = try VaultCustody.buildSecretKeyRebind(
                                        familyId: familyId,
                                        strictTno: fk.strict_tno,
                                        oldMuk: fin.muk,
                                        password: password,
                                        email: userEmail,
                                        newSecretKey: sk,
                                        blindScalar: blindScalar,
                                        evaluatedElementB64: evalElem,
                                        serverPublicKeyB64: srvPub,
                                        credVersion: credVer,
                                        vaultKeys: vk,
                                        rebindCeremonyId: rCid,
                                        rebindKe3: TnoCrypto.b64uEncode(fin.ke3)
                                    )
                                    sent = true
                                    try await repo.activateSecretKey(factor.on(rebindBody))
                                    confirmPassword = ""
                                    currentSecretKey = ""
                                    factorCode = ""
                                    previewSecretKey = nil
                                    keyUnconfirmed = false
                                    ownerCode.clear()
                                    retries.clearAll()
                                    refreshTick += 1
                                } catch {
                                    reauth.learn(error)
                                    retries.record("proof", error)
                                    errorMsg = secretKeyFailureMessage(error, sent: sent)
                                    if sent && outcomeUnknown(error) {
                                        keyUnconfirmed = true
                                        refreshTick += 1
                                    }
                                }
                            }
                        } label: {
                            Text(busy ? "Activating…" : "Activate Secret Key").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.brandProminent)
                        .disabled(
                            busy || !ownerCode.canSubmit(retries, "proof") || confirmPassword.isEmpty || factorMissing ||
                                (vk.has_secret_key && currentSecretKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        )
                        Button {
                            previewSecretKey = nil
                            keyUnconfirmed = false
                            confirmPassword = ""
                            currentSecretKey = ""
                            factorCode = ""
                            ownerCode.clear()
                            errorMsg = nil
                        } label: {
                            Text(keyUnconfirmed ? SECRET_KEY_SAVED : "Cancel").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(busy)
                    }
                    if let err = errorMsg {
                        if retries.showsRetry("proof") {
                            AuthRetryNotice(state: retries, action: "proof")
                        } else {
                            WriteErrorText(message: err)
                        }
                    }
                }
            }
        }
        .loadTask(id: "\(familyId):\(refreshTick)", into: $vaultKeys) {
            let read = try await repo.api.vaultKeys()
            lastKeys = read
            return read
        }
        .loadTask(id: "epoch:\(familyId):\(refreshTick)", into: $epochState) { try await repo.api.vaultEpoch() }
        .task(id: me?.mfa_enrolled == true) {
            if me?.mfa_enrolled == true { twoFactorEnabled = (try? await repo.api.twofaStatus())?.enabled }
        }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: twoFactorEnabled)
        .onDisappear { ownerCode.clear(); factorCode = "" }
    }

    /// The authenticator app is on and its code is still blank.
    private var factorMissing: Bool {
        twoFactorEnabled == true && factorCode.trimmingCharacters(in: .whitespaces).isEmpty
    }
}
