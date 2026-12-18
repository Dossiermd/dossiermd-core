import Foundation

// Document review: the one explicit "Mark review complete" action and its copy.
// The server (app/api/documents.py update_document) accepts `extraction_reviewed: true` only with
// `review_version` equal to the document's current content version, and refuses otherwise with one
// of two 409 codes. The screen pins the version when the review opens, from a LIVE document read
// (never the offline vault), before its suggestions mount; saves and refetches never replace it.
// A suggestion response stamped with another version retires the action until the person
// refreshes. Nothing is queued offline or retried automatically.
// TWIN: web/src/lib/documentReview.ts ↔ android/app/src/main/java/com/dossiermd/ui/DocumentReview.kt.
// Vectors: tests/fixtures/document_review_v1.json (the two 409 sentences are also pinned against
// the server by tests/test_document_review_copy.py).

let MARK_REVIEW_COMPLETE = "Mark review complete"
let REVIEW_MARKED_COMPLETE = "Review marked complete"
let PREVIOUSLY_REVIEWED = "Previously marked reviewed"
let REOPEN_REVIEW = "Reopen review"
let REFRESH_SUGGESTIONS = "Refresh suggestions"
/// The document page's refresh: re-reads the document metadata only, never a suggestion.
let REFRESH_REVIEW = "Refresh review"
let REVIEW_HELPER = "This clears the review reminder; it does not save any more results."
let REVIEW_CHANGED_MESSAGE = "This document changed. Refresh suggestions and review it again."
let REVIEW_UPGRADE_MESSAGE = "Update the app, then mark review complete."
let REVIEW_MARK_FAILED = "Couldn't mark review complete. Try again."
let REVIEW_REOPEN_FAILED = "Couldn't reopen review. Try again."
let PANEL_SAVED_REVIEW_OPEN = "Lab panel saved. Document review is still open."
let PANEL_SAVED = "Lab panel saved."

let REVIEW_CHANGED_CODE = "document_review_changed"
let REVIEW_UPGRADE_CODE = "review_upgrade_required"

/// The version a review was opened at (nil = unknown: never sent) and whether it was retired.
struct ReviewPin: Equatable {
    var version: Int?
    var stale: Bool = false
}

/// The server marks review only on a parsed or skipped document.
func isReviewable(_ parseStatus: String?) -> Bool { parseStatus == "parsed" || parseStatus == "skipped" }

/// Pin from a fresh document read: its version only when it is reviewable and ≥ 1.
func pinReview(parseStatus: String?, version: Int?) -> ReviewPin {
    guard isReviewable(parseStatus), let version, version >= 1 else { return ReviewPin(version: nil) }
    return ReviewPin(version: version)
}

func pinReview(_ doc: DocumentOut) -> ReviewPin {
    pinReview(parseStatus: doc.parse_status, version: doc.extraction_review_version)
}

/// A suggestion response's stamped version: a different one retires the pinned review. A missing
/// stamp says nothing.
func observePreviewVersion(_ pin: ReviewPin, _ version: Int?) -> ReviewPin {
    guard let version, !pin.stale, version != pin.version else { return pin }
    return ReviewPin(version: pin.version, stale: true)
}

/// The server said `document_review_changed`: the pin stays retired until a refresh re-pins.
func retireReview(_ pin: ReviewPin) -> ReviewPin { ReviewPin(version: pin.version, stale: true) }

/// The exact body "Mark review complete" sends, or nil when nothing may be sent.
func completeReviewBody(_ pin: ReviewPin) -> DocumentUpdate? {
    guard let version = pin.version, !pin.stale else { return nil }
    return DocumentUpdate(extraction_reviewed: true, review_version: version)
}

/// "Reopen review" sends only this; no version is needed.
func reopenReviewBody() -> DocumentUpdate { DocumentUpdate(extraction_reviewed: false) }

/// Exact status + code pairs only; anything else is an ordinary failure.
func documentReviewRefusal(_ status: Int, _ code: String?) -> String? {
    guard status == 409, let code, code == REVIEW_CHANGED_CODE || code == REVIEW_UPGRADE_CODE else { return nil }
    return code
}

func documentReviewRefusalMessage(_ refusal: String) -> String {
    refusal == REVIEW_CHANGED_CODE ? REVIEW_CHANGED_MESSAGE : REVIEW_UPGRADE_MESSAGE
}

/// DossierMD's own JSON 409 review refusal on `error`, else nil.
func documentReviewRefusalOf(_ error: Error?) -> String? {
    guard let api = (error as? ApiError)?.httpError,
          OfflinePolicy.isApiRejection(api, statusCodes: [409]) else { return nil }
    return documentReviewRefusal(api.status, api.structuredDetail?["code"] as? String)
}

/// The status line for a stamped review: explicit → complete; any other stamp is a legacy mark
/// that never claims a full review; no stamp → none.
func reviewStatusLabel(reviewedAt: String?, method: String?) -> String? {
    guard reviewedAt != nil else { return nil }
    return method == "explicit" ? REVIEW_MARKED_COMPLETE : PREVIOUSLY_REVIEWED
}

/// A lab-panel save never changes review; say so while it is still open.
func panelSavedMessage(reviewedAt: String?) -> String { reviewedAt != nil ? PANEL_SAVED : PANEL_SAVED_REVIEW_OPEN }
