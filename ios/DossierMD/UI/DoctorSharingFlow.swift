import SwiftUI

// The ONE native "Share with a doctor" consumer: Person → Sections → Review → Share.
// Reports, Sharing & access, the person page, its Documents "Share these with a physician" and a
// hub's Share all mount this flow with a DoctorSharingPreset. Until rollout row 3 supplies a
// complete native renderer, NATIVE_RENDERER_COMPLETE holds every final action (link, email,
// reviewed template, print): the review is reachable, nothing is minted.
// TWIN: android ui/DoctorSharingFlow.kt; web components/ReportShareDialog.tsx.
// FROZEN CONTRACT: the preset type, both adapters and the
// DoctorSharingFlow signature.

/// Byte-identical with tests/fixtures/doctor_sharing_v1.json. TWIN: web lib/doctorSharing.ts
/// DOCTOR_SHARING_COPY ↔ android ui/DoctorSharingFlow.kt DoctorSharingCopy.
enum DoctorSharingCopy {
    static let ENTRY = "Share with a doctor"
    static let STEP_PERSON = "Person"
    static let STEP_SECTIONS = "Sections"
    static let STEP_REVIEW = "Review"
    static let STEP_SHARE = "Share"
    static let PERSON_LABEL = "Person"
    static let PERSON_PLACEHOLDER = "Choose a person"
    static let PERSON_REQUIRED = "Choose who this report is about."
    static let NO_PERSON = "Add a person to your family before sharing a report."
    static let CONTINUE = "Continue"
    static let BACK = "Back"
    static let CONTINUE_TO_DELIVERY = "Continue to delivery"
    static let DELIVERY_HEADING = "How do you want to share it?"
    static let DELIVERY_LINK = "Protected link"
    static let DELIVERY_PRINT = "Print / PDF"
    static let DELIVERY_EMAIL = "Email a care-team contact"
    static let CREATE_LINK = "Create protected link"
    static let SEND_LINK = "Send protected link"
    static let PRINT_ACTION = "Print / Save PDF"
    static let EMAIL_LINK_ONLY = "We email the link only. Send the password separately."
    static let EMAIL_UNCONFIRMED = "Link created. Email delivery is unconfirmed; copy the link to share it."
    static let MINT_UNCONFIRMED = "We couldn't confirm whether the link was created. Refresh the active links to check before you try again."
    static let REFRESH_LINKS = "Refresh links"
    static let SUMMARY_HEADING = "Before you share"
    static let SUMMARY_SEND_TO = "Send to"
    static let SUMMARY_PERSON = "Person"
    static let SUMMARY_EXPIRES = "Expires"
    static let SUMMARY_PROTECTION = "Protection"
    static let PROTECTION_PASSWORD = "A password is needed to open it."
    static let PROTECTION_NONE = "No password: anyone holding the link can open it."
    static let PRINT_SCOPE_UNSUPPORTED = "Printing this selection is not available here yet. Your selection has been kept."
    static let INVENTORY_HEADING = "Logins and invitations"
}

struct AccessKind: Equatable {
    let key: String
    let label: String
    let copy: String
}

/// The four access distinctions (Sharing, Reports, Users introductions and the sharing help).
let ACCESS_KINDS: [AccessKind] = [
    AccessKind(key: "reports", label: "Reports", copy: "Choose parts of one person’s record to show a doctor, as a protected link or a printed copy."),
    AccessKind(key: "connections", label: "Connections", copy: "Connect separate family accounts to share the records and family-history details you choose."),
    AccessKind(key: "logins", label: "Users and logins", copy: "Give someone their own sign-in to this family’s records, with the role you choose."),
    AccessKind(key: "schedules", label: "Scheduled reports", copy: "Send a fresh protected report link automatically; each link remains active until it expires or you revoke it."),
]

/// A caller's starting scope. No credential, receipt, report or secret ever rides here.
/// `sections` nil = the fresh safe defaults; an explicit empty array is a hub-only scope.
struct DoctorSharingPreset: Equatable {
    var memberId: String?
    var sections: [String]?
    var conditionIds: [String] = []
    var windowDays: Int?
    var hubRef: String?
}

/// Documents "Share these with a physician": documents only, the filtered conditions sorted.
func documentDoctorSharingPreset(memberId: String, conditionIds: Set<String>) -> DoctorSharingPreset {
    DoctorSharingPreset(memberId: memberId, sections: ["documents"], conditionIds: conditionIds.sorted(),
                        windowDays: nil, hubRef: nil)
}

/// A hub's Share: hub-only scope (no ordinary sections), the hub's person, and the window the hub
/// shows — nil when it is the hub's own default (the server resolves it, All included).
func hubDoctorSharingPreset(hub: HubOut, window: TimeRangeSel) -> DoctorSharingPreset {
    DoctorSharingPreset(memberId: hub.member_id, sections: [], conditionIds: [],
                        windowDays: shareWindowDays(window, hub.default_window), hubRef: hub.id)
}

struct DoctorSharingFlow: View {
    let repo: DossierMDRepository
    let session: Session
    let preset: DoctorSharingPreset?
    let onDismiss: () -> Void
    var onReadFailure: (Error) -> Void = { _ in }

    var body: some View {
        // One owner generation: a login, family, role, accepted-session or preset change remounts
        // the flow, so every draft, review receipt and shown-once secret of the previous owner is
        // dropped (a token-boundary change clears them in place, below). Nothing here is saved —
        // no @SceneStorage/@AppStorage, UserDefaults, vault, queue or URL.
        DoctorSharingFlowBody(repo: repo, session: session, preset: preset, onDismiss: onDismiss,
                              onReadFailure: onReadFailure)
            .id(doctorFlowOwner(session, preset))
    }
}

/// The identity a doctor flow's state belongs to. TWIN: Android DoctorSharingFlow's `key(...)`.
func doctorFlowOwner(_ session: Session, _ preset: DoctorSharingPreset?) -> String {
    let scope = preset.map {
        "\($0.memberId ?? "")|\($0.sections?.joined(separator: ",") ?? "<defaults>")|\($0.conditionIds.joined(separator: ","))|\($0.windowDays.map(String.init) ?? "")|\($0.hubRef ?? "")"
    } ?? "<none>"
    return "\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(session.sessionEpoch)|\(scope)"
}

/// The flow's four steps (Person → Sections → Review → Share). Review and Share are the canonical
/// ReportReviewModel's review and delivery phases. TWIN: Android `DoctorStep`.
enum DoctorStep: Int, CaseIterable {
    case person, sections, review, share

    var label: String {
        switch self {
        case .person: return DoctorSharingCopy.STEP_PERSON
        case .sections: return DoctorSharingCopy.STEP_SECTIONS
        case .review: return DoctorSharingCopy.STEP_REVIEW
        case .share: return DoctorSharingCopy.STEP_SHARE
        }
    }

    var heading: String { "Step \(rawValue + 1) of \(DoctorStep.allCases.count) · \(label)" }
}

/// In-memory delivery choice (never saved). TWIN: Android `DoctorDelivery`.
enum DoctorDelivery: String, CaseIterable {
    case link, print, email

    var label: String {
        switch self {
        case .link: return DoctorSharingCopy.DELIVERY_LINK
        case .print: return DoctorSharingCopy.DELIVERY_PRINT
        case .email: return DoctorSharingCopy.DELIVERY_EMAIL
        }
    }
}

/// Review: whether a failed mint may still have created a live link — and, for email,
/// sent it. The report-link mint has no Idempotency-Key replay (and a replay could not return the
/// shown-once URL and password: tokens are hashed at rest), so after such an answer the final
/// action stays OFF until the person refreshes the active links or restarts the review. A lost
/// answer, the deadline, a 5xx or an appliance's non-JSON reply is unknown; DossierMD's own 4xx
/// refused up front. TWIN: Android ui/DoctorSharingFlow.kt mintOutcomeUnconfirmed; web
/// ReportShareDialog's `outcomeUnknown` latch.
/// A declined/failed step-up prompt (`LocalWriteRefusal`) sent nothing: definite, never a latch.
/// A device-sealed share that failed before its activate was sent (`OutwardShares.NotActivated`)
/// created no live link, so it never latches.
func mintOutcomeUnconfirmed(_ error: Error) -> Bool {
    !(error is LocalWriteRefusal) && !(error is OutwardShares.NotActivated) && outcomeUnknown(error)
}

/// The Share step's one final-action gate (link and email; print is held natively). Unreachable
/// while NATIVE_RENDERER_COMPLETE is false, and correct for when row 3 lifts the hold: an
/// unconfirmed mint keeps it off. TWIN: Android doctorFinalEnabled; web `finalDisabled`.
func doctorFinalEnabled(finishable: Bool, delivery: DoctorDelivery, busy: Bool, retryReady: Bool,
                        created: Bool, canRetry: Bool, mintUnconfirmed: Bool) -> Bool {
    finishable && delivery != .print && !busy && retryReady && !created && canRetry && !mintUnconfirmed
}

/// The address an emailed doctor link is sent to: trimmed by the recipient twin's fixture set
/// (`trimRecipient`), never `trimmingCharacters(in: .whitespaces)` (which keeps U+FEFF), so the
/// address sent is the one `reportRecipientError` validated. Nil for link/print delivery.
/// TWIN: Android doctorRecipient.
func doctorRecipient(_ delivery: DoctorDelivery, _ raw: String) -> String? {
    guard delivery == .email else { return nil }
    let trimmed = trimRecipient(raw)
    return trimmed.isEmpty ? nil : trimmed
}

private struct DoctorSharingFlowBody: View {
    let repo: DossierMDRepository
    let session: Session
    let preset: DoctorSharingPreset?
    let onDismiss: () -> Void
    let onReadFailure: (Error) -> Void

    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    @StateObject private var review = ReportReviewModel()
    // (TWIN: Android DoctorSharingFlow mintRetries): a busy security-check lane keeps its
    // receipt-anchored deadline; expiry only re-enables an explicit final action.
    @StateObject private var mintRetries = AuthRetryState()
    @ObservedObject private var sharingRefresh = SharingRefresh.shared
    @ObservedObject private var connection = OfflineState.shared
    @ObservedObject private var hubsRefresh = HubsRefresh.shared

    // Person
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var picked: String?
    @State private var personError: String? = nil
    @State private var localStep: DoctorStep = .person
    // Sections
    @State private var selected: Set<String>
    @State private var cycleAck = false
    @State private var conditionIds: Set<String>
    @State private var expiryDays = "14"
    @State private var records: LoadState<RecordsRead> = .loading
    // Hub disclosure (additional, never receipt authority)
    @State private var hubState: LoadState<HubOut?> = .loading
    @State private var sharePreview: LoadState<HubSharePreviewOut?> = .loading
    @State private var previewRefresh = 0
    @State private var recordsRetry = 0
    @State private var blocked = false
    // Share (held natively until row 3)
    @State private var delivery: DoctorDelivery = .link
    @State private var recipientEmail = ""
    @State private var recipientError: String? = nil
    @State private var passwordProtect = true
    @State private var busy = false
    @State private var shareError: String? = nil
    // The just-created link is the ONLY one whose raw url/password we ever hold (the list omits
    // them; tokens are hashed at rest), and only in memory for this owner and person.
    @State private var created: ReportLinkOut? = nil
    // Set by an answer that may have minted (`mintOutcomeUnconfirmed`); released only by a
    // deliberate links refresh that lands, or by leaving delivery (a restarted review).
    @State private var mintUnconfirmed = false
    @State private var refreshingLinks = false
    @State private var links: LoadState<[ReportLinkOut]> = .loading
    @State private var linksRefresh = 0
    // A report refusal (withdrawn 404/410, recovery 503, busy 503) retires the shown link
    // and password at once; `linkGeneration` stops an older success from re-showing them.
    @State private var refusal: ReportRefusal? = nil
    @State private var refusalFromRead = false
    @State private var linkGeneration = 0
    @State private var retryReady = true
    @State private var toast: String? = nil

    init(repo: DossierMDRepository, session: Session, preset: DoctorSharingPreset?,
         onDismiss: @escaping () -> Void, onReadFailure: @escaping (Error) -> Void) {
        self.repo = repo
        self.session = session
        self.preset = preset
        self.onDismiss = onDismiss
        self.onReadFailure = onReadFailure
        self._picked = State(initialValue: preset?.memberId)
        // The safe defaults, or the preset's safe keys; an explicit [] is hub-only.
        let available = availableReportSections(session.operatorFlag)
        self._selected = State(initialValue: preset?.hubRef != nil ? [] : Set(initialReportSections(available, preset?.sections)))
        self._conditionIds = State(initialValue: Set(preset?.conditionIds ?? []))
    }

    private var fid: String { session.activeFamilyId }
    private var available: [String] { availableReportSections(session.operatorFlag) }
    private var hubRef: String? { preset?.hubRef }
    private var hubOnly: Bool { hubRef != nil }
    private var hub: HubOut? { hubState.value ?? nil }
    private var roster: [MemberDto] { (members.value ?? []).filter { $0.linked_unit_name == nil } }
    /// A hub belongs to one person; otherwise the pick, valid only while in the current roster.
    private var memberId: String? {
        let id = hub?.member_id ?? picked
        return roster.contains { $0.id == id } ? id : nil
    }
    private var member: MemberDto? { roster.first { $0.id == memberId } }
    private var conditions: [RecordOut] { (records.value?.rows ?? []).filter { $0.record_type == "condition" } }
    /// A preset condition that is not this person's condition is never sent.
    private var effectiveConditions: Set<String> {
        keptConditionSelection(conditionIds, records: records, conditions.map { ConditionOption(id: $0.id, label: $0.title) })
    }
    private var expiry: Int { min(max(Int(expiryDays) ?? 14, 1), 365) }
    private var sendable: [String] { hubOnly ? [] : sendableReportSections(selected, available) }
    private var cycleIncluded: Bool { selected.contains("cycle") }
    private var hubBlocked: Bool {
        guard let hub else { return false }
        return hub.inherited_private || blocked || (sharePreview.value ?? nil)?.blocked == true
    }
    private var action: String { hubOnly ? HUB_SHARE_ACTION : REPORT_LINK_ACTION }

    /// Everything the review receipt is bound to; any change drops the review.
    private var reviewScope: ReviewScope? {
        guard let memberId else { return nil }
        return ReviewScope(owner: reviewOwner(repo), familyId: fid, memberId: memberId, sections: sendable,
            windowDays: preset?.windowDays, conditionIds: hubOnly ? [] : effectiveConditions,
            hubRef: hub?.id ?? hubRef, expiresInDays: expiry, format: reviewFormat())
    }

    private var canStartReview: Bool {
        guard memberId != nil, !busy, retryReady, canEdit(session), !connection.offline else { return false }
        if hubOnly { return hub != nil && (sharePreview.value ?? nil) != nil && !hubBlocked }
        return !sendable.isEmpty && (!cycleIncluded || cycleAck)
    }

    private var step: DoctorStep {
        if review.active { return review.state.phase == .delivery ? .share : .review }
        return localStep
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(step.heading)
                            .font(.subheadline.weight(.semibold))
                            .accessibilityAddTraits(.isHeader)
                        stepContent
                        if let shareError { Text(shareError).font(.footnote).foregroundStyle(Color.brandDestructive) }
                        if mintUnconfirmed, memberId != nil { unconfirmedMintNotice }
                        AuthRetryNotice(state: mintRetries, action: action)
                        if let refused = refusal {
                            ReportRefusalNotice(refusal: refused, ready: $retryReady, busy: busy) {
                                if refusalFromRead {
                                    refusal = nil
                                    linksRefresh += 1
                                    previewRefresh += 1
                                } else {
                                    create()
                                }
                            }
                        }
                        // The link's full URL + generated password are shown ONCE, right after creation.
                        if let link = created {
                            if delivery == .email && !link.emailed && link.url != nil {
                                Text(DoctorSharingCopy.EMAIL_UNCONFIRMED).font(.footnote)
                            }
                            CreatedReportLink(link: link, onCopied: { toast = $0 })
                        }
                        footer
                        if memberId != nil { activeLinks }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(DoctorSharingCopy.ENTRY)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Close", action: onDismiss).disabled(busy) }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("doctor.flow")
        .sharingAuthHost(sharing, repo: repo, familyId: fid)
        .presentationDetents([.large])
        .interactiveDismissDisabled(busy)
        .toast(message: $toast)
        // A session boundary drops the shown-once result too (the review clears itself).
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            linkGeneration += 1
            created = nil
            recipientEmail = ""
        }
        .onChange(of: memberId) { _, next in
            // A preset's conditions belong to its person; another person starts unscoped.
            conditionIds = next != nil && next == preset?.memberId ? Set(preset?.conditionIds ?? []) : []
            created = nil
            mintUnconfirmed = false
            recipientEmail = ""
            recipientError = nil
        }
        .onChange(of: review.state.phase) { _, phase in if phase != .delivery { mintUnconfirmed = false } }
        // A new hub version is a different report: the review of the old one is void.
        .onChange(of: hub?.version) { old, _ in if old != nil { review.edit() } }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $members) {
            try await owned { try await repo.api.members(fid) }
        }
        .loadTask(id: "\(fid)|\(hubRef ?? "")|\(hubsRefresh.layout)", into: $hubState) {
            guard let hubRef else { return nil }
            return try await owned { try await repo.api.hub(fid, hubRef) }
        }
        .loadTask(id: "\(fid)|\(hub?.id ?? "")|\(hub?.version ?? -1)|hub-share-preview|\(previewRefresh)", into: $sharePreview) {
            guard let id = hub?.id else { return nil }
            do {
                return try await owned { try await repo.api.hubSharePreview(fid, id) }
            } catch {
                if let refused = reportRefusal(error) { await MainActor.run { publishRefusal(refused, fromRead: true) } }
                throw error
            }
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(hubOnly)|\(recordsRetry)", into: $records) {
            guard let memberId, !hubOnly else { return RecordsRead(rows: [], complete: true, observation: ReadObservation()) }
            return try await owned {
                let read = try await withReadObservation("records", memberId) { try await repo.api.allRecords(fid, memberId: memberId) }
                return RecordsRead(rows: read.value, complete: true, observation: read.observation)
            }
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(linksRefresh)|\(sharingRefresh.version)", into: $links) {
            guard let memberId else { return [] }
            do {
                return try await owned { try await repo.api.reportLinks(fid, memberId) }
            } catch {
                // A refused list read withdraws a link shown from an earlier mint, too.
                if let refused = reportRefusal(error) { await MainActor.run { publishRefusal(refused, fromRead: true) } }
                throw error
            }
        }
    }

    /// Every document-origin read reports its failure to the caller's authorization owner.
    private func owned<T>(_ operation: () async throws -> T) async throws -> T {
        do {
            return try await operation()
        } catch {
            if !(error is CancellationError) { onReadFailure(error) }
            throw error
        }
    }

    @ViewBuilder private var stepContent: some View {
        switch step {
        case .person: personStep
        case .sections: sectionsStep
        case .review, .share:
            VStack(alignment: .leading, spacing: 8) {
                ReportReview(review: review, repo: repo, scope: reviewScope, available: hubOnly ? [] : available,
                    canStart: canStartReview,
                    continueLabel: DoctorSharingCopy.CONTINUE_TO_DELIVERY,
                    // Delivery opens only where it could finish: never natively until row 3.
                    continueEnabled: canFinishReview(continueReview(review.state), NATIVE_RENDERER_COMPLETE),
                    idPrefix: "doctor")
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("doctor.review")
            if step == .share {
                deliveryChoices
                summary
            }
        }
    }

    @ViewBuilder private var personStep: some View {
        if members.isLoading {
            ProgressView().controlSize(.small)
        } else if members.error != nil {
            PollReadError(message: "The people in this family could not be loaded, so none can be chosen.", checking: false,
                          onRetry: { membersRetry += 1 })
        } else if roster.isEmpty {
            MutedText(DoctorSharingCopy.NO_PERSON)
        } else {
            SearchablePickerField(
                label: DoctorSharingCopy.PERSON_LABEL,
                value: memberId ?? "",
                options: roster.map { ($0.id, $0.display_name) },
                onPick: { if !hubOnly { picked = $0; personError = nil } },
                placeholder: DoctorSharingCopy.PERSON_PLACEHOLDER
            )
            .disabled(hubOnly)
            .accessibilityIdentifier("doctor.person")
            if let personError {
                Text(personError).font(.footnote).foregroundStyle(Color.brandDestructive)
                    .onAppear { announce(personError) }
            }
        }
    }

    @ViewBuilder private var sectionsStep: some View {
        RowItem(title: member?.display_name ?? "", subtitle: DoctorSharingCopy.SUMMARY_PERSON)
        if hubOnly {
            if let hub {
                RowItem(title: hub.title, subtitle: "Hub")
                MutedText(
                    "A clinician opens this hub in a browser. It shows the data logged " +
                        "\(shareWindowPhrase(preset?.windowDays, hub.default_window)), up to date whenever they open it, " +
                        "until the link expires. Only this hub is shared — nothing else from the record."
                )
            }
            if hubState.isLoading || (hub != nil && sharePreview.isLoading) {
                ProgressView().controlSize(.small)
            } else if hubState.error != nil || sharePreview.error != nil {
                MutedText("Couldn't check what the link would include — try again when you're connected.")
            } else if hubBlocked {
                Text(HubCopy.SHARE_BLOCKED).font(.subheadline).foregroundStyle(Color.brandDestructive)
            } else if let hub, let p = sharePreview.value ?? nil {
                let drops = shareDrops(p, hub.tiles)
                if !drops.isEmpty {
                    SectionLabel(HubCopy.LEFT_OUT)
                    ForEach(Array(drops.enumerated()), id: \.offset) { _, d in RowItem(title: d.0, subtitle: d.1) }
                }
            }
        } else {
            MutedText("Choose what the link shows. The report opens in a browser and expires automatically.")
            SectionLabel(ReportReviewCopy.SECTIONS_HEADING)
            ForEach(REPORT_SECTIONS.filter { available.contains($0.0) && SAFE_REPORT_SECTIONS.contains($0.0) }, id: \.0) { key, label in
                ToggleRow(label: label, checked: selected.contains(key)) { on in
                    if on { selected.insert(key) } else { selected.remove(key) }
                }
            }
            let optIn = REPORT_SECTIONS.filter { available.contains($0.0) && DEFAULT_OFF_REPORT_SECTIONS.contains($0.0) }
            if !optIn.isEmpty {
                MutedText(ReportReviewCopy.SENSITIVE_GROUP)
                ForEach(optIn, id: \.0) { key, label in
                    ToggleRow(label: label, checked: selected.contains(key)) { on in
                        if on { selected.insert(key) } else { selected.remove(key) }
                    }
                }
            }
            if cycleIncluded { cycleAcknowledgment }
            // Without the list there is no way to share less, so its absence is said.
            if records.error != nil {
                SectionReadError("this person's conditions") { retryRead { recordsRetry += 1 } }
            }
            if !conditions.isEmpty {
                MutedText("Limit to conditions (optional)")
                MutedText(
                    "Pick conditions to share only those + their linked documents — a " +
                        "more private report. None = whole profile."
                )
                MultiChipRow(options: conditions.map { ($0.id, $0.title) }, selected: effectiveConditions) { id in
                    var next = effectiveConditions
                    if next.contains(id) { next.remove(id) } else { next.insert(id) }
                    conditionIds = next
                }
            }
            MutedText(ReportReviewCopy.UNSUPPORTED_DOMAINS)
        }
        Field("Expires in (days)", text: Binding(
            get: { expiryDays },
            set: { expiryDays = String($0.filter(\.isNumber).prefix(3)) }
        ), keyboard: .numberPad)
        if connection.offline { MutedText(HubCopy.OFFLINE) }
        // The canonical Review action (selection phase of the shared ReportReview).
        ReportReview(review: review, repo: repo, scope: reviewScope, available: hubOnly ? [] : available,
                     canStart: canStartReview, idPrefix: "doctor")
    }

    /// Turning the menstrual-cycle section ON is the moment to ask: an opt-in section is one the
    /// product will not publish unless asked in words.
    @ViewBuilder private var cycleAcknowledgment: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("This report includes menstrual-cycle data").font(.subheadline).fontWeight(.medium)
            Text(
                "Period dates, cycle averages and symptom frequencies. Anyone with the " +
                    "link can read them until it expires, and revoking it later does not " +
                    "un-read what was already opened."
            )
            .font(.footnote)
            ToggleRow(label: "I mean to share menstrual-cycle data in this report.", checked: cycleAck) { cycleAck = $0 }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(toneTint(.OCHRE)))
    }

    /// The Share step's controls. None of them changes the reviewed scope.
    @ViewBuilder private var deliveryChoices: some View {
        Text(DoctorSharingCopy.DELIVERY_HEADING).font(.headline).accessibilityAddTraits(.isHeader)
        ChipRow(options: DoctorDelivery.allCases.filter { $0 != .email || !OutwardShares.sealsOnDevice(fid) }
                    .map { ($0.rawValue, $0.label) }, selected: delivery.rawValue) {
            delivery = DoctorDelivery(rawValue: $0) ?? .link
            recipientError = nil
        }
        switch delivery {
        case .print:
            // Native print waits for the complete renderer (row 3); the selection is kept.
            MutedText(DoctorSharingCopy.PRINT_SCOPE_UNSUPPORTED)
        case .email:
            RecipientEmailField(repo: repo, familyId: fid, value: recipientEmail, error: recipientError,
                                onSubmit: { create() }) { recipientEmail = $0; recipientError = nil }
            MutedText(DoctorSharingCopy.EMAIL_LINK_ONLY)
        case .link:
            EmptyView()
        }
        if delivery != .print {
            ToggleRow(label: "Password protect (recommended)", checked: passwordProtect) { passwordProtect = $0 }
        }
    }

    /// "Before you share": exactly what the final action will do, immediately above it.
    @ViewBuilder private var summary: some View {
        Text(DoctorSharingCopy.SUMMARY_HEADING).font(.headline).accessibilityAddTraits(.isHeader)
        if delivery == .email {
            RowItem(title: trimRecipient(recipientEmail), subtitle: DoctorSharingCopy.SUMMARY_SEND_TO)
        }
        RowItem(title: member?.display_name ?? "", subtitle: DoctorSharingCopy.SUMMARY_PERSON)
        if delivery != .print {
            RowItem(title: expiry == 1 ? "In 1 day" : "In \(expiry) days", subtitle: DoctorSharingCopy.SUMMARY_EXPIRES)
            RowItem(title: passwordProtect ? DoctorSharingCopy.PROTECTION_PASSWORD : DoctorSharingCopy.PROTECTION_NONE,
                    subtitle: DoctorSharingCopy.SUMMARY_PROTECTION)
        }
    }

    /// Back and the step's primary action. Close is the toolbar's.
    @ViewBuilder private var footer: some View {
        HStack(spacing: 12) {
            switch step {
            case .person: EmptyView()
            case .sections: Button(DoctorSharingCopy.BACK) { localStep = .person }.disabled(busy)
            case .review, .share: Button(DoctorSharingCopy.BACK) { review.edit() }.disabled(busy)
            }
            Spacer()
            switch step {
            case .person:
                Button(DoctorSharingCopy.CONTINUE) {
                    // Pointer and keyboard share this one validator.
                    if memberId == nil { personError = DoctorSharingCopy.PERSON_REQUIRED }
                    else { personError = nil; localStep = .sections }
                }
                .buttonStyle(.brandProminent)
                .disabled(members.value == nil || roster.isEmpty)
            case .sections, .review:
                EmptyView()
            case .share:
                Button(mintRetries.label(action, finalLabel)) { create() }
                    .buttonStyle(.brandProminent)
                    .disabled(!doctorFinalEnabled(finishable: canFinishReview(review.state, NATIVE_RENDERER_COMPLETE),
                        delivery: delivery, busy: busy, retryReady: retryReady, created: created != nil,
                        canRetry: mintRetries.canRetry(action), mintUnconfirmed: mintUnconfirmed))
            }
        }
    }

    private var finalLabel: String {
        switch delivery {
        case .link: return DoctorSharingCopy.CREATE_LINK
        case .email: return DoctorSharingCopy.SEND_LINK
        case .print: return DoctorSharingCopy.PRINT_ACTION
        }
    }

    /// The unconfirmed-mint notice and its deliberate refresh: only a list read that lands
    /// releases the latch.
    @ViewBuilder private var unconfirmedMintNotice: some View {
        Text(DoctorSharingCopy.MINT_UNCONFIRMED).font(.footnote).foregroundStyle(Color.brandDestructive)
        Button(DoctorSharingCopy.REFRESH_LINKS) {
            guard let memberId else { return }
            refreshingLinks = true
            let family = fid
            Task {
                do {
                    _ = try await owned { try await repo.api.reportLinks(family, memberId) }
                    mintUnconfirmed = false
                } catch {
                    // Still unknown: the latch stays and the list shows its own state.
                }
                refreshingLinks = false
                linksRefresh += 1
            }
        }
        .disabled(refreshingLinks)
    }

    /// Existing links stay manageable on every step, whatever the hold.
    @ViewBuilder private var activeLinks: some View {
        Divider().overlay(Color.brandBorder)
        MutedText(activeLinksHeader(anyRevocable: (links.value ?? []).contains { $0.revoked_at == nil && $0.can_revoke != false }))
        ListState(state: links, empty: "No active links.", onRetry: { linksRefresh += 1 }) { list in
            ForEach(list.filter { $0.revoked_at == nil }) { link in
                ReportLinkRow(link: link) {
                    Task {
                        // A new revoke retires an earlier refusal's sentence (twin: Android DoctorSharingFlow).
                        shareError = nil
                        do {
                            try await revokeLinkRequest { try await repo.api.deleteReportLink(fid, link.id) }
                            if created?.id == link.id { created = nil }
                        } catch let refused as LinkRevokeRefused {
                            // A refused revoke (not this login's link) says the server's own
                            // sentence; the refresh below then shows the row as not revocable.
                            // TWIN: Android DoctorSharingFlow.
                            shareError = refused.message
                        } catch {
                            // The existing quiet failure contract: the active link stays for an
                            // explicit retry.
                        }
                        linksRefresh += 1
                    }
                }
            }
        }
    }

    private func publishRefusal(_ next: ReportRefusal, fromRead: Bool) {
        linkGeneration += 1
        created = nil
        shareError = nil
        refusal = next
        refusalFromRead = fromRead
    }

    /// The ONE native mint (person, documents and hub alike), reachable only from a finished
    /// review of exactly this scope — and, while NATIVE_RENDERER_COMPLETE is false, never.
    private func create() {
        guard !busy, !mintUnconfirmed, delivery != .print, mintRetries.canRetry(action) else { return }
        guard canFinishReview(review.state, NATIVE_RENDERER_COMPLETE), let token = review.token,
              let reviewed = review.state.scope else { return }
        if delivery == .email {
            recipientError = reportRecipientError(recipientEmail, required: true)
            if recipientError != nil { return }
        }
        let recipient = doctorRecipient(delivery, recipientEmail)
        busy = true
        shareError = nil
        refusal = nil
        created = nil
        let started = linkGeneration
        let protect = passwordProtect
        let family = fid
        let action = self.action
        // Sealed links carry their key only in the fragment: Copy and the share sheet, never email.
        let sealed = OutwardShares.sealsOnDevice(family)
        let subjectLabel = member?.display_name
        if sealed && delivery == .email { busy = false; return }
        Task {
            let failure = await runFormWrite(key: reviewed.hubRef ?? reviewed.memberId, failure: "Couldn't create the link.",
                                             deadline: SHARING_WRITE_DEADLINE,
                                             onFailure: { error in if mintOutcomeUnconfirmed(error) { mintUnconfirmed = true } }) { _ in
                let result: HubShareResult
                do {
                    // A sealed send (prepare, seal, upload, activate) runs past the form deadline.
                    let sendDeadline = reviewed.hubRef == nil && sealed ? OfflinePolicy.longRequestDeadline : OfflinePolicy.formWriteDeadline
                    result = try await sharing.runSharing(repo, deadline: sendDeadline) { [repo] stepUp in
                        if let hubRef = reviewed.hubRef {
                            return try await repo.shareHub(
                                family, reviewed.memberId, hubRef, windowDays: reviewed.windowDays,
                                expiresInDays: reviewed.expiresInDays, passwordProtect: protect,
                                recipientEmail: recipient, reviewToken: token, stepUpToken: stepUp
                            )
                        }
                        if sealed {
                            // A device-held family (ADR-0061): prepare → seal here → upload → activate.
                            // The link key and password never go in a request; the URL is built here.
                            var prep = ReportLinkPrepare()
                            prep.sections = reviewed.sections
                            prep.condition_ids = reviewed.conditionIds.sorted()
                            prep.expires_in_days = reviewed.expiresInDays
                            prep.window_days = reviewed.windowDays
                            prep.password = protect
                            prep.review_token = token
                            let link = try await OutwardShares.shareReport(
                                repo.api, familyId: family, memberId: reviewed.memberId, body: prep,
                                subjectLabel: subjectLabel, stepUp: stepUp
                            )
                            return .Created(link.asReportLink(memberId: reviewed.memberId, sections: reviewed.sections ?? []))
                        }
                        var body = ReportLinkCreate(
                            // ALWAYS explicit: the reviewed ticks are the scope (the server refuses []).
                            sections: reviewed.sections,
                            condition_ids: reviewed.conditionIds.sorted(),
                            expires_in_days: reviewed.expiresInDays,
                            password_protect: protect,
                            recipient_email: recipient
                        )
                        body.window_days = reviewed.windowDays
                        body.review_token = token
                        return .Created(try await repo.api.createReportLink(family, reviewed.memberId, body, stepUpToken: stepUp))
                    }
                } catch {
                    if let kind = reviewRefusalOfError(error) {
                        // A form state, never a session end: drop the receipt, keep the draft.
                        await MainActor.run { review.refuse(kind) }
                        return
                    }
                    if let refused = reportRefusal(error) {
                        await MainActor.run { publishRefusal(refused, fromRead: false) }
                        return
                    }
                    let waits = await MainActor.run { mintRetries.record(action, error) }
                    if waits { return }
                    await MainActor.run { recipientError = recipientValidationError(error) ?? recipientError }
                    throw error
                }
                await MainActor.run {
                    guard started == linkGeneration else { return }
                    mintRetries.clear(action)
                    switch result {
                    case .Created(let link): created = link
                    case .Blocked: blocked = true; review.edit()
                    // An unreachable answer AFTER the request went out: it may have minted.
                    case .Offline: mintUnconfirmed = true
                    // Review refusals drop the receipt and offer "Review again" — never SHARE_BLOCKED.
                    case .ReviewRequired: review.refuse(.reviewRequired)
                    case .ReportChanged: review.refuse(.reportChanged)
                    }
                }
            }
            if let failure, !mintUnconfirmed { shareError = failure }
            busy = false
            // An ambiguous answer may still have created a link: refresh the listing, never mint again.
            linksRefresh += 1
        }
    }
}

/// An existing report link: metadata + revoke only (url/token are hashed at rest, never shown).
/// The Active links header: "tap to revoke" only while some listed link is this login's
/// to revoke — a member looking at other people's links is not told to tap rows that do nothing.
/// TWIN: Android `ui/PersonScreen.kt` activeLinksHeader.
func activeLinksHeader(anyRevocable: Bool) -> String {
    anyRevocable
        ? "Active links — tap to revoke. Links are shown in full only when created."
        : "Active links. Links are shown in full only when created."
}

private struct ReportLinkRow: View {
    let link: ReportLinkOut
    let onRevoke: () -> Void

    // Only the link's creator or an owner/admin may revoke it; nil (an older server,
    // which let any member) reads as allowed. Twin: Android PersonScreen.kt ReportLinkRow.
    private var revocable: Bool { link.can_revoke != false }

    var body: some View {
        RowItem(
            title: "Created \(fmtDate(link.created_at))",
            subtitle: "Expires \(fmtDate(link.expires_at)) · \(link.access_count) view(s)" +
                (link.sections.isEmpty ? " · all sections" : " · \(link.sections.count) section(s)") +
                (link.password_protected ? " · password-protected" : "") +
                (link.review_required ? " · \(ReportReviewCopy.LEGACY_LINK_REVIEW)" : "") +
                (revocable ? " · tap to revoke" : ""),
            onClick: revocable ? onRevoke : nil
        )
    }
}
