import Foundation

// TWIN: Android ui/FormWriteState.kt ↔ web/src/lib/useFormWrite.ts.
let KEYED_WRITE_UNKNOWN = "We couldn't confirm whether this was saved. Your details are still here."
let KEYED_WRITE_EXPIRED = "This attempt is too old to retry safely. Check your saved history before starting a new entry."
let KEYED_WRITE_SPENT = "This attempt can't be retried. Check your saved history before starting a new entry."
/// The server's 409 `event_moved`: the event now has another date, so its answer was not taken.
/// TWIN: web lib/useFormWrite.ts / Android ui/FormWriteState.kt `EVENT_MOVED`
/// (tests/fixtures/event_moved_v1.json).
let EVENT_MOVED = "This event has moved to another date, so nothing was saved. Refresh to see it."
func isEventMoved(_ failure: Error?) -> Bool { conflictCode(failure) == "event_moved" }
struct WriteOwner: Equatable, Sendable {
    let epoch: Int?
    let userId: String
    let familyId: String
    let subjectId: String
    let endpoint: String
}
struct WriteUploadPart: Equatable, Sendable {
    let fieldName: String
    let filename: String
    let contentType: String
    let bytes: Data
}
struct WriteUpload: Equatable, Sendable { let parts: [WriteUploadPart] }
struct WriteSnapshot: Equatable, Sendable {
    let owner: WriteOwner
    let bodyJson: String
    let key: String
    let capturedAtEpochMs: Int64
    let upload: WriteUpload?
    /// A reading whose time is this phone's clock, not one typed in (`logMeasurement(takenNow:)`).
    let takenNow: Bool
    init(owner: WriteOwner, bodyJson: String, key: String, capturedAtEpochMs: Int64, upload: WriteUpload? = nil, takenNow: Bool = false) {
        self.owner = owner; self.bodyJson = bodyJson; self.key = key
        self.capturedAtEpochMs = capturedAtEpochMs; self.upload = upload; self.takenNow = takenNow
    }
}
extension WriteSnapshot {
    /// The frozen request body as its DTO, for a typed queue wrapper. The wrapper still sends
    /// `bodyJson` verbatim (CaptureIdentity), so decoding never re-derives the request.
    /// TWIN: Android ui/FormWriteState.kt WriteSnapshot.decoded.
    func decoded<T: Decodable>(_ type: T.Type = T.self) throws -> T {
        try JSONDecoder().decode(T.self, from: Data(bodyJson.utf8))
    }
}
enum WritePhase { case EDITING, SUBMITTING, CONFIRMED, QUEUED, FAILED, UNKNOWN, PARKED }

/// A definite refusal that stored nothing: a client gate that never sent (another upload holds the
/// one upload claim), or DossierMD's own JSON answer refusing the input (``isDefiniteRefusal(_:)``:
/// a file it could not read, too large or of the wrong type, a password prompt, a policy or rate
/// limit). Correctable under the same key — nothing was stored — and its message is the form's
/// error. TWIN: Android ui/FormWriteState.kt LocalWriteRefusal / web
/// lib/useFormWrite.ts LocalWriteRefusal.
struct LocalWriteRefusal: Error, Equatable { let message: String }

/// A definite refusal of only PART of an attempt whose other part IS stored (a routine copy saved
/// while DossierMD refused to delete the original). FAILED but locked — never correctable, never
/// spent — so Retry resends the frozen attempt: the stored part replays and the refused part runs
/// again. Its message is the form's error. TWIN: web lib/useFormWrite.ts / Android
/// ui/FormWriteState.kt `PartialWriteRefusal`.
struct PartialWriteRefusal: Error, Equatable { let message: String }

/// DossierMD's JSON refusals that store nothing and leave the input correctable. 401 (sign-in),
/// 404/409 (a spent key) and any non-JSON answer are excluded. TWIN: Android
/// `DEFINITE_REFUSAL_STATUSES` (ui/FormWriteState.kt) / web `DEFINITE_REFUSAL_STATUSES`.
let DEFINITE_REFUSAL_STATUSES: Set<Int> = [400, 403, 413, 415, 422, 429]
func isDefiniteRefusal(_ error: Error?) -> Bool {
    OfflinePolicy.isApiRejection(error, statusCodes: DEFINITE_REFUSAL_STATUSES)
}

/// An upload's definite refusals: ``isDefiniteRefusal(_:)``, and DossierMD's own JSON 503 from the
/// document parser's admission lane (`parser_busy` / `parser_unavailable`), which the server answers
/// before it stores anything. TWIN: web lib/useFormWrite.ts / Android ui/FormWriteState.kt
/// `isDefiniteUploadRefusal`.
func isDefiniteUploadRefusal(_ error: Error?) -> Bool {
    if isDefiniteRefusal(error) { return true }
    guard let error, let retry = foregroundRetryFromError(error, Date().timeIntervalSince1970) else { return false }
    return retry.code == "parser_busy" || retry.code == "parser_unavailable"
}
struct FormWriteResult {
    let outcome: QuickLogOutcome?
    let error: Error?
    /// The form's own sentence for a failure that has no better words ("Could not save this provider.
    /// Your details are still here."). TWIN: Android `FormWriteState.run(message, …)`.
    var fallback: String? = nil
    /// The form's own reading of a definite refusal, given the error and `fallback` (the lab panel
    /// names each refused field). TWIN: Android `FormWriteState(failureMessage = …)`.
    var failureMessage: ((Error, String) -> String)? = nil
}

/// Typed overload of the same bounded runner; classification happens before display mapping.
func runFormWrite(snapshot: WriteSnapshot, deadline: TimeInterval? = nil, failure: String? = nil,
    failureMessage: ((Error, String) -> String)? = nil,
    _ write: @escaping @Sendable (WriteSnapshot) async throws -> QuickLogOutcome) async -> FormWriteResult {
    do {
        let outcome = try await boundedFormWrite(deadline: deadline ?? (snapshot.upload == nil ? OfflinePolicy.formWriteDeadline : OfflinePolicy.longRequestDeadline)) {
            try await CaptureIdentity.$idempotencyKey.withValue(snapshot.key) {
                try await CaptureIdentity.$capturedAtEpochMs.withValue(snapshot.capturedAtEpochMs) {
                    try await CaptureIdentity.$ownerGeneration.withValue(snapshot.owner.epoch) {
                        try await CaptureIdentity.$frozenBodyJson.withValue(snapshot.bodyJson) {
                            try await CaptureIdentity.$userId.withValue(snapshot.owner.userId) {
                                try await CaptureIdentity.$familyId.withValue(snapshot.owner.familyId) {
                                    try await CaptureIdentity.$endpoint.withValue(snapshot.owner.endpoint) { try await write(snapshot) }
                                }
                            }
                        }
                    }
                }
            }
        }
        return FormWriteResult(outcome: outcome, error: nil)
    } catch { return FormWriteResult(outcome: nil, error: error, fallback: failure, failureMessage: failureMessage) }
}

/// The one measurement submit adapter, used by every canonical editor launcher.
/// [idempotencyKey] is the runner's key, passed explicitly at the call inside `runFormWrite`; a key
/// that contradicts the frozen snapshot's is refused before any capture or HTTP.
// TWIN: Android AddMeasurementDialog's keyed repository adapter.
func submitMeasurement(_ repo: DossierMDRepository, _ snapshot: WriteSnapshot, idempotencyKey: String? = nil) async throws -> QuickLogOutcome {
    if let idempotencyKey, idempotencyKey != snapshot.key { throw CancellationError() }
    return try await CaptureIdentity.$idempotencyKey.withValue(snapshot.key) {
        try await CaptureIdentity.$capturedAtEpochMs.withValue(snapshot.capturedAtEpochMs) {
            try await CaptureIdentity.$ownerGeneration.withValue(snapshot.owner.epoch) {
                let body = try JSONDecoder().decode(MeasurementCreate.self, from: Data(snapshot.bodyJson.utf8))
                return try await repo.logMeasurement(snapshot.owner.familyId, body, frozenBodyJson: snapshot.bodyJson, confirmOffline: false, idempotencyKey: snapshot.key, takenNow: snapshot.takenNow)
            }
        }
    }
}

// The ONE form-write primitive every iOS create/edit sheet goes through, with
// its deadline. Foundation only, so it is unit-tested without a view
// (DossierMDTests/WriteSubmitTests.swift). Twin: Android ui/FormWriteState.kt.

/// What a form write says when it hits its deadline. The client gave up on the request, not the
/// server: it may still commit, so this must not read as "that failed".
// TWIN: Android ui/FormWriteState.kt UNCONFIRMED_WRITE_MESSAGE
let UNCONFIRMED_WRITE_MESSAGE = "DossierMD didn't answer in time, so we can't tell whether this went through. Check before trying again."

/// A refusal before dispatch is definite; a transport drop, deadline or 5xx can hide a
/// committed write. Classify the error, never the sentence selected for the form.
// TWIN: Android ui/ReportsScreen.kt passwordWriteOutcomeUnknown
// ↔ web/src/lib/writeOutcome.ts outcomeUnknown.
func formWriteOutcomeUnknown(_ error: Error) -> Bool {
    if authRetry(error) != nil { return false }
    if error is KnownOfflineError || error is LocalWriteRefusal || error is ChangeNotSaved { return false }
    if let api = error as? ApiError { return api.status >= 500 }
    return true
}

/// One write from the polled screens (Prepare, Delete, Request, Grant, Decline), bounded by
/// `OfflinePolicy.formWriteDeadline`. URLSession's own timeout is per-read inactivity (the resource
/// timeout is 7 days), so a link that trickles bytes held "Requesting…" or a disabled Prepare for
/// as long as it stayed up. One that has not answered by [deadline] throws `URLError(.timedOut)`:
/// the client gave up, not the server, so each caller re-reads its list either way — that list is
/// what says whether the write landed.
// TWIN: Android ui/FormWriteState.kt FormWriteState.run (the form-write branch).
func boundedFormWrite<T: Sendable>(
    deadline: TimeInterval = OfflinePolicy.formWriteDeadline,
    _ write: @escaping @Sendable () async throws -> T
) async throws -> T {
    guard let value = try await OfflinePolicy.withDeadline(deadline, write) else {
        throw URLError(.timedOut)
    }
    return value
}

/// The line a failed form write shows. A write the client stopped waiting for (its deadline, or
/// the caller cancelled) is UNCONFIRMED, never "failed"; everything else goes through
/// ``friendlyWriteError(_:_:)``.
func formWriteFailureMessage(_ error: Error, _ fallback: String) -> String {
    if error is CancellationError || (error as? URLError)?.code == .timedOut { return UNCONFIRMED_WRITE_MESSAGE }
    return friendlyWriteError(error, fallback)
}

/// ONE keyed form write, bounded like Android `FormWriteState.run`.
///
/// It returns nil when the write landed, otherwise the line to show; the caller calls
/// `submit.end(result)` and closes only on nil. A result the caller needs (an invitation's token,
/// an applied intent) is published from inside [write] with `await MainActor.run { … }`.
/// `onFailure` receives the bounded write's typed error on MainActor before it becomes display copy.
/// `failureMessage` defaults to the shared mapper; lab forms supply their safe-copy twin.
/// Twin: Android ui/FormWriteState.kt FormWriteState.run.
func runFormWrite(
    key: String,
    failure: String,
    deadline: TimeInterval = OfflinePolicy.formWriteDeadline,
    onFailure: (@MainActor @Sendable (Error) -> Void)? = nil,
    failureMessage: @Sendable (Error, String) -> String = { formWriteFailureMessage($0, $1) },
    _ write: @escaping @Sendable (_ key: String) async throws -> Void
) async -> String? {
    do {
        try await boundedFormWrite(deadline: deadline) { try await write(key) }
        return nil
    } catch {
        // Classify a typed refusal before it becomes display copy, after the bounded write settles.
        await onFailure?(error)
        return failureMessage(error, failure)
    }
}

/// Where a new record's or supplement's "Keep private" lands once the unit's `default_private`
/// read settles. The user's own choice always wins (a late answer must not flip a toggle they just
/// set), and a read that failed or was abandoned changes nothing: the toggle keeps what it shows.
func keepPrivateAfterSeed(_ outcome: ReadOutcome<Bool>, current: Bool, touched: Bool) -> Bool {
    if touched { return current }
    if case let .loaded(value) = outcome { return value }
    return current
}

// Online forms use the same snapshot/runner as quick logs; they never enter the offline queue.
/// The owner's userId has ONE source: the signed-in session's user (`repo.sessionUserId`), never the
/// vault scope (absent until it appears mid-session). A host's `userId:` is used only before any
/// session was adopted (a bare test repository), so every owner of one session is identical.
func formWriteOwner(_ repo: DossierMDRepository, _ familyId: String, _ subjectId: String, _ endpoint: String, userId: String? = nil) -> WriteOwner {
    WriteOwner(epoch: repo.tokens.formEpoch(),
        userId: repo.sessionUserId ?? userId ?? "", familyId: familyId,
        subjectId: subjectId, endpoint: endpoint)
}

/// The one text of a body that is frozen in a snapshot or kept in the offline queue. Sorted keys:
/// Foundation's key order is not stable between encodings, and a retry compares its body with the
/// frozen one byte for byte.
func captureBodyJson<B: Encodable>(_ body: B) throws -> String {
    let encoder = JSONEncoder()
    encoder.outputFormatting = .sortedKeys
    return String(decoding: try encoder.encode(body), as: UTF8.self)
}

func formWriteSnapshot<B: Encodable>(_ body: B, owner: WriteOwner, submit: CreateSubmit) throws -> WriteSnapshot {
    return WriteSnapshot(owner: owner, bodyJson: try captureBodyJson(body),
        key: submit.snapshot?.key ?? submit.key,
        capturedAtEpochMs: submit.snapshot?.capturedAtEpochMs ?? RetryClock.system.wallMs())
}

/// Same login (an app lock does not end it), the signed-in user (the one userId source) and, when the vault scope
/// exists, the same family.
func formWriteCurrent(_ snapshot: WriteSnapshot, repo: DossierMDRepository) -> Bool {
    repo.tokens.formEpoch() == snapshot.owner.epoch &&
        (repo.sessionUserId.map { $0 == snapshot.owner.userId } ?? true) &&
        (repo.offlineScope().map { $0.family == snapshot.owner.familyId } ?? true)
}

/// Callback-based canonical editors decode their snapshot for absolute/local callbacks; creates
/// forward these original JSON bytes to the frozen API overload.
func formWriteBody<B: Encodable>(_ body: B) throws -> String {
    if let frozen = CaptureIdentity.frozenBodyJson { return frozen }
    return try captureBodyJson(body)
}

/// Callback hosts must check the captured session before publishing their returned receipt.
func formWriteCheckCurrent(_ repo: DossierMDRepository) throws {
    guard !Task.isCancelled,
          repo.tokens.formEpoch() == CaptureIdentity.ownerGeneration,
          repo.sessionUserId.map({ $0 == CaptureIdentity.userId }) ?? true,
          repo.offlineScope().map({ $0.family == CaptureIdentity.familyId }) ?? true
    else { throw CancellationError() }
}

// MARK: - Edit attempt key

/// One edit Save as sent: its `Idempotency-Key` and the exact JSON body it carried.
struct EditAttempt: Equatable, Sendable {
    let key: String
    let body: String
}

/// The key for an edit sheet's Save. Edit sheets do not freeze a failed attempt (the person may
/// keep editing after an error), so a key names ONE exact body: `pending`, the attempt whose answer
/// was lost, is reused only when `body` is identical to what it sent; any other body gets a fresh
/// key. The caller holds the result while the sheet is open, clears it on success or on DossierMD's
/// own refusal (`outcomeUnknown` false), and keeps it after an unknown outcome so an unchanged Save
/// replays it instead of recording a supply count twice.
/// Bodies compare byte for byte (UTF-8), as on web and Android: Swift's `==` on String treats
/// canonically equivalent text as equal, and two such bodies are still two different requests.
/// TWIN: web/src/lib/idempotency.ts editAttemptKey ↔ Android ui/FormWriteState.kt editAttemptKey.
func editAttemptKey(_ pending: EditAttempt?, _ body: String, mint: () -> String = { UUID().uuidString }) -> EditAttempt {
    if let pending, pending.body.utf8.elementsEqual(body.utf8) { return pending }
    return EditAttempt(key: mint(), body: body)
}

/// The key of a "Save to my foods / supplements" catalogue parent for the next save:
/// - a definitively REFUSED parent filed nothing: a new key (refused wins over everything);
/// - a CONFIRMED parent is kept ONLY for the same entry attempt (`entryKey == priorEntryKey`, a Retry
///   or correction of that entry): its item exists, so that entry never files a second row. Any new
///   entry (Park → "Start a new entry", another item) gets a new key and a new parent POST;
/// - an unconfirmed parent's key is reused ONLY for a byte-identical body (`.sortedKeys` JSON): a
///   retry or a Start new of the same item replays it; an edited body mints a new key, since a
///   reused key would make the server replay the OLD item and drop the edit silently.
/// TWIN: web lib/catalogParent.ts / Android ui/WriteDialogs.kt nextCatalogParentKey.
func nextCatalogParentKey<B: Encodable>(priorKey: String?, priorBody: B?, priorRefused: Bool, priorConfirmed: Bool = false,
                                        priorEntryKey: String? = nil, body: B, entryKey: String? = nil,
                                        mint: () -> String = { UUID().uuidString }) -> String {
    guard let priorKey, !priorRefused else { return mint() }
    if priorConfirmed { return entryKey != nil && entryKey == priorEntryKey ? priorKey : mint() }
    let encoder = JSONEncoder()
    encoder.outputFormatting = .sortedKeys
    guard let priorBody, let before = try? encoder.encode(priorBody), let after = try? encoder.encode(body), before == after
    else { return mint() }
    return priorKey
}
