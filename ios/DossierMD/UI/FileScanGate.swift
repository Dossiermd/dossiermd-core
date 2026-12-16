import Foundation

// Port of android ui/FileScanGate.kt — screen helpers for the background malware scan.
// The shared copy and the status predicates live in the twin file FileScan.swift;
// this file is the iOS decision layer on top of them, Foundation-only so it is unit-tested without
// a screen. The SwiftUI halves (polling, the gated modifier, the tag) are in FileScanGateViews.swift.

/// What a document's open / preview / download / share / re-parse controls may do.
enum ScanGate {
    /// Server will serve it.
    case OPEN
    /// Pending, but this device holds the uploader's bytes: open those locally.
    case LOCAL
    /// Pending, no local bytes: controls disabled, [SCAN_PENDING_HINT] is the stated reason.
    case CHECKING
    /// Blocked (or an unknown status): controls hidden, [SCAN_BLOCKED_LABEL] tag shows.
    case REMOVED
}

func scanGate(_ status: String?, _ hasLocalCopy: Bool) -> ScanGate {
    if isFileServable(status) { return .OPEN }
    if status == "pending" { return hasLocalCopy ? .LOCAL : .CHECKING }
    return .REMOVED
}

/// A missing original (metadata-only import) is final: controls hidden, never "checking".
func scanGateFor(_ doc: DocumentOut) -> ScanGate {
    if !doc.file_available { return .REMOVED }
    return scanGate(doc.scan_status, doc.scan_status == "pending" && PendingUploads.shared.get(doc.id) != nil)
}

/// The reason a gated control states. Nil when the file is servable.
/// A removed gate for a missing original (`fileAvailable` false) states that, not the
/// security-check copy. Twin: Android ui/FileScanGate.kt scanGateHint.
func scanGateHint(_ gate: ScanGate, fileAvailable: Bool = true) -> String? {
    switch gate {
    case .OPEN, .LOCAL: return nil
    case .CHECKING: return SCAN_PENDING_HINT
    case .REMOVED: return fileAvailable ? SCAN_BLOCKED_HINT : FILE_UNAVAILABLE_ERROR
    }
}

/// Whether the picked file's bytes are exactly what the server stored, so they may be kept as the
/// uploader's local copy. Twin of web `keepsLocalCopy` (and Android's): a single file (not a .zip
/// by name or by an `application/zip` content type, which expands), no password (the stored bytes
/// are the decrypted ones), and the stored filename equals the picked one (otherwise the server
/// transformed or renamed it).
func keepsLocalCopy(
    _ pickedName: String, _ stored: [DocumentOut], passwordSent: Bool, contentType: String? = nil
) -> Bool {
    if passwordSent || stored.count != 1 { return false }
    if pickedName.lowercased().hasSuffix(".zip") || contentType == "application/zip" { return false }
    let first = stored[0]
    return first.scan_status == "pending" && first.filename == pickedName
}

/// A collection carries no scan status of its own: it is "checking" while any slice is pending.
/// A missing original (`file_available` false) counts as blocked — left out, never pending.
/// Twins: web lib/fileScan.ts ↔ Android ui/FileScanGate.kt, same vectors.
func collectionScanStatus(_ slices: [DocumentOut]) -> String? {
    let statuses = slices.map { $0.file_available ? $0.scan_status : "blocked" }
    if statuses.contains(where: { $0 == "pending" }) { return "pending" }
    if statuses.contains(where: { isFileServable($0) }) { return "clean" }
    if !statuses.isEmpty && statuses.allSatisfy({ $0 == "blocked" }) { return "blocked" }
    return nil
}

/// Drop the local copy of every document the server now reports as no longer pending.
func evictScanned(_ docs: [DocumentOut]) {
    for doc in docs where doc.scan_status != "pending" { PendingUploads.shared.evict(doc.id) }
}

/// The re-load cadence behind `scanPolling` (Android `ScanPolling`): the clock runs from the moment
/// something is first pending, and elapsed time is the sum of the waits, so it needs no wall clock.
/// [next] answers the wait before the next re-load, or nil once [scanPollDelayMs] says stop.
struct ScanPollClock {
    private(set) var elapsedMs: Int64 = 0

    mutating func next() -> Int64? {
        guard let wait = scanPollDelayMs(elapsedMs) else { return nil }
        elapsedMs += wait
        return wait
    }
}

/// Whether replacing a member photo should bump the avatar's refetch key. A photo the server
/// answered "pending" must NOT: the avatar would re-create on the old (clean) status while the
/// member reload is in flight, evict the local copy just stored and ask /photo, which 409s.
func bumpsPhotoVersion(_ uploadAnswerStatus: String?, _ currentStatus: String? = nil) -> Bool {
    // Already pending: the avatar is on its local-copy branch, so a re-key just re-reads the new bytes.
    uploadAnswerStatus != "pending" || currentStatus == "pending"
}

/// The copy for a failed file fetch: the mapped scan sentence on an exact 409 `file_scan_pending` /
/// 410 `file_blocked`, else the caller's own [fallback] (never a status line, never a raw body).
func scanFailureMessage(_ e: Error, _ fallback: String) -> String {
    guard let api = e as? ApiError, api.status == 409 || api.status == 410 else { return fallback }
    return scanErrorMessage(api.status, api.detail) ?? fallback
}

/// The copy for a failed document read: unreachable (a transport failure, 5xx, an appliance's
/// non-JSON 401/403) keeps the existing offline sentence, then the exact scan 409/410 sentence, else
/// the caller's [fallback]. Twin of Android `readFailureMessage`.
func readFailureMessage(_ e: Error, _ fallback: String) -> String {
    // A busy/unavailable foreground lane is not "can't reach DossierMD".
    if let busy = foregroundRetryMessage(e) { return busy }
    if let later = readRetryLaterMessage(e) { return later }
    return OfflinePolicy.isUnreachable(e) ? LoadState<Void>.timedOutMessage : scanFailureMessage(e, fallback)
}

/// An attachment download's own budget refusal — 429, or a JSON 503 `resource_busy` —
/// is a "try again" in the server's words, never "can't reach DossierMD" or "this is gone".
/// Nil otherwise. Twin of Android `readRetryLaterMessage` (ui/FileScanGate.kt).
func readRetryLaterMessage(_ e: Error) -> String? {
    guard let api = e as? ApiError else { return nil }
    guard api.status == 429 || (api.status == 503 && api.structuredDetail?["code"] as? String == "resource_busy") else { return nil }
    guard OfflinePolicy.isApiRejection(e, statusCodes: [429, 503]) else { return nil }
    let message = api.detail?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    return message.isEmpty ? nil : message
}
