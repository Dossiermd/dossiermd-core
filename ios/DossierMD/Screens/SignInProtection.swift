import SwiftUI

// TWIN: Android ui/SignInProtection.kt; tests/test_sign_in_protection_copy.py compares the two
// files. Web keeps the same two cards on its Security page (SecurityCards.tsx).
let PROTECT_TITLE = "Protect your sign-in"
let PROTECT_INTRO = "Add a second check, so a stolen password isn't enough. Choose one, or set up both so losing one doesn't lock you out."
let PASSKEY_TITLE = "Passkey"
let PASSKEY_INTRO = "Confirm it's you with your fingerprint, face or screen lock. There is no code to type."
let PASSKEY_ADD = "Add a passkey"
let PASSKEY_ADD_ANOTHER = "Add another passkey"
let PASSKEY_ANOTHER_HELP = "Add one for another device or password manager, so losing one doesn't lock you out."
let PASSKEY_ADD_NOTE = "You'll confirm with a passkey you already have, then create the new one."
let PASSKEY_ADDED = "Passkey added"
let PASSKEY_REMOVED = "Passkey removed"
let PASSKEY_LIST_FAILED = "Your passkeys couldn't be loaded. Connect to the internet and try again."
let PASSKEY_ALREADY_ADDED = "This device already has a passkey for your account."
let PASSKEY_CREATE_FAILED = "This phone couldn't create a passkey. Try again, or use an authenticator app."
let PASSKEY_OWN_SERVER = "This app can't use passkeys with this server. Use an authenticator app instead."
let PASSKEY_REMOVE_BODY = "This passkey will no longer work to sign in."
let TOTP_TITLE = "Authenticator app"
let TOTP_INTRO = "Type a 6-digit code from an app such as Google Authenticator or 1Password."

/// Why this app can't add a passkey here, or nil when it can. A passkey belongs to the server's
/// domain, and iOS offers it to this app only when that domain names the app, which only the
/// hosted regions' domains do. TWIN: Android ui/SignInProtection.kt passkeyBlockedReason.
func passkeyBlockedReason(_ env: ApiEnv = ApiEnvironment.current()) -> String? {
    ApiEnv.regions.contains(env) ? nil : PASSKEY_OWN_SERVER
}

/// Security's way in: what protects the sign-in now, and the screen that changes it.
struct SignInProtectionCard: View {
    let repo: DossierMDRepository
    let offline: Bool
    let onOpen: () -> Void
    @State private var status: LoadState<TwoFAStatus> = .loading

    // An unread status says nothing: never "Off" for a factor that may be on.
    private func label(_ on: Bool?) -> String { on.map { $0 ? "On" : "Not set up" } ?? "" }

    var body: some View {
        SectionCard(PROTECT_TITLE) {
            if offline { MutedText("Connect to the internet to change how you sign in.") }
            RowItem(title: PASSKEY_TITLE, subtitle: label(status.value?.has_passkey), onClick: offline ? nil : onOpen)
            RowItem(title: TOTP_TITLE, subtitle: label(status.value?.enabled), onClick: offline ? nil : onOpen)
        }
        .loadTask(id: 0, into: $status) { try await repo.api.twofaStatus() }
    }
}

/// Where Today's "Protect your health records" card leads: the two second checks, side by side.
/// While one is being set up the other is put away.
struct SignInProtectionScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @State private var passkeyActive = false
    @State private var totpActive = false

    // /me.mfa_enrolled hides the card on Today and tells the re-auth forms what to ask for. A
    // failed read is brought by the next one.
    private func changed() { Task { _ = try? await vm.refreshProfile() } }

    var body: some View {
        ScreenColumn(PROTECT_TITLE, eyebrow: "More · System · Security") {
            MutedText(PROTECT_INTRO)
            if !totpActive {
                SectionCard(PASSKEY_TITLE) {
                    PasskeySettings(repo: vm.repo, me: session.me, familyId: session.activeFamilyId,
                                    onActive: { passkeyActive = $0 }, onChanged: changed)
                }
            }
            if !passkeyActive {
                SectionCard(TOTP_TITLE) {
                    if !totpActive { MutedText(TOTP_INTRO) }
                    TwoFactorSettings(repo: vm.repo, onActive: { totpActive = $0 }, onChanged: changed)
                }
            }
        }
    }
}

/// List, add and remove passkeys. TWIN: web SecurityCards.tsx `PasskeysCard` ↔ Android `PasskeySettings`.
struct PasskeySettings: View {
    let repo: DossierMDRepository
    let me: Me
    let familyId: String
    var passkeys: StepUpPasskeys? = nil
    var onActive: (Bool) -> Void = { _ in }
    var onChanged: () -> Void = {}
    var blocked: String? = passkeyBlockedReason()

    @State private var refresh = 0
    @State private var list: LoadState<[PasskeyOut]> = .loading
    @State private var status: LoadState<TwoFAStatus> = .loading
    @State private var adding = false
    @State private var removing: PasskeyOut?
    @UntilLock private var password = ""
    @UntilLock private var code = ""
    @State private var msg: String?
    @State private var listedBefore = 0
    @State private var failure: String?
    @State private var busy = false
    @StateObject private var retries = AuthRetryState()
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var reauth = ReauthPasskeyState()

    private var totp: Bool? { status.value?.enabled }

    private func reset() {
        ownerCode.clear(); retries.clearAll()
        password = ""; code = ""; failure = nil; adding = false; removing = nil
    }
    private func landed(_ message: String) { reset(); msg = message; refresh += 1; onChanged() }

    private func ready(_ action: String) -> Bool {
        guard !busy, !password.isEmpty, let totp else { return false }
        return (!totp || !code.trimmingCharacters(in: .whitespaces).isEmpty) && ownerCode.canSubmit(retries, action)
    }

    /// One confirmed change: the password, plus whichever second factor the account has.
    private func confirmed<T: Sendable>(_ entered: PasskeyRegisterBeginRequest,
                                        _ send: @escaping @Sendable (PasskeyRegisterBeginRequest) async throws -> T) async throws -> T {
        try await reauth.send(repo.api, familyId: familyId) { proof in
            var body = entered
            body.passkey_handle = proof?.handle
            body.passkey_assertion = proof?.assertion
            return try await ownerCode.perform(repo, body) { request in
                try await boundedFormWrite { try await send(request) }
            }
        }
    }

    private func submit(_ action: String, _ fallback: String, _ work: @escaping (PasskeyRegisterBeginRequest) async throws -> Void) {
        guard ready(action) else { return }
        let entered = PasskeyRegisterBeginRequest(
            current_password: password,
            totp_code: totp == true ? code.trimmingCharacters(in: .whitespaces) : nil)
        busy = true; failure = nil; msg = nil
        Task {
            defer { busy = false }
            do { try await work(entered)
            } catch is CancellationError { return
            } catch {
                retries.record(action, error)
                failure = retries.showsRetry(action) ? nil : passkeyChangeError(error, fallback)
                // A lost answer may have changed the list and /me.
                if !(error is PasskeyCreateRefused || error is ReauthPasskeyRefusal), formWriteOutcomeUnknown(error) { refresh += 1; onChanged() }
            }
        }
    }

    private func add() {
        let login = repo.tokens.formEpoch()
        submit("add", PASSKEY_CREATE_FAILED) { entered in
            let options = try await confirmed(entered) { try await repo.api.passkeyRegisterBegin($0) }
            let raw = try JSONSerialization.jsonObject(with: JSONEncoder().encode(options)) as? [String: Any] ?? [:]
            try await HiddenShell.awaitUnlocked(repo.tokens, login: login)
            // Closing the phone's own prompt is a choice, not an error: the form stays as it was.
            guard let made = try await (passkeys ?? StepUpPasskeys()).create(raw) else { return }
            // Another app may have saved it while this one locked: a request behind the lock is refused,
            // and would leave a passkey the server never learnt about.
            try await HiddenShell.awaitUnlocked(repo.tokens, login: login)
            let credential = try JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: made))
            _ = try await boundedFormWrite {
                try await repo.api.passkeyRegisterComplete(PasskeyRegisterCompleteRequest(credential: credential, name: "iPhone"))
            }
            listedBefore = list.value?.count ?? 0
            landed(PASSKEY_ADDED)
        }
    }

    private func remove(_ key: PasskeyOut) {
        submit("remove", "Could not remove the passkey.") { entered in
            try await confirmed(entered) { try await repo.api.deletePasskey(key.id, $0) }
            landed(PASSKEY_REMOVED)
        }
    }

    @ViewBuilder private func fields(_ action: String) -> some View {
        SecureInput("Current password", text: $password).disabled(busy)
        SecondFactorFields(totpEnabled: totp == true, code: $code, reauth: reauth,
                           passkeyNote: action == "add" ? PASSKEY_ADD_NOTE : REAUTH_PASSKEY_NOTE).disabled(busy)
        AuthRetryNotice(state: retries, action: action)
        if let failure { WriteErrorText(message: failure) }
        WaitSigninCode(repo: repo, state: ownerCode, waiting: !retries.canRetry(action), disabled: busy)
    }

    var body: some View {
        // One container, so the lifecycle hooks below run once and not once per row.
        VStack(alignment: .leading, spacing: 8) {
            if adding {
                StepTitle(list.value?.isEmpty == false ? PASSKEY_ADD_ANOTHER : PASSKEY_ADD)
                MutedText("Type your password first. Your phone then asks for your fingerprint, face or screen lock.")
                fields("add")
                FormButtons(label: busy ? "Follow your device prompt…" : retries.label("add", "Continue"),
                            enabled: ready("add"), busy: busy, onConfirm: add, onCancel: reset)
            } else { overview }
        }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: totp)
        .onChange(of: adding) { _, value in onActive(value) }
        .onDisappear { ownerCode.clear(); password = ""; code = "" }
        .loadTask(id: refresh, into: $list) { try await repo.api.listPasskeys() }
        .loadTask(id: refresh, into: $status) { try await repo.api.twofaStatus() }
        .sheet(item: $removing, onDismiss: reset) { key in removeSheet(key) }
    }

    @ViewBuilder private var overview: some View {
        MutedText(PASSKEY_INTRO)
        // "Passkey added" gives way to the list once that shows the new one.
        if let msg, msg != PASSKEY_ADDED || (list.value?.count ?? 0) <= listedBefore { MutedText(msg) }
        if list.error != nil || status.error != nil {
            WriteErrorText(message: PASSKEY_LIST_FAILED)
            Button("Retry") { refresh += 1 }.buttonStyle(.bordered)
        } else if let keys = list.value, status.value != nil {
            ForEach(keys) { key in
                RowItem(title: key.name,
                        subtitle: "Added \(fmtDate(key.created_at))" + (key.last_used_at.map { " · last used \(fmtDate($0))" } ?? ""),
                        trailing: {
                            Button("Remove") { reset(); msg = nil; removing = key }.accessibilityLabel("Remove \(key.name)")
                        })
            }
            if let blocked { MutedText(blocked) } else if keys.isEmpty {
                Button(action: startAdding) { Text(PASSKEY_ADD).frame(maxWidth: .infinity) }.buttonStyle(.brandProminent)
            } else {
                MutedText(PASSKEY_ANOTHER_HELP)
                Button(action: startAdding) { Text(PASSKEY_ADD_ANOTHER).frame(maxWidth: .infinity) }.buttonStyle(.bordered)
            }
        } else {
            ProgressView().controlSize(.small)
        }
    }

    private func startAdding() { reset(); msg = nil; adding = true }

    private func removeSheet(_ key: PasskeyOut) -> some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    MutedText(PASSKEY_REMOVE_BODY)
                    fields("remove")
                }
                .padding(16)
            }
            .background(Color.brandBackground)
            .navigationTitle("Remove “\(key.name)”?")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { removing = nil }.disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Remove passkey", role: .destructive) { remove(key) }.disabled(!ready("remove"))
                }
            }
        }
        .interactiveDismissDisabled(busy)
        .presentationDetents([.medium, .large])
    }
}

/// TWIN: Android ui/SignInProtection.kt passkeyChangeError.
func passkeyChangeError(_ error: Error, _ fallback: String) -> String {
    if let message = authErrorMessage(error) ?? securityHoldMessage(error) ?? reauthRefusalMessage(error) { return message }
    if let refused = error as? PasskeyCreateRefused { return refused.message }
    if error is KnownOfflineError { return isAppLocked(error) ? APP_LOCKED_WRITE_MESSAGE : OFFLINE_WRITE_MESSAGE }
    if formWriteOutcomeUnknown(error) { return UNCONFIRMED_WRITE_MESSAGE }
    return (error as? ApiError)?.detail ?? fallback
}
