package com.dossiermd.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DocumentUpdate
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch

/**
 * The ONE document-review control: "Mark review complete" with the version the review was
 * opened at, "Reopen review", and the two 409 refusals in the server's words. Stateless: the host
 * owns the pin (one login, family and document), the live reads and the write; this section only
 * renders and reports taps. Nothing is queued offline or retried automatically.
 * TWIN: web components/DocumentReviewSection.tsx ↔ iOS UI/DocumentReviewSection.swift; logic in
 * [DocumentReview.kt].
 */
@Composable
internal fun DocumentReviewSection(
    /** The latest server-confirmed metadata (its stamp is the status shown). */
    document: DocumentOut,
    /** null until the host has pinned this review from a live read. */
    pin: ReviewPin?,
    /** A writer: viewers see the status, never an action. */
    editable: Boolean,
    /** Suggestions or the pin read are still loading: completion and refresh wait for them. */
    settling: Boolean,
    /** A review write is on the wire. */
    busy: Boolean,
    message: String?,
    onRefresh: () -> Unit,
    onMark: (DocumentUpdate) -> Unit,
    onReopen: () -> Unit,
    /** "Refresh suggestions" on the extraction screen; "Refresh review" where no preview runs. */
    refreshLabel: String = REFRESH_SUGGESTIONS,
) {
    val status = reviewStatusLabel(document.extraction_reviewed_at, document.reviewMethod)
    val stale = pin?.stale == true
    // A pin read that did not land leaves the version unknown: offer the same re-read.
    val needsRefresh = stale || (pin == null && !settling)
    val body = pin?.let(::completeReviewBody)
    SectionCard(title = "Review") {
        status?.let {
            Text(it, fontWeight = FontWeight.Medium,
                modifier = Modifier.testTag("document.review.status").semantics { liveRegion = LiveRegionMode.Polite })
        }
        if (stale) {
            Text(REVIEW_CHANGED_MESSAGE, color = MaterialTheme.colorScheme.error,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
        if (needsRefresh) {
            OutlinedButton(onClick = onRefresh, enabled = !settling,
                modifier = Modifier.fillMaxWidth().testTag("document.review.refresh")) { Text(refreshLabel) }
        }
        if (editable) {
            if (status != null) {
                OutlinedButton(onClick = onReopen, enabled = !busy,
                    modifier = Modifier.fillMaxWidth().testTag("document.review.reopen")) { Text(REOPEN_REVIEW) }
            } else {
                MutedText(REVIEW_HELPER)
                Button(onClick = { body?.let(onMark) }, enabled = body != null && !settling && !busy,
                    modifier = Modifier.fillMaxWidth().testTag("document.review.mark")) { Text(MARK_REVIEW_COMPLETE) }
            }
        }
        message?.let {
            Text(it, color = MaterialTheme.colorScheme.error,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
    }
}

/**
 * The review of ONE login/family/document: the version pinned from a LIVE document read
 * (rawApi: never the offline vault), the one bounded write (rawApi: never queued, never retried)
 * and its refusals. Both hosts use it — ExtractSection and [MetadataDocumentReview] — so the
 * action exists wherever metadata says parsed/skipped: with zero suggestions, a preview error, a
 * denied extraction, or no extraction at all (a document excluded from processing, or one whose
 * scan gate is not open). TWIN: web ParseDocumentPage review pin ↔ iOS DocumentReviewModel.
 */
internal class DocumentReviewState(
    private val repo: com.dossiermd.data.DossierMDRepository,
    private val fid: String,
    private val documentId: String,
) {
    /** The latest server-confirmed metadata this review read or wrote. */
    var doc by mutableStateOf<DocumentOut?>(null)
    var pin by mutableStateOf<ReviewPin?>(null)
    var busy by mutableStateOf(false)
    var message by mutableStateOf<String?>(null)
    /** The pin read is in flight (true until the first one settles, so nothing flashes). */
    var reading by mutableStateOf(true)

    /** A suggestion response's stamped version: a different one retires the pin. */
    fun observe(version: Int?) { pin = pin?.let { observePreviewVersion(it, version) } }

    /** Start a new pinned review from a LIVE read. A read that fails leaves the version unknown,
     *  which never sends; [accept] drops an answer for a retired host. */
    suspend fun repin(owner: FeatureReadOwner, parseStatus: String?, accept: () -> Boolean) {
        pin = null
        message = null
        if (!isReviewable(parseStatus)) { reading = false; return }
        reading = true
        try {
            val live = runCatching {
                kotlinx.coroutines.withTimeoutOrNull(com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS) {
                    owner.read { repo.rawApi.document(fid, documentId) }
                }
            }
            owner.assertCurrent()
            currentCoroutineContext().ensureActive()
            if (!accept()) return
            live.getOrNull()?.takeIf { it.id == documentId }?.let { doc = it; pin = pinReview(it) }
        } finally {
            reading = false
        }
    }

    /** "Mark review complete" / "Reopen review": one bounded PATCH. Only a success changes the
     *  shown state; `document_review_changed` retires the pin until a refresh re-pins. */
    fun send(scope: CoroutineScope, owner: FeatureReadOwner, body: DocumentUpdate, accept: () -> Boolean) {
        if (busy || !owner.allowed) return
        val reopening = body.extraction_reviewed == false
        busy = true
        message = null
        scope.launch {
            // Bounded like every form write: a server that never answers must not hold the button.
            val outcome = try {
                owner.assertWritable()
                val answer = kotlinx.coroutines.withTimeoutOrNull(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    owner.read { repo.rawApi.updateDocument(fid, documentId, body) }
                }
                if (answer != null) Result.success(answer) else Result.failure(IllegalStateException("No answer"))
            } catch (cancelled: CancellationException) {
                busy = false
                throw cancelled
            } catch (failure: Exception) {
                Result.failure(failure)
            }
            busy = false
            if (!accept() || !owner.allowed) return@launch
            outcome
                .onSuccess { doc = it }
                .onFailure { failure ->
                    val refusal = documentReviewRefusalOf(failure)
                    if (refusal == REVIEW_CHANGED_CODE) pin = pin?.let(::retireReview)
                    else message = refusal?.let(::documentReviewRefusalMessage)
                        ?: if (reopening) REVIEW_REOPEN_FAILED else REVIEW_MARK_FAILED
                }
        }
    }
}

/**
 * The review where no suggestions load: the document detail (with automatic extraction on or
 * off), a document excluded from processing (the server marks it "skipped") or one whose scan
 * gate is not open. Metadata alone pins it, "Refresh review" re-reads only the document, and no
 * extraction request is ever sent. TWIN: web components/DocumentReviewSection.tsx
 * MetadataDocumentReview ↔ iOS MetadataDocumentReview.
 */
@Composable
internal fun MetadataDocumentReview(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    fid: String,
    doc: DocumentOut,
    editable: Boolean,
) {
    val owner = rememberFeatureReadOwner(session, listOf("documents"), doc.id, live = true)
    val scope = rememberCoroutineScope()
    val review = remember(fid, doc.id) { DocumentReviewState(repo, fid, doc.id) }
    var refresh by remember(fid, doc.id) { mutableIntStateOf(0) }
    var active by remember(fid, doc.id) { mutableStateOf(true) }
    DisposableEffect(fid, doc.id) { onDispose { active = false } }
    LaunchedEffect(fid, doc.id, refresh) { review.repin(owner, (review.doc ?: doc).parse_status) { active } }
    val shown = review.doc ?: doc
    if (!isReviewable(shown.parse_status)) return
    DocumentReviewSection(
        document = shown,
        pin = review.pin,
        editable = editable,
        settling = review.reading,
        busy = review.busy,
        message = review.message,
        onRefresh = { if (!review.reading) refresh++ },
        onMark = { if (editable) review.send(scope, owner, it) { active } },
        onReopen = { if (editable) review.send(scope, owner, reopenReviewBody()) { active } },
        refreshLabel = REFRESH_REVIEW,
    )
}
