import SwiftUI

// TWIN: web ConnectionsPage.tsx ↔ Android ui/ConnectionsScreen.kt.
private func connectionRefusalCode(_ error: Error, _ status: Int) -> String? {
    guard OfflinePolicy.isApiRejection(error, statusCodes: [status]), let api = error as? ApiError,
          let data = api.body.data(using: .utf8),
          let body = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = body["detail"] as? [String: Any], detail["message"] is String else { return nil }
    return detail["code"] as? String
}

private func connectionAdmissionRefused(_ error: Error) -> Bool {
    guard let code = connectionRefusalCode(error, 503) else { return false }
    return ["security_store_unavailable", "resource_busy", "kdf_busy", "restore_replay_pending"].contains(code)
}

/// The connection left the status the person saw, and nothing was ended. The other 409s (a busy lock,
/// the person limit) keep the dialog. TWIN: web DisconnectDialog `isConnectionChanged` ↔ Android.
func connectionChanged(_ error: Error) -> Bool {
    connectionRefusalCode(error, 409) == "connection_changed"
}

/// Whether a connection write may have been saved. A refusal DossierMD made before the write, and a request
/// that never left the phone, are definite. TWIN: Android `connectionOutcomeUnknown`.
func connectionOutcomeUnknown(_ error: Error) -> Bool {
    formWriteOutcomeUnknown(error) && !connectionAdmissionRefused(error)
        && !(error is ClientUpgradeRequiredError) && foregroundRetryMessage(error) == nil
}

// Port of android ui/ConnectionsScreen.kt. Kotlin names verbatim (ios/PORTING.md).
// Every way to end a connection or a request is the one DisconnectDialog, in a `.sheet`.

// ↔ web ConnectionLinks.tsx / Android ui/ConnectionsScreen.kt.
func bridgeLinkStatus(_ status: String, _ bFamilyId: String, _ familyId: String) -> String {
    if status == "confirmed" { return "Linked" }
    return bFamilyId == familyId ? "Needs your confirmation" : "Waiting to confirm"
}

/**
 * Cross-unit connections + member linking. Two separate families connect by sharing
 * an expiring connection code; neither shares keys. Once accepted, you link
 * people across the two units ("my Brother is your self") to build a shared tree.
 */
struct ConnectionsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    @State private var boundary = 0

    var body: some View {
        let generation = repo.tokens.refreshOwner()?.generation
        ConnectionsContent(repo: repo, session: session, tokenGeneration: generation)
            .id("\(ObjectIdentifier(repo))|\(generation ?? -1)|\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(boundary)")
            .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
                boundary += 1
            }
    }
}

private struct ConnectionsContent: View {
    let repo: DossierMDRepository
    let session: Session

    let tokenGeneration: Int?
    @ObservedObject private var offline = OfflineState.shared
    @StateObject private var issue = ConnectionCodeState()
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    @State private var metadata: LoadState<ConnectionCodeStatus> = .loading
    @State private var metadataRefresh = 0
    @State private var codeConfirm: String?
    @State private var unknownMint = false
    @State private var needsStatus = false
    @State private var busy = false
    @State private var error: String?
    @State private var notKept: String?
    @State private var visible = false
    @State private var operation: Task<Void, Never>?
    @Environment(\.scenePhase) private var scenePhase
    @FocusState private var entryFocused: Bool
    private var owner: String { "\(tokenGeneration ?? -1)|\(session.me.id)|\(session.activeFamilyId)|\(session.role)" }
    private var currentSession: Bool { visible && repo.tokens.refreshOwner()?.generation == tokenGeneration }

    @State private var refresh = 0
    @State private var requestCode = ""
    @State private var showQr = false
    @State private var scanning = false
    @State private var conns: LoadState<[ConnectionOut]> = .loading
    // Kept as the person saw it, so a refresh can't change what their confirm ends.
    @State private var ending: ConnectionOut?
    @State private var recheck = false
    @State private var acceptFor: ConnectionOut?

    var body: some View {
        let fid = session.activeFamilyId
        // Connections are family management (server: admin) — members/viewers browse only.
        let manageable = canManage(session)
        let confirmation = codeConfirm ?? "replace"

        ScreenColumn("Connections") {
            if ending == nil, let error { Text(error).foregroundStyle(Color.brandDestructive).accessibilityAddTraits(.updatesFrequently) }
            if let notKept { Text(notKept) }
            if manageable {
                SectionCard("Your connection code") {
                    MutedText(CONNECTION_COPY["share"]!)
                    if let issued = issue.issued {
                        Text(issued.code).font(.system(.footnote, design: .monospaced))
                        MutedText(CONNECTION_COPY["expires"]!.replacingOccurrences(of: "{date/time}", with: fmtDateTime(issued.expires_at)))
                        HStack(spacing: 8) {
                            Button("Copy code") {
                                guard currentSession else { return }
                                copyShareText(issued.code, sensitive: true)
                            }.buttonStyle(.bordered)
                            Button(showQr ? "Hide QR" : "Show QR") { showQr.toggle() }.buttonStyle(.bordered)
                        }
                        if showQr, let bmp = qrBitmap(pairingQrValue(issued.code)) {
                            Image(uiImage: bmp).interpolation(.none).resizable().scaledToFit().frame(width: 200, height: 200)
                                .accessibilityLabel("Your family's pairing QR code")
                        }
                    } else if unknownMint || metadata.value?.exists == true {
                        MutedText(CONNECTION_COPY[unknownMint ? "unknownMint" : "revisit"]!)
                    }
                    if metadata.error != nil {
                        SectionReadError(message: "Couldn't check your connection code.") { metadataRefresh += 1 }
                    }
                    let replace = issue.issued != nil || metadata.value?.exists == true || unknownMint
                    Button(CONNECTION_COPY[replace ? "replace" : "create"]!) {
                        if replace { codeConfirm = "replace" } else { codeAction() }
                    }.disabled(busy || needsStatus || offline.shortCircuit || (metadata.value == nil && !unknownMint && issue.issued == nil))
                    if replace {
                        Button(CONNECTION_COPY["stop"]!) { codeConfirm = "stop" }.disabled(busy || needsStatus || offline.shortCircuit)
                    }
                }
                SectionCard("Connect with a relative") {
                    // Above both ways to send: a scanned code sends its request straight away.
                    ConnectionScopeNotice(stage: .CONNECT)
                    MutedText(CONNECTION_COPY["scanAlternative"]!)
                    Field("Their connection code", text: $requestCode).focused($entryFocused)
                    HStack(spacing: 8) {
                        Button { sendCode(requestCode) } label: { Text("Send request").frame(maxWidth: .infinity) }
                            .buttonStyle(.brandProminent).disabled(busy || offline.shortCircuit || requestCode.isEmpty)
                        Button("Scan QR") { scanning = true }.buttonStyle(.bordered).disabled(busy || offline.shortCircuit)
                    }
                }
            }

            switch conns {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("your connections") { refresh += 1 }
            case .loaded(let list):
                if list.isEmpty {
                    EmptyState(icon: "tray", title: "No connections yet.")
                } else {
                    let incoming = list.filter { $0.status == "pending" && $0.direction == "incoming" }
                    let accepted = list.filter { $0.status == "accepted" }
                    let sent = list.filter { $0.status == "pending" && $0.direction == "outgoing" }

                    if !incoming.isEmpty {
                        SectionCard("Requests to you") {
                            ForEach(incoming) { c in
                                ConnHeader(c: c)
                                if manageable {
                                    HStack(spacing: 8) {
                                        Button("Accept") { acceptFor = c }
                                            .buttonStyle(.plain)
                                            .foregroundStyle(Color.brandPrimary)
                                        Button("Decline") { askToEnd(c) }
                                            .buttonStyle(.plain)
                                            .foregroundStyle(Color.brandDestructive)
                                    }
                                } else {
                                    MutedText("A family admin can accept or decline this request.")
                                }
                            }
                        }
                    }
                    ForEach(accepted) { c in
                        SectionCard(c.other_family_name) {
                            ConnHeader(c: c)
                            if manageable {
                                // Accepted: full disconnect dialog (preserve-vs-remove + revoke shares).
                                Button("Disconnect") { askToEnd(c) }
                                    .buttonStyle(.plain)
                                    .foregroundStyle(Color.brandDestructive)
                            }
                            ConnectionLinksPanel(repo: repo, session: session, connectionId: c.id,
                                                 otherFamilyName: c.other_family_name, manageable: manageable)
                            if session.flag("break_glass") {
                                BreakGlassPanel(repo: repo, session: session, connection: c)
                            }
                        }
                    }
                    if !sent.isEmpty {
                        SectionCard("Sent requests") {
                            ForEach(sent) { c in
                                ConnHeader(c: c)
                                if manageable {
                                    Button("Cancel") { askToEnd(c) }
                                        .buttonStyle(.plain)
                                        .foregroundStyle(Color.brandDestructive)
                                }
                            }
                        }
                    }
                }
            }

            // Pending break-glass requests (page-level). Admins see all; anyone else sees the
            // requests about their own person (the server filters). Every role sees the
            // list, as on web; only a writer gets Decline (a viewer's veto is refused).
            if session.flag("break_glass") {
                IncomingBreakGlassCard(repo: repo, session: session)
            }
        }
        .onChange(of: notKept) { _, message in
            if let message { announce(message) }
        }
        .onChange(of: error) { _, message in
            if let message { announce(message) }
        }
        .sharingAuthHost(sharing, repo: repo, familyId: session.activeFamilyId)
        .onAppear { visible = true; recheckIfNeeded() }
        .onDisappear { visible = false; resetAuthority() }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { resetAuthority() }
            else if phase == .active { metadataRefresh += 1; recheckIfNeeded() }
        }
        .task(id: issue.issued?.expires_at) {
            guard let issued = issue.issued, let expiry = isoMillis(issued.expires_at) else { return }
            let delay = max(0, Double(expiry) / 1000 - Date().timeIntervalSince1970)
            do { try await Task.sleep(for: .seconds(delay)) } catch { return }
            issue.expire(); showQr = false
        }
        .loadTask(id: "\(owner)|\(metadataRefresh)", into: $metadata) {
            guard canManage(session) else { throw CancellationError() }
            let value = try await repo.api.connectionCodeStatus(fid)
            if currentSession, !Task.isCancelled { needsStatus = false }
            return value
        }
        .alert(CONNECTION_COPY[confirmation]!, isPresented: Binding(
            get: { codeConfirm != nil }, set: { if !$0 && !busy { codeConfirm = nil } }
        )) {
            Button("Cancel", role: .cancel) { codeConfirm = nil }.disabled(busy)
            Button(CONNECTION_COPY[confirmation]!) { codeConfirm = nil; codeAction(stop: confirmation == "stop") }.disabled(busy)
        } message: { Text(CONNECTION_COPY[confirmation + "Effect"]!) }
        .loadTask(id: "\(fid)|\(refresh)", into: $conns) {
            try await repo.api.connections(fid)
        }
        .sheet(isPresented: $scanning) {
            BarcodeScannerDialog(
                onDetected: { raw in
                    guard scanning, currentSession else { return }
                    scanning = false
                    sendCode(raw)
                    entryFocused = true
                },
                onDismiss: { scanning = false; entryFocused = true },
                connectionCode: true
            )
        }
        .sheet(item: $acceptFor) { c in
            ConnectionScopeConfirm(
                repo: repo, familyId: fid, title: "Connection request",
                question: "Connect with \(c.other_family_name)?", stage: .CONNECT, confirmLabel: "Accept & connect",
                write: { [repo] stepUp in _ = try await repo.api.acceptConnection(c.id, stepUpToken: stepUp) },
                onClose: { sent, _ in
                    acceptFor = nil
                    if sent { refresh += 1 }
                }
            )
        }
        .sheet(item: $ending) { c in
            DisconnectDialog(
                connection: c,
                onDismiss: { ending = nil },
                onConfirm: { mode, revokeShares in end(c, mode: mode, revokeShares: revokeShares) },
                busy: busy, error: error
            )
        }
    }

    private func askToEnd(_ connection: ConnectionOut) {
        guard !busy else { return }
        error = nil; ending = connection
    }
    private func end(_ connection: ConnectionOut, mode: String, revokeShares: Bool) {
        let fid = session.activeFamilyId
        act({ [repo] in try await endConnection(repo.api, familyId: fid, connection, mode: mode, revokeShares: revokeShares) },
            saved: { lost in ending = nil; notKept = linksNotKeptMessage(lost) },
            failed: { failure in
                // It may have ended, or changed first. Close the question and read the list again:
                // nothing is sent twice, and the next confirm is for what the list says now.
                let unknown = connectionOutcomeUnknown(failure)
                if unknown || connectionChanged(failure) { ending = nil; refresh += 1 }
                return unknown ? UNCONFIRMED_WRITE_MESSAGE : formWriteFailureMessage(failure, "Couldn't save this change. Try again.")
            })
    }

    private func recheckIfNeeded() {
        if recheck { recheck = false; refresh += 1 }
    }
    private func resetAuthority() {
        issue.clear(); showQr = false; requestCode = ""; scanning = false; codeConfirm = nil
        let interrupted = busy && ending != nil
        operation?.cancel(); operation = nil; busy = false; error = nil
        // A cancelled ending may still have landed: say so, and read the list again on return.
        if interrupted { ending = nil; error = UNCONFIRMED_WRITE_MESSAGE; recheck = true }
    }
    private func codeAction(stop: Bool = false) {
        guard !busy, !needsStatus, currentSession, canManage(session) else { return }
        guard !OfflineState.shared.shortCircuit else { error = OFFLINE_WRITE_MESSAGE; return }
        let captured = owner
        let generation = issue.begin(owner: captured)
        busy = true; error = nil
        operation = Task { @MainActor in
            defer {
                if currentSession, issue.isCurrent(owner: captured, generation: generation) { busy = false; operation = nil }
            }
            do {
                if stop {
                    try await boundedFormWrite { [repo, session] in try await repo.api.deleteConnectionCode(session.activeFamilyId) }
                    guard currentSession, issue.isCurrent(owner: captured, generation: generation) else { return }
                    issue.expire()
                } else {
                    let issued = try await sharing.runSharing(repo) { [repo, session] stepUp in try await repo.api.createConnectionCode(session.activeFamilyId, stepUpToken: stepUp) }
                    guard currentSession, issue.isCurrent(owner: captured, generation: generation) else { return }
                    _ = issue.publish(owner: captured, generation: generation, issued: issued)
                }
                showQr = false; unknownMint = false; codeConfirm = nil; metadataRefresh += 1
            } catch {
                guard currentSession, issue.isCurrent(owner: captured, generation: generation), !Task.isCancelled else { return }
                if connectionOutcomeUnknown(error) {
                    issue.expire(); showQr = false; unknownMint = !stop; codeConfirm = nil
                    self.error = UNCONFIRMED_WRITE_MESSAGE; needsStatus = true; metadataRefresh += 1
                } else { self.error = connectionFailure(error) }
            }
        }
    }
    private func connectionFailure(_ error: Error) -> String {
        if (error as? ApiError)?.status == 410 { return CONNECTION_COPY["upgrade"]! }
        if (error as? ApiError)?.status == 404 { return CONNECTION_COPY["invalid"]! }
        if connectionOutcomeUnknown(error) { return UNCONFIRMED_WRITE_MESSAGE }
        return formWriteFailureMessage(error, "Couldn't save this change.")
    }
    private func sendCode(_ raw: String) {
        guard currentSession, canManage(session) else { return }
        guard let code = parsePairingCode(raw) else { error = CONNECTION_COPY["invalid"]; return }
        let fid = session.activeFamilyId
        act(deadline: SHARING_WRITE_DEADLINE) { [repo, sharing] in
            _ = try await sharing.runSharing(repo) { stepUp in try await repo.api.requestConnection(fid, ConnectionCreate(connection_code: code), stepUpToken: stepUp) }
        }
    }
    /// A sharing write waits for a person at the proof prompt, so it passes ``SHARING_WRITE_DEADLINE``;
    /// each send inside `runSharing` keeps the form deadline. Android `ConnectionsScreen.act` has no outer bound.
    private func act<Answer: Sendable>(
        deadline: TimeInterval = OfflinePolicy.formWriteDeadline,
        _ block: @escaping @Sendable () async throws -> Answer,
        saved: @escaping (Answer) -> Void = { _ in },
        failed: ((Error) -> String)? = nil
    ) {
        guard !busy, currentSession else { return }
        guard !OfflineState.shared.shortCircuit else { error = OFFLINE_WRITE_MESSAGE; return }
        let captured = owner
        let generation = issue.begin(owner: captured)
        busy = true; error = nil; notKept = nil
        operation = Task { @MainActor in
            defer {
                if currentSession, issue.isCurrent(owner: captured, generation: generation) { busy = false; operation = nil }
            }
            do {
                let answer = try await boundedFormWrite(deadline: deadline, block)
                guard currentSession, issue.isCurrent(owner: captured, generation: generation), !Task.isCancelled else { return }
                saved(answer)
                requestCode = ""; refresh += 1
            } catch {
                guard currentSession, issue.isCurrent(owner: captured, generation: generation), !Task.isCancelled else { return }
                self.error = failed?(error) ?? connectionFailure(error)
            }
        }
    }
}

/// The link a person is about to make, held while its confirmation is open.
enum LinkIntent: Identifiable {
    case propose(MemberDto, LinkCandidateOut)
    case confirm(MemberLinkOut, MemberDto)

    var id: String {
        switch self {
        case .propose(let ours, let theirs): return "propose|\(ours.id)|\(theirs.id)"
        case .confirm(let link, let person): return "confirm|\(link.id)|\(person.id)"
        }
    }
    var question: String {
        switch self {
        case .propose(let ours, let theirs): return "Link “\(ours.display_name)” to “\(theirs.display_name)”?"
        case .confirm(let link, let person): return "Link “\(link.a_member_name)” to “\(person.display_name)”?"
        }
    }
    var confirmLabel: String {
        if case .propose = self { return "Propose link" }
        return "Confirm link"
    }
}

/// The confirmation behind Accept, Propose link and Confirm link: it shows what the other family will
/// see, and only its own button writes. A failure keeps it open. A sheet, because the notice is too
/// long for an alert; it hosts its own sharing proof, which can't be presented from behind it.
/// Twin: the ConfirmDialogs in Android ui/ConnectionsScreen.kt.
struct ConnectionScopeConfirm: View {
    let repo: DossierMDRepository
    let familyId: String
    let title: String
    let question: String
    let stage: ConnectionScopeStage
    var otherFamilyName: String? = nil
    let confirmLabel: String
    let write: @Sendable (String?) async throws -> Void
    /// Whether anything was sent (so the list must be read again), and whether it landed.
    let onClose: (_ sent: Bool, _ saved: Bool) -> Void

    @ObservedObject private var offline = OfflineState.shared
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    @State private var busy = false
    @State private var sent = false
    @State private var error: String?

    var body: some View {
        DialogSheet(title: title, saveLabel: confirmLabel, valid: !offline.shortCircuit, busy: busy, error: error,
                    onDismiss: { onClose(sent, false) }, onSave: { send() }) {
            Text(question).font(.headline).fixedSize(horizontal: false, vertical: true)
            ConnectionScopeNotice(stage: stage, otherFamilyName: otherFamilyName)
        }
        .interactiveDismissDisabled(busy)
        .sharingAuthHost(sharing, repo: repo, familyId: familyId)
    }

    private func send() {
        guard !busy else { return }
        busy = true; sent = true; error = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                try await sharing.runSharing(repo, send: write)
                onClose(true, true)
            } catch is CancellationError {
            } catch {
                // An answer that never came may still have saved: never say it plainly failed.
                self.error = connectionOutcomeUnknown(error)
                    ? UNCONFIRMED_WRITE_MESSAGE
                    : (error as? LocalWriteRefusal)?.message
                        ?? formWriteFailureMessage(error, "Couldn't save this change. Try again.")
            }
        }
    }
}

/** Per-connection people-linking: confirm what the other side proposed, propose your
 *  own, and remove links. Mirrors the web ConnectionLinks. */
private struct ConnectionLinksPanel: View {
    let repo: DossierMDRepository
    let session: Session
    let connectionId: String
    let otherFamilyName: String
    // Propose/confirm/remove are family management (server: admin); false = summary only.
    let manageable: Bool

    @State private var refresh = 0
    @State private var links: LoadState<[MemberLinkOut]> = .loading
    @State private var candidates: LoadState<[LinkCandidateOut]> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var mine: String?
    @State private var theirs: String?
    /// The person picked for each incoming proposal; the proposer's suggestion until then.
    @State private var chosen: [String: String] = [:]
    @State private var linking: LinkIntent?
    // "Manage links" — the propose/confirm/remove controls, collapsed by default so the card
    // leads with the summary (the web app puts these on a focused review page instead).
    @State private var managing = false
    @StateObject private var actions = ActionWrites()
    @State private var removal: LinkRemoval?

    var body: some View {
        let fid = session.activeFamilyId
        let active = (links.value ?? []).filter { $0.status != "removed" }

        // Compact, always-visible summary (matches the redesign): each linked person reads as
        // "Mine ↔ Theirs · Linked", "Name · Waiting to confirm", or "Name · Needs your
        // confirmation". The full propose/confirm/remove controls live behind "Manage links".
        VStack(alignment: .leading, spacing: 8) {
            SectionLabel("Linked people")
            ActionWriteErrors(writes: actions)
            if links.isLoading {
                ProgressView().controlSize(.small)
            } else if links.error != nil {
                SectionReadError(message: "The people linked on this connection could not be loaded.") { refresh += 1 }
            } else if active.isEmpty {
                MutedText("No people linked yet.")
            } else {
                ForEach(active) { link in
                    let iAmProposer = link.a_family_id == fid
                    if link.status == "confirmed" {
                        let mineName = iAmProposer ? link.a_member_name : (link.b_member_name ?? "?")
                        let theirsName = iAmProposer ? (link.b_member_name ?? "?") : link.a_member_name
                        LinkSummaryRow(
                            icon: "link",
                            tint: toneColor(.SAGE),
                            title: "\(mineName) ↔ \(theirsName)",
                            status: bridgeLinkStatus(link.status, link.b_family_id, fid)
                        )
                    } else if link.b_family_id == fid {
                        // They proposed; my side needs to confirm.
                        LinkSummaryRow(
                            icon: "bell.badge",
                            tint: Color.brandPrimary,
                            title: link.a_member_name,
                            status: bridgeLinkStatus(link.status, link.b_family_id, fid)
                        )
                    } else {
                        // I proposed; waiting for them.
                        LinkSummaryRow(
                            icon: "hourglass",
                            tint: toneColor(.OCHRE),
                            title: link.a_member_name,
                            status: bridgeLinkStatus(link.status, link.b_family_id, fid)
                        )
                    }
                }
            }

            // Admin-only: members/viewers keep the read-only summary above.
            if manageable {
                Button(managing ? "Hide management" : "Manage links") { managing.toggle() }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandPrimary)
            }
            if manageable && managing {
                ForEach(active) { link in
                    if link.status == "confirmed" {
                        RowItem(
                            title: "\(link.a_member_name) ↔ \(link.b_member_name ?? "?")",
                            subtitle: "Linked · tap to remove",
                            onClick: { removal = LinkRemoval(link: link, kind: .remove) }
                        )
                    } else if link.b_family_id == fid {
                        // They proposed; my side confirms by picking one of my people.
                        VStack(alignment: .leading, spacing: 6) {
                            MutedText("They want to link “\(link.a_member_name)” to one of your people:")
                            ReadFactSection(members, subject: "your people", onRetry: { refresh += 1 }) { myList in
                                let person = myList.first { $0.id == (chosen[link.id] ?? link.suggested_member_id) }
                                ChipRow(
                                    options: myList.map { ($0.id, $0.display_name) },
                                    selected: person?.id ?? ""
                                ) { chosen[link.id] = $0 }
                                Button("Confirm") {
                                    if let person { linking = .confirm(link, person) }
                                }
                                .buttonStyle(.brandProminent)
                                .disabled(person == nil)
                            }
                            Button("Dismiss") { removal = LinkRemoval(link: link, kind: .dismiss) }
                                .buttonStyle(.plain)
                                .foregroundStyle(Color.brandDestructive)
                        }
                    } else {
                        // I proposed; waiting for them.
                        RowItem(
                            title: link.a_member_name,
                            subtitle: "Waiting for them to confirm · tap to cancel",
                            onClick: { removal = LinkRemoval(link: link, kind: .cancel) }
                        )
                    }
                }

                // Propose a new link: my person ↔ their person.
                ReadFactSection(zipKnown(members, candidates), subject: "who can be linked", onRetry: { refresh += 1 }) { lists in
                    proposeLink(lists.0, lists.1)
                }
            }
        }
        .alert(removal?.title ?? "", isPresented: Binding(get: { removal != nil }, set: { if !$0 { removal = nil } }),
               presenting: removal) { removal in
            Button(removal.confirmLabel, role: .destructive) {
                act("remove|\(removal.link.id)") { _ = try await repo.api.removeLink(removal.link.id) }
            }
            Button("Keep link", role: .cancel) {}
        } message: { Text($0.message) }
        .sheet(item: $linking) { intent in
            ConnectionScopeConfirm(
                repo: repo, familyId: fid, title: "Link people", question: intent.question,
                stage: .LINK, otherFamilyName: otherFamilyName, confirmLabel: intent.confirmLabel,
                write: { [repo, connectionId] _ in
                    switch intent {
                    case .propose(let ours, let theirs):
                        _ = try await repo.api.proposeLink(connectionId, MemberLinkPropose(member_id: ours.id, suggested_member_id: theirs.id))
                    case .confirm(let link, let person):
                        _ = try await repo.api.confirmLink(link.id, MemberLinkConfirm(member_id: person.id))
                    }
                },
                onClose: { sent, saved in
                    if saved, case .propose = intent { mine = nil; theirs = nil }
                    linking = nil
                    if sent { refresh += 1 }
                }
            )
        }
        .loadTask(id: "\(connectionId)|\(refresh)", into: $links) {
            try await repo.api.connectionLinks(connectionId)
        }
        .loadTask(id: "\(connectionId)|\(refresh)|c", into: $candidates) {
            // Only an owner or admin may read the other family's people, and only they can link one.
            guard manageable else { throw CancellationError() }
            return try await repo.api.candidateMembers(connectionId)
        }
        .loadTask(id: "\(fid)|\(refresh)", into: $members) {
            try await repo.api.members(fid)
        }
    }

    @ViewBuilder private func proposeLink(_ myList: [MemberDto], _ theirList: [LinkCandidateOut]) -> some View {
        if !myList.isEmpty && !theirList.isEmpty {
            MutedText("Link a person")
            MutedText("Your person")
            ChipRow(options: myList.map { ($0.id, $0.display_name) }, selected: mine ?? "") { mine = $0 }
            MutedText("Their person")
            ChipRow(options: theirList.map { ($0.id, $0.display_name) }, selected: theirs ?? "") { theirs = $0 }
            let mineRow = myList.first { $0.id == mine }
            let theirsRow = theirList.first { $0.id == theirs }
            Button {
                if let mineRow, let theirsRow { linking = .propose(mineRow, theirsRow) }
            } label: {
                Text("Propose link").frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(mineRow == nil || theirsRow == nil)
        }
    }

    // A removal is not `deleting`: DossierMD also answers 404 to someone who may no longer remove it.
    private func act(_ id: String, _ block: @escaping @Sendable () async throws -> Void) {
        actions.run(id, "Couldn't save this change. Try again.", block) { refresh += 1 }
    }
}

/// Removing a link asks first, in the words of what it ends. Twin: Android ConnectionsScreen.kt.
private struct LinkRemoval {
    enum Kind { case remove, dismiss, cancel }
    let link: MemberLinkOut
    let kind: Kind

    var title: String {
        switch kind {
        case .remove: "Remove this link?"
        case .dismiss: "Dismiss this link request?"
        case .cancel: "Cancel this link?"
        }
    }
    var message: String {
        switch kind {
        case .remove: "“\(link.a_member_name) ↔ \(link.b_member_name ?? "?")” will no longer be linked across the two families."
        case .dismiss: "“\(link.a_member_name)” will no longer be waiting for your confirmation."
        case .cancel: "“\(link.a_member_name)” will no longer be waiting for the other family to confirm."
        }
    }
    var confirmLabel: String {
        switch kind {
        case .remove: "Remove link"
        case .dismiss: "Dismiss request"
        case .cancel: "Cancel link"
        }
    }
}

/** Compact read-only "linked person" summary row: tone icon + name + status. */
private struct LinkSummaryRow: View {
    /// SF Symbol name (the ImageVector platform substitution).
    let icon: String
    let tint: Color
    let title: String
    let status: String

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: icon)
                .font(.system(size: 15))
                .foregroundStyle(tint)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.subheadline)
                    .fontWeight(.medium)
                MutedText(status)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, 6)
    }
}

private struct ConnHeader: View {
    let c: ConnectionOut

    var body: some View {
        let capitalizedStatus = c.status.prefix(1).uppercased() + String(c.status.dropFirst())
        VStack(alignment: .leading, spacing: 2) {
            Text(c.other_family_name).fontWeight(.medium)
            MutedText(
                [c.relationship_label, capitalizedStatus]
                    .compactMap { $0 }
                    .joined(separator: " · ")
            )
        }
    }
}

// What keeping a disconnected family's people could not keep.
// TWIN: web lib/disconnect.ts ↔ Android ui/ConnectionsScreen.kt. Change together.
func keptNamesNote(_ family: String) -> String {
    "A name we can't read becomes \"Relative from \(family)\" until you change it."
}

/// Nil when every family link came along.
func linksNotKeptMessage(_ count: Int) -> String? {
    count > 0
        ? "\(count) family \(count == 1 ? "link" : "links") couldn't be kept. Check how the people in your tree are related."
        : nil
}

/// End [connection] as the person saw it, for the family whose screen they used, and answer how many
/// family links could not be kept. A request the other family sent is declined, never revoked. The
/// caller bounds it. TWIN: web DisconnectDialog ↔ Android `endConnection`.
func endConnection(
    _ api: ApiService, familyId: String, _ connection: ConnectionOut, mode: String, revokeShares: Bool
) async throws -> Int {
    if connection.status == "pending" && connection.direction == "incoming" {
        _ = try await api.rejectConnection(connection.id)
        return 0
    }
    return try await api.revokeConnection(connection.id, familyId: familyId, expectedStatus: connection.status,
                                          mode: mode, revokeShares: revokeShares).relationships_not_kept ?? 0
}

/**
 * Disconnect from another family — the ONE disconnect dialog (Connections and the Sharing overview).
 * Two independent choices: PRESERVE (copy their people into your tree as managed members so the
 * family history survives) or REMOVE (sever cleanly), and whether to also revoke the records you
 * shared with them. A request that was never accepted has nothing to keep or take back, so it gets a
 * plain confirm: decline one you received, cancel one you sent.
 * TWIN: web DisconnectDialog.tsx ↔ Android ui/ConnectionsScreen.kt. Change the copy together.
 */
struct DisconnectDialog: View {
    let connection: ConnectionOut
    let onDismiss: () -> Void
    let onConfirm: (_ mode: String, _ revokeShares: Bool) -> Void

    var busy: Bool = false
    var error: String? = nil

    @State private var mode = "preserve"
    @State private var revokeShares = false

    private var family: String { connection.other_family_name }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                if connection.status == "pending" { request } else { choices }
            }
            .padding(16)
            .disabled(busy)
        }
        .interactiveDismissDisabled(busy)
        .presentationDetents([.medium, .large])
    }

    @ViewBuilder private var request: some View {
        let declining = connection.direction == "incoming"
        title(declining ? "Decline this connection request?" : "Cancel this connection request?")
        MutedText(
            declining
                ? "\(family) will see that you declined. Declining doesn't change your tree or your records."
                : "You and \(family) haven't connected yet, so there's nothing to keep or remove. " +
                  "Cancelling the request doesn't change your tree or your records."
        )
        buttons(dismiss: "Keep request", confirm: declining ? "Decline" : "Cancel request", destructive: true) {
            onConfirm("remove", false)
        }
    }

    @ViewBuilder private var choices: some View {
        title("Disconnect from \(family)?")
        MutedText(
            "You'll stop sharing a live family tree with \(family). Choose what happens to " +
            "their people in your tree and to the records you've shared with them."
        )
        heading("Their people in your tree")
        DisconnectOption(
            selected: mode == "preserve",
            title: "Keep their people in my tree",
            body: "Copy \(family)'s relatives into your tree as managed people (names, " +
                "demographics, and how they're related), so your family history survives. " +
                keptNamesNote(family),
            onClick: { mode = "preserve" }
        )
        DisconnectOption(
            selected: mode == "remove",
            title: "Remove from my tree",
            body: "Disconnect cleanly. Their people disappear from your tree; nothing is copied.",
            onClick: { mode = "remove" }
        )
        heading("Records you shared with \(family)")
        ToggleRow(label: "Also revoke records you shared with \(family)", checked: revokeShares) { revokeShares = $0 }
        MutedText("Records \(family) shared with you aren't affected — they stay until \(family) revokes them.")
        if revokeShares {
            Text(
                "This is permanent: \(family) loses access to every record you shared with them, " +
                "and it can't be restored even if you reconnect. Leave this off to let them " +
                "keep what you already shared."
            )
            .font(.footnote)
            .foregroundStyle(Color.brandDestructive)
        }
        heading("Emergency access")
        MutedText(
            "If you've set up emergency access with \(family), it ends in both directions: grants " +
            "are switched off, pending requests are cancelled, and emergency report links " +
            "already released stop working."
        )
        // Reconnecting is a fresh start — surface it so "we reconnected but the tree is
        // empty" doesn't happen silently.
        MutedText(
            "Reconnecting later starts a new connection: you'll re-link people, and " +
            "records logged while disconnected aren't shared retroactively."
        )
        buttons(dismiss: "Cancel", confirm: mode == "preserve" ? "Keep & disconnect" : "Disconnect",
                destructive: mode == "remove" || revokeShares) {
            onConfirm(mode, revokeShares)
        }
    }

    private func title(_ text: String) -> some View {
        Text(text).font(.headline).accessibilityAddTraits(.isHeader)
    }

    private func heading(_ text: String) -> some View {
        Text(text).font(.subheadline).fontWeight(.semibold).padding(.top, 4).accessibilityAddTraits(.isHeader)
    }

    /// The error sits beside the button that caused it, so it is in view on the long form.
    @ViewBuilder private func buttons(
        dismiss: String, confirm: String, destructive: Bool, onConfirm: @escaping () -> Void
    ) -> some View {
        if let error { Text(error).foregroundStyle(Color.brandDestructive) }
        HStack {
            Spacer(minLength: 0)
            Button(dismiss, action: onDismiss)
                .buttonStyle(.plain)
                .foregroundStyle(Color.brandMutedFg)
            Button(confirm, action: onConfirm)
                .buttonStyle(.plain)
                .foregroundStyle(destructive ? Color.brandDestructive : Color.brandPrimary)
                .fontWeight(.semibold)
        }
        .padding(.top, 4)
    }
}

/** A selectable disconnect-mode card (preserve / remove). */
private struct DisconnectOption: View {
    let selected: Bool
    let title: String
    let body_: String
    let onClick: () -> Void

    init(selected: Bool, title: String, body: String, onClick: @escaping () -> Void) {
        self.selected = selected
        self.title = title
        self.body_ = body
        self.onClick = onClick
    }

    var body: some View {
        Button(action: onClick) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).fontWeight(.medium)
                MutedText(body_)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
            .overlay(
                RoundedRectangle(cornerRadius: 12)
                    .stroke(selected ? Color.brandPrimary : Color.brandBorder, lineWidth: 1)
            )
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }
}
