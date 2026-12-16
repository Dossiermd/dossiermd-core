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

class ReminderRetirement internal constructor() {
    private val completion = CompletableDeferred<Unit>()
    val isFinished: Boolean get() = completion.isCompleted
    suspend fun finish() { completion.await() }
    internal fun complete() { completion.complete(Unit) }
}

/** Delivery seams observe the actual synchronous boundary; they never grant admission. */
internal class ReminderDelivery(
    context: Context,
    val cancelPolls: () -> List<Operation> = { Reminders.cancelPolls(context) },
    val clear: () -> Unit = { NotificationManagerCompat.from(context).cancelAll() },
    var beforeClear: (() -> Unit)? = null,
    var beforeEffect: (() -> Unit)? = null,
)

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
    private var retirement: ReminderRetirement? = null
    private val polls = mutableSetOf<Job>()
    // One retained operation, independent of the initiating caller's cancellation.
    private val drainScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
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
        invalidateIdentity()
        scope = null
        ownerStamp = null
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
                    tokens.clearShownNotificationIds()
                    handle.complete()
                }
            }
        }
        handle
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
        if (!bootstrapEligible || !isCurrentBootstrap(identity, generation) || this.scope != null || !bind(scope, identity)) null else capture()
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
            return@synchronized if (familyId == lease.scope.familyId && ownerStamp == lease.requestOwnerStamp)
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
