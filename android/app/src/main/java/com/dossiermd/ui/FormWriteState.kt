package com.dossiermd.ui

import androidx.compose.runtime.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import com.dossiermd.data.AppGson
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.RetryClock
import com.dossiermd.data.QuickLogOutcome
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout

/** What a form write says when it hits its deadline. The client gave up on the request, not the
 *  server: it may still commit, and most of these writes carry no Idempotency-Key. So this must
 *  not read as a failure — [OFFLINE_WRITE_MESSAGE] ("…your details are still here") invites
 *  exactly the retry that saves a whole intake history, a reading or a record twice. */
internal const val UNCONFIRMED_WRITE_MESSAGE =
    "DossierMD didn't answer in time, so we can't tell whether this went through. Check before trying again."

/** What a document transfer (see [FormWriteState]'s `transfer`) says when it could not finish —
 *  its deadline, or a transport failure on the way. Neither [OFFLINE_WRITE_MESSAGE] ("your details
 *  are still here": a download has none, and a five-minute trickle is not "offline") nor
 *  [UNCONFIRMED_WRITE_MESSAGE] (a read wrote nothing, so there is nothing to check) is true of it. */
internal const val TRANSFER_TIMEOUT_MESSAGE = "Couldn't reach DossierMD to finish this download. Try again."

// TWIN: iOS UI/WriteSubmit.swift / Screens/WriteDialogs.swift ↔ web/src/lib/useFormWrite.ts.
internal const val KEYED_WRITE_UNKNOWN = "We couldn't confirm whether this was saved. Your details are still here."
internal const val KEYED_WRITE_EXPIRED = "This attempt is too old to retry safely. Check your saved history before starting a new entry."
internal const val KEYED_WRITE_SPENT = "This attempt can't be retried. Check your saved history before starting a new entry."
/** The server's 409 `event_moved`: the event now has another date, so its answer was not taken.
 *  TWIN: web lib/useFormWrite.ts / iOS UI/WriteSubmit.swift `EVENT_MOVED`
 *  (tests/fixtures/event_moved_v1.json). */
internal const val EVENT_MOVED = "This event has moved to another date, so nothing was saved. Refresh to see it."
internal fun isEventMoved(failure: Throwable?): Boolean = conflictCode(failure) == "event_moved"
internal data class WriteOwner(val epoch: Long?, val userId: String, val familyId: String, val subjectId: String, val endpoint: String)
internal data class WriteUploadPart(val fieldName: String, val filename: String, val contentType: String, val bytes: okio.ByteString)
internal class WriteUpload(parts: List<WriteUploadPart>) {
    val parts: List<WriteUploadPart> = java.util.Collections.unmodifiableList(parts.toList())
}
internal data class WriteSnapshot(val owner: WriteOwner, val bodyJson: String, val key: String, val capturedAtEpochMs: Long, val upload: WriteUpload? = null,
    /** A reading whose time is this phone's clock, not one typed in (`logMeasurement(takenNow)`). */
    val takenNow: Boolean = false)
internal enum class WritePhase { EDITING, SUBMITTING, CONFIRMED, QUEUED, FAILED, UNKNOWN, PARKED }

/** A definite refusal that stored nothing: a client gate that never sent (another upload holds
 *  the one upload claim), or DossierMD's own JSON answer refusing the input ([isDefiniteRefusal]:
 *  a file it could not read, too large or of the wrong type, a password prompt, a policy or rate
 *  limit). Correctable under the same key — nothing was stored, so the corrected attempt replays
 *  nothing — and its message is the form's error.
 *  TWIN: web useFormWrite `LocalWriteRefusal` / iOS UI/WriteSubmit.swift `LocalWriteRefusal`. */
internal class LocalWriteRefusal(message: String) : Exception(message)

/** A definite refusal of only PART of an attempt whose other part IS stored (a routine copy saved
 *  while DossierMD refused to delete the original). FAILED but locked — never correctable, never
 *  spent — so Retry resends the frozen attempt: the stored part replays and the refused part runs
 *  again. Its message is the form's error. TWIN: web lib/useFormWrite.ts / iOS UI/WriteSubmit.swift
 *  `PartialWriteRefusal`. */
internal class PartialWriteRefusal(message: String) : Exception(message)

/** DossierMD's JSON refusals that store nothing and leave the input correctable. 401 (sign-in),
 *  404/409 (a spent key) and any non-JSON answer are excluded. TWIN: web `DEFINITE_REFUSAL_STATUSES`
 *  (lib/useFormWrite.ts) / iOS `DEFINITE_REFUSAL_STATUSES` (UI/WriteSubmit.swift). */
internal val DEFINITE_REFUSAL_STATUSES = setOf(400, 403, 413, 415, 422, 429)
internal fun isDefiniteRefusal(e: Throwable?): Boolean =
    com.dossiermd.data.offline.OfflinePolicy.isApiRejection(e, DEFINITE_REFUSAL_STATUSES)

/** An upload's definite refusals: [isDefiniteRefusal], and DossierMD's own JSON 503 from the
 *  document parser's admission lane (`parser_busy` / `parser_unavailable`), which the server answers
 *  before it stores anything. Read before the error body is consumed. TWIN: web lib/useFormWrite.ts /
 *  iOS UI/WriteSubmit.swift `isDefiniteUploadRefusal`. */
internal fun isDefiniteUploadRefusal(e: Throwable?): Boolean =
    isDefiniteRefusal(e) || (e != null &&
        foregroundRetryFromError(e, System.currentTimeMillis() / 1000.0)?.code in PARSER_REFUSAL_CODES)

private val PARSER_REFUSAL_CODES = setOf("parser_busy", "parser_unavailable")

/** Android saved-instance counterpart of Swift CreateSubmit held with the editor's @State.
 * Only values are saved: the new composition binds its own scope, callbacks and owner check. */
private data class SavedWriteAttempt(
    val snapshot: WriteSnapshot,
    val phase: WritePhase,
    val error: String?,
    val uncertain: Boolean,
    val correctable: Boolean,
    val lastWall: Long?,
    val startedMono: Long,
    val initialAge: Long,
    val failureRevision: Int,
)

/** Async form writes retain input on rejection and guard duplicate taps before launching.
 *
 *  Every write is bounded by [OfflinePolicy.FORM_WRITE_DEADLINE_MS]. The confirm dialogs behind
 *  this disable every exit while [busy] — double-submit protection, pinned by `ConfirmDialogTest` —
 *  and OkHttp's socket timeouts bound neither DNS nor a link that trickles bytes, so an unbounded
 *  write on a network that never answered held the dialog, and every way out of it, for as long
 *  as the link stayed up.
 *
 *  [transfer] is for a state that DOWNLOADS a whole document (open, download, view original) rather
 *  than writing. It gets [OfflinePolicy.LONG_REQUEST_DEADLINE_MS] instead: a 6 MB PDF on one bar
 *  legitimately takes longer than the form deadline, which made exactly those documents
 *  unopenable. Its expiry — or a transport failure on the way — is [TRANSFER_TIMEOUT_MESSAGE], a
 *  plain "couldn't reach DossierMD": nothing was written, so there is nothing to check.
 *  Long server writes such as Inbox filing use this budget with [transferFailureMessage] set
 *  to [UNCONFIRMED_WRITE_MESSAGE], since a lost answer may still have committed.
 *
 *  A write that reaches a `quickLog` wrapper only AFTER other network work must bound that
 *  pre-step, so the quick-log still has its whole attempt and capture
 *  ([OfflinePolicy.WRITE_DEADLINE_MS] each) inside this deadline. Otherwise this deadline lands
 *  inside the attempt, `quickLog`'s cancellation arm queues the entry, and the form can only say
 *  [UNCONFIRMED_WRITE_MESSAGE] about an entry that is in fact safely queued. */
internal class FormWriteState(
    private val scope: CoroutineScope,
    private val transfer: Boolean = false,
    private val transferFailureMessage: String = TRANSFER_TIMEOUT_MESSAGE,
    private val failureMessage: (Throwable, String) -> String = ::friendlyWriteError,
    private val retryClock: RetryClock = RetryClock.SYSTEM,
    private val isCurrent: (WriteOwner) -> Boolean = { true },
) {
    var busy by mutableStateOf(false)
        private set
    var error by mutableStateOf<String?>(null)
        private set
    var snapshot by mutableStateOf<WriteSnapshot?>(null)
        private set
    var phase by mutableStateOf(WritePhase.EDITING)
        private set
    var failureRevision by mutableIntStateOf(0)
        private set
    /** The failure that ended the last keyed send (null after a landed one). A host that must act
     *  on the CAUSE of an unknown outcome reads it — the dose checklist's session check, since an
     *  uncertain failure never reaches [failureMessage]. */
    var lastFailure by mutableStateOf<Throwable?>(null)
        private set
    private var uncertain = false
    /** Part of the attempt was stored; a later refusal of its Retry does not undo that. */
    private var partlyStored = false
    private var correctable = false
    private var version = 0
    private var lastWall: Long? = null
    private var startedMono = 0L
    private var initialAge = 0L
    private var keyedWrite: (suspend (WriteSnapshot) -> QuickLogOutcome)? = null
    private var keyedDeadlineMs: Long? = null
    private var keyedSuccess: ((QuickLogOutcome) -> Unit)? = null
    val editsLocked get() = snapshot != null && (busy || uncertain || !correctable)
    /** The held attempt may have stored something: its answer is still due or never came, or only part
     *  of it was refused. Leaving the form asks first ([leaveGuard]); after a refusal that stored
     *  nothing it closes at once. TWIN: web useFormWrite `unconfirmed` / iOS CreateSubmit.unconfirmed. */
    val unconfirmed get() = snapshot != null && (busy || uncertain || partlyStored)
    /** What the held attempt sent as "Keep private", while the fields are locked to it: a left-out
     *  value was shown off. Null once the fields are the person's again. */
    val sentPrivacy: Boolean? get() = snapshot?.takeIf { editsLocked && it.upload == null }?.let {
        com.google.gson.JsonParser.parseString(it.bodyJson).asJsonObject["exclude_from_processing"]?.asBoolean == true
    }
    /** The attempt is kept and can be sent again, whether or not its fields are locked. For a write with
     *  nothing to correct (a one-tap entry, a chosen file), whose Retry stays after every refusal. */
    val canReplay get() = !busy && snapshot != null && phase in setOf(WritePhase.FAILED, WritePhase.UNKNOWN)
    /** Whether a form offers Retry, which resends the attempt as it was sent: only while the fields are
     *  locked to it. After a refusal that unlocked them, the form's own button sends what they show now,
     *  under the same key. TWIN: web FormWriteError / iOS CreateSubmit.canRetry. */
    val canRetry get() = canReplay && editsLocked
    fun saveAttempt(): String? = snapshot?.takeIf { it.upload == null }?.let {
        AppGson.toJson(SavedWriteAttempt(it, phase, error, uncertain, correctable,
            lastWall, startedMono, initialAge, failureRevision))
    }

    fun restoreAttempt(encoded: String) {
        val saved = AppGson.fromJson(encoded, SavedWriteAttempt::class.java)
        if (!isCurrent(saved.snapshot.owner)) return
        snapshot = saved.snapshot
        // Disposal cannot prove a send/enqueue stopped. Keep its bytes frozen until reconciled.
        uncertain = saved.uncertain || saved.phase == WritePhase.SUBMITTING
        correctable = saved.correctable && !uncertain
        phase = if (saved.phase == WritePhase.SUBMITTING) WritePhase.UNKNOWN else saved.phase
        error = if (saved.phase == WritePhase.SUBMITTING) KEYED_WRITE_UNKNOWN else saved.error
        lastWall = saved.lastWall; startedMono = saved.startedMono; initialAge = saved.initialAge
        failureRevision = saved.failureRevision
    }

    fun bindKeyed(write: suspend (WriteSnapshot) -> QuickLogOutcome, onSuccess: (QuickLogOutcome) -> Unit) {
        keyedWrite = write; keyedSuccess = onSuccess
    }

    /** A recreated editor hands an existing durable capture back to the shell without enqueueing.
     *  [onSuccess] is the recreated editor's own acknowledgement (a restored attempt has none bound). */
    fun reconcileCaptured(attempt: WriteSnapshot, outcome: QuickLogOutcome, onSuccess: ((QuickLogOutcome) -> Unit)? = null) {
        if (busy || snapshot != attempt) return
        if (!isCurrent(attempt.owner)) { invalidate(); return }
        if (onSuccess != null) keyedSuccess = onSuccess
        finishKeyed(outcome)
    }

    /** Waits for the keyed send now on the wire (a first send or a Retry) to settle. For a caller
     *  that sequences several retained attempts and reads each one's phase afterwards (the dose
     *  checklist's committed batch); the send itself stays on this state's own scope. */
    suspend fun awaitFlight() { flight?.join() }
    private var flight: kotlinx.coroutines.Job? = null

    private fun finishKeyed(outcome: QuickLogOutcome) {
        val success = keyedSuccess
        error = null
        phase = if (outcome == QuickLogOutcome.SYNCED) WritePhase.CONFIRMED else WritePhase.QUEUED
        snapshot = null; uncertain = false; partlyStored = false; correctable = false
        keyedWrite = null; keyedSuccess = null; lastWall = null
        try { success?.invoke(outcome) }
        catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) {
            // The host owns read/cache recovery. A verified create remains retired.
            // TWIN: web useFormWrite.onAcknowledged; do not crash the Compose scope.
        }
    }

    // TWIN: web useFormWrite.startNewAfterReview / iOS CreateSubmit.startNewAfterReview.
    fun startNewAfterReview() {
        if (!busy && phase == WritePhase.PARKED) invalidate()
    }

    /**
     * Hides this attempt (its owner is no longer shown — a person switch). Canonical rule on all
     * three clients: a send still on the wire becomes UNKNOWN and its late answer is ignored (the
     * flight's `version` no longer matches); Retry resends the same key and bytes and the server's
     * replay settles it. TWIN: iOS CreateSubmit.parkForPersonSwitch / web useFormWrite parking.
     */
    fun hide() {
        if (!busy || snapshot == null) return
        version++
        busy = false; uncertain = true; correctable = false
        phase = WritePhase.UNKNOWN; error = KEYED_WRITE_UNKNOWN; failureRevision++
    }

    /** The person's own Cancel: the attempt is hidden as above, and its send is stopped too. */
    fun cancelSend() { hide(); flight?.cancel() }

    fun clear() { if (!busy) invalidate() }
    /** Teardown cuts publication even when a non-cancellable enqueue is still finishing. */
    fun invalidate() {
        version++
        busy = false; error = null; lastFailure = null; snapshot = null; phase = WritePhase.EDITING
        uncertain = false; partlyStored = false; correctable = false; lastWall = null
        keyedWrite = null; keyedSuccess = null
    }

    fun runKeyed(snapshot: WriteSnapshot, write: suspend (WriteSnapshot) -> QuickLogOutcome, onSuccess: (QuickLogOutcome) -> Unit) =
        runKeyed(snapshot, write, onSuccess, null)

    /** [deadlineMs] replaces the form deadline for a write that outlives it on purpose. */
    fun runKeyed(snapshot: WriteSnapshot, write: suspend (WriteSnapshot) -> QuickLogOutcome, onSuccess: (QuickLogOutcome) -> Unit,
        deadlineMs: Long?) {
        if (busy || phase == WritePhase.PARKED) return
        if (!isCurrent(snapshot.owner)) { invalidate(); return }
        val old = this.snapshot
        if (old != null && old.owner != snapshot.owner) { invalidate(); return }
        if (old == null) {
            this.snapshot = snapshot
            startedMono = retryClock.monotonicMs()
            initialAge = (retryClock.wallMs() - snapshot.capturedAtEpochMs).coerceAtLeast(0)
        } else if (correctable && !uncertain) {
            this.snapshot = old.copy(bodyJson = snapshot.bodyJson, upload = snapshot.upload, takenNow = snapshot.takenNow)
        }
        bindKeyed(write, onSuccess)
        keyedDeadlineMs = deadlineMs
        dispatchKeyed()
    }

    /** Online form adapter: serialize once before dispatch; Retry only sees the frozen bytes. */
    fun <R : Any> runKeyed(
        repo: com.dossiermd.data.DossierMDRepository,
        familyId: String, subjectId: String, endpoint: String, body: Any,
        write: suspend (WriteSnapshot) -> R, onSuccess: (R) -> Unit,
    ) = runKeyed(repo, familyId, subjectId, endpoint, body, write, onSuccess, null)

    fun <R : Any> runKeyed(
        repo: com.dossiermd.data.DossierMDRepository,
        familyId: String, subjectId: String, endpoint: String, body: Any,
        write: suspend (WriteSnapshot) -> R, onSuccess: (R) -> Unit,
        deadlineMs: Long?,
    ) {
        val prior = snapshot
        val owner = WriteOwner(repo.tokens.formEpoch.value,
            repo.offlineScope()?.first.orEmpty(), familyId, subjectId, endpoint)
        val attempt = WriteSnapshot(owner, AppGson.toJson(body),
            prior?.key ?: newCreateKey(), prior?.capturedAtEpochMs ?: retryClock.wallMs())
        var receipt: R? = null
        runKeyed(attempt, write = { frozen ->
            if (OfflineState.offline) throw com.dossiermd.data.offline.KnownOfflineException()
            val result = write(frozen)
            validateFormReceipt(result)
            receipt = result
            QuickLogOutcome.SYNCED
        }, onSuccess = { receipt?.let(onSuccess) }, deadlineMs = deadlineMs)
    }

    fun retry() { if (canReplay) dispatchKeyed() }

    /** Sends a correctable attempt again under its own key, with [bodyJson] in place of its body. */
    fun resend(bodyJson: String) {
        val attempt = snapshot?.takeIf { canReplay && correctable } ?: return
        snapshot = attempt.copy(bodyJson = bodyJson)
        dispatchKeyed()
    }

    /** Back to editing after a correctable refusal: the key is kept, the refusal is answered. */
    fun reopen(bodyJson: String) {
        val attempt = snapshot?.takeIf { !busy && correctable } ?: return
        snapshot = attempt.copy(bodyJson = bodyJson)
        phase = WritePhase.EDITING; error = null; lastFailure = null
    }

    private fun dispatchKeyed() {
        val attempt = snapshot ?: return
        val send = keyedWrite ?: return
        if (busy) return
        if (!isCurrent(attempt.owner)) { invalidate(); return }
        val now = retryClock.wallMs()
        val elapsed = retryClock.monotonicMs() - startedMono
        if (OfflinePolicy.retryBlockReason(attempt.capturedAtEpochMs, lastWall, now,
                if (elapsed < 0) -1 else initialAge + elapsed, OfflinePolicy.FORM_RETRY_MAX_AGE_MS) != null) {
            phase = WritePhase.PARKED; error = KEYED_WRITE_EXPIRED; failureRevision++
            return
        }
        // Never earlier than the last one: a clock set back a little must not read as an unknown clock.
        lastWall = maxOf(lastWall ?: attempt.capturedAtEpochMs, now)
        busy = true; phase = WritePhase.SUBMITTING; error = null; lastFailure = null
        val flight = version
        fun current() = version == flight && isCurrent(attempt.owner)
        this.flight = scope.launch {
            val outcome: QuickLogOutcome
            try {
                val deadline = keyedDeadlineMs ?: if (attempt.upload != null || transfer) OfflinePolicy.LONG_REQUEST_DEADLINE_MS else OfflinePolicy.FORM_WRITE_DEADLINE_MS
                outcome = withTimeout(deadline) {
                    kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(
                        attempt.key, capturedAtEpochMs = attempt.capturedAtEpochMs, ownerGeneration = attempt.owner.epoch,
                        frozenBodyJson = attempt.bodyJson, userId = attempt.owner.userId,
                        familyId = attempt.owner.familyId, endpoint = attempt.owner.endpoint,
                    )) { send(attempt) }
                }
                ensureActive()
                if (!current()) return@launch
            } catch (failure: Exception) {
                // Rethrows when this send was cancelled. A cancellation raised below it (the capture's
                // owner check) is an unknown outcome like any other lost answer.
                ensureActive()
                if (!current()) return@launch
                lastFailure = failure
                val http = failure as? retrofit2.HttpException
                val knownOffline = failure is com.dossiermd.data.offline.KnownOfflineException
                val local = failure is com.dossiermd.data.offline.CaptureStorageException
                val refused = failure is LocalWriteRefusal
                // Part of the attempt is stored: definite, but locked with Retry (never correctable).
                val partial = failure is PartialWriteRefusal
                if (partial) partlyStored = true
                // Only DossierMD's own JSON 404/409 spends the key; a gateway's page with that
                // status says nothing about the write, so its outcome is unknown (Retry).
                // TWIN: iOS CreateSubmit.end.
                // An exact quota refusal stored nothing (the server rolled the key's
                // reservation back): never spent, the values stay editable under the same key.
                // TWIN: web useFormWrite ↔ iOS CreateSubmit.end.
                val quota = quotaRefusalOf(failure) != null
                // A possible duplicate medication: the server reads its receipt for this key first,
                // so reaching the review proves that no attempt under the key stored anything, a
                // lost one included. TWIN: web useFormWrite ↔ iOS CreateSubmit.end.
                val duplicate = isDuplicateRefusal(failure)
                // The server reads its receipt before it checks the date, so a moved event also
                // proves that nothing was stored under this key.
                val moved = isEventMoved(failure)
                if (duplicate || moved) uncertain = false
                val spent = !quota && !duplicate && OfflinePolicy.isApiRejection(failure, setOf(404, 409))
                val gatewayAnswer = http != null && http.code() in listOf(404, 409) && !spent && !quota && !duplicate
                val unknown = !local && !knownOffline && !refused && !partial &&
                    (http == null || gatewayAnswer || OfflinePolicy.isUnreachable(failure))
                uncertain = uncertain || unknown
                correctable = !uncertain && (local || knownOffline || refused || quota || duplicate || http?.code() == 422)
                phase = when {
                    spent -> WritePhase.PARKED
                    uncertain -> WritePhase.UNKNOWN
                    else -> WritePhase.FAILED
                }
                error = when {
                    moved -> EVENT_MOVED
                    phase == WritePhase.PARKED -> if (savedRegimenEntry(failure) != null) REGIMEN_INTENT_CHANGED else KEYED_WRITE_SPENT
                    uncertain -> KEYED_WRITE_UNKNOWN
                    local -> failure.message
                    refused || partial -> failure.message ?: "Couldn't save. Your details are still here."
                    else -> failureMessage(failure, "Couldn't save. Your details are still here.")
                }
                failureRevision++
                return@launch
            } finally {
                if (version == flight) {
                    if (!isCurrent(attempt.owner)) invalidate() else busy = false
                }
            }
            // Retire before notifying the host. A read/cache failure is not a failed create.
            if (current()) finishKeyed(outcome)
        }
    }
    fun run(message: String, write: suspend () -> Unit, onSuccess: () -> Unit) = run(message, write, onSuccess, null)

    /** [deadlineMs] replaces the form deadline for a write that outlives it on purpose. */
    fun run(message: String, write: suspend () -> Unit, onSuccess: () -> Unit, deadlineMs: Long?) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                val deadline = deadlineMs ?:
                    if (transfer) OfflinePolicy.LONG_REQUEST_DEADLINE_MS else OfflinePolicy.FORM_WRITE_DEADLINE_MS
                withTimeout(deadline) { write() }
                onSuccess()
            }
            // Before the rethrow below: a timeout IS a CancellationException, and rethrowing it
            // ended the write with no error at all. A genuine disposal still propagates —
            // `quickLog`'s offline capture of the entry depends on seeing it.
            catch (timeout: TimeoutCancellationException) {
                ensureActive()
                error = if (transfer) transferFailureMessage else UNCONFIRMED_WRITE_MESSAGE
            }
            catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                // A transfer's own inner deadline (`boundedDocumentRead`) arrives here as an
                // InterruptedIOException, so it must read the same as the deadline above.
                error = if (transfer && OfflinePolicy.isTransportFailure(failure)) {
                    transferFailureMessage
                } else {
                    failureMessage(failure, message)
                }
            } finally { busy = false }
        }
    }
}

/** [transfer]: a whole-document download rather than a write — see [FormWriteState]. */
@Composable
internal fun rememberFormWrite(
    scopeKey: Any,
    transfer: Boolean = false,
    transferFailureMessage: String = TRANSFER_TIMEOUT_MESSAGE,
    failureMessage: (Throwable, String) -> String = ::friendlyWriteError,
): FormWriteState = key(scopeKey) {
    val scope = rememberCoroutineScope()
    remember(scope, transfer, transferFailureMessage, failureMessage) {
        FormWriteState(scope, transfer, transferFailureMessage, failureMessage)
    }
}

/** Keep every create attempt in the launcher's composition and retire callbacks at owner loss.
 *  One attempt per [scopeKey]: a switch of person (or row) inside the same session and family
 *  parks the shown key's attempt — hidden, never erased — and returning restores it with its key.
 *  Leaving the launcher, another login or another family
 *  retires every attempt it held. TWIN: iOS EpisodesScreen addSubmits / web useFormWrite parking. */
@Composable
internal fun rememberCreateFormWrite(
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    scopeKey: Any,
    failureMessage: (Throwable, String) -> String = ::friendlyWriteError,
    memory: CreateFormMemory? = null,
): FormWriteState {
    if (memory != null) return memory.write(scopeKey.toString(), failureMessage)
    val generation = formEpoch(repo)
    val scope = rememberCoroutineScope()
    val currentFamily by rememberUpdatedState(familyId)
    val held = remember(repo, familyId, generation) { mutableMapOf<Any, FormWriteState>() }
    val write = held.getOrPut(scopeKey) {
        FormWriteState(scope, failureMessage = failureMessage, isCurrent = { owner ->
            owner.familyId == currentFamily && repo.tokens.formEpoch.value == owner.epoch &&
                (repo.offlineScope()?.let { it.first == owner.userId && it.second == owner.familyId } ?: true)
        })
    }
    // The other keys' attempts are hidden: a send still on the wire becomes UNKNOWN (canonical rule).
    SideEffect { held.forEach { (key, state) -> if (key != scopeKey) state.hide() } }
    DisposableEffect(held) { onDispose { held.values.forEach { it.invalidate() } } }
    return write
}

internal fun WriteSnapshot.requestBody(): okhttp3.RequestBody =
    bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())

/** Freeze one create: a retained attempt keeps its key and capture time across Retry, and the
 *  body is encoded exactly once here. Queue wrappers then reuse these bytes via CaptureIdentity.
 *  TWIN: iOS UI/WriteSubmit.swift formWriteSnapshot(_:owner:submit:). */
internal fun FormWriteState.snapshotFor(
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String, subjectId: String, endpoint: String, body: Any,
): WriteSnapshot {
    val prior = snapshot
    return WriteSnapshot(WriteOwner(repo.tokens.formEpoch.value,
        repo.offlineScope()?.first.orEmpty(), familyId, subjectId, endpoint),
        AppGson.toJson(body), prior?.key ?: newCreateKey(),
        prior?.capturedAtEpochMs ?: RetryClock.SYSTEM.wallMs())
}

/** One edit Save as sent: its `Idempotency-Key` and the exact JSON body it carried. */
internal data class EditAttempt(val key: String, val body: String)

/** The key for an edit dialog's Save. Edit dialogs do not freeze a failed attempt (the person
 *  may keep editing after an error), so a key names ONE exact body: [pending], the attempt whose
 *  answer was lost, is reused only when [body] is identical to what it sent; any other body gets a
 *  fresh key. The caller holds the result while the dialog is open, clears it on success or on
 *  DossierMD's own refusal ([outcomeUnknown] false), and keeps it after an unknown outcome so an
 *  unchanged Save replays it instead of recording a supply count twice.
 *  TWIN: web/src/lib/idempotency.ts editAttemptKey ↔ iOS UI/WriteSubmit.swift editAttemptKey. */
internal fun editAttemptKey(pending: EditAttempt?, body: String, mint: () -> String = ::newCreateKey): EditAttempt =
    if (pending != null && pending.body == body) pending else EditAttempt(mint(), body)

/** The frozen body as its typed DTO, for wrappers that take one; the queue still sends [bodyJson]. */
internal inline fun <reified T> WriteSnapshot.decoded(): T = AppGson.fromJson(bodyJson, T::class.java)

/** FormActionMessage's recovery actions for a retained attempt (null when not offered);
 *  [replayAction] is [retryAction] for a write with nothing to correct. */
internal val FormWriteState?.retryAction: (() -> Unit)?
    get() = this?.takeIf { it.canRetry }?.let { write -> { write.retry() } }
internal val FormWriteState?.replayAction: (() -> Unit)?
    get() = this?.takeIf { it.canReplay }?.let { write -> { write.retry() } }
internal val FormWriteState?.startNewAction: (() -> Unit)?
    get() = this?.takeIf { it.phase == WritePhase.PARKED }?.let { write -> { write.startNewAfterReview() } }

/** Gson can populate absent non-null DTO fields with null. A marker is never a form receipt. */
internal fun validateFormReceipt(result: Any) {
    val json = AppGson.toJsonTree(result).asJsonObject
    val required = when (result) {
        is com.dossiermd.data.MemberDto -> listOf("id", "display_name")
        is com.dossiermd.data.RelationshipOut -> listOf("id", "from_member_id", "to_member_id", "relation_type")
        is com.dossiermd.data.RecordOut -> listOf("id", "member_id", "record_type", "title")
        is com.dossiermd.data.EventOut -> listOf("id", "member_id", "event_type", "scheduled_for", "status", "title")
        is com.dossiermd.data.InvitationOut -> listOf("id", "family_id", "email", "role", "status", "created_at", "expires_at")
        is com.dossiermd.data.IntakeSubmissionOut -> listOf("id", "member_id", "status", "source", "created_at")
        is com.dossiermd.data.AssessmentOut -> listOf("id", "member_id", "questionnaire_key", "taken_on", "created_at")
        is com.dossiermd.data.TreatmentCycleOut -> listOf("id", "member_id", "regimen", "started_on")
        is com.dossiermd.data.LabPanelOut -> listOf("id", "member_id", "panel_type", "panel_name", "collected_on")
        is com.dossiermd.data.ImmunizationOut -> listOf("id", "member_id", "vaccine_code")
        is com.dossiermd.data.CareProviderOut -> listOf("id", "name")
        is com.dossiermd.data.InsurancePolicyOut -> listOf("id", "insurer")
        is com.dossiermd.data.InsuranceClaimOut -> listOf("id", "status")
        is com.dossiermd.data.MedicalExpenseOut -> listOf("id", "category")
        is com.dossiermd.data.GeneticVariantOut -> listOf("id", "member_id", "gene")
        is com.dossiermd.data.PregnancyOut -> listOf("id", "member_id", "started_on")
        is com.dossiermd.data.MeasurementAnnotationOut -> listOf("id", "member_id", "metric_type", "at", "note")
        is com.dossiermd.data.HubOut -> listOf("id", "member_id", "title")
        // Tracker/nutrition/regimen form receipts (full resource on first write and replay).
        is com.dossiermd.data.FoodCatalogItemOut -> listOf("id", "name")
        is com.dossiermd.data.MealPresetOut -> listOf("id", "name")
        is com.dossiermd.data.SupplementCatalogItemOut -> listOf("id", "name")
        is com.dossiermd.data.SupplementOut -> listOf("id", "member_id", "name")
        // Workout / catalogue / report / upload form receipts.
        is com.dossiermd.data.ExerciseCatalogItemOut -> listOf("id", "name")
        is com.dossiermd.data.RoutineOut -> listOf("id", "name")
        is com.dossiermd.data.WorkoutPlanOut -> listOf("id", "name")
        is com.dossiermd.data.ReportTemplateOut -> listOf("id", "member_id", "name")
        is com.dossiermd.data.CollectionDetailOut -> listOf("id", "member_id", "name")
        is com.dossiermd.data.MealPhotoOut -> listOf("id", "member_id")
        is com.dossiermd.data.WorkoutSessionOut -> listOf("id", "member_id")
        is com.dossiermd.data.VoiceApplyBatchOut -> {
            if (!result.idempotent_replay && result.results.isEmpty()) throw java.io.IOException("Unconfirmed create receipt")
            emptyList()
        }
        else -> throw java.io.IOException("Unconfirmed create receipt")
    }
    if (required.any { name -> json[name]?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString.isNullOrBlank() })
        throw java.io.IOException("Unconfirmed create receipt")
}
