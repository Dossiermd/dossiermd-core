package com.dossiermd.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.SizeTransform
import androidx.compose.animation.core.keyframes
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.verticalScroll

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.DateRange
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material.icons.outlined.RadioButtonUnchecked
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import okhttp3.ResponseBody.Companion.toResponseBody
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.health.connect.client.PermissionController
import com.dossiermd.data.AppGson
import com.dossiermd.data.AppLock
import com.dossiermd.data.BackgroundLevel
import com.dossiermd.data.BillingStatusOut
import com.dossiermd.data.ChangeEmailRequest
import com.dossiermd.data.ChangePasswordRequest
import com.dossiermd.data.ConfirmEmailRequest
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.dossiermd.data.EventResolve
import com.dossiermd.data.FamilyHistoryEntry
import com.dossiermd.data.FamilyMemberCreate
import com.dossiermd.data.FeedbackCreate
import com.dossiermd.data.HealthSourceOut
import com.dossiermd.data.IntimacyLogCreate
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.ProfileUpdate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.RecordCreate
import com.dossiermd.data.RecoveryVerifyResponse
import com.dossiermd.data.ReferralEntryOut
import com.dossiermd.data.RelationshipCreate
import com.dossiermd.data.Session
import com.dossiermd.data.ShareOverviewItem
import com.dossiermd.data.TokenStore
import com.dossiermd.data.UnitUpdate
import com.dossiermd.data.archivePassphraseHeader
import com.dossiermd.data.archivePassphraseTooShort
import com.dossiermd.data.isMetered
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.parseBackgroundLevel
import com.dossiermd.data.shouldConfirmLargeTransfer
import com.dossiermd.health.SAMSUNG_HEALTH_PACKAGE
import com.dossiermd.health.samsungHealthContributing
import com.dossiermd.security.checkRecoveryPhrase
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.ListReadEmpty
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.ListReadSkeletonSection
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Motion
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.successColor
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody.Companion.toRequestBody

/** ONE read, bounded by [deadlineMs] ([OfflinePolicy.READ_DEADLINE_MS] unless a caller needs
 * another) and settled into a [Result].
 *
 * The single definition of "a read that never answers is a failed read" **for [load], for
 * Documents' own slice reader, and for a whole document** (Documents' `boundedDocumentRead`, with
 * `documentBytes` beneath it, is this under `OfflinePolicy.LONG_REQUEST_DEADLINE_MS`) — a screen
 * that re-implements this without the deadline hangs on a skeleton forever instead of failing
 * honestly and offering its retry. It is not yet the only one in the app. `ScopedReadState.kt`'s
 * `scopedRead` and `MoreSummaries.kt` each still install their own
 * [OfflinePolicy.READ_DEADLINE_MS] timer (tracked as an issue). `MeasurementsRead.kt`'s
 * `readMeasurements` is not one of these: its [OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS] is an
 * INNER bound on the network attempt before its cache answers, and it always runs inside
 * `scopedRead`'s outer bound, so there is nothing of it to fold in here.
 *
 * The socket timeouts do not bound a read: they are per-read inactivity timers, DNS is not covered
 * at all, and OkHttp retries IPv6 then IPv4 — so a network that associates but never routes held
 * ~230 `load()` call sites on a skeleton for 20-40 s per read before the vault could answer. The
 * deadline is surfaced as an [java.io.InterruptedIOException] so every consumer — the offline
 * banner, `friendlyWriteError`, `OfflinePolicy.isTransportFailure` — reads it as what it is: we
 * could not reach DossierMD.
 *
 * Cancellation still propagates: leaving the screen is not a failure to report.
 *
 * Behind the app lock ([HiddenShell]) a read waits for the unlock, and one the lock interrupted is
 * read again then: its failure is not an answer for the screen to come back to. */
internal suspend fun <T> boundedRead(
    deadlineMs: Long = OfflinePolicy.READ_DEADLINE_MS,
    block: suspend () -> T,
): Result<T> {
    while (true) {
        HiddenShell.awaitShown()
        val result = boundedAttempt(deadlineMs, block)
        val failure = result.exceptionOrNull() ?: return result
        if (failure !is com.dossiermd.data.offline.AppLockedException && !HiddenShell.hidden) return result
        // The lock refuses a request a moment before the shell is hidden and until the unlock.
        kotlinx.coroutines.delay(100)
    }
}

private suspend fun <T> boundedAttempt(deadlineMs: Long, block: suspend () -> T): Result<T> =
    try {
        val fresh = kotlinx.coroutines.withTimeout(deadlineMs) { block() }
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        Result.success(fresh)
    }
    // Before the CancellationException branch: a timeout IS one, and it must not be rethrown.
    catch (timeout: kotlinx.coroutines.TimeoutCancellationException) {
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        Result.failure(
            java.io.InterruptedIOException("read timed out after $deadlineMs ms"),
        )
    }
    catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
    catch (error: Exception) {
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        Result.failure(error)
    }

/**
 * The two ways a mounted read is re-run, kept apart.
 *
 * An **explicit retry** — the user tapping "Try again", which every retry affordance in this app
 * expresses by changing the read's key — clears the retained FAILURE, so the screen returns to its
 * skeleton and re-reads. Without that, a retry produced no visible change and no sign that a new
 * request had been made: the previous `Result.failure` simply stayed on screen and a transient
 * error read as permanent.
 *
 * A **recovery sweep** ([OfflineState.recoveryVersion], bumped once on a genuine return online)
 * re-reads BEHIND what is on screen, so a mounted editor and its unsaved draft are not replaced by
 * loading UI. iOS's `RecoveryLoadModifier` (`ios/DossierMD/UI/Loadable.swift`) draws the same line.
 *
 * A re-read behind a **successful** answer is treated as the sweep too, whatever moved the key: a
 * screen must not blink back to a skeleton every time a save refreshes it, and the in-place
 * receipt a write leaves behind lives inside that content.
 */
internal class LoadRetryState {
    private var lastQuery: Any? = null
    private var hasRun = false

    /** The last settled read — what is on screen while the next run is in flight. */
    var settled: Result<*>? = null
        private set

    /** True when the run being started must return the screen to its skeleton. */
    var shouldFlashSkeleton: Boolean = false
        private set

    val isFailed: Boolean get() = settled?.isFailure == true

    fun record(result: Result<*>?) { settled = result }

    fun onExplicitRetry() { settled = null; shouldFlashSkeleton = true }

    fun onRecoverySweep() { shouldFlashSkeleton = false }

    /** Classify one run of the producer and return whether it returns to the skeleton. */
    fun beginRun(query: Any?): Boolean {
        val asked = !hasRun || lastQuery != query
        hasRun = true
        lastQuery = query
        if (asked && isFailed) onExplicitRetry() else onRecoverySweep()
        return shouldFlashSkeleton
    }
}

/** Re-run when [key] changes or saved reads become live. Retain the prior result during
 * recovery so a mounted editor (and its unsaved draft) is not replaced by loading UI; a change
 * of [key] behind a FAILED read — which is how every retry affordance in the app asks for a
 * re-read — returns to the skeleton instead, so a retry is visible even when it fails the same
 * way ([LoadRetryState]).
 *
 * Bounded by [OfflinePolicy.READ_DEADLINE_MS] via [boundedRead], the same cap `scopedRead` has
 * always had. */
@Composable
fun <T> load(
    key: Any?,
    inFlight: androidx.compose.runtime.MutableState<Boolean>? = null,
    block: suspend () -> T,
): androidx.compose.runtime.State<Result<T>?> {
    val runs = remember { LoadRetryState() }
    return produceState<Result<T>?>(initialValue = null, key, OfflineState.recoveryVersion) {
        // TWIN: iOS LoadState.tracked. Activity is separate from retained display values.
        inFlight?.value = true
        try {
            if (runs.beginRun(key)) value = null
            val settled = boundedRead(block = block)
            runs.record(settled)
            value = settled
        } finally {
            // A cancelled older producer must not clear the replacement run's activity.
            if (kotlinx.coroutines.currentCoroutineContext().isActive) inFlight?.value = false
        }
    }
}

// Twins: web readPresentation/ReadSection ↔ iOS UI/RetainedRead.swift.
internal class RetainedRead<T> {
    private var revoked = false
    var result by mutableStateOf<Result<T>?>(null); private set
    var current by mutableStateOf<Result<T>?>(null); private set
    var readError by mutableStateOf<Throwable?>(null); private set
    // Legacy stale notices require an actual retained value, including a known empty/null.
    val refreshError: Throwable? get() = readError.takeIf { result?.isSuccess == true }
    var failure by mutableStateOf<ReadFailure?>(null); private set
    var loading by mutableStateOf(false); private set
    var attemptedAt by mutableStateOf<Long?>(null); private set
    var succeededAt by mutableStateOf<Long?>(null); private set

    fun begin(at: Long) = androidx.compose.runtime.snapshots.Snapshot.withMutableSnapshot {
        current = null; loading = true; attemptedAt = at
    }

    fun accept(next: Result<T>, at: Long = System.currentTimeMillis(), observation: ReadObservation? = null) {
        val error = next.exceptionOrNull()
        if (error is kotlinx.coroutines.CancellationException) return
        val failed = error?.let(::readFailure) ?: observation?.failure
        // One publication, like Swift's RetainedRead value / web's query result: fresh data
        // must never be observed alongside the preceding refresh's stale notice or authority.
        androidx.compose.runtime.snapshots.Snapshot.withMutableSnapshot {
            current = if (observation?.failure != null && next.isSuccess) null else next
            loading = false
            attemptedAt = attemptedAt ?: at
            failure = failed
            // A failed retry or vault fallback cannot release a denial; only live success can.
            if (failed?.kind == ReadFailureKind.DENIED || failed?.kind == ReadFailureKind.REMOVED) revoked = true
            else if (failed == null) revoked = false
            if (revoked) {
                result = next.takeIf { it.isFailure }
                succeededAt = null
            } else if (failed == null) {
                result = next
                succeededAt = at
            } else if (result?.isSuccess != true) {
                result = next
                succeededAt = if (next.isSuccess) observation?.syncedAt else null
            }
            readError = error ?: failed?.let {
                IllegalStateException(readFailureMessage(it))
            }
        }
    }
}

/** Display only; current + !loading + no failure is the latest-read write authority. */
@Composable
internal fun <T> loadRetained(
    identity: Any?, key: Any?, now: () -> Long = System::currentTimeMillis,
    block: suspend () -> T,
): RetainedRead<T> {
    val state = remember(identity) { RetainedRead<T>() }
    val latestRead by rememberUpdatedState(block)
    LaunchedEffect(state, key, OfflineState.recoveryVersion) {
        state.begin(now())
        val next = boundedRead { withReadObservation { latestRead() } }
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        next.fold(
            onSuccess = { state.accept(Result.success(it.value), now(), it.observation) },
            onFailure = { state.accept(Result.failure(it), now()) },
        )
    }
    return state
}

/** The ONE metric display name for the whole app — delegates to the shared helpers in
 *  Metrics.kt (twin: web `lib/schedule.ts`, iOS `UI/Metrics.swift`) so a custom series
 *  reads "Resting heart rate"/"HRV", not the raw `resting_heart_rate`/`hrv` sync key. */
fun prettyMetric(type: String, custom: String?): String =
    if (type == "other" && !custom.isNullOrBlank()) customMetricLabel(custom) else metricLabel(type)

/** Friendly names for the apps that commonly write to Health Connect — delegates to the ONE
 *  shared map (health/HealthConnectManager.healthConnectAppLabel), also used for per-reading
 *  source_app provenance, so the sync and this UI never diverge. */
private fun appLabel(pkg: String): String =
    com.dossiermd.health.healthConnectAppLabel(pkg)

/** "120/80 mmHg" / "154.3 lb" / "2.5" — the ONE way a reading is shown (tiles, rows, stories,
 *  the chart, the widget). TWIN: web `formatReading` (lib/schedule.ts) ↔ iOS
 *  `MeasurementOut.display()` (UI/MeasurementChart.swift), on the shared vectors
 *  tests/fixtures/measurement_reading_format_v1.json. Display only: the value itself, and what
 *  an edit dialog prefills (`formatDecimalInput`), stay at full precision. Only blood pressure is
 *  paired (web `metricIsPaired`); a missing unit falls back to the metric's canonical one. */
fun MeasurementOut.display(): String {
    val u = unit ?: metricDefinition(metric_type)?.canonical_unit.orEmpty()
    val v2 = value2
    val body = if (metric_type == "blood_pressure" && v2 != null) "${fmtReadingValue(value)}/${fmtReadingValue(v2)}" else fmtReadingValue(value)
    return if (u.isNotEmpty()) "$body $u" else body
}

/** One reading figure: a whole number as is ("70", "8210" — never grouped), anything else to
 *  exactly one decimal ("154.3", "100.0"), rounded on the double's EXACT binary value with ties
 *  away from zero — JavaScript's `toFixed(1)`, which web `formatReading` uses. `String.format`
 *  rounds the shortest decimal instead (8123.45 → "8123.5"; web says "8123.4"). TWIN: iOS
 *  `fmtReadingValue`. */
fun fmtReadingValue(v: Double): String {
    if (!v.isFinite()) return v.toString()
    if (v % 1.0 == 0.0) return java.math.BigDecimal(v).toPlainString()
    val s = java.math.BigDecimal(kotlin.math.abs(v)).setScale(1, java.math.RoundingMode.HALF_UP).toPlainString()
    return if (v < 0) "-$s" else s
}

/** A reference band as shown: "3.9–7.8", or a blood-pressure pair "90–120/60–80" when the second
 *  band is given. Each end prints like a reading ([fmtReadingValue]), so a converted band reads
 *  "70.3–140.5", never 70.27098. Text only — verdicts and the drawn band keep full precision.
 *  TWIN: web `formatBand` (lib/schedule.ts) ↔ iOS `fmtBand`, on
 *  tests/fixtures/measurement_band_format_v1.json. */
fun fmtBand(low: Double, high: Double, low2: Double? = null, high2: Double? = null): String {
    val pair = if (low2 != null && high2 != null) "/${fmtReadingValue(low2)}–${fmtReadingValue(high2)}" else ""
    return "${fmtReadingValue(low)}–${fmtReadingValue(high)}$pair"
}

/** The reading exactly as stored — the data table's row, twin of web MeasurementsTablePage's
 *  `{m.value}{/value2}` cell beside its unit: the place a person checks what was entered, so it is
 *  never rounded. TWIN: iOS `MeasurementOut.storedDisplay()`. */
fun MeasurementOut.storedDisplay(): String {
    val body = formatDecimalInput(value) + (value2?.let { "/${formatDecimalInput(it)}" } ?: "")
    return if (!unit.isNullOrEmpty()) "$body $unit" else body
}

fun dateOf(iso: String?): String = iso?.substringBefore("T") ?: ""

internal fun humanizeAction(action: String): String =
    action.replace('_', ' ').replaceFirstChar { it.uppercase() }

// --- People ---------------------------------------------------------------

@Composable
/** One-line descriptor shared by the People list and the person header. */
fun memberSubtitle(m: MemberDto): String {
    val kind = when {
        m.is_self -> "You"
        m.linked_unit_name != null -> "Linked · ${m.linked_unit_name}"
        m.user_id != null -> "Has login"
        else -> "Managed"
    }
    // Deceased: a lifespan ("1941–2025") instead of a running "b. year".
    val life = when {
        m.is_deceased && m.birth_year != null && m.deceased_on != null ->
            "${m.birth_year}\u2013${if (m.deceased_on_approximate) "~" else ""}${m.deceased_on.take(4)}"
        m.is_deceased -> listOfNotNull(m.birth_year?.let { "b. $it" }, "deceased").joinToString(" · ")
        else -> m.birth_year?.let { "b. $it" }
    }
    return listOfNotNull(
        kind,
        m.relationship_label,
        m.sex?.replaceFirstChar { it.uppercase() },
        life,
    ).joinToString(" · ")
}

// --- Calendar (read-only) -------------------------------------------------

internal fun eventStatusLabel(status: String): String = when (status) {
    "scheduled" -> "Scheduled"
    "completed" -> "Attended"
    "cancelled" -> "Cancelled"
    "missed" -> "Missed"
    else -> status.replaceFirstChar { it.uppercase() }
}

internal fun recurrenceSummary(e: EventOut): String? {
    val interval = e.recurrence_interval ?: return null
    val unit = e.recurrence_unit ?: return null
    val every = if (interval == 1) "every $unit" else "every $interval ${unit}s"
    val parts = mutableListOf(every)
    e.recurrence_until?.let { parts += "until ${fmtDate(it)}" }
    e.recurrence_count?.let { parts += "$it occurrence(s) left" }
    return parts.joinToString(", ")
}

/** Presentation state lives with the calendar launcher, including while its sheet is hidden. */
internal class EventDetailDraft(event: EventOut) {
    /** The event as the person saw it when they last answered; an unfinished attempt shows this one. */
    var event by mutableStateOf(event)
    var armed by mutableStateOf(false)
    var rescheduling by mutableStateOf(false)
    var newDate by mutableStateOf("")
    var cancelChoice by mutableStateOf(false)
}

/** Event detail — mirrors the web EventDetailDialog. A past, still-scheduled event
 *  can be resolved (attended / cancelled / missed); events outside a supplement schedule
 *  can be rescheduled (clones the same details onto a future date). */
@Composable
internal fun EventDetailDialog(
    e: EventOut,
    today: String,
    readOnly: Boolean = false,
    busy: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    draft: EventDetailDraft? = null,
    onRetry: (() -> Unit)? = null, // viewer: details only, no resolve/edit/delete
    onResolve: (String) -> Unit,
    onEdit: () -> Unit,
    onDelete: () -> Unit,
    onReschedule: (String) -> Unit,
    onReviewed: () -> Unit = {},
    onDismiss: () -> Unit,
) {
    var leaving by remember { mutableStateOf(false) }
    val requestDismiss = {
        if (!busy && write?.busy != true) {
            if (write?.snapshot != null) leaving = true else onDismiss()
        }
    }
    FormLeaveConfirmation(leaving, onKeep = { leaving = false }, onLeave = {
        leaving = false
        onDismiss()
    })
    com.dossiermd.ui.design.FormDialog(
        onDismissRequest = requestDismiss,
        confirmButton = { TextButton(enabled = !busy && write?.busy != true, onClick = requestDismiss) { Text("Close") } },
        title = { Text(LocalRegimenEventDisplay.current(e).title) },
        text = {
            androidx.compose.runtime.key(e.id) {
                EventDetailBody(
                    e = e,
                    today = today,
                    readOnly = readOnly,
                    busy = busy,
                    error = error,
                    write = write, draft = draft, onRetry = onRetry,
                    onResolve = onResolve,
                    onEdit = onEdit,
                    onDelete = onDelete,
                    onReschedule = onReschedule,
                    onReviewed = onReviewed,
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                )
            }
        },
    )
}

/** Canonical event content shared by the compact dialog and adaptive detail pane. */
@Composable
internal fun EventDetailBody(
    e: EventOut,
    today: String,
    readOnly: Boolean = false,
    busy: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    draft: EventDetailDraft? = null,
    onRetry: (() -> Unit)? = null,
    onResolve: (String) -> Unit,
    onEdit: () -> Unit,
    onDelete: () -> Unit,
    onReschedule: (String) -> Unit,
    /** A refused attempt was put aside: the event may have moved, so the caller reads it again. */
    onReviewed: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val locked = busy || write?.editsLocked == true
    val scheduled = e.status == "scheduled"
    val past = scheduled && e.scheduled_for < today
    val recurring = e.recurrence_interval != null
    val state = draft ?: remember(e.id) { EventDetailDraft(e) }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        RegimenDisplayFeedback(e.supplement_id != null)
        FormActionMessage(write?.error ?: error, onRetry = onRetry?.takeIf { write?.canRetry == true }, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ write.startNewAfterReview(); onReviewed() }) else null)
        if (LocalRegimenEventDisplay.current(e).keptPrivate) MutedText("Kept private")
        MutedText(
            listOf(eventStatusLabel(e.status), e.event_type.replaceFirstChar { it.uppercase() })
                .joinToString(" · "),
        )
        MutedText(
            "When: ${fmtDate(e.scheduled_for)}" +
                (eventTimeLabel(e)?.let { " $it" } ?: ""),
        )
        e.location?.takeIf { it.isNotBlank() }?.let { MutedText("Where: $it") }
        e.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
        recurrenceSummary(e)?.let { MutedText("Repeats: $it") }
        if (e.status == "scheduled" && e.reminder_days_before > 0) {
            MutedText("Reminder: ${e.reminder_days_before} day(s) before")
        }
        e.completed_on?.takeIf { it.isNotEmpty() }?.let { MutedText("Resolved: ${fmtDate(it)}") }
        if (readOnly) return@Column
        if (scheduled) {
            MutedText(if (past) "What happened?" else "Update")
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (past) {
                    TextButton(enabled = !locked, onClick = { onResolve("completed") }) { Text("Attended") }
                    TextButton(enabled = !locked, onClick = { onResolve("missed") }) { Text("Missed") }
                }
                // Nothing is logged for a custom reminder, so the person says when it is done.
                if (!past && e.event_type == "other" && e.is_reminder) {
                    TextButton(enabled = !locked, onClick = { onResolve("completed") }) { Text("Mark done") }
                }
                TextButton(enabled = !locked, onClick = {
                    if (recurring) state.cancelChoice = true else onResolve("cancelled")
                }) {
                    Text("Cancel event", color = MaterialTheme.colorScheme.error)
                }
            }
            // Recurring: cancel just this occurrence, or stop the whole series.
            if (state.cancelChoice) {
                MutedText("Cancel just this one, or stop the whole series?")
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    TextButton(enabled = !locked, onClick = { onResolve("cancelled") }) {
                        Text("This occurrence")
                    }
                    TextButton(enabled = !locked, onClick = onDelete) {
                        Text("Whole series", color = MaterialTheme.colorScheme.error)
                    }
                }
            }
        }
        // Inline reschedule — book a future occurrence with the same details.
        if (canRescheduleEvent(e) && state.rescheduling) {
            DateField("New date", state.newDate, enabled = !locked) { state.newDate = it }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                TextButton(
                    enabled = !locked && state.newDate.isNotBlank(),
                    onClick = { onReschedule(state.newDate) },
                ) { Text("Reschedule") }
                TextButton(enabled = !locked, onClick = { state.rescheduling = false }) { Text("Cancel") }
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(enabled = !locked, onClick = onEdit) { Text("Edit") }
            if (canRescheduleEvent(e) && !state.rescheduling) {
                TextButton(enabled = !locked, onClick = { state.rescheduling = true }) { Text("Reschedule") }
            }
            TextButton(enabled = !locked, onClick = { if (state.armed) onDelete() else state.armed = true }) {
                Text(
                    if (state.armed) "Tap again to delete" else "Delete",
                    color = MaterialTheme.colorScheme.error,
                )
            }
        }
    }
}

// --- Settings -------------------------------------------------------------

/** Biometric app-lock controls in Settings → Security. One place; the lock itself lives
 *  in [AppLock] / [MainViewModel]. */
@Composable
private fun BiometricLockSettings(vm: MainViewModel) {
    val ctx = LocalContext.current
    val activity = remember(ctx) { ctx.findFragmentActivity() }
    val scope = rememberCoroutineScope()

    // Privacy: block screenshots + hide app contents in the recent-apps switcher. Independent of
    // the biometric lock, so shown even where biometrics aren't available. Android-only (browsers
    // can't block screenshots) — MainActivity re-applies it on resume.
    var secureScreen by remember { mutableStateOf(false) }
    // A tap writes asynchronously, and with no stored choice the predicate DERIVES from the lock
    // flags. Without these two guards, arming a lock inside that write window re-runs the effect,
    // finds no committed choice yet, derives the default and flips the switch back against what
    // the user just chose — the lying UI the whole default is trying to avoid. So a tap is
    // authoritative until its own write lands.
    var pendingChoice by remember { mutableStateOf(false) }
    var choiceRevision by remember { mutableStateOf(0) }
    LaunchedEffect(vm.biometricEnabled, vm.pinLockEnabled, choiceRevision) {
        if (!pendingChoice) secureScreen = TokenStore(ctx).secureScreenEnabled()
    }
    ToggleRow("Block screenshots", secureScreen) { on ->
        secureScreen = on
        pendingChoice = true
        activity?.window?.setSecure(on)
        scope.launch {
            TokenStore(ctx).setSecureScreen(on)
            pendingChoice = false
            choiceRevision++
        }
    }
    MutedText(
        "Prevent screenshots and hide app contents in the recent-apps switcher — for when " +
            "someone else might glance at your phone. Turning on an app lock below switches this " +
            "on too, and turning the lock off switches it back off, unless you set it yourself here.",
    )

    // Android can place home-screen widgets on the LOCK SCREEN, and that behaviour is opt-out.
    // We show full detail there by default, because counts-only makes the surface near-useless;
    // turning this OFF restores the redacted rendering. Device-local on purpose: it describes THIS
    // phone's lock screen, not the account. Note it no longer covers the WATCH — since the
    // 2026-07-30 decision the wrist always shows full detail (see widget/WearSync.kt).
    // Initial state matches the TRUE default so the toggle doesn't flash off before it loads.
    var lockDetail by remember { mutableStateOf(true) }
    LaunchedEffect(Unit) { lockDetail = TokenStore(ctx).lockScreenDetailEnabled() }
    ToggleRow("Show full detail on the lock screen", lockDetail) { on ->
        lockDetail = on
        scope.launch {
            TokenStore(ctx).setLockScreenDetail(on)
            runCatching { com.dossiermd.widget.refreshWidgetsNow(ctx) }
        }
    }
    MutedText(
        "On by default. Turn this off and lock-screen widgets show only how many reminders or " +
            "readings you have, never what they are. Once your app's auto-lock timeout expires, " +
            "it hides everything regardless. A paired watch always shows full detail.",
    )

    // Biometric lock — hidden while the PIN lock is on (the two are mutually exclusive).
    val canUse = vm.biometricCapability == AppLock.Capability.AVAILABLE
    if (!vm.pinLockEnabled) {
        if (canUse || vm.biometricEnabled) {
            ToggleRow("Biometric app lock", vm.biometricEnabled) { on ->
                if (on) activity?.let { vm.enableBiometric(it) } else vm.disableBiometric()
            }
            MutedText(
                "Require your fingerprint or face to open DossierMD. Your session is " +
                    "encrypted on this device and can only be unlocked by you — your password " +
                    "isn't stored.",
            )
        } else {
            MutedText(
                when (vm.biometricCapability) {
                    AppLock.Capability.NONE_ENROLLED ->
                        "Add a fingerprint or face unlock in your device settings to enable app lock."
                    else ->
                        "This device has no fingerprint or face unlock, so app lock isn't available."
                },
            )
        }
    }

    // PIN lock with an OPTIONAL duress PIN. Needs no biometric hardware, and — unlike a
    // fingerprint, which a coercer can force — a duress PIN can open an empty decoy.
    if (!vm.biometricEnabled) {
        var showPinSetup by remember { mutableStateOf(false) }
        ToggleRow("PIN app lock", vm.pinLockEnabled) { on ->
            if (on) showPinSetup = true else vm.disablePinLock()
        }
        MutedText(
            "Open DossierMD with a numeric PIN. You can also set a separate duress PIN that " +
                "opens an empty, logged-out app — for when you're forced to unlock. Your real " +
                "data stays sealed on the device and reappears when you enter your real PIN.",
        )
        if (showPinSetup) {
            PinSetupDialog(
                onDismiss = { showPinSetup = false },
                onConfirm = { real, duress ->
                    vm.enablePinLock(real, duress)
                    showPinSetup = false
                },
            )
        }
    }

    // Shared auto-lock timeout — applies to whichever lock is on.
    if (vm.biometricEnabled || vm.pinLockEnabled) {
        Text("Auto-lock", style = MaterialTheme.typography.labelLarge)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf(0 to "Instant", 1 to "1 min", 5 to "5 min", 15 to "15 min").forEach { (m, label) ->
                FilterChip(
                    selected = vm.lockTimeoutMinutes == m,
                    onClick = { vm.setLockTimeout(m) },
                    label = { Text(label) },
                )
            }
        }
    }
    (vm.lockError ?: vm.pinError)?.let {
        Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
    }
}

/** "Data & background" settings: Wi-Fi-only sync, the "Background activity" cadence level, and
 *  (behind an Advanced disclosure) automatic Health Connect sync. Template: [BiometricLockSettings]
 *  — `remember` state + `LaunchedEffect(Unit)` loads from [TokenStore], writes apply immediately.
 *  Initial state is the true TokenStore defaults (`false`, BALANCED, `true`) so nothing flashes on
 *  load. Every write also calls [MainViewModel.applyBackgroundSettings] so the periodic WorkManager
 *  schedules pick up the change right away instead of at next app start. */
@Composable
internal fun DataBackgroundSettings(vm: MainViewModel) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()

    var wifiOnly by remember { mutableStateOf(false) }
    var level by remember { mutableStateOf(BackgroundLevel.BALANCED) }
    var jobHealth by remember { mutableStateOf(true) }
    LaunchedEffect(Unit) {
        val tokens = TokenStore(ctx)
        wifiOnly = tokens.bgWifiOnly()
        level = parseBackgroundLevel(tokens.bgLevelRaw())
        jobHealth = tokens.bgJobHealthEnabled()
    }

    ToggleRow("Sync only on Wi-Fi", wifiOnly) { on ->
        wifiOnly = on
        scope.launch {
            TokenStore(ctx).setBgWifiOnly(on)
            vm.applyBackgroundSettings()
        }
    }
    MutedText(
        "Waits for an unmetered connection (like home Wi-Fi) for automatic health syncing. " +
            "Reminders and glucose keep working; large uploads and downloads ask first.",
    )

    MutedText("Background activity")
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        listOf(
            BackgroundLevel.LOW to "Low",
            BackgroundLevel.BALANCED to "Balanced",
            BackgroundLevel.HIGH to "High",
        ).forEach { (lvl, label) ->
            FilterChip(
                selected = level == lvl,
                onClick = {
                    level = lvl
                    val raw = when (lvl) {
                        BackgroundLevel.LOW -> "low"
                        BackgroundLevel.BALANCED -> "balanced"
                        BackgroundLevel.HIGH -> "high"
                    }
                    scope.launch {
                        TokenStore(ctx).setBgLevel(raw)
                        vm.applyBackgroundSettings()
                    }
                },
                label = { Text(label) },
            )
        }
    }
    MutedText(
        "Low checks a few times a day and saves battery and data — notifications can wait up to " +
            "about 6 hours. High keeps reminders and readings fresher.",
    )

    var advancedOpen by remember { mutableStateOf(false) }
    TextButton(onClick = { advancedOpen = !advancedOpen }) {
        Text(if (advancedOpen) "Hide advanced" else "Advanced…")
    }
    if (advancedOpen) {
        ToggleRow("Automatic health sync", jobHealth) { on ->
            jobHealth = on
            scope.launch {
                TokenStore(ctx).setBgJobHealth(on)
                vm.applyBackgroundSettings()
            }
        }
        MutedText("Syncs Health Connect data in the background. Manual Sync now always works.")
        MutedText(
            "Glucose (CGM) and screen-time syncing have their own controls in Settings → Integrations.",
        )
    }
}

/**
 * Security — the one home for account protection: password, two-factor, app lock and the
 * encryption-key explainer (parity with the web Security page). Reached from the drawer's
 * System group and from a pointer in Settings. Android has no passkeys yet (tracked as an issue).
 */
@Composable
fun SecurityScreen(
    vm: MainViewModel,
    session: Session,
    onOpenData: () -> Unit = {},
    onOpenHelp: () -> Unit = {},
    onOpenDevices: () -> Unit = {},
) {
    val repo = vm.repo
    val retries = rememberAuthRetryState(session.me.id)
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    var changePwOpen by remember { mutableStateOf(false) }
    var changeEmailOpen by remember { mutableStateOf(false) }
    var pendingEmailCode by remember { mutableStateOf<String?>(null) }
    var verifyEmailOpen by remember { mutableStateOf(false) }
    var emailBusy by remember { mutableStateOf(false) }
    var emailError by remember { mutableStateOf<String?>(null) }
    var emailCodeSent by remember { mutableStateOf(false) }
    var reissueOpen by remember { mutableStateOf(false) }
    // Units whose reissue answer was lost ([reissueUnconfirmed]): kept here, not in the dialog, so
    // closing the dialog does not drop the warning.
    var reissueUnconfirmedUnits by remember { mutableStateOf(setOf<String>()) }
    // Recovery-phrase check (redemption path): read-only, so any member can confirm their saved
    // phrase still unwraps the key.
    var checkPhrase by rememberUntilLock { "" }
    var checkResult by remember { mutableStateOf<RecoveryVerifyResponse?>(null) }
    var checking by remember { mutableStateOf(false) }
    var checkError by remember { mutableStateOf<String?>(null) }
    // Reissuing the recovery phrase rotates the unit key's recovery wrap — a family-management
    // action, so it's owner/admin only (matches the server guard + the web surface).
    val canReissue = canManage(session)
    // Password/email/2FA/devices/key-check need the server; app lock (below) is on-device only and
    // must keep working with no signal — the route stays open offline and these cards say so
    // per-card instead of the whole screen blanking.
    val offline = OfflineState.offline
    val emailEditable = !offline
    val emailStatus = session.me.email_status
    fun refreshEmail() {
        scope.launch {
            try {
                vm.refreshProfile()
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                emailError = friendlyWriteError(e, "Could not refresh email status.")
            }
        }
    }
    ScreenColumn("Security", eyebrow = "More · System") {
        if (session.me.reset_hold_kind != null || session.me.reset_hold_release_at != null) {
            ResetHoldBanner(vm, session.me.reset_hold_release_at, kind = session.me.reset_hold_kind)
        }
        SectionCard("Email address") {
            MutedText(
                "The email you sign in with — currently ${session.me.email}. Changing it signs you " +
                    "out of every device; sign back in with the new address.",
            )
            emailBadge(emailStatus)?.let {
                StatusTag(it, if (emailStatus == "verified") Tone.SAGE else Tone.OCHRE)
            }
            if (canVerify(emailStatus)) {
                TextButton(
                    enabled = emailEditable && !emailBusy && retries.canRetry("verify-email", retryNow),
                    onClick = {
                        if (emailBusy || !emailEditable || !retries.canRetry("verify-email")) return@TextButton
                        emailBusy = true
                        emailError = null
                        scope.launch {
                            try {
                                repo.api.startEmailVerify()
                                retries.clear("verify-email")
                                refreshEmail()
                                verifyEmailOpen = true
                            } catch (e: kotlinx.coroutines.CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                retries.record("verify-email", e)
                                emailError = authRetryMessage(e) ?: friendlyWriteError(e, "Could not start email verification.")
                            } finally {
                                emailBusy = false
                            }
                        }
                    },
                ) { Text(retries.label("verify-email", "Verify", retryNow)) }
            }
            session.me.pending_email?.let { pending ->
                MutedText("$PENDING_COPY: $pending")
                TextButton(
                    enabled = emailEditable && !emailBusy,
                    onClick = { pendingEmailCode = pending; changeEmailOpen = true },
                ) { Text("Enter code") }
                TextButton(
                    enabled = emailEditable && !emailBusy && retries.canRetry("resend-email", retryNow),
                    onClick = {
                        if (emailBusy || !emailEditable || !retries.canRetry("resend-email")) return@TextButton
                        emailBusy = true
                        emailError = null
                        emailCodeSent = false
                        scope.launch {
                            try {
                                repo.api.resendEmailCode()
                                retries.clear("resend-email")
                                refreshEmail()
                                emailCodeSent = true
                            } catch (e: kotlinx.coroutines.CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                retries.record("resend-email", e)
                                emailError = authRetryMessage(e) ?: friendlyWriteError(e, "Couldn't send a new code. Try again.")
                            } finally {
                                emailBusy = false
                            }
                        }
                    },
                ) { Text(retries.label("resend-email", RESEND_COPY, retryNow)) }
            }
            if (emailCodeSent) {
                Text("Sent.", modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            }
            emailError?.let { Text(retries.errorMessage(it, retryNow, "verify-email", "resend-email"), color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
            if (offline) MutedText("Connect to the internet to change your email.")
            OutlinedButton(
                onClick = { pendingEmailCode = null; changeEmailOpen = true },
                enabled = emailEditable && !emailBusy,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Change email")
            }
        }
        SectionCard("Password") {
            if (offline) MutedText("Connect to the internet to change your password.")
            OutlinedButton(onClick = { changePwOpen = true }, enabled = !offline, modifier = Modifier.fillMaxWidth()) {
                Text("Change password")
            }
        }
        SectionCard("App lock") { BiometricLockSettings(vm) }
        SectionCard("Two-factor authentication") { TwoFactorSettings(repo) }
        // One devices surface, not two: the redesigned standalone screen owns the list, the
        // detail and revoking (Dest.Devices). This is the way in.
        SectionCard("Devices") {
            RowItem(
                "Signed-in devices",
                "See where this record is unlocked and sign out a device you no longer use",
                onClick = onOpenDevices,
            )
        }
        SecurityActivityCard(repo, session.me.id)
        SectionCard("Encryption keys") {
            MutedText(
                "Your medical data is encrypted with a key unique to your family. " +
                    "DossierMD's service can decrypt data to run features you use. " +
                    "Access goes through an audited boundary. " +
                    "Keep-private items are excluded from sharing and the assistant. " +
                    "Your recovery phrase is a last-resort way to restore access.",
            )
            MutedText(
                "Your recovery phrase was shown once when you created your account. For your " +
                    "security it isn't stored anywhere we can read, so it can't be shown again — " +
                    "keep the copy you saved somewhere safe.",
            )
            // Redemption path: confirm the saved phrase actually unwraps the key (read-only).
            OutlinedTextField(
                value = checkPhrase,
                onValueChange = { checkPhrase = it; checkResult = null },
                label = { Text("Check your recovery phrase") },
                placeholder = { Text("Enter your 24-word phrase to verify it") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = false,
            )
            if (offline) MutedText("Connect to the internet to check your phrase or reissue it.")
            OutlinedButton(
                enabled = checkPhrase.isNotBlank() && !checking && !offline && retries.canRetry("check-phrase", retryNow),
                onClick = {
                    if (!retries.canRetry("check-phrase")) return@OutlinedButton
                    checking = true
                    checkError = null
                    scope.launch {
                        checkResult = runCatching {
                            checkRecoveryPhrase(repo.api, session.activeFamilyId, checkPhrase.trim())
                        }.onFailure { e ->
                            if (e is kotlinx.coroutines.CancellationException) throw e
                            retries.record("check-phrase", e)
                            checkError = authRetryMessage(e) ?: "Couldn't check your recovery phrase. Try again."
                        }.onSuccess { retries.clear("check-phrase") }.getOrNull()
                        checking = false
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            ) { Text(if (checking) "Checking…" else retries.label("check-phrase", "Check phrase", retryNow)) }
            checkError?.let { Text(retries.errorMessage(it, retryNow, "check-phrase"), color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
            checkResult?.let { r ->
                Text(
                    when {
                        r.valid -> "✓ That's the correct phrase — it unlocks this family's key."
                        r.well_formed -> "✗ That's a valid-looking phrase, but it doesn't match this family."
                        else -> "✗ That doesn't look like a complete recovery phrase — check for a mistyped or missing word."
                    },
                    color = if (r.valid) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            if (canReissue) {
                OutlinedButton(onClick = { reissueOpen = true }, enabled = !offline, modifier = Modifier.fillMaxWidth()) {
                    Text("Reissue recovery phrase")
                }
                MutedText(
                    "Lost or exposed your phrase? Generate a fresh one — the old phrase stops " +
                        "working immediately, and your data is untouched.",
                )
                if (session.activeFamilyId in reissueUnconfirmedUnits) {
                    Text(
                        REISSUE_UNCONFIRMED_NOTICE,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
            OutlinedButton(onClick = onOpenData, modifier = Modifier.fillMaxWidth()) {
                Text("Download a portable copy of your data")
            }
            OutlinedButton(onClick = onOpenHelp, modifier = Modifier.fillMaxWidth()) {
                Text("How your encryption works")
            }
        }
        ZeroKnowledgeCustodyCard(repo, session.activeFamilyId, session.me.email, canReissue, offline, session.me)
        FamilyKeyChangeCard(repo, session, offline) { vm.reloadSession() }
    }
    // A change that ended this phone's sign-in signs out, asking first when entries are waiting to
    // be sent. TWIN: iOS SecurityScreen.swift / ChangePasswordDialog.
    val signOutQueue = remember(vm) { runCatching { repo.offlineQueue() }.getOrNull() }
    val queuedOnSignOut = rememberQueuedWriteCount(signOutQueue)
    var confirmSignInAgain by remember { mutableStateOf(false) }
    val signInAgain = { changePwOpen = false; vm.logout(PASSWORD_CHANGED_SIGN_IN_AGAIN) }
    if (changePwOpen) ChangePasswordDialog(
        repo,
        familyId = session.activeFamilyId,
        me = session.me,
        onSignInAgain = { if (queuedOnSignOut.needsSignOutConfirm) confirmSignInAgain = true else signInAgain() },
    ) { changePwOpen = false }
    if (confirmSignInAgain) SignOutConfirmDialog(vm, queuedOnSignOut,
        onDismiss = { confirmSignInAgain = false }, onConfirm = signInAgain)
    if (changeEmailOpen) {
        ChangeEmailDialog(
            repo,
            // Changing the email bumps token_version — every session is invalidated, so sign out.
            onChanged = { changeEmailOpen = false; vm.logout() },
            onDismiss = { changeEmailOpen = false; refreshEmail() },
            pendingEmail = pendingEmailCode,
            enabled = emailEditable,
            onIssued = { refreshEmail() },
            familyId = session.activeFamilyId,
            me = session.me,
        )
    }
    if (verifyEmailOpen) {
        VerifyEmailDialog(
            repo,
            session.me.email,
            enabled = emailEditable,
            onVerified = { vm.refreshProfile(); verifyEmailOpen = false },
            onDismiss = { verifyEmailOpen = false; refreshEmail() },
            onIssued = { refreshEmail() },
        )
    }
    if (reissueOpen) {
        ReissueRecoveryDialog(
            repo,
            session.activeFamilyId,
            unconfirmed = reissueUnconfirmedUnits,
            onUnconfirmedChange = { reissueUnconfirmedUnits = it },
            me = session.me,
            onReissued = { vm.reloadSession() }, // Today stops asking for a phrase.
        ) { reissueOpen = false }
    }
}

/** 8-char referral codes read as XXXX-XXXX. */
private fun formatReferralCode(code: String): String =
    if (code.length == 8) "${code.take(4)}-${code.drop(4)}" else code

private fun monthsWord(n: Int): String = if (n == 1) "month" else "months"

private fun referralStatusText(e: ReferralEntryOut): String = when (e.status) {
    "rewarded" -> (e.months ?: 0).let { m ->
        if (m > 0) "Rewarded — $m free ${monthsWord(m)}" else "Rewarded"
    }
    "rejected" -> "Not eligible"
    else -> "Pending — rewards when they subscribe"
}

/** Referral + engagement-promo cards under "Plan & usage" (billing-hosted deployments only).
 *  The Google Play posture is binding here: NO purchase flows, NO subscription prices, NO
 *  checkout links — sharing a referral link (a share sheet, not a purchase flow) and the
 *  promo checklist (it nudges Android usage) are the only growth surfaces on Android.
 *  Gift cards stay web-only (recorded parity exception). Each endpoint 404s when its
 *  feature is off. Billing failures belong to PlanRead; only growth endpoint failures
 *  hide their own surface. Twin: iOS Screens/SettingsScreen.swift BillingGrowthCards. */
@Composable
internal fun BillingGrowthCards(repo: DossierMDRepository, session: Session, fid: String, b: BillingStatusOut) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    if (b.referral_enabled == true) {
        var referralRefresh by remember { mutableStateOf(0) }
        val referral by load(fid to referralRefresh) { repo.api.referralInfo(fid) }
        referral?.getOrNull()?.let { r ->
            SectionCard("Refer a family") {
                if (r.code == null) {
                    MutedText(
                        "Share dossiermd with a family you know — you both get free months " +
                            "when they subscribe.",
                    )
                    var minting by remember { mutableStateOf(false) }
                    Button(
                        enabled = canEdit(session) && !minting,
                        onClick = {
                            minting = true
                            scope.launch {
                                runCatching { repo.api.mintReferralCode(fid) }
                                minting = false
                                referralRefresh++
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Get your referral link") }
                } else {
                    Text(
                        formatReferralCode(r.code),
                        style = MaterialTheme.typography.titleLarge,
                        fontWeight = FontWeight.Bold,
                    )
                    r.link?.let { link ->
                        OutlinedButton(
                            onClick = {
                                val send = Intent(Intent.ACTION_SEND).apply {
                                    type = "text/plain"
                                    putExtra(
                                        Intent.EXTRA_TEXT,
                                        "Join us on dossiermd — we both get free months: $link",
                                    )
                                }
                                runCatching {
                                    context.startActivity(
                                        Intent.createChooser(send, "Share your referral link"),
                                    )
                                }
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("Share your link") }
                    }
                }
                MutedText(
                    "You get ${r.months_referrer} free ${monthsWord(r.months_referrer)} when " +
                        "a family you refer subscribes — they get ${r.months_referee}.",
                )
                if (r.banked_months > 0) {
                    // Copy rule: banked months apply to upcoming renewals — never "starting now".
                    MutedText(
                        "${r.banked_months} free ${monthsWord(r.banked_months)} waiting — " +
                            "they apply to your upcoming renewals.",
                    )
                }
                if (r.code != null) {
                    MutedText("Earned so far: ${r.earned_months} ${monthsWord(r.earned_months)}")
                }
                if (r.referrals.isNotEmpty()) {
                    HorizontalDivider()
                    r.referrals.forEach { entry ->
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            MutedText(fmtDate(entry.created_at))
                            MutedText(referralStatusText(entry))
                        }
                    }
                }
            }
        }
    }

    val promo by load(fid) { repo.api.promoStatus(fid) }
    val p = promo?.getOrNull()
    if (p != null && (p.enrolled || b.promo_enabled == true)) {
        SectionCard("Your first 3 months on us") {
            val met = p.checklist.orEmpty().associate { it.key to it.met }
            listOf(
                "web" to "Use the web app",
                "android" to "Use the Android app",
                "integration" to "Connect an integration",
            ).forEach { (key, label) ->
                val done = met[key] == true
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Icon(
                        if (done) Icons.Outlined.CheckCircle else Icons.Outlined.RadioButtonUnchecked,
                        contentDescription = if (done) "Done" else "Not yet",
                        tint = if (done) successColor else MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(18.dp),
                    )
                    Text(label, Modifier.weight(1f))
                    // Met state also as text so TalkBack users don't depend on the icon alone.
                    MutedText(if (done) "done" else "not yet")
                }
            }
            MutedText("${p.invoices_paid ?: 0} of ${p.invoices_required ?: 3} payments")
            when (p.status) {
                "granted" -> Text(
                    if (p.grant_mode == "refund") {
                        "Done — your first three payments were refunded"
                    } else {
                        "Done — your first three payments were credited back"
                    },
                    color = successColor,
                )
                "expired" -> MutedText("This offer has ended")
                else -> p.deadline?.let { MutedText("Complete everything by ${fmtDate(it)}") }
            }
        }
    }
}

/** In-app feedback → operator console. Twin of the web FeedbackDialog. Not encrypted (the
 *  team reads it), so no PHI should be entered — the copy stays generic. */
@Composable
fun FeedbackDialog(repo: DossierMDRepository, page: String?, onDismiss: () -> Unit) {
    val scope = rememberCoroutineScope()
    val categories = listOf("bug" to "Bug", "idea" to "Idea", "praise" to "Praise", "other" to "Other")
    var category by remember { mutableStateOf("bug") }
    var message by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var done by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    AlertDialog(
        onDismissRequest = onDismiss,
        confirmButton = {
            if (done) {
                TextButton(onClick = onDismiss) { Text("Done") }
            } else {
                TextButton(
                    enabled = message.isNotBlank() && !busy,
                    onClick = {
                        scope.launch {
                            busy = true
                            error = null
                            val r = runCatching {
                                repo.api.submitFeedback(FeedbackCreate(category, message.trim(), page))
                            }
                            busy = false
                            if (r.isSuccess) done = true
                            r.onFailure { error = friendlyWriteError(it, "Could not send your feedback. Try again.") }
                        }
                    },
                ) { Text("Send") }
            }
        },
        dismissButton = { if (!done) TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text(if (done) "Thanks!" else "Send feedback") },
        text = {
            if (done) {
                MutedText("Your feedback was sent to the team. Thank you!")
            } else {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    MutedText("Report a bug, suggest an idea, or tell us what's working.")
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        categories.forEach { (key, label) ->
                            FilterChip(
                                selected = category == key,
                                onClick = { category = key },
                                label = { Text(label) },
                            )
                        }
                    }
                    OutlinedTextField(
                        value = message,
                        onValueChange = { message = it },
                        label = { Text("Your message") },
                        minLines = 3,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    WriteError(error)
                }
            }
        },
    )
}

/** "Your data" — the portable-archive export/import, moved out of Settings into the Data
 *  section. Mirrors the web DataExportPage. [onFamilyErased] is called after a successful
 *  whole-family erase — the caller navigates Home over the fresh session. */
@Composable
fun DataExportScreen(vm: MainViewModel, session: Session, onFamilyErased: () -> Unit = {},
    acceptedErasureId: String? = null, onErasureAccepted: ((String?) -> Unit)? = null,
    onOpenSupport: (() -> Unit)? = null,
    onOpenImport: () -> Unit = {}, onOpenIntegrations: () -> Unit = {},
) {
    // Claiming (either from the import flow or a background job's "Is this you?") re-points the
    // caller's login at an existing person and retires their empty starter profile — refresh the
    // same way PersonScreen's move-out does (member lists + the session's own "self" member).
    val recentAuth = rememberRecentAuth(vm.repo, session.activeFamilyId)
    val onClaimed: () -> Unit = {
        MembersRefresh.bump()
        vm.reloadSession()
    }
    ScreenColumn("Your data", eyebrow = "More · Data", intro = "Yours to take whenever you want it.") {
        // Download stays available to viewers; importing writes into the unit (and is off by
        // default at launch — DM_ARCHIVE_IMPORT_ENABLED, surfaced on usage).
        DataPortabilityCard(
            vm.repo,
            session.activeFamilyId,
            editable = canEdit(session),
            archiveImportEnabled = session.usage?.archive_import_enabled == true,
            onImported = {},
            onClaimed = onClaimed,
            recentAuth = recentAuth,
            onOpenSupport = onOpenSupport.takeIf { session.flag("support") },
            onOpenImport = onOpenImport,
            onOpenIntegrations = onOpenIntegrations,
        )
        // Very large families: prepare the archive/backup on the worker, download when ready.
        SectionCard("Large families") {
            BackgroundExports(vm.repo, session.activeFamilyId, canEdit(session), onClaimed = onClaimed, recentAuth = recentAuth)
        }
        SectionCard {
            ExpandSection(DataPortabilityCopy.advancedTitle, alignStart = true) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    MutedText(DataPortabilityCopy.advancedIntro)
                    MutedText(DataPortabilityCopy.json)
                    MutedText(DataPortabilityCopy.fhir)
                    MutedText(DataPortabilityCopy.fhirLimit)
                }
            }
        }
        // Gate the delete action, keeping accepted status mounted if adoption changes the role.
        DeleteFamilyCard(
            vm,
            session.activeFamilyId,
            canErase = session.role == "owner",
            onErased = onFamilyErased,
            acceptedRequestId = acceptedErasureId,
            onAccepted = onErasureAccepted,
        )
    }
}

/** What an archive import changed, or null when nothing was: impossible dates (a future birth, a
 *  death before birth) and relationships that contradict the family tree are left out, a schedule
 *  can have an unknown time zone or be unreadable, and a copy's duplicate reminders stay off.
 *  TWIN: web `lib/archiveImport.ts` ↔ iOS `Screens/DataExportScreen.swift` `importLeftOut`. */
internal fun importLeftOut(counts: Map<String, Int>): String? {
    val dates = counts["life_dates_skipped"] ?: 0
    val relationships = counts["relationships_skipped"] ?: 0
    val parts = buildList {
        if (dates > 0) add(if (dates == 1) "1 impossible date" else "$dates impossible dates")
        if (relationships > 0) add(
            if (relationships == 1) "1 relationship that contradicts the family tree"
            else "$relationships relationships that contradict the family tree",
        )
    }
    val zones = counts["schedule_zones_dropped"] ?: 0
    val unreadable = counts["schedules_unreadable"] ?: 0
    val off = counts["duplicate_reminders_off"] ?: 0
    val sentences = buildList {
        if (parts.isNotEmpty()) add("Left out ${parts.joinToString(" and ")}.")
        if (zones > 0) add(
            if (zones == 1) "1 medication or supplement schedule had an unknown time zone. Check its reminder times."
            else "$zones medication or supplement schedules had an unknown time zone. Check their reminder times.",
        )
        if (unreadable > 0) add(
            if (unreadable == 1) "1 medication or supplement schedule couldn't be read. Set its times and reminders again."
            else "$unreadable medication or supplement schedules couldn't be read. Set their times and reminders again.",
        )
        if (off > 0) add(
            if (off == 1) "Reminders are off for 1 copied medication or supplement, because this family already gets the same ones."
            else "Reminders are off for $off copied medications or supplements, because this family already gets the same ones.",
        )
    }
    return if (sentences.isEmpty()) null else sentences.joinToString(" ")
}

/** Download a complete, browsable, re-importable portable archive (.zip), or import
 *  one back into this unit. Mirrors the web DataExportPage. */
@Composable
private fun DataPortabilityCard(
    repo: DossierMDRepository,
    familyId: String,
    editable: Boolean,
    archiveImportEnabled: Boolean,
    onImported: () -> Unit,
    onClaimed: () -> Unit,
    recentAuth: RecentAuthState? = null,
    onOpenSupport: (() -> Unit)?,
    onOpenImport: () -> Unit,
    onOpenIntegrations: () -> Unit,
) {
    val auth = recentAuth ?: rememberRecentAuth(repo, familyId)
    val archiveFocus = remember { androidx.compose.ui.focus.FocusRequester() }
    val backupFocus = remember { androidx.compose.ui.focus.FocusRequester() }
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    // One line per card, so each result shows under the button that made it.
    var archiveMessage by remember { mutableStateOf<String?>(null) }
    var backupMessage by remember { mutableStateOf<String?>(null) }
    var importMessage by remember { mutableStateOf<String?>(null) }
    var unlockMessage by remember { mutableStateOf<String?>(null) }
    var archiveReady by rememberReadyExport("archive:$familyId")
    var backupReady by rememberReadyExport("backup:$familyId")
    // Gate the export: the archive is the DECRYPTED health data of EVERYONE in this family
    // (including relatives) leaving the encryption boundary. Asked again after a lock, which clears
    // the passphrase: a protected export must not turn into a plain one.
    var exportAck by rememberUntilLock { false }
    // Optional archive passphrase (Argon2id + AES-256-GCM outer wrapper). Off = plain ZIP; on with
    // nothing typed downloads nothing, so a protected export never turns into a plain one.
    var protect by rememberUntilLock { false }
    var exportPassphrase by rememberUntilLock { "" }
    var unlockOpen by remember { mutableStateOf(false) }
    var importPassphrase by rememberUntilLock { "" }
    val passTooShort = archivePassphraseTooShort(exportPassphrase)
    val canDownload = !busy && archiveReady?.saving != true && exportAck && (!protect || (exportPassphrase.isNotEmpty() && !passTooShort))
    // The picked archive's bytes, kept so "Import anyway" can retry the SAME file with
    // force=true once the duplicate-import prompt is confirmed.
    var pendingBytes by remember { mutableStateOf<ByteArray?>(null) }
    var duplicateImportOpen by remember { mutableStateOf(false) }
    // An imported person looks like the caller's own self — offers "Is this you?".
    var claimMemberId by remember { mutableStateOf<String?>(null) }
    // "Sync only on Wi-Fi" (Data & background settings). An archive/backup is built on the
    // server, so its size isn't knowable before the download — it always asks when it applies.
    var wifiOnly by remember { mutableStateOf(false) }
    // The question goes at a lock with the passphrase and the acknowledgement it was asked with.
    var mobileConfirm by rememberUntilLock<PendingTransfer?> { null }
    LaunchedEffect(Unit) { wifiOnly = repo.tokens.bgWifiOnly() }

    /** Ask before spending mobile data on a big transfer, then run [run] unchanged. */
    fun confirmOrRun(sizeBytes: Long?, verb: String, run: () -> Unit) {
        if (shouldConfirmLargeTransfer(sizeBytes, wifiOnly, isMetered(context))) {
            mobileConfirm = PendingTransfer(sizeBytes, verb, run)
        } else {
            run()
        }
    }

    suspend fun runImport(bytes: ByteArray, force: Boolean) {
        busy = true
        importMessage = "Importing…"
        val r = runCatching {
            val part = okhttp3.MultipartBody.Part.createFormData(
                "file",
                "archive.zip",
                bytes.toRequestBody("application/zip".toMediaTypeOrNull()),
            )
            repo.api.importArchive(familyId, part, importPassphrase.ifEmpty { null }?.let(::archivePassphraseHeader), force)
        }
        busy = false
        r.onSuccess { c ->
            pendingBytes = null
            onImported()
            importMessage = "Imported ${c.counts["members"] ?: 0} people, ${c.counts["records"] ?: 0} " +
                "records, ${c.counts["measurements"] ?: 0} measurements, " +
                "${c.counts["documents"] ?: 0} documents." +
                importLeftOut(c.counts)?.let { " $it" }.orEmpty()
            c.suggested_self_member_id?.let { claimMemberId = it }
        }.onFailure { e ->
            // The exact archive was already imported before — offer to re-import anyway rather
            // than just failing (the raw prefix is machine-checked, per Global Constraints).
            val http = e as? retrofit2.HttpException
            if (http != null && http.code() == 409 &&
                httpDetail(http)?.startsWith("archive_already_imported") == true
            ) {
                duplicateImportOpen = true
            } else {
                // For an HttpException, e.message never carries the response body (unlike the
                // 409 branch above, which reads it via httpDetail) — so a wrong passphrase fell
                // through to the raw HTTP error instead of the friendly line. Match on the
                // response detail the same way.
                val detail = http?.let { httpDetail(it) } ?: e.message ?: ""
                importMessage = when {
                    "archive_passphrase_required" in detail ->
                        "This archive is passphrase-protected — enter its passphrase and import again."
                    "archive_passphrase_incorrect" in detail -> "That passphrase didn't match the archive."
                    else -> friendlyWriteError(e, "Import failed.")
                }
            }
        }
    }

    // Pick a .zip to import. application/zip + a wildcard so file managers that report
    // octet-stream for .zip still let it through.
    val importPicker = rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.GetContent(),
        afterUnlock { uri ->
        if (uri == null) return@afterUnlock
        busy = true
        importMessage = "Importing…"
        scope.launch {
            // `openInputStream` throws for a cloud-provider entry whose fetch fails, a file moved
            // since the picker listed it, or a revoked grant — and a `rememberCoroutineScope`
            // job has no handler, so the `!!` took the process down with no message, on the one
            // screen where a user is most afraid of having damaged their record.
            // Matches RouteImportState's shape, cancellation arm
            // included: without it, navigating away mid-read renders a false error.
            val bytes = try {
                withContext(kotlinx.coroutines.Dispatchers.IO) {
                    requireNotNull(context.contentResolver.openInputStream(uri)).use { it.readBytes() }
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                busy = false
                importMessage = "Couldn't read that file. It may have moved or the app may have lost " +
                    "permission to open it. Nothing was imported — pick it again."
                return@launch
            }
            pendingBytes = bytes
            val size = bytes.size.toLong()
            if (shouldConfirmLargeTransfer(size, wifiOnly, isMetered(context))) {
                // Reading the file off the device cost nothing — the upload is what spends data.
                busy = false
                importMessage = null
                mobileConfirm = PendingTransfer(size, "upload") {
                    scope.launch { runImport(bytes, force = false) }
                }
            } else {
                runImport(bytes, force = false)
            }
        }
    })

    SectionCard("Portable archive") {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(DataPortabilityCopy.archiveTitle, style = MaterialTheme.typography.titleMedium)
            MutedText(DataPortabilityCopy.archiveIntro)
        }
        ExpandSection(DataPortabilityCopy.includedTitle, alignStart = true) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText(DataPortabilityCopy.includedViewer)
                MutedText(DataPortabilityCopy.includedData)
                MutedText(DataPortabilityCopy.includedFiles)
                MutedText(DataPortabilityCopy.includedAccess)
            }
        }
        ToggleRow("Protect with a passphrase", protect, enabled = !busy) { on ->
            protect = on
            unlockOpen = on
            // Agreeing to keep a protected file safe is not agreeing to a readable one.
            if (!on) {
                exportPassphrase = ""
                exportAck = false
            }
        }
        if (protect) {
            // Shown as typed: a mistyped passphrase could never be recovered.
            OutlinedTextField(
                value = exportPassphrase,
                onValueChange = {
                    exportPassphrase = it
                    // The finished file opens with the old passphrase only.
                    if (archiveReady?.saving != true) archiveReady = null
                },
                enabled = !busy,
                keyboardOptions = PassphraseKeyboard,
                label = { Text("Archive passphrase") },
                supportingText = {
                    Text(if (passTooShort) "At least 8 characters." else DataPortabilityCopy.passphrase)
                },
                isError = passTooShort,
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
        }
        ExportConsent(protect, exportAck) { exportAck = it }
        Button(
            enabled = canDownload,
            onClick = {
                val capturedPassphrase = if (protect) exportPassphrase else null
                val exportFileId = java.util.UUID.randomUUID().toString()
                confirmOrRun(null, "download") {
                    busy = true
                    archiveMessage = "Building archive…"
                    scope.launch {
                        val r = runCatching {
                            auth.run(RecentAuthAction.Archive(familyId, capturedPassphrase), archiveFocus) { token, captured, valid ->
                                val action = captured as RecentAuthAction.Archive
                                val format = if (action.passphrase != null) GeneratedFileFormat.ENC else GeneratedFileFormat.ZIP
                                val file = downloadZip(context, exportFileId, format, repo.tokens, valid) {
                                    repo.api.downloadArchive(action.familyId, action.passphrase?.let(::archivePassphraseHeader), token, action.memberIds)
                                }
                                ReadyExport(file, format, DataPortabilityCopy.archiveReady(action.passphrase != null))
                            }
                        }
                        busy = false
                        r.onSuccess { archiveReady = it }
                        archiveMessage = r.exceptionOrNull()?.let {
                            // Carry through the friendly rate-limit message; else a generic one.
                            if (it is RecentAuthCancelled) RECENT_AUTH_ACTION_CANCELLED else it.message?.takeIf { m -> m.startsWith("You can export") || m == RECENT_AUTH_UNAVAILABLE } ?: friendlyWriteError(it, "Could not build the archive.")
                        }
                    }
                }
            },
            modifier = Modifier.fillMaxWidth().recentAuthTrigger(auth, archiveFocus, canDownload),
        ) { Text(DataPortabilityCopy.archiveAction) }
        when {
            busy -> Unit
            !exportAck -> MutedText("Tick the box above to download.")
            protect && exportPassphrase.isEmpty() -> MutedText("Enter a passphrase above to download.")
        }
        archiveMessage?.let { ExportStatus(it) }
        archiveReady?.takeIf { it.offered(protect) }?.let { ReadyExportActions(it, "Share archive", enabled = !busy) }
        ExpandSection(DataPortabilityCopy.unlockTitle, open = unlockOpen, onOpenChange = { unlockOpen = it }, alignStart = true) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText(DataPortabilityCopy.offline)
                OutlinedButton(
                    onClick = {
                        scope.launch {
                            unlockMessage = try {
                                shareUnlockPage(context)
                                null
                            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                throw cancelled
                            } catch (_: Exception) {
                                "Could not save the unlock page."
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(DataPortabilityCopy.unlockAction) }
                unlockMessage?.let { ExportStatus(it) }
            }
        }
    }

    val canBackUp = !busy && backupReady?.saving != true
    SectionCard("Encrypted backup") {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(DataPortabilityCopy.backupTitle, style = MaterialTheme.typography.titleMedium)
            MutedText(DataPortabilityCopy.recovery)
        }
        OutlinedButton(
            enabled = canBackUp,
            onClick = {
                confirmOrRun(null, "download") {
                    busy = true
                    backupMessage = "Building backup…"
                    val backupFileId = java.util.UUID.randomUUID().toString()
                    scope.launch {
                        val r = runCatching {
                            auth.run(RecentAuthAction.Backup(familyId), backupFocus) { token, captured, valid ->
                                val file = downloadZip(context, backupFileId, GeneratedFileFormat.ZIP, repo.tokens, valid) {
                                    repo.api.downloadBackup(captured.familyId, token)
                                }
                                ReadyExport(file, GeneratedFileFormat.ZIP, "Encrypted backup ready — choose where to save it.")
                            }
                        }
                        busy = false
                        r.onSuccess { backupReady = it }
                        backupMessage = r.exceptionOrNull()?.let {
                            if (it is RecentAuthCancelled) RECENT_AUTH_ACTION_CANCELLED else it.message?.takeIf { m -> m.startsWith("You can export") || m == RECENT_AUTH_UNAVAILABLE } ?: "Could not build the backup."
                        }
                    }
                }
            },
            modifier = Modifier.fillMaxWidth().recentAuthTrigger(auth, backupFocus, canBackUp),
        ) { Text(DataPortabilityCopy.backupAction) }
        backupMessage?.let { ExportStatus(it) }
        backupReady?.let { ReadyExportActions(it, "Share backup", enabled = !busy) }
        ExpandSection(DataPortabilityCopy.restoreTitle, alignStart = true) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText(DataPortabilityCopy.restoreRecovery)
                MutedText(DataPortabilityCopy.supportWarning)
                onOpenSupport?.let { OutlinedButton(onClick = it, modifier = Modifier.fillMaxWidth()) { Text("Contact support") } }
            }
        }
    }

    IndexGroupCard("Bring data in") {
        if (editable) HubRow("Import data", "Files and exports from other apps", onClick = onOpenImport)
        HubRow("Integrations", "Connected apps and devices", onClick = onOpenIntegrations)
    }

    // Import writes into the unit — download stays available to viewers. Off by default at
    // launch (DM_ARCHIVE_IMPORT_ENABLED); shown only when the instance enables it.
    if (editable && archiveImportEnabled) {
        SectionCard("Import an archive") {
            OutlinedTextField(
                value = importPassphrase,
                onValueChange = { importPassphrase = it },
                keyboardOptions = PassphraseKeyboard,
                label = { Text("Archive passphrase (only if protected)") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedButton(
                enabled = !busy,
                onClick = { importPicker.launch("*/*") },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Import archive (.zip or .enc)") }
            importMessage?.let { ExportStatus(it) }
        }
    }

    if (duplicateImportOpen) {
        ConfirmDialog(
            title = "Already imported",
            body = "This archive has been imported into this family before. Importing it " +
                "again will create a second copy of everything it contains.",
            confirmLabel = "Import anyway",
            destructive = true,
            onDismiss = { duplicateImportOpen = false },
            onConfirm = {
                duplicateImportOpen = false
                pendingBytes?.let { bytes -> scope.launch { runImport(bytes, force = true) } }
            },
        )
    }

    mobileConfirm?.let { p ->
        MobileDataConfirmDialog(
            sizeBytes = p.sizeBytes,
            verb = p.verb,
            onConfirm = {
                mobileConfirm = null
                p.run()
            },
            onDismiss = { mobileConfirm = null },
        )
    }

    claimMemberId?.let { id ->
        ClaimSelfDialog(
            repo = repo,
            familyId = familyId,
            memberId = id,
            onDismiss = { claimMemberId = null },
            onClaimed = onClaimed,
        )
    }
}

/** Shown as typed, but the keyboard neither corrects nor learns it. */
private val PassphraseKeyboard = KeyboardOptions(autoCorrectEnabled = false, keyboardType = KeyboardType.Password)

/** The deliberate step before readable health data leaves the app. [protected] changes what is agreed to. */
@Composable
private fun ExportConsent(protected: Boolean, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth()
            .clip(ControlShape)
            .background(toneTint(if (checked) Tone.TEAL else Tone.OCHRE))
            .toggleable(value = checked, role = androidx.compose.ui.semantics.Role.Checkbox, onValueChange = onChange)
            .padding(12.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        androidx.compose.material3.Checkbox(checked = checked, onCheckedChange = null)
        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                if (protected) DataPortabilityCopy.protectedAck else DataPortabilityCopy.plainAck,
                style = MaterialTheme.typography.titleSmall,
            )
            Text(
                if (protected) DataPortabilityCopy.protectedAckDetail else DataPortabilityCopy.plainAckDetail,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.8f),
            )
        }
    }
}

/** Fetch a ZIP (portable archive or encrypted backup) into the cache. [ReadyExportActions] saves or
 *  shares the returned file. */
internal suspend fun downloadZip(
    context: android.content.Context,
    fileId: String,
    format: GeneratedFileFormat,
    tokens: com.dossiermd.data.TokenStore,
    ownerValid: () -> Boolean,
    fetch: suspend () -> retrofit2.Response<okhttp3.ResponseBody>,
): java.io.File {
    val generation = LocalPhi.generation
    val sessionGeneration = tokens.sessionOwnerGeneration()
    var temp: java.io.File? = null
    var published: java.io.File? = null
    try {
        val prepared = withContext(kotlinx.coroutines.Dispatchers.IO) {
            val response = fetch()
            if (!response.isSuccessful) {
                response.body()?.close()
                val body = response.errorBody()
                val mediaType = body?.contentType()
                val raw = body?.use { val source = it.source(); source.request(65536); val copy = source.buffer.clone(); copy.readUtf8(minOf(copy.size, 65536)) }.orEmpty()
                // Preserve typed JSON errors (including 428), without saving any error bytes.
                throw retrofit2.HttpException(retrofit2.Response.error<Any>(
                    raw.toResponseBody(mediaType), response.raw(),
                ))
            }
            val body = response.body() ?: error("empty download")
            body.use {
                if (!ownerValid()) throw RecentAuthCancelled()
                val dir = LocalPhi.cacheDir(context, "exports")
                val partial = java.io.File.createTempFile("download-", ".partial", dir)
                temp = partial
                body.byteStream().use { input -> partial.outputStream().use { output -> input.copyTo(output) } }
                partial to java.io.File(dir, safeFileName(fileId, generatedFileSafety(format)))
            }
        }
        if (!ownerValid()) throw RecentAuthCancelled()
        val admitted = tokens.withSessionGeneration(sessionGeneration) {
            if (!LocalPhi.withGeneration(generation) {
                if (!prepared.first.renameTo(prepared.second)) error("Could not save download")
                published = prepared.second
            }) throw RecentAuthCancelled()
        }
        if (!admitted) throw RecentAuthCancelled()
        return prepared.second
    } catch (e: Exception) {
        published?.delete()
        if (e is retrofit2.HttpException && e.code() == 429) error("You can export up to 6 times per hour — try again shortly.")
        throw e
    } finally { temp?.delete() }
}

/** Hand the bundled page that opens a protected download to the save/share sheet. It is built from
 *  viewer/unlock/ and holds no personal data. */
internal suspend fun shareUnlockPage(context: android.content.Context) {
    val name = "dossiermd-unlock.html"
    val page = withContext(kotlinx.coroutines.Dispatchers.IO) {
        java.io.File(LocalPhi.cacheDir(context, "exports"), name).also { file ->
            context.assets.open(name).use { input -> file.outputStream().use { input.copyTo(it) } }
        }
    }
    val uri = androidx.core.content.FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", page)
    val share = Intent(Intent.ACTION_SEND).apply {
        type = "text/html"; putExtra(Intent.EXTRA_STREAM, uri); addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    context.startActivity(Intent.createChooser(share, DataPortabilityCopy.unlockAction))
}

// --- shared list/row rendering -------------------------------------------

@Composable
fun <T> ListState(
    state: Result<T>?,
    empty: String,
    emptyContent: (@Composable () -> Unit)? = null,
    loadingContent: (@Composable () -> Unit)? = null,
    errorContent: (@Composable (Throwable) -> Unit)? = null,
    animateLoadingTransition: Boolean = false,
    /** Announced while the skeleton is up: a column of grey bars has no accessible name of its own. */
    loadingLabel: String = "Loading",
    /** Read again. Pass one wherever a re-read is possible — see [ListReadError]. */
    onRetry: (() -> Unit)? = null,
    content: @Composable (T) -> Unit,
) {
    val renderState: @Composable (Result<T>?) -> Unit = { targetState ->
        when {
            // The three defaults ARE the design's read states (android/CLAUDE.md, UI conventions), because this is
            // the one place ~57 lists resolve through: a spinner, a muted sentence with no retry
            // and a small tinted tile were the app's actual loading/error/empty vocabulary
            // everywhere a screen had not hand-rolled something better.
            targetState == null -> if (loadingContent != null) {
                loadingContent()
            } else {
                // One ListState is one list, so one skeleton section rather than the two-card
                // page archetype.
                ListReadLoading(
                    loadingLabel,
                    sections = listOf(ListReadSkeletonSection(rows = 3, leading = false)),
                )
            }
            targetState.isFailure -> {
                val error = targetState.exceptionOrNull()!!
                if (errorContent != null) {
                    errorContent(error)
                } else {
                    ListReadError(
                        title = "Couldn't load this list",
                        description = "Nothing has been lost — this only reads what is already saved.",
                        error = error,
                        attemptedAt = null,
                        onRetry = onRetry,
                    )
                }
            }
            else -> {
                val value = targetState.getOrThrow()
                if (value is Collection<*> && value.isEmpty()) {
                    // A caller can supply a richer empty (e.g. a blurred first-run preview); else
                    // fall back to the shared empty archetype.
                    if (emptyContent != null) emptyContent() else ListReadEmpty(empty)
                } else {
                    content(value)
                }
            }
        }
    }
    if (!animateLoadingTransition) {
        renderState(state)
    } else {
        AnimatedContent(
            targetState = state,
            transitionSpec = {
                (fadeIn(tween(Motion.SKELETON_MS)) togetherWith
                    fadeOut(tween(Motion.SKELETON_MS))).using(
                    SizeTransform(
                        clip = true,
                        sizeAnimationSpec = { initialSize, targetSize ->
                            val heldSize = IntSize(
                                width = maxOf(initialSize.width, targetSize.width),
                                height = maxOf(initialSize.height, targetSize.height),
                            )
                            keyframes {
                                durationMillis = Motion.SKELETON_MS
                                heldSize at 0
                                heldSize at Motion.SKELETON_MS - 1
                                targetSize at Motion.SKELETON_MS
                            }
                        },
                    ),
                )
            },
            contentKey = { it == null },
            label = "list skeleton to content",
        ) { targetState -> renderState(targetState) }
    }
}

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun RowItem(
    title: String,
    subtitle: String?,
    onClick: (() -> Unit)? = null,
    leading: (@Composable () -> Unit)? = null,
    onLongClick: (() -> Unit)? = null,
    trailing: (@Composable () -> Unit)? = null,
    showDivider: Boolean = true,
    titleMaxLines: Int = Int.MAX_VALUE,
    /** Null preserves ordinary rows; true/false opts into list-detail selection. */
    selected: Boolean? = null,
    /** An extra line under the subtitle (a regimen row's supply status, with its tone glyph). */
    below: (@Composable () -> Unit)? = null,
) {
    val base = Modifier
        .fillMaxWidth()
        .let { modifier ->
            selected?.let { value ->
                modifier
                    .clip(RoundedCornerShape(12.dp))
                    .background(
                        if (value) MaterialTheme.colorScheme.secondaryContainer
                        else MaterialTheme.colorScheme.surface,
                    )
                    .semantics { this.selected = value }
            } ?: modifier
        }
    val clickable = when {
        onLongClick != null ->
            base.combinedClickable(onClick = onClick ?: {}, onLongClick = onLongClick)
        onClick != null -> base.clickable(onClick = onClick)
        else -> base
    }
    val mod = clickable.padding(vertical = 10.dp)
    Row(mod, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        leading?.invoke()
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge, maxLines = titleMaxLines, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
            // Null = no subtitle line (badge-only rows). Every String caller is unchanged.
            subtitle?.let { MutedText(it) }
            below?.invoke()
        }
        // An optional trailing action (e.g. snooze); takes the place of the chevron.
        trailing?.invoke()
        // A chevron signals the row opens something — only when it's actually tappable.
        if (trailing == null && (onClick != null || onLongClick != null)) {
            Icon(
                Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.6f),
            )
        }
    }
    if (showDivider) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

// TWIN: ios/DossierMD/Screens/AccountDialogs.swift (outcomeUnknown, changePasswordFailureMessage)
/** Whether a failed password change may have happened anyway. The change commits BEFORE it answers,
 *  so a lost answer (no network, a timeout, a 5xx, an appliance's HTML 401/403, a 2xx that is not
 *  DossierMD's body) says nothing about it; calling that "check your current one" sent people back
 *  to a password the server had already retired. Only DossierMD's own 4xx refuses up front. */
internal fun outcomeUnknown(e: Throwable): Boolean =
    e !is com.dossiermd.data.ChangeNotSaved && authRetryMessage(e) == null && (!(e is retrofit2.HttpException && e.code() in 400..499) || OfflinePolicy.isUnreachable(e))

/** TWIN: web `PASSWORD_NOT_CHANGED` (shared browserSession.ts) ↔ iOS `passwordNotChangedMessage`. */
internal const val PASSWORD_NOT_CHANGED = "Your password wasn't changed. Check your connection and try again."

/** TWIN: iOS AccountDialogs.swift `PASSWORD_CHANGED_SIGN_IN_AGAIN`. */
internal const val PASSWORD_CHANGED_SIGN_IN_AGAIN =
    "Your password was changed. Sign in again with your new password."

/** What a failed password change says. "Check your current one" only
 *  when DossierMD refused the change; a lost answer may have changed the password. */
internal fun changePasswordFailureMessage(e: Throwable, policyError: PasswordPolicyIssue? = AuthMessages.passwordPolicyError(e)): String = when {
    policyError != null -> policyError.message
    authRetryMessage(e) != null -> authRetryMessage(e)!!
    e is com.dossiermd.data.ChangeNotSaved -> e.message!!
    // An older server's 204: it changed the password and revoked this device's tokens.
    e is com.dossiermd.data.PasswordChangedWithoutTokens ->
        PASSWORD_CHANGED_SIGN_IN_AGAIN
    outcomeUnknown(e) ->
        "We couldn't confirm the change. If you get signed out, sign in with your new password; " +
            "otherwise try again."
    e is retrofit2.HttpException && e.code() == 429 ->
        httpDetail(e) ?: "Too many attempts. Please wait a moment and try again."
    else -> "Couldn't change password — check your current one."
}

/** Automatic family-sharing policy — mirrors the web Settings "Automatic family
 *  sharing" card. Toggles are persisted immediately via the sharing-policy endpoint. */
/** Dedicated Sharing & access tab (promoted out of Settings): review/revoke external
 *  grants + privacy/auto-share preferences. Mirrors the web SharingPage. */
@Composable
fun ChangePasswordDialog(
    repo: DossierMDRepository,
    familyId: String? = null,
    me: com.dossiermd.data.Me? = null,
    onSignInAgain: () -> Unit = {},
    onDismiss: () -> Unit,
) {
    val owner = rememberSigninCodeState(repo)
    // A login whose password is never sent proves it with an exchange on this device; the
    // enrolled factor (a code, or the passkey) rides the finish.
    val totpStatus by load(Unit) { repo.api.twofaStatus() }
    val reauth = rememberReauthPasskey(repo.api, me = me, twoFactorEnabled = totpStatus?.getOrNull()?.enabled)
    // A 204: the change is done and nothing here can be sent again. Only signing in again is left.
    var signInAgain by remember { mutableStateOf(false) }
    val latestSignInAgain by rememberUpdatedState(onSignInAgain)
    val dismissOwner: () -> Unit = { if (!signInAgain) { owner.clear(); onDismiss() } }
    val retries = rememberAuthRetryState(formEpoch(repo))
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    var current by rememberUntilLock { "" }
    var next by rememberUntilLock { "" }
    var error by remember { mutableStateOf<String?>(null) }
    var passwordError by remember { mutableStateOf<String?>(null) }
    val passwordFocus = remember { FocusRequester() }
    var busy by remember { mutableStateOf(false) }
    // A password-never-sent login enters its authenticator code here; the sign-in-code entry
    // below is the legacy path's.
    val opaque = remember(repo) { repo.zeroKnowledgeAccount() }
    var factorCode by rememberUntilLock { "" }
    val valid = current.isNotBlank() && next.isNotEmpty()
    LaunchedEffect(passwordError) {
        if (passwordError != null) passwordFocus.requestFocus()
    }

    // The canonical form dialog: the platform's wrap-content width re-measures floating
    // text-field labels without end (design/FormDialog.kt).
    com.dossiermd.ui.design.FormDialog(
        onDismissRequest = dismissOwner,
        confirmButton = {
            if (signInAgain) TextButton(onClick = onSignInAgain) { Text("Sign in again") }
            else TextButton(
                enabled = valid && !busy && !owner.busy && (owner.ready || retries.canRetry("password", retryNow)),
                onClick = {
                    if (busy || owner.busy || (!owner.ready && !retries.canRetry("password"))) return@TextButton
                    // Read once: a lock empties the fields while this runs.
                    val oldPassword = current
                    val newPassword = next
                    val code = factorCode
                    busy = true
                    scope.launch {
                        error = null
                        passwordError = null
                        // Through the repository, which publishes the pair the change answers
                        // with: the change kills this device's own tokens too.
                        val r = runCatching {
                            if (opaque) {
                                val email = me?.email ?: repo.api.me().email
                                repo.changeOpaquePassword(email, oldPassword, newPassword) { reauth.secondFactor(familyId, code) }
                            } else {
                                owner.attempt { proof -> repo.changePassword(ChangePasswordRequest(oldPassword, newPassword, preauth_nonce = proof?.nonce, attempt_grant = proof?.grant, totp_code = owner.factor.ifBlank { null })) }
                            }
                        }
                        val failure = r.exceptionOrNull()
                        if (failure is kotlinx.coroutines.CancellationException) throw failure
                        busy = false
                        if (failure == null) dismissOwner()
                        else if (failure is com.dossiermd.data.PasswordChangedWithoutTokens) {
                            retries.clear("password")
                            error = PASSWORD_CHANGED_SIGN_IN_AGAIN
                            signInAgain = true
                            latestSignInAgain()
                        } else {
                            retries.record("password", failure)
                            reauth.learn(failure)
                            val issue = AuthMessages.passwordPolicyError(failure)
                            if (issue != null) passwordError = issue.message
                            else error = (failure as? com.dossiermd.security.OpaqueAccount.Refusal)?.message
                                ?: (failure as? ReauthPasskeyRefusal)?.message
                                ?: (failure as? retrofit2.HttpException)?.let(::reauthFactorMessage)
                                ?: changePasswordFailureMessage(failure, issue)
                        }
                    }
                },
            ) { Text(retries.label("password", "Save", retryNow)) }
        },
        dismissButton = { if (!signInAgain) TextButton(onClick = dismissOwner) { Text("Cancel") } },
        title = { Text("Change password") },
        text = {
            // TWIN: iOS AccountDialogs.ChangePasswordDialog uses a ScrollView.
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = current,
                    onValueChange = { current = it },
                    label = { Text("Current password") },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = next,
                    onValueChange = { next = it; passwordError = null },
                    label = { Text("New password") },
                    isError = passwordError != null,
                    supportingText = {
                        Text(passwordError ?: AuthMessages.PASSWORD_HINT,
                            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive })
                    },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth().focusRequester(passwordFocus),
                )
                if (opaque) {
                    SecondFactorFields(totpStatus?.getOrNull()?.enabled == true, factorCode, { factorCode = it }, reauth, !busy)
                } else {
                    SigninCodeEntry(repo, owner, enabled = !busy)
                    if (reauth.needed) Text(REAUTH_PASSKEY_NOTE, style = MaterialTheme.typography.bodySmall)
                }
                error?.let { Text(retries.errorMessage(it, retryNow, "password"), color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
            }
        },
    )
}

// TWIN: ios/DossierMD/Screens/AccountDialogs.swift changeEmailFailureMessage (same strings).
/** What a failed email change says when the answer was lost. The change
 *  commits before it answers, so a lost answer may have changed the address; only DossierMD's own
 *  refusal ([outcomeUnknown] false) blames the password. */
internal const val CHANGE_EMAIL_UNCONFIRMED =
    "We couldn't confirm the change. If you get signed out, sign in with your new email; otherwise try again."

/** One code-entry surface for verifying the current address and confirming an email change. */
@Composable
internal fun EmailCodeField(
    repo: DossierMDRepository,
    email: String,
    enabled: Boolean,
    changingEmail: Boolean,
    onConfirmed: suspend () -> Unit,
    onBack: (() -> Unit)? = null,
    onIssued: () -> Unit = {},
) {
    val retries = rememberAuthRetryState(listOf(formEpoch(repo), email))
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    var code by rememberUntilLock(email) { "" }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var cooldown by remember { mutableStateOf(false) }
    var sent by remember { mutableStateOf(false) }
    val writable = enabled && !OfflineState.offline
    LaunchedEffect(cooldown) {
        if (cooldown) {
            kotlinx.coroutines.delay(30_000)
            cooldown = false
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        MutedText(if (changingEmail) changeCodeSentCopy(email) else codeSentCopy(email))
        OutlinedTextField(
            value = code,
            onValueChange = { code = it },
            label = { Text("Code") },
            singleLine = true,
            enabled = writable && !busy,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
            modifier = Modifier.fillMaxWidth().semantics { contentDescription = "6-digit code" },
        )
        error?.let { Text(retries.errorMessage(it, retryNow, "confirm", "resend"), color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
        Button(
            enabled = writable && !busy && isCompleteCode(code) && retries.canRetry("confirm", retryNow),
            modifier = Modifier.fillMaxWidth(),
            onClick = {
                if (!writable || busy || !isCompleteCode(code) || !retries.canRetry("confirm")) return@Button
                val submitted = normalizeCode(code)
                busy = true
                error = null
                scope.launch {
                    try {
                        val response = repo.api.confirmEmail(ConfirmEmailRequest(submitted))
                        if (!response.isSuccessful) throw retrofit2.HttpException(response)
                        onConfirmed()
                        retries.clear("confirm")
                    } catch (e: kotlinx.coroutines.CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        retries.record("confirm", e)
                        error = authRetryMessage(e) ?: codeErrorMessage(e) ?: when {
                            changingEmail && outcomeUnknown(e) -> CHANGE_EMAIL_UNCONFIRMED
                            else -> "Couldn't confirm the code. Try again."
                        }
                    } finally {
                        busy = false
                    }
                }
            },
        ) { Text(retries.label("confirm", "Confirm", retryNow)) }
        TextButton(
            enabled = writable && !busy && !cooldown && retries.canRetry("resend", retryNow),
            onClick = {
                if (!writable || busy || cooldown || !retries.canRetry("resend")) return@TextButton
                busy = true
                cooldown = true
                sent = false
                error = null
                scope.launch {
                    try {
                        repo.api.resendEmailCode()
                        onIssued()
                        sent = true
                        retries.clear("resend")
                    } catch (e: kotlinx.coroutines.CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        retries.record("resend", e)
                        cooldown = false
                        error = authRetryMessage(e) ?: codeErrorMessage(e) ?: "Couldn't send a new code. Try again."
                    } finally {
                        busy = false
                    }
                }
            },
        ) { Text(retries.label("resend", RESEND_COPY, retryNow)) }
        if (sent) Text("Sent.", modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        onBack?.let { TextButton(enabled = !busy, onClick = it) { Text("Use a different email") } }
    }
}

@Composable
private fun VerifyEmailDialog(
    repo: DossierMDRepository,
    email: String,
    enabled: Boolean,
    onVerified: suspend () -> Unit,
    onDismiss: () -> Unit,
    onIssued: () -> Unit = {},
) {
    com.dossiermd.ui.design.FormDialog(
        onDismissRequest = onDismiss,
        confirmButton = {},
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Verify email") },
        text = { EmailCodeField(repo, email, enabled, changingEmail = false, onConfirmed = onVerified, onIssued = onIssued) },
    )
}

/** Change the account (sign-in) email — Android twin of the web SecurityCards EmailCard and iOS
 *  AccountDialogs.swift `ChangeEmailDialog` (its caller is SecurityScreen.swift's `vm.logout()`).
 *  On success the caller signs out (token_version was bumped); the user re-logs in with the
 *  new address. Both old + new addresses are emailed by the server. Signing out deletes the
 *  entries still queued on this device, so the dialog names them first ([unsentEntriesWarning]). */
@Composable
fun ChangeEmailDialog(
    repo: DossierMDRepository,
    onChanged: () -> Unit,
    onDismiss: () -> Unit,
    pendingEmail: String? = null,
    enabled: Boolean = true,
    onIssued: () -> Unit = {},
    familyId: String? = null,
    me: com.dossiermd.data.Me? = null,
) {
    val owner = rememberSigninCodeState(repo)
    // The sign-in address is a way back in: a passkey-only account confirms it with its passkey.
    val totpStatus by load(Unit) { repo.api.twofaStatus() }
    val reauth = rememberReauthPasskey(repo.api, me = me, twoFactorEnabled = totpStatus?.getOrNull()?.enabled)
    val dismissOwner: () -> Unit = { owner.clear(); onDismiss() }
    val retries = rememberAuthRetryState(formEpoch(repo))
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    var email by remember { mutableStateOf("") }
    var current by rememberUntilLock { "" }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var pending by remember { mutableStateOf(pendingEmail) }
    val valid = enabled && !OfflineState.offline && email.isNotBlank() && current.isNotBlank()
    val queue = remember(repo) { runCatching { repo.offlineQueue() }.getOrNull() }
    val queued = rememberQueuedWriteCount(queue)

    // The canonical form dialog: the platform's wrap-content width re-measures floating
    // text-field labels without end (design/FormDialog.kt).
    com.dossiermd.ui.design.FormDialog(
        onDismissRequest = dismissOwner,
        confirmButton = {
            if (pending == null) TextButton(
                enabled = valid && !busy && !owner.busy && (owner.ready || retries.canRetry("email", retryNow)),
                onClick = {
                    if (!valid || busy || owner.busy || (!owner.ready && !retries.canRetry("email"))) return@TextButton
                    val password = current // read once: a lock empties the field while this runs
                    busy = true
                    error = null
                    scope.launch {
                        try {
                            val response = reauth.send(familyId) { passkey -> owner.attempt { proof ->
                                val body = ChangeEmailRequest(email.trim(), password, preauth_nonce = proof?.nonce, attempt_grant = proof?.grant, totp_code = owner.factor.ifBlank { null },
                                    passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion)
                                // A login whose password is never sent proves it and rebuilds its
                                // record under the new address on this device.
                                (if (repo.zeroKnowledgeAccount()) repo.opaqueEmailChange(me?.email ?: repo.api.me().email, body) else repo.api.changeEmail(body)).also {
                                    if (!it.isSuccessful) throw retrofit2.HttpException(it)
                                }
                            } }
                            retries.clear("email")
                            when (response.code()) {
                                204 -> onChanged()
                                202 -> {
                                    pending = response.body()?.pending_email
                                        ?: throw IllegalStateException("Missing pending email")
                                    current = ""
                                    onIssued()
                                }
                                else -> throw IllegalStateException("Unconfirmed email change")
                            }
                        } catch (e: kotlinx.coroutines.CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            retries.record("email", e)
                            error = authRetryMessage(e) ?: securityHoldMessage(e) ?: (e as? ReauthPasskeyRefusal)?.message
                                ?: (e as? com.dossiermd.security.OpaqueAccount.Refusal)?.message
                                ?: (e as? retrofit2.HttpException)?.let(::reauthFactorMessage) ?: if (outcomeUnknown(e)) CHANGE_EMAIL_UNCONFIRMED
                            else "Couldn't change email — check your password, or it may be in use."
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text(retries.label("email", "Save", retryNow)) }
        },
        dismissButton = { TextButton(onClick = dismissOwner) { Text("Cancel") } },
        title = { Text("Change email") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText(
                    "You'll be signed out; sign back in with the new address. Both your old and " +
                        "new addresses are emailed to confirm.",
                )
                val target = pending
                if (target != null) {
                    SignOutQueueNote(queued, style = MaterialTheme.typography.bodySmall)
                    EmailCodeField(
                        repo, target, enabled, changingEmail = true,
                        onConfirmed = { onChanged() },
                        onBack = { pending = null; error = null; onIssued() },
                        onIssued = onIssued,
                    )
                } else {
                    OutlinedTextField(
                        value = email,
                        onValueChange = { email = it },
                        label = { Text("New email address") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = current,
                        onValueChange = { current = it },
                        label = { Text("Current password") },
                        singleLine = true,
                        visualTransformation = PasswordVisualTransformation(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    ReauthPasskeyNote(reauth)
                    SignOutQueueNote(queued, style = MaterialTheme.typography.bodySmall)
                    SigninCodeEntry(repo, owner, enabled = !busy && enabled)
                    error?.let {
                        Text(retries.errorMessage(it, retryNow, "email"), color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        },
    )
}

/**
 * Standalone intimacy quick-log — record sexual activity for a day with no period/cycle
 * context. Twin of the web LogIntimacyDialog; posts only the `sexual_activity` field.
 *
 * A one-tap two-choice fact stays a small dialog by decision — the design's [FormDialog],
 * never a raw Material `AlertDialog` and not a full page. What changed is the write: it is a
 * **quick log**, so a tap with no signal is captured in the
 * encrypted queue with its own idempotency key and replayed later, and the dialog says so in
 * place rather than closing. Before this it called `repo.api.logIntimacy` inside a
 * `runCatching` and dismissed whatever came back: offline the entry was lost after a silent
 * 10–20 s wait on the socket timeout, and a server rejection (a future day is a 422) read as a
 * save. A saved entry now keeps its receipt and history link in view.
 *
 * The person is the caller's own — the shell passes `selfMemberId`, as the web twin does. This
 * is never logged against whichever profile is selected elsewhere in the app.
 */
@Composable
fun IntimacyDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    onDismiss: () -> Unit,
    memberName: String? = null,
    onViewHistory: (() -> Unit)? = null,
) {
    // One retained keyed attempt: the day and choice freeze once tapped, and Retry resends that
    // exact entry. TWIN: web LogIntimacyDialog / iOS AccountDialogs.swift IntimacyDialog.
    val write = rememberCreateFormWrite(repo, familyId, "intimacy/$memberId")
    val locked = write.editsLocked
    val close = leaveGuard(write, busy = write.busy, onDismiss = onDismiss)
    // The server rejects a future day (`IntimacyLogCreate._no_future`), so the picker does not
    // offer one — the same bound the web twin passes as `max={today()}`.
    val today = remember { java.time.LocalDate.now(displayZone()).toString() }
    var date by remember { mutableStateOf(today) }
    var choice by remember { mutableStateOf<String?>(null) }
    var receipt by remember { mutableStateOf<CaptureReceipt?>(null) }
    val captureRead = rememberPendingCaptures(repo, familyId, repo.offlineScope()?.first.orEmpty())
    val captures = captureRead.writes
    val refusals = intimacyRefusals(captures, familyId, memberId)
    val refused = refusalToSupersede(refusals, receipt?.key, date)
    LaunchedEffect(captures, captureRead.ready) {
        if (captureRead.ready && receipt != null && receipt?.outcome != QuickLogOutcome.SYNCED && captures.none { it.idempotencyKey == receipt?.key }) receipt = null
    }

    // One send path for both choices (a lambda, so its keyed write is this dialog's own).
    val log: (String) -> Unit = log@{ activity ->
        if (locked) return@log
        choice = activity
        var captured: CaptureReceipt? = null
        val body = IntimacyLogCreate(memberId, date, activity)
        // A reviewed refusal is replaced by this new intent (its own key), never re-keyed.
        val superseded = refused
        write.runKeyed(write.snapshotFor(repo, familyId, memberId, "intimacy-log", body),
            write = { frozen ->
                captured = captureWithReceipt { replaceReviewed(repo, superseded) {
                    repo.logIntimacy(frozen.owner.familyId, frozen.decoded<IntimacyLogCreate>(), idempotencyKey = frozen.key)
                } }
                captured!!.outcome
            },
            onSuccess = {
                // Captured offline: this dialog is a shell overlay with no list behind it to
                // carry the receipt, so it stays open to say where the entry went. The queued
                // row is already in Home's "Waiting to send" card and All entries.
                receipt = captured
            },
        )
    }

    com.dossiermd.ui.design.FormDialog(
        // Covers the scrim tap and Back: neither may abandon a write already in flight, and an
        // unresolved one asks first.
        onDismissRequest = close,
        confirmButton = { if (receipt != null) TextButton(onClick = onDismiss) { Text("Done") } },
        dismissButton = {
            if (receipt == null) {
                TextButton(onClick = close, enabled = !write.busy) { Text("Cancel") }
            }
        },
        title = { Text("Log intimacy") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText("Record sexual activity for a day.")
                MutedText("Saved in Intimacy, and never included in reports or shares.")
                onViewHistory?.let { view ->
                    TextButton(onClick = view, enabled = !write.busy) { Text("View intimacy history") }
                }
                // The add sheet is reached from anywhere and names whoever is selected there,
                // which is not who this writes for — so say whose log it is, the way the
                // reading form does.
                memberName?.let { MutedText("Recording for $it") }
                receipt?.text(captures)?.let { text ->
                    Text(
                        text,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier
                            .fillMaxWidth()
                            .semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
                refusals.forEach { refusedEntry ->
                    val draft = refusedEntry.decodedBody<IntimacyLogCreate>()
                    RefusedCaptureReceipt(repo, refusedEntry, "Intimacy refused", "entry",
                        reviewLabel = "Review entry", onReview = {
                            if (!locked) {
                                date = draft.logged_on; choice = draft.sexual_activity
                                receipt = CaptureReceipt(refusedEntry.idempotencyKey, QuickLogOutcome.CAPTURED)
                            }
                        })
                    MutedText("Recorded choice: ${draft.sexual_activity.orEmpty()} · ${fmtDate(draft.logged_on)}")
                }
                if (receipt == null || refused != null) {
                    DateField("Date", date, maxDate = today, enabled = !locked) { date = it }
                    FormActionMessage(write.error, onRetry = write.retryAction,
                        failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = { log("protected") },
                            enabled = !locked,
                            modifier = Modifier.weight(1f),
                        ) { Text(if (write.busy && choice == "protected") "Saving…" else "Protected") }
                        OutlinedButton(
                            onClick = { log("unprotected") },
                            enabled = !locked,
                            modifier = Modifier.weight(1f),
                        ) { Text(if (write.busy && choice == "unprotected") "Saving…" else "Unprotected") }
                    }
                }
            }
        },
    )
}

/** The refused entry a save replaces: the one under review, else a refusal for the SAME day — a
 * fresh open that never tapped Review must not leave the refused copy beside a duplicate. */
internal fun refusalToSupersede(refusals: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>,
    receiptKey: String?, date: String) =
    refusals.firstOrNull { it.idempotencyKey == receiptKey }
        ?: refusals.firstOrNull {
            runCatching { it.decodedBody<IntimacyLogCreate>().logged_on }.getOrNull() == date
        }

// TWIN: iOS Screens/AccountDialogs.swift intimacyRefusals. Review survives dialog recreation
// and never exposes another person's stored refusal.
internal fun intimacyRefusals(writes: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>,
    familyId: String, memberId: String) = writes.filter {
    it.familyId == familyId && it.kind == "intimacy" && it.failureStatus != null &&
        AppGson.fromJson(it.bodyJson, IntimacyLogCreate::class.java).member_id == memberId
}

// TWIN: web/src/components/SecurityCards.tsx ↔ iOS Screens/TwoFactorSettings.swift twofaEnableError.
internal fun twofaEnableError(error: Throwable): String {
    authRetryMessage(error)?.let { return it }
    if (error is com.dossiermd.data.ChangeNotSaved) return error.message!!
    if (error is com.dossiermd.data.offline.KnownOfflineException) return OFFLINE_WRITE_MESSAGE
    if (passwordWriteOutcomeUnknown(error)) return UNCONFIRMED_WRITE_MESSAGE
    val http = error as? retrofit2.HttpException
    if (http?.code() == 422) return "Enter your current password and the 6-digit code from your app."
    return http?.let(::authDetail) ?: "Could not enable two-factor authentication."
}

// TWIN: web/src/components/SecurityCards.tsx ↔ iOS Screens/TwoFactorSettings.swift twofaDisableError.
internal fun twofaDisableError(error: Throwable): String {
    authRetryMessage(error)?.let { return it }
    if (error is com.dossiermd.data.ChangeNotSaved) return error.message!!
    if (error is com.dossiermd.data.offline.KnownOfflineException) return OFFLINE_WRITE_MESSAGE
    if (passwordWriteOutcomeUnknown(error)) return UNCONFIRMED_WRITE_MESSAGE
    val http = error as? retrofit2.HttpException
    if (http?.code() == 422) return "Enter the 6-digit code from your app or a recovery code."
    return http?.let(::authDetail) ?: "Invalid code."
}

/** Two refreshes that may settle an earlier change, the change's own deadline, then the two that may
 *  ask what became of it (DossierMDRepository.replaceSession). Ending earlier would drop recovery
 *  codes that did arrive. TWIN: iOS `factorChangeDeadline`. */
private const val FACTOR_CHANGE_DEADLINE_MS = OfflinePolicy.FORM_WRITE_DEADLINE_MS + 4 * OfflinePolicy.READ_DEADLINE_MS

private fun recoveryStepOf(answer: com.dossiermd.data.TwoFAEnableResponse?): RecoveryStep =
    answer?.let { recoveryStepFrom(it.recovery_codes, it.recovery_generation) } ?: recoveryStepNotShown()

/** Two-factor (TOTP) enrolment/management — Android twin of the web Settings TwoFactorCard. */
@Composable
internal fun TwoFactorSettings(repo: DossierMDRepository) {
    val owner = rememberSigninCodeState(repo)
    val retries = rememberAuthRetryState(formEpoch(repo))
    val retryNow = authRetryNow()
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    val status by load(refresh) { repo.api.twofaStatus() }
    val enabled = status?.getOrNull()?.enabled == true
    // Kept at a lock: the person leaves for their authenticator app with it, and it does nothing
    // until the password confirms it.
    var setup by remember { mutableStateOf<com.dossiermd.data.TwoFASetupResponse?>(null) }
    var code by rememberUntilLock { "" }
    var password by rememberUntilLock { "" }
    // ↔ web lib/twoFactorRecovery.ts ↔ iOS UI/TwoFactorRecovery.swift: codes and generation live
    // only here, after the replacement session published.
    var recovery by remember { mutableStateOf<RecoveryStep?>(null) }
    var reissueCode by rememberUntilLock { "" }
    var acknowledging by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    val write = rememberFormWrite(repo)
    val busy = write.busy
    var enableUnknown by remember { mutableStateOf(false) }
    var checkedEnableStatus by remember { mutableStateOf<Result<Boolean>?>(null) }
    fun checkEnableStatus() {
        checkedEnableStatus = null
        scope.launch {
            checkedEnableStatus = try {
                Result.success(kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.SESSION_DEADLINE_MS) {
                    repo.rawApi.twofaStatus().enabled
                })
            } catch (failure: Exception) {
                if (failure is kotlinx.coroutines.CancellationException && failure !is kotlinx.coroutines.TimeoutCancellationException) throw failure
                Result.failure(failure)
            }
        }
    }
    fun enable() {
        if ((!owner.ready && !retries.canRetry("enable"))) return
        var codes: RecoveryStep? = null
        write.run("Could not enable two-factor authentication.", write = {
            try { codes = owner.attempt { proof -> recoveryStepOf(repo.twofaEnable(com.dossiermd.data.TwoFAEnableRequest(code.trim(), password, proof?.nonce, proof?.grant))) } }
            catch (failure: Exception) {
                retries.record("enable", failure)
                if (failure is kotlinx.coroutines.CancellationException && failure !is kotlinx.coroutines.TimeoutCancellationException) throw failure
                if (authRetryMessage(failure) == null && passwordWriteOutcomeUnknown(failure)) {
                    enableUnknown = true
                    checkEnableStatus()
                }
                if (failure is kotlinx.coroutines.CancellationException) throw failure
                throw IllegalStateException(twofaEnableError(failure), failure)
            }
        }, onSuccess = {
            retries.clear("enable")
            recovery = codes; setup = null; code = ""; password = ""; enableUnknown = false
            refresh++; msg = "Enabled."
        }, FACTOR_CHANGE_DEADLINE_MS)
    }

    Text("Two-factor authentication", style = MaterialTheme.typography.bodyLarge)
    MutedText("Require a one-time code from an authenticator app at sign-in.")
    msg?.let { MutedText(it) }
    write.error?.let { com.dossiermd.ui.design.WriteError(retries.errorMessage(it, retryNow, "enable", "disable", "setup", "reissue")) }
    if (enableUnknown) {
        when {
            checkedEnableStatus == null -> CircularProgressIndicator(Modifier.size(18.dp))
            checkedEnableStatus?.getOrNull() == true -> MutedText("Two-factor authentication is on, but the recovery codes weren't received. Press Get recovery codes to replace them and see the codes that work.")
            checkedEnableStatus?.getOrNull() == false -> MutedText("Two-factor authentication is off. Press Confirm & enable to try again.")
            else -> {
                MutedText("Two-factor status couldn't be checked. Connect to the internet and try again.")
                TextButton(onClick = ::checkEnableStatus) { Text("Retry") }
            }
        }
    }

    // Explicit acknowledgement of exactly the shown generation, with the published session.
    fun finishRecovery() {
        val step = recovery ?: return
        val body = acknowledgeBody(step) ?: return
        acknowledging = true
        recovery = step.copy(phase = RecoveryPhase.SENDING)
        scope.launch {
            val status = try { repo.api.twofaAcknowledge(body); 204 }
            catch (failure: retrofit2.HttpException) { failure.code() }
            catch (failure: Exception) {
                if (failure is kotlinx.coroutines.CancellationException) throw failure
                0
            }
            acknowledging = false
            val next = recovery?.let { afterAcknowledge(it, status) }
            recovery = if (next?.phase == RecoveryPhase.DONE) null else next
            if (status == 204 || status == 409) refresh++
        }
    }
    recovery?.let { step ->
        if (step.phase == RecoveryPhase.REPLACED) MutedText(RECOVERY_REPLACED)
        if (step.phase == RecoveryPhase.NOT_SHOWN) MutedText(RECOVERY_NOT_SHOWN)
        if (step.codes.isNotEmpty()) SectionCard("Save your recovery codes") {
            MutedText("Each works once if you lose your device — store them safely; shown only now.")
            step.codes.forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
            // The whole row (box and label) is one toggle, so tapping the label checks it.
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().toggleable(
                    value = step.saved,
                    enabled = step.phase != RecoveryPhase.SENDING,
                    role = androidx.compose.ui.semantics.Role.Checkbox,
                    onValueChange = { checked -> recovery = recovery?.copy(saved = checked) },
                ),
            ) {
                androidx.compose.material3.Checkbox(
                    checked = step.saved,
                    enabled = step.phase != RecoveryPhase.SENDING,
                    onCheckedChange = null,
                )
                Text(RECOVERY_SAVED_LABEL, style = MaterialTheme.typography.bodyMedium)
            }
            if (step.phase == RecoveryPhase.RETRY) MutedText(RECOVERY_ACK_RETRY)
            TextButton(enabled = canFinish(step) && !acknowledging, onClick = ::finishRecovery) { Text(RECOVERY_FINISH) }
        }
    }

    when {
        status == null -> CircularProgressIndicator(Modifier.size(18.dp))
        status?.isFailure == true -> {
            MutedText("Two-factor status couldn't be checked. Connect to the internet and try again.")
            OutlinedButton(onClick = { refresh++ }, modifier = Modifier.fillMaxWidth()) { Text("Retry") }
        }
        enabled && !enableUnknown -> {
            Text("On — codes are required at sign-in.", style = MaterialTheme.typography.bodyMedium)
            OutlinedTextField(
                value = code,
                onValueChange = { code = it },
                label = { Text("Enter a current code to disable") },
                enabled = !busy,
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            SigninCodeEntry(repo, owner, enabled = !busy, showFactor = false)
            com.dossiermd.ui.design.DossierTextField(password, label = "Current password", onChange = { password = it }, password = true, enabled = !busy)
            OutlinedButton(
                enabled = !busy && !owner.busy && code.isNotBlank() && password.isNotBlank() && (owner.ready || retries.canRetry("disable", retryNow)),
                onClick = {
                    if (busy || owner.busy || password.isBlank() || (!owner.ready && !retries.canRetry("disable"))) return@OutlinedButton
                    msg = null
                    write.run("Could not disable two-factor authentication.", write = {
                        try { owner.attempt { proof -> repo.twofaDisable(com.dossiermd.data.TwoFACodeRequest(code.trim(), proof?.nonce, proof?.grant, password)) } }
                        catch (failure: Exception) {
                            retries.record("disable", failure)
                            if (failure is kotlinx.coroutines.CancellationException && failure !is kotlinx.coroutines.TimeoutCancellationException) throw failure
                            if (authRetryMessage(failure) == null && passwordWriteOutcomeUnknown(failure)) refresh++
                            if (failure is kotlinx.coroutines.CancellationException) throw failure
                            throw IllegalStateException(twofaDisableError(failure), failure)
                        }
                    }, onSuccess = { retries.clear("disable"); code = ""; password = ""; recovery = null; refresh++; msg = "Disabled." }, FACTOR_CHANGE_DEADLINE_MS)
                },
                modifier = Modifier.fillMaxWidth(),
            ) { Text(retries.label("disable", "Disable", retryNow)) }
            // "Get new recovery codes": a new explicit mutation with fresh password + factor proof,
            // never a retry of an earlier enable. ↔ web SecurityCards ↔ iOS TwoFactorSettings.
            MutedText(RECOVERY_REISSUE_WARNING)
            OutlinedTextField(
                value = reissueCode,
                onValueChange = { reissueCode = it },
                label = { Text("Code for new recovery codes") },
                enabled = !busy,
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedButton(
                enabled = !busy && !owner.busy && reissueCode.isNotBlank() && password.isNotBlank() && (owner.ready || retries.canRetry("reissue", retryNow)),
                onClick = {
                    if (busy || owner.busy || password.isBlank() || (!owner.ready && !retries.canRetry("reissue"))) return@OutlinedButton
                    msg = null
                    var step: RecoveryStep? = null
                    write.run("Could not create new recovery codes.", write = {
                        try { step = owner.attempt { proof -> recoveryStepOf(repo.twofaEnable(com.dossiermd.data.TwoFAEnableRequest(reissueCode.trim(), password, proof?.nonce, proof?.grant))) } }
                        catch (failure: Exception) {
                            retries.record("reissue", failure)
                            if (failure is kotlinx.coroutines.CancellationException) throw failure
                            throw IllegalStateException(twofaEnableError(failure), failure)
                        }
                    }, onSuccess = { retries.clear("reissue"); recovery = step; reissueCode = ""; password = ""; refresh++ }, FACTOR_CHANGE_DEADLINE_MS)
                },
                modifier = Modifier.fillMaxWidth(),
            ) { Text(retries.label("reissue", RECOVERY_GET_NEW, retryNow)) }
        }
        setup != null -> {
            MutedText("Scan this with your authenticator app, then enter the 6-digit code. Or type the secret in manually.")
            val qr = remember(setup!!.uri) { qrBitmap(setup!!.uri) }
            qr?.let { bmp ->
                androidx.compose.foundation.Image(
                    bitmap = bmp.asImageBitmap(),
                    contentDescription = "Two-factor QR code",
                    modifier = Modifier.size(200.dp).padding(vertical = 4.dp),
                )
            }
            Text(setup!!.secret, style = MaterialTheme.typography.bodyMedium)
            // ↔ iOS Screens/TwoFactorSettings.swift: only the protected Copy path.
            OutlinedButton(
                enabled = !busy,
                modifier = Modifier.semantics { contentDescription = "Copy setup secret" },
                onClick = {
                    copyShareText(context, "Setup secret", setup!!.secret, sensitive = true)
                    msg = "Secret copied"
                },
            ) { Text("Copy") }
            OutlinedTextField(
                value = code,
                onValueChange = { code = it },
                label = { Text("Code from app") },
                enabled = !busy,
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = password,
                onValueChange = { password = it },
                label = { Text("Current password") },
                visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                enabled = !busy,
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            SigninCodeEntry(repo, owner, enabled = !busy, showFactor = false)
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(
                    enabled = !busy && !owner.busy && code.isNotBlank() && password.isNotEmpty() && (owner.ready || retries.canRetry("enable", retryNow)),
                    onClick = {
                        if (busy) return@OutlinedButton
                        msg = null
                        enable()
                    },
                    modifier = Modifier.weight(1f),
                ) { Text(retries.label("enable", if (enableUnknown && checkedEnableStatus?.getOrNull() == true) "Get recovery codes" else "Confirm & enable", retryNow)) }
                TextButton(enabled = !busy && !enableUnknown, onClick = { owner.clear(); retries.clear(); write.clear(); setup = null; code = ""; password = "" }) { Text("Cancel") }
            }
        }
        else -> {
            // Setup needs the current password; it writes only a pending secret.
            com.dossiermd.ui.design.DossierTextField(password, label = "Current password", onChange = { password = it }, password = true, enabled = !busy)
            OutlinedButton(
                enabled = !busy && password.isNotEmpty() && retries.canRetry("setup", retryNow),
                onClick = {
                    if (busy || password.isEmpty() || !retries.canRetry("setup")) return@OutlinedButton
                    msg = null
                    write.run("Could not start setup.", write = {
                        try { setup = repo.twofaSetup(com.dossiermd.data.TwoFASetupRequest(current_password = password)) }
                        catch (failure: Exception) {
                            retries.record("setup", failure)
                            throw if (authRetryMessage(failure) != null) IllegalStateException(authRetryMessage(failure), failure) else passwordWriteFailure(failure,
                                (failure as? retrofit2.HttpException)?.let(::authDetail) ?: "Could not start setup.")
                        }
                    }, onSuccess = { retries.clear("setup") })
                },
                modifier = Modifier.fillMaxWidth(),
            ) { Text(retries.label("setup", "Set up two-factor authentication", retryNow)) }
        }
    }
}

/** Bumped by the SSE `devices` event (a session signed in / was revoked elsewhere) so an
 *  open Security screen's devices list reloads live. Web twin: RealtimeBridge invalidating
 *  the ["devices"] query. */
object DevicesRefresh {
    var version by mutableStateOf(0)
    fun bump() {
        version++
    }
}

/** Generate a QR bitmap for a string (e.g. an otpauth:// URI) on-device — no network. */
fun qrBitmap(content: String, size: Int = 480): android.graphics.Bitmap? = runCatching {
    val matrix = com.google.zxing.qrcode.QRCodeWriter()
        .encode(content, com.google.zxing.BarcodeFormat.QR_CODE, size, size)
    val bmp = android.graphics.Bitmap.createBitmap(size, size, android.graphics.Bitmap.Config.RGB_565)
    for (x in 0 until size) for (y in 0 until size) {
        bmp.setPixel(x, y, if (matrix[x, y]) android.graphics.Color.BLACK else android.graphics.Color.WHITE)
    }
    bmp
}.getOrNull()

/** [sent]: the request that binds the new key went out, so a lost answer may have bound it.
 *  TWIN: iOS SecurityScreen.swift secretKeyFailureMessage. */
internal fun secretKeyFailureMessage(e: Throwable, sent: Boolean): String = when {
    e is com.dossiermd.data.ChangeNotSaved -> e.message!!
    sent && outcomeUnknown(e) -> SECRET_KEY_UNCONFIRMED
    else -> reauthRefusalMessage(e) ?: "Could not activate Secret Key — check your password."
}

/** Key custody card: parity with web `SecurityCards.tsx` and iOS `SecurityScreen`. */
@Composable
internal fun ZeroKnowledgeCustodyCard(
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    userEmail: String,
    canManage: Boolean,
    offline: Boolean,
    me: com.dossiermd.data.Me? = null,
) {
    val scope = rememberCoroutineScope()
    var refreshTick by remember { mutableStateOf(0) }
    // Every change here proves the password by an OPAQUE exchange on this device; the enrolled
    // second factor rides the step that carries that proof.
    val totpStatus by load(familyId) { repo.api.twofaStatus() }
    val totpEnabled = totpStatus?.getOrNull()?.enabled == true
    val reauth = rememberReauthPasskey(repo.api, me = me, twoFactorEnabled = totpStatus?.getOrNull()?.enabled)
    var factorCode by rememberUntilLock { "" }
    var busy by remember { mutableStateOf(false) }
    // Waits for the unlock: the person saves this key in another app before activating it.
    var previewSecretKey by remember { mutableStateOf<String?>(null) }
    // An activation of that key has no known outcome: the account may already need it.
    var keyUnconfirmed by remember { mutableStateOf(false) }
    var currentSecretKey by rememberUntilLock { "" }
    var confirmPassword by rememberUntilLock { "" }
    var errorMsg by remember { mutableStateOf<String?>(null) }
    // The strict-mode value being confirmed in the password prompt; null = prompt closed.
    var strictPrompt by remember { mutableStateOf<Boolean?>(null) }
    var strictPassword by rememberUntilLock { "" }
    var strictSecretKey by rememberUntilLock { "" }
    var strictError by remember { mutableStateOf<String?>(null) }
    val vaultKeys by load(familyId to refreshTick) { repo.api.vaultKeys() }
    val epochState by load("epoch-$familyId" to refreshTick) { repo.api.vaultEpoch() }
    // A re-read that fails must not hide a new Secret Key the server may already require.
    val lastKeys = remember { arrayOfNulls<com.dossiermd.data.VaultKeysOut>(1) }
    val vk = vaultKeys?.getOrNull()?.also { lastKeys[0] = it }
        ?: lastKeys[0]?.takeIf { previewSecretKey != null } ?: return
    val epochOut = epochState?.getOrNull()
    val fk = vk.family_keys.orEmpty().firstOrNull { it.family_id == familyId } ?: return

    val appContext = androidx.compose.ui.platform.LocalContext.current.applicationContext
    // The server answered and has no recovery key: leaving strict mode only unblocks AI assistants.
    val noServerRecovery = epochOut != null && epochOut.pub_recovery.isNullOrBlank()
    val strictLabel = { nextStrict: Boolean ->
        when {
            nextStrict -> CUSTODY_TURN_OFF_RECOVERY
            noServerRecovery -> CUSTODY_ALLOW_ASSISTANTS
            else -> CUSTODY_TURN_ON_RECOVERY
        }
    }
    // The visible copy is the web card's (ui/StrictModeToggle.kt); keep the strings identical.
    SectionCard(CUSTODY_CARD_TITLE) {
        if (fk.strict_tno || fk.recovery_escrow_active) {
            Text(
                if (fk.strict_tno) CUSTODY_RECOVERY_OFF else CUSTODY_RECOVERY_ACTIVE,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
            )
        }
        MutedText(
            when {
                fk.strict_tno -> CUSTODY_RECOVERY_OFF_NOTE
                fk.recovery_escrow_active -> CUSTODY_RECOVERY_ACTIVE_NOTE
                else -> CUSTODY_STANDARD_NOTE
            },
        )
        if (fk.recovery_escrow_stale) {
            Text(
                RecoveryEscrowCopy.escrow_stale,
                style = MaterialTheme.typography.bodySmall,
                fontWeight = FontWeight.Medium,
            )
        }
        if (canManage && (fk.strict_tno || fk.recovery_escrow_active || !epochOut?.pub_recovery.isNullOrBlank())) {
            // The server takes this change only with proof of the current password, so the
            // button opens the confirmation below and sends nothing itself.
            OutlinedButton(
                enabled = !busy && !offline,
                onClick = {
                    errorMsg = null
                    strictError = null
                    strictPrompt = fk.recovery_escrow_active
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(strictLabel(fk.recovery_escrow_active))
            }
        }
        if (canManage) {
            ExpandSection("Advanced") {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        if (vk.has_secret_key) SECRET_KEY_ON else SECRET_KEY_TITLE,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    MutedText(SECRET_KEY_NOTE)
                    if (previewSecretKey == null) {
                        OutlinedButton(
                            enabled = !busy && !offline,
                            onClick = {
                                errorMsg = null
                                previewSecretKey = com.dossiermd.security.TnoCrypto.generateClientSecretKey()
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text(if (vk.has_secret_key) SECRET_KEY_REPLACE else SECRET_KEY_ADD)
                        }
                    }
                }
            }
        }
        previewSecretKey?.let { sk ->
            MutedText("Save this Secret Key somewhere safe before activating it. You will need it with your password when you sign in:")
            Text(sk, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.Medium)
            // ↔ iOS SecurityScreen: the key is not selectable, so this protected Copy is its only copy path.
            var copied by remember(sk) { mutableStateOf(false) }
            TextButton(onClick = { copyShareText(appContext, "Secret Key", sk, sensitive = true); copied = true }) {
                Text(if (copied) "Secret Key copied" else "Copy Secret Key")
            }
            if (keyUnconfirmed && errorMsg != SECRET_KEY_UNCONFIRMED) MutedText(SECRET_KEY_UNCONFIRMED)
            if (vk.has_secret_key) {
                OutlinedTextField(
                    value = currentSecretKey,
                    onValueChange = { currentSecretKey = it },
                    label = { Text(STRICT_PROMPT_SECRET_KEY_LABEL) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            OutlinedTextField(
                value = confirmPassword,
                onValueChange = { confirmPassword = it },
                label = { Text("Confirm current password") },
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            SecondFactorFields(totpEnabled, factorCode, { factorCode = it }, reauth, !busy)
            OutlinedButton(
                enabled = !busy && !offline && confirmPassword.isNotEmpty() &&
                    (!totpEnabled || factorCode.isNotBlank()) &&
                    (!vk.has_secret_key || currentSecretKey.isNotBlank()),
                onClick = {
                    // Read once: a lock empties the fields while this runs, and an empty password
                    // here would become the account's password.
                    val password = confirmPassword
                    val oldSecretKey = currentSecretKey.trim()
                    val code = factorCode
                    busy = true
                    errorMsg = null
                    scope.launch {
                        var activating = false
                        runCatching {
                            val st = com.dossiermd.security.TnoCrypto.opaqueClientStartLogin(
                                password = password,
                                userIdentity = userEmail.trim().lowercase(java.util.Locale.ROOT),
                                secretKey = if (vk.has_secret_key) oldSecretKey else null,
                            )
                            val (blindScalar, blindedElem) = com.dossiermd.security.TnoCrypto.oprfBlind(
                                password,
                                secretKey = sk,
                            )
                            val step1 = repo.api.setStrictTno(
                                com.dossiermd.data.StrictTnoIn(
                                    family_id = familyId,
                                    rebind_blinded_element = com.dossiermd.security.TnoCrypto.b64uEncode(blindedElem),
                                    rebind_ke1 = com.dossiermd.security.TnoCrypto.b64uEncode(st.ke1),
                                ),
                            )
                            val oldMuk: ByteArray
                            val rebindCeremonyId: String?
                            val rebindKe3: String?
                            if (!step1.rebind_ke2.isNullOrBlank()) {
                                val fin = com.dossiermd.security.TnoCrypto.opaqueClientFinishLogin(
                                    st,
                                    com.dossiermd.security.TnoCrypto.b64uDecode(step1.rebind_ke2),
                                )
                                com.dossiermd.security.TnoCrypto.zeroize(fin.sessionKey)
                                oldMuk = fin.muk
                                rebindCeremonyId = step1.rebind_ceremony_id
                                rebindKe3 = com.dossiermd.security.TnoCrypto.b64uEncode(fin.ke3)
                            } else {
                                val loginStart = repo.rawApi.opaqueLoginStart(
                                    com.dossiermd.data.OpaqueLoginStartIn(
                                        email = userEmail.trim(),
                                        ke1 = com.dossiermd.security.TnoCrypto.b64uEncode(st.ke1),
                                    ),
                                )
                                val fin = com.dossiermd.security.TnoCrypto.opaqueClientFinishLogin(
                                    st,
                                    com.dossiermd.security.TnoCrypto.b64uDecode(loginStart.ke2),
                                )
                                com.dossiermd.security.TnoCrypto.zeroize(fin.sessionKey)
                                oldMuk = fin.muk
                                rebindCeremonyId = null
                                rebindKe3 = null
                            }
                            val rebindBody = com.dossiermd.security.VaultCustody.buildSecretKeyRebind(
                                familyId = familyId,
                                strictTno = fk.strict_tno,
                                oldMuk = oldMuk,
                                password = password,
                                email = userEmail,
                                newSecretKey = sk,
                                blindScalar = blindScalar,
                                evaluatedElementB64 = requireNotNull(step1.rebind_evaluated_element),
                                serverPublicKeyB64 = requireNotNull(step1.rebind_server_public_key),
                                credVersion = requireNotNull(step1.rebind_cred_version),
                                vaultKeys = vk,
                                rebindCeremonyId = rebindCeremonyId,
                                rebindKe3 = rebindKe3,
                            )
                            val body = reauth.secondFactor(familyId, code).on(rebindBody)
                            activating = true
                            repo.activateSecretKey(body)
                        }.onSuccess {
                            confirmPassword = ""
                            currentSecretKey = ""
                            factorCode = ""
                            previewSecretKey = null
                            keyUnconfirmed = false
                            refreshTick++
                        }.onFailure { e ->
                            if (e is kotlinx.coroutines.CancellationException) throw e
                            reauth.learn(e)
                            errorMsg = secretKeyFailureMessage(e, activating)
                            if (activating && outcomeUnknown(e)) {
                                keyUnconfirmed = true
                                refreshTick++
                            }
                        }
                        busy = false
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(if (busy) "Activating…" else "Activate Secret Key")
            }
            OutlinedButton(
                enabled = !busy,
                onClick = {
                    previewSecretKey = null
                    keyUnconfirmed = false
                    confirmPassword = ""
                    currentSecretKey = ""
                    factorCode = ""
                    errorMsg = null
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(if (keyUnconfirmed) SECRET_KEY_SAVED else "Cancel")
            }
        }
        errorMsg?.let { err ->
            Text(err, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
        }
    }
    strictPrompt?.let { nextStrict ->
        val closePrompt: () -> Unit = {
            strictPrompt = null
            strictPassword = ""
            strictSecretKey = ""
            factorCode = ""
            strictError = null
        }
        // The recovery copy that re-enabling 72-hour recovery stores, sealed on this device.
        // Fail closed: no known origin, no pinned recovery key, no escrow (and no change sent).
        val sealRecoveryCopy: suspend () -> String? = {
            val pubRec = epochOut?.pub_recovery
            if (pubRec.isNullOrBlank()) {
                throw StrictModeRecoveryException(STRICT_RECOVERY_UNAVAILABLE)
            } else {
                val pubRecBytes = com.dossiermd.security.TnoCrypto.b64uDecode(pubRec)
                com.dossiermd.security.VaultCustody.verifyRecoveryKeyAgainstPin(
                    repo.activeBaseUrl ?: throw com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException(),
                    pubRecBytes,
                    appContext,
                )
                com.dossiermd.security.VaultCustody.getUnlockedTier1ForEscrow(familyId)?.let { (dkStd, pvSeed) ->
                    try {
                        com.dossiermd.security.TnoCrypto.b64uEncode(
                            com.dossiermd.security.TnoCrypto.sealTier1ToRecovery(
                                pubRecovery = pubRecBytes,
                                familyId = familyId,
                                ownerUserId = vk.user_id,
                                email = userEmail,
                                dkStandard = dkStd,
                                privVaultSeed = pvSeed,
                            ),
                        )
                    } finally {
                        dkStd.fill(0)
                        pvSeed.fill(0)
                    }
                }
            }
        }
        // The canonical form dialog (design/FormDialog.kt), as the other password prompts here.
        com.dossiermd.ui.design.FormDialog(
            onDismissRequest = { if (!busy) closePrompt() },
            confirmButton = {
                TextButton(
                    enabled = !busy && !offline && strictPassword.isNotEmpty() &&
                        (!totpEnabled || factorCode.isNotBlank()) &&
                        (!vk.has_secret_key || strictSecretKey.isNotBlank()),
                    onClick = {
                        if (busy) return@TextButton
                        val password = strictPassword
                        val oldSecretKey = strictSecretKey
                        val code = factorCode
                        busy = true
                        strictError = null
                        scope.launch {
                            try {
                                changeStrictMode(
                                    familyId = familyId,
                                    nextStrict = nextStrict,
                                    email = userEmail,
                                    password = password,
                                    hasSecretKey = vk.has_secret_key,
                                    currentSecretKey = oldSecretKey,
                                    unlockKeys = {
                                        com.dossiermd.security.VaultCustody.hasBundle(familyId) ||
                                            repo.unlockVaultInPlace(
                                                familyId, userEmail, password,
                                                oldSecretKey.trim().takeIf { vk.has_secret_key },
                                            )
                                    },
                                    challenge = { body -> repo.api.setStrictTno(body) },
                                    sealRecoveryCopy = sealRecoveryCopy,
                                    apply = { body -> repo.setStrictTno(body) },
                                    secondFactor = { reauth.secondFactor(familyId, code) },
                                    noServerRecovery = noServerRecovery,
                                )
                                closePrompt()
                                refreshTick++
                            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                throw cancelled
                            } catch (e: Exception) {
                                reauth.learn(e)
                                strictError = strictModeFailureMessage(e)
                            } finally {
                                busy = false
                            }
                        }
                    },
                ) {
                    Text(
                        if (busy) "Saving…" else strictLabel(nextStrict),
                    )
                }
            },
            dismissButton = {
                TextButton(enabled = !busy, onClick = closePrompt) { Text("Cancel") }
            },
            title = { Text("${strictLabel(nextStrict)}?") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    MutedText(
                        when {
                            nextStrict -> STRICT_PROMPT_DESCRIPTION_ON
                            noServerRecovery -> STRICT_PROMPT_DESCRIPTION_ALLOW
                            else -> STRICT_PROMPT_DESCRIPTION_OFF
                        } + " " + STRICT_PROMPT_PROOF,
                    )
                    com.dossiermd.ui.design.DossierTextField(
                        strictPassword,
                        label = STRICT_PROMPT_PASSWORD_LABEL,
                        onChange = { strictPassword = it },
                        password = true,
                        enabled = !busy,
                    )
                    if (vk.has_secret_key) {
                        com.dossiermd.ui.design.DossierTextField(
                            strictSecretKey,
                            label = STRICT_PROMPT_SECRET_KEY_LABEL,
                            onChange = { strictSecretKey = it },
                            enabled = !busy,
                        )
                    }
                    SecondFactorFields(totpEnabled, factorCode, { factorCode = it }, reauth, !busy)
                    strictError?.let {
                        Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                    }
                }
            },
        )
    }
}
