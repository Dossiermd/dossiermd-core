package com.dossiermd.ui

import android.app.Application
import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.biometric.BiometricPrompt
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.dossiermd.DossierMDApp
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.ServerAddress
import com.dossiermd.data.ServerAddressCopy
import com.dossiermd.data.normalizeServerAddress
import com.dossiermd.data.probeServer
import com.dossiermd.data.serverHost
import com.dossiermd.data.AppLock
import com.dossiermd.data.PendingUploads
import com.dossiermd.data.PinLock
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.DossierMDRepository.RefreshOutcome
import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.LoginEndedException
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.allowBackgroundRun
import com.dossiermd.data.isMetered
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.ConnectivityMonitor
import com.dossiermd.data.offline.hasValidatedNetwork
import com.dossiermd.data.offline.RecoveryNetworkMonitor
import com.dossiermd.data.offline.VaultRefreshGuard
import com.dossiermd.notify.CgmLiveService
import com.dossiermd.notify.GpsRecorderService
import com.dossiermd.notify.ReminderScope
import com.dossiermd.notify.ReminderRetirement
import com.dossiermd.notify.resumeReminderPolling
import com.dossiermd.notify.Reminders
import com.dossiermd.ui.design.plural
import com.dossiermd.ui.design.UndoQueue
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody

// TWIN: web/src/components/TwoFactorCodeStep.tsx ↔ iOS App/MainViewModel.swift TwofaSignInFailure / twofaSignInFailure.
internal data class TwofaSignInFailure(val message: String, val restart: Boolean = false)

/** A sign-up finish the server or this device refused, and the sign-up it was for. */
class SignupFinishFailure(val step: com.dossiermd.data.PendingSignup, val error: Exception)

/**
 * A second step that could not end in an unlocked vault: the server's keys were refused, or this
 * account's keys could not be unlocked (security review: both used to pass silently). The session
 * is not kept, so the step starts again from the password and says why.
 * TWIN: iOS App/MainViewModel.swift.
 */
internal fun signInKeyFailure(error: Throwable): TwofaSignInFailure? = when (error) {
    is com.dossiermd.security.VaultCustody.ServerKeyPinMismatchException,
    is com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException,
    is com.dossiermd.data.VaultUnlockFailedException,
    is com.dossiermd.data.ServerPinConfirmationRequiredException ->
        TwofaSignInFailure(error.message ?: com.dossiermd.data.VAULT_UNLOCK_FAILED, restart = true)
    else -> null
}

internal fun twofaSignInFailure(error: Throwable): TwofaSignInFailure {
    signInKeyFailure(error)?.let { return it }
    authRetryMessage(error)?.let { return TwofaSignInFailure(it) }
    val http = error as? retrofit2.HttpException
    val detail = http?.let(::authDetail)
    if (http?.code() == 429) {
        return TwofaSignInFailure(detail ?: "Too many attempts. Please wait a moment and try again.")
    }
    if (http?.code() == 401 && !OfflinePolicy.isUnreachable(error) &&
        (detail == "invalid challenge" || detail?.endsWith("sign in again") == true)) {
        return TwofaSignInFailure("This sign-in attempt is no longer valid. Sign in again.", restart = true)
    }
    return TwofaSignInFailure("Invalid code. Try again.")
}

/** The passkey step's failures. Its routes refuse a dead challenge with a 400, unlike
 *  `/2fa/verify`'s 401. TWIN: web PasskeyFactorStep.tsx ↔ iOS App/MainViewModel.swift. */
internal fun passkeyFactorFailure(error: Throwable): TwofaSignInFailure {
    signInKeyFailure(error)?.let { return it }
    if (error is com.dossiermd.data.StepUpPasskeysUnavailable) return TwofaSignInFailure(PASSKEY_FACTOR_UNAVAILABLE)
    authRetryMessage(error)?.let { return TwofaSignInFailure(it) }
    val http = error as? retrofit2.HttpException
    val detail = http?.let(::authDetail)
    if ((http?.code() == 400 || http?.code() == 401) && !OfflinePolicy.isUnreachable(error) &&
        (detail == "invalid challenge" || detail?.endsWith("sign in again") == true)) {
        return TwofaSignInFailure("This sign-in attempt is no longer valid. Sign in again.", restart = true)
    }
    return TwofaSignInFailure(detail ?: "Could not verify that passkey. Try again.")
}

sealed interface AuthState {
    data object Loading : AuthState
    data object LoggedOut : AuthState
    data class LoggedIn(val session: Session) : AuthState
}

/** TWIN: iOS MainViewModel.cannotCheckAvailability; an answered policy refusal keeps the session. */
private const val CANNOT_CHECK_AVAILABILITY = "Couldn't check which pages are available. Try again."

/** Shown when DossierMD can't be reached and there's no offline snapshot to open instead.
 *  Deliberately a retry, not a sign-out: offline, a signed-out user can't sign back in. */
internal const val CANNOT_REACH =
    "Can't reach DossierMD. You may be offline — check your connection and try again."

/** The plain "sign in again" message: a refused session with nothing kept for the next sign-in.
 *  TWIN: iOS App/MainViewModel.swift `MainViewModel.sessionExpired` — same words. */
internal const val SESSION_EXPIRED = "Your session expired. Please sign in again."

/** The sign-in form's message when DossierMD refused the session as `refresh_expired`: the offline
 *  snapshot and the unsent entries are held for this user's next sign-in.
 *  TWIN: iOS App/MainViewModel.swift `MainViewModel.sessionExpiredKeepsEntries` — same words. */
internal const val SESSION_EXPIRED_KEEPS_ENTRIES =
    "For your security, please sign in again. Anything saved on this device is kept and will be sent after you sign in."

/**
 * The bound on a sign-in's session read once its POST has answered (`MainViewModel.signInTimedOut`,
 * / F6): [OfflinePolicy.RECOVERY_DEADLINE_MS] for each of `loadSession`'s four sequential round
 * trips (me, members, feature flags, usage), as their sum. "Try again" with no saved copy uses it
 * too. It is the backstop: each of those reads is also bounded on its own
 * (`loadSession(callDeadlineMs = …)`), because a sum let one read take all four reads' share.
 */
private const val SESSION_READ_BUDGET_MS = 4 * OfflinePolicy.RECOVERY_DEADLINE_MS

/**
 * An upload cancelled after its request went out. The server may be storing the file as the client
 * gives up, and a study upload carries no Idempotency-Key (a document's key goes with the sheet the
 * cancel closed), so "cancelled" alone would invite a second copy. Publishing it also makes the Documents list look again (it re-reads when this message
 * changes), so a file that did land shows up.
 */
private const val CANCELLED_UPLOAD_MESSAGE =
    "Upload cancelled, but it may still have gone through. Check your documents before uploading it again."

/** Result of a document/collection upload, so the dialog can drive password retry. */
sealed interface UploadOutcome {
    data class Success(val count: Int) : UploadOutcome
    /** The file is password-protected and no password was given — prompt for one. */
    data object PasswordRequired : UploadOutcome
    /** The supplied password was wrong — prompt again. */
    data object PasswordIncorrect : UploadOutcome
    data class Failed(val message: String) : UploadOutcome {
        /** The failure itself, outside equality: the keyed sheet rethrows it so the
         *  canonical runner can tell a lost answer from a definite refusal. */
        var cause: Throwable? = null
            private set
        constructor(message: String, cause: Throwable?) : this(message) { this.cause = cause }
    }
}

/** The frozen non-file fields of one document upload attempt. The password is
 *  held only in the mounted attempt — never in saved state, the vault or the queue. */
internal data class DocumentUploadFields(
    val member_id: String,
    val document_type: String,
    val document_date: String? = null,
    val password: String? = null,
    val display_name: String? = null,
)

/** The frozen non-file fields of one collection ("study") upload attempt. */
internal data class CollectionUploadFields(
    val member_id: String,
    val name: String,
    val document_type: String,
    val collection_date: String? = null,
)

internal data class ImportUiState(
    val importing: Boolean = false,
    val message: String? = null,
    val preview: ImportPreviewOut? = null,
    val committing: Boolean = false,
    /** The picked file's size, for the mobile data question before it is sent again. */
    val fileBytes: Long? = null,
)

private data class ImportUiOwner(
    val accountId: String,
    val familyId: String,
    val memberId: String?,
    val editable: Boolean,
    val fileImportEnabled: Boolean,
) {
    val allowed: Boolean get() = editable && fileImportEnabled && memberId != null
}

/** A picked export, held while its preview is open so another person can be chosen for it. */
private class PickedImport(val filename: String, val bytes: ByteArray, val format: String?)

private data class ImportPresentation(
    val owner: ImportUiOwner,
    val generation: Long,
    val importing: Boolean,
    val message: String?,
    val preview: ImportPreviewOut? = null,
    val committing: Boolean = false,
    val file: PickedImport? = null,
)

internal data class UploadUiState(
    val uploading: Boolean = false,
    val message: String? = null,
)

private data class UploadUiOwner(
    val accountId: String,
    val familyId: String,
    val selfMemberId: String?,
    val role: String,
    val editable: Boolean,
)

private data class UploadPresentation(
    val owner: UploadUiOwner,
    val generation: Long,
    val uploading: Boolean,
    val message: String?,
)

/**
 * [networkValidated] is the cold start's pre-check, a seam so a JVM test can say what the
 * platform would: Robolectric's default network is never validated.
 */
class MainViewModel(
    app: Application,
    networkValidated: (() -> Boolean)? = null,
) : AndroidViewModel(app) {
    private val networkValidated: () -> Boolean = networkValidated ?: { hasValidatedNetwork(app) }
    val repo: DossierMDRepository = DossierMDApp.repository(app)

    private val reportScheduleStates = mutableMapOf<Pair<String, String>, ReportScheduleWrites>()
    private val apiKeyCreateStates = mutableMapOf<Pair<String, String>, ApiKeyCreateWrites>()
    private var securityWritesScope: PersonSelectionScope? = null
    // TWIN: iOS MainViewModel.bindSecurityWritesScope. A scope change retires both holders.
    private fun bindSecurityWritesScope(scope: PersonSelectionScope) {
        if (securityWritesScope != scope) {
            clearReportScheduleWrites()
            clearApiKeyCreateWrites()
        }
        securityWritesScope = scope
    }
    internal fun reportScheduleWrites(session: Session): ReportScheduleWrites {
        bindSecurityWritesScope(PersonSelectionScope(session.me.id, session.activeFamilyId))
        return reportScheduleStates.getOrPut(session.me.id to session.activeFamilyId) { ReportScheduleWrites(viewModelScope) }
    }
    private fun clearReportScheduleWrites() {
        reportScheduleStates.values.forEach { it.clear() }
        reportScheduleStates.clear()
    }
    internal fun apiKeyCreateWrites(session: Session): ApiKeyCreateWrites {
        bindSecurityWritesScope(PersonSelectionScope(session.me.id, session.activeFamilyId))
        return apiKeyCreateStates.getOrPut(session.me.id to session.activeFamilyId) { ApiKeyCreateWrites(viewModelScope) }
    }
    private fun clearApiKeyCreateWrites() {
        apiKeyCreateStates.values.forEach { it.clear() }
        apiKeyCreateStates.clear()
    }

    var auth by mutableStateOf<AuthState>(AuthState.Loading)
        private set
    // TWIN: iOS MainViewModel.adoptReminderSession / awaitReminderTeardown.
    private var reminderLifecycleEpoch = 0L
    private var reminderTeardown: ReminderRetirement? = null

    private fun beginReminderTeardown() {
        reminderLifecycleEpoch++
        if (sessionEnding) {
            runCatching { CgmLiveService.stop(getApplication()) }
            runCatching { GpsRecorderService.stop(getApplication()) }
        }
        reminderTeardown = repo.tokens.reminderPublication.retire()
    }

    suspend fun awaitReminderTeardown() {
        (repo.tokens.reminderPublication.currentRetirement ?: reminderTeardown)?.finish()
    }

    internal suspend fun adoptReminderSession(loaded: Session, onReadFailure: ((String) -> Unit)? = null): Boolean {
        if (repo.tokens.requiresRefreshSignIn()) { showRefreshSignIn(); return false }
        val publication = repo.tokens.reminderPublication
        val identity = repo.tokens.reminderAdoptionIdentity() ?: return false
        val previous = (auth as? AuthState.LoggedIn)?.session
        // A read without the family's key doesn't say which person this login is; the open session does.
        val session = if (loaded.selfLocked && previous?.me?.id == loaded.me.id && previous.activeFamilyId == loaded.activeFamilyId) {
            loaded.copy(selfMemberId = previous.selfMemberId ?: loaded.selfMemberId,
                selfUnknown = loaded.selfUnknown && previous.selfUnknown)
        } else {
            loaded
        }
        val scope = ReminderScope(session.me.id, session.activeFamilyId)
        val oldLease = publication.capture()
        if ((oldLease != null && oldLease.scope != scope) ||
            (previous != null && (previous.me.id != session.me.id || previous.activeFamilyId != session.activeFamilyId))) {
            beginReminderTeardown()
        }
        val epoch = ++reminderLifecycleEpoch
        awaitReminderTeardown()
        currentCoroutineContext().ensureActive()
        if (sessionEnding || epoch != reminderLifecycleEpoch || repo.tokens.reminderAdoptionIdentity() != identity ||
            !publication.bind(scope, identity)) return false
        // Access-less offline unlock adopts its held UI scope, but cannot publish a notification.
        val lease = publication.capture()
        // A held refresh-only scope can become publishable during recovery without changing
        // identity. Re-apply UPDATE even then; the previous lock cancelled its periodic spec.
        if (lease != null) runCatching { resumeReminderPolling(getApplication(), repo, lease) }
        currentCoroutineContext().ensureActive()
        if (sessionEnding || epoch != reminderLifecycleEpoch || repo.tokens.reminderAdoptionIdentity() != identity ||
            (lease != null && !publication.isCurrent(lease))) return false
        reminderTeardown = null
        // TWIN: iOS adoptReminderSession. Route a failed final read to the caller's recovery
        // surface under the owner fence; warm unlock must keep its held session behind the lock.
        val adopted = try {
            repo.tokens.withSessionAdoption(identity.generation) { publishSession(session) }
        } catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) {
            repo.tokens.withSessionGeneration(identity.generation) {
                val message = repo.tokens.credentialFailureMessage()
                if (onReadFailure != null) onReadFailure(message)
                else {
                    restoreError = message
                    auth = AuthState.Loading
                }
            }
            return false
        }
        if (!adopted && repo.tokens.requiresRefreshSignIn()) showRefreshSignIn()
        return adopted
    }

    // Only adopted transitions reach here in production; synchronous same-scope preference receipts
    // also use this setter. Test screen fixtures may supply a tokenless UI session directly.
    private fun publishSession(session: Session) {
        val previous = (auth as? AuthState.LoggedIn)?.session
        if (previous?.me?.id != session.me.id || previous?.activeFamilyId != session.activeFamilyId) {
            featureQueue?.retire(); featureQueue = null; featureQueueOwner = null
            retireProfileReceipts()
        }
        bindSecurityWritesScope(PersonSelectionScope(session.me.id, session.activeFamilyId))
        ActivePerson.bindScope(PersonSelectionScope(session.me.id, session.activeFamilyId))
        repo.applySessionPrefs(session.me)
        dateStyle = DateFormatPrefs.context.dateStyle
        timeStyle = DateFormatPrefs.context.timeStyle
        auth = AuthState.LoggedIn(session)
        repo.endClaim()
        val generation = repo.tokens.displayGeneration()
        val revision = repo.tokens.reserveFormatRevision(generation)
        viewModelScope.launch { if (!sessionEnding) repo.persistDisplayPrefs(session.me, generation, revision) }
    }

    var loginError by mutableStateOf<String?>(null)
        internal set
    val authRetries = AuthRetryState()
    val signinCode = SigninCodeState(session = { repo.tokens.sessionOwnerGeneration() })
    private var ownerFactor = false
    val factorRetryAction get() = if (ownerFactor) "owner-factor" else "factor"
    internal var acceptedLeave by mutableStateOf<AcceptedLeave?>(null)
    internal var leaveSessionRefreshing by mutableStateOf(false)
        private set
    internal var leaveSessionRefreshFailed by mutableStateOf(false)
        private set
    private var leaveSessionJob: Job? = null
    private var leaveSessionFamilyId: String? = null
    private var leaveSessionDestinationFamilyId: String? = null
    private var leaveSessionUnconfirmed = false
    private var leaveSessionEpoch = 0L
    internal val canPresentAcceptedLeave: Boolean
        get() = !locked && !sessionEnding && acceptedLeave?.let {
            it.userId == (auth as? AuthState.LoggedIn)?.session?.me?.id
        } == true
    var loggingIn by mutableStateOf(false)
        private set
    var syncing by mutableStateOf(false)
        private set
    internal var lastHealthSync by mutableStateOf<HealthSyncPresentation?>(null)
        private set

    internal fun recordHealthSync(session: Session, count: Int, incremental: Boolean, completedAt: java.time.Instant = java.time.Instant.now(), nights: Int = 0, moreToSend: Boolean = false, unread: Set<String> = emptySet()) {
        val member = session.selfMemberId ?: return
        val current = (auth as? AuthState.LoggedIn)?.session ?: return
        val receipt = HealthSyncPresentation(session.me.id, session.activeFamilyId, member, count, incremental, completedAt, nights, moreToSend, unread)
        if (receipt.matches(current)) lastHealthSync = receipt
    }

    var syncMessage by mutableStateOf<String?>(null)
    // Cycle import from Health Connect (the Cycle screen) — kept separate from the vitals sync.
    var cycleImporting by mutableStateOf(false)
        private set
    var cycleImportMessage by mutableStateOf<String?>(null)
    private var importPresentation by mutableStateOf<ImportPresentation?>(null)
    private var importGeneration = 0L
    val importing: Boolean get() = importPresentation?.importing == true
    val importMessage: String? get() = importPresentation?.message
    /** The staged dry run awaiting the user's confirmation, or null. Nothing has been written
     *  while this is non-null — the samples sit encrypted on a `pending` ImportRun server-side. */
    val importPreview: ImportPreviewOut? get() = importPresentation?.preview
    val importCommitting: Boolean get() = importPresentation?.committing == true
    private var uploadPresentation by mutableStateOf<UploadPresentation?>(null)
    private var uploadGeneration = 0L
    val uploading: Boolean get() = uploadPresentation?.uploading == true
    val uploadMessage: String? get() = uploadPresentation?.message
    // On-device LibreView (CGM) connect / sync (Integrations screen).
    var cgmSyncing by mutableStateOf(false)
        private set
    var cgmMessage by mutableStateOf<String?>(null)
    // On-device screen-time sync (Android UsageStats; Integrations screen).
    var screenTimeSyncing by mutableStateOf(false)
        private set
    var screenTimeMessage by mutableStateOf<String?>(null)
    private var integrationsOwner: IntegrationsUiOwner? = null
    private var integrationsGeneration = 0L
    var themeMode by mutableStateOf(ThemeMode.SYSTEM)
        private set
    var accent by mutableStateOf(com.dossiermd.ui.theme.Accent.TEAL)
        private set
    var highContrast by mutableStateOf(false)
        private set

    /** UI-only device/setup state belongs to the complete protected Integrations identity. */
    internal fun reconcileIntegrationsOwner(owner: IntegrationsUiOwner) {
        if (integrationsOwner == owner) return
        integrationsOwner = owner
        integrationsGeneration++
        clearIntegrationsPresentation()
    }

    private fun clearIntegrationsPresentation() {
        syncing = false
        syncMessage = null
        cgmSyncing = false
        cgmMessage = null
        screenTimeSyncing = false
        screenTimeMessage = null
    }

    private data class IntegrationsActionClaim(
        val owner: IntegrationsUiOwner?,
        val generation: Long,
    )

    private fun claimIntegrationsAction(owner: IntegrationsUiOwner?): IntegrationsActionClaim? =
        when {
            owner == null -> IntegrationsActionClaim(null, -1L)
            integrationsOwner == owner -> IntegrationsActionClaim(owner, integrationsGeneration)
            else -> null
        }

    private fun isCurrent(claim: IntegrationsActionClaim): Boolean =
        claim.owner == null ||
            (integrationsOwner == claim.owner && integrationsGeneration == claim.generation)

    /** Returns true when a current Integrations-owned rejection consumed this completion. */
    private fun rejectIntegrationsAction(
        claim: IntegrationsActionClaim,
        error: Throwable?,
        onAuthorizationError: (Throwable) -> Unit,
    ): Boolean {
        if (
            claim.owner == null || error == null || !isCurrent(claim) ||
            !OfflinePolicy.isSessionRejected(error)
        ) return false
        integrationsGeneration++
        clearIntegrationsPresentation()
        onAuthorizationError(error)
        return true
    }

    /** The outcome of a sync or of the permission check before it. Ends the calling launch instead
     *  when the login it began under is over: neither the rest of the sync nor its message is for
     *  the next person. TWIN: iOS, the sync tasks `onSessionEnding` cancels. */
    private suspend fun <T> loginResult(block: suspend () -> T): Result<T> {
        val login = repo.tokens.loginGeneration()
        return runCatching { block() }.also {
            if (repo.tokens.loginGeneration() != login) throw LoginEndedException()
        }
    }

    /** A signed-out app shows no sync, its message or its spinner. */
    private fun clearSyncState() {
        clearIntegrationsPresentation()
        cycleImporting = false
        cycleImportMessage = null
    }

    // --- Biometric app-lock (see data/AppLock.kt) ---
    /** True while the app is locked behind the biometric gate (cold start with the lock
     *  armed, or after the idle timeout). When true, AppRoot shows the lock screen. */
    var locked by mutableStateOf(false)
        private set
    private var lockedOverShell by mutableStateOf(false)
    /** Whether the lock keeps the signed-in screens in memory under it. False on a cold start behind
     *  the lock, and from the moment a duress PIN or "Use password" starts ending the session, so
     *  those screens are gone before anything else is shown. */
    internal val keepsShellBehindLock: Boolean get() = lockedOverShell && !sessionEnding
    var biometricEnabled by mutableStateOf(false)
        private set
    var biometricCapability by mutableStateOf(AppLock.Capability.NO_HARDWARE)
        private set
    /** Idle minutes before the app re-locks on return to foreground (0 = immediately). */
    var lockTimeoutMinutes by mutableStateOf(1)
        private set
    var lockError by mutableStateOf<String?>(null)
        private set
    var unlocking by mutableStateOf(false)
        private set
    /** Set when a cold start can't reach the server AND this install has no offline snapshot to
     *  open instead. Nothing has been signed out — the app shows this with a Retry. */
    var restoreError by mutableStateOf<String?>(null)
        private set
    // --- PIN app-lock with duress (see data/PinLock.kt) ---
    // Mutually exclusive with biometric. When armed, the lock screen shows a PIN entry; a duress
    // PIN opens an empty/logged-out decoy. `pinError` is its own error channel.
    var pinLockEnabled by mutableStateOf(false)
        private set
    var pinError by mutableStateOf<String?>(null)
        private set
    // One-time offer to set up biometric unlock after a fresh sign-in.
    var offerBiometricSetup by mutableStateOf(false)
        private set
    private var backgroundedAt: com.dossiermd.widget.LockClock? = null
    private val unlockLifecycle = com.dossiermd.widget.UnlockLifecycle()
    private var widgetLockPolicyJob: Job? = null
    private var foreground by mutableStateOf(false)

    /** Launcher shortcuts are labelled with condition names, so with an app lock armed they are
     *  published only while the app is unlocked and in front. Observable: MainActivity gates
     *  HubShortcutSync on it, which rebuilds them after the unlock or the return. */
    val launcherShortcutsAllowed: Boolean get() = !locked && (foreground || !(biometricEnabled || pinLockEnabled))
    private var sessionEndingState by mutableStateOf(false)
    private var sessionEnding: Boolean
        get() = sessionEndingState
        set(value) {
            sessionEndingState = value
            // TWIN: iOS sessionEnding.didSet. Retire before the logout server wait/token clear.
            if (value) retireProfileReceipts()
        }
    // The cold start's [restore] (or a Retry's) while it runs. A sign-in round waits for it
    // ([startSignIn]). Declared above `init`, which assigns it. TWIN: iOS `restoreTask`.
    private var restoreJob: Job? = null

    /** True while "Try again" on the "Can't connect" screen runs ([retryRestore]): the screen and its
     *  Sign out stay up. TWIN: iOS `restoreRetrying`. */
    var restoreRetrying by mutableStateOf(false)
        private set

    /** The unlock in progress, its session read included: a sign-in ends it first ([startSignIn]).
     *  TWIN: iOS App/MainViewModel.swift `unlockTask`. */
    private var unlockJob: Job? = null
    private var recoveryEpoch = 0L
    private var recoveryJob: Job? = null
    private var recoverySnapshotJob: Job? = null
    private var recoveryPublication: VaultRefreshGuard? = null
    private var recoverySnapshotOwner: Pair<String, String>? = null
    private var recoveryOwner: Pair<String, String>? = null
    private val recoveryWake = Channel<Unit>(Channel.CONFLATED)
    private val recoveryNetwork = RecoveryNetworkMonitor(app) {
        viewModelScope.launch { if (OfflineState.offline) requestRecovery() }
    }

    /** True while the recovery loop has a live attempt in flight — the offline banner's Retry
     *  reads "Retrying…" from this rather than looking like a dead button.
     *  False BETWEEN attempts, through the backoff and exit-dwell waits: it used to stay true for
     *  the whole loop, so the banner showed a disabled "Retrying…" for as long as the app was
     *  offline and the one control that could cut a 30 s backoff short never took a tap.
     *  False again once the attempt is [attemptOverdue], so a tap can replace it. */
    var recovering by mutableStateOf(false)
        private set

    /** The attempt in flight has run past one round trip's [OfflinePolicy.RECOVERY_DEADLINE_MS].
     *  Each read in it has that bound on its own, but an attempt is up to five of them end to end
     *  (the token mint, then the four session reads). [requestRecovery] then replaces it instead of
     *  waking a loop that is still waiting on a read the link may have given up on. */
    private var attemptOverdue = false

    /** [reloadSession] was called since the attempt in flight began, so its answer may be too old. */
    private var reloadAsked = false

    // The network-LOST half of the story: losing the default network marks
    // the app offline immediately, so the next read comes from the vault instead of paying a
    // socket timeout first. Leaving offline stays owned by recovery above
    // (OfflineState.markReachable). Started here, not by the shell: the shell composes only
    // once a session is open, so a signal lost during the cold start, behind the lock screen or on
    // the way through it went unnoticed until a read timed out. Stopped in [onCleared].
    //
    // Never while signed out: the sign-in POST goes through `KnownOfflineApi`, which fails at once
    // while offline, and a signed-out app has no recovery loop to clear the flag — a signal lost
    // and regained on the sign-in form would have refused every sign-in until the app restarted.
    // [finishLoggedOutState] clears a flag set on the way there. The check and the mark run
    // together on Main, the thread that publishes LoggedOut: from the callback thread, a check made
    // just before the sign-out could mark offline just after [finishLoggedOutState] cleared it.
    private val connectivity = ConnectivityMonitor(
        app,
        onOffline = {
            viewModelScope.launch(Dispatchers.Main.immediate) {
                if (auth !is AuthState.LoggedOut) OfflineState.markOffline(null)
            }
        },
    ).also { it.start() }

    init {
        // TWIN: iOS MainViewModel init. TokenStore calls this synchronously on Main, BEFORE its
        // token/PHI clear and repository cleanup, including automatic revocation/refusal.
        val sessionOwner = java.lang.ref.WeakReference(this)
        repo.tokens.onSessionEnding = {
            ActivePerson.clear()
            com.dossiermd.data.VaultUnlockPrompt.clear()
            sessionOwner.get()?.let {
                it.unlockLifecycle.lock()
                // The restore may itself be clearing an absent session. Let it finish that
                // cleanup; epoch/credential fences retire any older live read before adoption.
                // TWIN: iOS onSessionEnding; sign-in still joins the bounded restore.
                it.sessionEnding = true
                it.beginReminderTeardown()
                it.stopRecovery()
                it.clearLeaveRecovery()
                it.clearAccountFormatState()
            }
        }
        // TWIN: iOS onSessionEndingAborted. The token reservation checks the owner on Main
        // before this callback; recovery still revalidates storage and session reads on Retry.
        repo.tokens.onSessionEndingAborted = { generation ->
            sessionOwner.get()?.let {
                if (it.repo.tokens.sessionOwnerGeneration() == generation) {
                    it.sessionEnding = false
                    it.auth = AuthState.Loading
                    it.unlocking = false
                    it.restoreError = "Couldn't restore your session. Try again."
                    if (it.locked) it.lockError = it.restoreError
                }
            }
        }
        // Posted, never `Main.immediate`: that would run these here, inside the constructor, where the
        // properties declared further down are still null and the first composition is still open.
        viewModelScope.launch(Dispatchers.Main) {
            snapshotFlow { recoveryIdentity() to OfflineState.offline }.collect { (owner, offline) ->
                if ((owner != recoveryOwner && recoveryJob != null) ||
                    (owner != recoverySnapshotOwner && recoveryPublication != null)) stopRecovery()
                if (owner != null && offline) requestRecovery()
            }
        }
        viewModelScope.launch(Dispatchers.Main) {
            repo.tokens.sessionRejections.collect { refusal ->
                // TokenStore already cleared this rejected session and its local data.
                // Check generation after suspending reads; never clear credentials a second time.
                if (repo.tokens.credentialState() is com.dossiermd.data.CredentialLoadState.Absent &&
                    repo.tokens.isCurrentRejection()) {
                    if (restoreRetrying) restoreJob?.cancel() // the next sign-in waits for it
                    finishLoggedOutState(rejectionAlreadyCleared = true)
                    // The cleanup held this user's offline data rather than wiping it: say so —
                    // but only if the hold landed ([expiredSessionCopy]). The copy is chosen one IO
                    // hop after LoggedOut is published: a sign-in started in that hop owns the form.
                    if (refusal.keepsOfflineData) expiredSessionCopy().let { if (!loggingIn) loginError = it }
                }
            }
        }
        viewModelScope.launch(Dispatchers.Main) {
            repo.tokens.refreshSignInRequests.collect { generation ->
                if (repo.tokens.sessionOwnerGeneration() == generation && repo.tokens.requiresRefreshSignIn()) showRefreshSignIn()
            }
        }
        restoreJob = viewModelScope.launch(Dispatchers.Main) { restore() }
        viewModelScope.launch(Dispatchers.IO) { LocalPhi.clearLeftBehind(getApplication()) }
        clearOldFiles()
        viewModelScope.launch {
            themeMode = runCatching { repo.tokens.themeMode()?.let { ThemeMode.valueOf(it) } }
                .getOrNull() ?: ThemeMode.SYSTEM
            accent = runCatching { repo.tokens.accent()?.let { com.dossiermd.ui.theme.Accent.valueOf(it) } }
                .getOrNull() ?: com.dossiermd.ui.theme.Accent.TEAL
            highContrast = runCatching { repo.tokens.highContrast() }.getOrNull() ?: false
            // Hydrate the date/time format preference into the synchronous singleton.
        }
    }

    fun setTheme(mode: ThemeMode) {
        themeMode = mode
        viewModelScope.launch { runCatching { repo.tokens.setThemeMode(mode.name) } }
    }

    fun updateHighContrast(on: Boolean) {
        highContrast = on
        viewModelScope.launch { runCatching { repo.tokens.setHighContrast(on) } }
    }

    fun updateAccent(value: com.dossiermd.ui.theme.Accent) {
        accent = value
        viewModelScope.launch { runCatching { repo.tokens.setAccent(value.name) } }
    }

    var dateStyle by mutableStateOf("auto")
    var timeStyle by mutableStateOf("auto")

    // Twins: web FormatCard/useSettingsSave ↔ iOS MainViewModel. One FIFO for import/date/time, receipts per field.
    var legacyFormatPreferences by mutableStateOf<LegacyFormatPreferences?>(null)
    private var legacyFormatImport: LegacyFormatPreferences? = null
    private var formatOwner: String? = null
    private val formatSettingsMutex = Mutex()
    private var formatControls = linkedMapOf<String, SettingsSaveControl<String>>()
    internal fun formatControl(field: String): SettingsSaveControl<String> {
        val owner = settingsOwnerKey()
        if (formatOwner != owner) { formatControls.values.forEach { it.retire() }; formatControls.clear(); formatOwner = owner }
        val confirmed = when (field) { "date_style" -> dateStyle; "time_style" -> timeStyle; else -> "" }
        return formatControls.getOrPut(field) {
            SettingsSaveControl(confirmed, viewModelScope, { owner == settingsOwnerKey() && !sessionEnding }, lock = formatSettingsMutex) { choice ->
                val patch = when (field) {
                    "date_style" -> com.dossiermd.data.ProfileUpdate(date_style = choice)
                    "time_style" -> com.dossiermd.data.ProfileUpdate(time_style = choice)
                    else -> {
                        val legacy = if (choice == "automatic") LegacyFormatPreferences("auto", "auto") else checkNotNull(legacyFormatImport)
                        com.dossiermd.data.ProfileUpdate(date_style = legacy.dateStyle, time_style = legacy.timeStyle)
                    }
                }
                val accepted = saveProfile(patch)
                check(owner == settingsOwnerKey() && !sessionEnding)
                if (!accepted) freshSettingsProfile(owner)
                check((patch.date_style == null || patch.date_style == dateStyle) && (patch.time_style == null || patch.time_style == timeStyle))
                repo.tokens.discardLegacyFormatPreferences()
                check(owner == settingsOwnerKey() && !sessionEnding)
                legacyFormatPreferences = null
                choice
            }
        }.also { it.reconcile(confirmed) }
    }
    val formatSaveReceipt: String get() {
        val phases = formatControls.values.map { it.phase }
        return when { SavePhase.saving in phases -> "Saving…"; SavePhase.failed in phases -> "Couldn't save. Try again."; SavePhase.saved in phases -> "Saved"; else -> "" }
    }
    val selectedDateStyle: String get() = formatControl("date_style").value
    val selectedTimeStyle: String get() = formatControl("time_style").value
    private fun clearAccountFormatState() {
        formatControls.values.forEach { it.retire() }; formatControls.clear(); formatOwner = null
        legacyFormatImport = null
        featureQueue?.retire(); featureQueue = null; featureQueueOwner = null
        DateFormatPrefs.clear(); dateStyle = "auto"; timeStyle = "auto"; legacyFormatPreferences = null
    }
    fun loadLegacyFormatPreferences() { viewModelScope.launch { legacyFormatPreferences = repo.tokens.readLegacyFormatPreferences() } }
    fun updateDateStyle(v: String) = formatControl("date_style").select(v)
    fun updateTimeStyle(v: String) = formatControl("time_style").select(v)
    fun importFormatStyles(automatic: Boolean) {
        if (!automatic) legacyFormatImport = legacyFormatPreferences
        formatControl("import").select(if (automatic) "automatic" else "device")
    }
    fun retryFormatStyles() { formatControls.values.firstOrNull { it.phase == SavePhase.failed }?.retry() }

    /**
     * The cold start. [consultPlatform] is false only for [retryRestore]: a Retry the user asked for
     * always tries the network, so a network that works but that the platform never validated (a
     * firewall that blocks its connectivity check) cannot hold "can't reach" up for good.
     */
    var refreshSignInRequired by mutableStateOf(false)
        private set
    private var reauthenticating = false
    private var warnedOfUnkeptWork = false

    private fun showRefreshSignIn() {
        // TWIN: iOS showRefreshSignIn. Retire every earlier restore/unlock before recovery.
        restoreJob?.cancel()
        unlockLifecycle.lock()
        beginReminderTeardown()
        stopRecovery()
        refreshSignInRequired = true
        warnedOfUnkeptWork = false
        restoreError = REFRESH_SUPERSEDED // twin: iOS showRefreshSignIn; copy fixture
        auth = AuthState.Loading
        locked = false
        unlocking = false
    }

    fun reauthenticate() {
        if (!refreshSignInRequired || reauthenticating) return
        reauthenticating = true
        val generation = repo.tokens.sessionOwnerGeneration()
        viewModelScope.launch {
            try {
                if (repo.beginReauthentication(leaveUnkept = warnedOfUnkeptWork)) {
                    finishLoggedOutState(expectedEndedGeneration = generation + 1)
                    if (auth is AuthState.LoggedOut) loginError = "Sign in again to continue."
                } else if (repo.tokens.sessionOwnerGeneration() == generation) {
                    restoreError = "Couldn't keep your saved entries. Try again."
                }
            } catch (cancelled: CancellationException) { throw cancelled }
            catch (_: com.dossiermd.data.offline.UnsentWorkNotKeptException) {
                if (repo.tokens.sessionOwnerGeneration() == generation) { restoreError = UNSENT_WORK_NOT_KEPT; warnedOfUnkeptWork = true }
            } catch (_: Exception) {
                if (repo.tokens.sessionOwnerGeneration() == generation) restoreError = "Couldn't keep your saved entries. Try again."
            } finally { reauthenticating = false }
        }
    }

    private suspend fun restore(consultPlatform: Boolean = true, retry: Boolean = false) {
        // "Can't reach" means there was no saved copy to open, so a retry has only the network to
        // wait for: it gets a sign-in's bounds. TWIN: iOS restore.
        val patient = retry && restoreError == CANNOT_REACH
        val restoreEpoch = reminderLifecycleEpoch
        val credentials = repo.tokens.loadFlags()
        if (credentials is com.dossiermd.data.CredentialLoadState.Unavailable) {
            restoreError = repo.tokens.credentialFailureMessage()
            auth = AuthState.Loading
            return
        }
        showSavedLock()
        if (biometricEnabled || pinLockEnabled) runCatching { Reminders.clearShadeForAppLock(getApplication()) }
        biometricCapability = AppLock.capability(getApplication())
        // Lock armed + no live session → show the lock screen; we restore the session only after an
        // unlock decrypts the sealed refresh token (biometric [unlock] or [unlockWithPin]).
        if (credentials is com.dossiermd.data.CredentialLoadState.Locked) {
            // A process started behind the lock screen is under the lock too: seal the
            // vault's read cache and its data key BEFORE anything can read, as [lockNow] does, or a
            // read made while the lock screen is up caches plaintext and holds the key until the
            // first lock after an unlock. The forget covers a process that outlived an unlocked
            // view model; on a true cold start there is nothing to forget. [finishUnlock] unseals.
            repo.sealOfflineVaultPlaintext()
            viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
                withContext(NonCancellable + Dispatchers.IO) {
                    repo.forgetOfflineVaultPlaintext()
                    runCatching { repo.tokens.clearDoseSlots() } // the lock that should have cleared them never ran
                }
            }
            val epoch = reminderLifecycleEpoch
            awaitReminderTeardown()
            if (epoch != reminderLifecycleEpoch) return
            repo.tokens.reminderPublication.acknowledgeLockedRestore()
            unlocking = false
            locked = true
            updateWidgetLockDeadline(System.currentTimeMillis())
            return
        }
        if (repo.tokens.requiresRefreshSignIn()) { showRefreshSignIn(); return }
        refreshSignInRequired = false
        if (credentials is com.dossiermd.data.CredentialLoadState.RefreshOnly || repo.tokens.hasPendingRefresh()) {
            when (repo.refreshAccess(deadlineMs = if (patient) OfflinePolicy.RECOVERY_DEADLINE_MS else OfflinePolicy.SESSION_DEADLINE_MS)) {
                DossierMDRepository.RefreshOutcome.EXPIRED, DossierMDRepository.RefreshOutcome.REJECTED -> return
                DossierMDRepository.RefreshOutcome.SIGN_IN_REQUIRED -> { showRefreshSignIn(); return }
                DossierMDRepository.RefreshOutcome.OFFLINE -> { openWithoutLiveSession(); return }
                else -> Unit
            }
        }
        if (credentials is com.dossiermd.data.CredentialLoadState.Absent) {
            fallbackToLogin()
            return
        }
        val restoreGeneration = repo.tokens.sessionOwnerGeneration()
        val restoreIdentity = repo.tokens.reminderAdoptionIdentity()
        if (!retry) restoreError = null
        // The platform already knows when there is no network worth asking — none at all, or
        // one it has not validated. Then the session attempt below could only run out its deadline
        // (~4 s of a measured cold start), so open from the vault at once. This skips ONE attempt
        // and nothing else: no session ends, nothing is wiped, and recovery starts from
        // [openFromVault] exactly as it does after a missed deadline. Only when the vault
        // can open a session, though: with no snapshot the skip would land on "can't reach", which
        // has no automatic retry, while a network that is merely not validated YET (a second or two
        // after boot or joining Wi-Fi) would usually have answered the attempt. For the same reason
        // a snapshot that is on disk but cannot be OPENED (a failed auth check, a Keystore error)
        // falls through to the attempt below rather than straight to "can't reach".
        if (consultPlatform && !networkValidated() && repo.hasOfflineSession() && openFromVault()) {
            return
        }
        // Network-FIRST but on a strict budget: the app opens from the encrypted vault rather than
        // sit on sockets that aren't answering. A healthy network
        // answers far inside the deadline, so the online path is unchanged.
        val live = runCatching {
            if (patient) withTimeoutOrNull(SESSION_READ_BUDGET_MS) { repo.loadSession(callDeadlineMs = OfflinePolicy.RECOVERY_DEADLINE_MS) }
            else withTimeoutOrNull(OfflinePolicy.SESSION_DEADLINE_MS) { repo.loadSession() }
        }
        currentCoroutineContext().ensureActive()
        val currentCredentials = repo.tokens.credentialState()
        if (restoreEpoch != reminderLifecycleEpoch || restoreGeneration != repo.tokens.sessionOwnerGeneration()) return
        // TWIN: iOS restore. An unreadable owner is still recoverable, not a retired login.
        if (currentCredentials is com.dossiermd.data.CredentialLoadState.Unavailable) {
            restoreError = repo.tokens.credentialFailureMessage()
            auth = AuthState.Loading
            return
        }
        if (restoreIdentity != repo.tokens.reminderAdoptionIdentity()) return
        if (repo.tokens.requiresRefreshSignIn()) { showRefreshSignIn(); return }
        val session = live.getOrNull()
        if (session != null) {
            OfflineState.markOnline()
            onSessionRestored(session)
            return
        }
        openWithoutLiveSession(live.exceptionOrNull())
    }

    /**
     * Where a HELD session goes when its live read did not come back: from the vault, or to "can't
     * reach DossierMD" with a Retry. Shared by a cold start that missed its deadline and by a
     * sign-in whose POST answered (so its tokens are saved) but whose session read then did not —
     * the second must land exactly where a cold start with those tokens would.
     */
    private suspend fun openWithoutLiveSession(error: Throwable? = null) {
        showSavedLock()
        // Sign out ONLY when the token store no longer holds a session — i.e. the OkHttp
        // authenticator asked to refresh and the SERVER rejected the refresh token. A refresh
        // that fails with the session intact never surfaces as a 401: the authenticator throws
        // IOException("DossierMD is offline") (Network.kt). A bare 401 out of /me means the
        // session was rejected or superseded, and the token store is what says which.
        // TWIN: iOS openWithoutLiveSession. Check before any throwing nullable-token read.
        when (repo.tokens.credentialState()) {
            is com.dossiermd.data.CredentialLoadState.Absent -> { fallbackToLogin(); return }
            is com.dossiermd.data.CredentialLoadState.Locked -> {
                repo.sealOfflineVaultPlaintext()
                locked = true
                unlocking = false
                return
            }
            is com.dossiermd.data.CredentialLoadState.Unavailable -> {
                restoreError = repo.tokens.credentialFailureMessage()
                auth = AuthState.Loading
                return
            }
            else -> Unit
        }
        if (repo.tokens.requiresRefreshSignIn()) { showRefreshSignIn(); return }
        // TWIN: iOS openWithoutLiveSession. Answered refusal cannot revive saved enablement.
        if ((error as? retrofit2.HttpException)?.code() == 404) {
            restoreError = CANNOT_CHECK_AVAILABILITY
            auth = AuthState.Loading
            return
        }
        if (openFromVault()) return
        // Unreachable and nothing snapshotted yet. Keep the session — a signed-out user with no
        // signal cannot sign back in — and let them retry.
        restoreError = CANNOT_REACH
        auth = AuthState.Loading
    }

    /** Open the held session from the vault and start recovery; false (and nothing changed) when
     *  the vault has no session it can open. */
    private suspend fun openFromVault(): Boolean {
        val epoch = reminderLifecycleEpoch
        val identity = repo.tokens.reminderAdoptionIdentity()
        // A cancelled sign-in round (cancelSignIn) must unwind here, not fall through to "can't
        // reach" over a device its cleanup is about to sign out. TWIN: iOS App/MainViewModel.swift
        // `openWithoutLiveSession`'s `guard !Task.isCancelled` after the read.
        val offline = try {
            repo.loadSessionOffline()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            null
        } ?: return false
        currentCoroutineContext().ensureActive()
        if (epoch != reminderLifecycleEpoch || identity != repo.tokens.reminderAdoptionIdentity()) return false
        onSessionRestored(offline)
        reloadSessionWhenReachable()
        return true
    }

    /** Adopt a restored session (live or from the vault) and kick off the background work that
     *  depends on one. The scheduling is guarded: a WorkManager hiccup must not strand the app
     *  on the lock screen with [locked] still true. */
    private suspend fun onSessionRestored(session: Session) {
        if (!adoptReminderSession(session)) return
        runCatching {
            Reminders.scheduleHealthSync(getApplication())
            scheduleDeviceSyncs()
        }
    }

    /**
     * After opening from the vault, finish the live restore in the BACKGROUND and swap the
     * session in when it lands.
     *
     * The session deadline is a UI budget, not a verdict on the network: a slow-but-working
     * connection can miss it, and without this the user would sit on snapshot data (stale role,
     * flags, onboarding) and a "Not connected" banner until they next backgrounded the app. Runs
     * on the longer recovery budget while the app remains foreground and unlocked.
     */
    private fun reloadSessionWhenReachable() = requestRecovery()

    private fun recoveryIdentity(): Pair<String, String>? {
        if (!foreground || locked || sessionEnding) return null
        val session = (auth as? AuthState.LoggedIn)?.session ?: return null
        return session.me.id to session.activeFamilyId
    }

    private fun stopRecovery(preserveSnapshot: Boolean = false) {
        recoveryEpoch++
        recovering = false
        attemptOverdue = false
        // TWIN: iOS stopRecovery. A profile receipt retires reads, while its ME-only guard
        // supersedes the snapshot's profile without interrupting unrelated dataset fetches.
        if (!preserveSnapshot) {
            recoveryPublication?.cancel()
            recoveryPublication = null
            recoverySnapshotOwner = null
            recoverySnapshotJob?.cancel()
            recoverySnapshotJob = null
        }
        recoveryJob?.cancel()
        recoveryJob = null
        recoveryOwner = null
    }

    /** One ordinary recovery attempt, also used before adopting an accepted leave. An offline
     *  unlock holds only a refresh token: mint access before any /me read. Keep the deadline per
     *  round trip, and the same unreachable/rejected/expired handling for both callers. */
    private suspend fun readRecoverySession(callDeadlineMs: Long, current: () -> Boolean, preferredFamilyId: String? = null): Session? {
        if (!current()) return null
        return try {
            // TWIN: iOS readRecoverySession. Revalidate a transient store failure without
            // reloading (and retiring) an already unlocked session and its held sealer.
            when (repo.tokens.credentialState()) {
                is com.dossiermd.data.CredentialLoadState.Present,
                is com.dossiermd.data.CredentialLoadState.RefreshOnly -> Unit
                else -> return null
            }
            var minted = true
            if (repo.tokens.requiresRefreshSignIn()) { showRefreshSignIn(); return null }
            if (repo.tokens.accessToken() == null || repo.tokens.hasPendingRefresh()) {
                minted = when (repo.refreshAccess(callDeadlineMs)) {
                    RefreshOutcome.OK -> true
                    RefreshOutcome.OFFLINE -> false
                    RefreshOutcome.REJECTED, RefreshOutcome.EXPIRED -> false // the worker owns cleanup
                    RefreshOutcome.SIGN_IN_REQUIRED -> { showRefreshSignIn(); false }
                }
            }
            if (minted && current()) {
                repo.loadSession(
                    refreshVault = false,
                    applyPreferences = false,
                    callDeadlineMs = callDeadlineMs,
                    preferredFamilyId = preferredFamilyId,
                )
            } else {
                null
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            // A bare 401 is settled by TokenStore/SessionEnd (Network.kt). Act on a direct 403
            // only when DossierMD sent it; a captive portal's HTML must never wipe offline data.
            if (OfflinePolicy.isApiRejection(error) &&
                (error as? retrofit2.HttpException)?.code() == 403
            ) {
                viewModelScope.launch { if (current()) fallbackToLogin() }
            }
            // TWIN: iOS readRecoverySession. A target/membership denial retires the
            // map; a transient recheck error retains drafts and blocks new writes.
            if (current() && !OfflinePolicy.isApiRejection(error)) {
                (auth as? AuthState.LoggedIn)?.session?.let { session ->
                    auth = AuthState.LoggedIn(session.copy(featureFlagsError = true))
                }
            }
            if (current() && (error as? retrofit2.HttpException)?.code() == 404) {
                (auth as? AuthState.LoggedIn)?.session?.let { session ->
                    auth = AuthState.LoggedIn(session.copy(featureFlags = emptyMap(), featureFlagsLive = false,
                        flagResolution = com.dossiermd.data.FlagResolution.ERROR, featureFlagsError = false))
                }
            }
            null
        }
    }

    /** Retry, foreground, network return and the timer all share ONE authenticated live attempt —
     *  until it is [attemptOverdue]: then the next of them starts a fresh attempt in its place. Each
     *  round trip gives up at its own [OfflinePolicy.RECOVERY_DEADLINE_MS], but several of them
     *  end to end can still hold an attempt for well over a minute, and a wake cannot reach a loop
     *  that is still inside it, so a link that came back stayed "offline" behind a dead
     *  "Retrying…". */
    private fun requestRecovery() {
        val owner = recoveryIdentity() ?: return
        if (leaveSessionFamilyId != null) {
            refreshAfterLeave()
            return
        }
        if (recoveryJob?.isActive == true && recoveryOwner == owner && !attemptOverdue) {
            recoveryWake.trySend(Unit)
            return
        }
        stopRecovery()
        val epoch = recoveryEpoch
        recoveryOwner = owner
        recovering = true
        while (recoveryWake.tryReceive().isSuccess) { /* discard an older session's wake-up */ }
        fun current() = recoveryEpoch == epoch && recoveryIdentity() == owner
        recoveryJob = viewModelScope.launch(start = CoroutineStart.LAZY) {
            var retryDelay = OfflinePolicy.RECOVERY_RETRY_INITIAL_MS
            try {
                while (current()) {
                    // Only the attempt itself reads as "Retrying…". Through the backoff and dwell
                    // waits below the banner offers Retry again, and a tap wakes this loop at once.
                    recovering = true
                    // Past one round trip's deadline, a tap or a network return replaces the attempt.
                    val overdue = launch {
                        kotlinx.coroutines.delay(OfflinePolicy.RECOVERY_DEADLINE_MS)
                        attemptOverdue = true
                        recovering = false
                    }
                    var superseded = false
                    reloadAsked = false
                    val fresh = try {
                        // A budget per ROUND TRIP, not per attempt. One
                        // RECOVERY_DEADLINE_MS used to cover the token mint AND loadSession's four
                        // sequential reads, with the mint's own bound nested inside it where it
                        // could never fire first — so on a link where every call takes 5–10 s,
                        // each call answered while recovery, arithmetically, never could. The
                        // session reads' bound is per call too, not their sum: a sum let one read
                        // run for all four reads' share and still be adopted. A read that runs out
                        // is an InterruptedIOException, so it fails the attempt like a dropped one.
                        readRecoverySession(OfflinePolicy.RECOVERY_DEADLINE_MS, ::current, owner.second)
                    } catch (cancelled: CancellationException) {
                        // Another session read ended this one. Unless this attempt was cancelled too,
                        // the app still has no answer, so read again after the usual delay.
                        currentCoroutineContext().ensureActive()
                        superseded = true
                        null
                    } finally {
                        overdue.cancel()
                    }
                    if (!current()) return@launch
                    recovering = false
                    attemptOverdue = false
                    if (fresh != null && (fresh.me.id to fresh.activeFamilyId) == owner) {
                        // An automatic answer may not end an episode younger than the dwell — the
                        // Flap (OfflineState.markReachable). Wait it out, then read again, so
                        // the exit rests on an answer from after the dwell. A wake re-checks the
                        // dwell rather than re-reading, so a burst of network hints costs nothing,
                        // while a wake that follows the user's own OfflineState.retry() finds the
                        // dwell lifted and reads at once.
                        if (OfflineState.dwellRemainingMs() > 0) {
                            val shown = auth
                            while (current() && OfflineState.dwellRemainingMs() > 0) {
                                withTimeoutOrNull(OfflineState.dwellRemainingMs()) { recoveryWake.receive() }
                            }
                            // Something else ended the episode: no later answer is needed for the exit,
                            // and a failed one would leave the saved session up. Use this answer, unless
                            // the session changed or a newer read was asked for meanwhile.
                            if (reloadAsked || OfflineState.offline || !current() || auth !== shown) continue
                        }
                        // TWIN: iOS requestRecovery. Adoption can suspend on reminder teardown;
                        // publish the session/format before the online signal wakes its consumers.
                        if (!adoptReminderSession(fresh)) return@launch
                        if (!current()) return@launch
                        if (!OfflineState.markReachable()) continue
                        // REPLACE, not KEEP: an instance enqueued while the app was locked or
                        // offline may be deep in WorkManager's exponential backoff, and the
                        // token we just minted is what it was waiting for.
                        runCatching {
                            com.dossiermd.data.offline.OfflineReplay.schedule(
                                getApplication(),
                                com.dossiermd.data.offline.ReplayTrigger.SESSION_READY,
                            )
                        }
                        // Without the family's key every read of the saved copy would be refused.
                        if (fresh.selfLocked) return@launch
                        val publication = VaultRefreshGuard()
                        recoveryPublication = publication
                        recoverySnapshotOwner = owner
                        recoverySnapshotJob = viewModelScope.launch(Dispatchers.IO) {
                            runCatching { repo.refreshVaultNow(fresh, publication) }
                        }
                        return@launch
                    }
                    if (!superseded && !OfflineState.offline) return@launch
                    withTimeoutOrNull(retryDelay) { recoveryWake.receive() }
                    retryDelay = (retryDelay * 2).coerceAtMost(OfflinePolicy.RECOVERY_RETRY_MAX_MS)
                }
            } finally {
                if (recoveryEpoch == epoch) {
                    recoveryJob = null
                    recoveryOwner = null
                    recovering = false
                }
            }
        }.also { it.start() }
    }

    /** Retry a cold start ([restoreError]) or revalidate the warm session through recovery. */
    fun retryRestore() {
        if (auth is AuthState.LoggedIn) {
            OfflineState.retry()
            requestRecovery()
            return
        }
        if (restoreRetrying) return
        restoreRetrying = true
        restoreJob = viewModelScope.launch {
            try {
                restore(consultPlatform = false, retry = true)
                if (auth != AuthState.Loading) restoreError = null
            } finally {
                restoreRetrying = false
            }
        }
    }

    /** Record the account-wide gate online, then adopt only its verified server receipt.
     * Do not reload the whole session: that would replace newer family/role/preferences.
     */
    internal suspend fun acknowledgeDisclaimer(expectedUserId: String) {
        val before = (auth as? AuthState.LoggedIn)?.session
        check(before?.me?.id == expectedUserId) { "Your session changed. Please try again." }
        val receipt = withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
            repo.api.updateProfile(com.dossiermd.data.ProfileUpdate(acknowledge_disclaimer = true))
        } ?: throw java.io.IOException("Could not confirm your acknowledgement. Please try again.")
        val timestamp = receipt.disclaimer_acknowledged_at
        check(receipt.id == expectedUserId && !timestamp.isNullOrBlank() &&
            runCatching { java.time.Instant.parse(timestamp) }.isSuccess) {
            "The server did not confirm your acknowledgement. Please try again."
        }
        val current = (auth as? AuthState.LoggedIn)?.session
        check(current?.me?.id == expectedUserId) { "Your session changed. Please try again." }
        val accepted = current!!.copy(me = current.me.copy(disclaimer_acknowledged_at = timestamp))
        publishSession(accepted)
        // Existing best-effort snapshot refresh; acceptance must not depend on its network work.
        runCatching { repo.refreshVaultSoon(accepted) }
    }

    internal var settingsDraftGuard: SettingsDraftGuard? = null

    internal suspend fun saveSettingsFamilyName(family: String, name: String) {
        val owner = settingsOwnerKey(true)
        val account = settingsOwnerKey()
        fun checkOwner() {
            val current = (auth as? AuthState.LoggedIn)?.session ?: error("Settings owner retired")
            check(settingsOwnerKey(true) == owner && current.activeFamilyId == family && canManage(current) && !sessionEnding)
        }
        checkOwner(); check(!OfflineState.offline && name.length in 1..200 && name.isNotBlank())
        val receipt = repo.api.updateUnit(family, com.dossiermd.data.UnitUpdate(name = name))
        checkOwner(); check(receipt.id == family && receipt.name == name)
        val me = freshSettingsProfile(account)
        checkOwner(); check(me.units.find { it.id == family }?.name == name)
    }

    internal fun settingsOwnerKey(family: Boolean = false): String {
        val session = (auth as? AuthState.LoggedIn)?.session
        return "${session?.me?.id}:${repo.tokens.formEpoch.value}:${sessionEnding}:${if (family) session?.activeFamilyId else "account"}"
    }
    private suspend fun freshSettingsProfile(owner: String, confirmFeatureFlags: Boolean = false): com.dossiermd.data.Me =
        kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
            repeat(2) {
                check(settingsOwnerKey(confirmFeatureFlags) == owner && !sessionEnding)
                if (receiveProfile(confirmFeatureFlags) { repo.rawApi.me() }) {
                    check(settingsOwnerKey(confirmFeatureFlags) == owner && !sessionEnding)
                    return@withTimeout (auth as AuthState.LoggedIn).session.me
                }
                check(!confirmFeatureFlags) { "Feature policy not confirmed" }
            }
            error("Profile not confirmed")
        }
    internal suspend fun <T : Any> saveSettingsProfile(patch: com.dossiermd.data.ProfileUpdate, expected: T, field: (com.dossiermd.data.Me) -> T): T =
        kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
            val owner = settingsOwnerKey()
            check(!OfflineState.offline && !sessionEnding)
            val accepted = saveProfile(patch)
            check(owner == settingsOwnerKey() && !sessionEnding)
            val me = if (accepted) (auth as AuthState.LoggedIn).session.me else freshSettingsProfile(owner)
            check(field(me) == expected) { "Preference not confirmed" }
            expected
        }
    /** After a Settings rename: rename the self person in each family (see SelfRename.kt). */
    internal suspend fun renameSelfAfterProfile(name: String) {
        val session = (auth as? AuthState.LoggedIn)?.session ?: return
        renameSelfInFamilies(session.me.units.map { it.id }, name, { repo.api.members(it) }) { family, member, next ->
            val body = com.google.gson.JsonObject().apply { addProperty("display_name", next) }.toString()
                .toRequestBody("application/json; charset=utf-8".toMediaType())
            repo.api.updateMemberProfile(family, member, body)
        }
    }
    private val familySettingsMutex = Mutex()
    internal suspend fun <T : Any> saveFamilySetting(family: String, patch: com.dossiermd.data.UnitUpdate, expected: T, field: (com.dossiermd.data.UsageOut) -> T): T {
        val owner = settingsOwnerKey(true)
        fun current(): Session {
            val session = (auth as? AuthState.LoggedIn)?.session ?: error("Settings owner retired")
            check(owner == settingsOwnerKey(true) && session.activeFamilyId == family && canManage(session) && !sessionEnding)
            return session
        }
        return familySettingsMutex.withLock {
            current(); check(!OfflineState.offline)
            repo.api.updateUnit(family, patch)
            current()
            val usage = repo.rawApi.usage(family)
            val session = current()
            publishSession(session.copy(usage = usage))
            check(field(usage) == expected) { "Preference not confirmed" }
            expected
        }
    }
    // hidden_features replaces an account-wide list: a new family must wait for an old
    // dispatched PATCH before its fresh read. Retiring a queue only retires pending intents.
    // TWIN: web AuthProvider feature tail ↔ iOS MainViewModel feature transport queue.
    private val featureSettingsMutex = Mutex()
    private var featureQueueOwner: String? = null
    private var featureQueue: FeatureVisibilityQueue? = null
    internal suspend fun setFeatureVisibility(key: String, visible: Boolean): Boolean {
        val owner = settingsOwnerKey(true)
        if (featureQueueOwner != owner) {
            featureQueue?.retire()
            featureQueueOwner = owner
            featureQueue = FeatureVisibilityQueue(
                current = { settingsOwnerKey(true) == owner && !sessionEnding },
                allowed = { flag, _ ->
                    val session = (auth as? AuthState.LoggedIn)?.session
                    session != null && session.featureFlagsLive && !session.featureFlagsError && HIDEABLE_FEATURES.any { it.key == flag } && session.operatorFlag(flag)
                },
                read = { check(!OfflineState.offline); freshSettingsProfile(owner, confirmFeatureFlags = true).hidden_features },
                patch = { hidden ->
                    kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                        val accepted = receiveProfile(confirmFeatureFlags = true) { repo.api.updateProfile(com.dossiermd.data.ProfileUpdate(hidden_features = hidden)) }
                        check(settingsOwnerKey(true) == owner && !sessionEnding)
                        check(accepted) { "Feature policy not confirmed" }
                        (auth as AuthState.LoggedIn).session.me.hidden_features
                    }
                },
            )
        }
        val queue = checkNotNull(featureQueue)
        val caller = currentCoroutineContext()
        // The mounted control may disappear while PATCH is in flight. Its caller can retire
        // an unsent intent, but only the VM-owned bounded operation may release the FIFO.
        return viewModelScope.async {
            featureSettingsMutex.withLock { queue.set(key, visible) { caller.ensureActive() } }
        }.await()
    }
    internal suspend fun saveTheme(mode: ThemeMode): ThemeMode { repo.tokens.setThemeMode(mode.name); themeMode = mode; return mode }
    internal suspend fun saveAccent(value: com.dossiermd.ui.theme.Accent): com.dossiermd.ui.theme.Accent { repo.tokens.setAccent(value.name); accent = value; return value }
    internal suspend fun saveHighContrast(value: Boolean): Boolean { repo.tokens.setHighContrast(value); highContrast = value; return value }

    // Twins: web AuthProvider/FormatCard ↔ iOS MainViewModel. Capture BEFORE issuing every
    // profile request; an older full receipt cannot overwrite a newer save in memory or the vault.
    private var profileRequest = 0L
    private fun retireProfileReceipts() {
        profileRequest++
        // Also retire preference persistence already queued by a previously accepted receipt.
        repo.tokens.reserveFormatRevision(repo.tokens.displayGeneration())
    }
    suspend fun saveProfile(patch: com.dossiermd.data.ProfileUpdate): Boolean = receiveProfile { repo.api.updateProfile(patch) }
    suspend fun refreshProfile(): Boolean = receiveProfile { repo.rawApi.me() }
    private suspend fun receiveProfile(confirmFeatureFlags: Boolean = false, fetch: suspend () -> com.dossiermd.data.Me): Boolean {
        if (sessionEnding) return false
        val session = (auth as? AuthState.LoggedIn)?.session ?: return false
        val owner = session.me.id
        val family = session.activeFamilyId
        val generation = repo.tokens.displayGeneration()
        val revision = repo.tokens.currentFormatRevision()
        val request = ++profileRequest
        val me = fetch()
        fun current(): Boolean = !sessionEnding && request == profileRequest && me.id == owner &&
            repo.tokens.displayGeneration() == generation &&
            (!confirmFeatureFlags || (auth as? AuthState.LoggedIn)?.session?.activeFamilyId == family)
        currentCoroutineContext().ensureActive()
        if (!current()) return false
        if (confirmFeatureFlags && me.units.none { it.id == family }) {
            applyProfileUpdate(me, generation, revision)
            return false
        }
        // TWIN: iOS MainViewModel / web AuthProvider feature FIFO. Publish the profile and
        // its fresh target-family policy together, so invalidation cannot unmount the chooser.
        val featurePolicy = if (confirmFeatureFlags) {
            try { family to repo.rawApi.featureFlags(family) }
            catch (failure: Exception) {
                if (current()) applyProfileUpdate(me, generation, revision, featurePolicyFailure = failure)
                throw failure
            }
        } else null
        currentCoroutineContext().ensureActive()
        if (!current()) return false
        return applyProfileUpdate(me, generation, revision, featurePolicy)
    }
    internal fun applyProfileUpdate(
        me: com.dossiermd.data.Me, generation: Long, revision: Long,
        featurePolicy: Pair<String, Map<String, Boolean>>? = null,
        featurePolicyFailure: Exception? = null,
    ): Boolean {
        if (sessionEnding) return false
        val session = (auth as? AuthState.LoggedIn)?.session ?: return false
        if (session.me.id != me.id || (featurePolicy != null && featurePolicy.first != session.activeFamilyId)) return false
        val accepted = repo.tokens.withDisplayGeneration(generation, revision) {
            stopRecovery(preserveSnapshot = true)
            repo.invalidateFeatureFlags()
            // An ordinary profile receipt revalidates in place. Visibility or
            // membership changes still retire the old scope. Twin: iOS receiveProfile.
            val role = me.units.firstOrNull { it.id == session.activeFamilyId }?.role ?: "member"
            val sameScope = session.me.hidden_features.toSet() == me.hidden_features.toSet() &&
                me.units.any { it.id == session.activeFamilyId } && role == session.role
            val retain = sameScope && session.flagResolution == com.dossiermd.data.FlagResolution.RESOLVED &&
                (featurePolicyFailure as? retrofit2.HttpException)?.code() != 404
            publishSession(session.copy(me = me, featureFlags = featurePolicy?.second ?: if (retain) session.featureFlags else emptyMap(),
                featureFlagsLive = featurePolicy != null || (retain && session.featureFlagsLive),
                featureFlagsError = featurePolicy == null && retain && (featurePolicyFailure != null || session.featureFlagsError),
                flagResolution = if (featurePolicy != null || retain) com.dossiermd.data.FlagResolution.RESOLVED
                    else if (featurePolicyFailure != null) com.dossiermd.data.FlagResolution.ERROR else com.dossiermd.data.FlagResolution.PENDING,
                role = role))
        }
        if (accepted && featurePolicy == null) requestRecovery()
        return accepted
    }

    /** Re-fetch /me (+ flags) and update the live session — e.g. after a profile edit. */
    fun reloadSession() {
        reloadAsked = true
        if (leaveSessionFamilyId != null) refreshAfterLeave() else requestRecovery()
    }

    /** Adopt the session for a family switch that changes [Session.activeFamilyId]: a
     *  whole-family erase reprovisions the caller a fresh, empty personal unit
     *  (`FamilyEraseOut.new_family_id`). Ordinary reconnects deliberately only ever
     *  adopt a fresh read whose `activeFamilyId` still matches the session the loop started from
     *  (a same-family reconnect); that guard means it would NEVER adopt a session whose family
     *  just changed underneath it. This unconditionally installs the fresh read instead. */
    suspend fun adoptErasedFamilySession() {
        val epoch = reminderLifecycleEpoch
        val identity = repo.tokens.reminderAdoptionIdentity()
        fun current() = !sessionEnding && epoch == reminderLifecycleEpoch &&
            identity == repo.tokens.reminderAdoptionIdentity()
        var attempt = 1
        while (true) {
            if (leaveSessionFamilyId != null) {
                // A pending leave's refresh also adopts a changed family, and retries. Start it afresh, so
                // it reads after the erase; two reads at once would end each other. The caller waits one
                // read's time at most, and the refresh goes on behind it.
                pauseLeaveRecovery()
                refreshAfterLeave()
                withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) { leaveSessionJob?.join() }
                return
            }
            stopRecovery()
            val fresh = try {
                repo.loadSession()
            } catch (ended: CancellationException) {
                // A profile answer or another session read ended this one. Recovery never adopts a
                // changed family, so read again, or the app stays on the deleted one.
                currentCoroutineContext().ensureActive()
                if (!current() || attempt == 3) throw ended
                attempt += 1
                continue
            }
            currentCoroutineContext().ensureActive()
            if (current()) adoptReminderSession(fresh)
            return
        }
    }

    /** Recover an accepted leave through the normal guarded /me read, never another leave POST.
     *  Owned here so closing the source form or changing families cannot cancel the recovery. */
    internal fun refreshAfterLeave() {
        // Only source/destination IDs survive acknowledgement; never keep a dismissed recovery phrase.
        val familyId = acceptedLeave?.familyId ?: leaveSessionFamilyId ?: return
        val userId = (auth as? AuthState.LoggedIn)?.session?.me?.id ?: return
        if (sessionEnding) return
        if (acceptedLeave?.let { it.userId != userId } == true) { clearLeaveRecovery(); return }
        if (leaveSessionRefreshing && leaveSessionFamilyId == familyId) return
        leaveSessionFamilyId = familyId // This is the pending-adoption flag, including while locked.
        leaveSessionDestinationFamilyId = acceptedLeave?.result?.let { it.copy_family_id ?: it.new_family_id }
            ?: leaveSessionDestinationFamilyId
        acceptedLeave?.let { leaveSessionUnconfirmed = it.unconfirmed }
        val unconfirmed = leaveSessionUnconfirmed
        val preferredFamilyId = leaveSessionDestinationFamilyId
        if (locked) return
        leaveSessionJob?.cancel()
        val epoch = ++leaveSessionEpoch
        stopRecovery()
        leaveSessionRefreshing = true
        leaveSessionRefreshFailed = false
        fun current() = leaveSessionEpoch == epoch && leaveSessionFamilyId == familyId && !locked && !sessionEnding &&
            (auth as? AuthState.LoggedIn)?.session?.me?.id == userId
        leaveSessionJob = viewModelScope.launch {
            var adopted = false
            try {
                currentCoroutineContext().ensureActive()
                if (!current()) return@launch
                val leavesActive = (auth as? AuthState.LoggedIn)?.session?.activeFamilyId == familyId
                if (leavesActive && !unconfirmed) {
                    runCatching { com.dossiermd.widget.clearWidgets(getApplication()) }
                }
                currentCoroutineContext().ensureActive()
                repeat(3) { attempt ->
                    if (attempt > 0) kotlinx.coroutines.delay(OfflinePolicy.RECOVERY_RETRY_INITIAL_MS * (1L shl (attempt - 1)))
                    // The ordinary recovery attempt mints access after an offline unlock and
                    // reads /me through membership-scoped cleanup. Only adoption differs here:
                    // a leave may change families, and dismissal/backgrounding cannot cancel it.
                    val fresh = try {
                        readRecoverySession(OfflinePolicy.READ_DEADLINE_MS, ::current, preferredFamilyId)
                    } catch (cancelled: CancellationException) {
                        // Another session read ended this one, as in requestRecovery: read again, so
                        // the refresh never stops without an answer or its Retry.
                        null
                    }
                    currentCoroutineContext().ensureActive()
                    if (!current()) return@launch
                    if (fresh != null && fresh.me.id == userId) {
                        // A lost answer: the family may still be theirs, so only now is this known.
                        if (leavesActive && unconfirmed && fresh.me.units.none { it.id == familyId }) {
                            runCatching { com.dossiermd.widget.clearWidgets(getApplication()) }
                        }
                        repo.applySessionPrefs(fresh.me)
                        repo.persistDisplayPrefs(fresh.me)
                        // Persistence is best-effort and can swallow cancellation. Teardown
                        // leaves current()'s identity intact, so fence all later publication.
                        currentCoroutineContext().ensureActive()
                        if (!current()) return@launch
                        if (!adoptReminderSession(fresh)) return@launch
                        repo.refreshVaultSoon(fresh)
                        OfflineState.markReachable()
                        adopted = true
                        return@launch
                    }
                }
                leaveSessionRefreshFailed = true
            } finally {
                if (leaveSessionEpoch == epoch) {
                    leaveSessionRefreshing = false
                    leaveSessionJob = null
                    if (adopted) { leaveSessionFamilyId = null; leaveSessionDestinationFamilyId = null }
                }
            }
        }
    }

    /** TWIN: iOS clearLeaveRecovery. Clear secrets before any session wipe or decoy publication. */
    private fun clearLeaveRecovery() {
        securityWritesScope = null
        clearReportScheduleWrites()
        clearApiKeyCreateWrites()
        ++leaveSessionEpoch
        leaveSessionJob?.cancel()
        leaveSessionJob = null
        leaveSessionFamilyId = null
        leaveSessionDestinationFamilyId = null
        leaveSessionRefreshing = false
        leaveSessionRefreshFailed = false
        acceptedLeave = null
    }

    private fun pauseLeaveRecovery() {
        if (leaveSessionFamilyId == null) return
        ++leaveSessionEpoch
        leaveSessionJob?.cancel()
        leaveSessionJob = null
        leaveSessionRefreshing = false
        leaveSessionRefreshFailed = true
    }

    internal fun acceptLeave(accepted: AcceptedLeave) {
        if (sessionEnding || (auth as? AuthState.LoggedIn)?.session?.me?.id != accepted.userId) return
        acceptedLeave = accepted
        if (!accepted.unconfirmed) refreshAfterLeave() // Else when the notice is dismissed.
    }

    /**
     * Patch the home-screen widgets and the watch with the latest readings.
     *
     * Called when a `measurements` realtime event lands and when the app comes to the foreground.
     * Background sync is bounded by WorkManager's 15-minute periodic floor, so this is the only
     * path that gets a fresh CGM value onto a wrist in seconds — and it costs two API calls, not
     * the seven a full snapshot rebuild makes.
     */
    private var glanceRefresh: Job? = null

    fun refreshGlanceSurfaces(debounceMs: Long = 0L) {
        val session = (auth as? AuthState.LoggedIn)?.session ?: return
        // Trailing edge, one job: a burst of events collapses into one refresh AFTER the burst,
        // so the surfaces still show the newest reading — which a leading-edge throttle would
        // not. Cancelling the pending job is what makes the coalescing work; a foreground call
        // passes 0 and therefore also pre-empts any SSE wait in flight, which is what the user
        // is looking at anyway.
        glanceRefresh?.cancel()
        glanceRefresh = viewModelScope.launch {
            // A sign-out ends it, wait included: a late publish would put these readings back on
            // the widgets and the watch.
            runCatching {
                repo.tokens.duringLogin {
                    if (debounceMs > 0) kotlinx.coroutines.delay(debounceMs)
                    com.dossiermd.widget.refreshMeasurements(getApplication(), repo, session)
                }
            }
        }
    }

    /**
     * The shell's foreground network work: the vault sweep and the widgets' readings refresh.
     *
     * Neither starts while the app knows it is offline ([OfflineState.shortCircuit]). The sweep
     * would spend its fetches on sockets that go nowhere, and the widget refresh reads over
     * `rawApi`, which never answers from the vault, so offline it could only fail. The return is
     * covered without them: recovery's success branch sweeps the vault ([requestRecovery]), and
     * the widgets freshen on the next foreground, the next `measurements` event and their own
     * background refresh.
     */
    fun refreshOnForeground(session: Session) {
        if (OfflineState.shortCircuit) return
        repo.refreshVaultSoon(session)
        refreshGlanceSurfaces()
        refreshOutwardPending(session)
    }

    private var outwardPending: Job? = null

    /**
     * ADR-0061: a device-held family's scheduled reports and emergency copies are sealed
     * on a signed-in device. On foreground (and after an unlock) prepare what `/outward/pending`
     * lists, one item at a time, over `rawApi` (never the vault). Never while locked or offline,
     * never prompts, and nothing is queued: what fails waits for the next foreground.
     */
    fun refreshOutwardPending(session: Session? = (auth as? AuthState.LoggedIn)?.session) {
        val fid = session?.activeFamilyId ?: return
        if (locked || OfflineState.shortCircuit || outwardPending?.isActive == true) return
        if (!com.dossiermd.data.OutwardShares.sealsOnDevice(fid)) return
        outwardPending = viewModelScope.launch {
            runCatching {
                com.dossiermd.data.OutwardShares.processPending(repo.rawApi, fid,
                    com.dossiermd.data.OutwardShares.GrantOwner(session.me.id, session.me.email), repo.activeBaseUrl, getApplication())
            }
        }
    }

    /** After an OFFLINE unlock we hold only the refresh token (no access token could be
     *  minted — see repo.refreshAccess). Retry on each foreground; once the network is back
     *  this flips the app from vault reads to live data. No-op when the access token exists. */
    fun refreshAccessIfMissing() {
        if (OfflineState.offline) requestRecovery()
        else viewModelScope.launch {
            if (repo.tokens.credentialState() is com.dossiermd.data.CredentialLoadState.RefreshOnly) requestRecovery()
        }
    }

    /** Persist an onboarding step ("done"/"skipped") — synced via PATCH /me (which MERGES, so it
     *  never wipes other steps) — then refresh the live session so it reflects immediately. Other
     *  devices update via the `profile` realtime event. Used by the welcome wizard + PageSetup. */
    fun markOnboarding(key: String, value: String) {
        viewModelScope.launch {
            runCatching { repo.markOnboarding(key, value) }
            reloadSession()
        }
    }

    // --- Biometric app-lock control ---

    /** Decrypt the sealed refresh token behind a biometric prompt, then restore the
     *  session. Used both at cold start (lock armed) and after an idle re-lock. */
    fun unlock(activity: FragmentActivity) {
        if (unlocking) return
        unlocking = true
        val attempt = unlockLifecycle.epoch
        lockError = null
        viewModelScope.launch {
            if (!unlockLifecycle.isCurrent(attempt)) return@launch
            val proof = runCatching { repo.tokens.beginUnlock() }.getOrNull()
            val blob = proof?.payload
            if (!unlockLifecycle.isCurrent(attempt)) return@launch
            if (proof == null || blob == null) {
                lockError = repo.tokens.credentialFailureMessage()
                unlocking = false
                return@launch
            }
            val cipher = try {
                AppLock.decryptCipher(AppLock.ivOf(blob))
            } catch (e: Exception) {
                if (AppLock.isKeyInvalidated(e)) {
                    // Re-enrolled biometrics permanently voided the key — the sealed token can
                    // never be decrypted again, so a password sign-in is the only way back.
                    lockError = "Your device biometrics changed. Please sign in again."
                } else {
                    // ANY other Keystore error (it swallows failures into "key missing") may be
                    // transient — e.g. the Keystore isn't ready yet just after boot. Don't burn
                    // the session and the offline vault over one bad read; let the user retry.
                    lockError = "Couldn't access the secure key. Please try again."
                }
                unlocking = false
                return@launch
            }
            // Showing a BiometricPrompt while the activity isn't RESUMED throws — if that
            // happens (e.g. the auto-prompt fires a hair too early) we must clear `unlocking`,
            // otherwise the Unlock button stays disabled and no prompt can ever be shown again.
            try {
                AppLock.authenticate(
                    activity = activity,
                    cipher = cipher,
                    title = "Unlock DossierMD",
                    subtitle = "Use your fingerprint or face to continue",
                    negativeText = "Use password",
                    onSuccess = { authed ->
                        val opening = onUnlocked(authed, blob, attempt, proof)
                        // A v1 blob must gain its held sealer before its first refresh. Offer the
                        // migration even when no offline snapshot could open the app.
                        if (!AppLock.isV2(blob)) {
                            viewModelScope.launch {
                                opening.join()
                                if (unlockLifecycle.isCurrent(attempt) && repo.tokens.refreshOwner() != null)
                                    migrateBiometricLock(activity, blob, attempt)
                            }
                        }
                    },
                    onError = { code, msg ->
                        if (!unlockLifecycle.isCurrent(attempt)) return@authenticate
                        // Negative button / cancel: stay locked (the lock screen offers a
                        // password sign-in). Other terminal errors: surface the message.
                        if (code != BiometricPrompt.ERROR_NEGATIVE_BUTTON &&
                            code != BiometricPrompt.ERROR_USER_CANCELED &&
                            code != BiometricPrompt.ERROR_CANCELED
                        ) {
                            lockError = msg.toString()
                        }
                        unlocking = false
                    },
                    onFailed = { /* a single bad read; the system prompt stays open to retry */ },
                )
            } catch (e: Exception) {
                lockError = "Tap Unlock to use your fingerprint or face."
                unlocking = false
            }
        }
    }

    private fun onUnlocked(authedCipher: javax.crypto.Cipher, blob: String, attempt: Long, proof: com.dossiermd.data.TokenStore.UnlockProof): Job =
        viewModelScope.launch {
            unlockJob = coroutineContext[Job]
            if (!unlockLifecycle.isCurrent(attempt)) return@launch
            // A v2 blob also gives back its data key, which TokenStore holds so every rotation
            // while unlocked re-seals the blob with no prompt.
            val opened = runCatching {
                if (AppLock.isV2(blob)) AppLock.openV2(authedCipher, blob).let { String(it.refresh) to it.dataKey }
                else String(AppLock.open(authedCipher, blob)) to null
            }.getOrNull()
            val refresh = opened?.first
            val dataKey = opened?.second
            if (refresh == null || !unlockLifecycle.isCurrent(attempt)) {
                dataKey?.fill(0)
                unlocking = false
                return@launch
            }
            try {
                repo.tokens.unlockCredentials(refresh, proof, biometricKey = dataKey)
            } catch (_: Exception) {
                lockError = "Unlock failed, please try again."
                unlocking = false
                return@launch
            } finally { dataKey?.fill(0) }
            finishUnlock(attempt) { lockError = it }
        }

    /**
     * Move a v1 biometric blob to the v2 envelope, straight after the v1 unlock that opened the
     * app. The Keystore key allows one operation per prompt and the unlock's was a DECRYPT, so
     * wrapping the new data key costs one more prompt, once. "Not now" (or any error) preserves
     * the v1 predecessor and sends no refresh; an available vault may open offline. It is offered
     * again at the next unlock. [activity] is used
     * for this prompt only, as the unlock's own prompt uses it.
     */
    private suspend fun migrateBiometricLock(activity: FragmentActivity, v1Blob: String, attempt: Long) {
        val cipher = try {
            withContext(Dispatchers.IO) { AppLock.encryptCipher() }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return
        }
        try {
            AppLock.authenticate(
                activity = activity,
                cipher = cipher,
                title = "Keep biometric unlock working",
                subtitle = "Confirm once more to finish updating the app lock",
                negativeText = "Not now",
                onSuccess = { authed ->
                    viewModelScope.launch {
                        if (!unlockLifecycle.isCurrent(attempt)) return@launch
                        unlockJob = coroutineContext[Job]
                        val owner = repo.tokens.refreshOwner() ?: return@launch
                        val r = repo.tokens.credentialsToSeal(owner) ?: return@launch
                        val sealed = runCatching {
                            withContext(Dispatchers.Default) { AppLock.sealV2(authed, r.toByteArray()) }
                        }.getOrNull() ?: return@launch
                        try {
                            // Re-seals the CURRENT token under the new key and holds it.
                            val upgraded = runCatching { repo.tokens.upgradeBiometricBlob(v1Blob, sealed.blob, sealed.dataKey) }.getOrDefault(false)
                            if (upgraded && unlockLifecycle.isCurrent(attempt)) finishUnlock(attempt) { lockError = it }
                        } finally {
                            sealed.dataKey.fill(0) // TokenStore keeps its own copy
                        }
                    }
                },
                onError = { _, _ -> /* "Not now" or an error: stays v1, offered at the next unlock */ },
                onFailed = { /* a single bad read; the system prompt stays open to retry */ },
            )
        } catch (_: Exception) {
            // The activity was not RESUMED: offered again at the next unlock.
        }
    }

    /**
     * The tail BOTH unlock paths share once the sealed refresh token is back in memory — mint an
     * access token, restore the session, open the app. [setError] writes the caller's own error
     * channel ([lockError] for biometric, [pinError] for PIN).
     *
     * Two rules hold here, and they are the whole point of this function:
     *  1. **It never waits on the network longer than [OfflinePolicy.SESSION_DEADLINE_MS].** The
     *     old path ran five sequential requests with no ceiling, so a hospital network that
     *     associates but never routes froze the lock screen for minutes.
     *  2. **Only an explicit server rejection signs anyone out.** [fallbackToLogin] destroys the
     *     offline vault and the queued offline writes, which is the last thing a user with no
     *     signal needs — and they couldn't sign back in anyway.
     */
    // Internal so the regression can invoke a retired tail before it attempts any refresh.
    internal suspend fun finishUnlock(attempt: Long, setError: (String?) -> Unit) {
        if (!unlockLifecycle.isCurrent(attempt)) return
        val wasWarm = auth is AuthState.LoggedIn
        val outcome = repo.refreshAccess()
        if (!unlockLifecycle.isCurrent(attempt)) return
        if (outcome == RefreshOutcome.EXPIRED || outcome == RefreshOutcome.REJECTED) return
        if (outcome == RefreshOutcome.SIGN_IN_REQUIRED) { showRefreshSignIn(); return }
        // TWIN: iOS finishUnlock. Check the store, never infer refusal from a nullable token.
        suspend fun credentialsUsable(): Boolean = when (repo.tokens.credentialState()) {
            is com.dossiermd.data.CredentialLoadState.Absent -> {
                setError(SESSION_EXPIRED)
                fallbackToLogin()
                unlocking = false
                false
            }
            is com.dossiermd.data.CredentialLoadState.Unavailable,
            is com.dossiermd.data.CredentialLoadState.Locked -> {
                setError(repo.tokens.credentialFailureMessage())
                unlocking = false
                false
            }
            else -> true
        }
        if (!credentialsUsable()) return
        // A warm re-lock (idle timeout) still holds the session — nothing to fetch.
        if (auth !is AuthState.LoggedIn) {
            // When the token mint already failed for network reasons, skip the session fetch
            // entirely: it would only stall again, and an unauthenticated /me answers 401 —
            // which would read as a rejection and sign the user out.
            val live = if (outcome == RefreshOutcome.OK) {
                runCatching {
                    withTimeoutOrNull(OfflinePolicy.SESSION_DEADLINE_MS) { repo.loadSession() }
                }
            } else {
                null
            }
            if (!unlockLifecycle.isCurrent(attempt)) return
            val session = live?.getOrNull()
            when {
                session != null -> {
                    OfflineState.markOnline()
                    onSessionRestored(session)
                }
                else -> {
                    if (!credentialsUsable()) return
                    // TWIN: iOS finishUnlock; an answered policy refusal is not an outage.
                    if ((live?.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404) {
                        setError(CANNOT_CHECK_AVAILABILITY)
                        unlocking = false
                        return
                    }
                    val offline = runCatching { repo.loadSessionOffline() }.getOrNull()
                    if (!unlockLifecycle.isCurrent(attempt)) return
                    if (offline == null) {
                        setError(CANNOT_REACH)
                        unlocking = false
                        return
                    }
                    onSessionRestored(offline)
                    // Swap to live data as soon as the network answers, so a slow-but-working
                    // connection isn't stranded on the snapshot until the next foreground.
                    reloadSessionWhenReachable()
                }
            }
        }
        if (!unlockLifecycle.isCurrent(attempt)) return
        if (backgroundedAt?.let { com.dossiermd.widget.appLockDeadline(it, lockTimeoutMinutes)
                .isDue(com.dossiermd.data.lockClock(getApplication())) } == true) {
            lockNow()
            updateWidgetLockDeadline(null)
            return
        }
        val heldSession = (auth as? AuthState.LoggedIn)?.session
        // TWIN: iOS finishUnlock. A final-read failure leaves the lock's own retry usable;
        // an obsolete unlock must not change a newer attempt's error or busy state.
        if (wasWarm && heldSession != null && !adoptReminderSession(heldSession) { message ->
                if (unlockLifecycle.isCurrent(attempt)) {
                    setError(message)
                    unlocking = false
                }
            }) return
        if (!unlockLifecycle.isCurrent(attempt)) return
        // The lock sealed the vault's read cache; the unlocked app may cache again.
        repo.unsealOfflineVaultPlaintext()
        locked = false
        if (wasWarm) OfflineState.refreshAfterUnlock()
        updateWidgetLockDeadline(null)
        setError(null)
        unlocking = false
        // Keys are usable again: a replay that stopped on a 428 for them runs now.
        repo.onVaultUnlocked()
        refreshOutwardPending()
        // A warm unlock can skip /me only when no accepted leave awaits adoption.
        if (leaveSessionFamilyId != null) refreshAfterLeave() else refreshAccessIfMissing()
    }

    // TWIN: iOS credentialsForLockSetup. Both setup paths distinguish unreadable from absent,
    // including a read failure after the biometric prompt or while collecting the seal payload.
    private suspend fun credentialsForLockSetup(onError: (String) -> Unit): Pair<com.dossiermd.data.TokenStore.RefreshOwner, String>? {
        val state = repo.tokens.credentialState()
        val owner = when (state) {
            is com.dossiermd.data.CredentialLoadState.Present -> state.owner
            is com.dossiermd.data.CredentialLoadState.RefreshOnly -> state.owner
            else -> {
                onError(if (state is com.dossiermd.data.CredentialLoadState.Absent) "No active session to protect." else repo.tokens.credentialFailureMessage())
                return null
            }
        }
        val plaintext = repo.tokens.credentialsToSeal(owner)
        if (plaintext == null) {
            onError(if (repo.tokens.credentialState() is com.dossiermd.data.CredentialLoadState.Absent) "No active session to protect." else repo.tokens.credentialFailureMessage())
            return null
        }
        return owner to plaintext
    }

    /** Turn on biometric unlock: seal the current refresh token behind the Keystore key. */
    fun enableBiometric(activity: FragmentActivity) {
        lockError = null
        viewModelScope.launch {
            if (AppLock.capability(getApplication()) != AppLock.Capability.AVAILABLE) {
                lockError = "Set up fingerprint or face unlock in your device settings first."
                return@launch
            }
            when (repo.tokens.credentialState()) {
                is com.dossiermd.data.CredentialLoadState.Present,
                is com.dossiermd.data.CredentialLoadState.RefreshOnly -> Unit
                is com.dossiermd.data.CredentialLoadState.Absent -> {
                    lockError = "No active session to protect."
                    return@launch
                }
                else -> {
                    lockError = repo.tokens.credentialFailureMessage()
                    return@launch
                }
            }
            val cipher = try {
                AppLock.encryptCipher()
            } catch (e: Exception) {
                lockError = "Couldn't create a secure key on this device."
                return@launch
            }
            AppLock.authenticate(
                activity = activity,
                cipher = cipher,
                title = "Enable biometric unlock",
                subtitle = "Confirm it's you to protect your session",
                negativeText = "Cancel",
                onSuccess = { authed ->
                    viewModelScope.launch {
                        // Read the FRESHEST tokens here, just before sealing — a background
                        // refresh while the prompt was open may have rotated them on disk.
                        val (owner, r) = credentialsForLockSetup { lockError = it } ?: return@launch
                        // v2: the Keystore key wraps a data key, which TokenStore holds so every
                        // rotation re-seals with no prompt.
                        val sealed = runCatching { AppLock.sealV2(authed, r.toByteArray()) }.getOrNull()
                        if (sealed == null) {
                            lockError = "Couldn't secure your session."
                            return@launch
                        }
                        try {
                            repo.tokens.enableBiometric(sealed.blob, sealed.dataKey, owner, r)
                            com.dossiermd.security.VaultCustody.deleteHardwareBackgroundWrap(getApplication())
                        } catch (_: Exception) {
                            lockError = "Couldn't secure your session."
                            return@launch
                        } finally {
                            sealed.dataKey.fill(0) // TokenStore keeps its own copy
                        }
                        biometricEnabled = true
                        pinLockEnabled = false // mutually exclusive; enableBiometric cleared it
                        runCatching { Reminders.clearShadeForAppLock(getApplication()) }
                        biometricCapability = AppLock.Capability.AVAILABLE
                        reconcileWidgetLockPolicy()
                    }
                },
                onError = { code, msg ->
                    if (code != BiometricPrompt.ERROR_NEGATIVE_BUTTON &&
                        code != BiometricPrompt.ERROR_USER_CANCELED &&
                        code != BiometricPrompt.ERROR_CANCELED
                    ) {
                        lockError = msg.toString()
                    }
                },
                onFailed = {},
            )
        }
    }

    fun disableBiometric() {
        lockError = null
        viewModelScope.launch {
            val ok = runCatching { repo.tokens.disableBiometric() }.getOrDefault(false)
            if (ok) {
                biometricEnabled = false
                reconcileWidgetLockPolicy()
            } else {
                // No live tokens to restore (would strand the account) — keep the lock on.
                lockError = "Couldn't turn off app lock right now. Try again after unlocking."
            }
        }
    }

    // --- PIN app-lock (with duress) control ---

    /** Turn on the PIN lock. [duressPin] (optional) opens a logged-out decoy; when null a filler
     *  blob is stored so the on-disk artifacts don't reveal whether duress is armed. */
    fun enablePinLock(realPin: String, duressPin: String?) {
        pinError = null
        viewModelScope.launch {
            if (realPin.length < com.dossiermd.data.PIN_MIN_DIGITS) {
                pinError = "Choose a PIN of at least ${com.dossiermd.data.PIN_MIN_DIGITS} digits."
                return@launch
            }
            if (!duressPin.isNullOrEmpty() && duressPin == realPin) {
                pinError = "The duress PIN must be different from your real PIN."
                return@launch
            }
            val (owner, r) = credentialsForLockSetup { pinError = it } ?: return@launch
            // PBKDF2 (210k iterations) is CPU-heavy — keep it off the main thread.
            val realSealed = runCatching {
                withContext(Dispatchers.Default) { PinLock.seal(realPin, r.toByteArray()) }
            }.getOrNull()
            if (realSealed == null) {
                pinError = "Couldn't secure your session."
                return@launch
            }
            val duressSealed = withContext(Dispatchers.Default) {
                if (!duressPin.isNullOrEmpty()) PinLock.sealDuress(duressPin) else PinLock.sealFillerDuress()
            }
            try {
                repo.tokens.enablePinLock(realSealed, duressSealed, realPin, owner, r)
                com.dossiermd.security.VaultCustody.deleteHardwareBackgroundWrap(getApplication())
            } catch (_: Exception) {
                pinError = "Couldn't secure your session."
                return@launch
            }
            com.dossiermd.data.PinAttemptStore(getApplication<Application>()).reset() // a new PIN starts with free attempts
            pinLockEnabled = true
            biometricEnabled = false // mutually exclusive (enablePinLock cleared the biometric key)
            runCatching { Reminders.clearShadeForAppLock(getApplication()) }
            reconcileWidgetLockPolicy()
        }
    }

    fun disablePinLock() {
        pinError = null
        viewModelScope.launch {
            val ok = runCatching { repo.tokens.disablePinLock() }.getOrDefault(false)
            if (ok) {
                pinLockEnabled = false
                reconcileWidgetLockPolicy()
            }
            else pinError = "Couldn't turn off the PIN lock right now. Try again after unlocking."
        }
    }

    /** Verify a typed PIN and either restore the real session, open the empty decoy (duress), or
     *  report a wrong PIN. Classification is trial decryption in [PinLock] — no stored PIN hash. */
    fun unlockWithPin(pin: String) {
        if (unlocking) return
        unlocking = true
        val attempt = unlockLifecycle.epoch
        pinError = null
        viewModelScope.launch {
            unlockJob = coroutineContext[Job]
            if (!unlockLifecycle.isCurrent(attempt)) return@launch
            val proof = runCatching { repo.tokens.beginUnlock() }.getOrNull()
            val realBlob = proof?.payload
            val duressBlob = proof?.duressSeal
            if (!unlockLifecycle.isCurrent(attempt)) return@launch
            if (proof == null || realBlob == null || duressBlob == null) {
                pinError = repo.tokens.credentialFailureMessage()
                unlocking = false
                return@launch
            }
            val attempts = com.dossiermd.data.PinAttemptStore(getApplication<Application>())
            attempts.waitSeconds(System.currentTimeMillis()).takeIf { it > 0 }?.let {
                pinError = com.dossiermd.data.pinWaitMessage(it)
                unlocking = false
                return@launch
            }
            // PBKDF2 trial-decryption is CPU-heavy — keep it off the main thread so the lock
            // screen doesn't freeze (and repeated wrong attempts can't trip an ANR).
            val (result, payload) = withContext(Dispatchers.Default) {
                PinLock.classify(pin, realBlob, duressBlob)
            }
            if (!unlockLifecycle.isCurrent(attempt)) { payload?.fill(0); return@launch }
            if (result == PinLock.Result.WRONG) {
                val wait = attempts.recordFailure(System.currentTimeMillis())
                pinError = if (wait > 0) com.dossiermd.data.pinWaitMessage(wait) else "Incorrect PIN."
                unlocking = false
                return@launch
            }
            attempts.reset()
            when (result) {
                PinLock.Result.WRONG -> Unit
                // Never cut short: a decoy that was only half cleared would show the real account.
                PinLock.Result.DURESS -> withContext(NonCancellable) {
                    clearLeaveRecovery()
                    unlockLifecycle.lock()
                    sessionEnding = true
                    stopRecovery()
                    // As at a sign-out, or they would run on under whoever signs in next. A real
                    // unlock schedules them again.
                    runCatching { Reminders.cancelHealthSync(getApplication()) }
                    runCatching { Reminders.cancelCgmSync(getApplication()) }
                    runCatching { Reminders.cancelScreenTimeSync(getApplication()) }
                    // Empty state: show the logged-out app. The real refresh stays sealed on disk,
                    // so the real PIN still recovers the account (relaunch → PIN screen). Nothing
                    // signals a decoy — indistinguishable by design.
                    awaitReminderTeardown()
                    repo.tokens.reminderPublication.acknowledgeLockedRestore()
                    repo.tokens.clearMemory(sessionEnding = true)
                    com.dossiermd.security.VaultCustody.lockInMemory()
                    // Wipe cached widget data so home-screen widgets can't keep showing real data.
                    runCatching { com.dossiermd.widget.clearWidgets(getApplication()) }
                    // Same class of plaintext, same DataStore: the pushed-glucose buffer holds up
                    // to 60 {time, mg/dL} pairs, and the live service would otherwise keep an
                    // ongoing "keeping your glucose up to date" notification on a decoyed phone —
                    // which is exactly the tell this flow is designed not to have.
                    runCatching { CgmLiveService.stop(getApplication()) }
                    runCatching { repo.tokens.clearCgmBroadcastTarget() }
                    // The decoy must hold NO offline snapshot of the real account — destroy the
                    // vault, the write queue and the Keystore key (it
                    // re-syncs after a real unlock).
                    runCatching { repo.wipeOfflineVault() }
                    // Duress is the ONE session end that must not call TokenStore.clear() — that
                    // would destroy the sealed real refresh and the decoy would stop being
                    // recoverable. So the device-local plaintext that clear() normally takes with
                    // it (the workout draft and `pending_track`, the full coordinate list of a run
                    // that begins and ends at the user's home) is skipped BY CONSTRUCTION unless
                    // it is wiped here too, along with the GPS recorder still writing it.
                    // The IO hop belongs HERE and nowhere else. `clearAll` now unlinks the cache
                    // directories holding decrypted documents, meal photos and the portable
                    // archive, and this is its one caller on the main thread (`viewModelScope` is
                    // `Dispatchers.Main.immediate`). The other two callers reach it from inside
                    // `TokenStore.clearValue()`, where wanting an IO thread would deadlock against
                    // `sessionMutationLock` — so the function itself must stay blocking.
                    runCatching { withContext(Dispatchers.IO) { LocalPhi.clearAll(getApplication()) } }
                    // Last, and only once every foreground service above has stopped: a foreground
                    // notification cannot be cancelled while its service is foregrounded. The shade
                    // is on none of the three teardown lists, so the decoy used to open as a
                    // convincing fresh install while "Take Levothyroxine · Maya · 08:00" — with a
                    // live "✓ Taken" — sat above it. That leaks exactly what the decoy hides, and
                    // is itself the tell that the app was decoyed.
                    awaitReminderTeardown()
                    // Where a notification, the add button or a connector left off belongs to the
                    // real account: the decoy must not open it.
                    PendingNav.route = null
                    PendingDose.clear()
                    PendingAdd.target = null
                    WelcomeWizard.close()
                    PendingOAuth.clear()
                    locked = false
                    pinError = null
                    unlocking = false
                    invalidateUploadPresentation()
                    dropImport()
                    forgetDoseLog()
                    clearSyncState()
                    clearAccountFormatState()
                    auth = AuthState.LoggedOut
                }
                PinLock.Result.REAL -> {
                    val plaintext = payload?.let { String(it) }
                    if (plaintext == null) {
                        pinError = "Unlock failed, please try again."
                        unlocking = false
                        return@launch
                    }
                    try {
                        // TWIN: iOS REAL branch. Hold the verified PIN before the first refresh.
                        repo.tokens.unlockCredentials(plaintext, proof, pin = pin)
                    } catch (_: Exception) {
                        pinError = "Unlock failed, please try again."
                        unlocking = false
                        return@launch
                    }
                    if (!unlockLifecycle.isCurrent(attempt)) return@launch
                    finishUnlock(attempt) { pinError = it }
                }
            }
        }
    }

    fun setLockTimeout(minutes: Int) {
        lockTimeoutMinutes = minutes
        reconcileWidgetLockPolicy()
        viewModelScope.launch { runCatching { repo.tokens.setLockTimeoutMinutes(minutes) } }
    }

    /** Off Main, and also when this view model is already going (see [lockNow]). */
    private fun clearOldFiles() {
        viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
            withContext(NonCancellable + Dispatchers.IO) { LocalPhi.clearOldFiles(getApplication()) }
        }
    }

    /** Drop the in-memory session and show the lock screen (used by the idle timeout). */
    private fun lockNow() {
        if (!repo.tokens.lockMode) return
        unlockLifecycle.lock()
        pauseLeaveRecovery()
        stopRecovery()
        beginReminderTeardown()
        repo.tokens.clearMemory()
        if (restoreRetrying) restoreJob?.cancel()
        viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
            withContext(NonCancellable) { awaitReminderTeardown() }
        }
        // The tokens are not the only plaintext a lock has to take with it: the vault's read
        // cache holds the DECRYPTED datasets it has served this session (records, measurements,
        // journal, cycle logs). Forget them — not wipe them; the snapshot must survive a lock so
        // the app still opens offline after the unlock.
        //
        // Off the main thread: the forget takes the vault's monitor, and this runs from
        // onAppForegrounded() on Main. Every read held that monitor across a whole Keystore decrypt
        // until F2, so a lock that fired while an offline read was decrypting froze the app on its
        // way back from the background; a saved record explanation's read still does
        // (RecordExplanationCache). It is still handed off BEFORE `locked` is published, which hides
        // the shell and holds its reads until the unlock, and it cannot be skipped: UNDISPATCHED
        // reaches the NonCancellable block even in a cancelled scope, or a cleared view model would
        // leave the process-wide vault carrying the record under a lock.
        //
        // The seal is here, on Main and ahead of the forget, not inside it: a forget waiting
        // on the vault's monitor (behind the explanation cache's fence, since F2) can land after a
        // quick PIN unlock has unsealed, and it then sealed the cache for the whole unlocked
        // session. The seal also stops a v2 operation under the lock re-holding the VDK.
        repo.sealOfflineVaultPlaintext()
        viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
            withContext(NonCancellable + Dispatchers.IO) { repo.forgetOfflineVaultPlaintext() }
        }
        clearOldFiles()
        unlocking = false // start each lock from a clean state so the prompt/button work
        pinError = null
        if (!locked) lockedOverShell = auth is AuthState.LoggedIn
        HiddenShell.cover()
        locked = true
        // Launcher shortcuts are labelled with condition names; they go with the lock and come back
        // only after the unlock (MainActivity hands HubShortcutSync no session while locked).
        runCatching { HubLauncherShortcuts.removeLabels(getApplication()) }
        // `widgetMode` already answers LOCKED once the session is gone — but nothing ASKS it.
        // `updatePeriodMillis="0"` means the host never polls, and every background worker
        // no-ops without a session, so a placed Meds widget went on listing "08:00 Metformin"
        // indefinitely after the lock engaged, lock-screen panel included.
        //
        // `refreshWidgetsNow`, not `clearWidgets`: this re-renders from the CACHED snapshot, so
        // the widgets come back populated the moment the user unlocks. Wiping the cache would
        // leave them empty until the next seven-call rebuild. It re-pushes the SAME payload to
        // the watch, so a paired watch is not blanked by an idle lock — that would be a product
        // decision, not a bug fix.
        viewModelScope.launch {
            runCatching { com.dossiermd.widget.refreshWidgetsNow(getApplication()) }
        }
    }

    fun onAppBackgrounded() {
        foreground = false
        stopRecovery()
        recoveryNetwork.stop()
        backgroundedAt = com.dossiermd.data.lockClock(getApplication())
        // With a lock armed the launcher must not keep condition names while the app is away: the
        // long-press menu and pinned copies are readable without passing the lock. The next
        // foreground rebuilds them unless the lock engaged meanwhile.
        if (biometricEnabled || pinLockEnabled) runCatching { HubLauncherShortcuts.removeLabels(getApplication()) }
        reconcileWidgetLockPolicy()
    }

    /** ADR-0062 start check, at process start and on every return to the foreground: below the
     *  operator's floor raises "Update required"; any failure does nothing. Never awaited. */
    fun checkClientPolicy() {
        viewModelScope.launch {
            if (repo.checkClientPolicy() == true) com.dossiermd.data.ClientUpgradeState.raise()
        }
    }

    fun onAppForegrounded() {
        val deadline = backgroundedAt?.let { com.dossiermd.widget.appLockDeadline(it, lockTimeoutMinutes) }
        if ((biometricEnabled || pinLockEnabled) && deadline?.isDue(com.dossiermd.data.lockClock(getApplication())) == true) lockNow()
        backgroundedAt = null
        if (!locked) updateWidgetLockDeadline(null)
        foreground = true
        recoveryNetwork.start()
        refreshAccessIfMissing()
    }

    /** Arm/disarm/timeout changes must use the original background instant, even after async setup. */
    private fun reconcileWidgetLockPolicy() {
        val armed = biometricEnabled || pinLockEnabled
        if (armed && backgroundedAt?.let { com.dossiermd.widget.appLockDeadline(it, lockTimeoutMinutes)
                .isDue(com.dossiermd.data.lockClock(getApplication())) } == true) lockNow()
        updateWidgetLockDeadline(null)
    }

    /** Serialize publishes; the render also arms the existing one-shot deadline worker. */
    private fun updateWidgetLockDeadline(at: Long?) {
        val armed = biometricEnabled || pinLockEnabled
        val deadline = if (armed) backgroundedAt?.let { com.dossiermd.widget.appLockDeadline(it, lockTimeoutMinutes) }
            ?: at?.let { com.dossiermd.widget.appLockDeadline(com.dossiermd.data.lockClock(getApplication()), 0) }
            else null
        val previous = widgetLockPolicyJob
        widgetLockPolicyJob = viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
            previous?.join()
            runCatching { repo.tokens.setWidgetLockDeadline(deadline) }
            viewModelScope.launch {
                runCatching { com.dossiermd.widget.refreshWidgetsNow(getApplication()) }
            }
        }
    }

    /** From the lock screen's "Use password" — drop the armed lock and show login. */
    fun signInWithPassword() = leaveToLogin { repo.clearLocalSession() }

    /** "Sign out" on the screen for a server that can't be reached. Entries this sign-in took back
     *  from a hold were never opened, so they are held again for the same person. The rest is
     *  deleted, as at any sign-out. TWIN: iOS App/MainViewModel.swift `signOutUnreachable`. */
    fun signOutUnreachable() = leaveToLogin { repo.abandonSignIn() }

    private fun leaveToLogin(clear: suspend () -> Unit) {
        clearLeaveRecovery()
        unlockLifecycle.lock()
        sessionEnding = true
        beginReminderTeardown()
        stopRecovery()
        // A retry can hold the next sign-in up for its whole budget. It ends before [clear] reads what
        // the device holds: its /me may be claiming held entries.
        val retry = restoreJob.takeIf { restoreRetrying }
        retry?.cancel()
        viewModelScope.launch {
            retry?.join()
            fallbackToLogin(clear)
        }
    }

    private suspend fun fallbackToLogin(clear: suspend () -> Unit = { repo.clearLocalSession() }) {
        clearLeaveRecovery()
        unlockLifecycle.lock()
        sessionEnding = true
        beginReminderTeardown()
        stopRecovery()
        runCatching { clear() }
        finishLoggedOutState()
    }

    /** DossierMD refused the session as `refresh_expired` (the unlock or the recovery loop): sign
     *  out, holding the offline snapshot and the unsent queue for this user's next sign-in. */
    private suspend fun expireToLogin() {
        clearLeaveRecovery()
        unlockLifecycle.lock()
        sessionEnding = true
        beginReminderTeardown()
        stopRecovery()
        runCatching { repo.endExpiredSession() }
        // Chosen before LoggedOut is published, so the sign-in form never shows without it.
        val copy = expiredSessionCopy()
        finishLoggedOutState()
        loginError = copy
    }

    /** The sign-in form's message after a `refresh_expired`: [SESSION_EXPIRED_KEEPS_ENTRIES] only
     *  when the offline data really is held for the next sign-in. A hold that could not record its
     *  marker wiped instead (OfflineVault.hold), and then nothing is kept: [SESSION_EXPIRED].
     *  TWIN: iOS App/MainViewModel.swift `expiredSessionCopy()`, used by its `expireToLogin` and
     *  `setSessionRejectionHandler` callback the same way. */
    private suspend fun expiredSessionCopy(): String =
        if (repo.holdsOfflineDataForSignIn()) SESSION_EXPIRED_KEEPS_ENTRIES else SESSION_EXPIRED

    private suspend fun finishLoggedOutState(rejectionAlreadyCleared: Boolean = false, expectedEndedGeneration: Long? = null) {
        if (expectedEndedGeneration != null && repo.tokens.sessionOwnerGeneration() != expectedEndedGeneration) return
        refreshSignInRequired = false
        authRetries.clear()
        clearLeaveRecovery()
        unlockLifecycle.lock()
        sessionEnding = true
        beginReminderTeardown()
        stopRecovery()
        runCatching { Reminders.cancelHealthSync(getApplication()) }
        runCatching { Reminders.cancelCgmSync(getApplication()) }
        runCatching { Reminders.cancelScreenTimeSync(getApplication()) }
        runCatching { CgmLiveService.stop(getApplication()) }
        // An ordinary sign-out mid-run has the same hole as the duress branch: the recorder keeps
        // running above the login screen. `clearLocalSession` → `TokenStore.clear` reaches
        // LocalPhi.clearAll (which now stops it), but the rejection path clears differently, so
        // stop it here where every logged-out end passes.
        runCatching { GpsRecorderService.stop(getApplication()) }
        // The sole publication clear follows service shutdown; join it before completing exit.
        val epoch = reminderLifecycleEpoch
        awaitReminderTeardown()
        currentCoroutineContext().ensureActive()
        if (epoch != reminderLifecycleEpoch || repo.tokens.reminderAdoptionIdentity() != null ||
            repo.tokens.reminderIdentity() != null || (rejectionAlreadyCleared && !repo.tokens.isCurrentRejection()) ||
            (expectedEndedGeneration != null && repo.tokens.sessionOwnerGeneration() != expectedEndedGeneration)) return
        // Rejection cleanup already cleared widgets before emitting its generation-bound
        // signal. Do not suspend again before publishing that signal's UI state.
        if (!rejectionAlreadyCleared && expectedEndedGeneration == null) runCatching { com.dossiermd.widget.clearWidgets(getApplication()) }
        currentCoroutineContext().ensureActive()
        if (epoch != reminderLifecycleEpoch || repo.tokens.reminderAdoptionIdentity() != null ||
            repo.tokens.reminderIdentity() != null || (rejectionAlreadyCleared && !repo.tokens.isCurrentRejection()) ||
            (expectedEndedGeneration != null && repo.tokens.sessionOwnerGeneration() != expectedEndedGeneration)) return
        biometricEnabled = false
        pinLockEnabled = false
        locked = false
        lockedOverShell = false
        unlocking = false
        invalidateUploadPresentation()
        dropImport()
        forgetDoseLog()
        clearSyncState()
        // The sign-in form starts online: its POST goes through `KnownOfflineApi`, and nothing on
        // a signed-out screen would clear an offline flag the connectivity monitor set before the
        // session ended (a vault end already clears it, a held or absent one did not).
        OfflineState.markOnline()
        clearAccountFormatState()
        auth = AuthState.LoggedOut
        sessionEnding = false
    }

    // --- API environment (region / staging picker on the auth screens) ---

    /** Compose-observable mirror of [ApiEnvironment.current] (the synchronous holder the
     *  network layer reads). Changed only while logged out, via [switchEnvironment]. */
    var apiEnv by mutableStateOf(ApiEnvironment.current)
        private set

    /** Select an environment from the auth screens (logged out — there are no tokens worth
     *  keeping; the app-level switch clears any stale ones and rebuilds the API client). */
    fun switchEnvironment(env: ApiEnv) {
        if (env == apiEnv) return
        leavePreviousServer()
        viewModelScope.launch { switchServer(env, null) }
    }

    /** True while "Your own server" checks a typed address; [ownServerError] says why it failed. */
    var ownServerChecking by mutableStateOf(false)
        private set
    var ownServerError by mutableStateOf<String?>(null)
        private set
    /** The check of a typed address; a test points it at its own server. */
    internal var probe: (String) -> Boolean = { probeServer(it) }

    /** The own server's host, shown plainly on the sign-in screen; null on a preset. */
    var ownServerHost by mutableStateOf(currentOwnServerHost())
        private set

    private fun currentOwnServerHost(): String? =
        if (ApiEnvironment.current == ApiEnv.CUSTOM) ApiEnvironment.customBaseUrl?.let(::serverHost) else null

    fun clearOwnServerError() {
        ownServerError = null
    }

    /** "Your own server": read the typed address, check it answers like a DossierMD server
     *  (public `client-policy`, no credentials), and only then switch to it. [onConnected] runs
     *  once the switch landed. TWIN: iOS MainViewModel.connectOwnServer. */
    fun connectOwnServer(input: String, onConnected: () -> Unit) {
        if (ownServerChecking) return
        when (val address = normalizeServerAddress(input)) {
            is ServerAddress.Invalid -> ownServerError = address.message
            is ServerAddress.Ok -> {
                ownServerError = null
                ownServerChecking = true
                viewModelScope.launch {
                    val answered = withContext(Dispatchers.IO) { probe(address.baseUrl) }
                    if (answered) {
                        leavePreviousServer()
                        switchServer(ApiEnv.CUSTOM, address.baseUrl)
                        onConnected()
                    } else {
                        ownServerError = ServerAddressCopy.errorUnreachable(address.host)
                    }
                    ownServerChecking = false
                }
            }
        }
    }

    /** Stop what belongs to the previous server, synchronously, before a switch starts. */
    private fun leavePreviousServer() {
        clearLeaveRecovery()
        stopRecovery()
        // A sign-in in flight belongs to the previous server. Stopping it BEFORE the switch clears
        // the tokens also means its POST cannot answer afterwards and save them against the new one.
        cancelSignIn()
        // So does the question about its keys, which would resume that sign-in against the new one.
        dismissPendingServerPin()
    }

    private suspend fun switchServer(env: ApiEnv, customBaseUrl: String?) {
        runCatching { getApplication<DossierMDApp>().switchEnvironment(env, customBaseUrl) }
        apiEnv = ApiEnvironment.current
        ownServerHost = currentOwnServerHost()
        // Reset any half-finished login state — it belonged to the previous server.
        twofaChallenge = null
        passkeyChallenge = null
        loginError = null
    }

    // Set when a password login needs a 2FA code; the login screen shows the OTP step.
    var twofaChallenge by mutableStateOf<String?>(null)
    // Set when a correct password on a passkey-only account still needs its passkey. Memory only.
    var passkeyChallenge by mutableStateOf<String?>(null)
        private set
    // Set when connecting to a custom / unpopulated server whose fingerprint needs user confirmation.
    var pendingServerPinCheck by mutableStateOf<com.dossiermd.security.VaultCustody.ServerPinCheckResult.ConfirmationRequired?>(null)
        private set
    private var pendingServerPinContinue: (() -> Unit)? = null

    fun confirmPendingServerPin() {
        val check = pendingServerPinCheck ?: return
        // A confirmation never replaces a pin it conflicts with: that is a refusal, not a prompt.
        val confirmed = runCatching {
            com.dossiermd.security.VaultCustody.confirmServerKeyPin(
                originUrl = check.origin,
                issuerPkB64u = check.issuerPkB64u,
                pubRecoveryB64u = check.pubRecoveryB64u,
                context = getApplication(),
            )
        }
        val resume = pendingServerPinContinue
        pendingServerPinCheck = null
        pendingServerPinContinue = null
        if (confirmed.isFailure) {
            loginError = com.dossiermd.security.VaultCustody.PIN_MISMATCH_MESSAGE
            return
        }
        resume?.invoke()
    }

    fun dismissPendingServerPin() {
        pendingServerPinCheck = null
        pendingServerPinContinue = null
    }

    /** Ask the login screen's "Verify server security keys" prompt about [check]; [resume] runs
     *  only once the person confirms (the 72-hour recovery's finish, which runs signed out). */
    fun promptServerPin(check: com.dossiermd.security.VaultCustody.ServerPinCheckResult.ConfirmationRequired, resume: () -> Unit) {
        pendingServerPinContinue = resume
        pendingServerPinCheck = check
    }

    /** The lock switches and the auto-lock time show what the store holds: a fresh sign-in saves its
     *  tokens with no app lock, and a sign-out clears the time. TWIN: iOS `showSavedLock`. */
    private suspend fun showSavedLock() {
        biometricEnabled = repo.tokens.biometricMode
        pinLockEnabled = repo.tokens.pinMode
        lockTimeoutMinutes = runCatching { repo.tokens.lockTimeoutMinutes() }.getOrDefault(lockTimeoutMinutes)
    }

    private suspend fun onLoggedIn(session: Session) {
        showSavedLock()
        signinCode.clear(); ownerFactor = false
        authRetries.clear()
        clearLeaveRecovery()
        stopRecovery()
        sessionEnding = false
        if (!adoptReminderSession(session)) return
        // Guarded, as in [onSessionRestored]: the tokens are saved by now, so a WorkManager hiccup
        // must not leave a signed-in user on the sign-in form.
        runCatching {
            Reminders.scheduleHealthSync(getApplication())
            scheduleDeviceSyncs()
        }
        twofaChallenge = null
        passkeyChallenge = null
        forgetDoseLog()
        // After a fresh sign-in, offer biometric unlock once (if supported + not already on, and
        // not while the PIN lock is armed — the two are mutually exclusive).
        if (biometricCapability == AppLock.Capability.AVAILABLE &&
            !biometricEnabled &&
            !pinLockEnabled &&
            !repo.tokens.biometricPromptShown()
        ) {
            offerBiometricSetup = true
        }
    }

    /** The sign-in round in flight (the password POST or the 2FA step), so the sign-in screen's
     *  Cancel and a region switch can stop it. */
    private var signInJob: Job? = null

    /** The clear-up after a round [cancelSignIn] abandoned. The next round waits for it. */
    private var signInCleanup: Job? = null

    /** [unsent]: a mailed code's proof taken by a round that stopped, before sending anything, to
     *  have the server's keys confirmed. */
    fun login(email: String, password: String, secretKey: String? = null, unsent: SigninAttemptProof? = null) {
        if (loggingIn || signinCode.busy ||
            (unsent == null && !signinCode.ready && !authRetries.canRetry("password"))) return
        val proof = unsent ?: signinCode.takeProof()
        val action = if (proof != null) "owner-password" else "password"
        startSignIn { heldBefore ->
            // (fail closed): this server's keys are authenticated BEFORE anything is sent to it.
            // A check that failed, could not be read or ran out of time is a refusal, never a pass.
            // TWIN: iOS App/MainViewModel.swift `login`.
            val pinCheck = try {
                withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { repo.checkServerPin() }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                loginError = authRetryMessage(error)
                    ?: if (OfflinePolicy.isUnreachable(error)) CANNOT_REACH
                    else (error as? com.dossiermd.data.DeviceClockWrongException)?.message
                        ?: (error as? com.dossiermd.data.ServerNeedsNewerAppException)?.message
                        ?: com.dossiermd.security.VaultCustody.PIN_UNVERIFIED_MESSAGE
                return@startSignIn
            }
            when (pinCheck) {
                is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Mismatch -> {
                    loginError = pinCheck.message
                    return@startSignIn
                }
                is com.dossiermd.security.VaultCustody.ServerPinCheckResult.ConfirmationRequired -> {
                    pendingServerPinCheck = pinCheck
                    pendingServerPinContinue = { login(email, password, secretKey, proof) }
                    return@startSignIn
                }
                is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Verified -> Unit
                null -> {
                    loginError = CANNOT_REACH
                    return@startSignIn
                }
            }
            val outcome = try {
                withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    repo.login(email, password, proof?.nonce, proof?.grant, secretKey = secretKey)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (pinRequired: com.dossiermd.data.ServerPinConfirmationRequiredException) {
                // The keys the session answered with still need the person's confirmation; the
                // repository gave the session up, so confirming starts the sign-in again.
                signinCode.clear()
                pendingServerPinCheck = pinRequired.check
                pendingServerPinContinue = { login(email, password, secretKey) }
                return@startSignIn
            } catch (error: Exception) {
                signinCode.clear()
                authRetries.record(action, error)
                // A mailed code that is no longer valid is refused with its own sentence.
                val refused = (error as? retrofit2.HttpException)?.takeIf { it.code() == 400 }?.let(::authDetail)
                    ?: error.message.takeIf { error !is com.google.gson.JsonParseException }
                signInFailed(heldBefore, error, refused ?: "Could not sign in.")
                return@startSignIn
            }
            when (outcome) {
                is com.dossiermd.data.LoginOutcome.Ok -> onLoggedIn(outcome.session)
                is com.dossiermd.data.LoginOutcome.Totp -> { ownerFactor = proof != null; twofaChallenge = outcome.challenge }
                // Sign-in-link continuation carries `owner_attempt` inside this same signed
                // challenge, so only the retry bucket differs. The step starts the ceremony.
                is com.dossiermd.data.LoginOutcome.Passkey -> { ownerFactor = proof != null; passkeyChallenge = outcome.challenge }
                null -> { signinCode.clear(); signInTimedOut(heldBefore) }
            }
        }
    }

    /** Whether the sign-in screen shows the sign-up form ([SignUpScreen]). */
    var signupOpen by mutableStateOf(false)

    /** A sign-up waiting for its emailed code, and a finished one whose recovery phrase is on
     *  screen. Kept here, not in the screen, so a rotation never loses the one-time phrase. */
    var signupPending by mutableStateOf<com.dossiermd.data.PendingSignup?>(null)
    var signupDone by mutableStateOf<com.dossiermd.data.RegisterOutcome?>(null)

    fun openSignup() {
        if (loggingIn) return
        loginError = null
        signupOpen = true
    }

    /** Leave the sign-up form; a sign-up waiting for its code is dropped and its keys wiped. */
    fun closeSignup() {
        signupPending?.wipe()
        signupPending = null
        signupOpen = false
    }

    /** The recovery phrase was acknowledged: sign in as on the sign-in form. When the session
     *  could not be read just after the sign-up, it is read again the way a cold start does. */
    fun signedUp(outcome: com.dossiermd.data.RegisterOutcome) {
        signupDone = null
        signupOpen = false
        val session = outcome.session
        if (outcome.signInRequired) loginError = outcome.keyProblem ?: SIGNUP_SIGN_IN_AFTER
        else if (session != null) viewModelScope.launch { onLoggedIn(session) }
        else restoreJob = viewModelScope.launch { restore(consultPlatform = false) }
    }

    /** Whether a sign-up's finish is in flight; the form waits while it is. */
    var signupFinishing by mutableStateOf(false)
        private set

    /** A refused finish, for the sign-up screen to show and clear; kept here so it survives a
     *  rotation too. */
    var signupFinishFailure by mutableStateOf<SignupFinishFailure?>(null)

    /** Send a sign-up's finish here, not in the screen's scope, so a rotation while it is in
     *  flight cannot drop the answer that carries the one-time recovery phrase. A refusal lands in
     *  [signupFinishFailure]; [step] stays usable for another try unless it says to restart. */
    fun finishSignup(step: com.dossiermd.data.PendingSignup, emailCode: String?) {
        if (signupFinishing || loggingIn) return
        signupFinishing = true
        val cleanup = signInCleanup
        val restoring = restoreJob
        val unlock = unlockJob
        viewModelScope.launch {
            try {
                // As in [startSignIn]: neither an abandoned round's clear nor a cold start may
                // still be deciding what the device holds.
                cleanup?.join()
                restoring?.join()
                unlock?.cancelAndJoin()
                val outcome = repo.finishSignup(step, emailCode)
                if (signupPending === step) signupPending = null
                signupDone = outcome
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                signupFinishFailure = SignupFinishFailure(step, e)
            } finally {
                signupFinishing = false
            }
        }
    }

    /** Complete the 2FA login step with a TOTP or recovery code. */
    fun verifyTwofa(code: String) {
        val challenge = twofaChallenge ?: return
        val action = factorRetryAction
        if (loggingIn || !authRetries.canRetry(action)) return
        startSignIn { heldBefore ->
            val session = try {
                withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { repo.verifyTwofa(challenge, code) }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                authRetries.record(action, error)
                val failure = twofaSignInFailure(error)
                signInFailed(heldBefore, error, failure.message, restartTwofa = failure.restart)
                return@startSignIn
            }
            if (session != null) onLoggedIn(session) else signInTimedOut(heldBefore)
        }
    }

    /**
     * The passkey check after a correct password. The two POSTs are bounded one by one; the
     * ceremony between them is not, because it waits on a person at the system sheet. The adapter
     * only produces an assertion: the session comes from `/auth/passkey-factor/complete`, on the
     * same path as [verifyTwofa]. TWIN: iOS App/MainViewModel.swift `completePasskeyFactor`.
     */
    fun completePasskeyFactor(passkeys: com.dossiermd.data.StepUpPasskeys) {
        val challenge = passkeyChallenge ?: return
        val action = factorRetryAction
        if (loggingIn || !authRetries.canRetry(action)) return
        startSignIn { heldBefore ->
            val session = try {
                passkeys.requireSupported()
                val begin = withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { repo.passkeyFactorBegin(challenge) }
                if (begin == null) { signInTimedOut(heldBefore); return@startSignIn }
                val assertion = passkeys.assertion(begin.options.toString())
                if (assertion == null) { loginError = PASSKEY_FACTOR_CANCELLED; return@startSignIn }
                withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    repo.passkeyFactorComplete(challenge, begin.handle, assertion)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                authRetries.record(action, error)
                val failure = passkeyFactorFailure(error)
                signInFailed(heldBefore, error, failure.message, restartTwofa = failure.restart)
                return@startSignIn
            }
            if (session != null) onLoggedIn(session) else signInTimedOut(heldBefore)
        }
    }

    /**
     * Run one sign-in round under the sign-in screen's busy state.
     *
     * The POST and the four session reads behind it used to run with no deadline at all, behind a
     * form whose every exit was disabled while [loggingIn]. Each round is now bounded at
     * [OfflinePolicy.FORM_WRITE_DEADLINE_MS] and cancellable. [heldBefore] is the access token
     * held when the round began, so a failure can tell whether THIS round's POST saved a session
     * ([signInSaved]) rather than trusting whatever the token store happens to hold.
     */
    private fun startSignIn(round: suspend (heldBefore: String?) -> Unit) {
        // Its answer saves a session too: one at a time.
        if (signupFinishing) return
        clearLeaveRecovery()
        loggingIn = true
        loginError = null
        val cleanup = signInCleanup
        val restoring = restoreJob
        val unlock = unlockJob
        val job = viewModelScope.launch(start = CoroutineStart.LAZY) {
            try {
                // An abandoned round's session must be gone before this one reads what it holds:
                // a clear that landed later would wipe THIS round's fresh tokens, and a save still
                // under the token lock would read as this round's in [signInSaved].
                cleanup?.join()
                // So must a cold start still deciding what the device holds. The rejection
                // collector puts this form up while [restore] can still be on its session read, and
                // restore went on with THIS round's state: it adopted the round's fresh tokens (and
                // opened the claimed snapshot offline over the live session), or its fallbackToLogin
                // cleared them and, the claim having landed, wiped the held queue. TWIN: iOS
                // App/MainViewModel.swift `startSignIn`.
                restoring?.join()
                // An unlock left behind by "Use password" or a refused session gives way to the round.
                unlock?.cancelAndJoin()
                round(repo.tokens.accessToken())
            } finally {
                // A cancelled round has already given the form back: never clear a newer one's flag.
                if (signInJob === coroutineContext[Job]) {
                    signInJob = null
                    loggingIn = false
                }
            }
        }
        signInJob = job
        job.start()
    }

    /** True when this round's POST answered and saved a session in place of [heldBefore]. */
    private suspend fun signInSaved(heldBefore: String?): Boolean =
        repo.tokens.accessToken().let { it != null && it != heldBefore }

    /** The second step was answered and its session given up: its code and key are gone, so the round
     *  starts again from the password. TWIN: iOS `vaultUnlockFailed` and `signInTimedOut`. */
    private fun secondStepSpent(): Boolean = (twofaChallenge ?: passkeyChallenge)
        ?.let { !com.dossiermd.security.VaultCustody.hasPendingTwofaMuk(it) } == true

    /**
     * A sign-in round failed. Before its POST answered, the sign-in failed: say why on the form —
     * and say "can't reach" rather than the raw status when DossierMD never answered, so a captive
     * portal's HTML 401 no longer reads as a wrong password and a dropped 2FA code is not called
     * invalid. After the POST answered, this device holds a session and only the read behind it
     * failed: that is a cold start's situation, not a sign-in error.
     */
    private suspend fun signInFailed(heldBefore: String?, error: Exception, refused: String, restartTwofa: Boolean = false) {
        // A round cancelled while its request was failing is the Cancel's to end, not a failure
        // to report. TWIN: iOS App/MainViewModel.swift `signInFailed`'s `guard !Task.isCancelled`.
        currentCoroutineContext().ensureActive()
        if (signInSaved(heldBefore)) {
            currentCoroutineContext().ensureActive()
            // TWIN: iOS signInFailed. Cancel's ending flag belongs to the abandoned login.
            sessionEnding = false
            twofaChallenge = null
            passkeyChallenge = null
            openWithoutLiveSession(error)
        } else {
            if (restartTwofa || secondStepSpent()) { twofaChallenge = null; passkeyChallenge = null }
            loginError = authRetryMessage(error) ?: if (OfflinePolicy.isUnreachable(error)) CANNOT_REACH else refused
        }
    }

    /**
     * A sign-in round ran out [OfflinePolicy.FORM_WRITE_DEADLINE_MS]. If its POST never answered,
     * give the form back. If it did, the tokens are saved and only the session read behind it ran
     * the clock out — four sequential round trips, which a slow link can take longer than 20 s over.
     * That read gets its own budget, [SESSION_READ_BUDGET_MS], rather than a cold start's 4 s: a
     * cold start has the vault to open instead, but signing out wiped it, so the short budget would
     * send every slow-but-working sign-in to "can't reach". If the read still does not answer, open
     * where a cold start holding those tokens would ([openWithoutLiveSession]) — never back to a
     * sign-in form for a session the device already holds.
     */
    private suspend fun signInTimedOut(heldBefore: String?) {
        if (!signInSaved(heldBefore)) {
            if (secondStepSpent()) { twofaChallenge = null; passkeyChallenge = null }
            loginError = CANNOT_REACH
            return
        }
        currentCoroutineContext().ensureActive()
        // Only this verified new sign-in may reopen recovery after an earlier Cancel.
        // TWIN: iOS signInTimedOut; restore/recovery never clear the ending fence.
        sessionEnding = false
        var readError: Exception? = null
        val session = try {
            withTimeoutOrNull(SESSION_READ_BUDGET_MS) { repo.loadSession(callDeadlineMs = OfflinePolicy.RECOVERY_DEADLINE_MS) }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            readError = error
            null
        }
        if (session != null) {
            onLoggedIn(session)
        } else {
            twofaChallenge = null
            passkeyChallenge = null
            openWithoutLiveSession(readError)
        }
    }

    /**
     * The sign-in screen's Cancel (also the 2FA step's Back and a region switch): stop the round in
     * flight and give the form back at once.
     *
     * Synchronous — it does not wait for the round to unwind, so a round stuck somewhere that cannot
     * be interrupted still releases the screen.
     *
     * A signed-out screen must hold no session. A round cancelled after its POST answered has
     * already saved that POST's tokens, and on a slow link the session read behind it is exactly when
     * a user taps Cancel; they used to stay on disk under the sign-in form, so the next cold start
     * opened that account for whoever held the phone. So once the round has unwound, whatever it
     * saved is cleared — all but offline data the round had claimed back from a hold, which is held
     * again ([com.dossiermd.data.DossierMDRepository.abandonSignIn]). Waiting for the unwind is
     * what makes that safe: a save it had begun has landed by then, and a later one is refused
     * (TokenStore.mutateSession checks the caller is still active under its lock). UNDISPATCHED +
     * NonCancellable, as [lockNow]'s forget, so the clear runs even if this view model's scope is
     * already gone. No server-side logout: it would hold the next sign-in behind a POST on the link
     * the user just gave up on, and the tokens it would revoke never left this device.
     * TWIN: iOS App/MainViewModel.swift `cancelSignIn()`.
     */
    fun cancelSignIn() {
        signinCode.clear(); ownerFactor = false
        authRetries.clear()
        val abandoned = signInJob
        signInJob = null
        loggingIn = false
        if (abandoned == null) return
        abandoned.cancel()
        val previous = signInCleanup
        signInCleanup = viewModelScope.launch(start = CoroutineStart.UNDISPATCHED) {
            withContext(NonCancellable) {
                previous?.join()
                abandoned.join()
                // Never a session the round went on to open: that is no longer a sign-in form.
                if (auth !is AuthState.LoggedIn) {
                    when (repo.tokens.credentialState()) {
                        is com.dossiermd.data.CredentialLoadState.Present,
                        is com.dossiermd.data.CredentialLoadState.RefreshOnly -> runCatching { repo.abandonSignIn() }
                        else -> Unit
                    }
                }
            }
        }
    }

    /** The 2FA step's Back. It also abandons a verification in flight, which would otherwise keep
     *  the password form it returns to busy. */
    fun cancelTwofa() {
        cancelSignIn()
        com.dossiermd.security.VaultCustody.clearPendingTwofaMuk()
        twofaChallenge = null
        passkeyChallenge = null
        loginError = null
    }

    /** Dismiss the one-time "set up biometric unlock?" offer (remembers we asked). */
    fun dismissBiometricOffer() {
        offerBiometricSetup = false
        viewModelScope.launch { runCatching { repo.tokens.setBiometricPromptShown() } }
    }

    fun logout(message: String? = null) {
        clearLeaveRecovery()
        unlockLifecycle.lock()
        sessionEnding = true
        beginReminderTeardown()
        stopRecovery()
        viewModelScope.launch {
            runCatching { repo.logout() }
            finishLoggedOutState()
            loginError = message
        }
    }

    override fun onCleared() {
        connectivity.stop()
        recoveryNetwork.stop()
        stopRecovery()
        super.onCleared()
    }

    /**
     * Upload one frozen document attempt: the bytes, filename and content type are
     * the snapshot's immutable upload part, and the person/type/date/password its frozen body —
     * never the picker's live URI or the sheet's current controls. The canonical sheet sends this
     * inside `FormWriteState.runKeyed`, so a Retry after a lost answer resends the same bytes under
     * the same [idempotencyKey] and the server replays the stored upload.
     *
     * Suspends and returns an [UploadOutcome] so the sheet can react to a password-protected file
     * — mirroring the web UploadDocumentDialog, which re-prompts on a 422 `password_required` /
     * `password_incorrect` under the same key. Also keeps [uploading]/[uploadMessage] updated so
     * the screen shows progress and re-loads the list.
     *
     * The request is bounded at [OfflinePolicy.LONG_REQUEST_DEADLINE_MS] (see [uploadTimedOut]),
     * and cancelling the caller — the sheet's Cancel — cancels the call itself. Every exit
     * releases the one upload claim ([finishUpload]).
     */
    internal suspend fun uploadDocument(
        session: Session,
        frozen: WriteSnapshot,
        idempotencyKey: String,
    ): UploadOutcome {
        val fields = frozen.decoded<DocumentUploadFields>()
        val part = frozen.upload?.parts?.singleOrNull()
            ?: return UploadOutcome.Failed("Choose a file to upload.", LocalWriteRefusal("Choose a file to upload."))
        val claim = claimUpload(session)
            ?: return UploadOutcome.Failed("An upload is already in progress.", LocalWriteRefusal("An upload is already in progress."))
        var sent = false
        val result = runCatching {
            // The frozen ByteString is the request body: no extra copy of the file.
            withTimeoutOrNull(OfflinePolicy.LONG_REQUEST_DEADLINE_MS) {
                sent = true
                repo.uploadDocument(
                    claim.owner.familyId, fields.member_id, fields.document_type,
                    part.filename, part.contentType, part.bytes,
                    fields.password?.ifBlank { null }, fields.document_date, idempotencyKey = idempotencyKey,
                    displayName = fields.display_name,
                )
            }?.also { docs ->
                // Only after the server answered, and only when these ARE the stored bytes, so the
                // uploader can open the file while it is still being virus-checked. This preview
                // cache (at most 25 MB a file) is the one deliberate copy, taken after the upload.
                // Checked before the copy: a file over the cache cap is never copied at all.
                if (part.bytes.size <= PendingUploads.PENDING_UPLOAD_MAX_BYTES &&
                    keepsLocalCopy(part.filename, docs, !fields.password.isNullOrBlank(), part.contentType)) {
                    PendingUploads.put(docs[0].id, part.bytes.toByteArray(), docs[0].content_type)
                }
            }
        }
        propagateTerminalUploadFailure(claim, result.exceptionOrNull(), sent)
        var message: String? = null
        val outcome: UploadOutcome = result.fold(
            onSuccess = { docs ->
                if (docs == null) {
                    uploadTimedOut().also { message = it.message }
                } else {
                    // Web's toast reads "Document uploaded & encrypted — checking it now".
                    message = if (docs.any { it.scan_status == "pending" }) {
                        "Uploaded ${plural(docs.size, "file")} — checking it now"
                    } else {
                        "Uploaded ${plural(docs.size, "file")}."
                    }
                    UploadOutcome.Success(docs.size)
                }
            },
            onFailure = { err ->
                when (uploadErrorCode(err)) {
                    "password_required" -> UploadOutcome.PasswordRequired
                    // A wrong ZIP password is a 400, a wrong file password a 422: both re-prompt.
                    "password_incorrect", "zip_password_invalid" -> UploadOutcome.PasswordIncorrect
                    else -> {
                        val definite = isDefiniteUploadRefusal(err)
                        val friendly = friendlyWriteError(err, "Upload failed.")
                        message = friendly
                        // DossierMD refused the file before storing anything (unreadable, too
                        // large, wrong type, document processing unavailable): correctable under
                        // the same key, never a locked form.
                        UploadOutcome.Failed(friendly, if (definite) LocalWriteRefusal(friendly) else err)
                    }
                }
            },
        )
        finishUpload(claim, message)
        return outcome
    }

    /** Upload one frozen folder/zip attempt as a collection ("study") — the snapshot's parts are
     *  the files, its body the person/name/type/date; keyed like [uploadDocument],
     *  so a Retry after a lost answer replays the stored study instead of a second copy. */
    internal suspend fun uploadCollection(
        session: Session,
        frozen: WriteSnapshot,
        idempotencyKey: String,
    ): UploadOutcome {
        val fields = frozen.decoded<CollectionUploadFields>()
        val parts = frozen.upload?.parts.orEmpty()
        if (parts.isEmpty()) return UploadOutcome.Failed("Choose a folder or files to upload.", LocalWriteRefusal("Choose a folder or files to upload."))
        val claim = claimUpload(session)
            ?: return UploadOutcome.Failed("An upload is already in progress.", LocalWriteRefusal("An upload is already in progress."))
        var sent = false
        val result = runCatching {
            val files = parts.map { Triple(it.filename, it.contentType, it.bytes) }
            withTimeoutOrNull(OfflinePolicy.LONG_REQUEST_DEADLINE_MS) {
                sent = true
                repo.uploadCollection(
                    claim.owner.familyId, fields.member_id,
                    fields.name.ifBlank { "Untitled" }, fields.document_type, fields.collection_date?.ifBlank { null }, files,
                    idempotencyKey = idempotencyKey,
                )
            }
        }
        propagateTerminalUploadFailure(claim, result.exceptionOrNull(), sent)
        var message: String? = null
        val outcome: UploadOutcome = result.fold(
            onSuccess = { study ->
                if (study == null) {
                    uploadTimedOut().also { message = it.message }
                } else {
                    message = "Uploaded \"${study.name}\" — ${plural(study.document_count, "file")}."
                    UploadOutcome.Success(study.document_count)
                }
            },
            onFailure = { err ->
                val definite = isDefiniteUploadRefusal(err)
                val friendly = friendlyWriteError(err, "Upload failed.")
                message = friendly
                UploadOutcome.Failed(friendly, if (definite) LocalWriteRefusal(friendly) else err)
            },
        )
        finishUpload(claim, message)
        return outcome
    }
    /**
     * An upload that did not finish inside [OfflinePolicy.LONG_REQUEST_DEADLINE_MS].
     *
     * OkHttp's write timeout is a per-write INACTIVITY timer, so a slow-but-progressing upload never
     * trips it and DNS is not covered at all: a study on one bar held the sheet — and this one
     * upload claim, which refuses every other upload — for hours. Reported with
     * [UNCONFIRMED_WRITE_MESSAGE], never the "you're offline" line: the client gave up, the server
     * may still have stored the file. The cause is a transport failure, so the keyed sheet's runner
     * reads it as an unknown outcome and offers Retry of the same key.
     *
     * The bound is `withTimeoutOrNull`, not `withTimeout`, on purpose: a timeout exception IS a
     * CancellationException, so [propagateTerminalUploadFailure] would rethrow it and end the
     * sheet's coroutine with no error at all, still reading "Uploading…".
     */
    private fun uploadTimedOut() = UploadOutcome.Failed(UNCONFIRMED_WRITE_MESSAGE,
        java.io.InterruptedIOException("upload deadline"))

    /** A cancellation or a rejected session ends the upload here, releasing the claim. A cancel
     *  once the request was [sent] says it may still have gone through ([CANCELLED_UPLOAD_MESSAGE]). */
    private fun propagateTerminalUploadFailure(
        claim: UploadPresentation,
        error: Throwable?,
        sent: Boolean,
    ) {
        if (error == null) return
        if (error is CancellationException || OfflinePolicy.isSessionRejected(error)) {
            finishUpload(claim, if (error is CancellationException && sent) CANCELLED_UPLOAD_MESSAGE else null)
            throw error
        }
    }

    private fun claimUpload(session: Session): UploadPresentation? {
        val owner = uploadOwner(session)
        if (uploadPresentation?.let { it.owner == owner && it.uploading } == true) return null
        val generation = ++uploadGeneration
        return UploadPresentation(owner, generation, uploading = true, message = null).also {
            uploadPresentation = it
        }
    }

    private fun finishUpload(claim: UploadPresentation, message: String?) {
        val current = uploadPresentation
        if (
            uploadGeneration == claim.generation &&
            current != null &&
            current.owner == claim.owner &&
            current.generation == claim.generation
        ) {
            uploadPresentation = claim.copy(uploading = false, message = message)
        }
    }

    internal fun uploadUiState(session: Session): UploadUiState {
        val current = uploadPresentation?.takeIf { it.owner == uploadOwner(session) }
        return UploadUiState(current?.uploading == true, current?.message)
    }

    internal fun reconcileUploadOwner(session: Session) {
        val current = uploadPresentation ?: return
        if (current.owner != uploadOwner(session)) invalidateUploadPresentation()
    }

    private fun invalidateUploadPresentation() {
        uploadGeneration++
        uploadPresentation = null
    }

    private data class DoseLogOwner(val accountId: String, val familyId: String, val epoch: Long)
    private var doseLogEpoch = 0L
    private var heldDoseLog: Pair<DoseLogOwner, DoseLogState>? = null

    /**
     * The ONE dose state of [session]'s account and family, which Today and Regimen share.
     * Each screen used to hold its own: Today's Due-now row opens the regimen, and
     * the regimen had never heard of a dose ticked a moment before — its row read "Due" with a live
     * ring, and a second tick logged the dose twice. It lives here rather than in either screen
     * because it must outlive both: a write that settles after its screen has gone still reports, on
     * the next screen to show that person.
     *
     * A family switch reaches a different owner; a sign-in and every session end start a fresh epoch
     * ([forgetDoseLog]), so nothing of one session's doses reaches the next. A lock does not: the
     * same person unlocks back into the same session, and a dose that settled meanwhile still has
     * its sentence to show.
     */
    internal fun doseLogFor(session: Session): DoseLogState {
        val owner = DoseLogOwner(session.me.id, session.activeFamilyId, doseLogEpoch)
        heldDoseLog?.let { (held, state) -> if (held == owner) return state }
        val familyId = session.activeFamilyId
        return DoseLogState(UndoQueue(), viewModelScope,
            ownerOf = doseWriteOwner(repo, familyId),
            isCurrent = doseWriteCurrent(repo, familyId),
            retryClock = repo.offlineQueue()?.retryClock ?: com.dossiermd.data.offline.RetryClock.SYSTEM,
            // Each committed dose is its own frozen attempt in the canonical keyed runner: the Undo
            // echo's capture key is the queue key (explicit here), and Retry resends these exact
            // bytes. Its recovery line is DoseLogState.RetainedDoses (FormActionMessage).
            dispatch = { attempt, frozen, onSuccess ->
                attempt.runKeyed(frozen, write = { sending ->
                    repo.logSupplementIntake(sending.owner.familyId, sending.regimenId,
                        sending.decoded<SupplementIntakeCreate>(), idempotencyKey = sending.key)
                }, onSuccess = onSuccess)
            },
            onTick = repo::holdTicked,
            onUndo = repo::undoTicked,
            onRelease = repo::releaseTicked,
        ).also { heldDoseLog = owner to it }
    }

    /** A session began or ended: the dose state it held belongs to nobody who comes next — nor do
     *  the supply attempts ([supplyMemoryFor]). Like the dose state, the memory is only let go
     *  here: the end of the login erases it itself ([CreateFormMemory.bind]), while a
     *  screen still composed on it (a cold start that settles on signed-out with nothing to end)
     *  keeps a memory that works rather than one that silently refuses every send. */
    private fun forgetDoseLog() {
        doseLogEpoch++
        heldDoseLog = null
        heldSupplyMemory = null
    }

    private var heldSupplyMemory: Pair<DoseLogOwner, CreateFormMemory>? = null

    /**
     * The ONE form memory for [session]'s account and family that holds every regimen item's
     * Refilled / Count… attempt (`supply-stock-<item id>`, ui/SupplyPanel.kt), above the regimen
     * screen's scope keys and outliving the screen itself. Held per screen
     * scope, a refill whose answer was lost was erased by a switch of person or by Back — the bell
     * and Today's "Running low" rows open the item in a separate screen — and tapping Refilled
     * again sent a fresh key, so the server stored the refill twice and on hand read high (a late
     * alert). Its owner is that of [doseLogFor]: a family switch erases it and reaches another
     * memory, a sign-in or session end ([forgetDoseLog]) starts a fresh one, and the end of a login
     * or generation change, which the memory watches itself ([CreateFormMemory.bind]), erases it.
     * TWIN: iOS keeps the
     * attempt in the session-wide `CreateSubmitStore`, keyed by the item's member and endpoint.
     */
    internal fun supplyMemoryFor(session: Session): CreateFormMemory {
        val owner = DoseLogOwner(session.me.id, session.activeFamilyId, doseLogEpoch)
        heldSupplyMemory?.let { (held, memory) ->
            if (held == owner && memory.boundTo(repo, owner.familyId, SUPPLY_STOCK_MEMORY)) return memory
            memory.clearForm()
        }
        return CreateFormMemory(viewModelScope, null).also {
            it.bind(repo, owner.familyId, SUPPLY_STOCK_MEMORY)
            heldSupplyMemory = owner to it
        }
    }

    private fun uploadOwner(session: Session) = UploadUiOwner(
        accountId = session.me.id,
        familyId = session.activeFamilyId,
        selfMemberId = session.selfMemberId,
        role = session.role,
        editable = canEdit(session),
    )

    /** Extract the FastAPI error `detail` (e.g. "password_required") from a 422. */
    private fun uploadErrorCode(err: Throwable): String? {
        val http = err as? retrofit2.HttpException ?: return null
        if (http.code() != 422 && http.code() != 400) return null
        // Peek, never consume: the friendly message reads the same error body afterwards.
        val body = runCatching {
            val source = requireNotNull(http.response()?.errorBody()).source()
            source.request(Long.MAX_VALUE)
            source.buffer.clone().readUtf8()
        }.getOrNull() ?: return null
        // A 400 parser refusal is {"detail":{"code":"zip_password_invalid",…}}.
        if (http.code() == 400) {
            return Regex("\"code\"\\s*:\\s*\"(zip_password_invalid)\"").find(body)?.groupValues?.getOrNull(1)
        }
        // A 422 is JSON like {"detail":"password_required"}; pull the detail string.
        return Regex("\"detail\"\\s*:\\s*\"([^\"]+)\"").find(body)?.groupValues?.getOrNull(1)
    }

    private fun displayName(ctx: Context, uri: Uri): String {
        var name: String? = null
        runCatching {
            ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
                if (it.moveToFirst()) name = it.getString(0)
            }
        }
        return name ?: "upload"
    }

    /**
     * Stage a DRY RUN of a health-export file for [memberId]. Writes nothing: the server parses,
     * dedups against that person's history (packed measurement chunks included) and holds the
     * samples on a `pending` ImportRun until [commitImport].
     *
     * The real filename is sent — [displayName] already resolves it and `uploadDocument` has
     * always used it; sending the literal "import.dat" made every history row read the same.
     *
     * The staged run is held against the identity that started it, so switching account, family
     * or person drops it rather than offering someone else's figures to commit.
     */
    fun previewImport(
        session: Session,
        memberId: String,
        fmt: String?,
        uri: Uri,
        onAuthorizationError: (Throwable) -> Unit = {},
    ) {
        val owner = importOwner(session)
        if (!owner.allowed) return
        if (importPresentation?.let { it.owner == owner && it.importing } == true) return
        previewImport(ImportPresentation(owner, ++importGeneration, importing = true, message = null), memberId, onAuthorizationError) {
            val ctx: Context = getApplication()
            val bytes = withContext(Dispatchers.IO) {
                ctx.contentResolver.openInputStream(uri)!!.use { it.readBytes() }
            }
            PickedImport(displayName(ctx, uri), bytes, fmt)
        }
    }

    /** Read the file under review again for another person. A staged run's person is immutable
     *  server-side and its figures were counted against that person's history, so the preview on
     *  screen stays, and stays theirs, until the new one lands. Twin: iOS `changeImportPerson`. */
    fun changeImportPerson(session: Session, memberId: String, onAuthorizationError: (Throwable) -> Unit = {}) {
        val staged = importPresentation?.takeIf { it.owner == importOwner(session) && it.preview != null } ?: return
        val file = staged.file ?: return
        if (staged.importing || staged.committing || staged.preview?.member_id == memberId) return
        previewImport(staged.copy(generation = ++importGeneration, importing = true, message = null), memberId, onAuthorizationError) { file }
    }

    private fun previewImport(
        started: ImportPresentation,
        memberId: String,
        onAuthorizationError: (Throwable) -> Unit,
        read: suspend () -> PickedImport,
    ) {
        val (owner, generation) = started
        importPresentation = started
        viewModelScope.launch {
            var file = started.file
            val result = runCatching {
                val picked = read().also { file = it }
                repo.previewMeasurementImport(owner.familyId, memberId, picked.bytes, picked.filename, picked.format)
            }
            if (generation != importGeneration || importPresentation?.owner != owner) return@launch
            val error = result.exceptionOrNull()
            if (error != null && OfflinePolicy.isSessionRejected(error)) {
                importGeneration++
                importPresentation = null
                onAuthorizationError(error)
                return@launch
            }
            importPresentation = ImportPresentation(
                owner = owner,
                generation = generation,
                importing = false,
                // "spans too much existing history" is the server's answer, in its own copy.
                message = result.exceptionOrNull()
                    ?.let { readBudgetMessage(it) ?: friendlyWriteError(it, "Couldn't read that file.") },
                preview = result.getOrNull() ?: started.preview,
                file = file.takeIf { result.isSuccess || started.preview != null },
            )
        }
    }

    /** Write the readings the user just reviewed. The run's person is immutable server-side —
     *  changing the person re-runs the preview instead, so the figures on screen stay true. */
    fun commitImport(
        session: Session,
        runId: String,
        onAuthorizationError: (Throwable) -> Unit = {},
        onDone: () -> Unit = {},
    ) {
        val owner = importOwner(session)
        val staged = importPresentation?.takeIf { it.owner == owner && it.preview != null } ?: return
        if (staged.committing) return
        val generation = ++importGeneration
        importPresentation = staged.copy(generation = generation, committing = true, message = null)
        viewModelScope.launch {
            val result = runCatching { repo.commitMeasurementImport(owner.familyId, runId) }
            if (generation != importGeneration || importPresentation?.owner != owner) return@launch
            val error = result.exceptionOrNull()
            if (error != null && OfflinePolicy.isSessionRejected(error)) {
                importGeneration++
                importPresentation = null
                onAuthorizationError(error)
                return@launch
            }
            importPresentation = ImportPresentation(
                owner = owner,
                generation = generation,
                importing = false,
                message = result.fold(
                    onSuccess = { importCommitMessage(it) },
                    onFailure = { readBudgetMessage(it) ?: friendlyWriteError(it, "Import failed.") },
                ),
                // A committed run is no longer staged; a failed one stays reviewable.
                preview = if (result.isSuccess) null else staged.preview,
                file = if (result.isSuccess) null else staged.file,
            )
            onDone()
        }
    }

    /** Dismiss a staged run without committing. There is no discard endpoint by design —
     *  abandonment IS the discard, and the server's expiry cron reaps the pending row. */
    fun clearImportPreview() {
        // A person change still being read must not bring the dismissed preview back.
        if (importPresentation?.importing == true) importGeneration++
        importPresentation = importPresentation?.copy(importing = false, preview = null, file = null)
    }

    internal fun importUiState(session: Session): ImportUiState {
        val current = importPresentation?.takeIf { it.owner == importOwner(session) }
        return ImportUiState(
            current?.importing == true,
            current?.message,
            current?.preview,
            current?.committing == true,
            current?.file?.bytes?.size?.toLong(),
        )
    }

    internal fun reconcileImportOwner(session: Session) {
        val current = importPresentation ?: return
        if (current.owner != importOwner(session)) dropImport()
    }

    /** Forgets the staged import and the picked file; a read still running publishes nothing. */
    private fun dropImport() {
        importGeneration++
        importPresentation = null
    }

    private fun importOwner(session: Session) = ImportUiOwner(
        accountId = session.me.id,
        familyId = session.activeFamilyId,
        memberId = session.selfMemberId,
        editable = canEdit(session),
        fileImportEnabled = session.flag("integration_file_import"),
    )

    /** Connect this device to LibreView (on-device CGM pull). [onDone] receives null on success,
     *  or a user-facing error to show inline. The LibreView password stays sealed on-device;
     *  only the pulled readings are sent to the server. Schedules the background pull on success. */
    fun connectCgm(
        session: Session,
        memberId: String,
        email: String,
        password: String,
        region: String,
        integrationsOwner: IntegrationsUiOwner? = null,
        onAuthorizationError: (Throwable) -> Unit = {},
        onDone: (String?) -> Unit,
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        if (cgmSyncing) return
        cgmSyncing = true
        cgmMessage = null
        viewModelScope.launch {
            val r = loginResult {
                repo.connectCgm(session, memberId, email.trim(), password, region.trim().ifBlank { null })
            }.getOrElse {
                com.dossiermd.data.CgmSyncResult(0, friendlyWriteError(it, "Could not connect."), it)
            }
            if (!isCurrent(claim)) return@launch
            if (rejectIntegrationsAction(claim, r.cause, onAuthorizationError)) return@launch
            cgmSyncing = false
            if (r.error == null) {
                Reminders.scheduleCgmSync(getApplication())
                cgmMessage = "Connected — pulled ${r.created} reading(s)."
                onDone(null)
            } else {
                onDone(r.error)
            }
        }
    }

    /** Manual "Sync now" for the on-device CGM. */
    fun syncCgm(
        session: Session,
        integrationsOwner: IntegrationsUiOwner? = null,
        onAuthorizationError: (Throwable) -> Unit = {},
        onDone: () -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        if (cgmSyncing) return
        cgmSyncing = true
        cgmMessage = null
        viewModelScope.launch {
            val r = loginResult { repo.syncCgm(session) }
                .getOrElse {
                    com.dossiermd.data.CgmSyncResult(0, friendlyWriteError(it, "Sync failed."), it)
                }
            if (!isCurrent(claim)) return@launch
            if (rejectIntegrationsAction(claim, r.cause, onAuthorizationError)) return@launch
            cgmMessage = r.error ?: "Synced — ${r.created} new reading(s)."
            cgmSyncing = false
            onDone()
        }
    }

    /** Disconnect the on-device CGM (wipes the sealed credentials + stops the background pull).
     *  [onDone] receives null on success, or a user-facing error to show inline (e.g. in the
     *  confirm dialog that requested the disconnect) on failure. */
    fun disconnectCgm(
        integrationsOwner: IntegrationsUiOwner? = null,
        onDone: (String?) -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        viewModelScope.launch {
            val result = runCatching { repo.disconnectCgm() }
            if (!isCurrent(claim)) return@launch
            val error = result.exceptionOrNull()?.let { friendlyWriteError(it, "Couldn't disconnect. Try again.") }
            if (error == null) {
                Reminders.cancelCgmSync(getApplication())
                // Stop the live service too. Its own controls live inside the "connected" card, so
                // leaving it running would strand a non-dismissible notification with no off-switch
                // anywhere in the UI. (disconnectCgm → clearCgm has already cleared the pref.)
                runCatching { CgmLiveService.stop(getApplication()) }
                if (!isCurrent(claim)) return@launch
                cgmMessage = null
            }
            onDone(error)
        }
    }

    /** Turn on on-device screen-time sync for the given person + run an initial sync. */
    fun enableScreenTime(
        session: Session,
        memberId: String,
        integrationsOwner: IntegrationsUiOwner? = null,
        onAuthorizationError: (Throwable) -> Unit = {},
        onDone: () -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        if (screenTimeSyncing) return
        screenTimeSyncing = true
        screenTimeMessage = null
        viewModelScope.launch {
            val r = loginResult { repo.enableScreenTime(session, memberId) }
                .getOrElse {
                    com.dossiermd.data.ScreenTimeSyncResult(0, friendlyWriteError(it, "Couldn't turn on."), it)
                }
            if (!isCurrent(claim)) return@launch
            if (rejectIntegrationsAction(claim, r.cause, onAuthorizationError)) return@launch
            screenTimeSyncing = false
            if (r.error == null) {
                Reminders.scheduleScreenTimeSync(getApplication())
                screenTimeMessage = "On — logged ${r.created} day(s) of screen time."
            } else {
                screenTimeMessage = r.error
            }
            onDone()
        }
    }

    /** Manual "Sync now" for on-device screen time. */
    fun syncScreenTime(
        session: Session,
        integrationsOwner: IntegrationsUiOwner? = null,
        onAuthorizationError: (Throwable) -> Unit = {},
        onDone: () -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        if (screenTimeSyncing) return
        screenTimeSyncing = true
        screenTimeMessage = null
        viewModelScope.launch {
            val r = loginResult { repo.syncScreenTime(session) }
                .getOrElse {
                    com.dossiermd.data.ScreenTimeSyncResult(0, friendlyWriteError(it, "Sync failed."), it)
                }
            if (!isCurrent(claim)) return@launch
            if (rejectIntegrationsAction(claim, r.cause, onAuthorizationError)) return@launch
            screenTimeMessage = r.error ?: "Synced — ${r.created} day(s) of screen time."
            screenTimeSyncing = false
            onDone()
        }
    }

    /** Turn off on-device screen-time sync (stops the background worker; keeps logged data).
     *  [onDone] receives null on success, or a user-facing error to show inline (e.g. in the
     *  confirm dialog that requested turning it off) on failure. */
    fun disableScreenTime(
        integrationsOwner: IntegrationsUiOwner? = null,
        onDone: (String?) -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        viewModelScope.launch {
            val result = runCatching { repo.disableScreenTime() }
            if (!isCurrent(claim)) return@launch
            val error = result.exceptionOrNull()?.let { friendlyWriteError(it, "Couldn't turn off screen time sync. Try again.") }
            if (error == null) {
                Reminders.cancelScreenTimeSync(getApplication())
                screenTimeMessage = null
            }
            onDone(error)
        }
    }

    /**
     * Opt in/out of glucose PUSHED by another app (see notify/GlucoseBroadcastReceiver).
     *
     * The target family+member is captured here, at opt-in, because the receiver fires about once
     * a minute and must resolve "whose reading is this?" with no session load and no network.
     * Turning it off clears the target so a stale member id can't outlive the choice.
     */
    fun setCgmBroadcast(
        session: Session,
        memberId: String?,
        on: Boolean,
        integrationsOwner: IntegrationsUiOwner? = null,
        onDone: () -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        viewModelScope.launch {
            runCatching {
                repo.tokens.duringLogin {
                    if (on && memberId != null) {
                        repo.tokens.setCgmBroadcastTarget(session.activeFamilyId, memberId)
                        repo.tokens.setCgmBroadcastEnabled(true)
                    } else {
                        repo.tokens.setCgmBroadcastEnabled(false)
                        repo.tokens.clearCgmBroadcastTarget()
                    }
                }
            }
            if (!isCurrent(claim)) return@launch
            onDone()
        }
    }

    /**
     * Opt in/out of the live foreground CGM pull, and pick its interval.
     *
     * The 15-minute worker is never cancelled for this; it stands down on its own while the
     * service's heartbeat is fresh, which is what guarantees we can never reach zero pollers.
     */
    fun setCgmLive(
        on: Boolean,
        intervalMin: Int,
        integrationsOwner: IntegrationsUiOwner? = null,
        onDone: () -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        viewModelScope.launch {
            runCatching {
                repo.tokens.duringLogin {
                    repo.tokens.setCgmLiveIntervalMin(intervalMin)
                    repo.tokens.setCgmLiveEnabled(on)
                }
            }
            if (!isCurrent(claim)) return@launch
            if (on) {
                // The 15-minute worker stays enqueued either way (it stands down on the
                // heartbeat), so a refused foreground start costs freshness, never all syncing.
                if (runCatching { CgmLiveService.start(getApplication()) }.isFailure) {
                    runCatching { repo.tokens.setCgmLiveEnabled(false) }
                    cgmMessage = "Couldn't start live sync — the regular 15-minute sync continues."
                }
            } else {
                runCatching { CgmLiveService.stop(getApplication()) }
            }
            if (!isCurrent(claim)) return@launch
            onDone()
        }
    }

    private suspend fun scheduleDeviceSyncs() {
        if (runCatching { repo.tokens.cgmConnected() }.getOrDefault(false)) {
            // The periodic worker is ALWAYS scheduled — never cancelled for the live service.
            // Cancelled periodic work does not survive a reboot, so cancelling it would leave a
            // window (reboot → next app open) with nothing polling at all, which is worse than
            // the double-poll it would avoid. Instead the worker stands down on its own while
            // the service's heartbeat is fresh (see CgmSyncWorker + liveSyncActive), which also
            // self-heals after process death, where onDestroy never runs.
            Reminders.scheduleCgmSync(getApplication())
            if (runCatching { repo.tokens.cgmLiveEnabled() }.getOrDefault(false)) {
                runCatching { CgmLiveService.start(getApplication()) }
            }
        }
        if (runCatching { repo.tokens.screenTimeEnabled() }.getOrDefault(false)) {
            Reminders.scheduleScreenTimeSync(getApplication())
        }
    }

    /** Re-apply the Data & background settings to the already-enqueued periodic work. Called by
     *  Settings when one of them changes: the schedulers use ExistingPeriodicWorkPolicy.UPDATE, so
     *  this rewrites the live WorkSpecs (interval + network constraint) straight away instead of
     *  leaving the old cadence running until the next app start. */
    fun applyBackgroundSettings() {
        viewModelScope.launch {
            runCatching {
                Reminders.schedule(getApplication())
                scheduleDeviceSyncs()
            }
        }
    }

    /** Sync directly if Health Connect access is already granted; otherwise ask the
     *  caller to launch the permission request (the result handler then calls [syncHealth]). */
    fun startSync(
        session: Session,
        integrationsOwner: IntegrationsUiOwner? = null,
        onAuthorizationError: (Throwable) -> Unit = {},
        requestPermissions: () -> Unit,
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        if (syncing) return
        viewModelScope.launch {
            val permissions = loginResult { repo.health.hasAllPermissions() }
            if (!isCurrent(claim)) return@launch
            if (rejectIntegrationsAction(claim, permissions.exceptionOrNull(), onAuthorizationError)) {
                return@launch
            }
            if (permissions.getOrDefault(false)) {
                syncHealth(session, integrationsOwner, onAuthorizationError)
            } else {
                requestPermissions()
            }
        }
    }

    /** The person asked for a sync while the automatic one ran, so that one says how it ended. */
    private var autoSyncReports = false

    /** Syncs if Health Connect shares a kind of reading now, and says so to [onAnswer]. The permission screen's own
     *  answer, [granted], is empty when it was closed with Back, whatever was allowed before, so it only stands in
     *  for a read that failed. */
    fun syncHealthIfShared(
        session: Session,
        integrationsOwner: IntegrationsUiOwner?,
        onAuthorizationError: (Throwable) -> Unit,
        granted: Set<String>,
        onAnswer: (shared: Boolean) -> Unit,
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        viewModelScope.launch {
            val shared = loginResult { repo.health.hasReadablePermissions() }.getOrDefault(repo.health.canReadAny(granted))
            if (!isCurrent(claim)) return@launch
            if (shared) {
                // Coming back to the app may have started the automatic sync first: it then reports like this one.
                if (syncing) { autoSyncReports = true; syncMessage = null }
                else syncHealth(session, integrationsOwner, onAuthorizationError)
            }
            onAnswer(shared)
        }
    }

    fun syncHealth(
        session: Session,
        integrationsOwner: IntegrationsUiOwner? = null,
        onAuthorizationError: (Throwable) -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        if (syncing) return
        syncing = true
        syncMessage = null
        syncJob = viewModelScope.launch {
            val result = loginResult { repo.syncHealth(session) }
            ensureActive()
            if (!isCurrent(claim)) return@launch
            if (rejectIntegrationsAction(claim, result.exceptionOrNull(), onAuthorizationError)) {
                return@launch
            }
            result
                .onSuccess { r ->
                    recordHealthSync(session, r.count, r.incremental, nights = r.sleepImported, moreToSend = r.moreToSend, unread = r.unread)
                    syncMessage = healthSyncMessage(r)
                }
                .onFailure { syncMessage = friendlyWriteError(it, "Sync failed.") }
            syncing = false
        }
    }

    private var syncJob: kotlinx.coroutines.Job? = null

    /** Stop the running Health Connect sync or re-import. What it has sent stays. */
    fun cancelHealthSync() {
        syncJob?.cancel()
        syncing = false
        syncMessage = "Sync cancelled. Everything sent so far is saved."
    }

    private fun healthSyncMessage(r: com.dossiermd.data.HealthSyncResult): String = when {
        healthSyncHasFigure(r) -> "Synced ${healthSyncFigure(r)} from Health Connect." + healthUnreadNote(r) + healthMoreNote(r) + healthRefusedNote(r)
        else -> healthSyncNothingNew(r)?.plus(healthUnreadNote(r) + healthMoreNote(r)) ?:
            "Health Connect has no data yet — no app has written to it. In your " +
                "health app (Samsung Health, OMRON connect, Google Fit, Fitbit…) turn " +
                "ON Health Connect sharing and open it once to sync. Tip: confirm in " +
                "Health Connect → Browse data, then sync here again."
    }

    /** Send the last year from Health Connect again, each reading in place of the stored one. */
    fun resyncHealth(
        session: Session,
        integrationsOwner: IntegrationsUiOwner? = null,
        onAuthorizationError: (Throwable) -> Unit = {},
    ) {
        val claim = claimIntegrationsAction(integrationsOwner) ?: return
        if (syncing) return
        syncing = true
        syncMessage = null
        syncJob = viewModelScope.launch {
            val result = loginResult { repo.resyncHealthFromScratch(session) }
            ensureActive()
            if (!isCurrent(claim)) return@launch
            if (rejectIntegrationsAction(claim, result.exceptionOrNull(), onAuthorizationError)) {
                return@launch
            }
            result
                .onSuccess { r -> recordHealthSync(session, r.count, false, nights = r.sleepImported, unread = r.unread); syncMessage = healthReimportMessage(r) }
                .onFailure { syncMessage = friendlyWriteError(it, "Re-import failed.") }
            syncing = false
        }
    }

    /** Silent background-style sync (no UI state churn) used on app resume when
     *  Health Connect access is already granted — powers automatic syncing. */
    fun autoSyncHealth(session: Session) {
        // A read-only viewer can't post readings (the batch endpoint 403s) — skip.
        if (syncing || session.selfMemberId == null || !canEdit(session)) return
        viewModelScope.launch {
            val login = repo.tokens.loginGeneration()
            // Automatic syncing is exactly what the Data & background settings govern: the health
            // job's own switch, and "Sync only on Wi-Fi" when we're on a metered network. The
            // manual paths (startSync/syncHealth/resyncHealth) stay ungated — an explicit tap is
            // the user choosing to spend the data.
            val wifiOnly = runCatching { repo.tokens.bgWifiOnly() }.getOrDefault(false)
            val jobHealth = runCatching { repo.tokens.bgJobHealthEnabled() }.getOrDefault(true)
            if (!jobHealth || !allowBackgroundRun(wifiOnly, isMetered(getApplication()))) return@launch
            if (loginResult { repo.health.hasReadablePermissions() }.getOrDefault(false)) {
                // Arm the loss-detection flag while access is confirmed, so the background
                // worker can notify if it's later revoked (see HealthSyncWorker).
                runCatching { repo.tokens.duringLogin(login) { repo.tokens.setHealthGranted(true) } }
                // A sync started by hand may have come first while the access was read, as when Health Connect hands
                // back to the app: two first syncs at once would store the same year twice.
                if (syncing || repo.tokens.loginGeneration() != login) return@launch
                syncing = true
                autoSyncReports = false
                syncJob = coroutineContext[kotlinx.coroutines.Job]
                loginResult { repo.syncHealth(session) }
                    .also { ensureActive() }
                    .onSuccess { r ->
                        recordHealthSync(session, r.count, r.incremental, nights = r.sleepImported, moreToSend = r.moreToSend, unread = r.unread)
                        if (autoSyncReports) syncMessage = healthSyncMessage(r)
                        else if (healthSyncHasFigure(r)) syncMessage = "Synced ${healthSyncFigure(r)}." + healthUnreadNote(r) + healthMoreNote(r) + healthRefusedNote(r)
                        else if (r.unread.isNotEmpty()) syncMessage = healthUnreadNote(r).trim()
                    }
                    .onFailure { if (autoSyncReports) syncMessage = friendlyWriteError(it, "Sync failed.") }
                syncing = false
            }
        }
    }

    /** Import cycle data from Health Connect if its (reproductive-health) permissions are
     *  already granted; otherwise ask the caller to launch the request (mirrors [startSync]).
     *  The result handler then calls [importCycle]. */
    fun startCycleImport(session: Session, memberId: String, requestPermissions: () -> Unit) {
        if (cycleImporting) return
        viewModelScope.launch {
            if (loginResult { repo.health.hasCyclePermissions() }.getOrDefault(false)) {
                importCycle(session, memberId)
            } else {
                requestPermissions()
            }
        }
    }

    /** Import the last [days] days of reproductive-health records into [memberId]'s cycle log. */
    fun importCycle(session: Session, memberId: String, days: Long = 180) {
        if (cycleImporting) return
        cycleImporting = true
        cycleImportMessage = null
        viewModelScope.launch {
            val until = java.time.Instant.now()
            val since = until.minus(java.time.Duration.ofDays(days))
            loginResult { repo.importCycleFromHealthConnect(session.activeFamilyId, memberId, since, until) }
                .onSuccess { cycleImportMessage = cycleImportSummary(it, days) }
                .onFailure { cycleImportMessage = friendlyWriteError(it, "Import failed.") }
            cycleImporting = false
        }
    }
}

/** The cycle import's receipt. "No cycle data found" only when Health Connect held none — a day
 *  that was found but could not be saved is never reported as missing (an import that saved
 *  nothing fails instead, and [MainViewModel.importCycle] shows why). Twin: iOS
 *  `MainViewModel.importCycle` (App/MainViewModel.swift) — same three receipts, "Apple Health" there. */
internal fun cycleImportSummary(result: com.dossiermd.data.CycleImportResult, days: Long): String = when {
    result.found == 0 -> "No cycle data found in Health Connect for the last $days days."
    result.imported < result.found ->
        "Imported ${result.imported} of ${result.found} day(s) from Health Connect. The rest could not be saved — try again."
    else -> "Imported ${result.imported} day(s) from Health Connect."
}
