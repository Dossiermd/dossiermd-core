package com.dossiermd.ui

import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ReportPreviewOut
import com.dossiermd.data.ReportPreviewRequest
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.peekErrorDetail
import com.google.gson.JsonElement
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

// The report review state. TWIN: web/src/lib/reportReview.ts ↔ iOS
// UI/ReportReview.swift; copy and refusal vectors pinned by tests/fixtures/report_review_v1.json.
// The receipt (`preview.review_token`) lives ONLY in this in-memory state: never prefs, vault,
// queue, saved state or a URL. `invalidateReview` drops it.

/** The canonical copy (byte-identical on web, Android and iOS). */
object ReportReviewCopy {
    const val REVIEW_HEADING = "Review what your doctor will see"
    const val REVIEW_ACTION = "Review what your doctor will see"
    const val SECTIONS_HEADING = "Sections to include"
    const val SENSITIVE_GROUP = "Only include these if you want to share them."
    const val UNSUPPORTED_DOMAINS = "Journal entries and sexual-activity logs are not included in reports."
    const val HEREDITARY_ACK =
        "I understand this includes health information about relatives. Their names are hidden, but their relationship may identify them."
    const val LIVE_LINK_WARNING =
        "This link shows the selected sections as they change until it expires. Anyone with the link and password can open it. Revoking it stops future access; it cannot remove copies already saved."
    const val EMPTY_REPORT = "No data in these sections"
    const val REVIEW_REQUIRED = "Review this report before sharing. Update the app if you cannot see a review step."
    const val REPORT_CHANGED = "This report changed. Review it again before sharing."
    const val WEB_RENDERER_HOLD = "A complete preview is not available here yet. You can still manage existing links."
    const val NATIVE_RENDERER_HOLD =
        "Use the web app to review and share this report. You can still manage existing links here."
    const val VIEWER_RENDERER_HOLD =
        "A complete preview is not available here yet. Edit the sections to print a report without documents."
    const val LEGACY_LINK_REVIEW = "Review this link’s sections"
    const val EDIT_SECTIONS = "Edit sections"
    const val CONTINUE = "Continue"
    const val REVIEW_AGAIN = "Review again"
    const val EXCLUDED_HEADING = "Not included"
    const val LABEL_FIELD = "Label (optional)"
    const val LABEL_HINT = "Don't include health details in the label."
}

/** Staged renderer boundary: the native report body is partial until row 3, so no
 *  native consumer may finish a review (mint, reviewed template save, resume or print). */
const val NATIVE_RENDERER_COMPLETE = false

enum class ReviewRefusalKind { REVIEW_REQUIRED, REPORT_CHANGED }

/** A 409 review refusal, by its `detail.code` only; anything else keeps its existing handling. */
fun reviewRefusalOf(status: Int, detail: JsonElement?): ReviewRefusalKind? {
    if (status != 409 || detail == null || !detail.isJsonObject) return null
    val code = detail.asJsonObject.get("code")
        ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
    return when (code) {
        "report_review_required" -> ReviewRefusalKind.REVIEW_REQUIRED
        "report_changed" -> ReviewRefusalKind.REPORT_CHANGED
        else -> null
    }
}

/** The review refusal of a failed request, read from a buffered copy of its body. */
fun reviewRefusalOf(error: Throwable): ReviewRefusalKind? =
    (error as? retrofit2.HttpException)?.let { reviewRefusalOf(it.code(), peekErrorDetail(it)) }

fun reviewRefusalMessage(kind: ReviewRefusalKind): String = when (kind) {
    ReviewRefusalKind.REVIEW_REQUIRED -> ReportReviewCopy.REVIEW_REQUIRED
    ReviewRefusalKind.REPORT_CHANGED -> ReportReviewCopy.REPORT_CHANGED
}

/** Everything a receipt is bound to, as the client sees it. Any change invalidates a review.
 *  [owner] = session generation + user id; [format] = the account display context. */
data class ReviewScope(
    val owner: String,
    val familyId: String,
    val memberId: String,
    val sections: List<String>,
    val windowDays: Int?,
    val conditionIds: Set<String>,
    val hubRef: String?,
    val expiresInDays: Int,
    val format: String,
)

enum class ReviewPhase { SELECTION, REVIEW, DELIVERY }

data class ReportReviewState(
    val scope: ReviewScope? = null,
    val generation: Int = 0,
    val preview: ReportPreviewOut? = null,
    val acknowledgedHereditary: Boolean = false,
    val phase: ReviewPhase = ReviewPhase.SELECTION,
)

/** Drop the preview, receipt and acknowledgment; any in-flight preview is now stale. */
fun invalidateReview(state: ReportReviewState): ReportReviewState =
    state.copy(generation = state.generation + 1, preview = null, acknowledgedHereditary = false, phase = ReviewPhase.SELECTION)

/** Begin a review of [scope]; the returned generation is what the preview must match. */
fun startReview(state: ReportReviewState, scope: ReviewScope): ReportReviewState =
    ReportReviewState(scope, state.generation + 1, null, false, ReviewPhase.REVIEW)

/** Apply a preview only to the scope and generation it was requested for. */
fun applyPreview(state: ReportReviewState, scope: ReviewScope, generation: Int, preview: ReportPreviewOut): ReportReviewState =
    if (state.phase != ReviewPhase.REVIEW || generation != state.generation || state.scope != scope) state
    else state.copy(preview = preview)

/** The scope on screen changed: a review of another scope is no longer valid. */
fun changeReviewScope(state: ReportReviewState, scope: ReviewScope): ReportReviewState =
    if (state.scope == null || state.scope == scope) state else invalidateReview(state).copy(scope = scope)

fun acknowledgeHereditary(state: ReportReviewState, on: Boolean): ReportReviewState =
    if (state.preview != null) state.copy(acknowledgedHereditary = on) else state

fun reviewNeedsAcknowledgment(state: ReportReviewState): Boolean =
    state.preview?.report?.hereditary?.isNotEmpty() == true

/** Review → delivery: a landed preview, and the relatives warning ticked when it applies. */
fun canContinueReview(state: ReportReviewState): Boolean =
    state.phase == ReviewPhase.REVIEW && state.preview != null &&
        (!reviewNeedsAcknowledgment(state) || state.acknowledgedHereditary)

fun continueReview(state: ReportReviewState): ReportReviewState =
    if (canContinueReview(state)) state.copy(phase = ReviewPhase.DELIVERY) else state

/** The receipt a final action may send, or null. */
fun currentReviewToken(state: ReportReviewState): String? =
    if (state.phase != ReviewPhase.SELECTION) state.preview?.review_token?.takeIf { it.isNotBlank() } else null

/** A final action is allowed only from delivery AND only when this surface renders everything. */
fun canFinishReview(state: ReportReviewState, rendererComplete: Boolean): Boolean =
    state.phase == ReviewPhase.DELIVERY && state.preview != null && rendererComplete &&
        (!reviewNeedsAcknowledgment(state) || state.acknowledgedHereditary)

/** What the preview POSTs: exactly the scope (a hub review sends no ordinary section). */
fun reviewPreviewRequest(scope: ReviewScope): ReportPreviewRequest = ReportPreviewRequest(
    sections = if (scope.hubRef != null) emptyList() else scope.sections,
    condition_ids = if (scope.hubRef != null) emptyList() else scope.conditionIds.toList(),
    expires_in_days = scope.expiresInDays,
    window_days = scope.windowDays,
    hub_ref = scope.hubRef,
)

/** The session owner a receipt is bound to: the TokenStore session generation + the user. */
internal fun reviewOwnerNow(repo: DossierMDRepository, userId: String): String =
    "${repo.tokens.sessionBoundary.value}|$userId"

@Composable
internal fun reviewOwner(repo: DossierMDRepository, userId: String): String {
    val boundary by repo.tokens.sessionBoundary.collectAsState()
    return "$boundary|$userId"
}

/** The account display context the reviewer saw (country, styles, timezone). */
internal fun reviewFormat(context: FormatContext = DateFormatPrefs.context): String =
    "${context.country}|${context.dateStyle}|${context.timeStyle}|${context.timezone}"

/**
 * The ONE review state holder per consumer (person share dialog, hub share, Reports builder).
 * The preview is a bounded online POST (never queued or vaulted); a response is applied only to
 * the scope, generation AND session owner it was asked for. A 409 is a form state, never a
 * session end.
 */
class ReportReviewModel internal constructor(
    private val scope: CoroutineScope,
    private val ownerNow: () -> String,
    private val send: suspend (ReviewScope, ReportPreviewRequest) -> ReportPreviewOut,
) {
    var state by mutableStateOf(ReportReviewState())
        private set
    var refusal by mutableStateOf<ReviewRefusalKind?>(null)
        private set
    var failure by mutableStateOf<String?>(null)
        private set
    val loading get() = state.phase == ReviewPhase.REVIEW && state.preview == null && failure == null
    val active get() = state.phase != ReviewPhase.SELECTION || refusal != null
    val token get() = currentReviewToken(state)

    fun start(target: ReviewScope) {
        refusal = null
        failure = null
        state = startReview(state, target)
        val generation = state.generation
        scope.launch {
            val result = boundedRead(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { send(target, reviewPreviewRequest(target)) }
            if (ownerNow() != target.owner) { clear(); return@launch }
            if (state.generation != generation || state.scope != target) return@launch
            result.onSuccess { state = applyPreview(state, target, generation, it) }
                .onFailure { error ->
                    failure = reviewRefusalOf(error)?.let(::reviewRefusalMessage)
                        ?: friendlyWriteError(error, "Couldn't load the review. Check your connection and try again.")
                }
        }
    }

    /** Explicit "Review again": a NEW preview of the same scope, never a resubmit. */
    fun again() { state.scope?.let(::start) }

    fun scopeChanged(target: ReviewScope) {
        val next = changeReviewScope(state, target)
        if (next.generation != state.generation) { refusal = null; failure = null }
        state = next
    }

    fun edit() { clear() }
    fun acknowledge(on: Boolean) { state = acknowledgeHereditary(state, on) }
    fun proceed() { state = continueReview(state) }

    /** A final action came back 409 review-required / changed: drop the receipt, keep the draft. */
    fun refuse(kind: ReviewRefusalKind) {
        state = invalidateReview(state)
        failure = null
        refusal = kind
    }

    fun clear() {
        state = invalidateReview(state)
        refusal = null
        failure = null
    }
}

/** [send] defaults to the canonical preview call; a consumer may wrap it (e.g. ownership checks). */
@Composable
fun rememberReportReview(
    repo: DossierMDRepository,
    userId: String,
    send: suspend (ReviewScope, ReportPreviewRequest) -> ReportPreviewOut =
        { s, request -> repo.api.previewReport(s.familyId, s.memberId, request) },
): ReportReviewModel {
    val scope = rememberCoroutineScope()
    val latest by rememberUpdatedState(send)
    return remember(repo, userId) {
        ReportReviewModel(scope, { reviewOwnerNow(repo, userId) }) { s, r -> latest(s, r) }
    }
}

/** Show [ReportReviewCopy.LEGACY_LINK_REVIEW] on a link the server flagged for section review. */
fun legacyLinkReviewNote(reviewRequired: Boolean): String? =
    if (reviewRequired) ReportReviewCopy.LEGACY_LINK_REVIEW else null

/**
 * The canonical review panel: what the doctor will see, the explicit exclusions, the relatives
 * acknowledgment (only when the report really carries relatives' rows), the announced renderer
 * hold and the announced 409 recovery. [hubTitle] names a hub-only review's single inclusion.
 */
@Composable
fun ReportReview(
    review: ReportReviewModel,
    available: List<String>,
    hubTitle: String? = null,
    // The doctor flow labels this "Continue to delivery" and enables it only when the
    // delivery step could finish (held natively until row 3); [tagPrefix] names its Edit and
    // hold controls for automation ("doctor" → doctor.edit / doctor.renderer-hold).
    continueLabel: String = ReportReviewCopy.CONTINUE,
    continueEnabled: Boolean = true,
    tagPrefix: String? = null,
) {
    val state = review.state
    val heading = remember { FocusRequester() }
    val again = remember { FocusRequester() }
    LaunchedEffect(state.phase, state.generation) {
        if (state.phase == ReviewPhase.REVIEW) runCatching { heading.requestFocus() }
    }
    LaunchedEffect(review.refusal) { if (review.refusal != null) runCatching { again.requestFocus() } }

    val refused = review.refusal
    if (refused != null && state.phase == ReviewPhase.SELECTION) {
        Surface(
            color = MaterialTheme.colorScheme.errorContainer,
            shape = MaterialTheme.shapes.medium,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    reviewRefusalMessage(refused),
                    color = MaterialTheme.colorScheme.onErrorContainer,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive },
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = review::again, modifier = Modifier.focusRequester(again)) {
                        Text(ReportReviewCopy.REVIEW_AGAIN)
                    }
                    OutlinedButton(onClick = review::edit) { Text(ReportReviewCopy.EDIT_SECTIONS) }
                }
            }
        }
        return
    }

    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            ReportReviewCopy.REVIEW_HEADING,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { heading() }.focusRequester(heading).focusable(),
        )
        OutlinedButton(
            onClick = review::edit,
            modifier = tagPrefix?.let { Modifier.testTag("$it.edit") } ?: Modifier,
        ) { Text(ReportReviewCopy.EDIT_SECTIONS) }
        if (review.loading) Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
            MutedText("Assembling the report…")
        }
        review.failure?.let { message ->
            Text(message, color = MaterialTheme.colorScheme.error)
            Button(onClick = review::again) { Text(ReportReviewCopy.REVIEW_AGAIN) }
        }
        val report = state.preview?.report ?: return@Column
        val included = report.sections
        val label = { key: String -> REPORT_SECTIONS.firstOrNull { it.first == key }?.second ?: key }
        ReviewFact("Person", report.member_name)
        ReviewFact("Window", report.window_days?.let { "Last $it days" } ?: "Default windows")
        ReviewFact("Included", hubTitle ?: included.joinToString(", ") { label(it) })
        val excluded = REPORT_SECTIONS.map { it.first }.filter { it in available && it !in included }
        if (hubTitle == null && excluded.isNotEmpty()) {
            ReviewFact(ReportReviewCopy.EXCLUDED_HEADING, excluded.joinToString(", ") { label(it) })
        }
        MutedText(ReportReviewCopy.UNSUPPORTED_DOMAINS)
        if (hubTitle == null) {
            if (reportIsEmpty(report)) MutedText(ReportReviewCopy.EMPTY_REPORT) else ReportView(report)
        }
        if (reviewNeedsAcknowledgment(state)) {
            Row(
                Modifier.fillMaxWidth()
                    .toggleable(state.acknowledgedHereditary, role = Role.Checkbox, onValueChange = review::acknowledge)
                    .padding(vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Checkbox(checked = state.acknowledgedHereditary, onCheckedChange = null)
                Text(ReportReviewCopy.HEREDITARY_ACK, style = MaterialTheme.typography.bodyMedium)
            }
        }
        if (state.phase == ReviewPhase.REVIEW) {
            Button(enabled = continueEnabled && canContinueReview(state), onClick = review::proceed, modifier = Modifier.fillMaxWidth()) {
                Text(continueLabel)
            }
        }
        if (!NATIVE_RENDERER_COMPLETE) {
            Surface(
                color = MaterialTheme.colorScheme.tertiaryContainer,
                shape = MaterialTheme.shapes.medium,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(
                    ReportReviewCopy.NATIVE_RENDERER_HOLD,
                    color = MaterialTheme.colorScheme.onTertiaryContainer,
                    modifier = Modifier.padding(12.dp).semantics { liveRegion = LiveRegionMode.Polite }
                        .then(tagPrefix?.let { Modifier.testTag("$it.renderer-hold") } ?: Modifier),
                )
            }
        }
    }
}

@Composable
private fun ReviewFact(label: String, value: String) {
    Column(Modifier.semantics(mergeDescendants = true) {}) {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(value, style = MaterialTheme.typography.bodyMedium)
    }
}
