import SwiftUI

// Port of android ui/InboxScreen.kt — InboxScreen (the list), InboxItemScreen (one forwarded
// email: file it, accept or discard a held one, retry a failed one) and InboxRefresh. Kotlin
// names verbatim (ios/PORTING.md). Copy is verbatim from the shared copy table; the shared
// labels live in UI/Inbox.swift
// (twin of web lib/inbox.ts + android ui/Inbox.kt).

/// Bumped on the SSE `inbox` event and after every Inbox write — refreshes the list, an open
/// item, the menu badge and the Documents banner. (Android keeps `object InboxRefresh` in
/// ui/InboxScreen.kt, so it lives here rather than App/AppSignals.swift.)
@MainActor final class InboxRefresh: ObservableObject {
    static let shared = InboxRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

// Filing helpers are local adapters over the shared labels/DTOs.
// Twins: Android ui/Inbox.kt fileableParts/buildFileRequest/canFile/draftFor.
func fileableParts(_ parts: [InboxPartOut], isPrivate: Bool = false) -> [InboxPartOut] {
    // Private calendars file as opaque documents; ordinary calendars stay proposals.
    parts.filter { !$0.infected && ($0.kind == "attachment" || (isPrivate && $0.kind == "ics")) }
}

func canPreviewPart(_ p: InboxPartOut) -> Bool {
    // Addendum: the Inbox preview endpoint serves attachments only, never ICS parts.
    p.kind == "attachment" && !p.infected
}

func defaultFileMemberId(suggested: String?, members: [MemberDto], userId: String) -> String {
    if let suggested, members.contains(where: { $0.id == suggested }) { return suggested }
    return members.first { $0.user_id == userId }?.id ?? ""
}

func proposalScheduleLabel(_ p: InboxProposalOut, edit: EventCreate?, accountTz: String?) -> String {
    let date = edit?.scheduled_for ?? p.date
    let time = edit.map { $0.scheduled_time } ?? p.time
    return [fmtDate(date), time.map { fmtTime($0) }, proposalZoneNote(p.tz, accountTz)]
        .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
}

func buildFileRequest(
    _ d: InboxItemDetailOut, memberId: String, keepEmail: Bool = true, keepPrivate: Bool? = nil,
    defaultPrivate: Bool? = nil,
    included: [String: Bool] = [:], partTypes: [String: String] = [:],
    actions: [String: String] = [:], edits: [String: EventCreate] = [:], passwords: [String: String] = [:],
    records: [RecordDraft] = []
) -> InboxFileRequest {
    let privateItem = d.is_private || (keepPrivate ?? defaultPrivate ?? false)
    var request = InboxFileRequest(
        // An "off" nobody chose is left out: the server applies the setting as it is when filed.
        member_id: memberId, keep_email: keepEmail, private: privateItem ? true : keepPrivate,
        parts: fileableParts(d.parts, isPrivate: d.is_private).map { p in
            let on = included[p.part_id] ?? true
            let password = passwords[p.part_id]
            return InboxFilePart(part_id: p.part_id, include: on,
                                 document_type: partTypes[p.part_id] ?? p.suggested_type ?? "letter",
                                 password: on && password?.isEmpty == false ? password : nil)
        },
        appointments: d.proposals.map { p in
            let action = privateItem ? "skip" : currentProposalAction(p, actions[p.proposal_id])
            let edit = privateItem ? nil : edits[p.proposal_id]
            return InboxFileAppointment(
                proposal_id: p.proposal_id, action: action,
                event_id: ["update", "cancel", "cancel_series"].contains(action) ? p.match_event_id : nil,
                date: edit?.scheduled_for, time: edit?.scheduled_time, title: edit?.title, location: edit?.location,
                // An edited optional field inherits nothing: nil becomes explicit null.
                clear: edit == nil ? [] : ["time", "location"]
            )
        }
    )
    // A private filing files documents only. Every record list stays empty; the drafts stay
    // in the form for when private is switched off.
    guard !privateItem else { return request }
    // A claim or expense links only what is being filed — the attachments kept, in item order.
    let filed = request.parts.filter(\.include).map(\.part_id)
    for draft in records {
        switch draft {
        case .newAppointment(_, let body):
            request.new_appointments.append(body)
        case .newClaim(_, var body, let file):
            // The server sets the filing person, and the file rides `file`, never document_id.
            body.member_id = nil
            body.document_id = nil
            request.claims.append(InboxFileClaim(file: effectiveLinkedFile(file, keepEmail, filed), create: body))
        case .claimUpdate(_, let target, let changes, let file):
            // An update is its change set, which never names either (changedFields), with its
            // explicit nulls, so a cleared field clears.
            request.claims.append(InboxFileClaim(claim_id: target.id, file: effectiveLinkedFile(file, keepEmail, filed),
                                                 update: changes))
        case .newExpense(_, var body, let file):
            body.member_id = nil
            body.document_id = nil
            request.expenses.append(InboxFileExpense(file: effectiveLinkedFile(file, keepEmail, filed), create: body))
        case .expenseUpdate(_, let target, let changes, let file):
            request.expenses.append(InboxFileExpense(expense_id: target.id, file: effectiveLinkedFile(file, keepEmail, filed),
                                                     update: changes))
        case .newMedication(_, var body):
            // "File to" can change after the draft was made: a new medication is for the person now.
            body.member_id = memberId
            body.kind = "medication"
            request.medications.append(InboxFileMedication(create: body))
        case .medicationChange(_, let target, let changes):
            request.medications.append(InboxFileMedication(supplement_id: target.id, update: changes))
        }
    }
    return request
}

/// Which medication of a refused filing needs its duplicate review: its position in the request.
struct ReviewedMedication: Equatable {
    let position: Int
    let review: RegimenDuplicateReviewDetail
}

/// `req` with the reviews the person answered "Add another" to, by the medication's position.
/// TWIN: web lib/inbox.ts ↔ Android ui/Inbox.kt `confirmingMedications`.
func confirmingMedications(_ req: InboxFileRequest, _ reviews: [Int: RegimenDuplicateReviewDetail]) -> InboxFileRequest {
    var out = req
    for (position, review) in reviews where out.medications.indices.contains(position) {
        out.medications[position].create = out.medications[position].create.map { confirmingDuplicate($0, review) }
        if out.medications[position].update != nil {
            out.medications[position].update?["confirm_duplicate"] = .bool(true)
            out.medications[position].update?["review_version"] = review.review_version.map { .string($0) }
        }
    }
    return out
}

/// Nil for any other refusal.
func reviewedMedication(_ error: Error?, memberId: String) -> ReviewedMedication? {
    guard let review = duplicateReview(error, memberId: memberId, kind: "medication"),
          let position = conflictDetail(error)?["medication"] as? Int else { return nil }
    return ReviewedMedication(position: position, review: review)
}

/// Files with those reviews. When the entries one was confirmed against are gone there is nothing left
/// to review, so it goes again without that confirmation (`sendRegimen`'s rule).
func sendFiling<R>(_ req: InboxFileRequest, _ reviews: [Int: RegimenDuplicateReviewDetail],
                   _ send: (InboxFileRequest) async throws -> R) async throws -> R {
    var left = reviews
    while true {
        do { return try await send(confirmingMedications(req, left)) } catch {
            guard let refused = reviewedMedication(error, memberId: req.member_id), refused.review.candidates.isEmpty,
                  left.removeValue(forKey: refused.position) != nil else { throw error }
        }
    }
}

/// A four-way twin (server, web nothingToFile, Android canFile): the email, a filed part, an
/// appointment action or any record is something to file.
func canFile(_ request: InboxFileRequest, defaultPrivate: Bool? = false) -> Bool {
    defaultPrivate != nil && (request.keep_email || request.parts.contains(where: { $0.include })
        || request.appointments.contains(where: { $0.action != "skip" })
        || !request.new_appointments.isEmpty || !request.claims.isEmpty
        || !request.expenses.isEmpty || !request.medications.isEmpty)
}

/// The email's day in `zone` (`sent_at`, else `received_at`) — a new expense's date, the one field
/// prefilled from the email. A zoneless timestamp is UTC. Nil when neither parses.
/// Twin: Android ui/Inbox.kt `inboxEmailDate`.
func inboxEmailDate(sentAt: String?, receivedAt: String?, zone: TimeZone = displayZone()) -> String? {
    for iso in [sentAt, receivedAt].compactMap({ $0 }) {
        if let ms = isoMillis(iso) ?? isoMillis(iso + "Z") {
            return isoDate(Date(timeIntervalSince1970: TimeInterval(ms) / 1000), in: zone)
        }
    }
    return nil
}

/// The picked record with a saved change set laid over it, key by key — how an update draft reopens
/// its editor (the picked record overlaid with the saved change) and what its card sums up.
/// A key the change leaves out keeps the record's value; an explicit `.null` (a clear) empties it.
/// Twin: Android ui/Inbox.kt `overlaid`.
func overlaid<T: Codable>(_ target: T, _ changes: [String: JSONValue]) -> T {
    var tree = recordJson(target)
    for (key, value) in changes { tree[key] = value }
    guard let data = try? JSONEncoder().encode(tree), let out = try? JSONDecoder().decode(T.self, from: data) else {
        return target
    }
    return out
}

/// A draft card's summary line: the record's fields from the shared label
/// helpers, joined with " · ", blanks skipped. An update leads with the record it changes, then each
/// piece its change makes read differently — the record with the change laid over it, piece by piece
/// against the record; money as formatted WITH its currency, so a currency-only change shows (as
/// web). Twin: Android ui/Inbox.kt `recordDraftSummary`.
func recordDraftSummary(_ d: RecordDraft) -> String {
    let parts: [String?]
    switch d {
    case .newAppointment(_, let a):
        parts = [fmtDate(a.date), a.time.map { fmtTime($0) }, a.title, a.location]
    case .newClaim(_, let c, _):
        parts = [c.provider, c.status.map(claimStatusLabel), c.billed_amount.map { formatMoney($0, c.currency) }]
    case .claimUpdate(_, let target, let changes, _):
        parts = [claimLabel(target)] + changedPieces(claimPieces(overlaid(target, changes)), claimPieces(target))
    case .newExpense(_, let e, _):
        parts = [e.paid_to, e.category.map(expenseCategoryLabel), formatMoney(e.amount, e.currency)]
    case .expenseUpdate(_, let target, let changes, _):
        parts = [expenseLabel(target)] + changedPieces(expensePieces(overlaid(target, changes)), expensePieces(target))
    case .newMedication(_, let m):
        parts = [m.name, doseLine(m.dose, m.dose_unit)]
    case .medicationChange(_, let target, let changes):
        // A medication's fields are [name, dose]: a new name follows the old one, then a new dose.
        let after = overlaid(target, changes)
        parts = [target.name] + changedPieces([after.name, doseLine(after)], [target.name, doseLine(target)])
    }
    return pickLine(parts)
}

private func claimPieces(_ c: InsuranceClaimOut) -> [String?] {
    [c.provider, claimStatusLabel(c.status), c.billed_amount.map { formatMoney($0, c.currency) }]
}

private func expensePieces(_ e: MedicalExpenseOut) -> [String?] {
    [e.paid_to, expenseCategoryLabel(e.category), formatMoney(e.amount, e.currency)]
}

/// Each piece of `after` that reads differently from the same piece of `before`; nil otherwise.
private func changedPieces(_ after: [String?], _ before: [String?]) -> [String?] {
    zip(after, before).map { $0 != $1 ? $0 : nil }
}

private func pickLine(_ parts: [String?]) -> String {
    parts.compactMap { $0 }.filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        .joined(separator: " · ")
}

/// "Which claim?" reads a claim as its Insurance page row does: the provider (else "Claim"),
/// then status · service date · #number · Billed …, blanks skipped. Twin: Android
/// ui/InboxScreen.kt `claimPickRow`.
func claimPickRow(_ c: InsuranceClaimOut) -> (title: String, subtitle: String) {
    (claimLabel(c), pickLine([
        claimStatusLabel(c.status),
        filled(c.service_date).map { fmtDate($0) },
        filled(c.claim_number).map { "#\($0)" },
        c.billed_amount.map { "Billed \(formatMoney($0, c.currency))" },
    ]))
}

/// "Which expense?" reads an expense as its Insurance page row does: the amount, then category ·
/// date · paid to. Twin: Android ui/InboxScreen.kt `expensePickRow`.
func expensePickRow(_ e: MedicalExpenseOut) -> (title: String, subtitle: String) {
    (expenseLabel(e), pickLine([expenseCategoryLabel(e.category), fmtDate(e.expense_date), filled(e.paid_to)]))
}

/// The lists an Inbox claim or expense editor offers: the policies, and for an expense the claims.
struct InsuranceChoiceLists: Equatable {
    var policies: [InsurancePolicyOut]
    var claims: [InsuranceClaimOut]
}

/// Known once every read the editor needs has landed (`claims` nil: a claim editor needs none); a
/// failure outranks a read still pending, because the answer is not coming. Twin: Android
/// `zipKnown(policies, claims)` in ui/InboxScreen.kt `RecordSheetHost`.
func insuranceChoiceLists(_ policies: LoadState<[InsurancePolicyOut]>,
                          _ claims: LoadState<[InsuranceClaimOut]>?) -> LoadState<InsuranceChoiceLists> {
    let claims = claims ?? .loaded([])
    if case .failed(let error) = policies { return .failed(error) }
    if case .failed(let error) = claims { return .failed(error) }
    guard let p = policies.value, let c = claims.value else { return .loading }
    return .loaded(InsuranceChoiceLists(policies: p, claims: c))
}

/// Use only validated response MIME to select the canonical renderer. Decline inline preview
/// if the original filename would steer its extension fallbacks to a different format.
/// Keeping the original name then preserves the canonical renderer's download/share fallback.
/// Twin boundary: Android InboxScreen opens ResponseBody with no metadata MIME override.
func inboxPreviewDocument(_ part: InboxPartOut, itemId: String, contentType: String?) -> DocumentOut? {
    let mime = (contentType ?? "application/octet-stream").components(separatedBy: ";")[0]
        .trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    guard mime.hasPrefix("image/") || ["application/pdf", "text/plain", "text/csv", "application/dicom",
        "application/x-cdax", "message/rfc822"].contains(mime) else { return nil }
    let doc = DocumentOut(id: UUID().uuidString.lowercased(), member_id: "", filename: part.filename,
                          content_type: mime, document_type: "other")
    let name = part.filename.lowercased()
    if doc.isDicom() && mime != "application/dicom" && mime != "image/dicom" { return nil }
    if doc.isCda() && mime != "application/x-cdax" { return nil }
    if doc.isEmail() && mime != "message/rfc822" { return nil }
    if name.hasSuffix(".pdf") && mime != "application/pdf" { return nil }
    if name.hasSuffix(".txt") && !mime.hasPrefix("text/") { return nil }
    return doc
}

enum InboxPartPreviewState {
    case loading
    case inline(DocumentOut, Data)
    case share(DecryptedFile)
    case failed(String)
}

/// Prepare the fallback once, outside the view builder. Cache errors use the canonical preview
/// failure state so they show its error and Retry, rather than an unsupported-file dead end.
func prepareInboxPartPreview(
    _ part: InboxPartOut, itemId: String, download: ApiService.InboxPartDownload,
    generation: UInt64 = LocalPHI.documentsGeneration,
    cache: (DocumentOut, Data, UInt64) throws -> DecryptedFile = writeDocumentToCache
) -> InboxPartPreviewState {
    if let doc = inboxPreviewDocument(part, itemId: itemId, contentType: download.contentType) {
        return .inline(doc, download.bytes)
    }
    let doc = DocumentOut(id: UUID().uuidString.lowercased(), member_id: "", filename: part.filename,
                          content_type: download.contentType ?? "application/octet-stream", document_type: "other")
    do {
        return .share(try cache(doc, download.bytes, generation))
    } catch {
        return .failed("Couldn't load a preview — retry or open the file below.")
    }
}

/// What the "Add to your records" sheet shows: an update's picker, or one record's editor. `key` is
/// the draft the editor saves into — a draft with that key reopens; a new key adds a card. An
/// update's editor carries the record it changes; a new expense the day it opens on.
enum RecordSheet: Identifiable {
    case picker(RecordKind)
    case newAppointment(key: String)
    case newClaim(key: String)
    case claimUpdate(key: String, target: InsuranceClaimOut)
    case newExpense(key: String, defaultDate: String)
    case expenseUpdate(key: String, target: MedicalExpenseOut)
    case newMedication(key: String)
    case medicationChange(key: String, target: SupplementOut)

    /// A menu choice: a new record opens its editor; an update opens its picker first. A new expense
    /// is dated here, on the email's day (`emailDate`) else today — when the person chooses it,
    /// while the item is on screen — never later from a detail that may be reloading.
    /// Twin: Android ui/InboxScreen.kt `openRecordSheet`.
    static func opening(_ item: RecordMenuItem, key: String, emailDate: String?) -> RecordSheet {
        switch (item.kind, item.op) {
        case (.appointment, _): return .newAppointment(key: key)
        case (.claim, .create): return .newClaim(key: key)
        case (.expense, .create): return .newExpense(key: key, defaultDate: emailDate ?? today())
        case (.medication, .create): return .newMedication(key: key)
        case (let kind, .update): return .picker(kind)
        }
    }

    /// The editor that reopens `draft`.
    static func editing(_ draft: RecordDraft) -> RecordSheet {
        switch draft {
        case .newAppointment(let key, _): return .newAppointment(key: key)
        case .newClaim(let key, _, _): return .newClaim(key: key)
        case .claimUpdate(let key, let target, _, _): return .claimUpdate(key: key, target: target)
        case .newExpense(let key, let body, _): return .newExpense(key: key, defaultDate: body.expense_date)
        case .expenseUpdate(let key, let target, _, _): return .expenseUpdate(key: key, target: target)
        case .newMedication(let key, _): return .newMedication(key: key)
        case .medicationChange(let key, let target, _): return .medicationChange(key: key, target: target)
        }
    }

    var id: String {
        switch self {
        case .picker(let kind):
            return "picker:\(kind.rawValue)"
        case .newAppointment(let key), .newClaim(let key), .newExpense(let key, _), .newMedication(let key),
             .claimUpdate(let key, _), .expenseUpdate(let key, _), .medicationChange(let key, _):
            return "editor:\(key)"
        }
    }
}

/// The retained item form, including sheets and its pending preview. A confirmed missing read
/// retires it as Android's unmounted InboxItemForm does; a retryable failure keeps it intact.
struct InboxItemState {
    var seededFor: String?
    var memberId = ""
    var keepEmail = true
    var privateChoice: Bool?
    var included: [String: Bool] = [:]
    var partTypes: [String: String] = [:]
    var actions: [String: String] = [:]
    var edits: [String: EventCreate] = [:]
    var editing: InboxProposalOut?
    var passwords: [String: String] = [:]
    var memberTouched = false
    var confirmDiscard = false
    var previewPart: InboxPartOut?
    var previewTask: Task<Void, Never>?
    var previewLoad: InboxPartPreviewState = .loading
    // "Add to your records": the records confirmed so far (saved only when the email is filed) and
    // the open picker or editor.
    var records: [RecordDraft] = []
    var recordSheet: RecordSheet?
    /// The medication a refused filing asks about.
    var asked: AskedMedication?

    mutating func retire(ifMissing failure: Error) -> Bool {
        guard isInboxItemMissing(failure) else { return false }
        previewTask?.cancel()
        self = Self()
        return true
    }

    /// A private filing adds no appointments and no records, so their editors close the
    /// moment it becomes private, whatever made it so: the toggle, the family's default arriving,
    /// the item itself. The drafts stay for when private goes off. Twin: Android ui/InboxScreen.kt
    /// `InboxItemForm`'s `LaunchedEffect(keepPrivate)`, which closes the same two.
    mutating func closeEditorsIfPrivate(_ keepPrivate: Bool) {
        guard keepPrivate else { return }
        editing = nil
        recordSheet = nil
    }
}

/// A refused filing as it was sent, the medication to review and the reviews answered so far.
/// TWIN: web InboxItemView `asked` ↔ Android InboxScreen.kt `AskedMedication`.
struct AskedMedication {
    let refused: ReviewedMedication
    let request: InboxFileRequest
    let reviews: [Int: RegimenDuplicateReviewDetail]
}

func isInboxItemMissing(_ error: Error) -> Bool { (error as? ApiError)?.status == 404 }

func inboxWriteFailureMessage(_ error: Error) -> String {
    // TWIN: web InboxItemView.tsx ↔ Android InboxScreen.kt; scan refusals happen before filing.
    if let message = inboxScanRefusalMessage(error) { return message }
    if outcomeUnknown(error) { return UNCONFIRMED_WRITE_MESSAGE }
    if let api = error as? ApiError, api.status == 422, api.body.contains("password_incorrect") {
        return "Incorrect password — please try again." // UploadDialog's password copy.
    }
    return formWriteFailureMessage(error, "Couldn't save that.")
}

private func inboxScopeKey(_ repo: DossierMDRepository, _ session: Session) -> String {
    "\(ObjectIdentifier(repo))|\(repo.tokens.formEpoch())|\(session.featureReadKey)"
}

/// "Deletes in N days" for an ISO `expires_at`; nil when it won't parse.
private func deletesLabel(_ expiresAt: String) -> String? {
    guard let ms = isoMillis(expiresAt) else { return nil }
    return deletesInLabel(deletesInDays(ms, Int64(Date().timeIntervalSince1970 * 1000)))
}

/**
 * The Inbox — forwarded emails waiting to be filed. The server returns only the caller's own
 * items (the login whose address received them), so a family member never sees another's.
 */
struct InboxScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let onOpenItem: (String) -> Void
    let onOpenHelp: () -> Void

    var body: some View {
        InboxListContent(repo: repo, session: session, onOpenItem: onOpenItem, onOpenHelp: onOpenHelp)
            .id(inboxScopeKey(repo, session))
    }
}

private struct InboxListContent: View {
    let repo: DossierMDRepository
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    let onOpenItem: (String) -> Void
    let onOpenHelp: () -> Void

    @State private var items: LoadState<[InboxItemOut]> = .loading
    @ObservedObject private var inboxRefresh = InboxRefresh.shared

    var body: some View {
        let fid = session.activeFamilyId
        LazyScreenColumn("Inbox") {
            switch items {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("your Inbox") { InboxRefresh.shared.bump() }
            case .loaded(let list):
                if list.isEmpty {
                    EmptyState(
                        icon: "tray",
                        title: "Nothing to file",
                        description: "Forward results, letters or appointment emails to your DossierMD address and they'll appear here."
                    )
                    // Turn email in on (or read the address to forward to) right here, not via
                    // Settings. ↔ web InboxPage / Android InboxScreen.
                    EmailInSettings(repo: repo, session: session, onOpenHelp: onOpenHelp)
                } else {
                    ForEach(SECTION_ORDER, id: \.self) { section in
                        let rows = list.filter { inboxSection($0.status) == section }
                        if !rows.isEmpty {
                            SectionCard(sectionLabel(section)) {
                                ForEach(rows) { item in
                                    InboxItemRow(item: item, onClick: { onOpenItem(item.id) })
                                }
                            }
                        }
                    }
                }
            }
        }
        .loadTask(id: "\(inboxScopeKey(repo, session))|\(inboxRefresh.version)", session: session, flags: [], currentSession: currentSession, into: $items) {
            return try await repo.api.inbox(fid)
        }
    }
}

private struct InboxItemRow: View {
    let item: InboxItemOut
    let onClick: () -> Void

    var body: some View {
        let hasSubject = !(item.subject ?? "").isEmpty
        let subtitle = [
            hasSubject ? item.from_address : nil,
            fmtDateTime(item.received_at),
            deletesLabel(item.expires_at),
        ]
        .compactMap { $0 }
        .filter { !$0.isEmpty }
        .joined(separator: " · ")
        RowItem(
            title: inboxItemTitle(subject: item.subject, from: item.from_address),
            subtitle: subtitle,
            onClick: onClick,
            leading: {
                Image(systemName: "envelope")
                    .foregroundStyle(Color.brandPrimary)
                    .accessibilityHidden(true)
            }
        )
    }
}

/**
 * One forwarded email. Ready → choose the person, attachments, their types, the appointment
 * actions, private/keep-email, then File (one server transaction). Held → Accept / Always accept
 * / Discard. Failed → Try again / Discard. Processing → a spinner and Discard until SSE refresh.
 */
struct InboxItemScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let itemId: String
    let onDone: () -> Void

    var body: some View {
        InboxItemContent(repo: repo, session: session, itemId: itemId, onDone: onDone)
            .id("\(inboxScopeKey(repo, session))|\(itemId)")
    }
}

private struct InboxItemContent: View {
    let repo: DossierMDRepository
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    let itemId: String
    let onDone: () -> Void

    @State private var refresh = 0
    @State private var detail: LoadState<InboxItemDetailOut> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var usage: LoadState<UsageOut> = .loading
    @ObservedObject private var inboxRefresh = InboxRefresh.shared

    // Filing choices — seeded from the item whenever its id/status changes (seed(_:)).
    @State private var itemState = InboxItemState()

    @State private var busy = false
    @State private var error: String?
    @State private var toast: String?
    @State private var filedTo: String?
    @State private var missing = false
    @State private var visible = false
    @State private var rosterRefresh = 0
    @ObservedObject private var offline = OfflineState.shared

    var body: some View {
        let fid = session.activeFamilyId
        ScreenColumn(inboxItemTitle(subject: detail.value?.subject, from: detail.value?.from_address), eyebrow: "Inbox") {
            // Filed wins over the reload that follows (a filed item no longer loads).
            if let filedTo {
                EmptyState(icon: "checkmark.circle", title: "Filed to \(filedTo)")
            } else {
                switch detail {
                case .loading:
                    ProgressView().controlSize(.small)
                case .failed:
                    if missing { MutedText("This email is no longer in your Inbox.") }
                    else { SectionReadError("this email") { refresh += 1 } }
                    if let error { WriteErrorText(message: error) }
                case .loaded(let d):
                    content(d)
                }
            }
        }
        .task(id: "\(inboxScopeKey(repo, session))|\(itemId)|\(refresh)|\(inboxRefresh.version)|\(offline.recoveryVersion)") {
            guard session.permitsCurrentRead(currentSession: currentSession), !busy, filedTo == nil else { return }
            detail = .loading
            missing = false
            let read = await boundedRead(OfflinePolicy.readDeadline, { [repo, itemId] in
                try await MainActor.run { try session.assertCurrentRead(currentSession: currentSession) }
                return try await repo.api.inboxItem(fid, itemId)
            })
            guard session.permitsCurrentRead(currentSession: currentSession) else { return }
            switch read {
            case .loaded(let d): detail = .loaded(d)
            case .failed(let failure):
                missing = itemState.retire(ifMissing: failure)
                if missing { error = nil }
                detail = .failed(friendlyError(failure))
            case .cancelled: break
            }
        }
        .loadTask(id: "\(inboxScopeKey(repo, session))|\(rosterRefresh)", session: session, flags: [], currentSession: currentSession, into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "\(inboxScopeKey(repo, session))|\(rosterRefresh)", session: session, flags: [], currentSession: currentSession, into: $usage) { try await repo.api.usage(fid) }
        .onChange(of: detail.value.map { "\($0.id)|\($0.status)" }, initial: true) { _, _ in
            if let d = detail.value, itemState.seededFor != "\(d.id)|\(d.status)" { seed(d) }
        }
        .onChange(of: members.value, initial: true) { _, _ in
            if !itemState.memberTouched, let d = detail.value { seedMember(d) }
        }
        // However the filing became private — the toggle, the family's default arriving, a reload
        // of a #private item — an open record or proposal editor closes (as on Android).
        .onChange(of: detail.value.map { keepsPrivate($0) } ?? false) { _, now in
            itemState.closeEditorsIfPrivate(now)
        }
        .sheet(item: $itemState.editing) { p in
            AddEventDialog(
                // No person chips: the item's "File to" choice decides who the event is for.
                members: [],
                defaultMemberId: itemState.memberId,
                onDismiss: { itemState.editing = nil },
                onSave: { body, _ in
                    guard detail.value?.status == "ready", !missing else { return }
                    itemState.edits[p.proposal_id] = body
                    if itemState.actions[p.proposal_id] == "skip" {
                        itemState.actions[p.proposal_id] = nil  // back to the default
                    }
                    itemState.editing = nil
                },
                draft: draftFor(p, memberId: itemState.memberId, edit: itemState.edits[p.proposal_id]),
                draftTimeZoneNote: proposalZoneNote(p.tz, displayZone().identifier), tokens: repo.tokens)
        }
        .sheet(item: $itemState.recordSheet) { sheet in recordSheetContent(sheet) }
        .sheet(isPresented: Binding(get: { itemState.asked != nil }, set: { if !$0 && !busy { itemState.asked = nil } })) {
            if let asked = itemState.asked {
                // No link to the existing entry: following it would lose what was typed here.
                RegimenDuplicateReview(
                    review: asked.refused.review,
                    person: members.value?.first { $0.id == asked.request.member_id }?.display_name,
                    restart: asked.request.medications.indices.contains(asked.refused.position)
                        && asked.request.medications[asked.refused.position].supplement_id != nil,
                    busy: busy,
                    onConfirm: {
                        file(asked.request, reviews: asked.reviews.merging([asked.refused.position: asked.refused.review]) { $1 })
                    },
                    onBack: { itemState.asked = nil }
                )
            }
        }
        .confirmDialog(
            "Discard this email?",
            isPresented: $itemState.confirmDiscard,
            message: "It will be deleted from DossierMD. The original stays in your mailbox.",
            confirmLabel: "Discard"
        ) { discard() }
        .sheet(item: $itemState.previewPart) { p in
            NavigationStack {
                ScrollView {
                    ContentColumn {
                        partPreview(p)
                    }
                }
                .navigationTitle(p.filename)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Close") { itemState.previewPart = nil } }
                }
            }
        }
        // Typed passwords go at the app lock; the rest of the form waits for the unlock.
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens)
            .receive(on: DispatchQueue.main)) { _ in
                itemState.passwords = [:]
                // The lock deleted the opened original: read it again after the unlock.
                if case .share = itemState.previewLoad, let part = itemState.previewPart { loadPartPreview(part) }
            }
        .onChange(of: itemState.previewPart) { _, part in
            if part == nil {
                itemState.previewTask?.cancel()
                itemState.previewTask = nil
                itemState.previewLoad = .loading
            }
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            itemState.previewTask?.cancel()
            itemState.previewTask = nil
            itemState.previewLoad = .loading
            itemState.previewPart = nil
            itemState.editing = nil
            itemState.recordSheet = nil
            itemState.asked = nil
            itemState.passwords = [:]
        }
        .navigationBarBackButtonHidden(busy)
        .interactiveDismissDisabled(busy)
        .toast(message: $toast)
    }

    @ViewBuilder
    private func content(_ d: InboxItemDetailOut) -> some View {
        let editable = canEdit(session)
        SectionCard {
            MutedText(
                [d.original_from ?? d.from_address, fmtDateTime(d.sent_at ?? d.received_at), deletesLabel(d.expires_at)]
                    .compactMap { $0 }
                    .filter { !$0.isEmpty }
                    .joined(separator: " · ")
            )
            if d.status == "held", let note = trustNote(d.sender_trust, d.from_address) {
                Text(note)
                    .font(.subheadline)
                    .foregroundStyle(d.sender_trust == "unverified" ? Color.brandDestructive : Color.brandMutedFg)
            }
            if !d.body_text.isEmpty {
                Text(d.body_text)
                    .font(.subheadline)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        switch inboxSection(d.status) {
        case "paused":
            MutedText(EMAIL_IN_PROCESSING_PAUSED_NOTE)
        case "processing":
            MutedText("Reading this email…")
            ProgressView().controlSize(.small)
        case "failed":
            MutedText("We couldn't read this email.")
            if editable {
                Button { retry() } label: { Text("Try again").frame(maxWidth: .infinity) }
                    .buttonStyle(.brandProminent)
                    .disabled(busy)
            }
        case "held":
            heldParts(d)
            if editable {
                Button { accept(always: false) } label: { Text("Accept").frame(maxWidth: .infinity) }
                    .buttonStyle(.brandProminent)
                    .disabled(busy)
                Button { accept(always: true) } label: {
                    Text("Always accept from this sender").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy)
            }
        case "ready":
            filingForm(d, editable: editable)
        default:
            ProgressView().controlSize(.small)
        }
        if canDiscardInboxItem(d.status, editable: editable) { discardButton }
        if let error {
            Text(error)
                .font(.footnote)
                .foregroundStyle(Color.brandDestructive)
        }
    }

    private var discardButton: some View {
        Button(role: .destructive) {
            itemState.confirmDiscard = true
        } label: {
            Text("Discard").frame(maxWidth: .infinity)
        }
        .buttonStyle(.bordered)
        .disabled(busy)
    }

    /// A held item was never opened — only its attachment names/sizes are known.
    @ViewBuilder
    private func heldParts(_ d: InboxItemDetailOut) -> some View {
        let named = d.parts.filter { $0.kind != "dropped" }
        if !named.isEmpty {
            SectionCard("Attachments") {
                ForEach(named) { p in
                    RowItem(title: p.filename, subtitle: formatBytes(Int64(p.size)))
                }
            }
        }
    }

    /// The filing is private: the item itself is, or the toggle (else the family's default) says so.
    /// A private filing files documents only.
    private func keepsPrivate(_ d: InboxItemDetailOut) -> Bool {
        d.is_private || (itemState.privateChoice ?? usage.value?.default_private ?? false)
    }

    /// Every update must still fit the "File to" person and change something, or the
    /// server refuses the whole filing. A private filing sends no records, so it is never held up by one.
    private func recordsFit(_ d: InboxItemDetailOut) -> Bool {
        let filed = fileableParts(d.parts, isPrivate: d.is_private).filter { itemState.included[$0.part_id] ?? true }
            .map(\.part_id)
        return keepsPrivate(d) || itemState.records.allSatisfy {
            draftCanBeFiled($0, itemState.memberId, linkedFileFor($0, itemState.keepEmail, filed))
        }
    }

    @ViewBuilder
    private func filingForm(_ d: InboxItemDetailOut, editable: Bool) -> some View {
        let people = members.value ?? []
        let keepPrivate = keepsPrivate(d)
        SectionCard("File to") {
            switch members {
            case .loading: ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("the people in this family") { rosterRefresh += 1 }
            case .loaded:
                ChipRow(options: personOptions(people), selected: itemState.memberId) {
                    itemState.memberId = $0
                    itemState.memberTouched = true
                }
            }
            if let reason = d.suggestion_reason, itemState.memberId == d.suggested_member_id {
                MutedText(reason)
            }
        }
        .disabled(busy || !editable)
        let attachments = fileableParts(d.parts, isPrivate: d.is_private)
        if !attachments.isEmpty {
            SectionCard("Attachments") {
                ForEach(attachments) { p in attachmentRow(p) }
            }
            .disabled(busy)
        }
        let dropped = d.parts.filter { $0.kind == "dropped" || $0.infected }
        if !dropped.isEmpty {
            SectionCard("Left out") {
                ForEach(dropped) { p in
                    RowItem(title: p.filename, subtitle: dropReasonLabel(p.infected ? "infected" : p.drop_reason))
                }
            }
        }
        if !d.proposals.isEmpty {
            SectionCard("Appointments") {
                if keepPrivate { MutedText(PRIVATE_PROPOSALS_NOTE) }
                ForEach(d.proposals) { p in proposalRow(p, keepPrivate: keepPrivate) }
            }
            .disabled(busy || !editable || keepPrivate)
        }
        recordsSection(d, editable: editable, keepPrivate: keepPrivate,
                       filedParts: attachments.filter { itemState.included[$0.part_id] ?? true })
        SectionCard {
            ToggleRow(label: "Keep the email itself", checked: itemState.keepEmail) { itemState.keepEmail = $0 }
            // A #private item is Tier-2 already — it stays private whatever the toggle says.
            ToggleRow(label: "Keep private", checked: keepPrivate || d.is_private, enabled: !d.is_private) {
                itemState.privateChoice = $0
                if $0 {
                    itemState.editing = nil
                    itemState.recordSheet = nil
                }
            }
            MutedText("Never analysed or auto-shared.")
        }
        .disabled(busy || !editable)
        if usage.isLoading {
            ProgressView().controlSize(.small)
        } else if usage.error != nil {
            SectionReadError("this family's privacy setting") { rosterRefresh += 1 }
        }
        if editable {
            Button { file(d) } label: { Text("File").frame(maxWidth: .infinity) }
                .buttonStyle(.brandProminent)
                .disabled(busy || !people.contains(where: { $0.id == itemState.memberId })
                          || !canFile(filingRequest(d), defaultPrivate: usage.value?.default_private)
                          || !recordsFit(d))
        }
    }

    @ViewBuilder
    private func attachmentRow(_ p: InboxPartOut) -> some View {
        let on = itemState.included[p.part_id] ?? true
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                ToggleRow(label: p.filename, checked: on) { itemState.included[p.part_id] = $0 }
                    .accessibilityLabel("Include \(p.filename)")
                    .disabled(!canEdit(session))
                if canPreviewPart(p) {
                    Button {
                        openPart(p)
                    } label: {
                        Image(systemName: "eye")
                    }
                    .buttonStyle(.borderless)
                    .accessibilityLabel("Preview \(p.filename)")
                }
            }
            HStack(spacing: 6) {
                MutedText(formatBytes(Int64(p.size)))
                if p.password_needed { Pill(text: "Password needed", tone: .OCHRE) }
                if let hint = labHintLabel(p.lab_hint) { Pill(text: hint, tone: .TEAL) }
            }
            if on {
                if p.password_needed {
                    MutedText("This file is password-protected. We'll unlock it once and store it " +
                              "unlocked — your password isn't saved.")
                    Text("Document password").font(.caption).foregroundStyle(Color.brandMutedFg)
                    SecureField("Document password", text: Binding(
                        get: { itemState.passwords[p.part_id] ?? "" }, set: { itemState.passwords[p.part_id] = $0 }
                    ))
                    .disabled(!canEdit(session))
                    .textContentType(.password)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                    .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                    .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
                }
                SearchablePickerField(label: "Type", value: itemState.partTypes[p.part_id] ?? "letter", options: DOCUMENT_TYPE_FILTERS,
                                      onPick: { itemState.partTypes[p.part_id] = $0 })
                .disabled(!canEdit(session))
            }
        }
        .padding(.vertical, 4)
    }

    @ViewBuilder
    private func proposalRow(_ p: InboxProposalOut, keepPrivate: Bool) -> some View {
        let matched = p.match_event_id != nil
        let edit = itemState.edits[p.proposal_id]
        let title = edit?.title ?? p.title
        let location = edit.map { $0.location } ?? p.location
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(proposalKindLabel(p.kind))
                    .font(.subheadline)
                    .fontWeight(.semibold)
                Spacer(minLength: 0)
                if !p.kind.hasPrefix("cancel") {
                    Button {
                        itemState.editing = p
                    } label: {
                        Image(systemName: "pencil")
                    }
                    .buttonStyle(.borderless)
                    .accessibilityLabel("Edit \(proposalKindLabel(p.kind).lowercased())")
                }
            }
            MutedText(
                [proposalScheduleLabel(p, edit: edit, accountTz: displayZone().identifier), title, p.clinician, location]
                    .compactMap { $0 }
                    .filter { !$0.isEmpty }
                    .joined(separator: " · ")
            )
            ChipRow(
                options: proposalActions(kind: p.kind, matched: matched).map {
                    ($0, proposalActionLabel($0, kind: p.kind, matched: matched))
                },
                selected: keepPrivate ? "skip" : currentProposalAction(p, itemState.actions[p.proposal_id])
            ) { itemState.actions[p.proposal_id] = $0 }
        }
        .padding(.vertical, 4)
    }

    /// "Add to your records": the menu offers only what this server accepts here
    /// (`can_add`; an older server sends none) AND what the user has on (`insurance` for claims and
    /// expenses, `medications` for medications). Each record is confirmed in its canonical editor in
    /// draft mode and saved only when the email is filed. While the filing is private the drafts
    /// stay, the controls are disabled and the request carries none. Twin: web
    /// components/inbox/RecordDrafts.tsx ↔ Android ui/InboxScreen.kt `RecordsSection`.
    @ViewBuilder
    private func recordsSection(_ d: InboxItemDetailOut, editable: Bool, keepPrivate: Bool,
                                filedParts: [InboxPartOut]) -> some View {
        let menu = recordMenuItems(d.can_add ?? []) { session.flag($0 == .medication ? "medications" : "insurance") }
        // Shown while it has something to offer or drafts to show — a draft never goes unseen.
        if editable && (!menu.isEmpty || !itemState.records.isEmpty) {
            SectionCard(RECORDS_HEADING, action: {
                if !menu.isEmpty {
                    Menu {
                        ForEach(menu, id: \.self) { item in
                            Button(item.label) { startRecord(item) }
                        }
                    } label: {
                        Label(RECORDS_ADD, systemImage: "plus").font(.subheadline)
                    }
                    .accessibilityLabel(RECORDS_HEADING)
                    // Waits for "File to": the records are that person's, and so are the pickers' lists.
                    .disabled(itemState.memberId.isEmpty)
                }
            }) {
                MutedText(RECORDS_HINT)
                if keepPrivate { MutedText(PRIVATE_RECORDS_NOTE) }
                ForEach(itemState.records) { draft in recordCard(draft, filedParts: filedParts) }
            }
            .disabled(busy || keepPrivate)
        }
    }

    /// One confirmed record: its title and summary, Edit / Remove, and — for a claim or expense —
    /// the file it links (the email only while it is kept; each attachment being filed; or none —
    /// on an update of a linked record, "Keep current file"). An update whose record no longer
    /// fits the "File to" person says so, and so does one that would change nothing: the
    /// server would refuse the whole filing for either. Nothing is dropped.
    @ViewBuilder
    private func recordCard(_ draft: RecordDraft, filedParts: [InboxPartOut]) -> some View {
        let title = recordDraftTitle(draft.kind, draft.op)
        let summary = recordDraftSummary(draft)
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(title)
                    .font(.subheadline)
                    .fontWeight(.semibold)
                Spacer(minLength: 0)
                Button {
                    itemState.recordSheet = .editing(draft)
                } label: {
                    Image(systemName: "pencil")
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(draftEditLabel(title))
                Button {
                    itemState.records.removeAll { $0.key == draft.key }
                } label: {
                    Image(systemName: "trash")
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(draftRemoveLabel(title))
            }
            if !summary.isEmpty { MutedText(summary) }
            if !draftFits(draft, itemState.memberId) { WriteErrorText(message: RECORD_OTHER_PERSON) }
            if draftChangesNothing(draft, linkedFileFor(draft, itemState.keepEmail, filedParts.map(\.part_id))) {
                WriteErrorText(message: NOTHING_TO_CHANGE)
            }
            if draft.kind == .claim || draft.kind == .expense {
                let email: [(String, String)] = itemState.keepEmail ? [("email", EMAIL_FILE_LABEL)] : []
                let options: [(String, String)] = email + filedParts.map { ($0.part_id, $0.filename) }
                    + [(NO_FILE, noFileLabel(draft.op == .update, draft.hasCurrentFile))]
                MenuPicker(
                    label: LINKED_FILE_LABEL,
                    options: options,
                    selected: effectiveLinkedFile(draft.file, itemState.keepEmail, filedParts.map(\.part_id)) ?? NO_FILE
                ) { choice in
                    if let i = itemState.records.firstIndex(where: { $0.key == draft.key }) {
                        itemState.records[i] = itemState.records[i].withFile(choice)
                    }
                }
            }
        }
        .padding(.vertical, 4)
    }

    /// A menu choice: a new record opens its editor; an update opens its picker first. The item is on
    /// screen, so its detail is known: a new expense's day is taken from it now.
    private func startRecord(_ item: RecordMenuItem) {
        let emailDate = detail.value.flatMap { inboxEmailDate(sentAt: $0.sent_at, receivedAt: $0.received_at) }
        itemState.recordSheet = .opening(item, key: UUID().uuidString, emailDate: emailDate)
    }

    /// An editor's confirmed record: a new card, or the card it was reopened from. Nothing is
    /// written until File; the host closes the editor (the draft-mode contract). A refresh in flight
    /// (the detail briefly loading) must not swallow the save; a gone item has retired the form.
    private func saveRecord(_ draft: RecordDraft) {
        guard !missing else { return }
        if let i = itemState.records.firstIndex(where: { $0.key == draft.key }) {
            itemState.records[i] = draft
        } else {
            itemState.records.append(draft)
        }
        itemState.recordSheet = nil
    }

    private func savedRecord(_ key: String) -> RecordDraft? { itemState.records.first { $0.key == key } }

    /// The picker, or the canonical editor in draft mode. A saved new record reopens with its body as
    /// the `draft`; a saved update reopens on its record with the change laid over it and no `draft`.
    /// A medication editor in draft mode has no Keep private: the filing's own decides.
    @ViewBuilder
    private func recordSheetContent(_ sheet: RecordSheet) -> some View {
        let fid = session.activeFamilyId
        let close = { itemState.recordSheet = nil }
        switch sheet {
        case .picker(let kind):
            RecordPicker(repo: repo, familyId: fid, kind: kind, memberId: itemState.memberId,
                         personName: members.value?.first(where: { $0.id == itemState.memberId })?.display_name ?? "",
                         onDismiss: close, onPick: { itemState.recordSheet = $0 })
        case .newAppointment(let key):
            let saved = savedRecord(key)?.appointmentBody
            AddEventDialog(
                // No person chips: the item's "File to" choice decides who the appointment is for.
                members: [],
                defaultMemberId: itemState.memberId,
                onDismiss: close,
                onSave: { body, _ in
                    saveRecord(.newAppointment(key: key, body: InboxFileNewAppointment(
                        date: body.scheduled_for, time: body.scheduled_time, title: body.title, location: body.location
                    )))
                },
                // The form's own defaults for a new one (today, no time): nothing comes from the email.
                draft: EventCreate(member_id: itemState.memberId, scheduled_for: saved?.date ?? today(),
                                   scheduled_time: saved?.time, title: saved?.title ?? "", location: saved?.location),
                tokens: repo.tokens
            )
        case .newClaim(let key):
            RecordListsGate(repo: repo, familyId: fid, title: recordDraftTitle(.claim, .create), onDismiss: close) { policies, _ in
                ClaimDialog(repo: repo, writeOwner: formWriteOwner(repo, fid, "", "insurance-claims"),
                            existing: nil, policies: policies, members: [], onDismiss: close, onSave: { _ in }, onSaved: {},
                            draft: savedRecord(key)?.claimBody,
                            onDraft: { saveRecord(.newClaim(key: key, body: $0, file: savedRecord(key)?.file)) })
            }
        case .claimUpdate(let key, let target):
            RecordListsGate(repo: repo, familyId: fid, title: recordDraftTitle(.claim, .update), onDismiss: close) { policies, _ in
                ClaimDialog(repo: repo, writeOwner: formWriteOwner(repo, fid, "", "insurance-claims"),
                            existing: savedRecord(key)?.claimChange.map { overlaid(target, $0) } ?? target,
                            policies: policies, members: [], onDismiss: close, onSave: { _ in }, onSaved: {},
                            // Every save, the first and each re-save, keeps only what differs from the
                            // claim as it was picked.
                            onDraft: {
                                saveRecord(.claimUpdate(key: key, target: target, changes: claimChanges(target, $0),
                                                        file: savedRecord(key)?.file))
                            })
            }
        case .newExpense(let key, let defaultDate):
            RecordListsGate(repo: repo, familyId: fid, title: recordDraftTitle(.expense, .create), withClaims: true,
                            onDismiss: close) { policies, claims in
                ExpenseDialog(repo: repo, writeOwner: formWriteOwner(repo, fid, "", "medical-expenses"),
                              existing: nil, policies: policies, claims: claims, members: [], onDismiss: close,
                              onSave: { _ in }, onSaved: {},
                              // The email's date in the account zone, taken when New expense was
                              // chosen (RecordSheet.opening); the amount is the user's to type.
                              defaultDate: defaultDate,
                              draft: savedRecord(key)?.expenseBody,
                              onDraft: { saveRecord(.newExpense(key: key, body: $0, file: savedRecord(key)?.file)) })
            }
        case .expenseUpdate(let key, let target):
            RecordListsGate(repo: repo, familyId: fid, title: recordDraftTitle(.expense, .update), withClaims: true,
                            onDismiss: close) { policies, claims in
                ExpenseDialog(repo: repo, writeOwner: formWriteOwner(repo, fid, "", "medical-expenses"),
                              existing: savedRecord(key)?.expenseChange.map { overlaid(target, $0) } ?? target,
                              policies: policies, claims: claims, members: [], onDismiss: close, onSave: { _ in }, onSaved: {},
                              onDraft: {
                                  saveRecord(.expenseUpdate(key: key, target: target, changes: expenseChanges(target, $0),
                                                            file: savedRecord(key)?.file))
                              })
            }
        case .newMedication(let key):
            AddSupplementDialog(repo: repo, familyId: fid, memberId: itemState.memberId, kind: "medication",
                                onDismiss: close, onSaved: {},
                                draft: savedRecord(key)?.medicationBody,
                                onDraft: { saveRecord(.newMedication(key: key, body: $0)) })
        case .medicationChange(let key, let target):
            // Deactivate and Delete are hidden in draft mode, so their callbacks are never called.
            EditSupplementDialog(supplement: savedRecord(key)?.medicationChangeBody.map { overlaid(target, $0) } ?? target,
                                 onDismiss: close, onSave: { _, _ in }, onDeactivate: {}, onDelete: {},
                                 onDraft: { saveRecord(.medicationChange(key: key, target: target,
                                                                         changes: medicationChanges(target, $0))) })
        }
    }

    private func seedMember(_ d: InboxItemDetailOut) {
        guard let people = members.value else { return }
        itemState.memberId = defaultFileMemberId(suggested: d.suggested_member_id, members: people, userId: session.me.id)
    }

    private func seed(_ d: InboxItemDetailOut) {
        itemState.seededFor = "\(d.id)|\(d.status)"
        itemState.memberTouched = false
        seedMember(d)
        itemState.keepEmail = true
        itemState.privateChoice = nil
        itemState.included = [:]
        itemState.partTypes = [:]
        itemState.passwords = [:]
        itemState.actions = [:]
        itemState.edits = [:]
        itemState.records = []
        for p in fileableParts(d.parts, isPrivate: d.is_private) {
            itemState.included[p.part_id] = true
            itemState.partTypes[p.part_id] = p.suggested_type ?? "letter"
        }
    }

    private func filingRequest(_ d: InboxItemDetailOut) -> InboxFileRequest {
        buildFileRequest(d, memberId: itemState.memberId, keepEmail: itemState.keepEmail, keepPrivate: itemState.privateChoice,
                         defaultPrivate: usage.value?.default_private,
                         included: itemState.included, partTypes: itemState.partTypes, actions: itemState.actions, edits: itemState.edits, passwords: itemState.passwords,
                         records: itemState.records)
    }

    private func file(_ d: InboxItemDetailOut) {
        guard d.status == "ready" else { return }
        let request = filingRequest(d)
        guard canFile(request, defaultPrivate: usage.value?.default_private), recordsFit(d) else { return }
        file(request, reviews: [:])
    }

    private func file(_ request: InboxFileRequest, reviews: [Int: RegimenDuplicateReviewDetail]) {
        guard let person = members.value?.first(where: { $0.id == request.member_id }) else { return }
        let fid = session.activeFamilyId
        performWrite({ [repo, itemId] in
            _ = try await sendFiling(request, reviews) { try await repo.api.fileInboxItem(fid, itemId, $0) }
        }, deadline: OfflinePolicy.longRequestDeadline, onFailure: { failure in
            itemState.asked = reviewedMedication(failure, memberId: request.member_id)
                .map { AskedMedication(refused: $0, request: request, reviews: reviews) }
            return itemState.asked != nil
        }, onSuccess: {
            itemState.asked = nil
            DocumentsRefresh.shared.bump()
            // A filed medication shows on the Medications page at once (Insurance reads on open).
            if !request.medications.isEmpty { SupplementsRefresh.shared.bump() }
            filedTo = person.display_name
            toast = "Filed to \(person.display_name)"
            itemState.passwords = [:]
        })
    }

    private func accept(always: Bool) {
        let fid = session.activeFamilyId
        performWrite({ [repo, itemId] in
            _ = try await repo.api.acceptInboxItem(fid, itemId, InboxAcceptRequest(always_trust: always))
        })
    }

    private func retry() {
        let fid = session.activeFamilyId
        performWrite({ [repo, itemId] in _ = try await repo.api.retryInboxItem(fid, itemId) })
    }

    private func discard() {
        guard canDiscardInboxItem(detail.value?.status, editable: canEdit(session)) else { return }
        let fid = session.activeFamilyId
        performWrite({ [repo, itemId] in try await repo.api.discardInboxItem(fid, itemId) }, onSuccess: onDone)
    }

    /// One synchronous busy guard and bounded write; a lost answer always triggers a read.
    /// Closing/changing scope prevents an old completion from dismissing the new screen.
    /// `onFailure` answers whether it has shown the failure itself.
    private func performWrite(
        _ operation: @escaping @Sendable () async throws -> Void,
        deadline: TimeInterval = OfflinePolicy.formWriteDeadline,
        onFailure: @escaping @MainActor (Error) -> Bool = { _ in false },
        onSuccess: @escaping @MainActor () -> Void = {}
    ) {
        guard !busy, visible, canEdit(session) else { return }
        let owner = repo.tokens.formEpoch()
        busy = true
        error = nil
        Task { @MainActor in
            defer {
                busy = false
                refresh += 1
                InboxRefresh.shared.bump()
            }
            do {
                try await boundedFormWrite(deadline: deadline, operation)
                guard visible, repo.tokens.formEpoch() == owner else {
                    return
                }
                onSuccess()
            } catch {
                guard visible, repo.tokens.formEpoch() == owner else {
                    return
                }
                if onFailure(error) { return }
                self.error = inboxWriteFailureMessage(error)
                // The setting may have been turned on meanwhile: show it, so the next try can go through.
                if let status = (error as? ApiError)?.status, [409, 422].contains(status) { rosterRefresh += 1 }
            }
        }
    }

    /// Uses the canonical bounded, retryable preview renderer, including email and DICOM.
    private func openPart(_ p: InboxPartOut) {
        guard session.permitsCurrentRead(currentSession: currentSession), !busy, detail.value?.status == "ready", canPreviewPart(p) else { return }
        itemState.previewPart = p
        loadPartPreview(p)
    }

    private func loadPartPreview(_ p: InboxPartOut) {
        guard visible, session.permitsCurrentRead(currentSession: currentSession) else { return }
        itemState.previewTask?.cancel()
        itemState.previewLoad = .loading
        let fid = session.activeFamilyId
        let owner = repo.tokens.formEpoch()
        let generation = LocalPHI.documentsGeneration
        itemState.previewTask = Task { @MainActor in
            let result = await boundedRead(DOCUMENT_PREVIEW_DEADLINE, { [repo, itemId] in
                try await MainActor.run { try session.assertCurrentRead(currentSession: currentSession) }
                return try await repo.api.inboxPart(fid, itemId, p.part_id)
            })
            guard session.permitsCurrentRead(currentSession: currentSession), visible, itemState.previewPart?.part_id == p.part_id,
                  repo.tokens.formEpoch() == owner else { return }
            switch result {
            case .loaded(let download):
                // The app locked meanwhile, so this copy can't be kept: read it again.
                guard generation == LocalPHI.documentsGeneration else { return loadPartPreview(p) }
                itemState.previewLoad = prepareInboxPartPreview(p, itemId: itemId, download: download, generation: generation)
            case .failed(let error): itemState.previewLoad = .failed(inboxPreviewFailureMessage(error))
            case .cancelled: break
            }
        }
    }

    @ViewBuilder
    private func partPreview(_ p: InboxPartOut) -> some View {
        switch itemState.previewLoad {
        case .loading:
            ProgressView().controlSize(.small)
        case .failed(let message):
            SectionCard("Preview") {
                MutedText(message)
                Button("Retry preview") { retryRead { loadPartPreview(p) } }
            }
        case .inline(let doc, let bytes):
            // The canonical preview keeps its decoding, cancellation and unsupported handling.
            // The placeholder `doc` carries no scan verdict: the Inbox's own policy approved it.
            DocumentPreviewCard(repo: repo, familyId: session.activeFamilyId, doc: doc,
                                allowDicom: session.flag("imaging_viewer"), load: { bytes }, inboundApproved: true)
        case .share(let file):
            SectionCard("Preview") {
                MutedText("This file type can't be previewed in-app.")
                ShareButton(item: file.url) {
                    Label("Download / share the original file", systemImage: "square.and.arrow.up")
                }
            }
        }
    }
}

/// One row of an update picker: the record as its own page labels it, and the editor it opens.
private struct RecordPickerRow: Identifiable {
    let id: String
    let title: String
    let subtitle: String
    /// The update's editor, saving into a new draft `key`.
    let open: (_ key: String) -> RecordSheet
}

/// What a picker's read answers: its rows, and why some of the person's records aren't among them
/// (PRIVATE_MEDICATIONS_NOTE) — said under the rows, or under the empty state when none are left.
private struct RecordPickerList {
    let rows: [RecordPickerRow]
    var note: String?
}

/// "Which claim?" / "Which expense?" / "Which medication?": the filing
/// person's records, read only once the picker opens, so the filing form never waits for them.
/// Claims and expenses are the person's own plus the family-wide ones, medications the person's
/// active ones that aren't private (`pickableMedications`, C3 — the picker then says why some aren't
/// listed): `updateTargetFits`, the rule an update card is checked against later. Its
/// three answers are the canonical `ReadFactSection`, a failure naming "{pickerNoun} for {name}".
///Twin: web components/inbox/RecordDrafts.tsx `picker` ↔ Android ui/InboxScreen.kt.
private struct RecordPicker: View {
    let repo: DossierMDRepository
    let familyId: String
    let kind: RecordKind
    let memberId: String
    let personName: String
    let onDismiss: () -> Void
    let onPick: (RecordSheet) -> Void

    @State private var rows: LoadState<RecordPickerList> = .loading
    @State private var refresh = 0

    var body: some View {
        RecordReadDialog(title: pickerTitle(kind), state: rows, subject: "\(pickerNoun(kind)) for \(personName)",
                         onRetry: { retryRead { refresh += 1 } }, onDismiss: onDismiss) { list in
            if list.rows.isEmpty {
                MutedText(pickerEmpty(kind, personName))
            } else {
                ForEach(list.rows) { row in
                    RowItem(title: row.title, subtitle: row.subtitle, onClick: {
                        onPick(row.open(UUID().uuidString))
                    })
                }
            }
            if let note = list.note { MutedText(note) }
        }
        .loadTask(id: "\(familyId)|\(kind.rawValue)|\(memberId)|\(refresh)", into: $rows) { try await load() }
    }

    private func load() async throws -> RecordPickerList {
        func fits(_ owner: String?) -> Bool { updateTargetFits(kind, owner, memberId) }
        switch kind {
        case .claim:
            return RecordPickerList(rows: try await repo.api.insuranceClaimHistory(familyId).items.filter { fits($0.member_id) }.map { c in
                let row = claimPickRow(c)
                return RecordPickerRow(id: c.id, title: row.title, subtitle: row.subtitle,
                                       open: { .claimUpdate(key: $0, target: c) })
            })
        case .expense:
            return RecordPickerList(rows: try await repo.api.medicalExpenseHistory(familyId).items.filter { fits($0.member_id) }.map { e in
                let row = expensePickRow(e)
                return RecordPickerRow(id: e.id, title: row.title, subtitle: row.subtitle,
                                       open: { .expenseUpdate(key: $0, target: e) })
            })
        case .medication:
            // A filing's Keep private decides for everything in it, so a private medication is changed
            // from Medications; the picker says why it isn't listed.
            let all = try await repo.api.supplements(familyId, memberId: memberId, kind: "medication")
            return RecordPickerList(
                rows: pickableMedications(all, memberId).map { s in
                    RecordPickerRow(id: s.id, title: s.name, subtitle: supplementSummary(s),
                                    open: { .medicationChange(key: $0, target: s) })
                },
                note: privateMedicationsLeftOut(all, memberId) ? PRIVATE_MEDICATIONS_NOTE : nil
            )
        case .appointment:
            return RecordPickerList(rows: []) // An appointment is only ever added; it has no picker.
        }
    }
}

/// A claim or expense editor opens once the lists it offers are known — the policies, and for an
/// expense the claims too — read only while it is open. Until then, or when the first read
/// fails, a sheet under the draft's title says so (the canonical `ReadFactSection`, Try again) with
/// Cancel; a silent "—" read as "no policies". Once known, a failed re-read keeps the last known
/// lists: the open editor, and what was typed into it, is never swapped out.
/// Twin: Android ui/InboxScreen.kt `RecordListsGate`; web RecordDrafts' editor gate.
private struct RecordListsGate<Content: View>: View {
    let repo: DossierMDRepository
    let familyId: String
    let title: String
    var withClaims = false
    let onDismiss: () -> Void
    @ViewBuilder let content: (_ policies: [InsurancePolicyOut], _ claims: [InsuranceClaimOut]) -> Content

    @State private var policies: LoadState<[InsurancePolicyOut]> = .loading
    @State private var claims: LoadState<[InsuranceClaimOut]> = .loading
    @State private var refresh = 0

    var body: some View {
        InsuranceListsGate(lists: insuranceChoiceLists(policies, withClaims ? claims : nil), title: title, withClaims: withClaims,
                           onRetry: { refresh += 1 }, onDismiss: onDismiss, content: content)
        .loadTask(id: "\(familyId)|\(refresh)", into: $policies) { try await repo.api.insurancePolicyHistory(familyId).items }
        .loadTask(id: "\(familyId)|\(withClaims)|\(refresh)", into: $claims) {
            // Pickers list the newest-first collected window (up to 20 pages / 10,000 rows).
            if withClaims { return try await repo.api.insuranceClaimHistory(familyId).items }
            return []
        }
    }
}

/// The gate itself, over lists the host reads: the Inbox's drafts (`RecordListsGate`) and the Insurance
/// page's edits. Twins: Android ui/InboxScreen.kt `RecordListsGate`, web `ListsWaitDialog`.
struct InsuranceListsGate<Content: View>: View {
    let lists: LoadState<InsuranceChoiceLists>
    let title: String
    var withClaims = false
    let onRetry: () -> Void
    let onDismiss: () -> Void
    @ViewBuilder let content: (_ policies: [InsurancePolicyOut], _ claims: [InsuranceClaimOut]) -> Content
    @State private var known: InsuranceChoiceLists?

    var body: some View {
        Group {
            if let shown = lists.value ?? known {
                content(shown.policies, shown.claims)
            } else {
                RecordReadDialog(title: title, state: lists,
                                 subject: withClaims ? "your insurance policies and claims" : "your insurance policies",
                                 onRetry: { retryRead(onRetry) }, onDismiss: onDismiss) { _ in EmptyView() }
            }
        }
        .onChange(of: lists.value, initial: true) { _, now in if let now { known = now } }
    }
}

/// A read's three answers in a sheet under `title` — "Checking …", the canonical failure with Try
/// again, or `known` — with Cancel. Twin: Android ui/InboxScreen.kt `RecordReadDialog`.
private struct RecordReadDialog<T, Known: View>: View {
    let title: String
    let state: LoadState<T>
    let subject: String
    let onRetry: () -> Void
    let onDismiss: () -> Void
    @ViewBuilder let known: (T) -> Known

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        ReadFactSection(state, subject: subject, onRetry: onRetry) { value in known(value) }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

/// A saved draft's body, by the case its editor reopens.
private extension RecordDraft {
    var appointmentBody: InboxFileNewAppointment? {
        if case .newAppointment(_, let body) = self { return body }
        return nil
    }

    var claimBody: InsuranceClaimCreate? {
        if case .newClaim(_, let body, _) = self { return body }
        return nil
    }

    var claimChange: [String: JSONValue]? {
        if case .claimUpdate(_, _, let changes, _) = self { return changes }
        return nil
    }

    var expenseBody: MedicalExpenseCreate? {
        if case .newExpense(_, let body, _) = self { return body }
        return nil
    }

    var expenseChange: [String: JSONValue]? {
        if case .expenseUpdate(_, _, let changes, _) = self { return changes }
        return nil
    }

    var medicationBody: SupplementCreate? {
        if case .newMedication(_, let body) = self { return body }
        return nil
    }

    var medicationChangeBody: [String: JSONValue]? {
        if case .medicationChange(_, _, let changes) = self { return changes }
        return nil
    }
}
