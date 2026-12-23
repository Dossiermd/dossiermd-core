import SwiftUI

// Settings → Advanced → AI assistants. TWIN: web pages/AiAssistantsPage.tsx
// ↔ Android ui/AiAssistantsScreen.kt; copy in UI/AiAssistants.swift. Consent is web-only.
// Port of android ui/AiAssistantsScreen.kt — Kotlin names verbatim (ios/PORTING.md).

/// The minted connector token, held for ONE screen instance only. TWIN: Android McpTokenState
/// (ui/AiAssistantsScreen.kt); pattern of `ConnectionCodeState`. Never vaulted, queued, saved,
/// logged or put in a repository payload. Cleared on Done, on disappear (leaving the screen), by the
/// content identity (session boundary — lock and sign-out — family and role) and, as a backstop for
/// a holder that outlives its screen, by `MainViewModel`'s `onSessionEnding` through `clearAll()`.
@MainActor
final class McpTokenState: ObservableObject {
    private var owner: String?
    private var generation = 0
    @Published private(set) var minted: String?
    /// The open share sheet that holds this token; it closes with the token, so a lock never leaves it up.
    weak var shareSheet: UIViewController?

    private static let live = NSHashTable<McpTokenState>.weakObjects()
    /// Every live holder drops its token (session end, duress).
    static func clearAll() { live.allObjects.forEach { $0.clear() } }

    init() { Self.live.add(self) }

    func begin(owner: String) -> Int {
        if self.owner != owner { clear() }
        self.owner = owner
        generation += 1
        return generation
    }
    func isCurrent(owner: String, generation: Int) -> Bool { self.owner == owner && self.generation == generation }
    @discardableResult
    func publish(owner: String, generation: Int, token: String) -> Bool {
        guard isCurrent(owner: owner, generation: generation) else { return false }
        minted = token
        return true
    }
    func clear() {
        generation += 1; owner = nil; minted = nil
        shareSheet?.presentingViewController?.dismiss(animated: false)
        shareSheet = nil
    }
}

/// A refusal the server explained, shown as it said it; anything else gets fixed copy. TWIN: web failureMessage.
private func mcpFailureMessage(_ error: Error, _ fallback: String) -> String {
    if (error as? ApiError).flatMap(errorDetailCode) == "role_read_only" { return VIEWER_READ_ONLY_NOTE }
    if formWriteOutcomeUnknown(error) { return UNCONFIRMED_WRITE_MESSAGE }
    return formWriteFailureMessage(error, fallback)
}

struct AiAssistantsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var onOpenHelp: () -> Void = {}
    @State private var boundary = 0

    var body: some View {
        if session.flag("mcp_connector") {
            // A session, lock, family or role boundary remounts the content, dropping any minted token.
            AiAssistantsContent(repo: repo, session: session, onOpenHelp: onOpenHelp)
                .id("\(ObjectIdentifier(repo))|\(repo.tokens.refreshOwner()?.generation ?? -1)|\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(boundary)")
                .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
                    McpTokenState.clearAll()
                    boundary += 1
                }
        }
    }
}

private struct AiAssistantsContent: View {
    let repo: DossierMDRepository
    let session: Session
    let onOpenHelp: () -> Void

    @State private var refresh = 0
    @State private var overview: LoadState<McpOverviewOut> = .loading
    @State private var data: McpOverviewOut?
    @State private var status: String?
    @State private var error: String?
    @State private var busy = false
    @State private var disconnectFor: McpGrantOut?
    @State private var createOpen = false
    @State private var visible = false

    var body: some View {
        ScreenColumn(AI_ASSISTANTS_TITLE, eyebrow: "Settings · Advanced") {
            SectionCard(HOW_TO_CONNECT_HEADING) {
                MutedText(AI_ASSISTANTS_INTRO)
                Text(AI_ASSISTANTS_LIMITS).font(.subheadline)
                if let data { CopyValueRow(label: ENDPOINT_LABEL, value: data.endpoint_url) }
                Text(CONNECT_HOSTED_HEADING).font(.subheadline.weight(.semibold))
                MutedText(CONNECT_HOSTED_STEPS)
                Text(CONNECT_LOCAL_HEADING).font(.subheadline.weight(.semibold))
                MutedText(CONNECT_LOCAL_STEPS)
                Button(HELP_LINK_LABEL, action: onOpenHelp)
            }
            SectionCard(CONNECTIONS_HEADING) {
                if let status { Text(status).font(.subheadline) }
                if let error { WriteErrorText(message: error) }
                if let data {
                    if overview.error != nil { loadError }
                    if data.grants.isEmpty { MutedText(NO_CONNECTIONS) }
                    ForEach(data.grants) { grant in
                        GrantRow(grant: grant, busy: busy) { error = nil; status = nil; disconnectFor = grant }
                    }
                    if data.available, !session.activeFamilyId.isEmpty {
                        Button(CREATE_TOKEN) { createOpen = true }.buttonStyle(.borderedProminent)
                    } else {
                        MutedText(AI_ASSISTANTS_UNAVAILABLE)
                    }
                } else if overview.error != nil {
                    loadError
                } else {
                    ProgressView().controlSize(.small)
                }
            }
        }
        .onAppear { visible = true }
        .onDisappear { visible = false }
        .loadTask(id: refresh, into: $overview) { try await repo.api.mcpOverview() }
        .onChange(of: overview.value) { _, value in if let value { data = value } }
        .onChange(of: status) { _, message in
            if let message { UIAccessibility.post(notification: .announcement, argument: message) }
        }
        .confirmDialog(
            disconnectFor.map { disconnectTitle(grantLabel($0)) } ?? DISCONNECT,
            isPresented: Binding(get: { disconnectFor != nil }, set: { if !$0 { disconnectFor = nil } }),
            message: disconnectDescription(disconnectFor.flatMap { signedInAt($0) }),
            confirmLabel: DISCONNECT,
            onConfirm: { if let grant = disconnectFor { revoke(grant) } }
        )
        .sheet(isPresented: $createOpen) {
            CreateTokenSheet(repo: repo, session: session, endpointUrl: data?.endpoint_url ?? "",
                             onSettled: { refresh += 1 }, onClose: { createOpen = false })
        }
    }

    private var loadError: some View {
        VStack(alignment: .leading, spacing: 4) {
            WriteErrorText(message: AI_ASSISTANTS_LOAD_ERROR)
            Button("Try again") { refresh += 1 }
        }
    }

    private func revoke(_ grant: McpGrantOut) {
        guard !busy else { return }
        guard !OfflineState.shared.shortCircuit else { error = OFFLINE_WRITE_MESSAGE; return }
        busy = true; error = nil; status = nil
        Task { @MainActor in
            defer { if visible { busy = false; refresh += 1 } }
            do {
                try await boundedFormWrite { [repo] in try await repo.api.revokeMcpGrant(grant.id) }
                if visible { status = DISCONNECTED }
            } catch {
                if visible { self.error = mcpFailureMessage(error, DISCONNECT_FAILED) }
            }
        }
    }
}

/// When a hosted connection signed in, in the account's format; nil for a token.
private func signedInAt(_ grant: McpGrantOut) -> String? {
    grant.kind == "oauth" ? fmtDateTime(grant.created_at) : nil
}

private struct GrantRow: View {
    let grant: McpGrantOut
    let busy: Bool
    let onDisconnect: () -> Void

    var body: some View {
        let label = grantLabel(grant)
        let signedIn = signedInAt(grant)
        let details = [
            signedIn.map { signedInLabel($0) } ?? TOKEN_KIND_LABEL,
            scopeLabel(grant.scope),
            grant.family_name,
            lastUsedLabel(grant.last_used_at.map { fmtDateTime($0) }),
            grant.expires_at.map { expiresLabel(fmtDate($0)) },
        ].compactMap { $0 }.joined(separator: " · ")
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(label).font(.subheadline.weight(.medium))
                if let host = grantHostLine(grant) { Text(host).font(.footnote.weight(.medium)) }
                Text(details).font(.footnote).foregroundStyle(Color.brandMutedFg)
            }
            Spacer(minLength: 0)
            Button(DISCONNECT, action: onDisconnect)
                .buttonStyle(.bordered)
                .foregroundStyle(Color.brandDestructive)
                .disabled(busy)
                .accessibilityLabel(disconnectLabel(label, signedIn))
        }
        .padding(.vertical, 6)
    }
}

/// The mint: the form, then the token-once panel. The token lives in this sheet's `McpTokenState`.
private struct CreateTokenSheet: View {
    let repo: DossierMDRepository
    let session: Session
    let endpointUrl: String
    let onSettled: () -> Void
    let onClose: () -> Void

    @StateObject private var token = McpTokenState()
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    @State private var name = ""
    @State private var access = "read"
    @State private var expiresIn = "90d"
    @State private var busy = false
    @State private var error: String?
    @State private var visible = false

    private var canWrite: Bool { canEdit(session) }
    private var owner: String { "\(repo.tokens.refreshOwner()?.generation ?? -1)|\(session.me.id)|\(session.activeFamilyId)|\(session.role)" }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        if let minted = token.minted {
                            MutedText(TOKEN_ONCE_NOTE)
                            CopyValueRow(label: TOKEN_LABEL, value: minted, token: token)
                            if let command = claudeCodeCommand(endpointUrl, minted) {
                                CopyValueRow(label: CLAUDE_CODE_LABEL, value: command, token: token)
                            }
                            CopyValueRow(label: CLAUDE_DESKTOP_LABEL, value: claudeDesktopConfig(endpointUrl, minted), token: token)
                            MutedText(BRIDGE_PATH_NOTE)
                            Button(TOKEN_DONE) { token.clear(); onClose() }.buttonStyle(.borderedProminent)
                        } else {
                            MutedText(CREATE_TOKEN_DESCRIPTION)
                            Field(TOKEN_NAME_LABEL, text: Binding(get: { name }, set: { name = String($0.prefix(120)) }))
                                .disabled(busy)
                            MutedText(TOKEN_NAME_HINT)
                            McpAccessChoice(legend: ACCESS_LABEL, scope: access, onChange: { access = $0 },
                                            writeOffered: canWrite, viewerNote: !canWrite)
                                .disabled(busy)
                            Text(EXPIRY_LABEL).font(.subheadline)
                            ChipRow(options: EXPIRY_OPTIONS, selected: expiresIn) { expiresIn = $0 }
                                .disabled(busy)
                                .accessibilityLabel(EXPIRY_LABEL)
                            if let error { WriteErrorText(message: error) }
                        }
                    }
                    .padding(16)
                    // Redacted where SwiftUI applies privacy redaction; the app-switcher snapshot is
                    // covered by ScenePrivacyCoverController. iOS cannot block screenshots or recording.
                    .privacySensitive()
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(token.minted == nil ? CREATE_TOKEN : TOKEN_ONCE_TITLE)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if token.minted == nil {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { token.clear(); onClose() }.disabled(busy)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button(CREATE_TOKEN_SUBMIT, action: create)
                            .disabled(busy || name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }
            }
        }
        .sharingAuthHost(sharing, repo: repo, familyId: session.activeFamilyId)
        .interactiveDismissDisabled(busy || token.minted != nil)
        .onAppear { visible = true }
        .onDisappear { visible = false; token.clear() }
    }

    private func create() {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !busy, !trimmed.isEmpty else { return }
        guard !OfflineState.shared.shortCircuit else { error = OFFLINE_WRITE_MESSAGE; return }
        let captured = owner
        let generation = token.begin(owner: captured)
        busy = true; error = nil
        let body = McpTokenCreate(family_id: session.activeFamilyId, name: trimmed,
                                  scope: canWrite ? access : "read", expires_in: expiresIn)
        Task { @MainActor in
            defer {
                if visible, token.isCurrent(owner: captured, generation: generation) { busy = false }
                if visible { onSettled() }
            }
            do {
                let result = try await sharing.runSharing(repo) { [repo] stepUp in try await repo.api.createMcpToken(body, stepUpToken: stepUp) }
                if visible { token.publish(owner: captured, generation: generation, token: result.token) }
            } catch {
                guard visible, token.isCurrent(owner: captured, generation: generation) else { return }
                // a 404 means the active family can't connect, even though another may.
                self.error = OfflinePolicy.isApiRejection(error, statusCodes: [404])
                    ? CREATE_TOKEN_FAMILY_UNAVAILABLE : mcpFailureMessage(error, CREATE_TOKEN_FAILED)
            }
        }
    }
}

/// The one "Access" choice for an AI assistant (Read only / Read and add entries). Read is always
/// offered; write only when `writeOffered`. TWIN: web components/McpAccessChoice.tsx ↔ Android McpAccessChoice.
struct McpAccessChoice: View {
    let legend: String
    let scope: String
    let onChange: (String) -> Void
    let writeOffered: Bool
    let viewerNote: Bool

    var body: some View {
        let choices = writeOffered ? ["read", "write"] : ["read"]
        let chosen = writeOffered ? scope : "read"
        VStack(alignment: .leading, spacing: 6) {
            Text(legend).font(.subheadline.weight(.medium))
            ForEach(choices, id: \.self) { value in
                Button { onChange(value) } label: {
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: chosen == value ? "largecircle.fill.circle" : "circle")
                            .accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(scopeLabel(value)).font(.subheadline.weight(.medium))
                            MutedText(value == "write" ? ACCESS_WRITE_HINT : ACCESS_READ_HINT)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(chosen == value ? [.isSelected] : [])
            }
            if viewerNote { MutedText(VIEWER_READ_ONLY_NOTE) }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(legend)
    }
}

/// A labelled value that wraps (never scrolls sideways) with a Copy button named after it. A sensitive
/// value is not selectable, because a long-press copy would neither expire nor stay on this device;
/// Share is the deliberate way to move it to a computer.
private struct CopyValueRow: View {
    let label: String
    let value: String
    /// The token this value holds; nil for a value that is not a secret.
    var token: McpTokenState?
    @State private var copied = false
    private var sensitive: Bool { token != nil }

    private var text: some View {
        Text(value).font(.system(.footnote, design: .monospaced)).fixedSize(horizontal: false, vertical: true)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.footnote.weight(.medium))
            if sensitive { text } else { text.textSelection(.enabled) }
            HStack(spacing: 8) {
                Button("Copy") { copyShareText(value, sensitive: sensitive); copied = true }
                    .accessibilityLabel("Copy \(label)")
                if let token { Button("Share") { token.shareSheet = shareSensitiveText(value) }.accessibilityLabel("Share \(label)") }
                if copied { MutedText("Copied") }
            }
            if copied && sensitive { MutedText("The copy lasts one minute and stays on this device. Use Share to send it to a computer.") }
        }
        .onChange(of: value) { _, _ in copied = false }
    }
}
