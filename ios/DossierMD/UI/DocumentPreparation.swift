import Foundation
import Observation

// Explicit document preparation. A review preview reads STORED extraction only;
// a document without it answers 409 `extraction_not_ready`, and the user prepares it with ONE
// explicit action (`POST …/reparse`), which queues one durable server job.
// TWIN: web lib/documentPreparation.ts + components/PrepareDocument.tsx ↔
// Android ui/DocumentPreparation.kt — copy byte-identical, exact status AND code match.

let EXTRACTION_NOT_READY_CODE = "extraction_not_ready"
let EXTRACTION_NOT_READY = "Text is not ready. Prepare this document to extract readings."
let PREPARE_DOCUMENT = "Prepare this document"
let DOCUMENT_PREPARING = "Preparing this document. You can come back when it is ready."
let PREPARE_FAILED = "Could not prepare this document. Try again."

enum PreparationState: Equatable, Sendable { case idle, submitting, queued, failed }

/// Exactly a 409 carrying `extraction_not_ready` — never a scan, private or other refusal.
func documentPreparationRequired(_ status: Int, _ code: String?) -> Bool {
    status == 409 && code == EXTRACTION_NOT_READY_CODE
}

/// The same decision over a thrown request error (DossierMD's own JSON refusal only).
func isExtractionNotReady(_ error: Error) -> Bool {
    guard let api = error as? ApiError, case let .http(status, body, _, _, _) = api.httpError,
          let data = body.data(using: .utf8),
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = object["detail"] as? [String: Any] else { return false }
    return documentPreparationRequired(status, detail["code"] as? String)
}

func preparationMessage(_ state: PreparationState, documentPending: Bool) -> String {
    if state == .queued || documentPending { return DOCUMENT_PREPARING }
    if state == .failed { return PREPARE_FAILED }
    return EXTRACTION_NOT_READY
}

/// The scope a preparation belongs to: session (local-PHI) generation + family + document.
func preparationKey(_ generation: UInt64, _ familyId: String, _ documentId: String) -> String {
    "\(generation)|\(familyId)|\(documentId)"
}

/// The ONE preparation action owner, reused by the document row and the review screen. A direct
/// foreground call — never queued, captured or replayed after reconnect — with a synchronous
/// double-tap guard and a scope fence: a late answer for another session/family/document
/// publishes nothing.
@MainActor @Observable
final class DocumentPreparationAction {
    private var stateKey: String?
    private var inFlightKey: String?
    private var stateValue: PreparationState = .idle

    func state(_ key: String) -> PreparationState { stateKey == key ? stateValue : .idle }

    /// `.queued`/`.failed` for the still-current scope, or nil when skipped or superseded.
    func prepare(
        _ key: String,
        currentKey: () -> String,
        call: () async throws -> Void
    ) async throws -> PreparationState? {
        if inFlightKey == key { return nil }
        inFlightKey = key
        stateKey = key
        stateValue = .submitting
        defer { if inFlightKey == key { inFlightKey = nil } }
        do {
            try await call()
            guard currentKey() == key else {
                if stateKey == key { stateValue = .idle }
                return nil
            }
            stateValue = .queued
            return .queued
        } catch is CancellationError {
            if stateKey == key { stateValue = .idle }
            throw CancellationError()
        } catch {
            guard currentKey() == key else { return nil }
            stateValue = .failed
            return .failed
        }
    }
}
