package com.dossiermd.data

import android.content.Context
import androidx.datastore.preferences.core.MutablePreferences
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.updateAndGet
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private val Context.dataStore by preferencesDataStore("mm_session")

// The backend's X-Device-Id shape — a stored id failing this (corrupt / hand-edited) is re-minted.
private val DEVICE_ID_PATTERN = Regex("^[A-Za-z0-9_-]{8,64}$")

/** The three Data & background settings read together — see [TokenStore.backgroundSettingsBlocking]
 *  and the policy they feed in data/BackgroundPolicy.kt. */
data class BackgroundSettings(
    val wifiOnly: Boolean,
    val level: BackgroundLevel,
    val jobHealth: Boolean,
)

// Confirmed /me cache, usable only with the matching active vault owner.
// Twins: web AuthProvider.tsx ↔ iOS DossierMDRepository.swift (owned ME snapshot).
data class AccountDisplaySnapshot(val userId: String, val country: String?, val dateStyle: String?,
    val timeStyle: String?, val timezone: String?)

/** The login some work began under is over ([TokenStore.duringLogin]): stop, and say nothing. */
class LoginEndedException : CancellationException("The login this began under has ended")

/** [TokenStore] could not read the credential it must still remove: whatever is stored goes. */
private const val ANY_CREDENTIAL = "any"

/** One atomic credential journal. Lock mode seals the complete record and keeps only its
 *  unlocked value and generation-bound sealer in this process. TWIN: iOS TokenStore.swift. */
class TokenStore(
    private val context: Context,
    private val beforeCredentialWrite: () -> Unit = {},
    private val afterCredentialWrite: () -> Unit = {},
    private val requestIdFactory: () -> String = ::newRefreshRequestId,
    private val apiBase: () -> String = { ApiEnvironment.baseUrl },
    private val credentialPreferences: (suspend () -> Preferences)? = null,
    private val credentialKeyAvailable: () -> Boolean = { AppLock.keyExistsChecked() },
    internal var beforeCredentialRead: () -> Unit = {},
    // Re-seals the live refresh token under the data key a v2 biometric unlock handed over, or
    // answers null when that key does not open [current], the blob on disk ([AppLock.resealV2]). A
    // parameter only so a test can park a re-seal and land a sign-out there. Declared before
    // [pinResealer] so a trailing lambda still binds to that one.
    private val biometricResealer: (dataKey: ByteArray, current: String, refresh: String) -> String? = { k, current, refresh ->
        AppLock.resealV2(k, current, refresh.toByteArray())
    },
    val deadlineScheduler: com.dossiermd.data.offline.DeadlineScheduler = com.dossiermd.data.offline.SystemDeadlineScheduler,
    private val retryClock: () -> Double = { System.currentTimeMillis() / 1_000.0 },
    // Seals the live refresh token under the PIN an unlock handed over, or answers null when that
    // PIN does not open [current], the real blob on disk ([resealPinRefresh]). A parameter only so
    // a test can park a re-seal inside its PBKDF2 window and land a sign-out or a lock there.
    private val pinResealer: (pin: String, current: String, refresh: String) -> String? = { pin, current, refresh ->
        if (PinLock.open(pin, current) == null) null else PinLock.seal(pin, refresh.toByteArray())
    },
) {
    // A refresh is allowed to publish only into the login/unlock that started it.
    // The lock covers comparison AND disk/memory mutation, including rejection cleanup.
    // TWIN: iOS Data/TokenStore.swift.
    data class RefreshOwner(val generation: Long, val access: String?, val refresh: String,
        val sessionId: String? = null, val refreshGeneration: Long? = null) {
        override fun toString() = "RefreshOwner([redacted])"
    }
    internal val appContext: Context get() = context
    internal val sessionMutationLock = Any()
    data class ReminderIdentity(val generation: Long)
    // Construction-time latch: a later save must never become a cold-start notification owner.
    internal val coldStartReminderIdentity: ReminderIdentity?
    val reminderPublication: com.dossiermd.notify.ReminderPublication by lazy {
        com.dossiermd.notify.ReminderPublication(this, sessionMutationLock, com.dossiermd.notify.ReminderDelivery(context))
    }
    fun reminderIdentity(): ReminderIdentity? = lockedSession {
        refreshOwner()?.takeIf { it.access != null }?.let { ReminderIdentity(it.generation) }
    }
    fun reminderAdoptionIdentity(): ReminderIdentity? = lockedSession {
        refreshOwner()?.let { ReminderIdentity(it.generation) }
    }
    private var sessionGeneration = 0L
    private var formatRevision = 0L
    private var rejectedGeneration: Long? = null
    private var rejectedOwnerGeneration: Long? = null
    internal class EndingReservation(val generation: Long) {
        internal var notified = false
        @Volatile var active = true
            internal set
    }
    private var endingReservation: EndingReservation? = null
    // Synchronous finalization under the owner fence; callbacks must not await external work.
    internal var onReservedSessionFinalized: () -> Unit = {}
    internal var rejectionCleanupFactory: ((EndingReservation, RefreshRefusal) -> (() -> Boolean))? = null

    internal fun isRejectionFor(owner: RefreshOwner): Boolean = synchronized(sessionMutationLock) {
        rejectedGeneration == sessionGeneration && rejectedOwnerGeneration == owner.generation
    }

    internal fun reserveReauthentication(owner: RefreshOwner): EndingReservation? = lockedSession {
        if (!requiresRefreshSignIn()) return@lockedSession null
        reserveEnding(owner)
    }

    private suspend fun reserveEnding(owner: RefreshOwner?): EndingReservation? {
        if (endingReservation != null) return null
        if (owner != null && (credentialPrefs()[credentialKey] != installedItem ||
            currentRecord()?.let { owns(owner, it) } != true)) return null
        return EndingReservation(sessionGeneration).also { endingReservation = it }
    }

    internal fun withEndingReservation(reservation: EndingReservation, action: () -> Unit): Boolean =
        synchronized(sessionMutationLock) {
            if (endingReservation !== reservation || !reservation.active || sessionGeneration != reservation.generation) false
            else { action(); true }
        }

    // TWIN: iOS releaseEnding. An aborted reservation recovers only the UI owner it stopped.
    internal fun releaseEnding(reservation: EndingReservation) {
        val hook = onSessionEndingAborted
        val release = {
            synchronized(sessionMutationLock) {
                if (endingReservation === reservation && sessionGeneration == reservation.generation) {
                    endingReservation = null
                    reservation.active = false
                    if (reservation.notified) hook?.invoke(reservation.generation)
                }
            }
        }
        if (hook == null) release() else runBlocking(Dispatchers.Main.immediate) { release() }
    }

    internal fun finishEnding(reservation: EndingReservation, refusal: RefreshRefusal? = null): Boolean {
        val finished = withSessionEnding { ending -> lockedSession {
            if (endingReservation !== reservation || !reservation.active || sessionGeneration != reservation.generation) false
            else {
                if (refusal == null) ending()
                bumpGeneration()
                // Ended even when its credential is still to be removed: the person must reach the sign-in form.
                try { clearValue() } catch (error: Exception) { if (condemned == null) throw error }
                onReservedSessionFinalized()
                if (refusal != null) {
                    rejectedGeneration = sessionGeneration
                    rejectedOwnerGeneration = reservation.generation
                }
                true
            }
        } }
        if (finished && refusal != null) rejectionEvents.trySend(refusal)
        return finished
    }


    /** A queued rejection signal must not clear a subsequent sealed-and-locked login. */
    fun isCurrentRejection(): Boolean = synchronized(sessionMutationLock) {
        rejectedGeneration == sessionGeneration
    }

    internal fun <T> lockedSession(parent: kotlinx.coroutines.Job? = null, block: suspend () -> T): T =
        synchronized(sessionMutationLock) { runBlocking(parent ?: kotlin.coroutines.EmptyCoroutineContext) { block() } }

    private suspend fun <T> mutateSession(block: suspend () -> T): T = withContext(Dispatchers.IO) {
        val caller = currentCoroutineContext()
        lockedSession { caller.ensureActive(); block() }
    }

    /**
     * Every `mm_session` edit goes through here. DataStore runs an edit's transform in the
     * CALLER's context and runs one store's edits one at a time, so a preference write launched on
     * Main needed the main looper, and every later edit waited behind it, including one an IO
     * thread made while holding [sessionMutationLock]. Main then blocked on that monitor
     * ([setMemoryTokens], [clearMemory], [refreshOwner]) and the app froze until force-quit. On IO,
     * no transform of this store ever needs Main.
     */
    internal suspend fun editPrefs(transform: suspend (MutablePreferences) -> Unit): Preferences {
        val fence = currentCoroutineContext()[LoginFence]
        return withContext(Dispatchers.IO) {
            context.dataStore.edit {
                // Checked inside the transform: edits run one at a time and a sign-out moves the
                // counter before its own wipe, so a late edit is refused or wiped, never kept.
                if (fence != null && fence.login != logins.value) throw LoginEndedException()
                transform(it)
            }
        }
    }

    // Moves only when a login ends ([clearValue], duress) or another one replaces it ([save]).
    // Not [sessionGeneration]: that also moves on an app lock, which must not stop a sync.
    private val logins = MutableStateFlow(0)

    /** Which login this is; compare two reads to learn whether it ended in between. */
    fun loginGeneration(): Int = logins.value

    /** Here and not in [onSessionEnding]: an ending that is called off keeps the new phrase, which
     *  may already be the family's only one. */
    private fun loginEnded(): Int {
        val next = logins.updateAndGet { it + 1 }
        FamilyKeyChange.forget()
        return next
    }

    private class LoginFence(val login: Int) : AbstractCoroutineContextElement(LoginFence) {
        companion object Key : CoroutineContext.Key<LoginFence>
    }

    /**
     * Runs work that sends or stores one person's data only for as long as the login it began
     * under lasts. When that login ends, [block] is cancelled, any [editPrefs] still under way in
     * it is refused, and the caller gets a [LoginEndedException]: nothing is sent with the next
     * person's token or stored for them. A call inside another one keeps the outer login.
     * [login] is for work that began earlier, before its first request.
     * TWIN: iOS TokenStore.loginGeneration / withLogin.
     */
    suspend fun <T> duringLogin(login: Int = loginGeneration(), block: suspend () -> T): T {
        if (currentCoroutineContext()[LoginFence] != null) return block()
        if (login != logins.value) throw LoginEndedException()
        return coroutineScope {
            // On IO, so that cancelling it under [sessionMutationLock] resumes nothing in place.
            val work = async(Dispatchers.IO + LoginFence(login)) { block() }
            // Unconfined: the cancel lands before the sign-out goes on.
            val watch = launch(Dispatchers.Unconfined) {
                logins.first { it != login }
                work.cancel(LoginEndedException())
            }
            try { work.await() } finally { watch.cancel() }
        }
    }

    /** One store made only while [login] is current, and never split by a sign-out: for what is kept
     *  outside [editPrefs]. TWIN: iOS withLogin. */
    suspend fun <T> whileLogin(login: Int, block: suspend () -> T): T = mutateSession {
        if (login != logins.value) throw LoginEndedException()
        block()
    }

    /** A sign-out has begun on this login: what it holds back or deletes must not change any more.
     *  TWIN: iOS TokenStore.isEnding. */
    internal val isEnding: Boolean get() = synchronized(sessionMutationLock) { endingReservation != null }

    /** THE place a generation change drops held secrets: a PIN or a biometric data key held for a
     *  re-seal belongs to the generation that handed it over. Callers hold [sessionMutationLock]. */
    // TWIN: iOS TokenStore.sessionBoundaryChanged; web LOCAL_PHI_CLEARED_EVENT.
    // A non-secret signal lets surviving screens drop one-response authority on lock/sign-out.
    private val boundaryRevision = kotlinx.coroutines.flow.MutableStateFlow(0L)
    val sessionBoundary: kotlinx.coroutines.flow.StateFlow<Long> = boundaryRevision

    // Moves with every generation except an app lock and its unlock: what a person typed, and a save
    // still on the wire, belong to the login and wait behind the lock screen. Anything secret or
    // one-time follows [sessionBoundary] instead.
    private val formRevision = MutableStateFlow(0L)
    val formEpoch: kotlinx.coroutines.flow.StateFlow<Long> = formRevision

    /** An app lock covers the login that was open. False for a cold start behind the lock and for
     *  the signed-out look a duress PIN opens. */
    @Volatile var lockedInPlace = false
        private set

    private fun bumpGeneration(sameLogin: Boolean = false) {
        endingReservation?.active = false
        endingReservation = null
        reminderPublication.invalidateIdentity()
        sessionGeneration++
        refreshCooldown = null
        refreshedAccessOwner = null
        boundaryRevision.value = sessionGeneration
        if (!sameLogin) formRevision.value = sessionGeneration
        lockedInPlace = false
        credentialChangeGeneration = null
        credentialChangeSessionId = null
        deferredRefusal = null
        heldPin = null
        dropHeldKey()
    }

    /** Zero the held biometric data key, then forget it. Callers hold [sessionMutationLock]. */
    private fun dropHeldKey() {
        heldKey?.bytes?.fill(0)
        heldKey = null
    }

    /** Hold a copy of [dataKey] for the CURRENT generation; the caller zeroes its own. */
    private fun holdKey(dataKey: ByteArray?) {
        dropHeldKey()
        heldKey = dataKey?.let { HeldKey(sessionGeneration, it.copyOf()) }
    }

    fun refreshOwner(): RefreshOwner? = lockedSession {
        try { currentRecord()?.let { ownerOf(it) } }
        catch (error: Exception) {
            noteCredentialFailure(error)
            credentialsUnavailable = true
            null
        }
    }

    /** UI action waits belong to one login/unlock; this read never touches DataStore. */
    fun sessionOwnerGeneration(): Long = synchronized(sessionMutationLock) { sessionGeneration }

    // TWIN: iOS TokenStore.withSessionGeneration. TokenStore → LocalPhi lock order.
    fun withSessionGeneration(expected: Long, publish: () -> Unit): Boolean = synchronized(sessionMutationLock) {
        if (sessionGeneration != expected) false else { publish(); true }
    }

    // TWIN: iOS beforeSessionAdoptionRead. Test seam for failure at the final storage guard.
    internal var beforeSessionAdoptionRead: () -> Unit = {}

    // TWIN: iOS withSessionAdoption. False means stale/superseded; unavailable storage throws
    // so the UI can offer Retry without publishing or retiring the saved owner.
    internal fun withSessionAdoption(expected: Long, publish: () -> Unit): Boolean = lockedSession {
        if (sessionGeneration != expected) return@lockedSession false
        val live = try {
            beforeSessionAdoptionRead()
            currentRecord()
        } catch (cancelled: CancellationException) { throw cancelled }
        catch (error: Exception) {
            noteCredentialFailure(error)
            credentialsUnavailable = true
            storageFailure()
        }
        if (credentialsUnavailable) storageFailure()
        if (live?.refresh_superseded != false) return@lockedSession false
        publish()
        true
    }

    fun accessForOwner(owner: RefreshOwner): String? = lockedSession {
        if (sessionGeneration == owner.generation) currentRecord()?.access_token else null
    }

    // TWIN: iOS accessForOwnerChecked. An unreadable current owner is never a rejection.
    fun accessForOwnerChecked(owner: RefreshOwner): String? = lockedSession {
        if (sessionGeneration != owner.generation) return@lockedSession null
        val live = try { currentRecord() } catch (error: Exception) {
            noteCredentialFailure(error)
            throw java.io.IOException("Credentials unavailable")
        }
        if (credentialsUnavailable) storageFailure()
        live?.access_token
    }

    /** [changeId] is the password change this refresh asked about: its answer settles that change,
     *  with the session the change issued or with the next pair of the same session. */
    suspend fun saveRefreshed(owner: RefreshOwner, tokens: TokenPair, changeId: String? = null): Boolean =
        publishPair(owner, tokens, replacement = false, changeId = changeId)

    // The password change in flight ([beginCredentialChange]) and the first refresh refusal that
    // landed while it was open. Guarded by [sessionMutationLock]. TWIN: iOS Data/TokenStore.swift.
    private var credentialChangeGeneration: Long? = null
    private var credentialChangeSessionId: String? = null
    private var deferredRefusal: Pair<RefreshOwner, RefreshRefusal>? = null

    /**
     * Open the credential-change fence for [owner]'s generation.
     *
     * A password change commits a `token_version` bump before it answers, so from that moment every
     * token this device holds is dead until the answer's pair publishes. Any other request that 401s
     * in that window has its refresh refused as DossierMD's JSON 401 `revoked`, and that signed out
     * and wiped the vault and the unsent queue, with the live pair still on the wire. While the fence
     * is open such a refusal is deferred, not applied ([rejectRefresh]): the call fails as offline
     * (Network.kt's authenticator), and [endCredentialChange] decides. It never blocks, so the
     * change's own 401 cannot deadlock on it.
     */
    fun beginCredentialChange(owner: RefreshOwner) {
        synchronized(sessionMutationLock) {
            if (sessionGeneration != owner.generation || credentialChangeGeneration != null) return
            credentialChangeGeneration = owner.generation
            credentialChangeSessionId = owner.sessionId
            deferredRefusal = null
            refreshedAccessOwner = null
        }
    }

    /**
     * Seal a new change ID into [owner]'s record, under the open fence and before the change is
     * sent. If the answer is lost, every refresh after the fence closes carries the ID, also after
     * a restart: the server then hands this device the session the change issued, or rules the
     * change out. Null when the login moved on or an earlier change is unsettled; a failed write
     * throws. Nothing was sent then.
     */
    suspend fun beginChange(owner: RefreshOwner): String? {
        if (pendingChange() != null) return null // its outcome is still unknown
        val id = requestIdFactory()
        return if (editRecord(owner) { it.copy(pending_change_id = id) }) id else null
    }

    /** DossierMD refused the change [id]: nothing was saved, so nothing needs settling. */
    suspend fun dropChange(owner: RefreshOwner, id: String) {
        editRecord(owner) { if (it.pending_change_id == id) it.copy(pending_change_id = null) else it }
    }

    fun pendingChange(): String? = lockedSession { currentRecord()?.pending_change_id }

    /** Rewrite the record of [owner]'s login under its seal. A refresh that rotated it meanwhile
     *  only means "read it again", as in [publishCredentialPair]. */
    private suspend fun editRecord(owner: RefreshOwner, edit: (CredentialRecord) -> CredentialRecord): Boolean {
        while (true) {
            val live = refreshOwner()?.takeIf { it.generation == owner.generation } ?: return false
            val s = snapshot(live, false) ?: if (refreshOwner() == live) return false else continue
            val current = withContext(Dispatchers.Default) { decodeSnapshot(s) }
            if (!matchesCredential(live, current)) return false
            val next = edit(current)
            if (commit(s, next, sealSnapshot(s, next), false)) return true
        }
    }

    /** Explicit repository refreshes must respect the same password-change fence as the
     * authenticator. The caller may decide to sign out only when this returns false. */
    internal fun holdRefreshRefusal(owner: RefreshOwner, refusal: RefreshRefusal): Boolean = lockedSession {
        if (sessionGeneration != owner.generation || refreshToken() != owner.refresh || credentialChangeGeneration != owner.generation) false
        else {
            refreshedAccessOwner = null
            if (deferredRefusal == null) deferredRefusal = owner to refusal
            true
        }
    }

    /** Close the fence [beginCredentialChange] opened. A pair that [published] makes a deferred
     *  refusal stale, so it is dropped, and so does a change with no known outcome
     *  ([pendingChange]); otherwise the refusal is applied now, through
     *  [rejectRefresh]'s own ownership check. Outside the lock, as any rejection's cleanup. */
    fun endCredentialChange(owner: RefreshOwner, published: Boolean) {
        val deferred = synchronized(sessionMutationLock) {
            if (credentialChangeGeneration != owner.generation) return
            credentialChangeGeneration = null
            credentialChangeSessionId = null
            deferredRefusal.also { deferredRefusal = null }
        }
        if (!published && deferred != null && pendingChange() == null) rejectRefresh(deferred.first, deferred.second)
    }

    /**
     * Publish a password change's [pair] into the login that started it ([before]'s generation), the
     * way a refresh publishes. A refresh minted before the change can publish between reading the
     * current owner and saving, and [saveRefreshed] then refuses because the owner rotated; for the
     * SAME generation that only means "read the owner again". Dropping the pair there
     * closed the dialog as a success while the store held dead tokens. False once the generation
     * changed: a sign-out, a lock or another sign-in landed and must not be written over.
     */
    suspend fun publishCredentialPair(before: RefreshOwner, pair: TokenPair): Boolean {
        while (true) {
            val current = refreshOwner() ?: return false
            if (current.generation != before.generation) return false
            if (synchronized(sessionMutationLock) { credentialChangeGeneration != before.generation }) return false
            if (publishPair(current, pair, replacement = true)) return true
        }
    }

    fun rejectRefresh(owner: RefreshOwner, refusal: RefreshRefusal = RefreshRefusal.UNKNOWN): Boolean =
        endRejectedSession(owner, refusal)

    // Direct clear and refresh refusal share reservation, scoped cleanup and finalization.
    // A null owner is the explicit clear operation, including an already absent/locked session.
    // TWIN: iOS endRejectedSession.
    private fun endRejectedSession(owner: RefreshOwner?, refusal: RefreshRefusal): Boolean {
        val reserved = withSessionEnding { ending -> lockedSession {
            if (owner != null && holdRefreshRefusal(owner, refusal)) return@lockedSession null
            val reservation = reserveEnding(owner) ?: return@lockedSession null
            try {
                val cleanup = rejectionCleanupFactory?.invoke(reservation, refusal)
                    ?: { sessionRejectionCleanup?.invoke(refusal); true }
                reservation.notified = true
                ending()
                reservation to cleanup
            } catch (error: Exception) {
                releaseEnding(reservation)
                throw error
            }
        } } ?: return false
        try {
            // No IO cleanup under the token monitor. Scope/generation were captured at reservation.
            if (!reserved.second()) return false
            return finishEnding(reserved.first, refusal)
        } finally { releaseEnding(reserved.first) }
    }

    // The refresh currently on the wire for each owner — see [refreshOnce].
    // One restore arriving after publication can consume that handoff; a fresh 401 cannot.
    // TWIN: iOS Data/TokenStore.swift. Guarded by [sessionMutationLock].
    private var refreshedAccessOwner: RefreshOwner? = null
    sealed interface RefreshResult {
        data class Refreshed(val access: String) : RefreshResult {
            override fun toString() = "Refreshed([redacted])"
        }
        data object Unreachable : RefreshResult
        data object Rejected : RefreshResult
        data class Refused(val refusal: RefreshRefusal) : RefreshResult
        data object SignInRequired : RefreshResult
    }
    private class RefreshFlight {
        val done = java.util.concurrent.CountDownLatch(1)
        @Volatile var result: RefreshResult = RefreshResult.Unreachable
        @Volatile var failure: Exception? = null
    }
    private data class FlightKey(val generation: Long, val fingerprint: String)
    private val refreshFlights = java.util.concurrent.ConcurrentHashMap<FlightKey, RefreshFlight>()
    private val refreshScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.IO)
    @Volatile internal var onRefreshJoined: () -> Unit = {}
    private class RefreshTransport(val service: ApiService, val base: String)
    @Volatile private var refreshTransport: RefreshTransport? = null

    internal fun configureRefresh(service: ApiService, apiBase: String) {
        refreshTransport = RefreshTransport(service, normalizedApiBase(apiBase))
    }

    // TWIN: web/src/lib/api.ts ↔ ios/DossierMD/Data/TokenStore.swift. Process memory only.
    private class RefreshCooldown(val generation: Long, val fingerprint: String, val retry: com.dossiermd.ui.AuthRetry)
    private var refreshCooldown: RefreshCooldown? = null
    private fun refreshFingerprint(value: String): String = java.security.MessageDigest.getInstance("SHA-256")
        .digest(value.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }

    internal fun activeRefreshRetry(owner: RefreshOwner): com.dossiermd.ui.AuthRetry? = lockedSession {
        val cooldown = refreshCooldown ?: return@lockedSession null
        if (sessionGeneration != owner.generation || refreshToken() != owner.refresh) return@lockedSession null
        if (cooldown.generation != owner.generation || cooldown.fingerprint != refreshFingerprint(owner.refresh)) return@lockedSession null
        if (cooldown.retry.deadlineEpochSeconds <= retryClock()) {
            refreshCooldown = null
            null
        } else cooldown.retry
    }

    private fun recordRefreshRetry(owner: RefreshOwner, retry: com.dossiermd.ui.AuthRetry): Boolean = lockedSession {
        if (sessionGeneration != owner.generation || refreshToken() != owner.refresh) false
        else {
            refreshedAccessOwner = null
            refreshCooldown = RefreshCooldown(owner.generation, refreshFingerprint(owner.refresh), retry)
            true
        }
    }

    /** All consumers use the configured dedicated transport, never the main dispatcher. */
    internal fun refreshSession(owner: RefreshOwner, reusePublishedAccess: Boolean = false): RefreshResult {
        val transport = refreshTransport ?: return RefreshResult.Unreachable
        return refreshOnce(owner, reusePublishedAccess) {
            if (refreshOwner() != owner) return@refreshOnce newerDurableAccess(owner) ?: RefreshResult.Rejected
            if (requiresRefreshSignIn()) return@refreshOnce RefreshResult.SignInRequired
            if (!rotationReady(owner) || transport.base != normalizedApiBase(apiBase())) return@refreshOnce RefreshResult.Unreachable
            var askedAbout: String? = null
            try {
                val pending = prepareRefresh(owner) ?: return@refreshOnce newerDurableAccess(owner) ?: RefreshResult.Rejected
                askedAbout = pending.request.change_id
                val pair = transport.service.refresh(pending.request)
                if (saveRefreshed(owner, pair, askedAbout)) RefreshResult.Refreshed(pair.access_token)
                else newerDurableAccess(owner) ?: RefreshResult.Rejected
            } catch (cancelled: CancellationException) { throw cancelled }
            catch (e: Exception) {
                if (authRetry(e, retryClock()) != null) throw e // sole flight records the full auth cooldown
                if (e is retrofit2.HttpException && e.code() == 409 &&
                    com.dossiermd.data.offline.OfflinePolicy.isApiRejection(e, setOf(409)) &&
                    peekErrorDetail(e)?.takeIf { it.isJsonObject }?.asJsonObject?.get("code")?.asString == "refresh_superseded") {
                    newerDurableAccess(owner) ?: if (markRefreshSuperseded(owner)) RefreshResult.SignInRequired else RefreshResult.Rejected
                } else if (com.dossiermd.data.offline.OfflinePolicy.isApiRejection(e)) {
                    val refusal = RefreshRefusal.of(e)
                    if (askedAbout == null && pendingChange() != null) {
                        // Sent while a change was on the wire: the refusal may only mean
                        // that the change went through. The refresh that asks about it decides.
                        holdRefreshRefusal(owner, refusal)
                        RefreshResult.Unreachable
                    } else if (rejectRefresh(owner, refusal)) RefreshResult.Refused(refusal) else RefreshResult.Unreachable
                } else {
                    // A token published for the same session meanwhile is as good as this flight's own.
                    // Read it with the checked read: [newerDurableAccess] holds the owner back when the
                    // store cannot be read, and a failed refresh must leave the session as it was.
                    val live = runCatching { accessForOwnerChecked(owner) }.getOrNull()
                    if (live == null || live == owner.access) RefreshResult.Unreachable
                    else newerDurableAccess(owner) ?: RefreshResult.Unreachable
                }
            }
        }
    }

    // One checked reread; a different local login or sid cannot lend its bearer to this request.
    internal fun newerDurableAccess(owner: RefreshOwner): RefreshResult.Refreshed? = lockedSession {
        val state = credentialState()
        val current = (state as? CredentialLoadState.Present)?.owner ?: return@lockedSession null
        if (current.generation != owner.generation || current.sessionId != owner.sessionId || current == owner ||
            current.access == owner.access || hasPendingRefresh() || requiresRefreshSignIn()) null
        else current.access?.let { RefreshResult.Refreshed(it) }
    }

    /** Sole election/wait path. A cancelled/interruptible waiter never owns the worker. */
    fun refreshOnce(owner: RefreshOwner, reusePublishedAccess: Boolean = false, refresh: suspend () -> RefreshResult): RefreshResult {
        activeRefreshRetry(owner)?.let { throw RefreshDeferredIOException(it) }
        val key = FlightKey(owner.generation, refreshFingerprint(owner.refresh))
        val mine = RefreshFlight()
        val flight = lockedSession {
            refreshFlights[key]?.let { return@lockedSession it }
            val current = refreshOwner()
            if (current != owner) return@lockedSession null
            if (reusePublishedAccess && refreshedAccessOwner == owner && credentialChangeGeneration != owner.generation &&
                !hasPendingRefresh() && !requiresRefreshSignIn()) {
                refreshedAccessOwner = null
                mine.result = owner.access?.let { RefreshResult.Refreshed(it) } ?: RefreshResult.Unreachable
                mine.done.countDown()
                return@lockedSession mine
            }
            refreshedAccessOwner = null
            refreshFlights[key] = mine
            mine
        } ?: return newerDurableAccess(owner) ?: RefreshResult.Rejected
        if (flight === mine && mine.done.count != 0L) {
            refreshScope.launch {
                try {
                    // TWIN: iOS refreshFlight. Bound the whole flight, including persistence,
                    // refusal cleanup and cooldown recording; waiters never await its unwind.
                    mine.result = com.dossiermd.data.offline.OfflinePolicy.withDeadline(
                        com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS, deadlineScheduler) {
                        try {
                            activeRefreshRetry(owner)?.let { throw RefreshDeferredIOException(it) }
                            refresh()
                        } catch (cancelled: CancellationException) { throw cancelled }
                        catch (e: Exception) {
                            val retry = authRetry(e, retryClock())
                            if (retry != null) {
                                recordRefreshRetry(owner, retry)
                                throw RefreshDeferredIOException(retry)
                            }
                            RefreshResult.Unreachable
                        }
                    } ?: RefreshResult.Unreachable
                } catch (e: Exception) {
                    mine.failure = e as? RefreshDeferredIOException
                    mine.result = RefreshResult.Unreachable
                } finally {
                    refreshFlights.remove(key, mine)
                    mine.done.countDown()
                }
            }
        }
        onRefreshJoined()
        try { flight.done.await() }
        catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
            throw java.io.InterruptedIOException("interrupted waiting for the token refresh").apply { initCause(e) }
        }
        flight.failure?.let { throw it }
        return flight.result
    }

    private val access = stringPreferencesKey("access")
    private val refresh = stringPreferencesKey("refresh")
    // Biometric app-lock: sealed refresh token (iv:ciphertext), the on/off flag, and the
    // auto-lock idle timeout in minutes (0 = lock immediately on return to foreground).
    private val encRefresh = stringPreferencesKey("enc_refresh")
    private val bioEnabled = stringPreferencesKey("biometric_enabled")
    // PIN app-lock with duress (see [PinLock]). `pin_enabled` gates the mode; `enc_refresh_pin`
    // is the real refresh sealed under the real-PIN key; `duress_seal` is ALWAYS present (a filler
    // when no duress PIN is set) so the on-disk artifact set never reveals whether duress is armed.
    private val pinEnabled = stringPreferencesKey("pin_enabled")
    private val encRefreshPin = stringPreferencesKey("enc_refresh_pin")
    private val duressSeal = stringPreferencesKey("duress_seal")
    private val lockTimeout = stringPreferencesKey("lock_timeout_min")
    private val widgetLockDeadline = stringPreferencesKey("widget_lock_deadline")
    private val lockDueAt = stringPreferencesKey("lock_due_at_ms")
    // Whether we've already offered to set up biometric unlock (so we ask once, not every login).
    private val bioPromptShown = stringPreferencesKey("biometric_prompt_shown")
    private val sourceId = stringPreferencesKey("health_source_id")
    // "_v2": the v1 cursor advanced even on empty syncs, pinning the window to "now"
    // and hiding backfilled history. Bumping the key resets that stale cursor once.
    private val lastSync = stringPreferencesKey("last_sync_v2")
    // Older days still to send: what is left of the first import, and days written late.
    private val healthPending = stringSetPreferencesKey("health_pending")
    // Health Connect's changes feed: where we are in it, the record types it is for, and when it was read.
    private val healthChangesToken = stringPreferencesKey("health_changes_token")
    private val healthChangesTypes = stringSetPreferencesKey("health_changes_types")
    private val healthChangesAt = stringPreferencesKey("health_changes_at")
    // Types the person allowed once and then took back, with the time their data was last read ("Name|instant").
    private val healthTypesGone = stringSetPreferencesKey("health_types_gone")
    // The last day that was out of reach at the first import, when older data was not allowed.
    private val healthHistoryTo = stringPreferencesKey("health_history_to")
    // The packages of the apps whose data the last finished sync read.
    private val healthSources = stringSetPreferencesKey("health_sources")
    private val healthGranted = stringPreferencesKey("health_access_granted")
    private val theme = stringPreferencesKey("theme_mode")
    private val accent = stringPreferencesKey("accent")
    private val highContrast = stringPreferencesKey("high_contrast")
    // Privacy: block screenshots + hide app contents in the recent-apps switcher (FLAG_SECURE).
    private val secureScreen = stringPreferencesKey("secure_screen")
    private val widgetSnapshot = stringPreferencesKey("widget_snapshot")
    // Privacy: whether glanceable surfaces (lock-screen widgets, the watch's latest-reading
    // complication) may show full detail rather than counts. ON by default — the surfaces are
    // near-useless redacted, and this is a personal health app where the owner is normally the
    // only viewer. Turning it off restores the counts-only rendering. Deliberately device-local
    // rather than synced: it describes THIS device's screens, and syncing it would impose one
    // phone's threat model on every device on the account.
    private val lockScreenDetail = stringPreferencesKey("lock_screen_detail")
    private val dateStyle = stringPreferencesKey("date_style")
    private val timeStyle = stringPreferencesKey("time_style")
    // The ACCOUNT's IANA zone from /me, cached on the device so a headless entry point — a widget
    // render, a WorkManager tick, a quick-log from the home screen — can answer "what day is it for
    // this patient?" before any session load has primed the in-memory global (architecture-08).
    private val accountTimeZone = stringPreferencesKey("account_time_zone")
    private val accountDisplay = stringPreferencesKey("account_display_v1")
    private val shownNotes = stringPreferencesKey("shown_notification_ids")
    private val doseSlots = stringPreferencesKey("dose_alarm_slots")
    /** Written with a new sign-in's credentials while the last session's notices may still be on screen. */
    private val noticesToClear = stringPreferencesKey("notices_to_clear")
    // User ids that have dismissed/finished the getting-started wizard. Keyed by
    // user so the flag doesn't leak between accounts on a shared device.
    private val gettingStartedDone = stringPreferencesKey("getting_started_dismissed")
    // Selected API environment ([ApiEnv.id]) — device config, not session state: it survives
    // [clear] (logout) so the live client's base URL and the persisted choice never diverge.
    private val apiEnvKey = stringPreferencesKey("api_env")
    // The own server's address ([ApiEnvironment.customBaseUrl]) — device config beside
    // [apiEnvKey], kept across [clear] with it.
    private val apiCustomUrlKey = stringPreferencesKey("api_custom_url")
    // Per-install device id (a random UUID minted once) — sent as X-Device-Id on every call so
    // the backend recognises this install at token issuance (signed-in devices list + new-device
    // sign-in alerts). Deliberately NOT a hardware id (no ANDROID_ID): it identifies an app
    // install, not the phone. Like [apiEnvKey] it's device identity, not session state, so it
    // survives [clear] (logout / refresh failure) — a reset id would make every re-login look
    // like a brand-new device (alert fatigue + duplicate rows in the devices list).
    private val deviceIdKey = stringPreferencesKey("device_id")

    // On-device LibreView (CGM) connection. Credentials are the ONE sensitive value here and
    // ride [cgmCreds] *sealed* under a Keystore key (see [CgmCredentialStore]); the rest is
    // non-sensitive sync bookkeeping (which person, resolved region, dedup watermark, status).
    private val cgmCreds = stringPreferencesKey("cgm_creds")
    private val cgmConnected = stringPreferencesKey("cgm_connected")
    private val cgmRegion = stringPreferencesKey("cgm_region")
    private val cgmMember = stringPreferencesKey("cgm_member")
    // The LibreLinkUp patient this connection imports (see LibreLinkUpClient.selectPatient).
    private val cgmPatient = stringPreferencesKey("cgm_patient")
    private val cgmSourceId = stringPreferencesKey("cgm_source_id")
    private val cgmWatermark = stringPreferencesKey("cgm_watermark")
    private val cgmLastSync = stringPreferencesKey("cgm_last_sync")
    private val cgmLastError = stringPreferencesKey("cgm_last_error")
    private val cgmReadingCount = stringPreferencesKey("cgm_reading_count")
    // Pushed-glucose broadcast (data/GlucoseBroadcast.kt). OFF unless explicitly enabled — this
    // path lets another app on the phone write into a medical record. The target family/member is
    // captured at opt-in because the receiver must resolve "whose reading is this?" with NO session
    // load and no network: it fires about once a minute. It is stored separately from [cgmMember]
    // because that one is written only by a successful LibreView connect, and the users this
    // feature exists for (GlucoDataHandler / Juggluco) never do one.
    private val cgmBroadcastEnabled = stringPreferencesKey("cgm_broadcast_enabled")
    private val cgmBroadcastFamily = stringPreferencesKey("cgm_broadcast_family")
    private val cgmBroadcastMember = stringPreferencesKey("cgm_broadcast_member")
    private val cgmBroadcastBuffer = stringPreferencesKey("cgm_broadcast_buffer")
    private val cgmBroadcastSince = stringPreferencesKey("cgm_broadcast_since")
    // Readings that were dropped unsaved. The count and time stay on the card after readings go
    // through again, or nobody would see them; the next loss after that starts a new count.
    private val cgmBroadcastDropped = intPreferencesKey("cgm_broadcast_dropped")
    private val cgmBroadcastDroppedAt = longPreferencesKey("cgm_broadcast_dropped_at")
    private val cgmBroadcastDropping = booleanPreferencesKey("cgm_broadcast_dropping")
    // The latest minutes sent, so that a repeat is not sent again (see bufferReading).
    private val cgmBroadcastSent = stringPreferencesKey("cgm_broadcast_sent")
    // Newest reading already patched into the widget/Wear snapshot, so a re-broadcast of the same
    // value doesn't re-write the snapshot and re-push to the watch (see [cgmGlanceAt]).
    private val cgmGlanceAt = stringPreferencesKey("cgm_glance_at")
    private val cgmLiveHeartbeat = stringPreferencesKey("cgm_live_heartbeat")
    // Opt-in foreground live pull (notify/CgmLiveService). OFF by default: it costs a permanent
    // notification and real battery, so it is never something the user didn't ask for.
    private val cgmLiveEnabled = stringPreferencesKey("cgm_live_enabled")
    private val cgmLiveInterval = stringPreferencesKey("cgm_live_interval_min")
    // On-device screen-time sync (Android UsageStats). "1" == enabled; member + status only.
    private val screenTimeEnabled = stringPreferencesKey("screen_time_enabled")
    private val screenTimeMember = stringPreferencesKey("screen_time_member")
    private val screenTimeLastSync = stringPreferencesKey("screen_time_last_sync")
    private val screenTimeLastError = stringPreferencesKey("screen_time_last_error")
    // Data & background settings (see data/BackgroundPolicy.kt) — how much battery and mobile
    // data this device may spend in the background. Device-local by nature: they describe THIS
    // phone's connection, not the account. Both the KEY strings and the VALUE shapes are
    // platform-identical with the iOS twin ("true"/"false" for the two switches, the raw
    // lowercase level for [bgLevel]) — deliberately not this store's older "1"/"0" convention,
    // so a setting written on one platform reads identically on the other.
    private val bgWifiOnly = stringPreferencesKey("bg_wifi_only")
    private val bgLevel = stringPreferencesKey("bg_level")
    private val bgJobHealth = stringPreferencesKey("bg_job_health")

    // TokenAuthenticator is synchronous and can clear a rejected session below the UI layer.
    // This one-shot signal lets the active view model immediately leave authenticated screens.
    // It carries why DossierMD refused the refresh ([RefreshRefusal]).
    private val rejectionEvents = Channel<RefreshRefusal>(Channel.CONFLATED)
    val sessionRejections: Flow<RefreshRefusal> = rejectionEvents.receiveAsFlow()

    @Volatile
    private var sessionRejectionCleanup: ((RefreshRefusal) -> Unit)? = null
    /** TWIN: iOS Data/TokenStore.swift onSessionEnding. Synchronous Main hook, before tokens/PHI
     *  or repository cleanup. State/cancellation only; never launch an asynchronous notification. */
    @Volatile var onSessionEnding: (() -> Unit)? = null
    @Volatile var onSessionEndingAborted: ((Long) -> Unit)? = null

    // Enter Main BEFORE taking the session monitor. A worker holding it while waiting for Main
    // would deadlock Main's owner reads. Keep refusal ownership/deferral checks and the hook in
    // the same transaction, so a stale refusal never clears a newer login's receipt.
    private fun <T> withSessionEnding(block: (() -> Unit) -> T): T {
        val hook = onSessionEnding ?: return block({})
        return runBlocking(Dispatchers.Main.immediate) { block(hook) }
    }

    fun notifySessionEnding() = withSessionEnding { ending ->
        ending()
        // Headless session endings have no UI service owner. Stop before the sole shade clear.
        runCatching { com.dossiermd.notify.CgmLiveService.stop(context) }
        runCatching { com.dossiermd.notify.GpsRecorderService.stop(context) }
        reminderPublication.retire()
        Unit
    }
    // The REAL PIN a PIN unlock or arming handed over ([resealPinRefresh], [enablePinLock]), kept
    // for the whole unlocked session so every refresh re-seals under it. Tied to the
    // generation it was handed over in, so a lock, a sign-out, duress, a disarm or the next unlock
    // drops it ([bumpGeneration]), and dropped when it no longer opens the blob ([sealSnapshot]).
    // Guarded by [sessionMutationLock]. A plain class, so no toString() can print the PIN into a log.
    private class HeldPin(val generation: Long, val pin: String)

    private var heldPin: HeldPin? = null
    // The data key K a v2 biometric unlock or arming handed over ([setMemoryTokens],
    // [enableBiometric], [upgradeBiometricBlob]), held beside [record] while unlocked so every
    // lock-mode publish re-seals the blob under it with no prompt ([publishPair]). The same rules as
    // [heldPin]: tied to its generation, zero-filled and dropped by [bumpGeneration] (lock,
    // sign-out, duress, disarm, re-arm, the next unlock) and when it no longer opens the blob.
    // Guarded by [sessionMutationLock]. A plain class, so no toString() can print it.
    private class HeldKey(val generation: Long, val bytes: ByteArray)

    private var heldKey: HeldKey? = null
    // Cached copy of [bioEnabled] so the hot synchronous OkHttp path needn't hit DataStore.
    // Set by [loadFlags] at startup and by enable/disable.
    @Volatile var biometricMode: Boolean = false
        private set
    // Same for the PIN lock. Either lock ⇒ [lockMode] ⇒ tokens live only in [record] (no plaintext
    // on disk) until an unlock repopulates them.
    @Volatile var pinMode: Boolean = false
        private set

    /** True when EITHER on-device lock (biometric or PIN) is armed — the "keep plaintext in
     *  memory only" mode used by the hot token-read path. */
    val lockMode: Boolean get() = biometricMode || pinMode

    // TWIN: iOS Data/TokenStore.swift. One item is the journal AND the credential.
    private val credentialKey = stringPreferencesKey("native_credentials_v1")
    private var record: CredentialRecord? = null
    private var installedItem: String? = null
    private var credentialsLoaded = false
    private var credentialsUnavailable = false
    private var credentialDeviceLocked = false
    // A session that ended while its stored credential could not be removed: that credential's
    // fingerprint, or [ANY_CREDENTIAL] when it could not be read. Every read of the store tries the
    // removal again first ([credentialPrefs]), so it is never opened again, and a session stored
    // since is left alone. A file, so that it outlives the process and does not depend on the store
    // that failed; the field covers a phone that cannot write the file either. TWIN: iOS `condemned`.
    private val condemnedFile = java.io.File(context.noBackupFilesDir, "session_removal_pending")
    private var condemned: String? = null
        get() = field ?: runCatching { condemnedFile.readText().ifEmpty { ANY_CREDENTIAL } }.getOrNull()
        set(value) {
            val stored = runCatching {
                // A note that will not go names no session instead: left as it was, it could end the next one.
                if (value != null || (!condemnedFile.delete() && condemnedFile.exists())) condemnedFile.writeText(value ?: "none")
            }.isSuccess
            field = value.takeUnless { stored }
        }

    /** Tests only: a removal that fails. Above the constructor's own load, which calls it. */
    internal var beforeCredentialRemoval: () -> Unit = {}

    init {
        val left = runBlocking(Dispatchers.IO) { loadFlags(); clearLeftNotices() }
        coldStartReminderIdentity = if (left) null else reminderIdentity()
    }

    /** True when the last process stopped between a sign-in and its notice clean-up. The clean-up runs
     *  now, and a "✓ Taken" from one of those notices is then nobody's: it was the last session's. */
    private suspend fun clearLeftNotices(): Boolean = runCatching {
        if (context.dataStore.data.first()[noticesToClear] == null) return false
        androidx.core.app.NotificationManagerCompat.from(context).cancelAll()
        clearNoticeRecords()
    }.let { true }

    // TWIN: iOS credentialFailureMessage. Only an explicit device-lock error promises unlock.
    fun credentialFailureMessage(): String = lockedSession {
        if (credentialDeviceLocked) "Unlock your device and try again."
        else "Couldn't read your saved sign-in. Try again."
    }

    private fun noteCredentialFailure(error: Exception) {
        credentialDeviceLocked = generateSequence<Throwable>(error) { it.cause }
            .any { it is android.security.keystore.UserNotAuthenticatedException }
    }

    class PendingRefresh(val request: NativeRefreshRequest, val owner: RefreshOwner) {
        override fun toString() = "PendingRefresh([redacted])"
    }

    private fun storageFailure(): Nothing = throw java.io.IOException("Credentials unavailable")

    private suspend fun credentialPrefs(): Preferences {
        try {
            beforeCredentialRead()
            finishRemoval()
            return credentialPreferences?.invoke() ?: context.dataStore.data.first()
        } catch (error: Exception) {
            noteCredentialFailure(error)
            throw error
        }
    }

    private fun removeLegacy(prefs: MutablePreferences) {
        listOf(access, refresh, encRefresh, encRefreshPin, duressSeal, bioEnabled, pinEnabled)
            .forEach { prefs.remove(it) }
    }

    // TWIN: iOS legacyCredentials. Plaintext plus ANY lock evidence is inconsistent.
    private fun legacyCredentials(prefs: Preferences): StoredCredentials? {
        val plaintext = prefs[access] != null || prefs[refresh] != null
        val lockEvidence = listOf(encRefresh, encRefreshPin, duressSeal, bioEnabled, pinEnabled).any { prefs[it] != null }
        if (plaintext && lockEvidence) storageFailure()
        return when {
            prefs[pinEnabled] == "true" -> StoredCredentials("pin", prefs[encRefreshPin] ?: storageFailure(),
                duress_seal = prefs[duressSeal] ?: storageFailure())
            prefs[bioEnabled] == "true" -> StoredCredentials("biometric", prefs[encRefresh] ?: storageFailure())
            listOf(encRefresh, encRefreshPin, duressSeal).any { prefs[it] != null } -> storageFailure()
            prefs[refresh] != null -> StoredCredentials("none", CredentialRecord.decodeUnlocked(
                prefs[refresh]!!, apiBase()).copy(access_token = prefs[access]).encode(true))
            prefs[access] != null -> storageFailure()
            else -> null
        }
    }

    // Caller holds the mutation lock on IO. No memory acknowledgement before this returns.
    private suspend fun writeCredentials(stored: StoredCredentials, durableTransition: () -> Unit = {},
        clearDeadline: Boolean = false, newLogin: Boolean = false, noticesLeft: Boolean = false): String {
        val raw = stored.encode()
        try {
            beforeCredentialWrite()
            // Once the atomic edit starts, acknowledge its identity boundary even if the caller
            // leaves during disk IO. Cancellation before this block still writes nothing.
            withContext(NonCancellable) {
                editPrefs {
                    if (newLogin) wipeLoginPrefs(it)
                    it[credentialKey] = raw; removeLegacy(it)
                    if (clearDeadline) { it.remove(lockDueAt); it.remove(widgetLockDeadline) }
                    if (noticesLeft) it[noticesToClear] = "true"
                }
                durableTransition()
            }
            afterCredentialWrite()
        } catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) { storageFailure() }
        return raw
    }

    suspend fun loadFlags(): CredentialLoadState = loadCredentials()

    suspend fun loadCredentials(): CredentialLoadState = mutateSession { loadCredentialsValue() }

    // TWIN: iOS credentialState. Observe a live unlock without reloading its sealed container
    // (which would retire the unlock). A failed read is never proof that credentials are absent.
    suspend fun credentialState(): CredentialLoadState = lockedSession {
        if (endingReservation != null) return@lockedSession CredentialLoadState.Unavailable
        try {
            val raw = credentialPrefs()[credentialKey]
            if (credentialsUnavailable) {
                val live = record ?: return@lockedSession loadCredentialsValue()
                // A Retry may revalidate this unlock, never import another durable owner.
                if (raw == null || raw != installedItem) storageFailure()
                val stored = StoredCredentials.decode(raw)
                if (stored.mode == "biometric" && !credentialKeyAvailable()) storageFailure()
                credentialsUnavailable = false
                credentialDeviceLocked = false
                return@lockedSession ownerOf(live).let {
                    if (live.access_token == null) CredentialLoadState.RefreshOnly(it) else CredentialLoadState.Present(it)
                }
            }
            if (raw == null) return@lockedSession loadCredentialsValue()
            val live = currentRecord()
            when {
                credentialsUnavailable -> failedLoad()
                live != null -> ownerOf(live).let {
                    if (live.access_token == null) CredentialLoadState.RefreshOnly(it) else CredentialLoadState.Present(it)
                }
                else -> loadCredentialsValue()
            }
        } catch (error: Exception) {
            noteCredentialFailure(error)
            credentialsUnavailable = true
            failedLoad()
        }
    }

    private suspend fun loadCredentialsValue(): CredentialLoadState {
        if (endingReservation != null) return CredentialLoadState.Unavailable
        return try {
            credentialDeviceLocked = false
            val prefs = credentialPrefs()
            var raw = prefs[credentialKey]
            if (raw == null) {
                val old = legacyCredentials(prefs)
                if (old == null) {
                    credentialsLoaded = true; credentialsUnavailable = false
                    record = null; installedItem = null
                    return CredentialLoadState.Absent
                }
                raw = writeCredentials(old)
            }
            val stored = StoredCredentials.decode(raw)
            val decoded = if (stored.mode == "none") CredentialRecord.decode(stored.payload, apiBase()) else null
            if (stored.mode == "pin" && stored.duress_seal == null) storageFailure()
            if (stored.mode == "biometric") {
                beforeCredentialRead()
                if (!credentialKeyAvailable()) storageFailure()
            }
            if (decoded == null && (record != null || heldPin != null || heldKey != null)) bumpGeneration()
            biometricMode = stored.mode == "biometric"; pinMode = stored.mode == "pin"
            credentialsLoaded = true; credentialsUnavailable = false
            installedItem = raw; record = decoded
            if (decoded == null) CredentialLoadState.Locked(stored.mode)
            else ownerOf(decoded).let { if (decoded.access_token == null) CredentialLoadState.RefreshOnly(it) else CredentialLoadState.Present(it) }
        } catch (error: Exception) {
            noteCredentialFailure(error)
            credentialsLoaded = true; credentialsUnavailable = true
            failedLoad()
        }
    }

    private fun retireDurableIdentity() {
        bumpGeneration()
        record = null; installedItem = null
        credentialsUnavailable = true
    }

    private fun ownerOf(value: CredentialRecord) = RefreshOwner(sessionGeneration, value.access_token,
        value.refresh_token, value.session_id, value.refresh_generation)

    private suspend fun currentRecord(): CredentialRecord? {
        if (endingReservation != null) return null
        if (!credentialsLoaded) loadCredentialsValue()
        if (credentialsUnavailable) return null
        val raw = credentialPrefs()[credentialKey]
        if (raw != null) {
            val stored = StoredCredentials.decode(raw)
            if (stored.mode == "none") {
                if (installedItem == raw && record != null) return record
                val next = CredentialRecord.decode(stored.payload, apiBase())
                record = next; installedItem = raw
                return next
            }
        }
        return record
    }

    private fun matchesCredential(owner: RefreshOwner, value: CredentialRecord): Boolean =
        value.refresh_token == owner.refresh && value.session_id == owner.sessionId && value.refresh_generation == owner.refreshGeneration
    private fun owns(owner: RefreshOwner, value: CredentialRecord): Boolean =
        sessionGeneration == owner.generation && matchesCredential(owner, value)

    private class CredentialSnapshot(val generation: Long, val raw: String, val stored: StoredCredentials,
        val value: CredentialRecord, val pin: HeldPin?, val key: HeldKey?, val current: Boolean, val replacementSid: String?)

    private suspend fun snapshot(owner: RefreshOwner, replacement: Boolean): CredentialSnapshot? =
        mutateSession { snapshotValue(owner, replacement) }

    private suspend fun snapshotValue(owner: RefreshOwner, replacement: Boolean): CredentialSnapshot? {
        if (credentialsUnavailable) storageFailure()
        val value = currentRecord() ?: return null
        if (credentialsUnavailable) storageFailure()
        if (!owns(owner, value) || (replacement && credentialChangeGeneration != owner.generation)) return null
        val raw = credentialPrefs()[credentialKey] ?: return null
        return CredentialSnapshot(sessionGeneration, raw, StoredCredentials.decode(raw), value, heldPin, heldKey, raw == installedItem, credentialChangeSessionId)
    }

    // Off-lock PIN work. Reread a possibly ambiguous durable write before staging another ID.
    private fun decodeSnapshot(s: CredentialSnapshot): CredentialRecord {
        if (s.current) return s.value
        val decoded = when (s.stored.mode) {
            "none" -> CredentialRecord.decode(s.stored.payload, apiBase())
            "pin" -> {
                val pin = s.pin?.takeIf { it.generation == s.generation } ?: storageFailure()
                val bytes = PinLock.open(pin.pin, s.stored.payload) ?: storageFailure()
                CredentialRecord.decodeUnlocked(String(bytes), apiBase())
            }
            else -> {
                val key = s.key?.takeIf { it.generation == s.generation } ?: storageFailure()
                val bytes = AppLock.openV2WithKey(key.bytes, s.stored.payload) ?: storageFailure()
                CredentialRecord.decodeUnlocked(String(bytes), apiBase())
            }
        }
        return if (decoded.refresh_token == s.value.refresh_token && decoded.session_id == s.value.session_id &&
            decoded.refresh_generation == s.value.refresh_generation) decoded.copy(access_token = s.value.access_token) else decoded
    }

    private fun attachVaultCustody(encodedRecordJson: String, fallbackCustody: String? = null): String {
        val custody = com.dossiermd.security.VaultCustody.exportForAppLock() ?: fallbackCustody ?: return encodedRecordJson
        return runCatching {
            val obj = com.google.gson.JsonParser.parseString(encodedRecordJson).asJsonObject
            obj.addProperty("vault_custody", custody)
            obj.toString()
        }.getOrDefault(encodedRecordJson)
    }

    private fun extractVaultCustody(plaintext: String?): String? {
        if (plaintext.isNullOrBlank() || !plaintext.trimStart().startsWith('{')) return null
        return runCatching {
            com.google.gson.JsonParser.parseString(plaintext)
                .takeIf { it.isJsonObject }?.asJsonObject
                ?.get("vault_custody")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
                ?.asString?.takeIf { it.isNotBlank() }
        }.getOrNull()
    }

    private fun matchesExpectedPlaintext(live: CredentialRecord, expectedPlaintext: String?): Boolean {
        if (expectedPlaintext == null) return false
        val liveEncoded = live.encode(false)
        if (liveEncoded == expectedPlaintext) return true
        return runCatching {
            CredentialRecord.decodeUnlocked(expectedPlaintext, apiBase()).encode(false) == liveEncoded
        }.getOrDefault(false)
    }

    private suspend fun sealSnapshot(s: CredentialSnapshot, next: CredentialRecord): StoredCredentials {
        val basePayload = next.encode(includeAccess = s.stored.mode == "none")
        val payload = if (s.stored.mode == "none") basePayload else attachVaultCustody(basePayload)
        val sealed = when (s.stored.mode) {
            "none" -> payload
            "pin" -> withContext(Dispatchers.Default) {
                pinResealer(s.pin?.pin ?: storageFailure(), s.stored.payload, payload) ?: storageFailure()
            }
            else -> biometricResealer(s.key?.bytes ?: storageFailure(), s.stored.payload, payload) ?: storageFailure()
        }
        return s.stored.copy(payload = sealed)
    }

    private suspend fun commit(s: CredentialSnapshot, next: CredentialRecord, stored: StoredCredentials,
        replacement: Boolean, publishAccess: Boolean = false, pendingRetry: Boolean = false): Boolean = mutateSession {
        if (sessionGeneration == s.generation && credentialsUnavailable) storageFailure()
        if (endingReservation != null || sessionGeneration != s.generation || heldPin !== s.pin || heldKey !== s.key ||
            (replacement && credentialChangeGeneration != s.generation) || credentialPrefs()[credentialKey] != s.raw) false
        else {
            val raw = if (pendingRetry) s.raw else writeCredentials(stored)
            installedItem = raw; record = next
            if (publishAccess) {
                refreshCooldown = null
                refreshedAccessOwner = ownerOf(next)
            }
            true
        }
    }

    private fun staleOrThrow(owner: RefreshOwner, error: Exception): Boolean {
        if (error is CancellationException) throw error
        if (synchronized(sessionMutationLock) { sessionGeneration != owner.generation }) return true
        storageFailure()
    }

    suspend fun prepareRefresh(owner: RefreshOwner): PendingRefresh? {
        while (true) {
            val s = snapshot(owner, false) ?: return null
            val current = try { withContext(Dispatchers.Default) { decodeSnapshot(s) } }
                catch (e: Exception) { if (staleOrThrow(owner, e)) return null else storageFailure() }
            if (!matchesCredential(owner, current)) {
                mutateSession { if (sessionGeneration == s.generation && credentialPrefs()[credentialKey] == s.raw) {
                    record = current; installedItem = s.raw
                } }
                return null
            }
            if (current.refresh_superseded) storageFailure()
            val next = current.copy(pending_request_id = current.pending_request_id ?: requestIdFactory())
            // TWIN: iOS prepareRefresh. A durable pending operation already has its seal.
            // Reuse it on retry, still decoding and revalidating the owner/item at commit.
            val stored = try { if (current.pending_request_id != null) s.stored else sealSnapshot(s, next) }
                catch (e: Exception) { if (staleOrThrow(owner, e)) return null else storageFailure() }
            if (commit(s, next, stored, false, pendingRetry = current.pending_request_id != null)) {
                // Never while the change itself is on the wire: asking would rule it out.
                val changeId = next.pending_change_id?.takeIf {
                    synchronized(sessionMutationLock) { credentialChangeGeneration != owner.generation }
                }
                return PendingRefresh(NativeRefreshRequest(next.refresh_token, next.pending_request_id!!, changeId), owner)
            }
            if (refreshOwner() != owner) return null
        }
    }

    fun pendingRefreshRequestId(): String? = lockedSession { currentRecord()?.pending_request_id }
    fun hasPendingRefresh(): Boolean = pendingRefreshRequestId() != null

    private val refreshSignInEvents = Channel<Long>(Channel.CONFLATED)
    val refreshSignInRequests: Flow<Long> = refreshSignInEvents.receiveAsFlow()

    fun requiresRefreshSignIn(): Boolean = lockedSession { currentRecord()?.refresh_superseded == true }

    suspend fun markRefreshSuperseded(owner: RefreshOwner): Boolean {
        val s = snapshot(owner, false) ?: return false
        val current = withContext(Dispatchers.Default) { decodeSnapshot(s) }
        if (!matchesCredential(owner, current)) return false
        val next = current.copy(refresh_superseded = true)
        val marked = commit(s, next, sealSnapshot(s, next), false)
        if (marked) refreshSignInEvents.trySend(owner.generation)
        return marked
    }

    private suspend fun publishPair(owner: RefreshOwner, pair: TokenPair, replacement: Boolean, changeId: String? = null): Boolean {
        val received = CredentialRecord.fromPair(pair, apiBase())
        while (true) {
            val s = snapshot(owner, replacement) ?: return false
            val current = try { withContext(Dispatchers.Default) { decodeSnapshot(s) } }
                catch (e: Exception) { if (staleOrThrow(owner, e)) return false else storageFailure() }
            if (!matchesCredential(owner, current)) {
                mutateSession {
                    if (sessionGeneration == s.generation && credentialPrefs()[credentialKey] == s.raw) {
                        record = current; installedItem = s.raw
                    }
                }
                return false
            }
            // A refresh that did not ask about a pending password change leaves it pending.
            val settles = replacement || changeId == current.pending_change_id
            val incoming = if (settles) received else received.copy(pending_change_id = current.pending_change_id)
            val recovered = changeId != null && settles && incoming.session_id != null &&
                incoming.session_id != current.session_id && incoming.refresh_generation == 0L
            if (current.session_id != null && !recovered) {
                val valid = if (replacement) incoming.session_id != null && incoming.session_id != s.replacementSid && incoming.refresh_generation == 0L &&
                        (incoming.session_id != current.session_id ||
                            (current.refresh_generation == 0L && incoming.refresh_token == current.refresh_token))
                    else isSameSessionSuccessor(current, pair)
                if (!valid) storageFailure()
            } else if (replacement && incoming.session_id != null && incoming.refresh_generation != 0L) storageFailure()
            val stored = try { sealSnapshot(s, incoming) }
                catch (e: Exception) { if (staleOrThrow(owner, e)) return false else storageFailure() }
            if (commit(s, incoming, stored, replacement, publishAccess = true)) return true
            if (refreshOwner() != owner) return false
        }
    }

    /**
     * A new sign-in. Refreshes and password changes keep their login: [publishPair].
     *
     * [login] is the login the round began under, read before its first request: an answer that
     * lands after another login began or ended is refused with [LoginEndedException]. Whatever an
     * earlier login left on the phone goes with this write, so nothing carries over; a duress
     * unlock is the one session end that leaves it there. Returns the login this one is.
     * TWIN: iOS TokenStore.save.
     */
    suspend fun save(tokens: TokenPair, login: Int = loginGeneration()): Int = mutateSession {
        if (login != logins.value) throw LoginEndedException()
        val next = CredentialRecord.fromPair(tokens, apiBase())
        // "Any" must not come to mean the session about to be stored.
        if (condemned == ANY_CREDENTIAL)
            condemned = context.dataStore.data.first()[credentialKey]?.let(::refreshFingerprint)
        val mine = loginEnded()
        // Before the credential: a stop in between leaves the old login with less, never the new one
        // with something of the old.
        wipeLoginFiles(newSignIn = true)
        var written = false
        val raw = try {
            writeCredentials(StoredCredentials("none", next.encode(true)), durableTransition = {
                written = true
                condemned = null
                runCatching { com.dossiermd.notify.CgmLiveService.stop(context) }
                runCatching { com.dossiermd.notify.GpsRecorderService.stop(context) }
                reminderPublication.retire()
                retireDurableIdentity()
            }, newLogin = true,
                // A finished retirement cleared them already, and no other clean-up would remove the mark.
                noticesLeft = reminderPublication.currentRetirement?.isFinished != true)
        } catch (error: Exception) {
            // Written but not confirmed: a sign-in that failed must leave no session behind.
            if (written) runCatching { clearValue() }
            throw error
        }
        record = next; installedItem = raw
        credentialsLoaded = true; credentialsUnavailable = false
        biometricMode = false; pinMode = false
        AppLock.deleteKey()
        mine
    }

    suspend fun clear() {
        notifySessionEnding()
        mutateSession {
            bumpGeneration()
            clearValue()
        }
    }

    /** [clear], only while [login] is still the current one. False, and nothing cleared, otherwise. */
    suspend fun clearLogin(login: Int): Boolean {
        if (login != logins.value) return false
        notifySessionEnding()
        return mutateSession {
            if (login != logins.value) return@mutateSession false
            bumpGeneration()
            clearValue()
            true
        }
    }

    /** One login's data that is not in `mm_session`. Shared by sign-out and [save]. */
    private suspend fun wipeLoginFiles(newSignIn: Boolean = false) {
        // The device-local copies of DECRYPTED content go with the session — the twin of web
        // `clearTokens()` → `clearLocalPHI()`. Signing out (or a rejected session) must not leave
        // an in-progress workout, or a recorded GPS track, in plaintext for the next person on a
        // shared phone. It runs FIRST and swallows its own failures, so nothing downstream can
        // skip exactly the half that must not be skipped.
        com.dossiermd.ui.LocalPhi.clearAll(context)
        // Drop the on-device CGM credential key too (its sealed blob goes in [wipeLoginPrefs]).
        CgmCrypto.deleteKey()
        com.dossiermd.security.VaultCustody.clearAll(context, newSignIn)
    }

    private suspend fun clearValue() {
        loginEnded()
        runCatching { com.dossiermd.notify.CgmLiveService.stop(context) }
        runCatching { com.dossiermd.notify.GpsRecorderService.stop(context) }
        reminderPublication.retire()
        wipeLoginFiles()
        record = null; installedItem = null
        credentialsLoaded = true; credentialsUnavailable = true
        heldPin = null
        dropHeldKey()
        biometricMode = false
        pinMode = false
        AppLock.deleteKey()
        try {
            beforeCredentialRemoval()
            editPrefs(::wipeLoginPrefs)
        } catch (error: Exception) {
            condemned = runCatching { context.dataStore.data.first()[credentialKey] }.getOrNull()?.let(::refreshFingerprint) ?: ANY_CREDENTIAL
            throw error
        }
        condemned = null
        credentialsUnavailable = false
    }

    /** The store failed. When what it holds is an ended session still to be removed, nobody is signed in. */
    private suspend fun failedLoad(): CredentialLoadState {
        val ended = condemned ?: return CredentialLoadState.Unavailable
        val stored = runCatching { context.dataStore.data.first()[credentialKey] }.getOrElse { return CredentialLoadState.Unavailable }
        return if (stored == null || ended == ANY_CREDENTIAL || refreshFingerprint(stored) == ended) CredentialLoadState.Absent
        else CredentialLoadState.Unavailable
    }

    private suspend fun finishRemoval() {
        val ended = condemned ?: return
        beforeCredentialRemoval()
        // Decided inside the edit: a sign-in may have been stored, and the note settled, since.
        editPrefs {
            val stored = it[credentialKey]
            if (condemned == ended && (stored == null || ended == ANY_CREDENTIAL || refreshFingerprint(stored) == ended))
                wipeLoginPrefs(it)
        }
        if (condemned == ended) condemned = null
    }

    /** Everything in `mm_session` that belongs to a login, leaving what belongs to the device. */
    private fun wipeLoginPrefs(it: MutablePreferences) {
        // Keep the API-environment choice across logout: it's device config (which server
        // this install talks to), and the live Retrofit client keeps using it — wiping it
        // would silently flip a staging tester back to production on the next cold start.
        val env = it[apiEnvKey]
        val customUrl = it[apiCustomUrlKey]
        // Keep the install's device id too — device identity, not session state (see
        // [deviceIdKey]): wiping it would turn the next sign-in into a spurious
        // "new sign-in" security alert.
        val device = it[deviceIdKey]
        // And keep the Data & background settings: device data policy, not session state —
        // logging out must not silently re-enable syncing over mobile data (or reset the
        // background cadence) for whoever signs in next on this phone.
        val wifiOnly = it[bgWifiOnly]
        val level = it[bgLevel]
        val jobHealth = it[bgJobHealth]
        val legacyDate = it[dateStyle]; val legacyTime = it[timeStyle]
        it.clear()
        if (legacyDate != null) it[dateStyle] = legacyDate
        if (legacyTime != null) it[timeStyle] = legacyTime
        if (env != null) it[apiEnvKey] = env
        if (customUrl != null) it[apiCustomUrlKey] = customUrl
        if (device != null) it[deviceIdKey] = device
        if (wifiOnly != null) it[bgWifiOnly] = wifiOnly
        if (level != null) it[bgLevel] = level
        if (jobHealth != null) it[bgJobHealth] = jobHealth
    }

    suspend fun accessToken(): String? =
        lockedSession { currentRecord()?.access_token }

    suspend fun refreshToken(): String? =
        lockedSession { currentRecord()?.refresh_token }

    // Lock on + memory wiped (locked) → false. Intentional: a background worker can't
    // authenticate while locked; it no-ops until the next biometric unlock repopulates [record].
    suspend fun hasSession(): Boolean = accessToken() != null

    // --- Biometric app-lock state ---

    suspend fun biometricEnabled(): Boolean = credentialMode() in setOf("biometric", "unavailable")

    /** Background deadline, persisted so headless widgets/actions cannot trust stale live tokens.
     *  Twin: iOS DossierMDWidgetsShared/WidgetSnapshot.swift `lockDueAtMs`. */
    suspend fun lockDueAtMs(): Long? = context.dataStore.data.first()[lockDueAt]?.toLongOrNull()

    suspend fun widgetLockDeadline(): com.dossiermd.widget.AppLockDeadline? {
        val prefs = context.dataStore.data.first()
        val json = prefs[widgetLockDeadline]
        if (json == null) {
            // A pre-dual-clock deadline cannot prove that the device has not rebooted.
            return prefs[lockDueAt]?.let {
                val due = it.toLongOrNull() ?: 0
                com.dossiermd.widget.AppLockDeadline(due, due, 0, null)
            }
        }
        return runCatching {
            val o = org.json.JSONObject(json)
            com.dossiermd.widget.AppLockDeadline(o.getLong("background"), o.getLong("wall"), o.getLong("monotonic"),
                o.optString("boot").ifBlank { null }, o.getLong("backgroundMonotonic"))
        }.getOrElse { com.dossiermd.widget.AppLockDeadline(0, 0, 0, null) }
    }

    suspend fun setWidgetLockDeadline(deadline: com.dossiermd.widget.AppLockDeadline?) {
        editPrefs {
            if (deadline == null) {
                it.remove(widgetLockDeadline)
                it.remove(lockDueAt)
            } else {
                it[lockDueAt] = deadline.wallDueAtMs.toString()
                it[widgetLockDeadline] = org.json.JSONObject().put("background", deadline.backgroundedAtMs)
                    .put("wall", deadline.wallDueAtMs).put("monotonic", deadline.monotonicDueAtMs)
                    .put("boot", deadline.bootId.orEmpty()).put("backgroundMonotonic", deadline.backgroundMonotonicMs).toString()
            }
        }
    }

    suspend fun setLockDueAtMs(at: Long?) {
        editPrefs {
            it.remove(widgetLockDeadline)
            if (at == null) it.remove(lockDueAt) else it[lockDueAt] = at.toString()
        }
    }

    /**
     * Whether to block screenshots and blank the recents thumbnail (`FLAG_SECURE`).
     *
     * An explicit stored choice — either value — ALWAYS wins. With no stored choice this DEFAULTS
     * to the app lock: arming a lock says "someone else might pick this phone up", and leaving a
     * readable recents thumbnail of a medical record contradicts it.
     * The predicate is symmetric, so disarming
     * the lock with no stored choice turns blocking back off — which is why the Settings subtext
     * says so rather than leaving the user to discover it.
     *
     * A DEFAULT, not an override. A patient screenshotting a result to send a clinician is a real
     * use, and a switch reading OFF while screenshots were silently blocked would be a lying UI.
     * Putting it here rather than on a screen is also what makes it reach every install that
     * already has a lock armed.
     *
     * Reads the user's CHOICE keys, deliberately NOT [lockArmed]/[pinLockArmed]: those touch the
     * Keystore, this runs inside `runBlocking` on the main thread at every `onResume`, and a
     * device biometric reset must not quietly loosen a privacy setting.
     */
    suspend fun secureScreenEnabled(): Boolean = try {
        val prefs = credentialPrefs()
        prefs[secureScreen]?.let { it == "true" } ?: (prefs[credentialKey]?.let { StoredCredentials.decode(it).mode != "none" }
            ?: (prefs[bioEnabled] == "true" || prefs[pinEnabled] == "true"))
    } catch (_: Exception) { true }

    suspend fun setSecureScreen(on: Boolean) {
        editPrefs { it[secureScreen] = on.toString() }
    }

    /** Whether glanceable surfaces may render full detail — lock-screen widgets and the watch's
     *  latest-reading complication. **Defaults to TRUE**: a product decision that these surfaces
     *  are more useful showing real values than counts, and that the redacted mode is there for
     *  people who want it rather than imposed on everyone. Absent ⇒ on; only an explicit "false"
     *  turns it off. Note the app lock still outranks this entirely (see `widgetMode`). */
    suspend fun lockScreenDetailEnabled(): Boolean =
        context.dataStore.data.first()[lockScreenDetail] != "false"

    suspend fun setLockScreenDetail(on: Boolean) {
        editPrefs { it[lockScreenDetail] = on.toString() }
    }

    private suspend fun credentialMode(): String? = try {
        if (credentialsUnavailable) "unavailable"
        else {
            val prefs = credentialPrefs()
            // Headless widgets read this BEFORE hasSession lazily migrates the legacy slots.
            // Only proven absence of the canonical item permits legacy lock detection.
            prefs[credentialKey]?.let {
                val stored = StoredCredentials.decode(it)
                if (stored.mode == "none") CredentialRecord.decode(stored.payload, apiBase())
                if (stored.mode == "pin" && stored.duress_seal == null) storageFailure()
                stored.mode
            } ?: legacyCredentials(prefs)?.mode
        }
    } catch (error: Exception) {
        noteCredentialFailure(error)
        credentialsUnavailable = true
        "unavailable"
    }

    suspend fun lockArmed(): Boolean = when (credentialMode()) {
        "unavailable" -> true
        "biometric" -> try { credentialKeyAvailable() } catch (_: Exception) { true }
        else -> false
    }
    suspend fun sealedRefresh(): String? = credentialPrefs()[credentialKey]?.let {
        StoredCredentials.decode(it).takeIf { item -> item.mode == "biometric" }?.payload
    }
    suspend fun pinLockEnabled(): Boolean = credentialMode() in setOf("pin", "unavailable")
    suspend fun pinLockArmed(): Boolean = try {
        when (credentialMode()) {
            "unavailable" -> true
            "pin" -> credentialPrefs().let { prefs ->
                prefs[credentialKey]?.let { StoredCredentials.decode(it).duress_seal != null } ?: (prefs[duressSeal] != null)
            }
            else -> false
        }
    } catch (_: Exception) { true }
    suspend fun pinSealedRefresh(): String? = credentialPrefs()[credentialKey]?.let {
        StoredCredentials.decode(it).takeIf { item -> item.mode == "pin" }?.payload
    }
    suspend fun pinDuressBlob(): String? = credentialPrefs()[credentialKey]?.let { StoredCredentials.decode(it).duress_seal }

    fun credentialsToSeal(owner: RefreshOwner): String? {
        return try {
            val s = lockedSession { snapshotValue(owner, false) } ?: return lockedSession {
                currentRecord()?.takeIf { owns(owner, it) }?.encode(false)?.let { attachVaultCustody(it) }
            }
            val current = decodeSnapshot(s) // PBKDF2 outside the mutation lock.
            lockedSession {
                if (sessionGeneration != s.generation || credentialPrefs()[credentialKey] != s.raw) null
                else { record = current; installedItem = s.raw; attachVaultCustody(current.encode(false)) }
            }
        } catch (_: Exception) { null }
    }

    fun rotationReady(owner: RefreshOwner): Boolean = lockedSession {
        try {
            !credentialsUnavailable && record?.refresh_superseded != true &&
                credentialPrefs()[credentialKey] == installedItem && sessionGeneration == owner.generation && (!lockMode ||
                (pinMode && heldPin?.generation == sessionGeneration) ||
                (biometricMode && heldKey?.generation == sessionGeneration))
        } catch (_: Exception) { false }
    }

    // Caller sealed the complete snapshot before arming. A rotation during that work wins.
    suspend fun enableBiometric(sealedBlob: String, dataKey: ByteArray? = null,
        expectedOwner: RefreshOwner? = null, expectedPlaintext: String? = null): Unit = mutateSession {
        val live = currentRecord() ?: storageFailure()
        if (credentialPrefs()[credentialKey] != installedItem) storageFailure()
        if (expectedOwner != null && (!owns(expectedOwner, live) || !matchesExpectedPlaintext(live, expectedPlaintext))) storageFailure()
        val raw = writeCredentials(StoredCredentials("biometric", sealedBlob), ::retireDurableIdentity, clearDeadline = true)
        holdKey(dataKey)
        installedItem = raw; record = live
        biometricMode = true; pinMode = false
        credentialsUnavailable = false
        com.dossiermd.security.VaultCustody.deleteHardwareBackgroundWrap(context)
    }

    suspend fun enablePinLock(realSealed: String, duressSealed: String, realPin: String? = null,
        expectedOwner: RefreshOwner? = null, expectedPlaintext: String? = null): Unit = mutateSession {
        val live = currentRecord() ?: storageFailure()
        if (credentialPrefs()[credentialKey] != installedItem) storageFailure()
        if (expectedOwner != null && (!owns(expectedOwner, live) || !matchesExpectedPlaintext(live, expectedPlaintext))) storageFailure()
        val raw = writeCredentials(StoredCredentials("pin", realSealed, duress_seal = duressSealed), ::retireDurableIdentity, clearDeadline = true)
        heldPin = realPin?.let { HeldPin(sessionGeneration, it) }
        installedItem = raw; record = live
        pinMode = true; biometricMode = false
        credentialsUnavailable = false
        AppLock.deleteKey()
        com.dossiermd.security.VaultCustody.deleteHardwareBackgroundWrap(context)
    }

    private suspend fun disableLock(mode: String): Boolean {
        while (true) {
            val owner = refreshOwner() ?: return false
            val s = snapshot(owner, false) ?: return false
            if (s.stored.mode != mode) return false
            val live = withContext(Dispatchers.Default) { decodeSnapshot(s) }
            val committed = mutateSession {
                if (endingReservation != null || sessionGeneration != s.generation || heldPin !== s.pin || heldKey !== s.key ||
                    credentialPrefs()[credentialKey] != s.raw) false
                else {
                    val raw = writeCredentials(StoredCredentials("none", live.encode(true)), ::retireDurableIdentity)
                    record = live; installedItem = raw
                    pinMode = false; biometricMode = false; credentialsUnavailable = false
                    AppLock.deleteKey()
                    com.dossiermd.security.VaultCustody.persistCurrentHardwareWrap(context)
                    true
                }
            }
            if (committed) return true
            if (refreshOwner() != owner) return false
        }
    }
    suspend fun disableBiometric(): Boolean = disableLock("biometric")
    suspend fun disablePinLock(): Boolean = disableLock("pin")

    // No diagnostic representation of this credential-bearing ceremony proof. TWIN: iOS.
    class UnlockProof internal constructor(internal val generation: Long, internal val raw: String,
        internal val stored: StoredCredentials) {
        val payload: String get() = stored.payload
        val duressSeal: String? get() = stored.duress_seal
        override fun toString() = "UnlockProof([redacted])"
    }

    suspend fun beginUnlock(): UnlockProof = mutateSession {
        try {
            if (!credentialsLoaded) loadCredentialsValue()
            val raw = credentialPrefs()[credentialKey] ?: storageFailure()
            val stored = StoredCredentials.decode(raw)
            if (stored.mode == "none") storageFailure()
            UnlockProof(sessionGeneration, raw, stored)
        } catch (error: Exception) {
            noteCredentialFailure(error)
            throw error
        }
    }

    // TWIN: iOS unlockCredentials. Proof is captured BEFORE the biometric/PIN ceremony starts.
    suspend fun unlockCredentials(plaintext: String, proof: UnlockProof, pin: String? = null, biometricKey: ByteArray? = null) {
        val decoded = CredentialRecord.decodeUnlocked(plaintext, apiBase()).copy(access_token = null)
        val snapshot = mutateSession {
            if (sessionGeneration != proof.generation || credentialPrefs()[credentialKey] != proof.raw) storageFailure()
            Triple(proof.generation, proof.raw, proof.stored)
        }
        var custodyFromPin: String? = null
        if (snapshot.third.mode == "pin") {
            val actual = withContext(Dispatchers.Default) { PinLock.open(pin ?: storageFailure(), snapshot.third.payload) }
                ?: storageFailure()
            val actualStr = String(actual, Charsets.UTF_8)
            actual.fill(0)
            if (CredentialRecord.decodeUnlocked(actualStr, apiBase()).encode(false) != decoded.encode(false)) storageFailure()
            custodyFromPin = extractVaultCustody(actualStr)
        }
        val custodyToRestore = custodyFromPin ?: extractVaultCustody(plaintext)
        mutateSession {
            if (sessionGeneration != snapshot.first || credentialPrefs()[credentialKey] != snapshot.second) storageFailure()
            bumpGeneration(sameLogin = true)
            record = decoded; installedItem = snapshot.second
            pinMode = snapshot.third.mode == "pin"; biometricMode = snapshot.third.mode == "biometric"
            heldPin = pin?.takeIf { pinMode }?.let { HeldPin(sessionGeneration, it) }
            holdKey(biometricKey)
            credentialsLoaded = true; credentialsUnavailable = false
            com.dossiermd.security.VaultCustody.restoreFromAppLock(custodyToRestore, context)
        }
    }

    // Legacy test helper; never strip an opaque session's metadata.
    fun setMemoryTokens(accessToken: String?, refreshToken: String?, lockDataKey: ByteArray? = null) = lockedSession {
        val previous = currentRecord()
        val next = if (previous != null && previous.refresh_token == refreshToken) {
            previous.copy(access_token = accessToken)
        } else if (previous?.session_id != null) storageFailure()
        else refreshToken?.let { CredentialRecord.decodeUnlocked(it, apiBase()).copy(access_token = accessToken) }
        bumpGeneration()
        record = next; holdKey(lockDataKey)
        credentialsLoaded = true; credentialsUnavailable = false
    }

    // Compatibility handover: the production REAL unlock uses unlockCredentials before refresh.
    /**
     * Seal the vault keys now in memory into the lock-protected credential, so an app unlock
     * restores THEM and not the ones it replaced. False when the login moved on; without an app
     * lock there is nothing to do (the device's own wrap was written with the keys).
     */
    internal suspend fun resealVaultCustody(): Boolean {
        val owner = refreshOwner() ?: return false
        return editRecord(owner) { it }
    }

    suspend fun resealPinRefresh(pin: String): Boolean {
        val owner = refreshOwner() ?: return false
        val s = mutateSession {
            val raw = credentialPrefs()[credentialKey] ?: return@mutateSession null
            val stored = StoredCredentials.decode(raw)
            if (stored.mode != "pin") null else Triple(sessionGeneration, raw, stored)
        } ?: return false
        val opened = withContext(Dispatchers.Default) { PinLock.open(pin, s.third.payload) }
        if (opened == null) {
            mutateSession { if (sessionGeneration == s.first) heldPin = null }
            return false
        }
        mutateSession {
            if (sessionGeneration != s.first || credentialPrefs()[credentialKey] != s.second) return@mutateSession
            heldPin = HeldPin(sessionGeneration, pin)
        }
        if (owner.access == null) return false
        val snapshot = snapshot(owner, false) ?: return false
        val next = snapshot.value
        return commit(snapshot, next, sealSnapshot(snapshot, next), false)
    }

    suspend fun upgradeBiometricBlob(expectedV1: String, v2Blob: String, dataKey: ByteArray): Boolean {
        val owner = refreshOwner() ?: return false
        val plain = credentialsToSeal(owner) ?: return false
        val blob = biometricResealer(dataKey, v2Blob, plain) ?: return false
        return mutateSession {
            val raw = credentialPrefs()[credentialKey] ?: return@mutateSession false
            val stored = StoredCredentials.decode(raw)
            if (!owns(owner, record ?: return@mutateSession false) || stored.mode != "biometric" || stored.payload != expectedV1) false
            else {
                installedItem = writeCredentials(stored.copy(payload = blob))
                holdKey(dataKey)
                true
            }
        }
    }

    fun clearMemory(sessionEnding: Boolean = false) {
        if (sessionEnding) notifySessionEnding()
        synchronized(sessionMutationLock) {
            reminderPublication.retire()
            val open = record != null || lockedInPlace
            bumpGeneration(sameLogin = !sessionEnding)
            lockedInPlace = open && !sessionEnding
            if (sessionEnding) loginEnded()
            record = null
            com.dossiermd.security.VaultCustody.lockInMemory()
        }
    }

    suspend fun biometricPromptShown(): Boolean =
        context.dataStore.data.first()[bioPromptShown] == "true"

    suspend fun setBiometricPromptShown() =
        editPrefs { it[bioPromptShown] = "true" }.let { }

    suspend fun lockTimeoutMinutes(): Int =
        context.dataStore.data.first()[lockTimeout]?.toIntOrNull() ?: 1

    suspend fun setLockTimeoutMinutes(minutes: Int) =
        editPrefs { it[lockTimeout] = minutes.toString() }.let { }

    // --- API environment selection (see data/Environments.kt) ---

    suspend fun apiEnvId(): String? = context.dataStore.data.first()[apiEnvKey]
    suspend fun apiCustomUrl(): String? = context.dataStore.data.first()[apiCustomUrlKey]

    /** Persist the chosen server: its [ApiEnv.id], and the own server's address for CUSTOM
     *  (dropped for any other choice). */
    suspend fun setApiServer(id: String, customUrl: String?) = editPrefs {
        it[apiEnvKey] = id
        if (customUrl != null) it[apiCustomUrlKey] = customUrl else it.remove(apiCustomUrlKey)
    }.let { }

    suspend fun healthSourceId(): String? = context.dataStore.data.first()[sourceId]
    suspend fun setHealthSourceId(id: String) = editPrefs { it[sourceId] = id }.let { }

    /** Forget the cached Health Connect source id (e.g. after the server reports it 404 —
     *  deleted from the Import data page's "Remove" button) so [ensureSource] recreates one on
     *  the next sync instead of reusing a dead id forever. */
    suspend fun clearHealthSourceId() = editPrefs { it.remove(sourceId) }.let { }
    suspend fun lastSync(): String? = context.dataStore.data.first()[lastSync]
    /** [pending]: the older days still to send. */
    suspend fun setLastSync(iso: String, pending: Set<String> = emptySet()) = editPrefs {
        it[lastSync] = iso
        it[healthPending] = pending
    }.let { }
    suspend fun healthPending(): Set<String> = context.dataStore.data.first()[healthPending].orEmpty()

    suspend fun clearLastSync() = editPrefs {
        listOf(lastSync, healthChangesToken, healthChangesAt, healthHistoryTo).forEach { key -> it.remove(key) }
        listOf(healthChangesTypes, healthPending, healthTypesGone, healthSources).forEach { key -> it.remove(key) }
    }.let { }

    suspend fun healthChangesToken(): String? = context.dataStore.data.first()[healthChangesToken]
    suspend fun healthChangesTypes(): Set<String> = context.dataStore.data.first()[healthChangesTypes].orEmpty()
    suspend fun healthChangesAt(): java.time.Instant? =
        context.dataStore.data.first()[healthChangesAt]?.let { runCatching { java.time.Instant.parse(it) }.getOrNull() }

    /** In one edit: once the feed has moved on, only [pending] still names what it reported. */
    suspend fun setHealthChanges(
        token: String, types: Set<String>, at: java.time.Instant, pending: Set<String>, gone: Map<String, java.time.Instant>,
    ) = editPrefs {
        it[healthTypesGone] = gone.map { (type, last) -> "$type|$last" }.toSet()
        it[healthChangesToken] = token
        it[healthChangesTypes] = types
        it[healthChangesAt] = at.toString()
        it[healthPending] = pending
    }.let { }

    suspend fun healthTypesGone(): Map<String, java.time.Instant> =
        context.dataStore.data.first()[healthTypesGone].orEmpty().associate {
            it.substringBefore('|') to java.time.Instant.parse(it.substringAfter('|'))
        }

    suspend fun healthHistoryTo(): java.time.LocalDate? =
        context.dataStore.data.first()[healthHistoryTo]?.let(java.time.LocalDate::parse)
    suspend fun setHealthHistoryTo(day: java.time.LocalDate) = editPrefs { it[healthHistoryTo] = day.toString() }.let { }

    suspend fun healthSources(): Set<String> = context.dataStore.data.first()[healthSources].orEmpty()
    suspend fun setHealthSources(packages: Set<String>) = editPrefs { it[healthSources] = packages }.let { }

    /** Whether Health Connect access was confirmed granted on a prior check — armed while we
     *  hold access, so a later loss (revoked in system settings, or reset by an OS/app update)
     *  can be detected and surfaced once as a notification. */
    suspend fun healthGranted(): Boolean = context.dataStore.data.first()[healthGranted] == "1"
    suspend fun setHealthGranted(on: Boolean) =
        editPrefs { it[healthGranted] = if (on) "1" else "0" }.let { }

    // --- On-device CGM (LibreView) connection state ---

    suspend fun cgmConnected(): Boolean = context.dataStore.data.first()[cgmConnected] == "1"
    suspend fun cgmSealedCreds(): String? = context.dataStore.data.first()[cgmCreds]
    suspend fun cgmRegion(): String? = context.dataStore.data.first()[cgmRegion]
    suspend fun cgmMemberId(): String? = context.dataStore.data.first()[cgmMember]
    suspend fun cgmPatientId(): String? = context.dataStore.data.first()[cgmPatient]
    suspend fun setCgmPatientId(id: String) = editPrefs { it[cgmPatient] = id }.let { }
    suspend fun cgmSourceId(): String? = context.dataStore.data.first()[cgmSourceId]
    suspend fun setCgmSourceId(id: String) = editPrefs { it[cgmSourceId] = id }.let { }

    /** Forget the cached CGM source id (e.g. after the server reports it 404 — deleted from the
     *  Import data page's "Remove" button) so [ensureCgmSource] recreates one on the next sync
     *  instead of reusing a dead id forever. */
    suspend fun clearCgmSourceId() = editPrefs { it.remove(cgmSourceId) }.let { }
    suspend fun cgmWatermark(): Long? = context.dataStore.data.first()[cgmWatermark]?.toLongOrNull()
    suspend fun setCgmWatermark(millis: Long) =
        editPrefs { it[cgmWatermark] = millis.toString() }.let { }
    suspend fun cgmLastSync(): String? = context.dataStore.data.first()[cgmLastSync]
    suspend fun setCgmLastSync(iso: String) = editPrefs { it[cgmLastSync] = iso }.let { }
    suspend fun cgmLastError(): String? = context.dataStore.data.first()[cgmLastError]
    suspend fun setCgmLastError(msg: String?) = editPrefs {
        if (msg == null) it.remove(cgmLastError) else it[cgmLastError] = msg
    }.let { }
    suspend fun cgmReadingCount(): Int = context.dataStore.data.first()[cgmReadingCount]?.toIntOrNull() ?: 0
    suspend fun addCgmReadingCount(n: Int) = editPrefs {
        it[cgmReadingCount] = ((it[cgmReadingCount]?.toIntOrNull() ?: 0) + n).toString()
    }.let { }
    suspend fun setCgmRegion(region: String?) = editPrefs {
        if (region.isNullOrBlank()) it.remove(cgmRegion) else it[cgmRegion] = region
    }.let { }

    // --- Pushed-glucose broadcast (opt-in; see data/GlucoseBroadcast.kt) ---

    /** Whether we accept `glucodata.Minute` broadcasts. Absent ⇒ **false**: only an explicit "1"
     *  enables an unauthenticated inbound write path into the chart. */
    suspend fun cgmBroadcastEnabled(): Boolean =
        context.dataStore.data.first()[cgmBroadcastEnabled] == "1"

    suspend fun setCgmBroadcastEnabled(on: Boolean) = editPrefs {
        if (on) it[cgmBroadcastEnabled] = "1" else it.remove(cgmBroadcastEnabled)
    }.let { }

    /** (familyId, memberId) a pushed reading is filed against, or nulls when unset. */
    suspend fun cgmBroadcastTarget(): Pair<String?, String?> =
        context.dataStore.data.first().let { it[cgmBroadcastFamily] to it[cgmBroadcastMember] }

    suspend fun setCgmBroadcastTarget(familyId: String, memberId: String) = editPrefs {
        // What waits was read from someone else's sensor.
        if (it[cgmBroadcastFamily] != familyId || it[cgmBroadcastMember] != memberId) it.clearBroadcastReadings()
        it[cgmBroadcastFamily] = familyId
        it[cgmBroadcastMember] = memberId
    }.let { }

    /** Forget the target (on opt-out, and on duress). Kept separate from the enable flag so
     *  turning the feature off can't leave a member id behind pointing at a family the user may
     *  later leave — and it drops the pending BUFFER too, which is up to 60 plaintext
     *  {time, mg/dL} pairs sitting in this same unencrypted DataStore. */
    suspend fun clearCgmBroadcastTarget() = editPrefs {
        it.remove(cgmBroadcastFamily)
        it.remove(cgmBroadcastMember)
        it.clearBroadcastReadings()
    }.let { }

    private fun MutablePreferences.clearBroadcastReadings() {
        remove(cgmBroadcastBuffer)
        remove(cgmBroadcastSince)
        remove(cgmGlanceAt)
        remove(cgmBroadcastDropped)
        remove(cgmBroadcastDroppedAt)
        remove(cgmBroadcastDropping)
        remove(cgmBroadcastSent)
    }

    private fun Preferences.sentMinutes(): List<Long> =
        this[cgmBroadcastSent].orEmpty().split(',').mapNotNull { it.toLongOrNull() }

    private fun MutablePreferences.addDropped(count: Int) {
        if (count <= 0) return
        this[cgmBroadcastDropped] = count + if (this[cgmBroadcastDropping] == true) this[cgmBroadcastDropped] ?: 0 else 0
        this[cgmBroadcastDroppedAt] = System.currentTimeMillis()
        this[cgmBroadcastDropping] = true
    }

    /** What waits to be sent and whom it is for, read at once: the person can be changed meanwhile. */
    internal suspend fun cgmBroadcastOutbox(hasSession: Boolean): Pair<BroadcastTarget, List<GlucoseReading>>? =
        context.dataStore.data.first().let {
            val target = broadcastTarget(it[cgmBroadcastEnabled] == "1", hasSession, it[cgmBroadcastFamily], it[cgmBroadcastMember])
            target?.to(decodeBufferedReadings(it[cgmBroadcastBuffer]))
        }

    /** Pushed readings lost in the latest outage, or null when none were. */
    suspend fun cgmBroadcastDropped(): DroppedReadings? = context.dataStore.data.first().let {
        DroppedReadings(it[cgmBroadcastDropped] ?: return null, it[cgmBroadcastDroppedAt] ?: return null)
    }

    /**
     * Append one received reading to the pending flush buffer and report whether it is now due.
     *
     * Read-modify-write in ONE `dataStore.edit` transform on purpose. Two `onReceive` calls can
     * overlap — someone running BOTH GlucoDataHandler and Juggluco is a real setup — and a
     * read-then-write across suspension points would silently lose a reading. DataStore serialises
     * edits per file, so this is the lock.
     */
    internal suspend fun appendCgmBroadcastReading(
        reading: GlucoseReading,
        receivedAtMillis: Long,
    ): BufferState {
        lateinit var state: BufferState
        editPrefs { prefs ->
            state = bufferReading(
                existing = decodeBufferedReadings(prefs[cgmBroadcastBuffer]),
                existingSince = prefs[cgmBroadcastSince]?.toLongOrNull(),
                reading = reading,
                receivedAtMillis = receivedAtMillis,
                sentMinutes = prefs.sentMinutes().toSet(),
            )
            if (state.pending.isEmpty()) return@editPrefs
            prefs[cgmBroadcastBuffer] = encodeBufferedReadings(state.pending)
            prefs[cgmBroadcastSince] = state.since.toString()
            prefs.addDropped(state.dropped)
        }
        return state
    }

    /**
     * Flush succeeded — drop the readings it [sent] for [target], and only those (see
     * `remainingAfterFlush`). Does nothing when the person was changed meanwhile.
     *
     * One transform for the same reason as [appendCgmBroadcastReading]: a reading an overlapping
     * receiver appended during the POST must survive the clear. The debounce marker goes only when
     * the buffer is empty; otherwise it restarts at now. The ones not in [storedMinutes] are lost.
     */
    internal suspend fun clearCgmBroadcastReadings(
        target: BroadcastTarget, sent: List<GlucoseReading>, storedMinutes: Set<Long>,
    ) = editPrefs { prefs ->
        if (prefs[cgmBroadcastFamily] != target.familyId || prefs[cgmBroadcastMember] != target.memberId) return@editPrefs
        val before = decodeBufferedReadings(prefs[cgmBroadcastBuffer])
        val remaining = remainingAfterFlush(before, sent)
        // One that rolled out of the full buffer while it was on its way was counted as lost.
        val rolledOut = sent.size - (before.size - remaining.size)
        prefs[cgmBroadcastDropped]?.let {
            if (it > rolledOut) prefs[cgmBroadcastDropped] = it - rolledOut
            else { prefs.remove(cgmBroadcastDropped); prefs.remove(cgmBroadcastDroppedAt) }
        }
        prefs.addDropped((sent.map { it.minute } - storedMinutes).distinct().size)
        prefs[cgmBroadcastSent] = (prefs.sentMinutes() + storedMinutes).takeLast(BUFFER_MAX).joinToString(",")
        if (remaining.isEmpty()) {
            prefs.remove(cgmBroadcastDropping)
            prefs.remove(cgmBroadcastBuffer)
            prefs.remove(cgmBroadcastSince)
        } else {
            prefs[cgmBroadcastBuffer] = encodeBufferedReadings(remaining)
            prefs[cgmBroadcastSince] = System.currentTimeMillis().toString()
        }
    }.let { }

    /**
     * Flush failed — keep the readings but RESTART the debounce clock.
     *
     * Leaving the old marker in place would make every subsequent broadcast instantly "due", so
     * during an outage the path would degrade to one POST attempt per reading — exactly what the
     * buffer exists to prevent.
     */
    suspend fun restartCgmBroadcastDebounce(nowMillis: Long) =
        editPrefs { it[cgmBroadcastSince] = nowMillis.toString() }.let { }

    /** Timestamp of the newest reading already reflected in the cached glance snapshot. */
    suspend fun cgmGlanceAt(): Long? = context.dataStore.data.first()[cgmGlanceAt]?.toLongOrNull()

    suspend fun setCgmGlanceAt(millis: Long) =
        editPrefs { it[cgmGlanceAt] = millis.toString() }.let { }

    // --- Opt-in foreground live pull (notify/CgmLiveService) ---

    /** Last time the live service completed a loop — see `liveSyncActive`. */
    suspend fun cgmLiveHeartbeat(): Long? =
        context.dataStore.data.first()[cgmLiveHeartbeat]?.toLongOrNull()

    suspend fun setCgmLiveHeartbeat(millis: Long) =
        editPrefs { it[cgmLiveHeartbeat] = millis.toString() }.let { }

    suspend fun cgmLiveEnabled(): Boolean = context.dataStore.data.first()[cgmLiveEnabled] == "1"

    suspend fun setCgmLiveEnabled(on: Boolean) = editPrefs {
        if (on) it[cgmLiveEnabled] = "1" else it.remove(cgmLiveEnabled)
    }.let { }

    suspend fun cgmLiveIntervalMin(): Int =
        context.dataStore.data.first()[cgmLiveInterval]?.toIntOrNull() ?: 5

    suspend fun setCgmLiveIntervalMin(minutes: Int) =
        editPrefs { it[cgmLiveInterval] = minutes.toString() }.let { }
    suspend fun screenTimeEnabled(): Boolean = context.dataStore.data.first()[screenTimeEnabled] == "1"
    suspend fun setScreenTimeEnabled(on: Boolean) = editPrefs {
        if (on) it[screenTimeEnabled] = "1" else it.remove(screenTimeEnabled)
    }.let { }
    suspend fun screenTimeMemberId(): String? = context.dataStore.data.first()[screenTimeMember]
    suspend fun setScreenTimeMemberId(id: String) =
        editPrefs { it[screenTimeMember] = id }.let { }
    suspend fun screenTimeLastSync(): String? = context.dataStore.data.first()[screenTimeLastSync]
    suspend fun setScreenTimeLastSync(iso: String) =
        editPrefs { it[screenTimeLastSync] = iso }.let { }
    suspend fun screenTimeLastError(): String? = context.dataStore.data.first()[screenTimeLastError]
    suspend fun setScreenTimeLastError(msg: String?) = editPrefs {
        if (msg == null) it.remove(screenTimeLastError) else it[screenTimeLastError] = msg
    }.let { }

    /** Persist a fresh connection: the sealed credentials + which person + resolved region.
     *  Resets the dedup watermark, status and counter so re-connecting starts clean. */
    suspend fun saveCgmConnection(sealed: String, region: String?, memberId: String, patientId: String) =
        editPrefs {
            it[cgmCreds] = sealed
            it[cgmConnected] = "1"
            it[cgmMember] = memberId
            it[cgmPatient] = patientId
            it[cgmReadingCount] = "0"
            it.remove(cgmWatermark)
            it.remove(cgmLastError)
            it.remove(cgmSourceId)
            if (region.isNullOrBlank()) it.remove(cgmRegion) else it[cgmRegion] = region
        }.let { }

    /** Forget the CGM connection (disconnect) — wipes the sealed blob, state, and Keystore key. */
    suspend fun clearCgm() {
        CgmCrypto.deleteKey()
        editPrefs {
            listOf(
                cgmCreds, cgmConnected, cgmRegion, cgmMember, cgmPatient, cgmSourceId,
                cgmWatermark, cgmLastSync, cgmLastError, cgmReadingCount,
                // The broadcast/live keys go too: a stale family+member would otherwise keep a
                // pushed reading flowing into a family the user has disconnected from or left.
                cgmBroadcastEnabled, cgmBroadcastFamily, cgmBroadcastMember,
                cgmLiveEnabled, cgmLiveInterval, cgmLiveHeartbeat,
            ).forEach { k -> it.remove(k) }
            it.clearBroadcastReadings()
        }
    }

    // --- Data & background settings (see data/BackgroundPolicy.kt) ---

    /** "Sync only on Wi-Fi". Absent ⇒ **false**: syncing over mobile data is the behaviour every
     *  install has today, so only an explicit "true" narrows it. */
    suspend fun bgWifiOnly(): Boolean = context.dataStore.data.first()[bgWifiOnly] == "true"

    suspend fun setBgWifiOnly(on: Boolean) =
        editPrefs { it[bgWifiOnly] = on.toString() }.let { }

    /** Raw "Background activity" level; [parseBackgroundLevel] maps absent/unknown to BALANCED. */
    suspend fun bgLevelRaw(): String? = context.dataStore.data.first()[bgLevel]

    suspend fun setBgLevel(v: String) = editPrefs { it[bgLevel] = v }.let { }

    /** Whether the periodic Health Connect sync may run. Absent ⇒ **true** (it runs today); only
     *  an explicit "false" stops it, so a missing pref can never silently strand someone's vitals. */
    suspend fun bgJobHealthEnabled(): Boolean =
        context.dataStore.data.first()[bgJobHealth] != "false"

    suspend fun setBgJobHealth(on: Boolean) =
        editPrefs { it[bgJobHealth] = on.toString() }.let { }

    /** All three settings from ONE DataStore read, for the synchronous scheduling path
     *  (notify/Reminders.kt) — same *Blocking precedent as [deviceIdBlocking]. */
    fun backgroundSettingsBlocking(): BackgroundSettings = runBlocking {
        val prefs = context.dataStore.data.first()
        BackgroundSettings(
            wifiOnly = prefs[bgWifiOnly] == "true",
            level = parseBackgroundLevel(prefs[bgLevel]),
            jobHealth = prefs[bgJobHealth] != "false",
        )
    }

    suspend fun themeMode(): String? = context.dataStore.data.first()[theme]
    suspend fun setThemeMode(mode: String) = editPrefs { it[theme] = mode }.let { }
    suspend fun accent(): String? = context.dataStore.data.first()[accent]
    suspend fun setAccent(value: String) = editPrefs { it[accent] = value }.let { }
    suspend fun highContrast(): Boolean = context.dataStore.data.first()[highContrast] == "1"
    suspend fun setHighContrast(on: Boolean) =
        editPrefs { it[highContrast] = if (on) "1" else "0" }.let { }
    suspend fun widgetSnapshot(): String? = context.dataStore.data.first()[widgetSnapshot]
    suspend fun setWidgetSnapshot(json: String) =
        editPrefs { it[widgetSnapshot] = json }.let { }

    /** Atomically rewrite the cached widget snapshot; a null result (or no snapshot) leaves it.
     *  Returns whether it changed. */
    suspend fun updateWidgetSnapshot(transform: (String) -> String?): Boolean {
        var changed = false
        editPrefs { prefs ->
            val current = prefs[widgetSnapshot] ?: return@editPrefs
            val next = transform(current) ?: return@editPrefs
            if (next != current) { prefs[widgetSnapshot] = next; changed = true }
        }
        return changed
    }

    /** Drop the cached widget snapshot so the home-screen widgets can't show stale real data —
     *  used when a duress PIN opens the decoy. */
    suspend fun clearWidgetSnapshot() =
        editPrefs { it.remove(widgetSnapshot) }.let { }

    // Legacy styles are read only for the explicit authenticated Settings import.
    suspend fun readLegacyFormatPreferences(): com.dossiermd.ui.LegacyFormatPreferences? {
        val prefs = context.dataStore.data.first()
        return com.dossiermd.ui.legacyFormatPreferences(prefs[dateStyle], prefs[timeStyle])
    }
    suspend fun discardLegacyFormatPreferences() = editPrefs {
        it.remove(dateStyle); it.remove(timeStyle)
    }.let { }
    fun displayGeneration(): Long = synchronized(sessionMutationLock) { sessionGeneration }
    fun currentFormatRevision(): Long = synchronized(sessionMutationLock) { formatRevision }
    fun reserveFormatRevision(generation: Long): Long = synchronized(sessionMutationLock) {
        if (sessionGeneration != generation) -1 else ++formatRevision
    }
    fun withDisplayGeneration(generation: Long, revision: Long? = null, publish: () -> Unit): Boolean = synchronized(sessionMutationLock) {
        if (sessionGeneration != generation || (revision != null && revision != formatRevision)) false else { publish(); true }
    }
    suspend fun cacheAccountDisplay(snapshot: AccountDisplaySnapshot, generation: Long, revision: Long): Boolean = withContext(Dispatchers.IO) {
        val caller = currentCoroutineContext()
        // Unlike token mutation, this best-effort cache must stop with its session read. An
        // independent runBlocking kept the monitor held behind a queued edit after cancellation.
        lockedSession(caller[kotlinx.coroutines.Job]) {
            caller.ensureActive()
            if (sessionGeneration != generation || formatRevision != revision) false else {
                editPrefs { it[accountDisplay] = AppGson.toJson(snapshot); it.remove(accountTimeZone) }
                true
            }
        }
    }
    suspend fun clearAccountDisplay(generation: Long) = mutateSession {
        if (sessionGeneration == generation) editPrefs { it.remove(accountDisplay); it.remove(accountTimeZone) }
        Unit
    }
    suspend fun accountDisplaySnapshot(userId: String): AccountDisplaySnapshot? =
        context.dataStore.data.first()[accountDisplay]?.let { value ->
            runCatching { AppGson.fromJson(value, AccountDisplaySnapshot::class.java) }.getOrNull()
        }?.takeIf { it.userId == userId }

    /** Ids of notifications already surfaced as device notifications (dedupe). */
    suspend fun shownNotificationIds(): Set<String> =
        context.dataStore.data.first()[shownNotes]?.split(",")?.filter { it.isNotBlank() }?.toSet() ?: emptySet()

    suspend fun addShownNotificationIds(ids: Collection<String>) = editPrefs { prefs ->
        val current = prefs[shownNotes]?.split(",")?.filter { it.isNotBlank() } ?: emptyList()
        // keep the most recent 500 so the set can't grow unbounded
        prefs[shownNotes] = (current + ids).distinct().takeLast(500).joinToString(",")
    }.let { }

    suspend fun removeShownNotificationIds(ids: Collection<String>) = editPrefs { prefs ->
        prefs[shownNotes] = prefs[shownNotes].orEmpty().split(",").filter { it.isNotBlank() && it !in ids }.joinToString(",")
    }.let { }

    internal suspend fun clearShownNotificationIds() = editPrefs { it.remove(shownNotes) }.let { }

    /** Everything recorded about the notices of a session that has left the screen. */
    internal suspend fun clearNoticeRecords() =
        editPrefs { it.remove(shownNotes); it.remove(doseSlots); it.remove(noticesToClear) }.let { }

    /** The coming dose times the alarms are armed from (notify/DoseAlarms.kt): times and item ids,
     *  never a name. Dropped with the reminder owner and by every new sign-in. */
    internal suspend fun doseSlots(): String? = context.dataStore.data.first()[doseSlots]
    internal suspend fun setDoseSlots(raw: String) = editPrefs { it[doseSlots] = raw }.let { }
    internal suspend fun clearDoseSlots() = editPrefs { it.remove(doseSlots) }.let { }

    /** Has [userId] dismissed (or finished) the getting-started wizard? */
    suspend fun gettingStartedDismissed(userId: String): Boolean =
        context.dataStore.data.first()[gettingStartedDone]
            ?.split(",")?.contains(userId) ?: false

    suspend fun dismissGettingStarted(userId: String) = editPrefs { prefs ->
        val current = prefs[gettingStartedDone]?.split(",")?.filter { it.isNotBlank() } ?: emptyList()
        prefs[gettingStartedDone] = (current + userId).distinct().joinToString(",")
    }.let { }

    /** Today's pin/hide choices. Session-scoped: `clearValue` wipes it with everything else. */
    suspend fun todayPrefsRaw(userId: String): String? =
        context.dataStore.data.first()[stringPreferencesKey("today_prefs:$userId")]

    suspend fun setTodayPrefsRaw(userId: String, raw: String) =
        editPrefs { it[stringPreferencesKey("today_prefs:$userId")] = raw }.let { }

    /** The last 30 days of Quick log / add-sheet picks. Names kinds of health data: session-scoped. */
    suspend fun quickLogUsageRaw(userId: String): String? =
        context.dataStore.data.first()[stringPreferencesKey("quick_log_usage:$userId")]

    suspend fun setQuickLogUsageRaw(userId: String, raw: String) =
        editPrefs { it[stringPreferencesKey("quick_log_usage:$userId")] = raw }.let { }

    // Cached device id for the hot synchronous OkHttp header path (same idea as
    // [biometricMode] — after the first read, no runBlocking DataStore hit per request).
    @Volatile private var deviceIdCache: String? = null

    /** The per-install device id (see [deviceIdKey]), minted on first use. Blocking because
     *  it's read by the OkHttp interceptor; cached after the first call. */
    fun deviceIdBlocking(): String {
        deviceIdCache?.let { return it }
        return runBlocking {
            val existing = context.dataStore.data.first()[deviceIdKey]
                ?.takeIf { DEVICE_ID_PATTERN.matches(it) }
            val id = existing ?: java.util.UUID.randomUUID().toString().also { fresh ->
                editPrefs { it[deviceIdKey] = fresh }
            }
            deviceIdCache = id
            id
        }
    }

    // Lock on → read straight from memory (no DataStore, no plaintext on disk).
    fun accessBlocking(): String? = runBlocking { accessToken() }
    fun refreshBlocking(): String? = runBlocking { refreshToken() }
    fun saveBlocking(tokens: TokenPair) = runBlocking { save(tokens) }
    fun setSessionRejectionCleanup(cleanup: ((RefreshRefusal) -> Unit)?) {
        sessionRejectionCleanup = cleanup
    }

    fun clearBlocking() {
        endRejectedSession(null, RefreshRefusal.UNKNOWN)
    }
}

sealed interface CredentialLoadState {
    data class Present(val owner: TokenStore.RefreshOwner) : CredentialLoadState
    data class RefreshOnly(val owner: TokenStore.RefreshOwner) : CredentialLoadState
    data class Locked(val mode: String) : CredentialLoadState
    data object Absent : CredentialLoadState
    data object Unavailable : CredentialLoadState
}
