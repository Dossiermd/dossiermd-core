import SwiftUI
import UIKit

// API keys — create, list, revoke and usage for the public developer API's personal
// access tokens. Creating a key re-checks the current password
// and any enrolled second factor. Reached from a subdued pointer at the bottom of Settings
// (NOT the main nav): most people never need this screen, and the copy says so.
// Twin of web DeveloperPage and Android ApiKeysScreen; the usage chart stays on web.

/// "Read only" / "Read & write" / "Custom (n)" — one summary rule for list rows
/// (twin of web DeveloperPage `accessSummary`; scopes arrive expanded from the
/// server, so the umbrella grant reads as the full `:read`/`:write` set).
private func accessSummary(_ t: ApiTokenOut) -> String {
    let writes = t.scopes.filter { $0.hasSuffix(":write") }.count
    if t.read_only || writes == 0 { return "Read only" }
    let reads = t.scopes.filter { $0.hasSuffix(":read") }.count
    let total = reads + writes
    return total >= 8 ? "Read & write" : "Custom (\(t.scopes.count) permissions)"
}

/// Shared by key badges and SecurityScreen's live-key note; twins: web/Android isApiTokenExpired.
func isApiTokenExpired(_ token: ApiTokenOut) -> Bool {
    guard let iso = token.expires_at, let millis = isoMillis(iso) else { return false }
    return millis <= Int64(Date().timeIntervalSince1970 * 1000)
}

// TWIN: web lib/apiUsage.ts ↔ Android ui/ApiKeysScreen.kt.
let apiUsageRefreshNanoseconds: UInt64 = 30_000_000_000
let apiUsageNote = "Refreshes every 30 seconds while open. Last-used times are rounded to the latest recorded use and can lag activity by up to a minute."
func apiUsageSummary(_ requests: Int, _ errors: Int) -> String {
    if requests == 0 { return "No requests yet" }
    return "\(requests) \(requests == 1 ? "request" : "requests") in the last 30 days" +
        (errors > 0 ? " · \(errors) \(errors == 1 ? "error" : "errors")" : "")
}

@MainActor
struct ApiKeysScreen: View {
    let vm: MainViewModel
    let session: Session
    var body: some View {
        ApiKeysContent(vm: vm, session: session)
            .id("\(session.me.id)|\(session.activeFamilyId)|\(session.role)")
    }
}

@MainActor
private struct ApiKeysContent: View {
    let vm: MainViewModel
    let session: Session
    @ObservedObject private var createState: ApiKeyCreateState
    @StateObject private var reads: ApiKeysUsageReads
    @Environment(\.scenePhase) private var scenePhase

    init(vm: MainViewModel, session: Session) {
        self.vm = vm
        self.session = session
        createState = vm.apiKeyCreateState(session)
        _reads = StateObject(wrappedValue: ApiKeysUsageReads(
            identity: "\(session.me.id)|\(session.activeFamilyId)|\(session.role)",
            loadTokens: { try await vm.repo.apiTokens() },
            loadUsage: { try await vm.repo.apiTokenUsage($0, days: 30) }))
    }

    private var repo: DossierMDRepository { vm.repo }

    @State private var toastMessage: String?
    @State private var createOpen = false

    private func visibilityChanged(_ visible: Bool) {
        if reads.setVisible(visible) && visible { Task { await reads.refresh() } }
    }

    var body: some View {
        ScreenColumn("API keys") {
            MutedText(
                "API keys let your own scripts or other software access this family's data. " +
                "Most people never need this. Create one only if a script or app asks for one; " +
                "you can revoke it at any time."
            )
            if session.canCreateApiKey { Button("Create API key") { createOpen = true } }
            Button("Refresh usage") { Task { await reads.refresh() } }
            if reads.tokens.refreshError != nil {
                MutedText("Couldn't refresh API keys. Showing the last successful list.")
            }
            // A rejected read is retired and never sends again, so it offers no retry.
            if reads.rejected { MutedText("Access to API keys was rejected.") } else {
            ListState(
                state: reads.tokens.result,
                empty: "No API keys. That's normal — they're only for people who write " +
                    "scripts or connect third-party tools.",
                onRetry: { Task { await reads.refresh() } }
            ) { list in
                let active = list.filter { $0.revoked_at == nil && !reads.acknowledgedRevokes.contains($0.id) }
                let revoked = list.filter { $0.revoked_at != nil || reads.acknowledgedRevokes.contains($0.id) }
                SectionCard("Your API keys") {
                    if active.isEmpty {
                        MutedText("No active keys.")
                    } else {
                        ForEach(active) { t in
                            ApiKeyRow(
                                repo: repo,
                                token: t,
                                reads: reads,
                                onRevoked: {
                                    toastMessage = "API key revoked — it stops working immediately."
                                    Task { await reads.refresh(afterMutation: true) }
                                },
                                onError: { toastMessage = $0 }
                            )
                        }
                    }
                    // Revoked keys stay listed (dimmed) as history — collapsed by default.
                    if !revoked.isEmpty {
                        ExpandSection("Revoked keys (\(revoked.count))") {
                            ForEach(revoked) { t in
                                ApiKeyRow(
                                    repo: repo,
                                    token: t,
                                    reads: reads,
                                    onRevoked: {},
                                    onError: { toastMessage = $0 }
                                )
                            }
                        }
                    }
                }
            }
            }
        }
        .toast(message: $toastMessage)
        .onChange(of: scenePhase, initial: true) { _, phase in
            visibilityChanged(phase == .active)
        }
        .background(ApiKeysUsageLifecycle(onVisibilityChange: visibilityChanged))
        .task(id: "\(scenePhase)|\(reads.expanded.sorted().joined(separator: ","))|\(reads.pollGeneration)") {
            if scenePhase == .active {
                await reads.poll { try await Task.sleep(nanoseconds: $0) }
            }
        }
        .onDisappear { reads.setVisible(false) }
        .sheet(isPresented: Binding(get: { createOpen && session.canCreateApiKey }, set: { createOpen = $0 })) {
            CreateApiKeyDialog(repo: repo, familyId: session.activeFamilyId, form: createState,
                               onCreated: { Task { await reads.refresh(afterMutation: true) } }, onUnconfirmed: { Task { await reads.refresh(afterMutation: true) } },
                               me: session.me)
                .id("\(session.me.id)|\(session.activeFamilyId)|\(session.role)")
        }
        .onChange(of: "\(session.me.id)|\(session.activeFamilyId)|\(session.role)") { _, _ in createOpen = false }
    }
}

// Observe this window's events directly: another active scene must not resume a hidden screen.
@MainActor
private struct ApiKeysUsageLifecycle: UIViewRepresentable {
    let onVisibilityChange: (Bool) -> Void

    func makeUIView(context: Context) -> ObserverView {
        let view = ObserverView()
        view.isUserInteractionEnabled = false
        view.onVisibilityChange = onVisibilityChange
        return view
    }
    func updateUIView(_ view: ObserverView, context: Context) {
        view.onVisibilityChange = onVisibilityChange
    }
    static func dismantleUIView(_ view: ObserverView, coordinator: ()) { view.stop() }

    final class ObserverView: UIView {
        var onVisibilityChange: (Bool) -> Void = { _ in }
        private weak var observedScene: UIWindowScene?

        override func didMoveToWindow() {
            super.didMoveToWindow()
            NotificationCenter.default.removeObserver(self)
            observedScene = window?.windowScene
            guard let scene = observedScene else { onVisibilityChange(false); return }
            let center = NotificationCenter.default
            center.addObserver(self, selector: #selector(hide(_:)), name: UIScene.willDeactivateNotification, object: scene)
            center.addObserver(self, selector: #selector(hide(_:)), name: UIScene.didEnterBackgroundNotification, object: scene)
            center.addObserver(self, selector: #selector(show(_:)), name: UIScene.didActivateNotification, object: scene)
            center.addObserver(self, selector: #selector(hide(_:)), name: UIScene.didDisconnectNotification, object: scene)
            // Re-attaching (popping a route pushed over this screen) brings no scene notification;
            // report this window's own state, or polling and Refresh usage stay off after the return.
            onVisibilityChange(scene.activationState == .foregroundActive)
        }
        @objc private func hide(_ notification: Notification) { onVisibilityChange(false) }
        @objc private func show(_ notification: Notification) { onVisibilityChange(true) }
        func stop() {
            NotificationCenter.default.removeObserver(self)
            observedScene = nil
            onVisibilityChange(false)
        }
    }
}

// Credentials live only in this form's state, never in CreateSubmit, a saved draft or the vault.
// The PAT endpoint has no idempotency-key contract; an unanswered write must never auto-replay.
@MainActor
final class ApiKeyCreateState: ObservableObject {
    private var epoch = 0
    private var retired = false
    @Published var password = ""
    @Published var code = ""
    @Published private(set) var busy = false
    @Published private(set) var token: String? = nil
    @Published private(set) var error: String? = nil
    @Published private(set) var factorRequired = false
    let authRetries = AuthRetryState()
    // TWIN: Android ApiKeyCreateWrites. Proof and completion share this ViewModel-owned
    // lifetime, so rebuilding the dialog cannot retire an in-flight shown-once key.
    let ownerCode = SigninLinkState()
    // A passkey-only account sends its passkey with the password.
    let reauth = ReauthPasskeyState()

    // Typed secrets go at the app lock; a key shown once waits for the unlock.
    private var boundary: NSObjectProtocol?
    init() {
        boundary = TokenStore.onSessionBoundary { [weak self] in self?.password = ""; self?.code = "" }
    }
    deinit { if let boundary { NotificationCenter.default.removeObserver(boundary) } }

    @Published private(set) var statusRefresh = 0
    var dismissBlocked: Bool { busy || token != nil }
    func retryStatus() { statusRefresh += 1 }

    func canSubmit(name: String, scopes: [String], twofaEnabled: Bool?) -> Bool {
        let trimmedCode = code.trimmingCharacters(in: .whitespacesAndNewlines)
        return !retired && !busy && ownerCode.canSubmit(authRetries, "createKey") && token == nil && !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
            !password.isEmpty && !scopes.isEmpty && twofaEnabled != nil &&
            (!(factorRequired || twofaEnabled == true) || (4...64).contains(trimmedCode.count))
    }

    func begin(name: String, scopes: [String], readOnly: Bool, expiresIn: String?, familyId: String?, twofaEnabled: Bool?) -> ApiTokenCreate? {
        guard canSubmit(name: name, scopes: scopes, twofaEnabled: twofaEnabled) else { return nil }
        busy = true
        error = nil
        return ApiTokenCreate(name: name.trimmingCharacters(in: .whitespacesAndNewlines), current_password: password, family_id: familyId,
                              scopes: scopes, read_only: readOnly, expires_in: expiresIn,
                              totp_code: factorRequired || twofaEnabled == true ? code.trimmingCharacters(in: .whitespacesAndNewlines) : nil)
    }

    func succeeded(_ token: String) {
        guard !retired else { return }
        password = ""
        code = ""
        busy = false
        self.token = token
        authRetries.clear("createKey")
    }

    func failed(_ failure: Error) {
        guard !retired else { return }
        authRetries.record("createKey", failure)
        // Nothing was sent, or the server asked for the passkey: keep what was typed.
        if authRetry(failure) == nil && !isPasskeyRequired(failure) && !(failure is ReauthPasskeyRefusal) {
            password = ""
            code = ""
        }
        busy = false
        if let api = failure as? ApiError, OfflinePolicy.isApiRejection(failure, statusCodes: [400]),
           ["two-factor code is required", "two-factor code required", "invalid two-factor code"].contains(api.detail?.lowercased() ?? "") {
            factorRequired = true
            statusRefresh += 1
        }
        error = apiKeyCreateFailureMessage(failure)
    }

    func clear() {
        ownerCode.clear()
        authRetries.clearAll()
        epoch += 1
        password = ""
        code = ""
        busy = false
        token = nil
        error = nil
        factorRequired = false
        statusRefresh = 0
    }

    func retire() { retired = true; clear() }

    // The dialog and tests share this settlement path, including the list/status refreshes.
    func create(_ repo: DossierMDRepository, request: ApiTokenCreate,
                onCreated: () -> Void, onUnconfirmed: () -> Void) async {
        guard !retired, busy else { return }
        let generation = epoch
        do {
            let result = try await reauth.send(repo.api, familyId: request.family_id) { proof in
                var sending = request
                sending.passkey_handle = proof?.handle
                sending.passkey_assertion = proof?.assertion
                return try await ownerCode.perform(repo, sending) { body in
                    try await boundedFormWrite { [repo] in try await repo.createApiToken(body) }
                }
            }
            guard epoch == generation else { return }
            guard let token = result.token, !token.isEmpty else { throw URLError(.badServerResponse) }
            succeeded(token)
            onCreated()
        } catch is CancellationError { if epoch == generation { busy = false }; return
        } catch {
            guard epoch == generation else { return }
            failed(error)
            if formWriteOutcomeUnknown(error) { onUnconfirmed() }
        }
    }

}

// TWIN: Android ApiKeysScreen.kt ↔ web DeveloperPage.tsx, using existing step-up copy.
private func apiKeyCreateFailureMessage(_ failure: Error) -> String {
    if let refusal = failure as? ReauthPasskeyRefusal { return refusal.message }
    if let api = failure as? ApiError, api.status == 400,
       ["passkey_required", "reauth_failed"].contains(api.structuredDetail?["code"] as? String ?? ""),
       let coded = reauthFactorMessage(api) { return coded }
    if let message = authErrorMessage(failure) { return message }
    if formWriteOutcomeUnknown(failure) { return UNCONFIRMED_WRITE_MESSAGE }
    let fallback = "Could not create the API key."
    if let api = failure as? ApiError, !OfflinePolicy.isApiRejection(failure, statusCodes: [api.status]) { return fallback }
    if OfflinePolicy.isApiRejection(failure, statusCodes: [422]) {
        return "Check the name and options, then try again."
    }
    if let api = failure as? ApiError, api.status == 400 {
        switch api.detail?.lowercased() {
        case "current password is incorrect", "current password incorrect": return "That password didn't match."
        case "two-factor code is required", "two-factor code required": return "Enter the 6-digit code from your app or a recovery code."
        case "invalid two-factor code": return "Invalid code. Try again."
        default: break
        }
    }
    let message = formWriteFailureMessage(failure, fallback)
    return message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? fallback : message
}

@MainActor
private struct CreateApiKeyDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    @ObservedObject var form: ApiKeyCreateState
    let onCreated: () -> Void
    let onUnconfirmed: () -> Void
    /// The signed-in `/me`, so a passkey-only account knows up front (`passkeyNeededUpFront`).
    var me: Me? = nil
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var access = "read"
    @State private var customScopes: Set<String> = []
    @State private var expiresIn = "90d"
    @State private var status: LoadState<TwoFAStatus> = .loading
    @State private var scopes: LoadState<[ApiScopeOut]> = .loading
    @State private var scopesRefresh = 0
    @State private var copied = false

    private var selectedScopes: [String] { access == "custom" ? customScopes.sorted() : [access] }
    private var requiresCode: Bool { form.factorRequired || status.value?.enabled == true }

    var body: some View {
        AuthRetryScope(state: form.authRetries) {
        SigninLinkScope(state: form.ownerCode) {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        if let token = form.token {
                            Text("Your new API key. Copy it now — for your security it is never shown again. Treat it like a password.")
                            Text(token).font(.system(.body, design: .monospaced))
                            Button("Copy API key") { copyShareText(token, sensitive: true); copied = true }
                            if copied { MutedText("API key copied") }
                            Button("Done — I've saved it") { form.clear(); dismiss() }
                        } else {
                            MutedText("A key lets a script or another app access this family's data. Start read-only unless the tool needs to add data.")
                            Field("Name", text: Binding(get: { name }, set: { name = String($0.prefix(120)) }))
                                .disabled(form.busy)
                            MutedText("What will use this key — e.g. “Weight-tracking script”.")
                            Text("Access")
                            ChipRow(options: [("read", "Read only"), ("write", "Read & write"), ("custom", "Custom…")], selected: access) { access = $0 }
                                .disabled(form.busy)
                            if access == "read" { MutedText("Can look at data, can never change it. Recommended.") }
                            if access == "write" { MutedText("Can also log readings, doses and events.") }
                            if access == "custom" {
                                MutedText("Pick exactly which permissions the key gets.")
                                if customScopes.isEmpty { MutedText("Pick at least one permission, or choose Read only.") }
                                scopePicker
                            }
                            ExpandSection("Advanced options") {
                                MenuPicker(label: "Expires", options: [("30d", "After 30 days"), ("90d", "After 90 days (recommended)"),
                                                                      ("365d", "After a year"), ("never", "Never")], selected: expiresIn) { expiresIn = $0 }
                                    .disabled(form.busy)
                                MutedText("Expired keys stop working automatically — a safety net for keys you forget about.")
                            }
                            SecureInput("Current password", text: $form.password)
                                .textContentType(.password)
                                .disabled(form.busy)
                            if requiresCode {
                                Field("Authenticator code or two-factor recovery code", text: Binding(get: { form.code }, set: { form.code = String($0.prefix(64)) }))
                                    .textContentType(.oneTimeCode)
                                    .textInputAutocapitalization(.never)
                                    .autocorrectionDisabled()
                                    .disabled(form.busy)
                            }
                            if status.error != nil {
                                MutedText("Two-factor status couldn't be checked. Connect to the internet and try again.")
                                Button("Retry") { form.retryStatus() }.disabled(form.busy)
                            }
                            ReauthPasskeyNote(reauth: form.reauth)
                            SigninCodeEntry(repo: repo, state: form.ownerCode, disabled: form.busy)
                            AuthRetryNotice(state: form.authRetries, action: "createKey")
                            if !form.authRetries.showsRetry("createKey"), let error = form.error { WriteErrorText(message: error) }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(form.token == nil ? "Create an API key" : "Your new API key")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if form.token == nil {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { form.clear(); dismiss() }.disabled(form.busy)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button(form.busy ? "Creating…" : form.authRetries.label("createKey", "Create key"), action: create)
                            .disabled(!form.canSubmit(name: name, scopes: selectedScopes, twofaEnabled: status.value?.enabled))
                    }
                }
            }
        }
        .interactiveDismissDisabled(form.dismissBlocked)
        .loadTask(id: form.statusRefresh, into: $status) { try await repo.api.twofaStatus() }
        .reauthPasskeyUpFront(form.reauth, me: me, twoFactorEnabled: status.value?.enabled)
        .loadTask(id: scopesRefresh, into: $scopes) { try await repo.apiScopes() }
        .onDisappear { if !form.dismissBlocked { form.clear() } }
        }
        }
    }

    @ViewBuilder private var scopePicker: some View {
        switch scopes {
        case .loading: ProgressView()
        case .failed:
            MutedText("Couldn't load permissions.")
            Button("Retry permissions") { scopesRefresh += 1 }.disabled(form.busy)
        case .loaded(let options):
            ForEach(options, id: \.key) { scope in
                Toggle("\(scope.key) — \(scope.description)", isOn: Binding(
                    get: { customScopes.contains(scope.key) },
                    set: { selected in
                        if selected { customScopes.insert(scope.key) } else { customScopes.remove(scope.key) }
                    }
                )).disabled(form.busy)
            }
        }
    }

    private func create() {
        guard let request = form.begin(name: name, scopes: selectedScopes, readOnly: access == "read",
                                       expiresIn: expiresIn == "never" ? nil : expiresIn,
                                       familyId: familyId, twofaEnabled: status.value?.enabled) else { return }
        Task { @MainActor in
            await form.create(repo, request: request, onCreated: onCreated, onUnconfirmed: onUnconfirmed)
        }
    }
}

/// Small muted status pill ("Revoked" / "Expired") — the web KeyRow badge.
private struct KeyBadge: View {
    let label: String

    init(_ label: String) {
        self.label = label
    }

    var body: some View {
        Text(label)
            .font(.caption2)
            .fontWeight(.semibold)
            .foregroundStyle(Color.brandMutedFg)
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Capsule().fill(Color.brandMuted))
    }
}

/// One key: name + status badge, the "dmk_…1234 · access · dates" detail line, a
/// lazily-loaded usage summary on expand, and Revoke behind the shared confirm.
private struct ApiKeyRow: View {
    let repo: DossierMDRepository
    let token: ApiTokenOut
    @ObservedObject var reads: ApiKeysUsageReads
    let onRevoked: () -> Void
    let onError: (String) -> Void

    @State private var confirmRevoke = false
    @State private var busy = false
    @StateObject private var retries = AuthRetryState()

    var body: some View {
        let revoked = token.revoked_at != nil || reads.acknowledgedRevokes.contains(token.id)
        let expired = !revoked && isApiTokenExpired(token)
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Text(token.name)
                    .font(.body)
                    .fontWeight(.medium)
                if revoked {
                    KeyBadge("Revoked")
                } else if expired {
                    KeyBadge("Expired")
                }
                Spacer(minLength: 0)
                if !revoked {
                    Button {
                        confirmRevoke = true
                    } label: {
                        Text("Revoke")
                            .font(.subheadline)
                            .foregroundStyle(Color.brandDestructive)
                    }
                    .buttonStyle(.plain)
                    .disabled(busy)
                }
            }
            MutedText(subtitle)
            AuthRetryNotice(state: retries, action: "revokeKey")
            if !revoked {
                ExpandSection("Usage", onOpenChange: { open in
                    reads.setExpanded(token.id, open: open)
                    if open { Task { await reads.refresh() } }
                }) {
                    ApiKeyUsage(reads: reads, tokenId: token.id)
                }
            }
            Divider().overlay(Color.brandBorder)
        }
        .opacity(revoked ? 0.6 : 1)
        .confirmDialog(
            "Revoke “\(token.name)”?",
            isPresented: $confirmRevoke,
            message: "Anything using this key stops working immediately. This can't be " +
                "undone — create a new key if you need access again." +
                (retries.message("revokeKey").map { "\n\n\($0)" } ?? ""),
            confirmLabel: retries.label("revokeKey", "Revoke key"),
            confirmEnabled: !busy && retries.canRetry("revokeKey"),
            onConfirm: revoke
        )
    }

    private var subtitle: String {
        var parts = [
            "dmk_…\(token.last_four)",
            accessSummary(token),
            "Created \(fmtDate(token.created_at))",
            token.last_used_at.map { "Last used \(fmtDateTime($0))" } ?? "Never used",
        ]
        if let expires = token.expires_at {
            parts.append("Expires \(fmtDate(expires))")
        }
        return parts.joined(separator: " · ")
    }

    private func revoke() {
        guard !busy, retries.canRetry("revokeKey") else { return }
        busy = true
        Task { @MainActor in
            do {
                try await repo.revokeApiToken(token.id)
                reads.acknowledgeRevoke(token.id)
                retries.clear("revokeKey")
                onRevoked()
            } catch {
                retries.record("revokeKey", error)
                if !retries.showsRetry("revokeKey") { onError("Could not revoke the key.") }
            }
            busy = false
        }
    }
}

/// Per-key 30-day request summary, fetched when the row's Usage section expands —
/// text-only on mobile (the per-day chart stays on the web Developer page).
private struct ApiKeyUsage: View {
    @ObservedObject var reads: ApiKeysUsageReads
    let tokenId: String

    var body: some View {
        let usage = reads.usage[tokenId] ?? RetainedRead<ApiUsageOut>()
        Group {
            if usage.refreshError != nil {
                MutedText("Couldn't refresh usage. Showing the last successful usage.")
                Button("Retry usage") { Task { await reads.refresh() } }
            }
            switch usage.result {
            case .loading: ProgressView().controlSize(.small)
            case .failed:
                MutedText("Couldn't load usage.")
                Button("Retry usage") { Task { await reads.refresh() } }
            case .loaded(let u):
                MutedText(apiUsageSummary(u.points.reduce(0) { $0 + $1.requests }, u.points.reduce(0) { $0 + $1.errors }))
            }
            MutedText(apiUsageNote)
        }
    }
}
