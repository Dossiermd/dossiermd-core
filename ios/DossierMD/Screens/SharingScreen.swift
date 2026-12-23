import SwiftUI

// Port of android ui/SharingScreen.kt — SharingScreen + SharingAccessCard + SharingPolicyCard.
// Kotlin names verbatim (ios/PORTING.md). Revoke confirms are `.alert`s.

/// Dedicated Sharing & access tab (promoted out of Settings), in order: the primary "Share with a
/// doctor" entry → external grants and schedules → "Logins and invitations" (the canonical
/// FamilyAccessInventory, shared with Users) → privacy/auto-share preferences.
/// TWIN: android ui/SharingScreen.kt ↔ web pages/SharingPage.tsx.
struct SharingScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let vm: MainViewModel
    var onOpenPerson: (String) -> Void = { _ in }
    var onOpenHelp: () -> Void = {}
    var onOpenSecurity: () -> Void = {}
    // The doctor flow opens only from its button and mints nothing by itself.
    @State private var doctorOpen = false

    var body: some View {
        let fid = session.activeFamilyId
        ScreenColumn("Sharing & access") {
            AccessKindNote(key: "reports")
            // A viewer cannot prepare a report, so the entry is for editors.
            if canEdit(session) {
                Button {
                    doctorOpen = true
                } label: {
                    Text(DoctorSharingCopy.ENTRY).frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("doctor.entry")
            }
            AccessKindNote(key: "schedules")
            AccessKindNote(key: "connections")
            SharingAccessCard(repo: repo, session: session)
            FamilyAccessInventory(repo: repo, session: session, onOpenPerson: onOpenPerson,
                                  onOpenHelp: onOpenHelp, onOpenSecurity: onOpenSecurity)
            SharingPolicyCard(repo: repo, familyId: fid, manageable: canManage(session), session: session, vm: vm)
        }
        .sheet(isPresented: $doctorOpen) {
            DoctorSharingFlow(repo: repo, session: session, preset: nil, onDismiss: { doctorOpen = false })
        }
        .onChange(of: "\(session.me.id)|\(fid)|\(session.role)") { _, _ in doctorOpen = false }
    }
}

/// Reuse the existing rows locally; the API never sends a new share-item kind.
/// Twin: android ui/SharingScreen.kt sharingAccessItems.
func sharingAccessItems(_ overview: SharesOverview) -> [ShareOverviewItem] {
    (overview.items + overview.report_schedules.map { schedule in
        ShareOverviewItem(
            kind: "report_schedule",
            id: schedule.id,
            title: schedule.title,
            // A paused row (e.g. for section review) says why; an older server omits
            // `active` and lists active rows only. Twin: web SharingAccessCard.
            subtitle: "Scheduled report · \(schedule.cadence.capitalized) · To \(schedule.recipient_email) · Set up by \(schedule.created_by_name ?? "Deleted account")"
                // A policy pause stores the raw `policy_denied`; show the policy-denied copy instead.
                // What the row SAYS — an older server's row without `active` reads
                // "Status unknown", never active. Twin: web SharingAccessCard scheduleState.
                + scheduleStateSuffix(scheduleStateOf(schedule.active))
                + (schedule.active == false && !(schedule.last_status ?? "").isEmpty
                    ? " · \(policyDeniedMessage(schedule.last_status) ?? (schedule.last_status ?? ""))" : ""),
            created_at: schedule.created_at,
            password_protected: schedule.password_protected,
            schedule_state: scheduleStateOf(schedule.active)
        )
    }).sorted { $0.created_at > $1.created_at }
}

/// active | paused | unknown from a schedule's optional `active`. Twin: web SharingAccessCard,
/// android ui/SharingScreen.kt scheduleStateOf.
func scheduleStateOf(_ active: Bool?) -> String {
    switch active {
    case .some(true): return "active"
    case .some(false): return "paused"
    case .none: return "unknown"
    }
}

private func scheduleStateSuffix(_ state: String) -> String {
    switch state {
    case "paused": return " · Paused"
    case "unknown": return " · Status unknown"
    default: return ""
    }
}

/// A paused schedule has nothing left to pause (resuming needs a fresh review), so it offers no
/// Pause. Every other row keeps its existing action. Twin: android offersAccessAction, web.
func offersAccessAction(_ item: ShareOverviewItem) -> Bool {
    !(item.kind == "report_schedule" && item.schedule_state == "paused")
}

/// Whether this caller is offered Revoke (or Pause) on an ACTIVE row, mirroring the server: a
/// document/report link follows its per-caller `can_revoke` (its creator, or an owner/admin —
/// nil from an older server, which let any member revoke), a schedule any editor, and a
/// connection or record share an owner/admin. Twin: web SharingAccessCard `canRevoke`, Android
/// ui/SharingScreen.kt canRevokeAccess.
func canRevokeAccess(_ item: ShareOverviewItem, canEdit: Bool, canManage: Bool) -> Bool {
    guard offersAccessAction(item) else { return false }
    switch item.kind {
    case "document_link", "report_link": return canEdit && item.can_revoke != false
    case "report_schedule": return canEdit
    default: return canManage
    }
}

/// One place to see and revoke everything shared outside this family — public
/// document/report links, scheduled reports, connected units, and shared records. Mirrors the web
/// SharingAccessCard (web/src/components/SharingAccessCard.tsx).
struct SharingAccessCard: View {
    let repo: DossierMDRepository
    let session: Session
    @State private var boundary = 0

    var body: some View {
        let generation = repo.tokens.refreshOwner()?.generation
        SharingAccessContent(repo: repo, session: session, tokenGeneration: generation)
            .id("\(ObjectIdentifier(repo))|\(generation ?? -1)|\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(boundary)")
            .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
                boundary += 1
            }
    }
}

private struct SharingAccessContent: View {
    @ObservedObject private var sharingRefresh = SharingRefresh.shared
    @ObservedObject private var offlineState = OfflineState.shared
    let repo: DossierMDRepository
    let session: Session

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var overview: LoadState<SharesOverview> = .loading
    @State private var pending: ShareOverviewItem?
    let tokenGeneration: Int?
    @State private var disconnectFor: ConnectionOut?
    @State private var cancelRequestFor: ConnectionOut?
    @State private var disconnectBusy = false
    @State private var disconnectError: String?
    @State private var notKept: String?
    // A refused link revoke's own sentence (Android SharingScreen actionError).
    @State private var revokeError: String?
    @State private var visible = false
    @State private var operation: Task<Void, Never>?
    @State private var authorizationRejected = false
    private var currentOwner: Bool {
        visible && !authorizationRejected && canManage(session) &&
            repo.tokens.refreshOwner()?.generation == tokenGeneration
    }


    var body: some View {
        let familyId = session.activeFamilyId
        // Clear controls and connection/record-share revokes require family management; a
        // link's creator may revoke it (`can_revoke`) and editors may pause schedules —
        // see canRevokeAccess.
        let manageable = canManage(session)

        SectionCard("Sharing & access") {
            if manageable && offlineState.offline { MutedText("Connect to revoke access or change sharing settings.") }
            MutedText(
                "Everything you share outside this family — public links, connected families, " +
                "scheduled reports, and shared records. Pause future sends or revoke access here."
            )
            if let disconnectError { Text(disconnectError).foregroundStyle(Color.brandDestructive) }
            if let notKept { Text(notKept) }
            if let revokeError { Text(revokeError).foregroundStyle(Color.brandDestructive) }
            ActionWriteErrors(writes: actions)
            let all = authorizationRejected ? [] : overview.value.map(sharingAccessItems) ?? []
            let active = all.filter { $0.status == "active" }
            let past = all.filter { $0.status != "active" }
            switch overview {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                // A failed read names its group and retries; it never says nothing is shared.
                PollReadError(message: "Couldn't load your shares.", checking: false, retryLabel: "Try again",
                              onRetry: authorizationRejected ? nil : { refresh += 1 })
            case .loaded:
                if active.isEmpty && past.isEmpty {
                    MutedText("You're not sharing anything externally right now.")
                } else {
                    if active.isEmpty { MutedText("Nothing actively shared.") }
                    ForEach(active) { item in
                        VStack(spacing: 0) {
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(item.title).font(.body)
                                    MutedText(activeSubtitle(item))
                                    ShareScopeDetails(item: item)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                if canRevokeAccess(item, canEdit: canEdit(session), canManage: manageable) {
                                    Button(item.kind == "report_schedule" ? "Pause" : "Revoke") {
                                        if item.kind == "connection" { connectionAction(item.id) }
                                        else { pending = item }
                                    }
                                        .buttonStyle(.bordered)
                                        .accessibilityLabel(item.kind == "report_schedule" ? "Pause \(item.title)" : "Revoke")
                                        .disabled(offlineState.offline || disconnectBusy || authorizationRejected)
                                }
                            }
                            .padding(.vertical, 8)
                            Divider().overlay(Color.brandBorder)
                        }
                    }
                    if !past.isEmpty {
                        HStack {
                            Text("Past shares (\(past.count))")
                                .font(.subheadline)
                                .fontWeight(.semibold)
                            Spacer(minLength: 0)
                            if manageable {
                                Button("Clear all") {
                                    actions.run("clear", "Couldn't clear history.", deleting: true) {
                                        try await repo.api.clearShareHistory(familyId)
                                    } onDone: { refresh += 1 }
                                }
                                .buttonStyle(.plain)
                                .foregroundStyle(Color.brandPrimary)
                                .disabled(offlineState.offline)
                            }
                        }
                        .padding(.top, 8)
                        ForEach(past) { item in
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("\(item.title) · \(item.status == "revoked" ? "revoked" : "expired")")
                                        .font(.subheadline)
                                    MutedText(shareSubtitle(item) ?? item.kind)
                                    ShareScopeDetails(item: item)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                if manageable {
                                    Button("Clear") {
                                        actions.run("clear|\(item.id)", "Couldn't clear history.", deleting: true) {
                                            try await repo.api.clearShareHistoryItem(familyId, item.id)
                                        } onDone: { refresh += 1 }
                                    }
                                    .buttonStyle(.plain)
                                    .foregroundStyle(Color.brandPrimary)
                                    .disabled(offlineState.offline)
                                }
                            }
                            .padding(.vertical, 6)
                        }
                    }
                }
            }
        }
        .loadTask(id: "\(familyId)|\(refresh)|\(sharingRefresh.version)", into: $overview) {
            try await repo.api.sharesOverview(familyId)
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            operation?.cancel(); operation = nil
            // NavigationStack retains this view. Retire activity even when publication is
            // forbidden; a cancelled task must not clear a newer operation after Back.
            disconnectBusy = false
            disconnectFor = nil; cancelRequestFor = nil; disconnectError = nil
        }
        .sheet(item: $disconnectFor) { connection in
            DisconnectDialog(connection: connection,
                onDismiss: { if !disconnectBusy { disconnectFor = nil } },
                onConfirm: { mode, revokeShares in disconnect(connection, mode: mode, revokeShares: revokeShares) },
                busy: disconnectBusy, error: disconnectError)
        }
        .alert("Cancel this connection request?", isPresented: Binding(
            get: { cancelRequestFor != nil },
            set: { if !$0 && !disconnectBusy { cancelRequestFor = nil } }
        ), presenting: cancelRequestFor) { connection in
            Button("Cancel request", role: .destructive) { connectionAction(connection.id, cancelPending: true) }
                .disabled(disconnectBusy || offlineState.offline)
            Button("Keep request", role: .cancel) { cancelRequestFor = nil }.disabled(disconnectBusy)
        } message: { connection in
            Text("The request to \(connection.other_family_name) will be cancelled.")
        }
        .alert(
            pending?.kind == "report_schedule" ? "Pause scheduled reports?" : "Revoke access?",
            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
            presenting: pending
        ) { item in
            Button(item.kind == "report_schedule" ? "Pause" : "Revoke", role: .destructive) {
                guard !offlineState.offline else { return }
                revokeError = nil
                Task {
                    do {
                        switch item.kind {
                        // A refused link revoke refuses that one action and says why.
                        case "document_link":
                            try await revokeLinkRequest { try await repo.api.revokeShareLink(familyId, item.id) }
                        case "report_link":
                            try await revokeLinkRequest { try await repo.api.deleteReportLink(familyId, item.id) }
                        case "report_schedule":
                            _ = try await repo.api.updateReportSchedule(familyId, item.id, ReportScheduleUpdate(active: false))
                        case "record_share":
                            try await repo.api.revokeRecordShare(familyId, item.id)
                        default:
                            break
                        }
                    } catch let refused as LinkRevokeRefused {
                        revokeError = refused.message
                    } catch {
                        revokeError = formWriteFailureMessage(error, item.kind == "report_schedule"
                            ? "Could not pause these reports. Try again." : "Could not revoke this access. Try again.")
                    }
                    pending = nil
                    refresh += 1
                }
            }
            .disabled(offlineState.offline)
            Button("Cancel", role: .cancel) { pending = nil }
        } message: { item in
            if offlineState.offline { Text("Connect to revoke access.") }
            Text(
                item.kind == "report_schedule"
                    ? "Future report emails will stop. Previously sent links remain active until they expire or are revoked."
                    : "Anyone holding this link or share will immediately lose access. " +
                      "This can't be undone."
            )
        }
    }

    // Twins: Android SharingProtectedContent ↔ web SharingAccessCard / DisconnectDialog.
    // Only a fresh pending row can be cancelled;
    // an acceptance racing confirmation opens the canonical choice sheet without writing.
    private func connectionAction(_ id: String, cancelPending: Bool = false) {
        guard currentOwner, !disconnectBusy, !offlineState.offline else { return }
        disconnectBusy = true; disconnectError = nil
        // The chosen alert is over: left set, it would hold back the choice sheet below.
        if cancelPending { cancelRequestFor = nil }
        operation = Task { @MainActor in
            defer { if !Task.isCancelled { disconnectBusy = false; operation = nil } }
            var writeStarted = false
            do {
                let connections = try await boundedFormWrite { try await repo.api.connections(session.activeFamilyId) }
                guard currentOwner, !Task.isCancelled else { return }
                // The prompt has closed, so say that nothing was sent.
                guard !offlineState.offline else { disconnectError = OFFLINE_WRITE_MESSAGE; return }
                guard let connection = connections.first(where: { $0.id == id }),
                      ["accepted", "pending"].contains(connection.status) else {
                    cancelRequestFor = nil; refresh += 1
                    disconnectError = "This connection is no longer active."
                    return
                }
                if connection.status == "accepted" {
                    cancelRequestFor = nil; disconnectFor = connection
                } else if cancelPending {
                    writeStarted = true
                    _ = try await boundedFormWrite { try await repo.api.revokeConnection(connection.id) }
                    guard currentOwner, !Task.isCancelled else { return }
                    cancelRequestFor = nil; refresh += 1
                } else { cancelRequestFor = connection }
            } catch { connectionFailure(error, fallback: "Couldn't load this connection. Try again.", writeStarted: writeStarted) }
        }
    }

    private func disconnect(_ connection: ConnectionOut, mode: String, revokeShares: Bool) {
        guard currentOwner, !disconnectBusy, !offlineState.offline else { return }
        disconnectBusy = true; disconnectError = nil; notKept = nil
        operation = Task { @MainActor in
            defer { if !Task.isCancelled { disconnectBusy = false; operation = nil } }
            do {
                let ended = try await boundedFormWrite {
                    try await repo.api.revokeConnection(connection.id, mode: mode, revokeShares: revokeShares)
                }
                guard currentOwner, !Task.isCancelled else { return }
                notKept = linksNotKeptMessage(ended.relationships_not_kept ?? 0)
                if let notKept { UIAccessibility.post(notification: .announcement, argument: notKept) }
                disconnectFor = nil; refresh += 1
            } catch { connectionFailure(error, fallback: "Couldn't disconnect. Try again.") }
        }
    }

    private func connectionFailure(_ error: Error, fallback: String, writeStarted: Bool = true) {
        guard currentOwner, !Task.isCancelled else { return }
        if OfflinePolicy.isSessionRejected(error) {
            disconnectFor = nil; cancelRequestFor = nil; pending = nil
            disconnectBusy = false; authorizationRejected = true
            overview = .failed(formWriteFailureMessage(error, "Couldn't load your shares."))
        } else if writeStarted && formWriteOutcomeUnknown(error) {
            // Twins: Android SharingProtectedContent ↔ web DisconnectDialog.onError.
            // A lost answer can hide a committed revoke. Retire the old confirmation and
            // read current access before offering another explicit action; never replay it.
            // Cleanup remains owned while offline; loadTask re-reads access on recovery.
            disconnectFor = nil; cancelRequestFor = nil; refresh += 1
            disconnectError = UNCONFIRMED_WRITE_MESSAGE
            return
        }
        disconnectError = writeStarted ? formWriteFailureMessage(error, fallback) : fallback
    }

    private func activeSubtitle(_ item: ShareOverviewItem) -> String {
        var s = shareSubtitle(item) ?? item.kind
        if let expires = item.expires_at { s += " · expires \(fmtDate(expires))" }
        if let count = item.access_count, count > 0 { s += " · viewed \(count)×" }
        if let last = item.last_accessed_at { s += " · last \(fmtDate(last))" }
        return s
    }
}

// TWIN: web components/AutoSharingCard.tsx ↔ Android ui/SharingScreen.kt.
private let SHARE_UP_TO_OPTIONS = [
    ("1", "1st-degree relatives"),
    ("2", "Up to 2nd-degree"),
    ("3", "Up to 3rd-degree"),
]

/// Whether new entries start private. Read fresh with the card, since another admin may have changed
/// it. A later read that fails keeps the control, so a save under way is not dropped, but locks it.
struct PrivateByDefaultSetting: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @ObservedObject private var offlineState = OfflineState.shared
    @StateObject private var planRead = PlanRead()
    @State private var saving = false
    @State private var retry = 0

    var body: some View {
        let owner = planReadOwner(vm.repo, session)
        Group { content(scopedRead(planRead.usage, readScope: planRead.owner, owner: owner), owner: owner) }
            .task(id: "\(owner)|\(retry)|\(offlineState.recoveryVersion)") { await planRead.refresh(vm.repo, session) }
    }

    @ViewBuilder private func content(_ read: LoadState<UsageOut>, owner: String) -> some View {
        if let usage = read.value {
            SettingsToggle(vm: vm, label: "Private by default", confirmed: usage.default_private, family: true,
                           enabled: canManage(session) && !saving && !planRead.usageRefreshFailed && !offlineState.offline) { value in
                // Also stops the receipt's "Try again" from writing over a value that could not be read.
                if planRead.usageRefreshFailed { throw LocalWriteRefusal(message: emergencySectionError("“Private by default”")) }
                saving = true
                defer { saving = false }
                let receipt = try await vm.saveFamilySetting(session.activeFamilyId, patch: UnitUpdate(default_private: value), expected: value) { $0.default_private }
                if case .LoggedIn(let current) = vm.auth, let confirmed = current.usage {
                    planRead.publishConfirmedUsage(confirmed, owner: planReadOwner(vm.repo, current))
                }
                return receipt
            }
            MutedText("New records & documents start as “Keep private” — never processed by tools or auto-shared.")
        } else if case .loading = read {
            ProgressView().controlSize(.small)
        }
        if read.error != nil || planRead.usageRefreshFailed {
            ReadFactSectionError(message: emergencySectionError("“Private by default”"), retryLabel: "Try again") { retry += 1 }
        }
    }
}

/// Automatic family-sharing policy — mirrors the web Settings "Automatic family
/// sharing" card. Toggles are persisted immediately via the sharing-policy endpoint.
struct SharingPolicyCard: View {
    @ObservedObject private var offlineState = OfflineState.shared
    let repo: DossierMDRepository
    let familyId: String
    let manageable: Bool
    let session: Session
    let vm: MainViewModel

    @State private var refresh = 0
    @State private var busy = false
    @State private var policy: LoadState<SharingPolicyOut> = .loading
    @State private var failure: String?
    // A widening change asks for the sharing proof first.
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")

    var body: some View {
        SectionCard("Automatic family sharing") {
            if let failure { WriteErrorText(message: failure) }
            if manageable && offlineState.offline { MutedText("Connect to change sharing settings.") }
            MutedText(
                "When you log a hereditary condition, optionally share it (and send a gentle " +
                "heads-up) to close relatives in connected families."
            )
            // Outside the switch: a policy save re-reads the policy, which must not end this one's save.
            PrivateByDefaultSetting(vm: vm, session: session)
            switch policy {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                MutedText("Couldn't load your sharing settings.")
            case .loaded(let p):
                ToggleRow(
                    label: "Auto-share hereditary records",
                    checked: p.enabled,
                    enabled: manageable && !busy && !offlineState.offline
                ) {
                    save(SharingPolicyUpdate(enabled: $0))
                }
                ToggleRow(
                    label: "Only hereditary conditions",
                    checked: p.only_hereditary,
                    enabled: manageable && !busy && !offlineState.offline
                ) {
                    save(SharingPolicyUpdate(only_hereditary: $0))
                }
                Text("Share up to").font(.subheadline)
                MutedText("How distant a relative can be.")
                ChipRow(options: SHARE_UP_TO_OPTIONS, selected: String(p.max_degree)) { save(SharingPolicyUpdate(max_degree: Int($0))) }
                    .disabled(!manageable || busy || offlineState.offline)
                ToggleRow(
                    label: "Receive family-history alerts",
                    checked: p.receive_history_alerts,
                    enabled: manageable && !busy && !offlineState.offline
                ) {
                    save(SharingPolicyUpdate(receive_history_alerts: $0))
                }
            }
        }
        .loadTask(id: "\(familyId)|\(refresh)", into: $policy) {
            try await repo.api.sharingPolicy(familyId)
        }
        .sharingAuthHost(sharing, repo: repo, familyId: familyId)
    }

    private func save(_ updated: SharingPolicyUpdate) {
        guard !busy, !offlineState.offline else { return }
        busy = true
        failure = nil
        Task {
            defer { busy = false }
            do {
                _ = try await sharing.runSharing(repo) { [repo, familyId] stepUp in
                    try await repo.api.updateSharingPolicy(familyId, updated, stepUpToken: stepUp)
                }
            } catch is CancellationError {
            } catch {
                failure = (error as? LocalWriteRefusal)?.message ?? formWriteFailureMessage(error, "Couldn't save sharing settings.")
            }
            refresh += 1
        }
    }
}

/// Expand the compact report scope without changing access or concealing unfamiliar sections.
private struct ShareScopeDetails: View {
    let item: ShareOverviewItem
    var body: some View {
        // A legacy link whose sections were never reviewed says so (revoke/recreate
        // through the existing controls).
        if item.kind == "report_link" && item.review_required {
            Text(ReportReviewCopy.LEGACY_LINK_REVIEW).font(.footnote).foregroundStyle(Color.brandDestructive)
        }
        if item.kind == "report_link", let raw = item.subtitle {
            DisclosureGroup("Sections included") {
                ForEach(Array(shareScopeLabels(raw).enumerated()), id: \.offset) { _, label in
                    Text(label).frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }
}
