import SwiftUI

/// The per-person hub list: the person's hubs — template hubs the server matched to
/// their conditions (virtual until customised) and hubs they built — plus New hub and the hidden
/// ones. Matching happens server-side now; nothing here reads a diagnosis.
/// TWIN: android ui/HubsScreen.kt, web pages/HubsPage.tsx.
struct HubsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var onOpenHub: (String) -> Void = { _ in }
    /// MainViewModel.markOnboarding — records the `hubs` onboarding step and reloads /me.
    var onMarkOnboarding: (String, String) -> Void = { _, _ in }

    // Scoped to the header-selected person (the person page's "All hubs" sets it before navigating,
    // since the list route is the bare `hubs` — A15).
    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var refresh = HubsRefresh.shared
    @ObservedObject private var connection = OfflineState.shared
    @State private var busy = false
    @State private var retry = 0
    @State private var showHidden = false
    @State private var newOpen = false
    @State private var error: String? = nil
    @State private var hubs: LoadState<[HubSummaryOut]> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading

    private var fid: String { session.activeFamilyId }
    private var memberId: String? { activePerson.memberId ?? session.selfMemberId }

    var body: some View {
        let editable = canEdit(session)
        let builder = hubCanBuild(editable, session.flag("hub_builder"), "resolved") // fails closed
        let offline = connection.offline
        let name = members.value?.first { $0.id == memberId }?.display_name ?? "this person"
        let noHubsYet = hubEmptyListMessage(name, editable, builder)
        ScreenColumn("Condition hubs") {
            MutedText(builder ? HubCopy.INDEX_BUILD : HubCopy.INDEX_READ)
            if builder && memberId != nil {
                Button { newOpen = true } label: { Text(HubCopy.NEW_HUB).frame(maxWidth: .infinity) }
                    .buttonStyle(.brandProminent)
                    .disabled(offline)
                if offline { MutedText(HubCopy.OFFLINE) }
            }
            if let error { Text(error).font(.footnote).foregroundStyle(Color.brandDestructive) }
            ListState(
                state: hubs,
                empty: "",
                onRetry: { retry += 1 },
                emptyContent: {
                    // The first-run hubs index uses PageSetup with the `hubs` key — only where a
                    // hub can actually be created (else the plain explanation).
                    if builder && memberId != nil && !offline {
                        PageSetup(
                            session: session,
                            pageKey: HUBS_ONBOARDING_KEY,
                            title: HubCopy.FIRST_HUB_TITLE,
                            description: HubCopy.FIRST_HUB_BODY,
                            primaryLabel: HubCopy.NEW_HUB,
                            onPrimary: { newOpen = true },
                            onSkip: { onMarkOnboarding(HUBS_ONBOARDING_KEY, "skipped") },
                            icon: "square.grid.2x2",
                            emptyDescription: noHubsYet
                        )
                    } else {
                        MutedText(noHubsYet)
                    }
                }
            ) { list in
                let visible = list.filter { !$0.hidden }.sorted { $0.position < $1.position }
                let hidden = list.filter(\.hidden)
                if visible.isEmpty {
                    MutedText(HubCopy.ALL_HIDDEN.replacingOccurrences(of: "{person}", with: name))
                } else {
                    SectionCard { ForEach(visible, id: \.id) { h in HubRow(hub: h, repo: repo, session: session) { onOpenHub(h.id) } } }
                }
                if !hidden.isEmpty {
                    Button(HubCopy.SHOW_HIDDEN) { showHidden.toggle() }
                    if showHidden {
                        SectionCard {
                            ForEach(hidden, id: \.id) { h in
                                if editable {
                                    RowItem(title: h.title, subtitle: "Hidden", trailing: {
                                        Button(HubCopy.SHOW_THIS_HUB) { unhide(h) }.disabled(offline || busy)
                                    })
                                } else {
                                    RowItem(title: h.title, subtitle: "Hidden")
                                }
                            }
                        }
                    }
                }
            }
        }
        .loadTask(id: "\(session.me.id)|\(fid)|\(memberId ?? "")|\(refresh.layout)|\(retry)|\(offline)", into: $hubs) {
            guard let mid = memberId else { return [] }
            return try await repo.api.memberHubs(fid, mid)
        }
        .loadTask(id: "\(fid)|hub-members", into: $members) { try await repo.api.members(fid) }
        .onChange(of: memberId) { _, _ in showHidden = false; newOpen = false; error = nil }
        .background {
            if builder, let mid = memberId {
                NewHubDialog(repo: repo, familyId: fid, memberId: mid, isPresented: $newOpen, onDismiss: { newOpen = false }) { hub in
                    newOpen = false
                    if session.onboarding[HUBS_ONBOARDING_KEY] == nil { onMarkOnboarding(HUBS_ONBOARDING_KEY, "done") }
                    HubsRefresh.shared.bump(.LAYOUT)
                    onOpenHub(hub.id)
                }
            }
        }
    }

    private func unhide(_ h: HubSummaryOut) {
        guard !busy, !connection.offline else { return }
        busy = true
        error = nil
        Task {
            error = await runFormWrite(key: h.id, failure: "Couldn't show this hub.") { _ in
                _ = try await repo.api.unhideHub(fid, h.id)
            }
            if error == nil { HubsRefresh.shared.bump(.LAYOUT) }
            busy = false
        }
    }
}

/// One hub in a list — the canonical row for the Hubs screen and the person page.
struct HubRow: View {
    let hub: HubSummaryOut
    var repo: DossierMDRepository? = nil
    var session: Session? = nil
    let onOpen: () -> Void

    var body: some View {
        RowItem(title: hub.title, subtitle: hubSubtitle(hub), onClick: onOpen, trailing: {
            if let repo, let session { FavoriteHubButton(repo: repo, session: session, recordId: hub.id, legacyRecordId: hub.record_id, memberId: hub.member_id) }
        })
    }
}

/// New hub: a name, blank or from a (server) template, optionally linked to one of the person's
/// ongoing conditions.
struct NewHubDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    @Environment(\.currentFeatureSession) private var currentSession
    var isPresented: Binding<Bool>? = nil
    @State private var leaving = false
    private var writeOwner: WriteOwner { formWriteOwner(repo, familyId, memberId, "hubs") }
    let onDismiss: () -> Void
    let onCreated: (HubOut) -> Void

    @ObservedObject private var connection = OfflineState.shared
    @State private var templateRetry = 0
    @State private var templates: LoadState<[HubTemplateOut]> = .loading
    @State private var records: LoadState<[RecordOut]> = .loading
    @State private var title = ""
    @State private var templateKey: String? = nil
    @State private var recordId: String? = nil
    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    private var busy: Bool { submit.saving }
    // TWIN: Android NewHubDialog / web NewHubDialog keep hidden owners without eager reads.
    private var loadOptions: Bool { (isPresented?.wrappedValue ?? true) || submit.snapshot != nil }

    /// A restored attempt (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(HubCreate.self) else { return false }
        title = sent.title ?? ""; templateKey = sent.template_key; recordId = sent.record_id
        return true
    }
    var body: some View {
        let conditions = (records.value ?? []).filter { $0.record_type == "condition" && $0.ended_on == nil }
        let request = newHubCreate(title, templateKey, recordId)
        // A template's default hub title (`HubTemplateOut.title`) is used when Name is blank.
        let templateTitle = templates.value?.first { $0.key == templateKey }?.title
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        Field("Name", text: Binding(get: { title }, set: { title = String($0.prefix(120)) }), placeholder: "e.g. My energy")
                        SectionLabel(HubCopy.START_FROM_TEMPLATE)
                        if templates.isLoading { MutedText(HubCopy.LOADING_TEMPLATES) }
                        else {
                            ListState(state: templates, empty: HubCopy.NO_TEMPLATES, failed: HubCopy.TEMPLATES_READ_ERROR,
                                      onRetry: { templateRetry += 1 }) { list in
                                ChipRow(options: [("", "Blank")] + list.map { ($0.key, $0.label) }, selected: templateKey ?? "", wrap: true) { k in
                                    templateKey = k.isEmpty ? nil : k
                                }
                            }
                        }
                        if !conditions.isEmpty {
                            SectionLabel("Link to a condition (optional)")
                            ChipRow(options: [("", "None")] + conditions.map { ($0.id, $0.title) }, selected: recordId ?? "", wrap: true) { r in
                                recordId = r.isEmpty ? nil : r
                            }
                        }
                        MutedText(
                            templateKey == nil
                                ? HubCopy.BLANK_HUB_BODY
                                : (title.trimmingCharacters(in: .whitespaces).isEmpty && templateTitle != nil
                                    ? HubCopy.TEMPLATE_DEFAULT_NAME.replacingOccurrences(of: "{title}", with: templateTitle!) + " " + HubCopy.TEMPLATE_BODY
                                    : HubCopy.TEMPLATE_BODY)
                        )
                    }
                    .padding(16)
                }
                .disabled(submit.editsLocked)
            }
            .background(Color.brandBackground)
            .navigationTitle(HubCopy.NEW_HUB)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button(HubCopy.CANCEL) { if submit.snapshot != nil { leaving = true } else { onDismiss() } }.disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Create") { if let request { create(request) } }
                        .fontWeight(.semibold)
                        .disabled(request == nil || submit.editsLocked || connection.offline || currentSession()?.featureFlagsError == true)
                }
            }
        }

        .safeAreaInset(edge: .bottom) { recovery }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        // A person switch hides the attempt (CreateSubmitStore); the shown person's own attempt
        // reseeds the form, else it starts afresh.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            title = ""; templateKey = nil; recordId = nil
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onChange(of: currentSession()?.featureReadKey(["hub_builder"])) { _, _ in
            submit.clear(); title = ""; templateKey = nil; recordId = nil; isPresented?.wrappedValue = false
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            title = ""; templateKey = nil; recordId = nil; isPresented?.wrappedValue = false
        }
        .presentationDetents([.large])

        .loadTask(id: "\(familyId)|hub-templates|\(templateRetry)|\(loadOptions)", into: $templates) {
            guard loadOptions else { return [] }
            return try await repo.api.hubTemplates(familyId)
        }
        .loadTask(id: "\(familyId)|\(memberId)|hub-conditions|\(loadOptions)", familyId: familyId, into: $records) {
            guard loadOptions else { return [] }
            return try await readHubShortcutRecords(repo, familyId, currentSession: currentSession).filter { $0.member_id == memberId }
        }
    }

    private func create(_ body: HubCreate) {
        guard !submit.editsLocked, currentSession()?.featureFlagsError != true else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this hub.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !connection.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let admission = currentSession()
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                if let admission {
                    try admission.assertCurrentRead(["hub_builder"], currentSession: currentSession)
                    guard admission.canEdit else { throw CancellationError() }
                }
                let hub = try await repo.api.createHub(snapshot.owner.familyId, snapshot.owner.subjectId, bodyJson: snapshot.bodyJson, idempotencyKey: snapshot.key)
                if let admission { try admission.assertCurrentRead(["hub_builder"], currentSession: currentSession) }
                // Only the live send opens the hub: a send hidden by a person switch stays UNKNOWN.
                await MainActor.run { if submit.saving && submit.attempt == attempt && submit.snapshot == snapshot && formWriteCurrent(snapshot, repo: repo) { onCreated(hub) } }
                return .SYNCED
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
        }
    }
    private var recovery: some View {
        FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: OfflineState.shared.offline),
                    onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                    failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
    }

}

/// The Hubs section on a person's page: their visible hubs, "All hubs", and New hub. `hubs` is the
/// caller's single fetch (it also drives the record rows' "Open … →" links).
struct PersonHubsSection: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let hubs: LoadState<[HubSummaryOut]>
    let editable: Bool
    let builderEnabled: Bool
    var session: Session? = nil
    let onOpenHub: (String) -> Void
    let onOpenAll: () -> Void
    let onRetry: () -> Void
    var memberName: String = "this person"

    @ObservedObject private var connection = OfflineState.shared
    @State private var newOpen = false

    var body: some View {
        SectionCard("Hubs", action: { Button("All hubs", action: onOpenAll).font(.subheadline) }) {
            ListState(state: hubs, empty: "", onRetry: onRetry, emptyContent: { MutedText(hubEmptyListMessage(memberName, editable, builderEnabled)) }) { list in
                let visible = list.filter { !$0.hidden }.sorted { $0.position < $1.position }
                if visible.isEmpty { MutedText(HubCopy.ALL_HIDDEN.replacingOccurrences(of: "{person}", with: memberName)) }
                ForEach(Array(visible.prefix(5)), id: \.id) { h in HubRow(hub: h, repo: repo, session: session) { onOpenHub(h.id) } }
            }
            if editable && builderEnabled {
                Button { newOpen = true } label: { Text(HubCopy.NEW_HUB).frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .disabled(connection.offline)
            }
        }
        .background {
            if editable && builderEnabled {
                NewHubDialog(repo: repo, familyId: familyId, memberId: memberId, isPresented: $newOpen, onDismiss: { newOpen = false }) { h in
                    newOpen = false
                    HubsRefresh.shared.bump(.LAYOUT)
                    onOpenHub(h.id)
                }
            }
        }
    }
}

/// Existing `condition/<recordId>` deep links (record rows on older builds, check-in reminders)
/// name a condition RECORD; its hub is matched server-side now, so resolve and hand over.
struct ConditionHubRedirect: View {
    let repo: DossierMDRepository
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    let recordId: String
    let onResolved: (String) -> Void

    @State private var records: LoadState<[RecordOut]> = .loading
    @State private var hubs: LoadState<[HubSummaryOut]?> = .loading
    @State private var retry = 0

    var body: some View {
        let fid = session.activeFamilyId
        let record = records.value?.first { $0.id == recordId }
        let target = (hubs.value ?? nil).flatMap { hubForRecord($0, recordId) }
        ScreenColumn("Condition hub") {
            if records.isLoading {
                CenteredLoader()
            } else if records.error != nil || hubs.error != nil {
                PollReadError(message: "Couldn't load this hub. Nothing has been lost — try reading it again.",
                              checking: false, retryLabel: "Try again", onRetry: { retry += 1 })
            } else if record == nil {
                MutedText("That record wasn't found.")
            } else if hubs.isLoading {
                CenteredLoader()
            } else if target == nil {
                MutedText("No hub is available for this condition yet.")
            } else {
                CenteredLoader()
            }
        }
        .loadTask(id: "\(fid)|\(recordId)|\(retry)|redirect-records", session: session, flags: [], into: $records) {
            let rows = try await readHubShortcutRecords(repo, fid, currentSession: currentSession)
            // The read above falls back to a saved copy. One that may lack this record is a failed
            // read, never "wasn't found".
            if rows.contains(where: { $0.id == recordId }) { return rows }
            let read = try await readRecordsOrSaved(repo.api, fid)
            guard read.complete || read.rows.contains(where: { $0.id == recordId }) else { throw IncompleteSavedCopyError() }
            return read.rows
        }
        .loadTask(id: "\(fid)|\(record?.member_id ?? "")|\(retry)|redirect-hubs", into: $hubs) {
            guard let mid = record?.member_id else { return nil }
            return try await repo.api.memberHubs(fid, mid)
        }
        .onChange(of: target?.id, initial: true) { _, id in
            if let id { onResolved(id) }
        }
    }
}
