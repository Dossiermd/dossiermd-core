package com.dossiermd.notify

import android.content.Context
import androidx.core.app.NotificationManagerCompat
import androidx.work.Operation
import com.dossiermd.data.TokenStore
import java.util.UUID
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext

// TWIN: iOS Notify/ReminderPublication.swift. Identity is store-local generation + adopted scope,
// never a rotating bearer token. Android notify is synchronous; no OS acceptance callback exists.
data class ReminderScope(val userId: String, val familyId: String)
data class ReminderLease internal constructor(
    val identity: TokenStore.ReminderIdentity,
    val scope: ReminderScope,
    val teardownGeneration: Long,
    val requestOwnerStamp: String,
    internal val issuer: UUID,
)

sealed interface ReminderActionOwner {
    data class Bound(val lease: ReminderLease) : ReminderActionOwner
    data class Unbound internal constructor(
        val identity: TokenStore.ReminderIdentity,
        val teardownGeneration: Long,
        internal val issuer: UUID,
    ) : ReminderActionOwner
    data object Rejected : ReminderActionOwner
}

/** The owner a reminder run started with, taken in one step before it awaits anything. */
internal class PollEntry(val identity: TokenStore.ReminderIdentity, val generation: Long, val lease: ReminderLease?)

class ReminderRetirement internal constructor() {
    private val completion = CompletableDeferred<Unit>()
    val isFinished: Boolean get() = completion.isCompleted
    suspend fun finish() { completion.await() }
    internal fun complete() { completion.complete(Unit) }
}

/** Delivery seams observe the actual synchronous boundary; they never grant admission. */
internal class ReminderDelivery(
    context: Context,
    cancelPolls: (() -> List<Operation>)? = null,
    clear: (() -> Unit)? = null,
    var beforeClear: (() -> Unit)? = null,
    var beforeEffect: (() -> Unit)? = null,
) {
    val cancelPolls: () -> List<Operation> = cancelPolls ?: { Reminders.cancelPolls(context) }
    val clear: () -> Unit = clear ?: { NotificationManagerCompat.from(context).cancelAll() }
}

/** State, notify/shown transactions and retirement share the token mutation monitor. No Main hop
 *  or await under it. DataStore transforms are IO-only (TokenStore.editPrefs). Cancellation
 *  Operations finish outside it, and bind stays closed through their completion and the clear. */
class ReminderPublication internal constructor(
    private val tokens: TokenStore,
    private val sessionLock: Any,
    internal val delivery: ReminderDelivery,
) {
    private val issuer = UUID.randomUUID()
    private var scope: ReminderScope? = null
    private var ownerStamp: String? = null
    private var teardownGeneration = 0L
    private var coldStartEligible = true
    private var bootstrapEligible = true
    /** No owner has left in this process, so it has only had the session it started with. */
    private var firstOwner = true
    private var retirement: ReminderRetirement? = null
    private val polls = mutableSetOf<Job>()
    // One retained operation, independent of the initiating caller's cancellation.
    private val drainScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    /** One poll's session read, and one feed read, at a time. Each owner has its own, so a retired
     *  read that is slow to stop never holds up the next owner's. */
    @Volatile internal var sessionMutex = Mutex()
        private set
    @Volatile internal var feedMutex = Mutex()
        private set
    /** When this process last started a feed read that succeeded; 0 for a new owner. */
    @Volatile internal var feedReadAtMs = 0L
    val currentRetirement: ReminderRetirement? get() = synchronized(sessionLock) { retirement }

    fun bind(scope: ReminderScope, identity: TokenStore.ReminderIdentity): Boolean = synchronized(sessionLock) {
        if (tokens.reminderAdoptionIdentity() != identity || retirement?.isFinished == false ||
            (this.scope != null && this.scope != scope)) return@synchronized false
        if (this.scope == null) {
            coldStartEligible = false
            bootstrapEligible = false
            retirement = null
            this.scope = scope
            ownerStamp = UUID.randomUUID().toString()
        }
        true
    }

    fun capture(): ReminderLease? = synchronized(sessionLock) {
        if (retirement != null) return@synchronized null
        val identity = tokens.reminderIdentity() ?: return@synchronized null
        ReminderLease(identity, scope ?: return@synchronized null, teardownGeneration,
            ownerStamp ?: return@synchronized null, issuer)
    }

    fun isCurrent(lease: ReminderLease): Boolean = synchronized(sessionLock) {
        retirement == null && lease.issuer == issuer && tokens.reminderIdentity() == lease.identity &&
            scope == lease.scope && ownerStamp == lease.requestOwnerStamp && teardownGeneration == lease.teardownGeneration
    }

    /** Lock-setting generation changes fence in-flight work while preserving passive shade owner. */
    internal fun invalidateIdentity() = synchronized(sessionLock) { teardownGeneration++ }

    fun retire(): ReminderRetirement = synchronized(sessionLock) {
        retirement?.let { return@synchronized it }
        coldStartEligible = false
        firstOwner = false
        invalidateIdentity()
        scope = null
        ownerStamp = null
        feedReadAtMs = 0L
        sessionMutex = Mutex()
        feedMutex = Mutex()
        val handle = ReminderRetirement()
        retirement = handle
        polls.forEach { it.cancel() }
        polls.clear()
        // Issue under publication exclusion, then await on IO before another owner can enqueue.
        val cancellations = delivery.cancelPolls()
        drainScope.launch {
            withContext(NonCancellable) {
                cancellations.forEach { it.result.get() }
                delivery.beforeClear?.invoke()
                tokens.lockedSession {
                    delivery.clear()
                    tokens.clearNoticeRecords()
                    handle.complete()
                }
            }
        }
        handle
    }

    /** Null while the session is sealed or signed out. */
    internal fun enter(): PollEntry? = synchronized(sessionLock) {
        tokens.reminderIdentity()?.let { PollEntry(it, generation(), capture()) }
    }

    internal fun registerPoll(job: Job, identity: TokenStore.ReminderIdentity, generation: Long): Boolean = synchronized(sessionLock) {
        if (!isCurrentBootstrap(identity, generation) || (scope == null && !bootstrapEligible)) false
        else {
            // Consume only a completed pre-bootstrap save/clear. A later teardown must create
            // its own generation/barrier even while the first headless /me is still pending.
            if (scope == null && retirement?.isFinished == true) retirement = null
            polls += job
            true
        }
    }
    internal fun unregisterPoll(job: Job) { synchronized(sessionLock) { polls -= job } }
    internal fun generation(): Long = synchronized(sessionLock) { teardownGeneration }
    internal fun isCurrentBootstrap(identity: TokenStore.ReminderIdentity, generation: Long): Boolean = synchronized(sessionLock) {
        (retirement == null || retirement?.isFinished == true) && tokens.reminderIdentity() == identity && teardownGeneration == generation
    }

    /** Bootstrap may bind only the unchanged unbound owner captured before /me, atomically. */
    internal fun bindBootstrap(scope: ReminderScope, identity: TokenStore.ReminderIdentity, generation: Long): ReminderLease? = synchronized(sessionLock) {
        if (!isCurrentBootstrap(identity, generation)) return@synchronized null
        // Another headless run (the poll and an alarm start together) bound this same owner first.
        if (this.scope == scope) return@synchronized capture()
        if (!bootstrapEligible || this.scope != null || !bind(scope, identity)) null else capture()
    }

    /** Preferences and an OS effect as one step that a retirement can't fall between. */
    internal suspend fun commit(owned: () -> Boolean, effect: suspend () -> Unit): Boolean = withContext(Dispatchers.IO) {
        val caller = currentCoroutineContext()
        tokens.lockedSession {
            caller.ensureActive()
            if (!owned()) false else { effect(); true }
        }
    }

    fun withLease(lease: ReminderLease, effect: () -> Unit): Boolean {
        delivery.beforeEffect?.invoke()
        return synchronized(sessionLock) { if (!isCurrent(lease)) false else { effect(); true } }
    }

    suspend fun publish(id: String, lease: ReminderLease, notify: () -> Boolean): Boolean = withContext(Dispatchers.IO) {
        val caller = currentCoroutineContext()
        delivery.beforeEffect?.invoke()
        tokens.lockedSession {
            caller.ensureActive()
            if (!isCurrent(lease) || id in tokens.shownNotificationIds()) false
            else if (!notify()) false
            else { tokens.addShownNotificationIds(listOf(id)); true }
        }
    }

    fun captureActionOwner(familyId: String, ownerStamp: String?): ReminderActionOwner = synchronized(sessionLock) {
        capture()?.let { lease ->
            // While this process still has the session it started with, a stamp from another process is
            // this owner's too: a retirement clears the shade, and the same tap on a cold start is
            // accepted as Unbound. Without this, a poll, a second look or opening the app between the
            // notice and the tap would make "✓ Taken" do nothing.
            val ownNotice = ownerStamp == lease.requestOwnerStamp ||
                (firstOwner && lease.identity == tokens.coldStartReminderIdentity)
            return@synchronized if (familyId == lease.scope.familyId && ownNotice)
                ReminderActionOwner.Bound(lease) else ReminderActionOwner.Rejected
        }
        val identity = tokens.reminderIdentity()
        if (coldStartEligible && retirement == null && scope == null && identity != null &&
            identity == tokens.coldStartReminderIdentity) ReminderActionOwner.Unbound(identity, teardownGeneration, issuer)
        else ReminderActionOwner.Rejected
    }

    fun isCurrent(owner: ReminderActionOwner): Boolean = synchronized(sessionLock) {
        when (owner) {
            is ReminderActionOwner.Bound -> isCurrent(owner.lease)
            is ReminderActionOwner.Unbound -> coldStartEligible && retirement == null && scope == null &&
                owner.issuer == issuer && owner.teardownGeneration == teardownGeneration &&
                owner.identity == tokens.coldStartReminderIdentity && tokens.reminderIdentity() == owner.identity
            ReminderActionOwner.Rejected -> false
        }
    }

    fun withActionOwner(owner: ReminderActionOwner, effect: () -> Unit): Boolean {
        delivery.beforeEffect?.invoke()
        return synchronized(sessionLock) { if (!isCurrent(owner)) false else { effect(); true } }
    }

    /** A cold locked UI acknowledged an earlier lock; its next duress/password exit is distinct.
     *  This never reopens cold-start action eligibility or grants a publication lease. */
    internal fun acknowledgeLockedRestore() = synchronized(sessionLock) {
        if (tokens.reminderIdentity() == null && scope == null && retirement?.isFinished == true) retirement = null
    }
}
