// Document review: the one explicit "Mark review complete" action and its copy.
// The server (app/api/documents.py update_document) accepts `extraction_reviewed: true` only with
// `review_version` equal to the document's current content version, and refuses otherwise with one
// of two 409 codes. The screen pins the version when the review opens, from a LIVE document read
// (never the offline vault), before its suggestions mount; saves and refetches never replace it.
// A suggestion response stamped with another version retires the action until the person
// refreshes. Nothing is queued offline or retried automatically.
// TWIN: web/src/lib/documentReview.ts ↔ ios/DossierMD/UI/DocumentReview.swift.
// Vectors: tests/fixtures/document_review_v1.json (the two 409 sentences are also pinned against
// the server by tests/test_document_review_copy.py).
package com.dossiermd.ui

import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DocumentUpdate

const val MARK_REVIEW_COMPLETE = "Mark review complete"
const val REVIEW_MARKED_COMPLETE = "Review marked complete"
const val PREVIOUSLY_REVIEWED = "Previously marked reviewed"
const val REOPEN_REVIEW = "Reopen review"
const val REFRESH_SUGGESTIONS = "Refresh suggestions"
/** The document page's refresh: re-reads the document metadata only, never a suggestion. */
const val REFRESH_REVIEW = "Refresh review"
const val REVIEW_HELPER = "This clears the review reminder; it does not save any more results."
const val REVIEW_CHANGED_MESSAGE = "This document changed. Refresh suggestions and review it again."
const val REVIEW_UPGRADE_MESSAGE = "Update the app, then mark review complete."
const val REVIEW_MARK_FAILED = "Couldn't mark review complete. Try again."
const val REVIEW_REOPEN_FAILED = "Couldn't reopen review. Try again."
const val PANEL_SAVED_REVIEW_OPEN = "Lab panel saved. Document review is still open."
const val PANEL_SAVED = "Lab panel saved."

const val REVIEW_CHANGED_CODE = "document_review_changed"
const val REVIEW_UPGRADE_CODE = "review_upgrade_required"

/** The version a review was opened at (null = unknown: never sent) and whether it was retired. */
data class ReviewPin(val version: Int?, val stale: Boolean = false) {
    companion object { val UNKNOWN = ReviewPin(null) }
}

/** The server marks review only on a parsed or skipped document. */
fun isReviewable(parseStatus: String?): Boolean = parseStatus == "parsed" || parseStatus == "skipped"

/** Pin from a fresh document read: its version only when it is reviewable and ≥ 1. */
fun pinReview(parseStatus: String?, version: Int?): ReviewPin =
    ReviewPin(version?.takeIf { isReviewable(parseStatus) && it >= 1 })

fun pinReview(doc: DocumentOut): ReviewPin = pinReview(doc.parse_status, doc.extraction_review_version)

/** A suggestion response's stamped version: a different one retires the pinned review. A missing
 *  stamp says nothing. */
fun observePreviewVersion(pin: ReviewPin, version: Int?): ReviewPin =
    if (version == null || pin.stale || version == pin.version) pin else pin.copy(stale = true)

/** The server said `document_review_changed`: the pin stays retired until a refresh re-pins. */
fun retireReview(pin: ReviewPin): ReviewPin = if (pin.stale) pin else pin.copy(stale = true)

/** The exact body "Mark review complete" sends, or null when nothing may be sent. */
fun completeReviewBody(pin: ReviewPin): DocumentUpdate? =
    pin.version?.takeIf { !pin.stale }?.let { DocumentUpdate(extraction_reviewed = true, review_version = it) }

/** "Reopen review" sends only this; no version is needed. */
fun reopenReviewBody(): DocumentUpdate = DocumentUpdate(extraction_reviewed = false)

/** Exact status + code pairs only; anything else is an ordinary failure. */
fun documentReviewRefusal(status: Int, code: String?): String? =
    if (status == 409 && (code == REVIEW_CHANGED_CODE || code == REVIEW_UPGRADE_CODE)) code else null

fun documentReviewRefusalMessage(refusal: String): String =
    if (refusal == REVIEW_CHANGED_CODE) REVIEW_CHANGED_MESSAGE else REVIEW_UPGRADE_MESSAGE

/** DossierMD's own JSON 409 review refusal on [error] (read from a body PEEK), else null. */
fun documentReviewRefusalOf(error: Throwable?): String? {
    val http = error as? retrofit2.HttpException ?: return null
    if (!com.dossiermd.data.offline.OfflinePolicy.isApiRejection(http, setOf(409))) return null
    return documentReviewRefusal(http.code(), httpDetailCode(http))
}

/** The status line for a stamped review: explicit → complete; any other stamp is a legacy mark
 *  that never claims a full review; no stamp → none. */
fun reviewStatusLabel(reviewedAt: String?, method: String?): String? = when {
    reviewedAt == null -> null
    method == "explicit" -> REVIEW_MARKED_COMPLETE
    else -> PREVIOUSLY_REVIEWED
}

/** A lab-panel save never changes review; say so while it is still open. */
fun panelSavedMessage(reviewedAt: String?): String = if (reviewedAt != null) PANEL_SAVED else PANEL_SAVED_REVIEW_OPEN
