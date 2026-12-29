import Foundation

// The Inbox copy + small logic every client shares.
// Twins: web/src/lib/inbox.ts ↔ android ui/Inbox.kt ↔ this file — change all three together.
// Definitions + vectors are pinned in web inbox.test.ts ↔ android TwinLogicTest.kt ↔
// TwinLogicTests.swift (the Inbox XCTest cases require macOS validation).

/// TWIN: web/src/lib/inbox.ts ↔ Android ui/Inbox.kt.
let PRIVATE_PROPOSALS_NOTE = "A private item doesn't add appointments to the calendar. Add one yourself if you need it."

let INBOX_DAY_MS: Int64 = 86_400_000

/// TWIN: web/src/lib/inbox.ts ATTACHMENTS_UNSCANNED_NOTE ↔ Android ui/Inbox.kt.
let attachmentsUnscannedNote = "This server doesn't check attachments for viruses. Only open files you were expecting."

/// Whole days until an item is deleted: max(0, ceil((expiresAtMs − nowMs) / day)).
func deletesInDays(_ expiresAtMs: Int64, _ nowMs: Int64) -> Int {
    let diff = expiresAtMs - nowMs
    if diff <= 0 { return 0 }
    return Int((diff + INBOX_DAY_MS - 1) / INBOX_DAY_MS)
}

func deletesInLabel(_ days: Int) -> String {
    if days <= 0 { return "Deletes today" }
    if days == 1 { return "Deletes tomorrow" }
    return "Deletes in \(days) days"
}

/// The list section an item belongs to. Anything not ready/held/failed reads as "processing".
func inboxSection(_ status: String) -> String {
    switch status {
    case "policy_paused": return "paused"
    case "ready", "held", "failed": return status
    default: return "processing"
    }
}

let SECTION_ORDER: [String] = ["ready", "held", "failed", "paused", "processing"]

/// A section's heading; an unknown key reads raw.
func sectionLabel(_ section: String) -> String {
    switch section {
    case "ready": return "Ready to file"
    case "held": return "From an unknown sender"
    case "failed": return "Couldn't read"
    case "paused": return "Processing paused"
    case "processing": return "Reading…"
    default: return section
    }
}

/// The "lab values found" chip; nil when there is nothing to say.
func labHintLabel(_ n: Int) -> String? {
    if n <= 0 { return nil }
    return n == 1 ? "About 1 lab value found" : "About \(n) lab values found"
}

/// Why a part was left out; nil reads "Left out", an unknown reason reads raw (twin convention).
func dropReasonLabel(_ reason: String?) -> String {
    switch reason {
    case "logo": return "Logo or signature image"
    case "tracking_pixel": return "Tracking image"
    case "signature": return "Email signature file"
    case "vcard": return "Contact card"
    case "too_many_parts": return "Too many attachments"
    case "infected": return "Blocked by the virus check"
    case "blocked_type": return "Blocked: this file type can run code"
    case "blocked_container": return "Blocked: it may contain files that run code"
    case "unscanned": return "Couldn't be checked for viruses"
    default: return reason ?? "Left out"
    }
}

func proposalKindLabel(_ kind: String) -> String {
    switch kind {
    case "new": return "New appointment"
    case "reschedule": return "Changed appointment"
    case "cancel": return "Cancelled appointment"
    case "cancel_series": return "Cancelled repeating appointment"
    default: return kind
    }
}

/// TWIN: web/src/lib/inbox.ts ↔ Android ui/Inbox.kt ↔ this file.
func proposalZoneNote(_ tz: String?, _ accountTz: String?) -> String? {
    guard let tz, let accountTz,
          !tz.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
          !accountTz.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
          tz != accountTz else { return nil }
    return zoneCity(tz) + " time"
}

private func zoneCity(_ tz: String) -> String {
    tz.components(separatedBy: "/").last!.replacingOccurrences(of: "_", with: " ")
}

/// The editor's switch that gives a reminder without a zone the account's.
/// TWIN: web/src/lib/zoneNote.ts ↔ Android ui/Inbox.kt.
func adoptZoneLabel(_ accountTz: String) -> String { "Use \(zoneCity(accountTz)) time" }

/// The dose schedule editor's line under that switch: it moves the whole family's reminders.
/// TWIN: web/src/lib/zoneNote.ts ↔ Android ui/Inbox.kt.
func adoptZoneHint(_ accountTz: String) -> String {
    "Everyone's reminders for this will come at these times in \(zoneCity(accountTz)). "
        + "After you save, check which of today's doses are marked as taken."
}

/// The "N forwarded emails to file" line; nil when nothing is waiting.
func homeInboxLine(_ n: Int) -> String? {
    if n <= 0 { return nil }
    return n == 1 ? "1 forwarded email to file" : "\(n) forwarded emails to file"
}

/// The note shown on a held item; nil for a trusted (or unclassified) one.
func trustNote(_ trust: String?, _ fromAddress: String?) -> String? {
    switch trust {
    case "unknown":
        return "From an unknown sender. We haven't opened it."
    case "unverified":
        let blank = fromAddress?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true
        let who = blank ? "this sender" : fromAddress!
        return "We couldn't confirm this came from \(who). Only accept it if you expected it."
    default:
        return nil
    }
}

/// Items waiting on the user — ready + held + failed (never processing). Drives the menu badge and
/// the Documents banner.
func inboxAttentionCount(_ c: InboxCountsOut?) -> Int {
    guard let c else { return 0 }
    return c.ready + c.held + c.failed + c.paused
}

/// A count badge's text alternative (VoiceOver) — "3 waiting".
func waitingLabel(_ n: Int) -> String { "\(n) waiting" }

/// An item's title: its subject, else the sender, else a neutral name.
func inboxItemTitle(subject: String?, from: String?) -> String {
    if let subject, !subject.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return subject }
    if let from, !from.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return from }
    return "Forwarded email"
}

/// Bell + OS notification title for the two Email-in kinds; nil for any other kind.
func inboxNotificationTitle(_ kind: String) -> String? {
    switch kind {
    case "inbox": return "A forwarded email is ready to file"
    case "inbox_held": return "An email from an unknown sender is waiting"
    default: return nil
    }
}

/// The choices an appointment proposal offers, default first. `matched` = a match_event_id.
func proposalActions(kind: String, matched: Bool) -> [String] {
    switch kind {
    case "reschedule": return matched ? ["update", "add", "skip"] : ["add", "skip"]
    case "cancel": return matched ? ["cancel", "skip"] : ["skip"]
    case "cancel_series": return matched ? ["cancel_series", "cancel", "skip"] : ["skip"]
    // A new date for a series whose last visit was cancelled: a rebooked visit, or the open one moved.
    case "new": return matched ? ["add", "update", "skip"] : ["add", "skip"]
    default: return ["add", "skip"]
    }
}

/// What a proposal starts on. A cancellation with nothing to cancel is skipped.
func defaultProposalAction(kind: String, matched: Bool) -> String {
    proposalActions(kind: kind, matched: matched)[0]
}

/// What a proposal will do now: the user's choice while the proposal still offers it, else the
/// default. The server matches again on every read.
func currentProposalAction(_ p: InboxProposalOut, _ chosen: String?) -> String {
    let offered = proposalActions(kind: p.kind, matched: p.match_event_id != nil)
    return chosen.flatMap { offered.contains($0) ? $0 : nil } ?? offered[0]
}

/// An action's chip label; an unknown action reads raw.
func proposalActionLabel(_ action: String, kind: String, matched: Bool) -> String {
    switch action {
    case "add": return kind == "reschedule" && matched ? "Add as new" : "Add to calendar"
    case "update": return "Update this event"
    case "cancel": return kind == "cancel_series" ? "Cancel only this visit" : "Cancel this event"
    case "cancel_series": return "Cancel the whole series"
    case "skip": return "Skip"
    default: return action
    }
}

/// The chip beside a trusted sender in Settings → Email in.
func trustedSenderChip(origin: String, confirmed: Bool) -> String {
    if origin == "accepted" { return "Added from Inbox" }
    return confirmed ? "Confirmed" : "Pending"
}

/// Twin: Android ui/Inbox.kt. Discard includes queued/processing mail; terminal items cannot mutate.
func canDiscardInboxItem(_ status: String?, editable: Bool) -> Bool {
    editable && ["received", "processing", "policy_paused", "ready", "held", "failed"].contains(status ?? "")
}

/// TWIN: Android ui/InboxScreen.kt ↔ web components/inbox/InboxItemView.tsx.
/// Only the two API scan refusals establish that filing stopped before any mutation.
func inboxScanRefusalMessage(_ error: Error) -> String? {
    guard let api = error as? ApiError,
          api.status == 503 || api.status == 422,
          api.contentType?.range(of: "json", options: .caseInsensitive) != nil,
          let detail = api.detail else { return nil } // Reuse ApiService's JSON detail decoder.
    guard (api.status == 503 && detail == "malware_scanner_unavailable") ||
        (api.status == 422 && detail.hasPrefix("malware_detected")) else { return nil }
    // Map only the validated detail; other JSON fields cannot choose the malware copy.
    return friendlyWriteError(ApiError.http(status: api.status, body: detail, contentType: nil, requestId: nil, retryAfterSeconds: nil), detail)
}

/// Preview reads retain canonical scan refusals from the API; other failures keep the retry copy.
func inboxPreviewFailureMessage(_ error: Error) -> String {
    let fallback = "Couldn't load a preview — retry or open the file below."
    // The attachment budget's 429 / 503 resource_busy is a "try again" in the server's words.
    return inboxScanRefusalMessage(error) ?? readRetryLaterMessage(error) ?? fallback
}


/// TWIN: Android ui/Inbox.kt draftFor ↔ web lib/inbox.ts proposalDraft.
func draftFor(_ p: InboxProposalOut, memberId: String, edit: EventCreate?) -> EventCreate {
    // Keep proposal wall-clock fields: filing retains its zone, so never convert here.
    var draft = edit ?? EventCreate(member_id: memberId, scheduled_for: p.date,
                                   scheduled_time: p.time, title: p.title ?? p.clinician ?? "", location: p.location)
    draft.member_id = memberId
    return draft
}

// TWIN: web/src/lib/inbox.ts ↔ Android ui/Inbox.kt; pinned by EmailInConsentTests / ui.EmailInSettingsTest.
let EMAIL_IN_CONSENT_LABEL = "I agree to this US processing of emails I choose to forward, including health information."
let EMAIL_IN_SELF_HOSTED_CONSENT_LABEL = "I agree to the email processing described above, including health information."
let EMAIL_IN_ENABLE_LABEL = "Agree and turn on Email-in"
let EMAIL_IN_NOT_NOW = "Not now"
let EMAIL_IN_PAUSED_NOTE = "Email-in is paused until you review the current email-processing policy. Your existing Inbox items are still available."
let EMAIL_IN_PROCESSING_PAUSED_NOTE = "Email-in processing is paused. Your existing Inbox items are still available."
let EMAIL_IN_FORWARDING_CHANGED_NOTE = "Your forwarding address has changed. Update any forwarding rules to use your new address."
let EMAIL_IN_UNAVAILABLE_NOTE = "Email-in receiving is unavailable on this deployment. Your existing Inbox items are still available."
let EMAIL_IN_SENDERS_NOTE = "Confirmed and accepted senders can be processed automatically when sender checks pass. Other emails wait for your approval."
let EMAIL_IN_SETUP_OFF_NOTE = "Turn on Email-in to get your forwarding address, then add the address you will forward from."

func canSubmitProcessorConsent(version: String?, fingerprint: String?, setupAvailable: Bool, agreed: Bool, busy: Bool) -> Bool {
    guard let version, !version.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
          let fingerprint, fingerprint.count == 64,
          fingerprint.allSatisfy({ "0123456789abcdef".contains($0) }) else { return false }
    return setupAvailable && agreed && !busy
}

func processorConsentAction(
    action: String, version: String?, fingerprint: String?, previousAddressId: String?,
    setupAvailable: Bool, agreed: Bool, busy: Bool
) -> InboundAddressAction? {
    guard ["enable", "rotate"].contains(action),
          canSubmitProcessorConsent(version: version, fingerprint: fingerprint, setupAvailable: setupAvailable, agreed: agreed, busy: busy),
          let version, let fingerprint else { return nil }
    if action == "rotate" && (previousAddressId?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true) { return nil }
    return InboundAddressAction(action: action,
                                processor_consent: InboundProcessorConsent(accepted: true, version: version, fingerprint: fingerprint),
                                previous_address_id: action == "rotate" ? previousAddressId : nil)
}

func trustedSenderExplanation(origin: String, confirmed: Bool, address: String) -> String {
    if origin == "accepted" { return "You chose to accept this sender. Emails can be processed automatically when sender checks pass." }
    if confirmed { return "Emails from this confirmed address can be processed automatically when sender checks pass." }
    return "Check \(address) for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval."
}

// TWIN: web/src/lib/inbox.ts ↔ Android ui/Inbox.kt — "Add to your records".
// Copy is verbatim on every client.
let RECORDS_HEADING = "Add to your records"
let RECORDS_HINT = "Anything you add is saved when you file."
let RECORDS_ADD = "Add"
let PRIVATE_RECORDS_NOTE = "Private items are filed as documents only."
let LINKED_FILE_LABEL = "Linked file"
let EMAIL_FILE_LABEL = "This email"
let NO_FILE_LABEL = "No file"
/// Client-only sentinel for an explicit "No file" choice; the wire sends null.
let NO_FILE = "none"

/// The record kinds; the raw values are the wire strings of `InboxItemDetailOut.can_add`.
enum RecordKind: String, Hashable {
    case appointment, claim, expense, medication
}

enum RecordOp: String, Hashable {
    case create, update
}

struct RecordMenuItem: Hashable {
    let kind: RecordKind
    let op: RecordOp
    let label: String
}

private let RECORD_MENU: [RecordMenuItem] = [
    RecordMenuItem(kind: .appointment, op: .create, label: "New appointment"),
    RecordMenuItem(kind: .claim, op: .create, label: "New insurance claim"),
    RecordMenuItem(kind: .claim, op: .update, label: "Update an insurance claim"),
    RecordMenuItem(kind: .expense, op: .create, label: "New expense"),
    RecordMenuItem(kind: .expense, op: .update, label: "Update an expense"),
    RecordMenuItem(kind: .medication, op: .create, label: "New medication"),
    RecordMenuItem(kind: .medication, op: .update, label: "Change a medication"),
]

/// The Add menu: what the server advertises (`can_add`) AND the client's composed flag.
func recordMenuItems(_ canAdd: [String], _ flagOn: (RecordKind) -> Bool) -> [RecordMenuItem] {
    RECORD_MENU.filter { item in
        canAdd.contains(item.kind.rawValue) && (item.kind == .appointment || flagOn(item.kind))
    }
}

func recordDraftTitle(_ kind: RecordKind, _ op: RecordOp) -> String {
    switch kind {
    case .appointment:
        return "New appointment"
    case .claim:
        return op == .create ? "New insurance claim" : "Insurance claim update"
    case .expense:
        return op == .create ? "New expense" : "Expense update"
    case .medication:
        return op == .create ? "New medication" : "Medication change"
    }
}

func draftEditLabel(_ title: String) -> String { "Edit \(title)" }
func draftRemoveLabel(_ title: String) -> String { "Remove \(title)" }

/// The update pickers' copy: claim, expense or medication (an appointment has no picker).
func pickerTitle(_ kind: RecordKind) -> String {
    kind == .claim ? "Which claim?" : kind == .expense ? "Which expense?" : "Which medication?"
}

/// Shown on an update card whose record isn't the "File to" person's — or, for a claim or an
/// expense, the family's. The server would refuse the whole filing (409).
let RECORD_OTHER_PERSON = "That record is for someone else."
/// On an update, no new file keeps the record's current link.
let KEEP_FILE_LABEL = "Keep current file"
/// The server's 422 for an update that sets nothing and links no file, verbatim (a
/// client↔server twin, like "Nothing to file"): such an update card says so before File.
let NOTHING_TO_CHANGE = "Nothing to change"
/// The filing's own Keep private decides for everything in it, so a private medication can't be
/// changed from the Inbox: "Which medication?" leaves those out and says so.
let PRIVATE_MEDICATIONS_NOTE = "Private medications aren't listed. Change them from Medications."

func pickerNoun(_ kind: RecordKind) -> String {
    kind == .claim ? "claims" : kind == .expense ? "expenses" : "medications"
}

func pickerEmpty(_ kind: RecordKind, _ name: String) -> String {
    "No \(pickerNoun(kind)) for \(name)."
}

/// May an update of a record owned by `targetMemberId` be filed to `memberId`?
func updateTargetFits(_ kind: RecordKind, _ targetMemberId: String?, _ memberId: String) -> Bool {
    targetMemberId == memberId || (kind != .medication && targetMemberId == nil)
}

/// The Linked file select's no-new-file option.
func noFileLabel(_ isUpdate: Bool, _ hasCurrentFile: Bool) -> String {
    isUpdate && hasCurrentFile ? KEEP_FILE_LABEL : NO_FILE_LABEL
}

/// The first included attachment, else the email when kept, else no file.
func defaultLinkedFile(_ keepEmail: Bool, _ includedAttachmentIds: [String]) -> String? {
    includedAttachmentIds.first ?? (keepEmail ? "email" : nil)
}

/// The file a claim/expense draft links once the user's choice is checked against what is
/// actually being filed — a stale choice falls back to the default, never goes on the wire.
func effectiveLinkedFile(_ choice: String?, _ keepEmail: Bool, _ includedAttachmentIds: [String]) -> String? {
    if choice == NO_FILE { return nil }
    if choice == "email" && keepEmail { return "email" }
    if let choice, choice != "email", includedAttachmentIds.contains(choice) { return choice }
    return defaultLinkedFile(keepEmail, includedAttachmentIds)
}

/// Keys an update never sends: the server sets the person and the document, and the
/// filing's own Keep private decides for everything in it.
private let UNCHANGEABLE_KEYS: Set<String> = ["member_id", "document_id", "exclude_from_processing"]

/// What an update sends — each field of `body` (the update editor's body as wire JSON, exactly
/// the fields that editor manages) that differs from `record` (the picked target as fetched when it
/// was picked). A cleared field stays an explicit `.null`, so it reaches the wire and clears; nothing
/// the person left alone is sent back over a newer edit.
func changedFields(_ record: [String: JSONValue], _ body: [String: JSONValue]) -> [String: JSONValue] {
    var out: [String: JSONValue] = [:]
    for (key, value) in body where !UNCHANGEABLE_KEYS.contains(key) && !same(value, record[key]) {
        out[key] = value
    }
    return out
}

/// Equal as the server reads them: missing, null and "" alike; numbers by value (240 = 240.0);
/// strings exactly; arrays in order; objects key by key over both sides' keys.
private func same(_ a: JSONValue?, _ b: JSONValue?) -> Bool {
    switch (blankToNull(a), blankToNull(b)) {
    case (nil, nil): return true
    case (nil, _), (_, nil): return false
    case let (.number(x)?, .number(y)?): return x == y
    case let (.string(x)?, .string(y)?): return x == y
    case let (.bool(x)?, .bool(y)?): return x == y
    case let (.array(x)?, .array(y)?): return x.count == y.count && zip(x, y).allSatisfy { same($0, $1) }
    case let (.object(x)?, .object(y)?): return Set(x.keys).union(y.keys).allSatisfy { same(x[$0], y[$0]) }
    default: return false
    }
}

private func blankToNull(_ v: JSONValue?) -> JSONValue? {
    switch v {
    case .none, .some(.null), .some(.string("")): return nil
    default: return v
    }
}

/// An update the server would refuse with NOTHING_TO_CHANGE — it sets no field and links no
/// file. `linkedFile` is what the request would send in `file` for it (effectiveLinkedFile); a
/// medication never links one.
func changesNothing(_ kind: RecordKind, _ changes: [String: JSONValue], _ linkedFile: String?) -> Bool {
    changes.isEmpty && (kind == .medication || linkedFile == nil)
}

/// A record confirmed in its canonical editor, saved only when the email is filed.
/// TWIN: web lib/inbox.ts `RecordDraft` (a union on kind + op) ↔ Android ui/Inbox.kt
/// `RecordDraft` (same case names). An update keeps the record it changes as `target`: it supplies
/// the id and reopens the editor; and its `changes` — only what the person changed (`changedFields`:
/// `claimChanges`, `expenseChanges`, `medicationChanges`), a cleared field as an explicit `.null`.
/// `file` is a claim's or expense's linked-file choice (nil = the default, NO_FILE = none), checked
/// by effectiveLinkedFile when the request is built.
enum RecordDraft: Hashable, Identifiable {
    case newAppointment(key: String, body: InboxFileNewAppointment)
    case newClaim(key: String, body: InsuranceClaimCreate, file: String? = nil)
    case claimUpdate(key: String, target: InsuranceClaimOut, changes: [String: JSONValue], file: String? = nil)
    case newExpense(key: String, body: MedicalExpenseCreate, file: String? = nil)
    case expenseUpdate(key: String, target: MedicalExpenseOut, changes: [String: JSONValue], file: String? = nil)
    case newMedication(key: String, body: SupplementCreate)
    case medicationChange(key: String, target: SupplementOut, changes: [String: JSONValue])

    var id: String { key }

    var key: String {
        switch self {
        case .newAppointment(let key, _), .newClaim(let key, _, _), .claimUpdate(let key, _, _, _),
             .newExpense(let key, _, _), .expenseUpdate(let key, _, _, _),
             .newMedication(let key, _), .medicationChange(let key, _, _):
            return key
        }
    }

    var kind: RecordKind {
        switch self {
        case .newAppointment: return .appointment
        case .newClaim, .claimUpdate: return .claim
        case .newExpense, .expenseUpdate: return .expense
        case .newMedication, .medicationChange: return .medication
        }
    }

    var op: RecordOp {
        switch self {
        case .newAppointment, .newClaim, .newExpense, .newMedication: return .create
        case .claimUpdate, .expenseUpdate, .medicationChange: return .update
        }
    }

    /// A claim's or expense's linked-file choice; nil for the other kinds.
    var file: String? {
        switch self {
        case .newClaim(_, _, let file), .claimUpdate(_, _, _, let file),
             .newExpense(_, _, let file), .expenseUpdate(_, _, _, let file):
            return file
        case .newAppointment, .newMedication, .medicationChange:
            return nil
        }
    }

    /// This claim or expense draft with `choice` as its linked file; any other draft is unchanged.
    func withFile(_ choice: String) -> RecordDraft {
        switch self {
        case .newClaim(let key, let body, _):
            return .newClaim(key: key, body: body, file: choice)
        case .claimUpdate(let key, let target, let changes, _):
            return .claimUpdate(key: key, target: target, changes: changes, file: choice)
        case .newExpense(let key, let body, _):
            return .newExpense(key: key, body: body, file: choice)
        case .expenseUpdate(let key, let target, let changes, _):
            return .expenseUpdate(key: key, target: target, changes: changes, file: choice)
        case .newAppointment, .newMedication, .medicationChange:
            return self
        }
    }

    /// Whether the record an update changes links a file already — which "no new file" keeps.
    /// Twin: Android ui/Inbox.kt `RecordDraft.hasCurrentFile`.
    var hasCurrentFile: Bool {
        switch self {
        case .claimUpdate(_, let target, _, _): return !(target.document_id ?? "").isEmpty
        case .expenseUpdate(_, let target, _, _): return !(target.document_id ?? "").isEmpty
        default: return false
        }
    }
}

/// May this draft be filed to `memberId`? A new record is made for whoever is picked at filing;
/// an update must still fit its record's person (`updateTargetFits`). A declared twin, pinned on
/// the same vectors in TwinLogicTests ↔ web inbox.test.ts ↔ Android TwinLogicTest: web
/// `lib/inbox.ts` `draftFits` ↔ Android ui/Inbox.kt `draftFits`.
func draftFits(_ d: RecordDraft, _ memberId: String) -> Bool {
    switch d {
    case .claimUpdate(_, let target, _, _): return updateTargetFits(d.kind, target.member_id, memberId)
    case .expenseUpdate(_, let target, _, _): return updateTargetFits(d.kind, target.member_id, memberId)
    case .medicationChange(_, let target, _): return updateTargetFits(d.kind, target.member_id, memberId)
    case .newAppointment, .newClaim, .newExpense, .newMedication: return true
    }
}

/// The file the request would link for this draft: a claim's or expense's effectiveLinkedFile
/// against what is being filed; nothing for any other kind. Twin: Android ui/Inbox.kt `linkedFileFor`.
func linkedFileFor(_ d: RecordDraft, _ keepEmail: Bool, _ includedAttachmentIds: [String]) -> String? {
    d.kind == .claim || d.kind == .expense ? effectiveLinkedFile(d.file, keepEmail, includedAttachmentIds) : nil
}

/// `changesNothing` for a draft: an update that sets nothing and links nothing (`linkedFile`, from
/// `linkedFileFor`). A new record always has something to file. Twin: Android ui/Inbox.kt.
func draftChangesNothing(_ d: RecordDraft, _ linkedFile: String?) -> Bool {
    switch d {
    case .claimUpdate(_, _, let changes, _): return changesNothing(d.kind, changes, linkedFile)
    case .expenseUpdate(_, _, let changes, _): return changesNothing(d.kind, changes, linkedFile)
    case .medicationChange(_, _, let changes): return changesNothing(d.kind, changes, nil)
    case .newAppointment, .newClaim, .newExpense, .newMedication: return false
    }
}

/// Whether this draft can be filed as it stands: an update must still fit the "File to" person
/// and change something, or the server refuses the whole filing. File is held until every
/// draft can — unless the filing is private, which sends none. Twin: Android ui/Inbox.kt.
func draftCanBeFiled(_ d: RecordDraft, _ memberId: String, _ linkedFile: String?) -> Bool {
    draftFits(d, memberId) && !draftChangesNothing(d, linkedFile)
}

/// `record` as wire JSON, as this client holds it: what an update's change set is computed against
/// (`changedFields`). A field it holds as nil is left out, which `changedFields` reads as null.
/// Twin: Android ui/Inbox.kt `recordJson`.
func recordJson<T: Encodable>(_ record: T) -> [String: JSONValue] {
    guard let data = try? JSONEncoder().encode(record),
          let tree = try? JSONDecoder().decode([String: JSONValue].self, from: data) else { return [:] }
    return tree
}

/// A claim update's change set — the claim editor's body (`claimUpdateBody`: exactly the fields
/// it manages) against the claim as it was picked. Twin: Android ui/Inbox.kt `claimChanges`.
func claimChanges(_ target: InsuranceClaimOut, _ body: InsuranceClaimCreate) -> [String: JSONValue] {
    changedFields(recordJson(target), claimUpdateBody(body))
}

/// An expense update's change set (`expenseUpdateBody` against the picked expense). Twin: Android.
func expenseChanges(_ target: MedicalExpenseOut, _ body: MedicalExpenseCreate) -> [String: JSONValue] {
    changedFields(recordJson(target), expenseUpdateBody(body))
}

/// A medication change's set — the edit dialog's PATCH (`supplementEditUpdate`, its own encoder
/// writing the explicit-null clears) against the medication as that dialog opens it
/// (`supplementAsEdited`). `reminder_days_before` is not the dialog's to change (it always sends 0),
/// so it is no part of the Inbox's body; the Medications page keeps sending it. A changed schedule
/// also carries the body's `timing` whenever it differs from the STORED one. The dialog moves a
/// pre-schedule time of day ("bedtime") onto dose 1 and sends no `timing` of its own, so without it a
/// dose 1 set to "No label" leaves "bedtime" stored: every summary says "At bedtime" again, and the
/// card reopens with it back on dose 1.
/// Twins: Android ui/Inbox.kt `medicationChanges`, web components/inbox/RecordDrafts.tsx.
func medicationChanges(_ target: SupplementOut, _ update: SupplementUpdate) -> [String: JSONValue] {
    var body = recordJson(update)
    body["reminder_days_before"] = nil
    var changes = changedFields(supplementAsEdited(target, today()), body)
    let timing = body["timing"]
    if changes["schedule"] != nil, !same(timing, recordJson(target)["timing"]) {
        changes["timing"] = timing ?? .null
    }
    return changes
}

/// "Which medication?" lists `memberId`'s own active medications that aren't private: a
/// filing's Keep private decides for everything in it, so a private one can't change from here.
/// Twin: Android ui/Inbox.kt `pickableMedications`.
func pickableMedications(_ all: [SupplementOut], _ memberId: String) -> [SupplementOut] {
    all.filter { theirs($0, memberId) && !$0.exclude_from_processing }
}

/// Whether "Which medication?" left one of `memberId`'s medications out for being private — the
/// picker then says so (PRIVATE_MEDICATIONS_NOTE). Twin: Android ui/Inbox.kt.
func privateMedicationsLeftOut(_ all: [SupplementOut], _ memberId: String) -> Bool {
    all.contains { theirs($0, memberId) && $0.exclude_from_processing }
}

private func theirs(_ s: SupplementOut, _ memberId: String) -> Bool {
    s.active && s.kind == "medication" && updateTargetFits(.medication, s.member_id, memberId)
}
