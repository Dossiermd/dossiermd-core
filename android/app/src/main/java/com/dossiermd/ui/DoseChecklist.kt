package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import com.dossiermd.data.AppGson
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.RetryClock
import com.dossiermd.ui.design.PendingWrite
import com.dossiermd.ui.design.UndoQueue
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** TWIN: iOS UNDO_FAILED. */
internal const val UNDO_FAILED = "Could not undo this dose. It may still be saved."

/**
 * The one dose transaction, shared by Regimen and Today (one concept, one component).
 * There is ONE instance per account and family, held by the ViewModel ([MainViewModel.doseLogFor])
 * and reached through [rememberDoseLog], so a dose ticked on Today is the same dose on the regimen
 * its row opens: the same guard, the same undo window and the same outcome.
 *
 * A tick arms a five-second undo window in [undo] and nothing is sent until it closes. The dose is
 * already on disk meanwhile, held back ([onTick]), so the process dying does not lose it. Writes
 * are tracked PER REGIMEN: a window open on one row must not lock the others, and the same regimen
 * is guarded so a double tap cannot log two doses. A second regimen displaces the first window,
 * whose write commits on [commitScope] (the ViewModel scope) so leaving the screen cannot cancel
 * it. [commitScope] MUST be a `Dispatchers.Main.immediate`-backed scope (the ViewModel's
 * `viewModelScope`): the displaced write is launched UNDISPATCHED so the guard it sets is visible
 * the instant [defer] returns, and UNDISPATCHED only runs eagerly on a scope that starts on the
 * calling thread.
 *
 * Every committed dose goes through the canonical keyed runner ([FormWriteState.runKeyed]) as its
 * own frozen attempt: the Undo echo's capture key is the queue key, and the body is frozen at the
 * tick. A dose whose answer was lost (or which could not be captured) is HELD ([held]) with that
 * attempt, its regimen stays guarded, and [RetainedDoses] offers Retry — the same key and bytes —
 * so a second tick can never file it twice. TWIN: iOS UI/DoseLogState.swift / web SupplementRow.
 */
@Stable
internal class DoseLogState(
    /** The undo window every screen showing this state renders (its `UndoHost`). */
    val undo: UndoQueue,
    val commitScope: CoroutineScope,
    /** How one committed dose reaches the server: its frozen attempt, sent and retried as is
     *  (a direct sender, for tests; production passes [dispatch]). */
    onSend: (suspend (WriteSnapshot) -> QuickLogOutcome)? = null,
    isSessionRejected: (Throwable) -> Boolean = OfflinePolicy::isSessionRejected,
    /** Whose write a dose of a regimen is (the attempt's owner); see [doseWriteOwner]. */
    private val ownerOf: (SupplementOut) -> WriteOwner = { r -> WriteOwner(null, "", "", r.member_id, doseEndpoint(r.id)) },
    private val isCurrent: (WriteOwner) -> Boolean = { true },
    private val retryClock: RetryClock = RetryClock.SYSTEM,
    /** Starts one committed dose's keyed send: the host calls [FormWriteState.runKeyed] on the
     *  dose's own attempt with the frozen snapshot and its sender (MainViewModel.doseLogFor), so
     *  Retry resends exactly that attempt. Defaults to [onSend] through the same runner. */
    dispatch: ((attempt: FormWriteState, frozen: WriteSnapshot, onSuccess: (QuickLogOutcome) -> Unit) -> Unit)? = null,
    /** Puts ticked doses on disk, unsent, while Undo is open (repository `holdTicked`), so a process
     *  that dies inside the window still files them. True once they are there. */
    private val onTick: suspend (List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>, Long?) -> Boolean = { _, _ -> false },
    /** Takes them off again on Undo (repository `undoTicked`). */
    private val onUndo: suspend (Set<String>) -> Unit = {},
    /** Leaves a stored dose whose own send never took it to the queue (repository `releaseTicked`).
     *  True when the queue now has it to send. */
    private val onRelease: (Set<String>) -> Boolean = { false },
) {
    private val dispatch: (FormWriteState, WriteSnapshot, (QuickLogOutcome) -> Unit) -> Unit = dispatch
        ?: { attempt, frozen, onSuccess -> attempt.runKeyed(frozen, write = requireNotNull(onSend) { "a dose sender" }, onSuccess = onSuccess) }

    // TWIN: iOS UI/DoseLogState.swift. These are the same captures later handed to the queue.
    private var provisional by mutableStateOf(emptyMap<String, ProvisionalDose>())
    val provisionalCounts: Map<String, Int> get() = provisional.values.groupingBy { it.regimen.id }.eachCount()

    internal fun provisionalWrites(familyId: String): List<com.dossiermd.data.offline.OfflineQueue.PendingWrite> =
        provisional.map { (key, dose) ->
            com.dossiermd.data.offline.OfflineQueue.PendingWrite(key, "supplement_intake", familyId,
                doseEndpoint(dose.regimen.id), dose.bodyJson, 0)
        }

    /** Once the durable projection owns a key, it replaces the Undo echo exactly once. */
    fun handoff(keys: Set<String>) { provisional = provisional - keys }

    /** One dose as ticked: the body is frozen here, once, and is the exact request ever sent. */
    private data class ProvisionalDose(val regimen: SupplementOut, val captured: String, val bodyJson: String, val capturedAtMs: Long)
    private fun provisionalDose(regimen: SupplementOut, captured: String, body: SupplementIntakeCreate?) =
        ProvisionalDose(regimen, captured, AppGson.toJson(body ?: SupplementIntakeCreate(taken_at = captured)), retryClock.wallMs())

    /** A committed dose kept for recovery: its own keyed attempt (Retry resends exactly it). */
    internal class HeldDose(val regimen: SupplementOut, val attempt: FormWriteState) {
        internal var outcome: QuickLogOutcome? = null
        internal var failure: Throwable? = null
    }
    var held by mutableStateOf(emptyList<HeldDose>())
        private set
    private enum class DoseEnd { LANDED, REFUSED, HELD, GONE }
    /**
     * Whether a failed write ended the session, told to whoever should act on it. Regimen points
     * this at the owner mounted when the write lands, so a rejected session shows its access page;
     * an owner that has since left answers exactly as the default does.
     */
    @Volatile var isSessionRejected: (Throwable) -> Boolean = isSessionRejected

    var inflightIds by mutableStateOf(emptySet<String>())
        private set
    var armedIds by mutableStateOf(emptySet<String>())
        private set
    /**
     * Doses that have settled but that no read has shown yet: regimen id → whose, and which settle.
     * `load` keeps the previous answer on screen while it re-reads, so releasing the guard at the
     * settle put the old "Due" row back, ring live, for the re-read's whole round trip — after the
     * undo bar had gone. See [readIntakes].
     */
    private var awaitingRead by mutableStateOf(emptyMap<String, SettledDose>())
    /**
     * Each person's latest settled counts that no view of theirs has taken yet. The state outlives a
     * switch of person and of screen, so a count carries whose doses it was about: one person's
     * failure must not land on the screen of whoever is mounted when the write settles, and must
     * still be waiting when their own view is shown. A settle replaces the counts of each person in
     * its batch and never touches anyone else's.
     */
    private var outcomes by mutableStateOf(emptyMap<String, DoseCounts>())
    /** Bumped when a batch settles, so a screen re-reads today's intakes. */
    var settledWrites by mutableStateOf(0)
        private set

    /**
     * The outcome for the view of [memberId] (null: a view of everyone), taken so it is shown once.
     * Null when nothing settled for anyone in that view; otherwise [DoseOutcome.text] is the sentence
     * to show, or null when those doses all synced (which clears a sentence already on screen). A
     * view of everyone sums what it takes into one sentence.
     */
    fun takeOutcomeFor(memberId: String?): DoseOutcome? {
        val mine = if (memberId == null) outcomes else outcomes.filterKeys { it == memberId }
        if (mine.isEmpty()) return null
        outcomes = outcomes - mine.keys
        return DoseOutcome(mine.values.reduce(DoseCounts::plus).sentence, mine.keys)
    }

    /** True while THIS regimen has a dose in the undo window, on the wire, or settled but not yet
     *  shown by a read — the same-regimen duplicate guard, and nothing wider. */
    fun blockedFor(regimenId: String): Boolean =
        regimenId in inflightIds || regimenId in armedIds || regimenId in awaitingRead || held.any { it.regimen.id == regimenId }

    /** Undo pressed or the window flushed: nothing is armed any more. */
    fun onUndoSettled() {
        if (undo.pending == null) armedIds = emptySet()
    }

    /** The write itself. Callers go through [defer] or [logNow], which hold the per-regimen guard.
     *  Each dose is its own keyed attempt; a held one is not counted here — it settles on Retry. */
    suspend fun logDoses(doses: List<Pair<SupplementOut, Int>>, captured: String, ticked: Deferred<Boolean>? = null) {
        val ids = doses.map { it.first.id }.toSet()
        val captures = provisional.entries.filter { it.value.captured == captured }
            .groupBy({ it.value.regimen.id }, { it.key to it.value })
        inflightIds = inflightIds + ids
        // Counted per person: a two-person "Mark all taken" whose one write failed must not tell
        // the other person's view that something of theirs could not be saved.
        val counts = LinkedHashMap<String, DoseCounts>()
        // Keyed by regimen id, never by the DTO: a Gson-built SupplementOut leaves an absent
        // non-null field null, so hashing the whole row can throw (TWIN: iOS DoseLogState `settled`).
        val settled = LinkedHashMap<String, SupplementOut>()
        try {
            // The tick's own save first, so it can never come after this one and hold a dose already sent.
            ticked?.join()
            doses.forEach { (regimen, count) ->
                repeat(count) { index ->
                    val (key, dose) = captures[regimen.id]?.getOrNull(index)
                        ?: (newCreateKey() to provisionalDose(regimen, captured, null))
                    val (sent, sendEnd) = sendDose(regimen, WriteSnapshot(ownerOf(regimen), dose.bodyJson, key, dose.capturedAtMs))
                    var end = sendEnd
                    if (end == DoseEnd.HELD && onRelease(setOf(key))) {
                        // The queue sends the stored dose, so there is nothing to retry here.
                        held = held - sent; sent.outcome = QuickLogOutcome.CAPTURED; end = DoseEnd.LANDED
                    }
                    // A direct/test writer can settle without a durable projection; a held or refused
                    // dose retracts its echo (the held row stays guarded by its attempt).
                    if (end != DoseEnd.LANDED || sent.outcome == QuickLogOutcome.SYNCED) provisional = provisional - key
                    val one = when (end) {
                        DoseEnd.LANDED -> doseCounts(requireNotNull(sent.outcome))
                        DoseEnd.REFUSED -> DoseCounts(failed = 1)
                        DoseEnd.HELD -> null
                        // The session ended (or the owner changed) mid-batch: settle nothing.
                        DoseEnd.GONE -> return
                    }
                    if (one != null) {
                        counts[regimen.member_id] = (counts[regimen.member_id] ?: DoseCounts()) + one
                        settled[regimen.id] = regimen
                    }
                }
            }
            // A batch whose every dose is held settles nothing yet: each settles on its Retry.
            if (settled.isNotEmpty()) settle(counts, settled.values)
        } finally {
            // Cut off (the session ended, the app is closing): what was never sent is the queue's now.
            onRelease(captures.values.flatten().map { it.first }.toSet())
            inflightIds = inflightIds - ids
        }
    }

    private fun doseCounts(outcome: QuickLogOutcome) = when (outcome) {
        QuickLogOutcome.SAVED_OFFLINE -> DoseCounts(saved = 1, queued = 1)
        QuickLogOutcome.CAPTURED -> DoseCounts(saved = 1, captured = 1)
        QuickLogOutcome.SYNCED -> DoseCounts(saved = 1)
    }

    /** Settled doses: their sentence, and the read that must follow before their rows unlock. */
    private fun settle(counts: Map<String, DoseCounts>, regimens: Collection<SupplementOut>) {
        settledWrites++
        outcomes = outcomes + counts
        // Held until a read that began after this settle has answered (readIntakes).
        awaitingRead = awaitingRead + regimens.associate { it.id to SettledDose(it.member_id, settledWrites) }
    }

    /** One committed dose through the keyed runner, awaited, then classified. The send itself runs
     *  on [commitScope], and a caller that leaves still classifies the answer it was waiting for. */
    private suspend fun sendDose(regimen: SupplementOut, snapshot: WriteSnapshot): Pair<HeldDose, DoseEnd> {
        lateinit var dose: HeldDose
        val attempt = FormWriteState(commitScope, retryClock = retryClock, isCurrent = isCurrent,
            failureMessage = { error, fallback -> dose.failure = error; friendlyWriteError(error, fallback) })
        dose = HeldDose(regimen, attempt)
        dispatch(attempt, snapshot) { outcome -> dose.outcome = outcome }
        withContext(NonCancellable) { attempt.awaitFlight() }
        return dose to ended(dose)
    }

    private fun ended(dose: HeldDose): DoseEnd {
        val attempt = dose.attempt
        if (dose.outcome != null) return DoseEnd.LANDED
        // An unknown outcome never reaches failureMessage, so a session rejection wrapped in an
        // IOException is read off the attempt; an appliance's non-JSON 401/403 is unreachable
        // and stays held, as iOS DoseLogState.definiteRefusal treats it.
        val failure = dose.failure ?: attempt.lastFailure?.takeUnless(OfflinePolicy::isUnreachable)
        if (failure != null && isSessionRejected(failure)) { attempt.invalidate(); return DoseEnd.GONE }
        if (attempt.snapshot == null) return DoseEnd.GONE
        // A refusal is definite: nothing was filed, so it is reported, not held.
        if (attempt.phase == WritePhase.FAILED && failure is retrofit2.HttpException) { attempt.invalidate(); return DoseEnd.REFUSED }
        // A lost answer, a capture that failed on this device, or a spent/too-old attempt.
        if (dose !in held) held = held + dose
        return DoseEnd.HELD
    }

    /** Retry of a held dose: the same frozen key and bytes, through the same keyed runner. */
    internal fun retryHeld(dose: HeldDose) {
        if (!dose.attempt.canReplay) return
        dose.outcome = null; dose.failure = null
        inflightIds = inflightIds + dose.regimen.id
        commitScope.launch(start = CoroutineStart.UNDISPATCHED) {
            try {
                dose.attempt.retry()
                withContext(NonCancellable) { dose.attempt.awaitFlight() }
                when (ended(dose)) {
                    DoseEnd.LANDED -> {
                        held = held - dose
                        settle(mapOf(dose.regimen.member_id to doseCounts(requireNotNull(dose.outcome))), listOf(dose.regimen))
                    }
                    DoseEnd.REFUSED -> {
                        held = held - dose
                        settle(mapOf(dose.regimen.member_id to DoseCounts(failed = 1)), listOf(dose.regimen))
                    }
                    DoseEnd.GONE -> held = held - dose
                    DoseEnd.HELD -> Unit
                }
            } finally { inflightIds = inflightIds - dose.regimen.id }
        }
    }

    /** "Start a new entry" after review: the held dose may have been written, so its row stays
     *  guarded until a read that begins after this answers. */
    internal fun releaseHeld(dose: HeldDose) {
        dose.attempt.startNewAfterReview()
        if (dose.attempt.snapshot != null) return
        held = held - dose
        settle(emptyMap(), listOf(dose.regimen))
    }

    /**
     * Every held dose of [memberId]'s view (null: everyone) — the canonical recovery line for a
     * committed dose whose answer was lost: its copy, Retry (the same key and bytes) and, once
     * spent, "Start a new entry". Every screen that shows this state renders it.
     */
    @Composable
    fun RetainedDoses(memberId: String?, modifier: Modifier = Modifier) {
        held.filter { memberId == null || it.regimen.member_id == memberId }.forEach { dose ->
            Column(modifier) {
                Text(dose.regimen.name, style = MaterialTheme.typography.labelLarge)
                FormActionMessage(dose.attempt.error,
                    onRetry = if (dose.attempt.canReplay) { { retryHeld(dose) } } else null,
                    retryEnabled = !dose.attempt.busy, failureRevision = dose.attempt.failureRevision,
                    onStartNewAfterReview = if (dose.attempt.phase == WritePhase.PARKED) { { releaseHeld(dose) } } else null)
            }
        }
    }

    /** Arm [doses] in the undo window. False when nothing was armed (empty, or a guarded regimen).
     *  [body] is a single dose's own form body (the quick-add sheet); a tick's is its moment. */
    fun defer(doses: List<Pair<SupplementOut, Int>>, captured: String, body: SupplementIntakeCreate? = null): Boolean =
        defer(doses, captured) { _, _ -> body }

    /** As above, with a body for each dose: [bodyOf] is given its regimen and its index there. */
    fun defer(doses: List<Pair<SupplementOut, Int>>, captured: String, bodyOf: (SupplementOut, Int) -> SupplementIntakeCreate?): Boolean {
        val ids = doses.map { it.first.id }.toSet()
        if (ids.isEmpty() || ids.any(::blockedFor)) return false
        val count = doses.sumOf { it.second }
        val label = if (doses.size == 1 && count == 1) doses.single().first.let {
            if (bodyOf(it, 0)?.status == "skipped") "${it.name} skipped" else "${it.name} marked taken"
        } else "$count doses marked taken"
        val next = doses.flatMap { (regimen, count) -> List(count) { newCreateKey() to provisionalDose(regimen, captured, bodyOf(regimen, it)) } }.toMap()
        provisional = provisional + next
        val owners = next.values.map { ownerOf(it.regimen) }
        val ticked = commitScope.async(start = CoroutineStart.UNDISPATCHED) {
            onTick(next.entries.zip(owners) { (key, dose), owner ->
                com.dossiermd.data.offline.OfflineQueue.PendingWrite(key, "supplement_intake", owner.familyId,
                    owner.endpoint, dose.bodyJson, dose.capturedAtMs)
            }, owners.first().epoch)
        }
        val discard = {
            provisional = provisional - next.keys
            commitScope.launch(start = CoroutineStart.UNDISPATCHED) { if (ticked.await()) onUndo(next.keys) }
            Unit
        }
        val displaced = undo.arm(PendingWrite(label, onDiscard = discard) { logDoses(doses, captured, ticked) })
        armedIds = ids
        // UNDISPATCHED: the displaced regimen's guard (inflightIds, set synchronously at the top
        // of logDoses) must be visible to blockedFor the instant this call returns, not after the
        // next dispatch — a caller checking blockedFor right after defer() must see it.
        displaced?.let { commitWrite ->
            commitScope.launch(start = CoroutineStart.UNDISPATCHED) { commitWrite() }
        }
        return true
    }

    /**
     * Writes one dose now — the regimen detail's explicit "Log dose", not a pocketable gesture —
     * under the same per-regimen guard as [defer]. On [commitScope] and UNDISPATCHED, so the guard
     * is up before this returns (a double tap cannot launch two writes) and leaving the page cannot
     * cancel the write. False when the regimen is guarded.
     */
    fun logNow(regimen: SupplementOut, captured: String): Boolean {
        if (blockedFor(regimen.id)) return false
        provisional = provisional + (newCreateKey() to provisionalDose(regimen, captured, null))
        commitScope.launch(start = CoroutineStart.UNDISPATCHED) { logDoses(listOf(regimen to 1), captured) }
        return true
    }

    /**
     * One dose from an explicit FORM — the quick-add "Log a dose" sheet, with a picked time and
     * perhaps an edited amount — under the same per-regimen guard as [defer] and [logNow], so a
     * dose already in the undo window, on the wire or settled-but-unread is never logged twice.
     * Unlike those it is AWAITED by its form, which keeps its draft and says why on a failure: so
     * [write] (the caller's body, through `repo.logSupplementIntake`, which queues offline) runs in
     * the caller's scope and a failure is rethrown rather than counted into a sentence.
     *
     * A landed write is held like any settle: [blockedFor] stays true until a read that began after
     * it answers ([readIntakes]), and [settledWrites] moves so the checklist behind the sheet
     * re-reads. So is one the form gave up on (its deadline): it may have been written, and only a
     * read can say. Null when [regimen] was guarded — nothing was written.
     */
    suspend fun logFromForm(regimen: SupplementOut, write: suspend () -> QuickLogOutcome): QuickLogOutcome? {
        if (blockedFor(regimen.id)) return null
        inflightIds = inflightIds + regimen.id
        fun heldUntilRead() {
            settledWrites++
            awaitingRead = awaitingRead + (regimen.id to SettledDose(regimen.member_id, settledWrites))
        }
        try {
            return write().also { heldUntilRead() }
        } catch (timedOut: TimeoutCancellationException) {
            heldUntilRead()
            throw timedOut
        } catch (error: Exception) {
            if (error !is CancellationException) isSessionRejected(error)
            throw error
        } finally {
            inflightIds = inflightIds - regimen.id
        }
    }

    /**
     * One read of today's intakes for the view of [memberId] (null: everyone). A settled dose stays
     * guarded until a read that BEGAN after its settle has answered, and this is what answers it:
     * success shows the dose, and a failure draws the row "Might already be taken" rather than a
     * confident "Due". A read cancelled because its screen left answered nothing and releases
     * nothing; one that ran out of time did answer — as a failure.
     */
    suspend fun <T> readIntakes(memberId: String?, read: suspend () -> T): T {
        val begun = settledWrites
        fun landed() {
            val kept = awaitingRead.filterValues { it.settle > begun || (memberId != null && it.memberId != memberId) }
            if (kept.size != awaitingRead.size) awaitingRead = kept
        }
        return try {
            read().also { landed() }
        } catch (timedOut: TimeoutCancellationException) {
            landed()
            throw timedOut
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            landed()
            throw error
        }
    }

    /** A settled dose waiting for a read: whose it is, and the [settledWrites] it settled at. */
    private data class SettledDose(val memberId: String, val settle: Int)
}

/** One person's doses in a settled batch. */
@Immutable
internal data class DoseCounts(val saved: Int = 0, val queued: Int = 0, val failed: Int = 0, val captured: Int = 0) {
    operator fun plus(other: DoseCounts) = DoseCounts(saved + other.saved, queued + other.queued, failed + other.failed, captured + other.captured)

    /** What a view says about these doses, or null when they all synced. */
    val sentence: String?
        get() = when {
            failed > 0 -> "$saved doses saved; $failed couldn't be saved. Check the history before retrying."
            captured > 0 -> "${captured + queued} doses saved on this device. Syncing."
            queued > 0 -> "$queued doses saved offline. They will sync when connected."
            else -> null
        }
}

/** What settled dose batches said, and whose doses they were about. [text] null: everything synced. */
@Immutable
internal data class DoseOutcome(val text: String?, val memberIds: Set<String>)

/**
 * A screen's handle on the ONE dose state of [session]'s account and family
 * ([MainViewModel.doseLogFor]). Today and Regimen both take it here, so neither can hold a copy
 * the other has never heard of. Clears [DoseLogState.armedIds] as the shared window closes.
 */
@Composable
internal fun rememberDoseLog(vm: MainViewModel, session: Session): DoseLogState {
    val state = remember(vm, session.me.id, session.activeFamilyId) { vm.doseLogFor(session) }
    LaunchedEffect(state, state.undo.pending) { state.onUndoSettled() }
    return state
}

/** The endpoint a dose of [regimenId] is written to (the attempt owner's endpoint). */
internal fun doseEndpoint(regimenId: String) = "supplements/$regimenId/log"

/** The regimen a frozen dose attempt is for: its owner's endpoint, set by [doseEndpoint]. */
internal val WriteSnapshot.regimenId: String get() = owner.endpoint.removePrefix("supplements/").removeSuffix("/log")

/** The canonical owner of a dose attempt in [familyId]: the login and offline scope
 *  it was ticked under, so a switch of session or account retires the attempt. */
internal fun doseWriteOwner(repo: com.dossiermd.data.DossierMDRepository, familyId: String): (SupplementOut) -> WriteOwner = { regimen ->
    WriteOwner(repo.tokens.formEpoch.value, repo.offlineScope()?.first.orEmpty(), familyId, regimen.member_id, doseEndpoint(regimen.id))
}

/** True while [owner] is still this repository's session and offline scope in [familyId]. */
internal fun doseWriteCurrent(repo: com.dossiermd.data.DossierMDRepository, familyId: String): (WriteOwner) -> Boolean = { owner ->
    owner.familyId == familyId && repo.tokens.formEpoch.value == owner.epoch &&
        (repo.offlineScope()?.let { it.first == owner.userId && it.second == owner.familyId } ?: true)
}
