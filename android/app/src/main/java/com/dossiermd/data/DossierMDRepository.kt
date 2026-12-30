package com.dossiermd.data

import android.annotation.SuppressLint
import com.dossiermd.DevLog
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.KnownOfflineApi
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineReplay
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.SavedCopyUnreadableException
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultKey
import com.dossiermd.data.offline.VaultSync
import com.dossiermd.data.offline.lacksFamilyKey
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.health.ScreenTimeManager
import java.io.IOException
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import kotlinx.coroutines.async
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import com.dossiermd.data.offline.VaultRefreshGuard
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.ResponseBody.Companion.toResponseBody
import com.dossiermd.ui.PendingTrackStore
import com.dossiermd.ui.WorkoutDraftStore

/** Twin: iOS FlagResolution and web FeatureFlagState.status. */
enum class FlagResolution { PENDING, ERROR, RESOLVED }

/** The signed-in user plus the unit/person we act on (their personal "self"), the caller's
 *  role in that unit, and its resolved display feature-flag map, matching
 *  web/src/lib/featureFlags.tsx and the iOS repository. Offline maps never grant live work. */
data class Session(
    val me: Me,
    val activeFamilyId: String,
    val selfMemberId: String?,
    val featureFlags: Map<String, Boolean> = emptyMap(),
    val role: String = "member",
    // Unit seat usage for the solo declutter (ui/Capabilities.kt). Nullable + defaulted:
    // a failed fetch means "not solo" — an error never hides a surface.
    val usage: UsageOut? = null,
    val featureFlagsLive: Boolean = true,
    val flagResolution: FlagResolution = FlagResolution.PENDING,
    // Twins: iOS Session / web FeatureFlagState. A failed recheck keeps display data,
    // but never admits a new write. sessionEpoch is the accepted login generation.
    val featureFlagsError: Boolean = false,
    val sessionEpoch: Long = 0,
    /** The server can't name the family's people without its key, so [selfMemberId] is only what the
     *  saved copy says. The shell reads the session again once the key is here. */
    val selfLocked: Boolean = false,
    /** Which person this login is was never read: nobody may be picked in their place. Only the
     *  server can say that a login has no person of its own; a saved copy may be from before it got one. */
    val selfUnknown: Boolean = false,
) {
    // A feature shows iff the operator flag resolves on AND the user hasn't
    // personally hidden it (Settings → Menu features). Twin: web useFeatureFlags composition.
    fun operatorFlag(key: String): Boolean = flagResolution == FlagResolution.RESOLVED && operatorFlagValue(featureFlags, key)
    fun flag(key: String): Boolean = operatorFlag(key) && key !in me.hidden_features

    /** Off for certain, not merely unread. For a section that may hold a warning: a failed flag
     *  read must not hide it. Twins: iOS `knownOff`, web `useOperatorFlagOff`. */
    fun knownOff(key: String): Boolean =
        key in me.hidden_features || (flagResolution == FlagResolution.RESOLVED && !operatorFlagValue(featureFlags, key))

    val canCreateApiKey: Boolean get() = featureFlagsLive && flag("public_api")

    // Role rank viewer < member < admin < owner — keep in sync with the web twin
    // (web/src/lib/roles.ts). UI trigger sites gate via ui/Roles.kt, not these directly.
    private val roleRank: Int
        get() = when (role) {
            "owner" -> 3
            "admin" -> 2
            "member" -> 1
            else -> 0 // viewer (read-only)
        }

    /** member+ — may create/edit/delete health data. False = read-only viewer. */
    val canEdit: Boolean get() = roleRank >= 1

    /** Synced onboarding progress (step key → "done"|"skipped"; an absent key = not started).
     *  Drives the welcome wizard's auto-open and the per-page setup prompts. */
    val onboarding: Map<String, String> get() = me.onboarding

    /** admin/owner — may manage the family (users, invites, integrations). */
    val canManage: Boolean get() = roleRank >= 2
}

/** Only explicit true in the resolved server map enables a flag; absence denies.
 * Session.operatorFlag enforces readiness. Twins: web/src/lib/featureFlags.tsx and
 * ios/DossierMD/Data/DossierMDRepository.swift `operatorFlagValue`. */
fun operatorFlagValue(featureFlags: Map<String, Boolean>, key: String): Boolean =
    featureFlags[key] == true

/** Frozen pre-v2 historical display defaults, ONLY for a decoded legacy vault snapshot.
 * Never used by live policy, written as v2, or used to admit a sweep/API-key mint.
 * Twin: ios/DossierMD/Data/DossierMDRepository.swift `legacyOfflineFeatureFlags`.
 * Web has no legacy native vault; the archive viewer owns its separate display snapshot. */
private fun legacyOfflineFeatureFlags(flags: Map<String, Boolean>): Map<String, Boolean> =
    listOf(
        "exercise", "exercise_classes", "nutrition", "supplements", "medications", "sleep",
        "journal", "cycle", "intimacy_log", "pregnancy", "immunizations", "growth", "labs",
        "episodes", "condition_hubs", "trigger_finder", "care_team", "caregiver", "newborn",
        "data_quality", "assessments", "measurements", "documents", "imaging_viewer", "family_history",
    ).associateWith { true } + flags // Explicit denials in the saved map still win.

/** Outcome of a Health Connect sync. [incremental] = we'd synced before (so a zero
 *  [count] means "no new data since last sync", not "Health Connect is empty"). */
/**
 * Outcome of a Health Connect sync.
 *
 * [count] is what the SERVER accepted; [submitted] counts the rows offered for filing —
 * cloud-skipped readings are excluded, they were never meant to file; [skippedCloud] counts
 * readings, nights and workouts a connected cloud account supplies instead. They differ because
 * `/measurements/batch` validates per row and SKIPS — a future-dated stamp from a watch with
 * clock skew, an unknown metric, an over-long `source_app`, a member id that no longer resolves —
 * and still answers 200, logging the skip server-side only. The receipt used to report the
 * device-side figure, so a partial import read as a complete one and the user had no reason to
 * re-run it.
 *
 * [sleepImported] counts the nights this sync added. [sleepFailed] / [workoutsFailed] count the
 * sleep sessions and workouts that did not upload — sent one item at a time, so each fails on its
 * own. A night already on the record (the server's 409) is neither new nor a failure.
 */
data class HealthSyncResult(
    val count: Int,
    val incremental: Boolean,
    val submitted: Int = count,
    val sleepImported: Int = 0,
    val sleepFailed: Int = 0,
    /** The health store held sleep in this window, whether or not any of it was new. */
    val sleepFound: Boolean = false,
    val workoutsFailed: Int = 0,
    val skippedCloud: Int = 0,
    /** Readings the server already holds, left out because the upload carried no family keys to
     *  replace them with. Not in [submitted]. */
    val skippedStored: Int = 0,
    /** Readings left on the phone because replacing them needs the family's keys and this device
     *  holds none right now ([needsVaultKeysToReplace]). Not offered, so not in [submitted]; they
     *  hold the cursor, and the next sync that has the keys sends them. */
    val heldForKeys: Int = 0,
    /** Items DossierMD refused for good: the same item gets the same answer on every sync. */
    val refused: List<RefusedHealthItem> = emptyList(),
    /** False when a part could not be read, or did not reach the server and still can. */
    val complete: Boolean = true,
    /** Older days are left: a later sync goes on with them. */
    val moreToSend: Boolean = false,
    /** The types Health Connect failed to hand over, as the Health Connect screen names them. */
    val unread: Set<String> = emptySet(),
    /** What ended the sync before the older days were sent, if a try soon after may get further. */
    val blockedBy: Exception? = null,
)

/** One reading, night or workout DossierMD refused, on [day] (or at that instant), and the reason it gave. */
data class RefusedHealthItem(val what: String, val day: String, val reason: String)

private fun refusedReading(row: MeasurementCreate, detail: MeasurementRejectionDetail) = RefusedHealthItem(
    what = com.dossiermd.ui.prettyMetric(row.metric_type, row.custom_metric),
    day = row.total_day ?: row.measured_at.orEmpty(),
    reason = if (detail.min != null && detail.max != null) {
        "must be between ${com.dossiermd.ui.entryBoundNumber(detail.min)} and ${com.dossiermd.ui.entryBoundNumber(detail.max)}"
    } else detail.message ?: "the value or unit is not valid",
)

/**
 * Whether the server can file [row] only with the family's keys. Two kinds of `overwrite` row need
 * them. A day's total (`steps`, `screen_time`) grows until the day is over, and without keys the
 * server keeps the figure it has and leaves the fuller one out. A custom series
 * (`metric_type = "other"`) is stored under a keyed index of its name, so an `overwrite` of one
 * cannot find the reading it replaces without them: sent keyless, marker or not, the server
 * refuses the WHOLE batch with 428 `vault_locked` and never files a duplicate beside the old
 * reading (app/services/measurement.py `find_overwrite_measurements`). Every other row (a
 * first-class reading, final once taken, or one that replaces nothing) goes up keyless.
 * Twin: iOS `needsVaultKeysToReplace`.
 */
internal fun needsVaultKeysToReplace(row: MeasurementCreate): Boolean =
    row.overwrite && row.metric_type in setOf("other", "steps", "screen_time")

/** How many of [rows] go in the next upload of at most [max]: never a part of the readings of one moment.
 *  The server merges two values of one reading, the later one winning, only when they come together.
 *  Twin: iOS `healthUploadCut`. */
internal fun healthUploadCut(rows: List<MeasurementCreate>, max: Int): Int {
    if (rows.size <= max) return rows.size
    var cut = max
    while (cut > 0 && rows[cut - 1].measured_at == rows[cut].measured_at) cut--
    return if (cut > 0) cut else max
}

/** One `screen_time` reading per day, stamped like every day total ([dayTotalStamp]), so that a
 *  summary by UTC day shows it on its own day. `total_day` keeps the day to one reading. */
internal fun screenTimeDrafts(
    days: List<Pair<java.time.LocalDate, Int>>,
    memberId: String,
    zone: ZoneId,
    until: Instant,
): List<MeasurementCreate> = days.map { (day, minutes) ->
    MeasurementCreate(
        member_id = memberId,
        metric_type = "screen_time",
        value = minutes.toDouble(),
        unit = "min",
        measured_at = DateTimeFormatter.ISO_INSTANT.format(com.dossiermd.health.dayTotalStamp(day, zone, until)),
        source = "device",
        overwrite = true,
        total_day = day.toString(),
    )
}

/** Outcome of a Health Connect cycle import: the days Health Connect held ([found]) and the days
 *  that reached the record ([imported]). Apart, so a day that could not be saved is never
 *  reported as a day that was not there. Twin: iOS `CycleImportResult` (Data/DossierMDRepository.swift). */
data class CycleImportResult(val found: Int, val imported: Int)

/** Outcome of an on-device CGM (LibreView) sync. [error] is user-facing; [cause] preserves a
 * swallowed transport failure so the active UI owner can still enforce a 401/403 hard cut. */
data class CgmSyncResult(val created: Int, val error: String?, val cause: Throwable? = null)

/** On-device CGM connection status for the Integrations UI (no credentials — those stay sealed). */
data class CgmStatus(
    val memberId: String?,
    val lastSync: String?,
    val lastError: String?,
    val readingCount: Int,
)

data class ScreenTimeSyncResult(val created: Int, val error: String?, val cause: Throwable? = null)

data class ScreenTimeStatus(
    val memberId: String?,
    val lastSync: String?,
    val lastError: String?,
)

/** Outcome of a quick-log write: reached the server, or — on a transport failure — captured
 *  into the encrypted offline queue for idempotent replay. Callers
 *  treat both as "saved"; the repository already toasts the offline case. */
enum class QuickLogOutcome { SYNCED, SAVED_OFFLINE, CAPTURED }

/** DossierMD refused a write whose sender waited for it. The entry stays on this device for review and
 *  the person has been told so: asking them to enter it again could record it twice. */
class RefusedForReviewException(cause: Throwable) : Exception(cause)

/** A finished sign-up and its one-time recovery phrase. [session] is null when the account was made
 *  but the session could not be read yet: the phrase is still shown, and the session is read again
 *  afterwards. [signInRequired] is set when the account was made but this device could not keep its
 *  session or keys: the phrase is still shown, then the person signs in. [keyProblem] is the server
 *  key check's own message when that is why the keys were not kept.
 *  TWIN: iOS Data/DossierMDRepository.swift `OpaqueRegisterOutcome`. */
data class RegisterOutcome(
    val session: Session?,
    val recoveryPhrase: String,
    val signInRequired: Boolean = false,
    val keyProblem: String? = null,
) {
    override fun toString() = "RegisterOutcome([redacted])"
}

/** A sign-up built on this device and started on the server, waiting for its finish (and the
 *  mailed code when [needsCode]). Holds the new keys: [wipe] when it is done with. */
class PendingSignup internal constructor(
    val email: String,
    val needsCode: Boolean,
    internal val finishIn: OpaqueRegisterFinishIn,
    internal val bundle: com.dossiermd.security.TnoCrypto.VaultKeyBundle,
    internal val recoveryPhrase: String,
    internal val epoch: com.dossiermd.security.TnoCrypto.SignedGrantEpochWire?,
) {
    fun wipe() {
        com.dossiermd.security.TnoCrypto.zeroize(bundle.dkStandard)
        com.dossiermd.security.TnoCrypto.zeroize(bundle.dkPrivate)
        com.dossiermd.security.TnoCrypto.zeroize(bundle.privVaultSeed)
        com.dossiermd.security.TnoCrypto.zeroize(bundle.privVaultPrivateSeed)
    }

    override fun toString() = "PendingSignup([redacted])"
}

/** Raised before sending any key bundle or recovery escrow to a custom / unpopulated server whose
 *  fingerprint has not yet been confirmed by the user. */
class ServerPinConfirmationRequiredException(
    val check: com.dossiermd.security.VaultCustody.ServerPinCheckResult.ConfirmationRequired,
) : IllegalStateException("Confirm server security keys before continuing.")

/**
 * The password (or Secret Key) did not open this account. Under the password-never-sent sign-in
 * the server answers every start alike and the mistake shows on this device, as a failed check
 * of that answer, so nothing more is sent. It is the same refusal as DossierMD's own 401 and
 * reads as one ([com.dossiermd.ui.INVALID_SIGNIN]), never as the check's own wording.
 * TWIN: iOS App/MainViewModel.swift `login` (`error is TnoCryptoError`).
 */
class InvalidSignInException : Exception(com.dossiermd.ui.INVALID_SIGNIN)

/** The server's freshly signed key epoch failed its check because this device's clock is off
 *  ([com.dossiermd.ui.epochOutsideDeviceClock]): still a refusal, but one the person can fix.
 *  TWIN: web api.ts `verifyServerKeys` ↔ iOS `DossierMDRepository.DeviceClockWrongError`. */
class DeviceClockWrongException :
    com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException(com.dossiermd.ui.DEVICE_CLOCK_WRONG)

/** The server named a `tno_mode` this build does not know ([tnoModeOf]). Guessing a mode could
 *  send a credential the wrong way, so the ceremony stops before anything is sent, with
 *  [SERVER_NEEDS_NEWER_APP]. A [com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException]
 *  so every ceremony's existing refusal path shows its message.
 *  TWIN: web api.ts ↔ iOS DossierMDRepository (ADR-0062). */
class ServerNeedsNewerAppException :
    com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException(SERVER_NEEDS_NEWER_APP)

/** "enforce" passes; anything else raises [ClientUpgradeState] and refuses. */
internal fun requireKnownTnoMode(value: Any?) {
    if (tnoModeOf(value) != TnoMode.UPDATE_REQUIRED) return
    ClientUpgradeState.raise()
    throw ServerNeedsNewerAppException()
}

/** Check the server's sign-in answer [ke2B64u] on this device. A failed check is a wrong password
 *  (or Secret Key), or an answer that is not this account's: [InvalidSignInException] either way. */
internal fun finishOpaqueSignIn(
    state: com.dossiermd.security.TnoCrypto.OpaqueClientLoginState,
    ke2B64u: String,
): com.dossiermd.security.TnoCrypto.OpaqueLoginFinishResult = try {
    com.dossiermd.security.TnoCrypto.opaqueClientFinishLogin(
        state,
        com.dossiermd.security.TnoCrypto.b64uDecode(ke2B64u),
    )
} catch (_: IllegalArgumentException) {
    throw InvalidSignInException()
}

/** Shown when a sign-in answered but this account's keys could not be unlocked on the device.
 *  The session is not kept, so the sign-in form says it.
 *  TWIN: iOS App/MainViewModel.swift `vaultUnlockFailedCopy` (identical string). */
const val VAULT_UNLOCK_FAILED = "Couldn't unlock your encryption keys on this device. Sign in again."

/** A sign-in whose vault unlock failed (security review: it used to be swallowed). Carries no
 *  cause on purpose: nothing from the key material or the failed unwrap travels with it. */
class VaultUnlockFailedException : IllegalStateException(VAULT_UNLOCK_FAILED)

/** The most readings one health batch carries. */
private const val HEALTH_BATCH = 2000

/** Local days in one slice of a first Health Connect import. Each finished slice is kept. */
private const val HEALTH_SLICE_DAYS = 14L

/** Single entry point the UI talks to (manual DI; held by [com.dossiermd.DossierMDApp]).
 *  Networking + auth + the Health Connect → encrypted-record sync. */
class DossierMDRepository(
    initialApi: ApiService,
    val tokens: TokenStore,
    val health: HealthConnectManager,
    // On-device CGM pull. Defaulted so existing construction sites need only add the credential
    // store (which needs a Context). See [connectCgm]/[syncCgm].
    val libre: LibreLinkUpClient = LibreLinkUpClient(),
    private val cgmCreds: CgmCredentialStore? = null,
    // Offline vault. Defaulted null so existing construction/test
    // sites are untouched; when wired (DossierMDApp) [api] gains the vault read-fallback and
    // the quick-logs gain offline capture. [appContext] is only for scheduling the replay
    // worker + the "saved offline" toast.
    private val vault: OfflineVault? = null,
    private val appContext: android.content.Context? = null,
    // Both entry points must use the dedicated transport, even when this repository leads the flight.
    @Volatile private var refreshClients: Network.Clients? = null,
    private val deleteVaultKey: () -> Unit = { VaultKey.delete() },
) {
    // Device cleanup state survives erasing the vault and clearing session tokens.
    // TWIN: iOS DossierMDRepository.swift `pending_export_cleanup_generation`.
    private val exportCleanupPrefs = appContext?.getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE)

    /** Test observer at the file-cleanup/acknowledgement boundary; called without state locks.
     *  TWIN: iOS DossierMDRepository.swift `beforeExportCleanupAcknowledged`. */
    @Volatile internal var beforeExportCleanupAcknowledged: (() -> Unit)? = null

    /** The live Retrofit client — wrapped in the offline read-fallback when the vault is wired
     *  ([OfflineFallbackApi]; a transparent pass-through otherwise). Reassigned when the API
     *  environment switches while logged out ([com.dossiermd.DossierMDApp.switchEnvironment]) —
     *  always read `repo.api` at call time, never cache the reference across a switch. */
    @Volatile
    var api: ApiService = wrapOffline(initialApi)
        private set

    /** The UNWRAPPED Retrofit client. The vault refresher + replay worker use this so an
     *  offline "fetch" can never be served from the vault and re-written as freshly synced. */
    @Volatile
    var rawApi: ApiService = initialApi
        private set

    /** Base URL of the active server environment (used for C3 server-key pinning). */
    val activeBaseUrl: String?
        get() = refreshClients?.baseUrl

    /** Swap in a client built against the newly-selected environment (logged-out only). */
    fun rebindApi(service: ApiService, clients: Network.Clients? = refreshClients) {
        refreshClients = clients
        clients?.let { tokens.configureRefresh(it.refreshService, it.baseUrl) }
        rawApi = service
        api = wrapOffline(service)
    }

    /** Asks the replay worker to send a held queue its owner just claimed ([reconcileHeldVault]).
     *  A property so a test can observe it: WorkManager is not initialised under Robolectric. */
    internal var scheduleSessionReplay: () -> Unit = {
        appContext?.let { OfflineReplay.schedule(it, com.dossiermd.data.offline.ReplayTrigger.SESSION_READY) }
    }

    /** Asks for a fresh drain after the person re-saved an entry DossierMD refused: the capture's own
     *  schedule keeps a drain that is waiting out a backoff. A property for the same reason as above. */
    internal var scheduleUserRetry: () -> Unit = {
        appContext?.let { runCatching { OfflineReplay.schedule(it, com.dossiermd.data.offline.ReplayTrigger.USER_RETRY) } }
    }

    /** Set by the replay drain when DossierMD answered a queued write with a 428 asking for vault
     *  keys this device did not hold: the drain stopped with every entry live. */
    private val replayAwaitingVaultKeys = java.util.concurrent.atomic.AtomicBoolean(false)

    internal fun noteReplayAwaitsVaultKeys() { replayAwaitingVaultKeys.set(true) }

    /** Called when vault keys become available (sign-in unlock, app unlock, the background wrap
     *  restored): a drain that stopped for want of them is asked to run again now, rather than
     *  waiting for WorkManager's backoff or the next capture. Once per stop.
     *  TWIN: iOS `DossierMDRepository.onVaultUnlocked`. */
    fun onVaultUnlocked() {
        if (replayAwaitingVaultKeys.getAndSet(false)) runCatching { scheduleSessionReplay() }
    }

    private fun wrapOffline(service: ApiService): ApiService =
        vault?.let {
            OfflineFallbackApi(KnownOfflineApi.wrap(service), it,
                publication = { synchronized(vaultSweepLock) { vaultPublication } },
                changed = ::refreshVaultDataset)
        } ?: service

    private companion object {
        // One lock for every repository: increments and compare-and-clear must be atomic.
        // Never held while deleting files or taking a vault lock. TWIN: iOS `exportCleanupLock`.
        val exportCleanupLock = Any()
        // How far back each incremental Health Connect sync re-reads, to catch readings that
        // source apps write with a back-dated timestamp after the cursor advanced.
        const val BACKFILL_LOOKBACK_DAYS = 3L
        // Label for the HealthDataSource row that on-device CGM readings are attributed to
        // (kind="device"; there's no CGM-specific SourceKind — the label carries the meaning).
        const val CGM_SOURCE_LABEL = "FreeStyle Libre (CGM)"
        // Throttle for the fire-and-forget vault refresh: loadSession runs on login,
        // app-foreground AND every background worker pass — don't re-GET the 11 datasets
        // more often than this.
        const val VAULT_REFRESH_MIN_INTERVAL_MS = 5 * 60_000L

        /** Waits before a failed top-up of one offline dataset is tried again. */
        val VAULT_TOP_UP_RETRY_MS = listOf(2_000L, 8_000L, 30_000L)
    }
    /**
     * The widget's saved policy status (status, band, target, summary delta)
     * retires with the saved summaries it was computed from, on the same measurement, target,
     * record, roster and replay changes; the facts stay until the next refresh asks again.
     * TWIN: iOS DossierMDRepository.retireWidgetPolicyStatus.
     */
    internal suspend fun retireWidgetPolicyStatus(familyId: String): Boolean {
        val changed = runCatching {
            tokens.updateWidgetSnapshot { json ->
                val snapshot = com.dossiermd.widget.WidgetSnapshot.parse(json)
                if (snapshot.familyId != familyId) null
                else snapshot.withoutPolicyStatus().takeIf { it != snapshot }?.toJson()
            }
        }.getOrDefault(false)
        if (changed) appContext?.let { com.dossiermd.widget.updateAllWidgets(it) }
        return changed
    }

    init {
        val owner = java.lang.ref.WeakReference(this)
        vault?.onSummariesRetired = { _, familyId ->
            CoroutineScope(Dispatchers.IO).launch { owner.get()?.retireWidgetPolicyStatus(familyId) }
        }
        vault?.unsentWork = { kept -> owner.get()?.let { repo -> kotlinx.coroutines.runBlocking { repo.unsentWork(kept) } }.orEmpty() }
        refreshClients?.let { tokens.configureRefresh(it.refreshService, it.baseUrl) }
        tokens.onReservedSessionFinalized = {
            owner.get()?.appContext?.let { context ->
                com.dossiermd.notify.Reminders.cancelHealthSync(context)
                com.dossiermd.notify.Reminders.cancelCgmSync(context)
                com.dossiermd.notify.Reminders.cancelScreenTimeSync(context)
                com.dossiermd.notify.CgmLiveService.stop(context)
                com.dossiermd.widget.pushWearPayload(context, com.dossiermd.widget.emptyWearPayload())
                // Render current storage after releasing the fence; never clear a later login.
                CoroutineScope(Dispatchers.IO).launch { com.dossiermd.widget.updateAllWidgets(context) }
            }
        }
        tokens.rejectionCleanupFactory = { reservation, refusal ->
            val repo = owner.get()
            val stamp = repo?.vault?.scopeStamp()
            val publication = repo?.let { synchronized(it.vaultSweepLock) { it.vaultPublication } }
            val cleanup: () -> Boolean = {
                if (repo != null && reservation.active) kotlinx.coroutines.runBlocking {
                    repo.endReservedVaultSession(reservation, stamp, publication) {
                        if (refusal.keepsOfflineData) repo.vault?.hold()
                        else {
                            val v = repo.vault
                            if (v?.heldUser() == null || v.heldUser() == v.activeScope()?.first) {
                                v?.wipeAll(); repo.deleteVaultKey(); v?.dataKey?.drop()
                            }
                        }
                    }
                } else false
            }
            cleanup
        }

    }


    // --- DIY condition hubs. Reads go straight through [api] (the offline
    // fallback serves the vaulted list/layout/last data). Writes are online-only: a transport
    // failure is reported, never queued.
    suspend fun saveHub(familyId: String, hubId: String, update: HubUpdate): HubSaveResult =
        saveHubLayout(KnownOfflineApi.wrap(rawApi), familyId, hubId, update)

    // TWIN: Swift hubAccessState; observes revocation from sibling hub/preview reads.
    fun hubAccessStates() = vault?.hubAccessStates

    /** Whom DossierMD refused to show, by (user, family). */
    fun refusedPeople() = vault?.refusedPeople?.states
    suspend fun readHubData(family: String, member: String, body: HubDataRequest): Pair<HubDataOut, String?> =
        (api as? OfflineFallbackApi)?.hubDataRead(family, member, body)
            ?: (api.hubData(family, member, body) to null)

    suspend fun openRecordExplanation(family: String, source: SourceRef) = RecordExplanationAccess(rawApi, vault).open(family, source)
    suspend fun readRecordExplanation(family: String, id: String) = RecordExplanationAccess(rawApi, vault).read(family, id)
    suspend fun deleteRecordExplanation(family: String, id: String) = RecordExplanationAccess(rawApi, vault).delete(family, id)
    suspend fun requestRecordExplanation(family: String, body: ExplanationCreate) = RecordExplanationAccess(rawApi, vault).create(family, body)
    suspend fun saveRecordExplanationQuestions(family: String, id: String, indices: List<Int>) = RecordExplanationAccess(rawApi, vault).saveQuestions(family, id, indices)
    suspend fun savedRecordExplanationQuestions(family: String, member: String, cursor: String? = null) = RecordExplanationAccess(rawApi, vault).savedQuestions(family, member, cursor)
    suspend fun offlineRecordExplanationQuestions(family: String, member: String) = RecordExplanationAccess(rawApi, vault).savedQuestionsOffline(family, member)
    suspend fun savedRecordComparison(family: String, source: SourceRef) = RecordExplanationAccess(rawApi, vault).savedComparison(family, source)
    suspend fun savedRecordExplanation(family: String, source: SourceRef) = RecordExplanationAccess(rawApi, vault).savedPrimary(family, source)
    fun explanationAuthorizationChanges() = vault?.explanationAuthorizationChanges
    fun explanationScopeStamp() = vault?.scopeStamp()

    suspend fun hasSession(): Boolean = tokens.hasSession()

    suspend fun requestSigninLink(email: String) = rawApi.requestSigninLink(SigninLinkRequest(email.trim()))
    suspend fun exchangeSigninLink(body: SigninLinkExchangeRequest): AttemptGrantOut = rawApi.exchangeSigninLink(body)

    /**
     * Check the active server's epoch + recovery key against bundled or persisted TOFU pins.
     * Fail closed: there is no "unknown" answer. An unknown server, an unreadable or invalid epoch
     * throws [com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException]; a transport
     * failure propagates. Every caller treats a throw as a refusal.
     */
    suspend fun checkServerPin(originUrl: String? = activeBaseUrl): com.dossiermd.security.VaultCustody.ServerPinCheckResult {
        val origin = originUrl ?: throw com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException()
        val epochOut = rawApi.vaultEpoch()
        val check = checkServerKeys(origin, epochOut.epoch, epochOut.pub_recovery)
        // After the key check, so only a server whose epoch reads and verifies (or awaits first-use
        // confirmation) can raise "Update required"; still before any credential is sent.
        requireKnownTnoMode(epochOut.tno_mode)
        return check
    }

    /**
     * ADR-0062: read the public `GET /client-policy` (no Authorization header) and say whether
     * this build is below the operator's floor. True = below, false = supported, null = could not
     * tell (offline, a non-200, bad JSON, an older server's 404, the 4 s deadline). Changes nothing.
     */
    suspend fun checkClientPolicy(): Boolean? = try {
        kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.SESSION_DEADLINE_MS) {
            com.dossiermd.data.clientBelowFloor(
                CLIENT_KIND, com.dossiermd.BuildConfig.VERSION_NAME, rawApi.clientPolicy().minimum_versions,
            )
        }
    } catch (cancelled: kotlinx.coroutines.CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        null
    }

    private fun checkServerKeys(
        origin: String,
        epochMap: Map<String, Any?>?,
        pubRecoveryB64u: String?,
    ): com.dossiermd.security.VaultCustody.ServerPinCheckResult {
        val epoch = com.dossiermd.security.VaultCustody.parseEpochMap(epochMap)
            ?: throw com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException()
        val check = try {
            com.dossiermd.security.VaultCustody.checkServerKeyPin(
                originUrl = origin,
                epoch = epoch,
                pubRecoveryB64u = pubRecoveryB64u,
                context = appContext,
            )
        } catch (_: Exception) {
            // An expired, malformed or badly signed epoch: not a pass. When this device's clock is
            // what puts the epoch outside its window, say so rather than blame the server's keys.
            if (com.dossiermd.ui.epochOutsideDeviceClock(System.currentTimeMillis() / 1000L, epoch.issuedAt, epoch.expiresAt)) {
                throw DeviceClockWrongException()
            }
            throw com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException()
        }
        if (check is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Verified) {
            com.dossiermd.security.VaultCustody.cacheEpoch(epoch, context = appContext, originUrl = origin)
        }
        return check
    }

    /** The gate in front of every key bundle (login, second factor, sign-up): only a verified
     *  server gets past it. Mismatch is final; a first-use server asks the person first. */
    private fun requireServerKeysVerified(epochMap: Map<String, Any?>?, pubRecoveryB64u: String? = null) {
        val origin = activeBaseUrl ?: throw com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException()
        when (val check = checkServerKeys(origin, epochMap, pubRecoveryB64u)) {
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Mismatch ->
                throw com.dossiermd.security.VaultCustody.ServerKeyPinMismatchException()
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.ConfirmationRequired ->
                throw ServerPinConfirmationRequiredException(check)
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Verified -> Unit
        }
    }

    /** Every sign-in and sign-up is saved here. Not cancellable once begun: a caller that is timed
     *  out meanwhile must learn the login that was saved, to give it up.
     *  TWIN: iOS `saveSignIn`. */
    private suspend fun saveSignIn(pair: TokenPair, login: Int): Int {
        currentCoroutineContext().ensureActive()
        return withContext(kotlinx.coroutines.NonCancellable) { tokens.save(pair, login) }
    }

    /**
     * After a sign-in saved its session: authenticate the server's keys, then unwrap this account's
     * vault keys with [muk] (the caller zeroizes it). Fail closed (and the swallowed-unlock
     * finding): on a refusal, a failure or a cancellation the session just saved is given up, so
     * nothing is stored, cached or sealed for that server and the reason reaches the sign-in form
     * (a kept session would open the app with a locked vault and no explanation).
     * [login] is the one that save began: nothing is stored or given up once another took its place.
     * TWIN: iOS Data/DossierMDRepository.swift.
     */
    private suspend fun unlockVaultAfterSignIn(muk: ByteArray, login: Int) {
        try {
            val vk = tokens.duringLogin(login) {
                val lockEnabled = tokens.biometricEnabled() || tokens.pinLockEnabled()
                val vk = rawApi.vaultKeys()
                requireServerKeysVerified(vk.vault_epoch)
                tokens.whileLogin(login) {
                    com.dossiermd.security.VaultCustody.unlockFromVaultKeys(
                        vk,
                        muk,
                        context = appContext,
                        appLockEnabled = lockEnabled,
                    )
                }
                vk
            }
            onVaultUnlocked()
            resealRecoveryCopiesInBackground(vk, login)
        } catch (error: Exception) {
            withContext(kotlinx.coroutines.NonCancellable) { runCatching { abandonSignIn(login) } }
            throw when {
                error is kotlinx.coroutines.CancellationException -> error
                // Pin refusals carry their own copy; a first-use server asks the person.
                error is com.dossiermd.security.VaultCustody.ServerKeyPinMismatchException ||
                    error is com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException ||
                    error is ServerPinConfirmationRequiredException -> error
                // Reads "can't reach DossierMD" on the form.
                OfflinePolicy.isUnreachable(error) -> error
                else -> VaultUnlockFailedException()
            }
        }
    }

    /** An email change left a 72-hour recovery copy under the old address: seal it again now the
     *  keys are open, for as long as [login] lasts. Twin of web `resealRecoveryCopiesInBackground`
     *  (lib/api.ts). */
    private fun resealRecoveryCopiesInBackground(vk: VaultKeysOut, login: Int) {
        if (vk.family_keys.orEmpty().none { it.recovery_escrow_stale }) return
        val origin = activeBaseUrl
        vaultScope.launch {
            tokens.duringLogin(login) {
                com.dossiermd.security.VaultCustody.resealStaleRecoveryCopies(
                    vk,
                    origin,
                    email = { rawApi.me().email },
                    pubRecovery = { rawApi.vaultEpoch().pub_recovery },
                    // Past this check the send is not cancellable.
                    send = { currentCoroutineContext().ensureActive(); setStrictTno(it) },
                    context = appContext,
                )
            }
        }
    }

    private suspend fun appLockArmed() = tokens.biometricEnabled() || tokens.pinLockEnabled()

    /**
     * Open this login's keys again with the password, keeping the session: a family's keys changed
     * ([VaultUnlockPrompt]). Nothing here ends the session, whatever fails: signing out would
     * delete the entries waiting to be sent. False when the server has no copy of [familyId]'s keys
     * for this login; a stored copy settles the prompt itself.
     * TWIN: web `api.unlockVaultInPlace` ↔ iOS `DossierMDRepository.unlockVaultInPlace`.
     */
    suspend fun unlockVaultInPlace(
        familyId: String,
        email: String,
        password: String,
        secretKey: String?,
        admission: () -> com.dossiermd.ui.SigninAttemptProof? = { null },
    ): Boolean =
        withContext(Dispatchers.Default) {
            val login = tokens.loginGeneration()
            val generation = tokens.sessionOwnerGeneration()
            // What can fail without the password comes first: a started proof is charged as an attempt.
            val vk = rawApi.vaultKeys()
            requireServerKeysVerified(vk.vault_epoch)
            val (proof, muk) = com.dossiermd.security.OpaqueAccount.reauthProofAndKey(email, password, secretKey) {
                val admitted = admission()
                rawApi.opaqueReauthStart(OpaqueProofStartIn(ke1 = it, preauth_nonce = admitted?.nonce, attempt_grant = admitted?.grant))
            }
            try {
                // Clears the charged attempt. The keys open without it.
                try {
                    rawApi.opaqueReauthFinish(OpaqueLoginFinishIn(proof.ceremonyId, proof.ke3))
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                }
                val lockEnabled = appLockArmed()
                // Storing the keys closes the dialog that started this, so the rest must not end with it.
                withContext(kotlinx.coroutines.NonCancellable) {
                    // Not into a phone that was locked, or a login that ended, while this ran.
                    val current = tokens.withSessionGeneration(generation) {
                        com.dossiermd.security.VaultCustody.unlockFromVaultKeys(vk, muk, appContext, lockEnabled)
                    }
                    if (!current) throw kotlinx.coroutines.CancellationException("Session changed")
                    keepNewVaultKeys()
                    resealRecoveryCopiesInBackground(vk, login)
                }
            } finally {
                com.dossiermd.security.TnoCrypto.zeroize(muk)
            }
            val copy = vk.family_keys.orEmpty().firstOrNull { it.family_id.equals(familyId, ignoreCase = true) }
            val held = com.dossiermd.security.VaultCustody.heldKeyEpoch(familyId)
            copy != null && held != null && held >= copy.key_epoch
        }

    /**
     * Whether this login can open [familyId]'s records here, asked of the server: one it still has to
     * be given is noted for the page ([VaultUnlockPrompt.blockOf]), and a sealed copy newer than what
     * is held asks for the password. [asked] = the person pressed the button, so the dialog opens,
     * even for a copy that did not open before; the page's own check raises the banner only. TWIN: iOS `checkFamilyKeys`.
     */
    suspend fun checkFamilyKeys(familyId: String, asked: Boolean = false) {
        val generation = tokens.sessionOwnerGeneration()
        val vk = rawApi.vaultKeys()
        tokens.withSessionGeneration(generation) {
            VaultUnlockPrompt.note(vk)
            val copy = vk.family_keys.orEmpty().firstOrNull { it.family_id.equals(familyId, ignoreCase = true) }
            val held = com.dossiermd.security.VaultCustody.heldKeyEpoch(familyId) ?: 0
            if (copy != null && held < copy.key_epoch) VaultUnlockPrompt.raise(familyId, copy.key_epoch, asked, quietly = !asked)
        }
    }

    /** New family keys are in memory: put them behind the app lock too, and let what waited go on.
     *  A failed seal costs one more password prompt after the next app unlock, nothing else. */
    private suspend fun keepNewVaultKeys() {
        try {
            if (appLockArmed()) tokens.resealVaultCustody()
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
        }
        onVaultUnlocked()
        com.dossiermd.ui.OfflineState.refreshReads()
    }

    /**
     * Ask for a key change of [familyId] ([FamilyKeyChange]). The password opens the owner's own
     * keys here (they sign the new copies) and its proof rides the request; the password itself is
     * never sent. Afterwards the attempt is [FamilyKeyChange.pending], also when the answer was
     * lost: the next status read tells which.
     * TWIN: web lib/familyKeyChange.ts `requestKeyChange` ↔ iOS `requestFamilyKeyChange`.
     */
    suspend fun requestFamilyKeyChange(
        familyId: String,
        email: String,
        password: String,
        secretKey: String?,
        secondFactor: suspend () -> com.dossiermd.ui.SecondFactor,
    ) = withContext(Dispatchers.Default) {
        val login = tokens.loginGeneration()
        val generation = tokens.sessionOwnerGeneration()
        val notPrepared = com.dossiermd.ui.KeyChangeCopy.NOT_PREPARED
        fun refuse(): Nothing = throw com.dossiermd.security.OpaqueAccount.Refusal(notPrepared)

        // Everything that can fail without the password comes before it: a started proof is
        // charged as an attempt until the request that carries it is accepted.
        val vk = rawApi.vaultKeys()
        val roster = rawApi.memberPublicKeys(familyId)
        val server = rawApi.vaultEpoch()
        val family = vk.family_keys.orEmpty().firstOrNull { it.family_id == familyId } ?: refuse()
        if (vk.has_secret_key && secretKey.isNullOrBlank()) {
            throw com.dossiermd.security.OpaqueAccount.Refusal("This account also needs its Secret Key to confirm your password.")
        }
        if ((com.dossiermd.security.VaultCustody.heldKeyEpoch(familyId) ?: 0) < family.key_epoch) {
            tokens.withSessionGeneration(generation) { VaultUnlockPrompt.raise(familyId, family.key_epoch, asked = true) }
            throw FamilyKeyChange.OldKeysException()
        }
        // A family without a 72-hour copy does not gain one here.
        val pubRecovery = server.pub_recovery?.takeIf { it.isNotBlank() && family.recovery_escrow_active && !family.strict_tno }
        requireServerKeysVerified(server.epoch, pubRecovery)
        val recoveryKey = pubRecovery?.let(com.dossiermd.security.TnoCrypto::b64uDecode)
        recoveryKey?.let {
            com.dossiermd.security.VaultCustody.verifyRecoveryKeyAgainstPin(activeBaseUrl ?: refuse(), it, appContext)
        }

        val (proof, muk) = com.dossiermd.security.OpaqueAccount.reauthProofAndKey(email, password, secretKey) {
            rawApi.opaqueReauthStart(OpaqueProofStartIn(ke1 = it))
        }
        val made = try {
            val keys = com.dossiermd.security.OpaqueAccount.openUserKeys(vk, muk)
            try {
                FamilyKeyChange.build(familyId, vk.user_id, email, family.key_epoch + 1, roster, keys.xwingSeed, keys.edSeed, recoveryKey)
            } finally {
                keys.wipe()
            }
        } catch (_: Exception) {
            refuse()
        } finally {
            com.dossiermd.security.TnoCrypto.zeroize(muk)
        }

        val mine = FamilyKeyChange.Pending(familyId, java.util.UUID.randomUUID().toString(), made.recoveryPhrase, false, vk.user_id, made.bundle)
        val grant: String
        val body: FamilyKeyChangeIn
        try {
            val factor = secondFactor()
            // Both sealed headers name the access token, so it is renewed now and not on the way.
            if (refreshAccess(reusePublished = false) != RefreshOutcome.OK) throw java.io.IOException("DossierMD is offline")
            val bearer = tokens.accessToken() ?: throw java.io.IOException("DossierMD is offline")
            val path = "/families/$familyId/key-change"
            grant = com.dossiermd.security.VaultCustody.grantHeaderForRequest(
                path, "POST", bearer, activeBaseUrl, appContext, includePrivate = true, includeBlindSeeds = true,
            ) ?: refuse()
            val newKeys = com.dossiermd.security.VaultCustody.sealForServer(made.bundle, path, "POST", bearer, activeBaseUrl, appContext) ?: refuse()
            body = FamilyKeyChangeIn(
                attempt_id = mine.attemptId,
                new_keys = newKeys,
                new_pub_vault_sig = made.pubVaultSig,
                new_pub_vault_private_sig = made.pubVaultPrivateSig,
                member_copies = made.copies,
                recovery_wrapped = made.recoveryWrapped,
                recovery_hsm_wrapped = made.recoveryHsmWrapped,
                opaque_ceremony_id = proof.ceremonyId,
                opaque_ke3 = proof.ke3,
                totp_code = factor.totpCode,
                passkey_handle = factor.passkey?.handle,
                passkey_assertion = factor.passkey?.assertion,
            )
            tokens.whileLogin(login) { FamilyKeyChange.publish(mine) }
        } catch (error: Throwable) {
            FamilyKeyChange.advance(mine, null) // cancelled just after it was published
            com.dossiermd.security.VaultCustody.wipeBundle(made.bundle)
            throw error
        }
        // On the repository's scope: leaving the screen must not lose the phrase of a change the
        // server may already be making.
        vaultScope.async {
            var knownBy: Long? = null
            try {
                rawApi.requestFamilyKeyChange(familyId, grant, body)
            } catch (error: Exception) {
                if (!com.dossiermd.ui.outcomeUnknown(error)) {
                    FamilyKeyChange.advance(mine, null)
                    throw error
                }
                knownBy = keyChangeClockMs() + FamilyKeyChange.LOST_ANSWER_GRACE_MS
            }
            vaultScope.launch { followFamilyKeyChange(mine, login, knownBy) }
        }.await()
    }

    private fun keyChangeClockMs() = System.nanoTime() / 1_000_000L

    /**
     * Follow the attempt to its end, whichever screen is showing. The phrase is dropped only on the
     * server's word: the attempt failed, or the server no longer tells about it and the family's
     * keys are not the ones made here. [knownBy] is set when the request's answer was lost.
     * Nothing is read or adopted while the app is locked.
     */
    private suspend fun followFamilyKeyChange(mine: FamilyKeyChange.Pending, login: Int, knownBy: Long?) {
        var refusedSince: Long? = null
        while (FamilyKeyChange.pending === mine) {
            kotlinx.coroutines.delay(FamilyKeyChange.POLL_MS)
            if (tokens.loginGeneration() != login) { FamilyKeyChange.advance(mine, null); return }
            val generation = tokens.sessionOwnerGeneration()
            val readAt = keyChangeClockMs()
            val attempt = try {
                if (tokens.accessToken() == null) continue
                rawApi.familyKeyChange(mine.familyId).attempt.also { refusedSince = null }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                if (!OfflinePolicy.isApiRejection(e, setOf(403, 404))) continue
                refusedSince = refusedSince ?: readAt
                null
            }
            fun end(message: String) = FamilyKeyChange.advance(mine, null, FamilyKeyChange.Ended(mine.familyId, message))
            val own = attempt?.takeIf { it.attempt_id == mine.attemptId }
            if (own?.status == "failed") {
                end(com.dossiermd.ui.KeyChangeCopy.failure(own.error))
                return
            }
            if (own == null) {
                // Another attempt may have replaced a finished one: the keys themselves tell.
                val used = try {
                    mine.isUsed(rawApi.vaultKeys())
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    continue
                }
                if (!used) {
                    val refused = refusedSince
                    if (refused != null) {
                        if (readAt - refused >= FamilyKeyChange.REFUSED_READS_MS) end(com.dossiermd.ui.KeyChangeCopy.failure("owner_changed"))
                    } else if (knownBy == null) {
                        end(com.dossiermd.ui.KeyChangeCopy.failure(null))
                    } else if (readAt >= knownBy) {
                        end(com.dossiermd.ui.KeyChangeCopy.NOT_RECEIVED)
                    }
                    continue
                }
            } else if (own.status != "done") {
                continue
            }
            val lockEnabled = appLockArmed()
            // This phone then doesn't ask for the password again; if it fails, the prompt does.
            val current = tokens.withSessionGeneration(generation) {
                runCatching {
                    com.dossiermd.security.VaultCustody.adoptChangedFamilyKeys(mine.userId, mine.bundle, appContext, lockEnabled)
                }
            }
            if (!current) continue // locked meanwhile: again once it is open
            if (FamilyKeyChange.advance(mine, mine.finished())) keepNewVaultKeys()
        }
    }

    /** The live account policy the sign-up form shows and accepts (never a constant). */
    suspend fun accountPolicy(): AccountPolicyOut = rawApi.accountPolicy()

    /** Android ALWAYS uses OPAQUE login (`/auth/opaque/login/start` -> `/finish`); never sends plaintext passwords. */
    suspend fun login(
        email: String,
        password: String,
        preauthNonce: String? = null,
        attemptGrant: String? = null,
        secretKey: String? = null,
    ): LoginOutcome {
        val cleanEmail = email.trim()
        val cleanSk = secretKey?.trim()?.takeIf { it.isNotEmpty() }
        return opaqueLogin(cleanEmail, password, cleanSk, preauthNonce, attemptGrant)
    }

    private suspend fun opaqueLogin(
        email: String,
        password: String,
        secretKey: String?,
        preauthNonce: String?,
        attemptGrant: String?,
    ): LoginOutcome {
        val login = tokens.loginGeneration()
        val state = com.dossiermd.security.TnoCrypto.opaqueClientStartLogin(
            password = password,
            userIdentity = email.lowercase(java.util.Locale.ROOT),
            secretKey = secretKey,
        )
        val startOut = rawApi.opaqueLoginStart(
            OpaqueLoginStartIn(
                email = email,
                ke1 = com.dossiermd.security.TnoCrypto.b64uEncode(state.ke1),
                preauth_nonce = preauthNonce,
                attempt_grant = attemptGrant,
            ),
        )
        val finished = finishOpaqueSignIn(state, startOut.ke2)
        val muk = finished.muk
        com.dossiermd.security.TnoCrypto.zeroize(finished.sessionKey)
        try {
            val r = rawApi.opaqueLoginFinish(
                OpaqueLoginFinishIn(
                    ceremony_id = startOut.ceremony_id,
                    ke3 = com.dossiermd.security.TnoCrypto.b64uEncode(finished.ke3),
                ),
            )
            if (r.totp_required && r.challenge != null) {
                com.dossiermd.security.VaultCustody.stashPendingTwofaMuk(muk, r.challenge)
                return LoginOutcome.Totp(r.challenge)
            }
            if (r.passkey_required && r.challenge != null) {
                com.dossiermd.security.VaultCustody.stashPendingTwofaMuk(muk, r.challenge)
                return LoginOutcome.Passkey(r.challenge)
            }
            unlockVaultAfterSignIn(muk, saveSignIn(r.tokenPair(), login))
            return LoginOutcome.Ok(loadSession())
        } finally {
            com.dossiermd.security.TnoCrypto.zeroize(muk)
        }
    }

    /**
     * End-to-end OPAQUE sign-up mirroring web `api.opaqueRegister` ([startSignup], then
     * [finishSignup] with no code: a server that mails a code needs the two steps):
     * - Verifies server-key pin (or raises [ServerPinConfirmationRequiredException] / [VaultCustody.ServerKeyPinMismatchException])
     * - Runs OPAQUE OPRF blind -> `/auth/opaque/register/start` -> vault-key generation & C2 v4 escrow seal -> `/auth/opaque/register/finish`
     * - Never transmits the plaintext password on any request.
     * - Returns the live session and the one-time 24-word recovery phrase.
     */
    suspend fun opaqueRegister(
        email: String,
        password: String,
        displayName: String,
        familyName: String,
        country: String,
        acceptance: AccountAcceptanceRequest,
        secretKey: String? = null,
        strictTno: Boolean = false,
        originUrl: String? = activeBaseUrl,
    ): RegisterOutcome = finishSignup(
        startSignup(email, password, displayName, familyName, country, acceptance, secretKey, strictTno, originUrl),
        emailCode = null,
    )

    /**
     * The first half of a sign-up: verify the server's keys, run the OPAQUE start and
     * build every key and the recovery phrase on this device. Nothing exists on the server until
     * [finishSignup]; when [PendingSignup.needsCode] it has mailed a code (if the address can
     * register) that the finish carries as `email_code`. Never transmits the password.
     */
    suspend fun startSignup(
        email: String,
        password: String,
        displayName: String,
        familyName: String,
        country: String,
        acceptance: AccountAcceptanceRequest,
        secretKey: String? = null,
        strictTno: Boolean = false,
        originUrl: String? = activeBaseUrl,
    ): PendingSignup {
        val cleanEmail = email.trim()
        val cleanSk = secretKey?.trim()?.takeIf { it.isNotEmpty() }
        val epochOut = rawApi.vaultEpoch()
        // Fail closed: no origin, no readable epoch or any error in the check refuses the sign-up
        // before a key is generated for this server.
        val pinOrigin = originUrl ?: throw com.dossiermd.security.VaultCustody.ServerKeyUnverifiedException()
        when (val pinCheck = checkServerKeys(pinOrigin, epochOut.epoch, epochOut.pub_recovery)) {
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Mismatch ->
                throw com.dossiermd.security.VaultCustody.ServerKeyPinMismatchException()
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.ConfirmationRequired ->
                throw ServerPinConfirmationRequiredException(pinCheck)
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Verified -> Unit
        }
        requireKnownTnoMode(epochOut.tno_mode)
        val epoch = com.dossiermd.security.VaultCustody.parseEpochMap(epochOut.epoch)
        val (blindScalar, blindedElement) = com.dossiermd.security.TnoCrypto.oprfBlind(
            password = password,
            secretKey = cleanSk,
        )
        val startOut = rawApi.opaqueRegisterStart(
            OpaqueRegisterStartIn(
                email = cleanEmail,
                blinded_element = com.dossiermd.security.TnoCrypto.b64uEncode(blindedElement),
                display_name = displayName.trim(),
                family_name = familyName.trim(),
                country = country.trim().uppercase(java.util.Locale.ROOT),
                acceptance = acceptance,
            ),
        )
        val (finishIn, bundle, recoveryPhrase) = com.dossiermd.security.VaultCustody.buildOpaqueRegistrationFinish(
            password = password,
            secretKey = cleanSk,
            email = cleanEmail,
            blindScalar = blindScalar,
            startOut = startOut,
            strictTno = strictTno,
            originUrl = pinOrigin,
            context = appContext,
        )
        return PendingSignup(cleanEmail, startOut.verification_required == true, finishIn, bundle, recoveryPhrase, epoch)
    }

    /**
     * Send the sign-up [pending] built, with the mailed [emailCode] when it asked for one. A wrong
     * code is the server's 400 and leaves [pending] usable for another try; once this returns, or
     * the server says the ceremony is spent, call [PendingSignup.wipe]. Returns the live session
     * and the one-time recovery phrase.
     */
    suspend fun finishSignup(pending: PendingSignup, emailCode: String?): RegisterOutcome {
        val login = tokens.loginGeneration()
        val finishIn = if (emailCode != null) pending.finishIn.copy(email_code = emailCode) else pending.finishIn
        val pair = rawApi.opaqueRegisterFinish(finishIn)
        val phrase = pending.recoveryPhrase
        // The account exists from here on: its one-time recovery phrase is returned whatever
        // happens next, or it would be lost. A session or keys this device could not keep are
        // dropped (no keys, no session) and the person signs in after saving the phrase. So is an
        // answer that came after another login began or ended, and that login is left alone.
        var keyProblem: String? = null
        var mine: Int? = null
        val kept = withContext(kotlinx.coroutines.NonCancellable) {
            try {
                val saved = saveSignIn(pair, login)
                mine = saved
                val lockEnabled = tokens.biometricEnabled() || tokens.pinLockEnabled()
                tokens.whileLogin(saved) {
                    com.dossiermd.security.VaultCustody.storeBundles(
                        incoming = listOf(pending.bundle),
                        epoch = pending.epoch,
                        context = appContext,
                        appLockEnabled = lockEnabled,
                    )
                }
                true
            } catch (e: Exception) {
                // The server key check's refusal is a SecurityException; keep its warning.
                if (e is SecurityException) keyProblem = e.message
                mine?.let { runCatching { abandonSignIn(it) } }
                false
            } finally {
                pending.wipe()
            }
        }
        if (!kept) return RegisterOutcome(session = null, recoveryPhrase = phrase, signInRequired = true, keyProblem = keyProblem)
        val session = try {
            loadSession()
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
        if (tokens.loginGeneration() != mine) return RegisterOutcome(session = null, recoveryPhrase = phrase, signInRequired = true)
        return RegisterOutcome(session = session, recoveryPhrase = phrase)
    }

    /**
     * Call `POST /auth/strict-tno` and atomically swap tokens if the server rotated `token_version`
     * and returned a fresh `TokenPair` (mirroring [changeOpaquePassword]).
     */
    suspend fun setStrictTno(body: StrictTnoIn): StrictTnoOut = credentialChangeLock.withLock {
        withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
            val before = tokens.refreshOwner()
            before?.let(tokens::beginCredentialChange)
            var published = false
            try {
                val res = kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    api.setStrictTno(body)
                } ?: throw java.io.InterruptedIOException("strict-tno update timed out")
                val pair = res.tokens
                if (pair != null && !pair.access_token.isNullOrBlank() && !pair.refresh_token.isNullOrBlank()) {
                    published = before != null && tokens.publishCredentialPair(before, pair)
                }
                res
            } finally {
                before?.let { tokens.endCredentialChange(it, published) }
            }
        }
    }

    /**
     * Change the password and carry THIS device's session on.
     *
     * The change bumps `token_version`, which kills every token the account holds — this device's
     * own included — and the server answers with a fresh pair minted under the new version.
     * Discarding it left the app on dead tokens: its next request 401'd, the refresh was refused
     * as DossierMD's own JSON 401, and the app signed out and wiped the offline vault and the
     * unsent queue.
     *
     * Published the way a refresh publishes, through [TokenStore.publishCredentialPair]: the same
     * login goes on, it is not a new sign-in. It publishes over whichever owner is current, so a
     * refresh that rotated the tokens while this call was in flight, or just before the save, does
     * not drop the pair; it refuses once the generation read BEFORE the call has changed, so a
     * sign-out, a lock or another sign-in that landed meanwhile is never overwritten. With the app
     * lock on, the publish re-seals the lock too ([TokenStore.saveRefreshed]).
     *
     * The credential-change fence ([TokenStore.beginCredentialChange]) is open for the whole call:
     * once the server commits, every other request's refresh is refused as revoked until this pair
     * publishes, and such a refusal is applied only if it does not.
     *
     * Not cancellable: once the server has committed, the pair in its answer is the only live
     * credential this device will get, so a dialog closed mid-flight must not abandon it. Bounded
     * by [OfflinePolicy.FORM_WRITE_DEADLINE_MS] instead. What a failure means is the
     * dialog's to say (`changePasswordFailureMessage`): a timeout, a 5xx or an answer that is not a
     * pair (a proxy's HTML 200 throws from Gson here) leaves the outcome unknown.
     *
     * One change at a time ([credentialChangeLock], shared with factor changes): the fence holds one slot per login, and the
     * dialog can be cancelled and reopened while a change is still on the wire. A second change
     * reset the first's fence and, failing, applied a refusal the first's pair was about to make
     * stale, wiping the session and its unsent work. The second now waits for the first to end
     * (bounded by its deadline), and the wait itself stays cancellable: nothing was sent yet.
     * TWIN: iOS Data/DossierMDRepository.swift changeOpaquePassword must serialise the same way.
     */
    private suspend fun sendPasswordChange(send: suspend (changeId: String) -> retrofit2.Response<TokenPair>) {
        sendChange("change-password", com.dossiermd.ui.PASSWORD_NOT_CHANGED) { id ->
            val r = send(id)
            if (!r.isSuccessful) throw retrofit2.HttpException(r)
            Unit to (r.body() ?: throw IOException("change-password answer carried no tokens"))
        }
    }

    /**
     * The one send of a change that replaces this device's session. Its ID is sealed on this device
     * first ([TokenStore.beginChange]), so an unknown outcome is not the end: the next refresh asks
     * the server, which answers with the session the change issued (null here: saved, but its answer
     * is gone) or rules the change out ([ChangeNotSaved] with [notSaved]). Still unreachable: the
     * original failure, with the session, the vault and the unsent queue kept, and every later
     * refresh asks again. The caller holds [credentialChangeLock] and has settled an earlier change.
     *
     * An answer without a pair is never accepted: the change replaced this device's session.
     * TWIN: web `recoverableChange` (shared browserSession.ts) ↔ iOS DossierMDRepository.sendChange.
     */
    private suspend fun <T : Any> sendChange(
        label: String,
        notSaved: String,
        send: suspend (changeId: String) -> Pair<T, TokenPair?>,
    ): T? {
        val before = tokens.refreshOwner() ?: throw IOException("no session")
        tokens.beginCredentialChange(before)
        var published = false
        val failure: Exception
        try {
            val id = tokens.beginChange(before) ?: throw IOException("session changed")
            try {
                val (result, pair) = kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { send(id) }
                    ?: throw java.io.InterruptedIOException("$label timed out")
                if (pair == null) throw IOException("$label answer carried no session")
                @Suppress("SENSELESS_COMPARISON") // Gson can leave non-null fields null
                if (pair.access_token.isNullOrBlank() || pair.refresh_token.isNullOrBlank()) {
                    throw IOException("$label answer carried no tokens")
                }
                published = tokens.publishCredentialPair(before, pair)
                if (!published) throw IOException("$label ended with its login")
                return result
            } catch (e: Exception) {
                // DossierMD's own refusal, except a 401: the session a committed change replaced
                // answers 401 too.
                if (e is retrofit2.HttpException && e.code() in 400..499 && e.code() != 401 &&
                    OfflinePolicy.isApiRejection(e, setOf(e.code()))) {
                    tokens.dropChange(before, id)
                    throw e
                }
                // Unsettled, a 401 must not read as a refusal of what the person typed.
                failure = if (e is retrofit2.HttpException && e.code() == 401) IOException("$label outcome unknown", e) else e
            }
        } finally {
            tokens.endCredentialChange(before, published)
        }
        if (!settlePendingChange()) throw failure
        val now = tokens.refreshOwner()
        if (now?.generation != before.generation || before.sessionId == null) throw failure
        if (now.sessionId == before.sessionId) {
            throw if (authRetry(failure, System.currentTimeMillis() / 1_000.0) != null) failure else ChangeNotSaved(notSaved)
        }
        return null
    }

    /** Ask the server about a change with no known outcome. False when it stays unknown. */
    private suspend fun settlePendingChange(): Boolean = withContext(Dispatchers.IO) {
        // The first round may only join a refresh that was already on the wire without the ID.
        repeat(2) {
            if (tokens.pendingChange() == null) return@withContext true
            val owner = tokens.refreshOwner() ?: return@withContext false
            try { kotlinx.coroutines.runInterruptible { tokens.refreshSession(owner) } }
            catch (_: IOException) { return@withContext false }
        }
        tokens.pendingChange() == null
    }

    /** Test seams: a change already built, for the tests of how it is sent. */
    @androidx.annotation.VisibleForTesting
    internal var preparedPasswordChange:
        (() -> Pair<VaultKeysOut, Pair<OpaqueChangePasswordFinishIn, com.dossiermd.security.OpaqueAccount.Credential>>)? = null

    @androidx.annotation.VisibleForTesting
    internal var preparedEmailChange: (() -> com.dossiermd.security.OpaqueAccount.EmailChange)? = null

    /**
     * The password change of a login whose password is never sent: an OPAQUE exchange on
     * this device proves [current], the record is rebuilt for [next] and the SAME keys are wrapped
     * again ([com.dossiermd.security.OpaqueAccount.changePasswordFinish]); neither password leaves
     * the device. [secondFactor] gives the enrolled factor right before the finish, which answers
     * with this device's replacement pair (published through the fence, [sendPasswordChange]). A
     * `stale_credential_version` refusal (another change landed first) runs the exchange once more.
     * Afterwards the vault is opened again with the new wraps; a failure there leaves the unlock
     * prompt, never an error.
     * TWIN: web lib/opaqueAccount.ts `changeOpaquePassword` ↔ iOS DossierMDRepository.changeOpaquePassword.
     */
    suspend fun changeOpaquePassword(
        email: String,
        current: String,
        next: String,
        admission: () -> com.dossiermd.ui.SigninAttemptProof? = { null },
        secondFactor: suspend () -> com.dossiermd.ui.SecondFactor,
    ): Unit = credentialChangeLock.withLock {
        // An earlier change with no known outcome first: a second one would replace its ID.
        if (!settlePendingChange()) throw IOException("an earlier change is unsettled")
        suspend fun attempt() {
            // Asked for first: a cancelled passkey prompt spends no attempt and no mailed code.
            val factor = secondFactor()
            val (vaultKeys, prepared) = preparedPasswordChange?.invoke() ?: beforeChange(com.dossiermd.security.OpaqueAccount.PASSWORD_CHANGE_NOT_PREPARED) {
                val vaultKeys = api.vaultKeys()
                if (vaultKeys.has_secret_key) throw com.dossiermd.security.OpaqueAccount.Refusal(com.dossiermd.security.OpaqueAccount.SECRET_KEY_UNAVAILABLE)
                val admitted = admission()
                vaultKeys to withContext(Dispatchers.Default) {
                    com.dossiermd.security.OpaqueAccount.changePasswordFinish(email, current, next, null, vaultKeys) { ke1, blinded ->
                        kotlinx.coroutines.runBlocking { api.opaqueChangePasswordStart(OpaqueChangePasswordStartIn(ke1, blinded, admitted?.nonce, admitted?.grant)) }
                    }
                }
            }
            val (finish, credential) = prepared
            try {
                val body = finish.copy(totp_code = factor.totpCode, passkey_handle = factor.passkey?.handle, passkey_assertion = factor.passkey?.assertion)
                withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
                    sendPasswordChange { id -> api.opaqueChangePasswordFinish(body.copy(change_id = id)) }
                    runCatching {
                        com.dossiermd.security.VaultCustody.unlockFromVaultKeys(
                            vaultKeys.copy(wrapped_user_keys = finish.wrapped_user_keys, wrapped_vk_journal = finish.wrapped_vk_journal),
                            credential.muk,
                            context = appContext,
                            appLockEnabled = tokens.biometricEnabled() || tokens.pinLockEnabled(),
                        )
                        onVaultUnlocked()
                    }
                }
            } finally {
                com.dossiermd.security.TnoCrypto.zeroize(credential.muk)
            }
        }
        try {
            attempt()
        } catch (e: retrofit2.HttpException) {
            if (e.code() != 409 || com.dossiermd.ui.httpDetailCode(e) != "stale_credential_version") throw e
            attempt()
        }
    }

    /**
     * Send an email change for a login whose password is never sent: the proof and the rebuilt
     * record ([com.dossiermd.security.OpaqueAccount.emailChange]) where the password was, and the
     * address in its stored form, which the record is built for.
     * TWIN: web lib/opaqueAccount.ts `opaqueEmailChangeFields` ↔ iOS DossierMDRepository.opaqueEmailChange.
     */
    suspend fun opaqueEmailChange(email: String, body: ChangeEmailRequest): retrofit2.Response<ChangeEmailStartOut> {
        val newEmail = com.dossiermd.security.OpaqueAccount.storedEmail(body.new_email)
        val change = preparedEmailChange?.invoke() ?: beforeChange(com.dossiermd.security.OpaqueAccount.EMAIL_CHANGE_NOT_PREPARED) {
            val vaultKeys = api.vaultKeys()
            if (vaultKeys.has_secret_key) throw com.dossiermd.security.OpaqueAccount.Refusal(com.dossiermd.security.OpaqueAccount.SECRET_KEY_UNAVAILABLE)
            withContext(Dispatchers.Default) {
                com.dossiermd.security.OpaqueAccount.emailChange(email, newEmail, body.current_password, null, vaultKeys) { ke1, blinded ->
                    kotlinx.coroutines.runBlocking { api.opaqueReauthStart(OpaqueProofStartIn(ke1, blinded, body.preauth_nonce, body.attempt_grant)) }
                }
            }
        }
        return api.changeEmail(
            body.copy(
                new_email = newEmail,
                current_password = "",
                opaque_ceremony_id = change.proof.ceremonyId,
                opaque_ke3 = change.proof.ke3,
                opaque_rebind = change.rebind,
                // Spent on the start of the proof.
                preauth_nonce = null,
                attempt_grant = null,
            ),
        )
    }

    /**
     * The steps of a password or email change before anything is changed. Their failures say so:
     * a wrong current password reads as the server's own 400 (as for every other form), and
     * anything else is [notPrepared], never "we couldn't confirm the change".
     * TWIN: web lib/opaqueAccount.ts (`PASSWORD_CHANGE_NOT_PREPARED`) ↔ iOS
     * DossierMDRepository.beforeChange.
     */
    private suspend fun <T> beforeChange(notPrepared: String, steps: suspend () -> T): T = try {
        steps()
    } catch (e: kotlinx.coroutines.CancellationException) {
        throw e
    } catch (e: com.dossiermd.security.OpaqueAccount.Refusal) {
        throw e
    } catch (_: com.dossiermd.security.OpaqueAccount.WrongPasswordException) {
        throw retrofit2.HttpException(
            retrofit2.Response.error<Any>(
                400,
                com.google.gson.JsonObject().apply { addProperty("detail", com.dossiermd.security.OpaqueAccount.WRONG_CURRENT_PASSWORD) }
                    .toString().toResponseBody("application/json".toMediaType()),
            ),
        )
    } catch (e: retrofit2.HttpException) {
        // DossierMD's own wait (429/503) keeps its retry handling; any other refusal is "not prepared".
        if (e.code() == 429 || e.code() == 503) throw e
        throw com.dossiermd.security.OpaqueAccount.Refusal(notPrepared)
    } catch (_: Exception) {
        throw com.dossiermd.security.OpaqueAccount.Refusal(notPrepared)
    }

    // ONE serial slot for every change that replaces this login's session: password and factor
    // changes share it, so two can never hold the credential-change fence at once.
    // TWIN: iOS Data/DossierMDRepository.swift credential-change chain.
    private val credentialChangeLock = kotlinx.coroutines.sync.Mutex()

    /** Two-factor setup: a reauthenticated form call (current password), not a session boundary.
     *  It writes only a pending secret on the server. */
    suspend fun twofaSetup(body: TwoFASetupRequest): TwoFASetupResponse = api.twofaSetup(body)

    /**
     * Initial enable, or the explicit "Get new recovery codes" reissue. The server retires every session and answers the caller's replacement as `.session`; it publishes
     * here through the credential-change fence, the way [changePassword]'s pair does, BEFORE the
     * codes and generation return to the one screen that asked. Never retried: null means two-factor
     * is on but the codes are lost with the answer, and new ones need an explicit reissue.
     * TWIN: web api.twofaEnable ↔ iOS DossierMDRepository.twofaEnable.
     */
    suspend fun twofaEnable(body: TwoFAEnableRequest): TwoFAEnableResponse? =
        replaceSession("2fa-enable") { id -> api.twofaEnable(body.copy(change_id = id)).let { it to it.session } }

    /** Turn two-factor off. The replacement session it answers publishes through the fence. */
    suspend fun twofaDisable(body: TwoFACodeRequest) {
        replaceSession("2fa-disable") { id ->
            val r = api.twofaDisable(body.copy(change_id = id))
            if (!r.isSuccessful) throw retrofit2.HttpException(r)
            Unit to r.body()?.session
        }
    }

    /** Bind the account to a new Secret Key. A normal return means the server now needs the key,
     *  also when its answer was lost. TWIN: web api.activateSecretKey ↔ iOS activateSecretKey. */
    suspend fun activateSecretKey(body: StrictTnoIn) {
        replaceSession("secret-key") { id -> api.setStrictTno(body.copy(change_id = id)).let { it to it.tokens } }
    }

    /** One session-replacing change that is not a password change, through [sendChange]. Not
     *  cancellable once sent: the pair is the only live credential. */
    private suspend fun <T : Any> replaceSession(label: String, send: suspend (changeId: String) -> Pair<T, TokenPair?>): T? =
        credentialChangeLock.withLock {
            // An earlier change with no known outcome first: a second one would replace its ID.
            if (!settlePendingChange()) throw IOException("an earlier change is unsettled")
            withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
                sendChange(label, com.dossiermd.ui.CHANGE_NOT_SAVED, send)
            }
        }

    /** The second step's half of [unlockVaultAfterSignIn]: the same pin gate and the same refusal,
     *  with the key the password step left behind, taken before the save clears it. A key that is
     *  gone is a failed unlock too, and saves nothing. */
    private suspend fun finishSecondStep(challenge: String, pair: TokenPair, login: Int) {
        val pendingMuk = com.dossiermd.security.VaultCustody.consumePendingTwofaMuk(challenge)
            ?: throw VaultUnlockFailedException()
        try {
            unlockVaultAfterSignIn(pendingMuk, saveSignIn(pair, login))
        } finally {
            com.dossiermd.security.TnoCrypto.zeroize(pendingMuk)
        }
    }

    /** The password step's unlock key lives five minutes. Checked BEFORE the code or the passkey
     *  is spent, so a step that could not unlock the vault sends nothing and starts again. The
     *  server's keys are checked here too, before the step sends anything (fail closed).
     *  TWIN: iOS App/MainViewModel.swift `serverKeysVerified`. */
    private suspend fun requireSecondStepCanUnlock(challenge: String) {
        if (!com.dossiermd.security.VaultCustody.hasPendingTwofaMuk(challenge)) throw VaultUnlockFailedException()
        when (val check = checkServerPin()) {
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Mismatch ->
                throw com.dossiermd.security.VaultCustody.ServerKeyPinMismatchException()
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.ConfirmationRequired ->
                throw ServerPinConfirmationRequiredException(check)
            is com.dossiermd.security.VaultCustody.ServerPinCheckResult.Verified -> Unit
        }
    }

    /** Second login step: exchange the challenge + an OTP/recovery code for a session. */
    suspend fun verifyTwofa(challenge: String, code: String): Session {
        val login = tokens.loginGeneration()
        requireSecondStepCanUnlock(challenge)
        finishSecondStep(challenge, api.twofaVerify(TwoFAVerifyRequest(challenge, code.trim())), login)
        return loadSession()
    }

    /** The options for the passkey check a correct password asked for. */
    suspend fun passkeyFactorBegin(challenge: String): PasskeyFactorOptionsOut {
        requireSecondStepCanUnlock(challenge)
        return api.passkeyFactorBegin(PasskeyFactorBeginRequest(challenge))
    }

    /** Second login step for a passkey-only account: joins the path behind [verifyTwofa]. */
    suspend fun passkeyFactorComplete(challenge: String, handle: String, assertionJson: String): Session {
        val login = tokens.loginGeneration()
        if (!com.dossiermd.security.VaultCustody.hasPendingTwofaMuk(challenge)) throw VaultUnlockFailedException()
        val credential = com.google.gson.JsonParser.parseString(assertionJson).asJsonObject
        finishSecondStep(challenge, api.passkeyFactorComplete(PasskeyFactorCompleteRequest(challenge, handle, credential)), login)
        return loadSession()
    }

    /** Resolve the active unit (the personal one by default) and the caller's self.
     *
     *  [callDeadlineMs] bounds EACH of the three session reads on its own (the recovery loop):
     *  one budget round all three could never be met on a link where every round trip takes 5–10 s,
     *  though each read answered. A read that runs out throws an `InterruptedIOException` — a
     *  transport failure by type, as `boundedRead` raises — never a `TimeoutCancellationException`,
     *  which a caller's `catch (CancellationException) { throw }` would take for its own
     *  cancellation. Null (every other caller) leaves the reads to the caller's own bound.
     *
     *  [background] is a read whose session the app does not adopt: a reminder check, a sync, a
     *  snapshot refresh. It neither ends another session read nor is ended by one. When a read the
     *  app adopts (or a profile save) starts meanwhile, that one decides the preferences and the
     *  vault, and this read leaves them alone. Of reads that overlap, only one that started later
     *  than the last to publish may publish. Twin: iOS `loadSession(background:)`. */
    private val flagGeneration = java.util.concurrent.atomic.AtomicLong()
    fun invalidateFeatureFlags() { flagGeneration.incrementAndGet() }
    private val readOrder = java.util.concurrent.atomic.AtomicLong()
    private val publishedRead = java.util.concurrent.atomic.AtomicLong()

    /** With no app lock, a new process gets its family keys back from the device's own wrap. A read the
     *  server must decrypt for (the reminder feed too) is refused without them. */
    internal suspend fun restoreBackgroundKeys() {
        val appLockOn = tokens.biometricEnabled() || tokens.pinLockEnabled()
        if (!appLockOn && appContext != null &&
            com.dossiermd.security.VaultCustody.restoreHardwareBackgroundWrap(appContext)
        ) {
            onVaultUnlocked()
        }
    }

    suspend fun loadSession(refreshVault: Boolean = true, applyPreferences: Boolean = true, callDeadlineMs: Long? = null, preferredFamilyId: String? = null, background: Boolean = false): Session {
        restoreBackgroundKeys()
        val login = tokens.loginGeneration()
        val flagsRequest = if (background) flagGeneration.get() else flagGeneration.incrementAndGet()
        val order = readOrder.incrementAndGet()
        val preferenceGeneration = tokens.displayGeneration()
        val preferenceRevision = when {
            !applyPreferences -> null
            background -> tokens.currentFormatRevision()
            else -> tokens.reserveFormatRevision(preferenceGeneration)
        }
        suspend fun <T : Any> bounded(read: String, call: suspend () -> T): T =
            if (callDeadlineMs == null) call()
            else kotlinx.coroutines.withTimeoutOrNull(callDeadlineMs) { call() }
                ?: throw java.io.InterruptedIOException("$read timed out after $callDeadlineMs ms")
        fun requireCurrent() {
            if (tokens.displayGeneration() != preferenceGeneration || (!background && flagsRequest != flagGeneration.get()))
                throw kotlinx.coroutines.CancellationException("Session changed")
        }
        val me = bounded("me") { rawApi.me() }
        requireCurrent()
        VaultUnlockPrompt.keepOnly(me.units.map { it.id })
        // Straight after /me, whatever [refreshVault] says: data held since this user's session
        // expired is theirs again, and anyone else's is wiped before this session can see it.
        // A claim stands even if a read below fails: this device still holds the round's tokens and
        // opens from the claimed snapshot (MainViewModel.openWithoutLiveSession). Only a round the
        // user abandons gives it back ([abandonSignIn], through [claimedHold]).
        val held = reconcileHeldVault(me.id, login)
        // Only the decoded live /me above can revoke a vault, never an unreachable read or
        // loadSessionOffline. Check the claimed scope before any later read or refresh can change it.
        // TWIN: ios/DossierMD/Data/DossierMDRepository.swift `loadSession`.
        currentCoroutineContext().ensureActive()
        withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
            val stamp = vault?.scopeStamp()
            val scope = stamp?.scope
            // An older user's answer must not wipe another account's active vault, even if it
            // switches AFTER this check: the generation is compared again under the vault lock.
            // Nor may an older background answer wipe a family adopted since it began.
            if (stamp != null && scope != null && scope.first == me.id && flagsRequest == flagGeneration.get() &&
                !OfflinePolicy.vaultFamilyStillMember(scope.second, me.units.map { it.id })) {
                wipeOfflineVaultIfScope(stamp)
            }
            if (held == HeldVault.DISCARDED) markExportCleanupPending()
            retryExportCleanup()
        }
        val unit = me.units.firstOrNull { it.id == preferredFamilyId }
            ?: me.units.firstOrNull { it.is_personal } ?: me.units.first()
        // A family whose key this phone doesn't hold opens too: its pages say why ([VaultUnlockPrompt]),
        // and Settings, Help and Support stay in reach. TWIN: iOS `loadSession`.
        val members = try {
            bounded("members") { rawApi.members(unit.id) }
        } catch (refused: retrofit2.HttpException) {
            if (background || !lacksFamilyKey(refused)) throw refused
            null
        }
        // Until the key is here the saved copy says which person this login is, so going offline
        // doesn't show someone else's records first.
        val self = if (members != null) members.firstOrNull { it.is_self }?.id
            else vault?.let { v -> withContext(Dispatchers.IO) { savedSelf(v, me.id, unit.id) } }
        requireCurrent()
        val flags = bounded("featureFlags") { rawApi.featureFlags(unit.id) }
        requireCurrent()
        // Seat capabilities for the solo declutter (ui/Capabilities.kt) remain optional:
        // null on failure means "not solo", so nothing is ever hidden by an error.
        // Bounded because it is the one call on the session path with NO vault fallback, so
        // offline it would otherwise sit on a dead socket after everything else has resolved.
        val usage = kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
            runCatching { rawApi.usage(unit.id) }.getOrNull()
        }
        currentCoroutineContext().ensureActive()
        requireCurrent()
        var newest = flagsRequest == flagGeneration.get()
        if (applyPreferences && newest) {
            val accepted = withContext(Dispatchers.Main.immediate) {
                newest = publishedRead.getAndUpdate { maxOf(it, order) } < order
                !newest || tokens.withDisplayGeneration(preferenceGeneration, preferenceRevision) { applySessionPrefs(me) }
            }
            if (!accepted && !background) throw kotlinx.coroutines.CancellationException("Profile changed")
            newest = newest && accepted
            if (newest) persistDisplayPrefs(me, preferenceGeneration, preferenceRevision!!)
        }
        // A cancelled or replaced owner must not schedule a replay or a sweep below.
        currentCoroutineContext().ensureActive()
        requireCurrent()
        val session = Session(me, unit.id, self, flags, unit.role ?: "member", usage, flagResolution = FlagResolution.RESOLVED, sessionEpoch = tokens.formEpoch.value, selfLocked = members == null, selfUnknown = members == null && self == null)
        // The claimed queue has entries waiting, and this session is what the replay was missing.
        if (held == HeldVault.RESUMED) runCatching { scheduleSessionReplay() }
        // Keep the offline snapshot fresh (background, throttled). Only while this login lasts: a
        // session read that a sign-out overtook would make the copy held for the next sign-in active.
        if (refreshVault && newest && flagsRequest == flagGeneration.get()) {
            tokens.withDisplayGeneration(preferenceGeneration) { if (!tokens.isEnding) refreshVaultSoon(session) }
        }
        return session
    }

    /** Account-wide display preferences that ride /me — applied identically whether the session
     *  came from the server or from the vault. */
    internal fun applySessionPrefs(me: Me) {
        // Apply the account's preferred timezone app-wide (date/time formatting).
        com.dossiermd.ui.DateFormatPrefs.apply(com.dossiermd.ui.accountFormatPreferences(me))
        // Apply the account's preferred temperature unit (°C/°F) app-wide.
        com.dossiermd.ui.TempUnitPrefs.set(me.temperature_unit)
        // Apply the account's synced measurement unit system (metric/imperial) app-wide.
        com.dossiermd.ui.UnitSystemPrefs.set(me.unit_system)
    }

    /** Persist confirmed Me under both token generation and the existing vault publication fence.
     * Callers capture generation BEFORE a request/launch, never after its response. */
    internal suspend fun persistDisplayPrefs(me: Me, generation: Long = tokens.displayGeneration(), revision: Long = tokens.reserveFormatRevision(generation)) {
        var publication: VaultRefreshGuard? = null
        var epoch: VaultRefreshGuard? = null
        tokens.withDisplayGeneration(generation, revision) {
            // TWIN: iOS persistDisplayPrefs. Retire only ME; dataset publications keep their owner.
            val retired = synchronized(vaultSweepLock) {
                epoch = vaultPublication
                val previous = mePublication
                mePublication = VaultRefreshGuard()
                publication = mePublication
                previous
            }
            retired.cancel()
        }
        val currentPublication = publication ?: return
        val currentEpoch = epoch ?: return
        val stamp = vault?.scopeStamp()
        try {
            if (!tokens.cacheAccountDisplay(AccountDisplaySnapshot(me.id, me.country, me.date_style, me.time_style, me.timezone), generation, revision)) return
            withContext(Dispatchers.IO) {
                tokens.withDisplayGeneration(generation, revision) {
                    currentEpoch.publish {
                        currentPublication.publish {
                            val v = vault
                            val scope = stamp?.scope
                            if (v != null && stamp != null && scope != null && scope.first == me.id) synchronized(v) {
                                v.requireScope(stamp)
                                v.write(me.id, scope.second, VaultDatasets.ME, gson.toJson(me))
                            }
                        }
                    }
                }
            }
        } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
        catch (_: Exception) { /* Best effort; the confirmed live session still owns its context. */ }
    }

    /** Owner-validated immutable context for headless display; never trust the old zone scalar. */
    private suspend fun storedDisplayPreferences(): com.dossiermd.ui.AccountFormatPreferences {
        val stamp = withContext(Dispatchers.IO) { vault?.scopeStamp() }
        val scope = stamp?.scope
        val snapshot = scope?.first?.let { tokens.accountDisplaySnapshot(it) }
        val me = withContext(Dispatchers.IO) {
            val v = vault ?: return@withContext null
            if (scope == null) return@withContext null
            val record = v.read(scope.first, scope.second, VaultDatasets.ME) ?: return@withContext null
            runCatching { gson.fromJson(record.first, Me::class.java) }.getOrNull()?.takeIf { it.id == scope.first }
        }
        if (vault?.scopeStamp() != stamp) return com.dossiermd.ui.AccountFormatPreferences()
        return me?.let { com.dossiermd.ui.accountFormatPreferences(it) }
            ?: snapshot?.let { com.dossiermd.ui.AccountFormatPreferences(it.country, it.dateStyle, it.timeStyle, it.timezone) }
            ?: com.dossiermd.ui.AccountFormatPreferences()
    }
    internal suspend fun storedDisplayContext(): com.dossiermd.ui.FormatContext =
        com.dossiermd.ui.resolveFormatContext(storedDisplayPreferences(), com.dossiermd.ui.deviceDisplayRuntime())
    // Headless callers retain this immutable context, never mutate the UI singleton.
    internal suspend fun applyStoredDisplayPrefs(): com.dossiermd.ui.FormatContext = storedDisplayContext()

    /** Whether [loadSessionOffline] has a snapshot to open (the active scope and its `me` file),
     *  checked without decrypting anything. */
    suspend fun hasOfflineSession(): Boolean =
        withContext(Dispatchers.IO) { vault?.hasActiveSnapshot(VaultDatasets.ME) == true }

    /**
     * Whether "View offline copy" has something to show behind Update required: this device
     * holds a session (signed in, app-locked included) AND [hasOfflineSession], the same
     * no-decrypt check the cold start uses before opening from the vault. Signed out, or nothing
     * saved, is false. It unlocks nothing: an armed app lock still comes first.
     */
    suspend fun canViewOfflineCopy(): Boolean = withContext(Dispatchers.IO) {
        runCatching {
            when (tokens.credentialState()) {
                is CredentialLoadState.Present, is CredentialLoadState.RefreshOnly, is CredentialLoadState.Locked ->
                    vault?.hasActiveSnapshot(VaultDatasets.ME) == true
                else -> false
            }
        }.getOrDefault(false)
    }

    /**
     * Build a session from the encrypted vault ALONE — no network, no waiting (returns null when
     * nothing has ever been synced on this install).
     *
     * This is what lets the app open at a pharmacy counter or in a basement clinic. [loadSession]
     * is network-FIRST and each of its calls falls back to the vault only after that call has
     * failed, so on a network that accepts connections and never answers it costs several socket
     * timeouts in a row — which is the "unlock hangs" bug. Callers race [loadSession] against
     * [OfflinePolicy.SESSION_DEADLINE_MS] and come here when it expires.
     *
     * Deliberately NOT a `usage` fetch: seat capabilities only declutter the UI, and a null usage
     * already means "not solo", so nothing is hidden by its absence (ui/Capabilities.kt).
     */
    suspend fun loadSessionOffline(): Session? = withContext(Dispatchers.IO) {
        val login = tokens.loginGeneration()
        val appLockOn = tokens.biometricEnabled() || tokens.pinLockEnabled()
        if (!appLockOn && appContext != null) {
            com.dossiermd.security.VaultCustody.restoreHardwareBackgroundWrap(appContext)
        }
        val flagsRequest = flagGeneration.incrementAndGet()
        val preferenceGeneration = tokens.displayGeneration()
        val preferenceRevision = tokens.reserveFormatRevision(preferenceGeneration)
        val v = vault ?: return@withContext null
        val stamp = v.scopeStamp()
        val (uid, fid) = v.activeScope() ?: return@withContext null
        val stored = v.read(uid, fid, VaultDatasets.ME) ?: return@withContext null
        val me = runCatching { gson.fromJson(stored.first, Me::class.java) }.getOrNull()
            ?: return@withContext null
        val unit = me.units.firstOrNull { it.id == fid } ?: return@withContext null
        val self = savedSelf(v, uid, fid)
        // A present but corrupt v2 snapshot cannot recover availability from legacy defaults.
        val flags = if (v.hasActiveSnapshot(VaultDatasets.FEATURE_FLAGS)) {
            readOfflineFlags(v, uid, fid, VaultDatasets.FEATURE_FLAGS)
        } else {
            readOfflineFlags(v, uid, fid, "feature_flags")?.let(::legacyOfflineFeatureFlags)
        }
        if (me.id != uid || v.scopeStamp() != stamp || flagsRequest != flagGeneration.get()) return@withContext null
        restoreUnsentWork(v, uid, login)
        val accepted = withContext(Dispatchers.Main.immediate) {
            tokens.withDisplayGeneration(preferenceGeneration, preferenceRevision) { applySessionPrefs(me) }
        }
        if (!accepted || tokens.displayGeneration() != preferenceGeneration || flagsRequest != flagGeneration.get()) return@withContext null
        // The banner the user asked for: "not connected, may not be the latest data".
        com.dossiermd.ui.OfflineState.markOffline(stored.second)
        Session(
            me,
            unit.id,
            self,
            flags ?: emptyMap(),
            unit.role ?: "member",
            null,
            featureFlagsLive = false,
            flagResolution = if (flags != null) FlagResolution.RESOLVED else FlagResolution.ERROR,
            sessionEpoch = tokens.formEpoch.value,
            selfUnknown = self == null,
        )
    }

    /** Gson otherwise coerces string booleans; match Swift's strict saved-map decoder. */
    private fun readOfflineFlags(v: OfflineVault, uid: String, fid: String, dataset: String): Map<String, Boolean>? {
        val json = v.read(uid, fid, dataset)?.first ?: return null
        return runCatching {
            val value = com.google.gson.JsonParser.parseString(json)
            require(value.isJsonObject)
            value.asJsonObject.entrySet().associate { (key, flag) ->
                require(flag.isJsonPrimitive && flag.asJsonPrimitive.isBoolean)
                key to flag.asBoolean
            }
        }.getOrNull()
    }

    /** The login's own person in the saved copy, unless the server has refused them since. Null
     *  doesn't mean that the login has none: the copy may be from before it got its person. */
    private fun savedSelf(v: OfflineVault, userId: String, familyId: String): String? {
        val people = readVault<List<MemberDto>>(v, userId, familyId, VaultDatasets.MEMBERS) ?: return null
        val refused = runCatching { v.refusedPeople.of(userId, familyId) }.getOrNull() ?: return null
        return people.firstOrNull { it.is_self }?.id?.takeIf { it !in refused }
    }

    private inline fun <reified T> readVault(
        v: OfflineVault,
        userId: String,
        familyId: String,
        dataset: String,
    ): T? {
        val json = v.read(userId, familyId, dataset)?.first ?: return null
        return runCatching {
            gson.fromJson<T>(json, object : com.google.gson.reflect.TypeToken<T>() {}.type)
        }.getOrNull()
    }

    /** What a session restore should do next — the ONE distinction that decides whether a user
     *  keeps their account and their offline snapshot (see [OfflinePolicy.isApiRejection]). */
    enum class RefreshOutcome {
        /** A fresh access token is in hand; the authed endpoints work. */
        OK,

        /** We couldn't reach DossierMD. The session is untouched — open offline and retry later. */
        OFFLINE,

        /** DossierMD itself rejected the refresh token (a JSON 401/403) — sign out for real. */
        REJECTED,

        /** DossierMD refused the refresh as `refresh_expired` ([RefreshRefusal.EXPIRED]): sign out,
         *  but hold the offline data for the same user's next sign-in ([endExpiredSession]). */
        EXPIRED,
        SIGN_IN_REQUIRED,
    }

    /** After a biometric unlock we hold only the refresh token (in memory); mint a fresh
     *  access token so the authed endpoints work. */
    suspend fun refreshAccess(
        deadlineMs: Long = OfflinePolicy.SESSION_DEADLINE_MS,
        reusePublished: Boolean = true,
    ): RefreshOutcome = withContext(Dispatchers.IO) {
        // On IO: refreshOwner takes TokenStore's session monitor, and an unlock calls this from Main.
        val owner = when (val state = tokens.credentialState()) {
            is CredentialLoadState.Present -> state.owner
            is CredentialLoadState.RefreshOnly -> state.owner
            else -> return@withContext RefreshOutcome.OFFLINE
        }
        if (tokens.requiresRefreshSignIn()) return@withContext RefreshOutcome.SIGN_IN_REQUIRED
        try {
            val result = OfflinePolicy.withDeadline(deadlineMs, tokens.deadlineScheduler) {
                kotlinx.coroutines.runInterruptible { tokens.refreshSession(owner, reusePublishedAccess = reusePublished) }
            } ?: return@withContext RefreshOutcome.OFFLINE
            currentCoroutineContext().ensureActive()
            when (result) {
                is TokenStore.RefreshResult.Refreshed -> if (tokens.accessForOwnerChecked(owner) != null) RefreshOutcome.OK else RefreshOutcome.OFFLINE
                is TokenStore.RefreshResult.Refused -> if (tokens.isRejectionFor(owner)) {
                    if (result.refusal == RefreshRefusal.EXPIRED) RefreshOutcome.EXPIRED else RefreshOutcome.REJECTED
                } else RefreshOutcome.OFFLINE
                TokenStore.RefreshResult.SignInRequired -> if (tokens.refreshOwner()?.generation == owner.generation && tokens.requiresRefreshSignIn())
                    RefreshOutcome.SIGN_IN_REQUIRED else RefreshOutcome.OFFLINE
                else -> RefreshOutcome.OFFLINE
            }
        } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
        catch (_: Exception) { RefreshOutcome.OFFLINE }
    }

    suspend fun credentialLoadState(): CredentialLoadState = tokens.credentialState()

    // TWIN: iOS prepareQueuedSend. Resolve pending auth before even the first health POST.
    internal suspend fun prepareQueuedSend(): Boolean {
        val state = credentialLoadState()
        if (state !is CredentialLoadState.Present && state !is CredentialLoadState.RefreshOnly) return false
        if (tokens.requiresRefreshSignIn()) return false
        return if (state is CredentialLoadState.RefreshOnly || tokens.hasPendingRefresh()) refreshAccess() == RefreshOutcome.OK else true
    }

    internal suspend fun queuedAuthRetryable(): Boolean = when (credentialLoadState()) {
        CredentialLoadState.Absent, is CredentialLoadState.Locked -> false
        else -> !tokens.requiresRefreshSignIn()
    }

    suspend fun beginReauthentication(leaveUnkept: Boolean = false): Boolean = withContext(Dispatchers.IO) {
        val owner = tokens.refreshOwner() ?: return@withContext false
        val reservation = tokens.reserveReauthentication(owner) ?: return@withContext false
        try {
            val publication = synchronized(vaultSweepLock) { vaultPublication }
            fun retain(): Boolean {
                if (vault == null) return true
                var retained = false
                val stamp = vault.scopeStamp()
                vault.withReservedScope(stamp, { reservation.active }) {
                    retained = vault.retainForReauthentication(stamp, leaveUnkept)
                }
                return retained
            }
            if (!retain() || !reservation.active) return@withContext false
            // The marker is durable. Retire only this owner's publications, then remove auth.
            if (!endReservedVaultSession(reservation, null, publication) {}) return@withContext false
            // A background write that was already on its way can have made the scope active again. Its
            // guard is retired now, so holding once more is final. TWIN: iOS beginReauthentication.
            if (vault?.activeScope() != null && !retain()) return@withContext false
            tokens.finishEnding(reservation)
        } finally { tokens.releaseEnding(reservation) }
    }

    internal var onReservedPublicationDetached: () -> Unit = {}

    private suspend fun endReservedVaultSession(reservation: TokenStore.EndingReservation,
        stamp: OfflineVault.ScopeStamp?, publication: VaultRefreshGuard?, dispose: () -> Unit): Boolean =
        withContext(Dispatchers.IO) {
            // Detach under the token fence, then wait for old disk publications off-lock.
            // A later login receives fresh guards before the old cancel can finish.
            var oldMe: VaultRefreshGuard? = null
            var oldSweep: kotlinx.coroutines.Job? = null
            var detached = false
            val owned = tokens.withEndingReservation(reservation) {
                synchronized(vaultSweepLock) {
                    if (vaultPublication === publication) {
                        oldMe = mePublication; oldSweep = vaultSweep
                        vaultSweep = null
                        vaultPublication = VaultRefreshGuard(); mePublication = VaultRefreshGuard()
                        lastVaultRefreshMs = 0L; claimedHold = null
                        detached = true
                    }
                }
            }
            if (!owned || !detached) return@withContext false
            onReservedPublicationDetached()
            oldSweep?.cancel()
            publication?.cancel(); oldMe?.cancel()
            if (vault != null && stamp != null) vault.withReservedScope(stamp, { reservation.active }, dispose)
            else if (reservation.active) { dispose(); true } else false
        }


    /** Sign out: best-effort server-side revoke of THIS device's session (needs the token,
     *  so it runs BEFORE the local clear; failure — offline, already-revoked — is ignored,
     *  and a short timeout keeps sign-out snappy on a dead network), then drop the local
     *  session. A password change with no known outcome is settled first: the session it issued
     *  is the one to revoke. Web twin: AuthProvider.logout. */
    suspend fun logout() {
        tokens.notifySessionEnding()
        runCatching {
            kotlinx.coroutines.withTimeoutOrNull(5_000) {
                if (tokens.pendingChange() != null) settlePendingChange()
                api.logout()
            }
        }
        // NonCancellable: the revoke above swallows a cancellation (the Activity finishing during a
        // stalled revoke), and the clear must not then throw on entry and leave the session on disk.
        withContext(kotlinx.coroutines.NonCancellable) { clearLocalSession() }
    }

    /** Clear every device-local trace of a session after the server has already rejected it —
     *  except offline data held for a signed-out user ([discardSessionData]): a cold start after an
     *  expiry and a cancelled sign-in both come through here, and neither is that user's to wipe. */
    suspend fun clearLocalSession() {
        // Even when the stored session could not be removed: the offline copy must still go.
        try { tokens.clear() } finally { discardSessionData() }
    }

    /** The unlock and the recovery loop found the session `refresh_expired`: hold the offline data
     *  FIRST and clear the tokens second, so a crash between the two leaves the data
     *  claimable rather than tokenless and active. Nothing can claim it in between: the vault takes
     *  no writes until the tokens are gone. Not cancellable: a half-ended session is worse. */
    suspend fun endExpiredSession() {
        tokens.notifySessionEnding() // Clear UI secrets before holding any repository data.
        withContext(Dispatchers.IO + kotlinx.coroutines.NonCancellable) {
            endVaultSession(thenEnd = { tokens.clear() }) { runCatching { vault?.hold() } }
        }
    }

    /** The sign-in screen's Cancel abandoned a round after its POST saved a session: clear what it
     *  saved. Data the round had already claimed back from a hold ([reconcileHeldVault] runs as soon
     *  as /me answers, with three reads still ahead) is held again, not wiped with the round's
     *  tokens — that round opened no session, so the data is still its user's to claim at their
     *  next sign-in. Everything else goes as [clearLocalSession] does. Does nothing once [login], the
     *  one the round saved, is no longer current: what is there then is not the round's.
     *  TWIN: iOS DossierMDRepository.swift `abandonSignIn()`. */
    suspend fun abandonSignIn(login: Int = tokens.loginGeneration()) {
        if (tokens.loginGeneration() != login) return
        if (withContext(Dispatchers.IO) { keepsEntriesWhenAbandoned() }) endExpiredSession()
        else {
            // A /me answer can claim the hold between the check above and the clear, never after it.
            suspend fun endData() {
                if (withContext(Dispatchers.IO) { keepsEntriesWhenAbandoned() }) retainOfflineVault() else discardSessionData()
            }
            val cleared = try { tokens.clearLogin(login) } catch (error: Exception) {
                if (tokens.loginGeneration() != login) endData()
                throw error
            }
            if (cleared) endData()
        }
    }

    /** Whether [abandonSignIn] would hold the offline copy and the unsent entries again: this sign-in
     *  claimed them from a hold. TWIN: iOS DossierMDRepository.swift `keepsEntriesWhenAbandoned()`. */
    fun keepsEntriesWhenAbandoned(): Boolean {
        val claimed = synchronized(vaultSweepLock) { claimedHold } ?: return false
        return vault?.activeScope()?.first == claimed
    }

    /** The app opened: the person has their entries back, and a later sign-out deletes like any other.
     *  TWIN: iOS DossierMDRepository.swift `endClaim()`. */
    fun endClaim() = synchronized(vaultSweepLock) { claimedHold = null }

    // --- Offline vault ------------------------------------------------

    /** Explicit sampled offline readings and their stored timestamp; never a live/exact read.
     * Callers must keep this provenance and must not infer complete history or statistics.
     * Refused when DossierMD refuses to show [memberId] ([com.dossiermd.data.offline.RefusedPeople]). */
    internal suspend fun cachedMeasurements(accountId: String, familyId: String, memberId: String): Pair<List<MeasurementOut>, Long>? =
        withContext(Dispatchers.IO) {
            val store = vault ?: return@withContext null
            val identity = accountId to familyId
            if (store.activeScope() != identity) return@withContext null
            store.refusedPeople.of(accountId, familyId)[memberId]?.let { throw com.dossiermd.data.offline.personRefusal(it) }
            try {
                val cached = store.read(accountId, familyId, VaultDatasets.MEASUREMENTS)
                    ?: if (store.hasSnapshot(accountId, familyId, VaultDatasets.MEASUREMENTS)) throw SavedCopyUnreadableException()
                    else return@withContext null
                val rows = AppGson.fromJson<List<MeasurementOut?>>(cached.first,
                    object : com.google.gson.reflect.TypeToken<List<MeasurementOut?>>() {}.type)
                    ?: return@withContext null
                if (cached.second <= 0 || rows.any { it == null || it.id.isNullOrBlank() ||
                        it.member_id.isNullOrBlank() || it.metric_type.isNullOrBlank() ||
                        it.measured_at.isNullOrBlank() || it.source.isNullOrBlank() }) return@withContext null
                if (store.activeScope() != identity) return@withContext null
                rows.filterNotNull() to cached.second
            } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
            } catch (unreadable: SavedCopyUnreadableException) { throw unreadable
            } catch (_: Exception) { null }
        }

    private val vaultScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    // The whole-vault sweep's lifecycle, all guarded by
    // [vaultSweepLock]: when a sweep last COMPLETED, the sweep [refreshVaultSoon] has in flight, and
    // the publication guard every refresh started for the current sign-in writes through.
    // [wipeOfflineVault] retires the guard and resets the other two.
    private val vaultSweepLock = Any()
    private var lastVaultRefreshMs = 0L
    private var vaultSweep: kotlinx.coroutines.Job? = null
    private val vaultTopUps = HashMap<String, kotlinx.coroutines.Job>()
    private var vaultPublication = VaultRefreshGuard()
    private var mePublication = VaultRefreshGuard()
    // The user whose held data [reconcileHeldVault] claimed, until the app opens ([endClaim]) or the
    // vault next ends a session ([endVaultSession]): what [abandonSignIn] holds again. The same lock guards it.
    // TWIN: iOS DossierMDRepository.swift `claimedHold`.
    private var claimedHold: String? = null

    /** Background, throttled snapshot refresh — fire-and-forget; failures leave old files.
     *  Deliberately NOT gated by the Data & background settings: the offline vault's refresh
     *  triggers are binding, and the mostly-on-cellular user is exactly the one who needs the
     *  offline vault fresh.
     *
     *  One sweep at a time: the throttle is stamped when a sweep COMPLETES, so while one is running
     *  a second request (sign-in's loadSession and the ON_START hook land together) is dropped here
     *  rather than starting a second whole-vault fetch. */
    fun refreshVaultSoon(session: Session) {
        if (!session.featureFlagsLive || session.flagResolution != FlagResolution.RESOLVED) return
        val v = vault ?: return
        val uid = session.me.id
        val fid = session.activeFamilyId
        synchronized(vaultSweepLock) {
            val publication = vaultPublication
            // Arm the offline scope on EVERY call, ahead of the throttle: it is one small local
            // write with no network cost, and it is what makes [offlineQueue] exist. Behind the
            // throttle, a sign-out and sign-in inside five minutes left no scope and so no queue —
            // quickLog then refused every offline save, and dropped a cancelled one without a word.
            // Off the caller's thread (loadSession and the ON_START hook run on Main; this is disk
            // I/O under the vault's monitor, which a read holds across a Keystore decrypt), and
            // through the guard, so a sign-out that gets there first wins.
            vaultScope.launch {
                runCatching { publication.publish { if (v.activeScope() != (uid to fid)) v.setActiveScope(uid, fid) } }
            }
            if (vaultSweep?.isActive == true) return
            if (System.currentTimeMillis() - lastVaultRefreshMs < VAULT_REFRESH_MIN_INTERVAL_MS) return
            vaultSweep = vaultScope.launch { runCatching { refreshVaultNow(session, publication) } }
        }
    }

    /**
     * Re-snapshot the ONE vault dataset a successful mutation just changed — background,
     * fire-and-forget, and deliberately NOT subject to the 5-minute whole-vault throttle
     * (the offline vault design lists "after any successful mutation of a vaulted dataset" as its
     * own trigger). A reading typed a minute before losing signal has to be in the snapshot the
     * user then opens, and one dataset is one request, not eleven. A later change of the same dataset
     * replaces a read still under way: that one may lack it, and records can be many pages.
     */
    fun refreshVaultDataset(dataset: String) {
        val v = vault ?: return
        val scope = v.activeScope() ?: return
        // The sign-in this top-up belongs to. A wipe retires it and waits out a write already sealing,
        // so the one dataset cannot come back — nor a fresh Keystore key be minted for it — after a
        // sign-out that landed while it was on the wire.
        val publication = synchronized(vaultSweepLock) { vaultPublication }
        val topUp = vaultScope.launch(start = kotlinx.coroutines.CoroutineStart.LAZY) {
            // A top-up that fails leaves the version before the save as the offline copy, so it is
            // tried again a few times. A newer sign-in, or a wipe, ends it.
            for (wait in listOf(0L) + VAULT_TOP_UP_RETRY_MS) {
                kotlinx.coroutines.delay(wait)
                val done = try {
                    VaultSync.refreshDataset(rawApi, v, scope.first, scope.second, dataset, publication)
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    false
                }
                if (done) return@launch
            }
        }
        synchronized(vaultSweepLock) { vaultTopUps.put(dataset, topUp) }?.cancel()
        topUp.start()
    }

    /**
     * Keep one day's unsaved journal words in the active vault, or forget them (null). They share the
     * offline queue's fate: held for the same user when a session expires, wiped at sign-out, an
     * account switch or a duress unlock. With no vault nothing is stored. Written in call order.
     * TWIN: iOS DossierMDRepository.keepJournalDraft.
     */
    internal fun keepJournalDraft(userId: String, familyId: String, memberId: String, day: String, draft: com.dossiermd.ui.StoredJournalDraft?) {
        val v = vault ?: return
        val publication = synchronized(vaultSweepLock) { vaultPublication }
        val dataset = com.dossiermd.data.offline.VaultDatasets.journalDraft(memberId, day)
        vaultScope.launch(journalDraftLane) {
            runCatching {
                publication.publish {
                    if (v.activeScope() != (userId to familyId)) return@publish
                    if (draft == null) v.remove(userId, familyId, dataset) else v.write(userId, familyId, dataset, gson.toJson(draft))
                }
            }
        }
    }

    /** Every day with unsaved words for this person, newest first, and the days whose words are there
     *  but do not open. TWIN: iOS DossierMDRepository.journalDrafts. */
    internal suspend fun journalDrafts(userId: String, familyId: String, memberId: String): com.dossiermd.ui.StoredJournalDrafts =
        withContext(journalDraftLane) {
            val v = vault?.takeIf { it.activeScope() == (userId to familyId) } ?: return@withContext com.dossiermd.ui.StoredJournalDrafts()
            val prefix = com.dossiermd.data.offline.VaultDatasets.journalDraft(memberId, "")
            val kept = mutableListOf<Pair<String, com.dossiermd.ui.StoredJournalDraft>>()
            val unreadable = mutableListOf<com.dossiermd.ui.UnreadableJournalDraft>()
            for (dataset in v.datasetFiles(userId, familyId, prefix).sortedDescending()) {
                val day = dataset.removePrefix(prefix)
                when (val found = v.open(userId, familyId, dataset)) {
                    com.dossiermd.data.offline.SavedFile.Absent -> Unit
                    is com.dossiermd.data.offline.SavedFile.CannotOpen -> unreadable += com.dossiermd.ui.UnreadableJournalDraft(day, found.damaged)
                    // Words that open but are not a draft this build knows are another build's: kept, never offered for deletion.
                    is com.dossiermd.data.offline.SavedFile.Opened ->
                        storedJournalDraft(found.json)
                            ?.let { kept += day to it } ?: run { unreadable += com.dossiermd.ui.UnreadableJournalDraft(day, damaged = false) }
                }
            }
            com.dossiermd.ui.StoredJournalDrafts(kept, unreadable)
        }

    private fun storedJournalDraft(json: String): com.dossiermd.ui.StoredJournalDraft? = runCatching {
        // Gson fills in what is missing, so another shape would read as an empty draft and be removed.
        val fields = com.google.gson.JsonParser.parseString(json).asJsonObject
        check(listOf("text", "tags", "conditions").all(fields::has))
        gson.fromJson(fields, com.dossiermd.ui.StoredJournalDraft::class.java)
    }.getOrNull()

    /** Delete one day's unsaved words, after the person confirmed it. Looks again first: false, and
     *  nothing deleted, when they open or may open later. TWIN: iOS DossierMDRepository.discardJournalDraft. */
    internal suspend fun discardJournalDraft(userId: String, familyId: String, memberId: String, day: String): Boolean {
        val v = vault ?: return false
        val publication = synchronized(vaultSweepLock) { vaultPublication }
        val dataset = com.dossiermd.data.offline.VaultDatasets.journalDraft(memberId, day)
        return withContext(journalDraftLane) {
            var gone = false
            publication.publish {
                if (v.activeScope() != (userId to familyId)) return@publish
                val damaged = when (val found = v.open(userId, familyId, dataset)) {
                    com.dossiermd.data.offline.SavedFile.Absent -> { gone = true; return@publish }
                    is com.dossiermd.data.offline.SavedFile.CannotOpen -> found.damaged
                    is com.dossiermd.data.offline.SavedFile.Opened -> storedJournalDraft(found.json)?.neverOpens(userId, day) == true
                }
                if (!damaged) return@publish
                runCatching { v.remove(userId, familyId, dataset) } // the file goes first; what counts is whether it is gone
                gone = !v.hasSnapshot(userId, familyId, dataset)
            }
            gone
        }
    }

    private val journalDraftLane = Dispatchers.IO.limitedParallelism(1)

    /** Unthrottled refresh (the recovery loop, and the replay worker after a successful drain).
     *
     *  Every write goes through the current sign-in's guard as well as the caller's own. A wipe
     *  retires that guard, and retiring it waits out a write already sealing — the seal comes
     *  BEFORE the file is created, so a scope check made first could not see a wipe landing during
     *  it, and the file came back for a signed-out account. The recovery loop's guard cannot do
     *  this on its own: the authenticator's rejection cleanup wipes before `stopRecovery` cancels it.
     *
     *  Stamps the throttle only on COMPLETION, only when something was refreshed, and only for a
     *  sign-in the vault still belongs to. Stamped up front, a sweep cancelled two datasets in (the
     *  recovery loop's, stopped by background, lock or a flip back offline) still counted as
     *  "refreshed just now" and suppressed the throttled sweep that would have finished; a sweep in
     *  which every dataset failed did the same; and a sweep outlived by a wipe would carry its stamp
     *  over to the next account to sign in. */
    suspend fun refreshVaultNow(session: Session, publication: VaultRefreshGuard? = null, queueOwner: OfflineQueue? = null) {
        // A direct refresh must not promote historical display flags into live policy. Twin: iOS.
        if (!session.featureFlagsLive || session.flagResolution != FlagResolution.RESOLVED) return
        val v = vault ?: return
        val (epoch, meGuard) = synchronized(vaultSweepLock) { vaultPublication to mePublication }
        val written = VaultSync.refresh(rawApi, v, session, publication, queueOwner, epoch, meGuard)
        synchronized(vaultSweepLock) {
            // A detached old guard can still be finishing; only the current epoch owns the throttle.
            if (vaultPublication === epoch && epoch.active && publication?.active != false && written > 0) {
                lastVaultRefreshMs = System.currentTimeMillis()
            }
        }
    }

    /** See [VaultSync.showPrivateOmitted]; the shell asks once it knows whose copies it may show. */
    suspend fun showPrivateOmitted(session: Session) = withContext(Dispatchers.IO) {
        vault?.let { VaultSync.showPrivateOmitted(it, session.me.id, session.activeFamilyId) }
        Unit
    }

    /** The active user's durable offline write queue, or null when the vault isn't wired
     *  (tests) or no session has ever been recorded on this install. */
    fun offlineQueue(): OfflineQueue? {
        val v = vault ?: return null
        val userId = v.activeScope()?.first ?: return null
        return v.queue(userId)
    }

    /** Coverage travels with the answer, rather than being guessed from the global banner. */
    // TWIN: iOS DossierMDRepository.supplementIntakesCovered. Old positional supplementId/start/end
    // callers stay valid; the nutrient card adds memberId + dayTimezone. Both branches
    // build coverage with the same `liveIntakeCoverage` for the request they actually made.
    suspend fun supplementIntakesCovered(
        familyId: String,
        supplementId: String? = null,
        start: String? = null,
        end: String? = null,
        memberId: String? = null,
        dayTimezone: String? = null,
    ): com.dossiermd.data.offline.IntakeHistoryRead {
        val client = api
        return if (client is OfflineFallbackApi) {
            client.supplementIntakesCovered(familyId, supplementId = supplementId, memberId = memberId,
                start = start, end = end, dayTimezone = dayTimezone)
        } else {
            val today = com.dossiermd.ui.todayDate()
            val fetchStart = start ?: today.minusDays(366).toString()
            val fetchEnd = end ?: today.toString()
            com.dossiermd.data.offline.IntakeHistoryRead(
                client.supplementIntakes(familyId, supplementId = supplementId, memberId = memberId,
                    start = fetchStart, end = fetchEnd, dayTimezone = dayTimezone),
                com.dossiermd.data.offline.liveIntakeCoverage(fetchStart, fetchEnd, null, dayTimezone),
            )
        }
    }

    /** The food diary, with the days this answer covers. TWIN: iOS DossierMDRepository.foodHistory. */
    suspend fun foodHistory(
        familyId: String, memberId: String, start: String, end: String, partial: Boolean = false,
    ): com.dossiermd.data.offline.FoodHistoryRead {
        val client = api
        if (client is OfflineFallbackApi) return client.foodHistory(familyId, memberId, start, end, partial)
        val asOf = System.currentTimeMillis()
        val live = client.foodEntryHistory(familyId, memberId, start, end)
        return com.dossiermd.data.offline.FoodHistoryRead(if (partial) live.items else live.completeOrThrow(), start, asOf)
    }

    fun offlineScope(): Pair<String, String>? = vault?.activeScope()

    /** New creates only: durable immutable capture + stable key before the first POST.
     * The generic response deliberately accepts the backend's id-only replay receipt.
     * The POST is bounded at [OfflinePolicy.WRITE_DEADLINE_MS] inside `captureWorkout`, not at the
     * UI — the finish dialog and the GPS route save both come through here. */
    suspend fun logWorkout(familyId: String, bodyJson: String, idempotencyKey: String): QuickLogOutcome = withContext(Dispatchers.IO) {
        // On IO: both callers run on Main, and the owner checks take TokenStore's session monitor.
        val owner = offlineScope()
        if (tokens.refreshOwner() == null) throw kotlinx.coroutines.CancellationException("Workout needs an unlocked session")
        val authOwner = tokens.formEpoch.value
        val identity = kotlinx.coroutines.currentCoroutineContext()[com.dossiermd.data.offline.CaptureIdentity]
        if (identity?.ownerGeneration != null && identity.ownerGeneration != authOwner) throw kotlinx.coroutines.CancellationException("Workout owner changed")
        val publication = synchronized(vaultSweepLock) { vaultPublication }
        val queue = offlineQueue()
        require(owner == null || owner.second == familyId) { "Workout family changed" }
        if ((identity?.userId != null && owner != null && identity.userId != owner.first) ||
            (identity?.familyId != null && identity.familyId != familyId) ||
            (identity?.endpoint != null && identity.endpoint != "workout-sessions") || idempotencyKey.isBlank() ||
            (identity?.idempotencyKey != null && identity.idempotencyKey != idempotencyKey))
            throw kotlinx.coroutines.CancellationException("Workout scope changed")
        val entry = OfflineQueue.PendingWrite(idempotencyKey, "workout", familyId, "workout-sessions", identity?.frozenBodyJson ?: bodyJson, identity?.capturedAtEpochMs ?: queue?.retryClock?.wallMs() ?: System.currentTimeMillis())
        fun current() = offlineScope() == owner && offlineQueue() === queue && tokens.formEpoch.value == authOwner && publication.active
        val outcome = com.dossiermd.data.offline.captureWorkout(queue, entry, !com.dossiermd.ui.OfflineState.offline, ::current,
            capture = {
                if (queue != null) {
                    val user = owner?.first ?: throw kotlinx.coroutines.CancellationException("Workout owner changed")
                    // A device-storage failure is nothing sent: typed, so the keyed form says it could
                    // not save here and stays editable, never "we couldn't confirm" (TWIN: quickLog).
                    try { enqueueCaptured(queue, entry, user, authOwner, publication) }
                    catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
                    catch (failure: Exception) { throw com.dossiermd.data.offline.captureStorageFailure(failure) }
                }
            }) { captured ->
            rawApi.replayQuickLog(captured.familyId, captured.pathSuffix, captured.idempotencyKey,
                captured.bodyJson.toRequestBody("application/json".toMediaType())).let { response ->
                // Read before the body is closed: the verdict needs the headers. A hotel portal's HTML
                // 403 in front of DossierMD is "could not reach", not DossierMD refusing the workout —
                // by status class alone it deleted the capture and said the server had refused it. So
                // is the 200 sign-in page OkHttp reaches by following a portal's redirect, which by
                // status class alone deleted the capture and reported the workout as saved.
                try {
                    if (com.dossiermd.data.offline.replayUnreachable(response)) throw IOException("Workout server unavailable")
                    // Keep the workout lease/deadline, but never retire an unverified 2xx.
                    // TWIN: iOS logWorkout; empty/malformed success is still replayable.
                    if (response.isSuccessful) {
                        val id = runCatching { gson.fromJson(response.body()?.string(), CreateReceipt::class.java)?.verifiedId() }.getOrNull()
                        if (id == null) throw IOException("Workout response was not confirmed")
                    }
                    response.code()
                } finally { response.body()?.close(); response.errorBody()?.close() }
            }
        }
        if (!current()) throw kotlinx.coroutines.CancellationException("Workout owner changed")
        if (outcome == QuickLogOutcome.SAVED_OFFLINE) appContext?.let { OfflineReplay.schedule(it); notifySavedOffline(it, ::current) }
        outcome
    }

    /** Forget the vault's decrypted plaintext without destroying the snapshot. The app lock
     *  keeps the vault (it re-opens on unlock) but must not keep the records it has already
     *  decrypted — that is the same memory-only-until-lock rule [TokenStore.clearMemory]
     *  applies to the tokens. Logout/duress go through [wipeOfflineVault] instead, which
     *  destroys the files as well. */
    fun forgetOfflineVaultPlaintext() {
        vault?.forgetOpened()
    }

    /** The lock's first half, ahead of [forgetOfflineVaultPlaintext]: from now on no read caches
     *  plaintext. No monitor, so the lock can do it on Main before it hands the forget off. */
    fun sealOfflineVaultPlaintext() {
        vault?.sealOpened()
    }

    /** The unlock's half of [sealOfflineVaultPlaintext]: reads may cache plaintext again. */
    fun unsealOfflineVaultPlaintext() {
        vault?.unsealOpened()
    }

    /** TWIN: iOS DossierMDRepository.swift `withExportCleanupState`. */
    private fun <T> withExportCleanupState(body: () -> T): T = synchronized(exportCleanupLock, body)

    /** Caller holds [exportCleanupLock]. Keep the counter after acknowledging a request, so an
     *  older retry can never match a reused generation. Also replaces the old Boolean marker.
     *  TWIN: iOS DossierMDRepository.swift `advanceExportCleanupGeneration`. */
    @SuppressLint("UseKtx") // KTX hides commit()'s success result, needed before erasing the scope.
    private fun advanceExportCleanupGeneration(prefs: android.content.SharedPreferences): Long {
        val generation = maxOf(prefs.getLong("export_cleanup_generation", 0),
            prefs.getLong("pending_export_cleanup_generation", 0)) + 1
        if (!prefs.edit().putLong("export_cleanup_generation", generation)
                .putLong("pending_export_cleanup_generation", generation)
                .remove("pending_export_cleanup").commit()) {
            throw java.io.IOException("Export cleanup marker unavailable")
        }
        return generation
    }

    /** Persist before deleting exports: the vault scope cannot trigger a retry after its wipe.
     *  TWIN: iOS DossierMDRepository.swift `markExportCleanupPending`. */
    private fun markExportCleanupPending() {
        withExportCleanupState { exportCleanupPrefs?.let { advanceExportCleanupGeneration(it) } }
    }

    /** Capture one request; upgrade a previously persisted Boolean without losing its retry.
     *  TWIN: iOS DossierMDRepository.swift `pendingExportCleanupGeneration`. */
    private fun pendingExportCleanupGeneration(): Long? = withExportCleanupState {
        val prefs = exportCleanupPrefs ?: return@withExportCleanupState null
        prefs.getLong("pending_export_cleanup_generation", 0).takeIf { it > 0 }
            ?: if (prefs.getBoolean("pending_export_cleanup", false)) advanceExportCleanupGeneration(prefs) else null
    }

    /** A successful older retry cannot acknowledge a newer wipe. Compare AND clear under the
     *  shared state lock. TWIN: iOS DossierMDRepository.swift `acknowledgeExportCleanup`. */
    @SuppressLint("UseKtx") // Retain the retry request if its synchronous removal did not persist.
    private fun acknowledgeExportCleanup(generation: Long) {
        withExportCleanupState {
            val prefs = exportCleanupPrefs ?: return@withExportCleanupState
            if (prefs.getLong("pending_export_cleanup_generation", 0) != generation) return@withExportCleanupState
            if (!prefs.edit().remove("pending_export_cleanup_generation").commit()) {
                throw java.io.IOException("Export cleanup marker unavailable")
            }
        }
    }

    /** Called after EVERY decoded live /me, even with no vault. Exports have no family metadata,
     *  so a pending wipe removes them all. A missing directory is already clean; any list/delete
     *  failure keeps its generation. TWIN: iOS DossierMDRepository.swift `retryExportCleanup`. */
    private fun retryExportCleanup() {
        val context = appContext ?: return
        try {
            val generation = pendingExportCleanupGeneration() ?: return
            val exports = java.io.File(context.cacheDir, "exports")
            if (exports.exists()) {
                val files = exports.listFiles() ?: throw java.io.IOException("Export cleanup unavailable")
                if (!files.all { it.deleteRecursively() }) throw java.io.IOException("Export cleanup incomplete")
            }
            beforeExportCleanupAcknowledged?.invoke()
            acknowledgeExportCleanup(generation)
        } catch (_: Exception) {
            // Fixed message only: an exception or file path can contain health data.
            DevLog.w("DossierMDRepository") { "Export cleanup pending; will retry" }
        }
    }

    /** Destroy the vault: snapshot + queue files AND the Keystore key. Called on logout
     *  (which account close funnels through), the environment switch, and the duress-PIN
     *  decoy — duress must open a vault-less state. */
    suspend fun wipeOfflineVault() {
        val generation = tokens.displayGeneration()
        // The files go even when the session store cannot be written.
        runCatching { tokens.clearAccountDisplay(generation) }
        endVaultSession {
            runCatching { vault?.wipeAll() }
            runCatching { deleteVaultKey() }
            // wipeAll dropped the VDK, but a write landing between it and the key delete re-mints
            // one under the old Keystore key; drop that too, so none outlives the wipe.
            runCatching { vault?.dataKey?.drop() }
            // And its file: wrapped under the Keystore key just deleted, nothing can open it, and
            // a `vault.key` that does not open is never replaced by a read or a write.
            runCatching { vault?.dataKey?.deleteFile() }
        }
    }

    /** Membership disposal belongs to the exact generation checked after /me. Retire publication
     *  before taking the vault monitor (the normal lock order), then compare again inside it.
     *  A changed scope keeps its snapshot, queue AND key; no export cleanup is scheduled for it.
     *  TWIN: iOS DossierMDRepository.swift `wipeOfflineVaultIfScope`. */
    internal suspend fun wipeOfflineVaultIfScope(stamp: OfflineVault.ScopeStamp): Boolean {
        val v = vault ?: return false
        if (v.scopeStamp() != stamp) return false
        var wiped = false
        endVaultSession {
            wiped = v.wipeIfScope(stamp, beforeWipe = { markExportCleanupPending() }, afterWipe = {
                runCatching { deleteVaultKey() }
                runCatching { v.dataKey.drop() }
                runCatching { v.dataKey.deleteFile() }
            })
        }
        return wiped
    }

    /** Sign-out on `refresh_expired`: as [wipeOfflineVault], but the snapshot and the unsent
     *  queue are HELD for the same user's next sign-in ([OfflineVault.hold]) and the Keystore key
     *  that seals them is kept. */
    suspend fun retainOfflineVault() {
        endVaultSession { runCatching { vault?.hold() } }
    }

    /** A session ended for any reason but `refresh_expired`: wipe, unless a signed-out user's data
     *  is held — only a different user's sign-in, duress or an environment switch destroys that.
     *
     *  A hold naming the ACTIVE user is no hold: that is a claim [OfflineVault.release] re-pointed
     *  but whose marker it never deleted (the process died between the two, or the delete failed),
     *  and it must not keep that signed-in user's data past a sign-out or a revocation. */
    suspend fun discardSessionData() {
        val held = withContext(Dispatchers.IO) { vault?.let { v -> v.heldUser()?.takeIf { it != v.activeScope()?.first } } }
        if (held == null) wipeOfflineVault()
    }

    /** True when offline data is held for a signed-out user's next sign-in ([OfflineVault.heldUser]):
     *  what the sign-in form's "entries are kept" copy may promise. A hold whose marker could not be
     *  written wiped instead ([OfflineVault.hold]), and then this is false. So it is when a workout
     *  or route could not be kept.
     *  TWIN: iOS DossierMDRepository.swift `holdsOfflineDataForSignIn()`. */
    suspend fun holdsOfflineDataForSignIn(): Boolean =
        withContext(Dispatchers.IO) { vault?.let { it.heldUser() != null && !it.unsentWorkLost } == true }

    /** What [reconcileHeldVault] did with data held for a signed-out user. */
    enum class HeldVault { NONE, RESUMED, DISCARDED }

    /** [userId] just signed in: claim the data held for them, or wipe data held for someone else
     *  (silently). [login] is the one that signed in. */
    suspend fun reconcileHeldVault(userId: String, login: Int = tokens.loginGeneration()): HeldVault {
        val v = vault ?: return HeldVault.NONE
        val heldUser = withContext(Dispatchers.IO) { v.heldUser() }
        // An answer that outlived its login decides nothing about what is held now.
        if (tokens.loginGeneration() != login) throw LoginEndedException()
        if (heldUser != null && heldUser != userId) {
            wipeOfflineVault()
            return HeldVault.DISCARDED
        }
        // Claimed only while [login] is current and not ending, and through the guard an ending
        // retires first: a /me answer that a sign-out overtakes leaves the hold alone. The claim is
        // recorded with the release: a cancel that lands meanwhile still finds it (the resume back to
        // the caller throws, but the claim stands).
        val released = heldUser != null && tokens.whileLogin(login) {
            if (tokens.isEnding) throw LoginEndedException()
            val publication = synchronized(vaultSweepLock) { vaultPublication }
            var claimed = false
            var open = false
            publication.publish {
                open = true
                claimed = v.release(userId)
                if (claimed) synchronized(vaultSweepLock) { claimedHold = userId }
            }
            if (!open) throw LoginEndedException()
            claimed
        }
        // Whether or not anything was held: a copy that could not be given back is tried again at the next start.
        restoreUnsentWork(v, userId, login)
        return if (released) HeldVault.RESUMED else HeldVault.NONE
    }

    /** The workout being typed in and the recorded route, for the vault to hold. */
    private suspend fun unsentWork(kept: (String) -> String?): Map<String, Result<String?>> {
        val context = tokens.appContext
        suspend fun work(same: (String, String) -> Boolean, dataset: String, current: suspend () -> String?) = dataset to runCatching {
            current()?.also { now -> check(kept(dataset)?.let { same(now, it) } != false) { "other work is kept already" } }
        }
        // A route still being recorded, up to now. When that fails the last checkpoint is still kept,
        // and the entry says that the newest part was not.
        val newest = runCatching<String?> { PendingTrackStore.checkpoint(context); null }
        return mapOf(
            "pending_track_newest" to newest,
            work(WorkoutDraftStore::sameWorkout, VaultDatasets.WORKOUT_DRAFT) { WorkoutDraftStore.load(context)?.let(WorkoutDraftStore::toJson) },
            work(PendingTrackStore::sameRoute, VaultDatasets.PENDING_TRACK) { PendingTrackStore.load(context)?.let(PendingTrackStore::toJson) },
        )
    }

    /** The login [restoreUnsentWork] ran for: once per app start or sign-in, before a screen can hold
     *  a workout or recording of its own. */
    @Volatile internal var unsentWorkReturnedTo: Int? = null

    /** Give [userId]'s [unsentWork] back to the stores the last sign-out wiped, only while [login]
     *  lasts. A copy leaves the vault only once it is back, and never replaces newer work. A later
     *  version of the same workout means it was back already. Never cut short: it runs only once. */
    private suspend fun restoreUnsentWork(v: OfflineVault, userId: String, login: Int) = withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
        val context = tokens.appContext
        if (v.activeScope()?.first != userId || unsentWorkReturnedTo == login) return@withContext
        unsentWorkReturnedTo = login
        val family = VaultDatasets.UNSENT_WORK
        suspend fun restore(dataset: String, current: suspend () -> String?,
                            same: (String, String) -> Boolean, save: suspend (String) -> Unit) {
            val kept = (v.open(userId, family, dataset) as? com.dossiermd.data.offline.SavedFile.Opened)?.json ?: return
            try {
                val back = tokens.whileLogin(login) {
                    val now = current()
                    if (now == null) save(kept)
                    now == null || same(now, kept)
                }
                if (back) v.remove(userId, family, dataset)
            } catch (ended: LoginEndedException) { throw ended
            } catch (_: Exception) { } // kept: tried again when the app next starts
        }
        restore(VaultDatasets.WORKOUT_DRAFT,
            { WorkoutDraftStore.load(context)?.let(WorkoutDraftStore::toJson) },
            WorkoutDraftStore::sameWorkout) { WorkoutDraftStore.save(context, it) }
        restore(VaultDatasets.PENDING_TRACK,
            { PendingTrackStore.load(context)?.let(PendingTrackStore::toJson) }, PendingTrackStore::sameRoute) {
            PendingTrackStore.save(context, PendingTrackStore.fromJson(it))
        }
    }

    /** The shared tail of [wipeOfflineVault] and [retainOfflineVault]; [dispose] does the one thing
     *  that differs, to the files. [thenEnd] ends the login too, before the vault takes writes again. */
    private suspend fun endVaultSession(thenEnd: suspend () -> Unit = {}, dispose: () -> Unit) {
        withContext(Dispatchers.IO) {
            // Retire every refresh started before this wipe FIRST. cancel() waits out a publication
            // already writing — every vault write goes through this guard, the recovery loop's and
            // the replay worker's included — and turns every later one into a no-op, so a sweep
            // response landing after the files are gone cannot re-create a dataset — nor mint the
            // fresh Keystore key it would need to seal one — for an account that has signed out, or
            // behind the duress decoy, which must hold no snapshot at all.
            val retired = synchronized(vaultSweepLock) {
                vaultSweep?.cancel()
                vaultSweep = null
                vaultPublication
            }
            retired.cancel()
            try {
                dispose()
                thenEnd()
            } finally {
                // The next sign-in starts clean: a live guard, and no throttle inherited from a sweep
                // that filled a vault which no longer exists.
                synchronized(vaultSweepLock) {
                    vaultPublication = VaultRefreshGuard()
                    mePublication = VaultRefreshGuard()
                    lastVaultRefreshMs = 0L
                    // Every wipe and every hold ends a claim: there is nothing left for it to give back.
                    claimedHold = null
                }
            }
        }
        com.dossiermd.ui.OfflineState.markOnline()
    }

    /** TWIN: iOS enqueueCaptured. Owner checks and disk publication share the vault boundary. */
    private fun enqueueCaptured(queue: OfflineQueue, entry: OfflineQueue.PendingWrite, user: String,
        generation: Long, publication: VaultRefreshGuard, replaceRefused: Boolean = false, replaces: String? = null) =
        publishCapture(queue, user, entry.familyId, generation, publication) { queue.enqueueNow(entry, replaceRefused, replaces) }

    private fun publishCapture(queue: OfflineQueue, user: String, familyId: String, generation: Long,
        publication: VaultRefreshGuard, write: () -> Unit) {
        var captured = false
        publication.publish {
            vault?.publishForQueue(queue, user, familyId) {
                if (tokens.formEpoch.value != generation) throw kotlinx.coroutines.CancellationException("Capture owner changed")
                write()
                captured = true
            }
        }
        if (!captured) throw kotlinx.coroutines.CancellationException("Capture owner changed")
    }

    /** Puts ticked doses on disk while Undo is still open, so the app closing cannot lose one
     *  ([OfflineQueue.holdNow]). True once they are there. A failure says nothing here: the dose is
     *  saved again, and a failure reported, when the window closes ([logSupplementIntake]).
     *  TWIN: iOS holdTicked. */
    internal suspend fun holdTicked(doses: List<OfflineQueue.PendingWrite>, generation: Long?): Boolean {
        val queue = offlineQueue() ?: return false
        val (user, familyId) = offlineScope() ?: return false
        val publication = synchronized(vaultSweepLock) { vaultPublication }
        if (generation == null || doses.any { it.familyId != familyId }) return false
        return withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
            runCatching { publishCapture(queue, user, familyId, generation, publication) { queue.holdNow(doses) } }.isSuccess
        }
    }

    /** A ticked dose whose own save never ran or was cut off: the queue sends the stored one. True
     *  when it does. TWIN: iOS releaseTicked. */
    internal fun releaseTicked(keys: Set<String>): Boolean =
        (offlineQueue()?.releaseHeld(keys) == true).also { if (it) scheduleUserRetry() }

    /** Undo of [holdTicked]. TWIN: iOS undoTicked. */
    internal suspend fun undoTicked(keys: Set<String>) {
        val queue = offlineQueue() ?: return
        val undone = withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) { runCatching { queue.discardHeld(keys) }.getOrDefault(false) }
        if (!undone) appContext?.let { headlessToast(it, com.dossiermd.ui.UNDO_FAILED) }
    }

    /** Durably capture first, publish the local result, then send on the repository scope.
     * TWIN: iOS DossierMDRepository.swift quickLog. The key survives Undo, retries and replay.
     * Device-local kind labels retain their shipped spelling (sleep/checkin/intimacy).
     * Explicit refusals remain encrypted Needs-review receipts and are reported where possible.
     */
    private suspend fun quickLog(
        familyId: String,
        kind: String,
        pathSuffix: String,
        body: Any,
        method: String = "POST",
        confirmOffline: Boolean = false,
        headless: Boolean = false,
        frozenBodyJson: String? = null,
        explicitKey: String? = null,
        observeSend: Boolean = false,
        awaitSync: Boolean = false,
        replaces: String? = null,
        takenNow: Boolean = false,
        dayStartMs: Long? = null,
        attempt: suspend (captured: OfflineQueue.PendingWrite) -> Any,
    ): QuickLogOutcome {
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        val identity = kotlinx.coroutines.currentCoroutineContext()[com.dossiermd.data.offline.CaptureIdentity]
        val generation = tokens.formEpoch.value
        if (identity?.ownerGeneration != null && identity.ownerGeneration != generation)
            throw kotlinx.coroutines.CancellationException("Capture owner changed")
        // A caller's explicit key is the canonical runner's own key, never a second identity.
        // TWIN: iOS quickLog idempotencyKey.
        if (explicitKey != null && identity != null && identity.idempotencyKey != explicitKey)
            throw kotlinx.coroutines.CancellationException("Capture scope changed")
        val idempotencyKey = identity?.idempotencyKey ?: explicitKey ?: java.util.UUID.randomUUID().toString()
        val owner = offlineScope()
        val queue = offlineQueue()
        val publication = synchronized(vaultSweepLock) { vaultPublication }
        // TWIN: iOS quickLog. The canonical runner's bytes belong to this exact route/owner.
        if ((identity?.userId != null && owner != null && identity.userId != owner.first) ||
            (identity?.familyId != null && identity.familyId != familyId) ||
            (identity?.endpoint != null && identity.endpoint != pathSuffix) || idempotencyKey.isBlank() ||
            (identity?.frozenBodyJson != null && frozenBodyJson != null && identity.frozenBodyJson != frozenBodyJson))
            throw kotlinx.coroutines.CancellationException("Capture scope changed")
        val entry = OfflineQueue.PendingWrite(idempotencyKey, kind, familyId, pathSuffix,
            identity?.frozenBodyJson ?: frozenBodyJson ?: gson.toJson(body), identity?.capturedAtEpochMs ?: queue?.retryClock?.wallMs() ?: System.currentTimeMillis(), method = method,
            notificationId = identity?.notificationId, sourceDocumentId = identity?.sourceDocumentId, takenNow = takenNow, dayStartMs = dayStartMs)
        fun current() = tokens.formEpoch.value == generation && offlineScope() == owner && offlineQueue() === queue && publication.active
        if (!current() || (owner != null && owner.second != familyId)) throw kotlinx.coroutines.CancellationException("Capture owner changed")
        if (queue == null) {
            kotlinx.coroutines.withTimeout(OfflinePolicy.WRITE_DEADLINE_MS) { attempt(entry) }
            if (!current()) throw kotlinx.coroutines.CancellationException("Capture owner changed")
            return QuickLogOutcome.SYNCED
        }
        val user = owner?.first ?: throw kotlinx.coroutines.CancellationException("Capture owner changed")
        val offline = com.dossiermd.ui.OfflineState.shortCircuit
        val sendOutcome = kotlinx.coroutines.CompletableDeferred<Throwable?>()
        var refusal: Throwable? = null
        val synced = java.util.concurrent.atomic.AtomicBoolean(false)
        fun sayRefused(status: Int) = appContext?.let {
            headlessToast(it, "Entry couldn't sync ($status). It is saved on this device and needs review.", ::current)
        }
        withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
            // A keyed form's correction after a live refusal replaces the refused capture.
            // An entry is replaced only under the sender lease: never while it is on its way.
            if (replaces != null && !queue.sendMutex.tryLock()) throw com.dossiermd.data.offline.UnsentEntryGone()
            try { enqueueCaptured(queue, entry, user, generation, publication, replaceRefused = explicitKey != null, replaces = replaces) }
            catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
            catch (gone: com.dossiermd.data.offline.UnsentEntryGone) { throw gone }
            catch (failure: Exception) {
                throw com.dossiermd.data.offline.captureStorageFailure(failure)
            } finally { if (replaces != null) queue.sendMutex.unlock() }
            val sending = vaultScope.launch {
                queue.sendMutex.lock()
                try {
                    if (offline || !current()) return@launch
                    val pending = queue.snapshot().firstOrNull { it.idempotencyKey == idempotencyKey } ?: run {
                        // The replay drain held the lease and sent it first, unless it was discarded meanwhile.
                        synced.set(queue.projectionSnapshot().any { it.idempotencyKey == idempotencyKey && it.confirmedId != null })
                        return@launch
                    }
                    pending.failureStatus?.let { status ->
                        refusal = retrofit2.HttpException(retrofit2.Response.error<Any>(status,
                            (pending.failureBody ?: "").toResponseBody("application/json".toMediaType())))
                        if (awaitSync) sayRefused(status)
                        return@launch
                    }
                    if (!pending.willReplay) return@launch
                    // The lease serialises senders; dependent older captures also own FIFO order.
                    if (queue.snapshot().takeWhile { it.idempotencyKey != idempotencyKey }.any {
                        it.willReplay && it.familyId == familyId && !com.dossiermd.data.offline.replayIndependent(it, entry)
                    }) return@launch
                    if (!prepareQueuedSend() || !current()) return@launch
                    // A widget or notification tap can start the process, before any session read has
                    // brought the family's keys back. TWIN: iOS sendCaptured.
                    if (headless) restoreBackgroundKeys()
                    val captured = try { queue.prepareForSend(idempotencyKey, queue.retryClock.wallMs()) }
                        catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
                        catch (_: Exception) { return@launch } ?: return@launch
                    if (!current()) return@launch
                    suspend fun send(write: OfflineQueue.PendingWrite) =
                        kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.WRITE_DEADLINE_MS) { attempt(write) }
                            ?: throw java.io.InterruptedIOException("Write timed out")
                    val answer = try {
                        try { send(captured) } catch (refused: retrofit2.HttpException) {
                            // A reading taken now on a phone whose clock runs fast: sent once more with
                            // its time put right. TWIN: iOS sendCaptured.
                            val serverMs = refused.response()?.let { com.dossiermd.data.offline.futureReadingServerMs(it) }
                            val corrected = if (serverMs == null || !current()) null
                                else try { queue.putTimeRight(idempotencyKey, serverMs) } catch (_: Exception) { null }
                            send(corrected ?: throw refused)
                        }
                    } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
                    } catch (error: Exception) {
                        if (!current()) return@launch
                        if (OfflinePolicy.isUnreachable(error)) {
                            // Refused by the app lock: the entry waits, and the connection is not to blame.
                            if (!headless && error !is com.dossiermd.data.offline.AppLockedException) com.dossiermd.ui.OfflineState.markOffline(null)
                        } else {
                            // A malformed create ACK is unknown, never a fabricated 422.
                            // TWIN: iOS sendCaptured.
                            val http = generateSequence(error as Throwable?) { it.cause }.take(8)
                                .filterIsInstance<retrofit2.HttpException>().firstOrNull() ?: return@launch
                            val status = http.code()
                            // Peek: the live editor still needs the same response body.
                            val refusalBody = http.response()?.errorBody()?.source()?.peek()?.readUtf8()
                            // The family's keys are not on hand: no verdict on this entry. It stays
                            // queued, and the replay that follows the unlock sends it, as in the drain.
                            if (com.dossiermd.data.offline.replayAwaitsVaultKeys(status, refusalBody)) {
                                noteReplayAwaitsVaultKeys()
                                return@launch
                            }
                            refusal = error
                            // The queue parks the refusal in memory even if sealing fails. Retry
                            // publication once; a persistent storage error must not escape this sender.
                            // TWIN: iOS sendCaptured / setFailure.
                            try {
                                queue.setFailure(idempotencyKey, status, refusalBody)
                            } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
                            } catch (_: Exception) {
                                try { queue.setFailure(idempotencyKey, status, refusalBody) }
                                catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
                                catch (_: Exception) { if (awaitSync) sayRefused(status); return@launch }
                            }
                            if (kind != "measurement" || confirmOffline) sayRefused(status)
                        }
                        return@launch
                    }
                    if (!current()) return@launch
                    val id = runCatching { gson.toJsonTree(answer).asJsonObject["id"]
                        ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString?.takeIf { it.isNotBlank() } }.getOrNull()
                        ?: return@launch
                    // A failed local ACK leaves the original capture replayable for receipt recovery.
                    try {
                        queue.acknowledge(idempotencyKey, id)
                    } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
                    } catch (_: Exception) { return@launch }
                    if (!current()) return@launch
                    synced.set(true)
                    sendOutcome.complete(null)
                    VaultSync.datasetForQuickLog(kind)?.let { refreshVaultDataset(it) }
                } finally { queue.sendMutex.unlock() }
            }
            sending.invokeOnCompletion { sendOutcome.complete(refusal ?: it) }
            appContext?.let { ctx ->
                if (confirmOffline) headlessToast(ctx, if (offline) "Saved offline — will sync when you're back online" else "Saved on this device — syncing", ::current)
                if (current()) runCatching { OfflineReplay.schedule(ctx) }
            }
        }
        if (!current()) throw kotlinx.coroutines.CancellationException("Capture owner changed")
        // TWIN: iOS quickLog. Capture survives cancellation; only a live sleep editor waits
        // for the bounded verdict. Later refusals remain encrypted Needs-review receipts.
        if (observeSend && !offline) {
            // Include the replay-lease wait; expiry stops observing, never the detached send.
            kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.WRITE_DEADLINE_MS) {
                sendOutcome.await()
            }?.let {
                // A refusal reaches only the owner that is still current.
                if (!current()) throw kotlinx.coroutines.CancellationException("Capture owner changed")
                throw it
            }
        }
        // A widget tap rebuilds its tile from the server, so it must know the write arrived, and a
        // refused dose must not be counted as taken. The refused entry itself stays, for review.
        if (awaitSync && !offline) {
            kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.WRITE_DEADLINE_MS) { sendOutcome.await() }
            if (!current()) throw kotlinx.coroutines.CancellationException("Capture owner changed")
            if (synced.get()) return QuickLogOutcome.SYNCED
            refusal?.let { throw RefusedForReviewException(it) }
        }
        return if (offline) QuickLogOutcome.SAVED_OFFLINE else QuickLogOutcome.CAPTURED
    }

    // The headless confirmation for callers that have no screen of their own (application
    // context + main looper — safe from any thread).
    private fun notifySavedOffline(ctx: android.content.Context, isCurrent: () -> Boolean = { true }) =
        headlessToast(ctx, "Saved offline — will sync when you're back online", isCurrent)

    private fun nowIso(): String = DateTimeFormatter.ISO_INSTANT.format(Instant.now())

    /** Log a reading; offline-capturable. Stamps the capture time when the caller left
     *  `measured_at` empty, so an offline reading replays with its capture time.
     *
     *  [confirmOffline] stays true for headless/unadopted callers. The canonical reading editor
     *  passes false because the shell's keyed capture feedback owns its acknowledgement/refusal.
     *  [frozenBodyJson] is the immutable encoded attempt, reused byte-for-byte on retry.
     *  [awaitSync] waits, up to the write deadline, answers SYNCED once the server has it, and throws
     *  [RefusedForReviewException] when the server refuses it.
     *  [takenNow]: `measured_at` is this phone's clock, not a time someone typed, so it may be put
     *  right when that clock runs fast ([OfflineQueue.putTimeRight]). [dayLogZone]: the reading belongs
     *  to its day in this zone rather than to a moment (`hydrationMeasuredAt`), so it may be put right too. */
    suspend fun logMeasurement(
        familyId: String,
        body: MeasurementCreate,
        confirmOffline: Boolean = true,
        headless: Boolean = false,
        frozenBodyJson: String? = null,
        idempotencyKey: String? = null,
        awaitSync: Boolean = false,
        takenNow: Boolean = false,
        dayLogZone: java.time.ZoneId? = null,
    ): QuickLogOutcome {
        val stamped = if (body.measured_at == null) body.copy(measured_at = nowIso()) else body
        val dayStartMs = dayLogZone?.let { zone ->
            java.time.OffsetDateTime.parse(stamped.measured_at).atZoneSameInstant(zone).toLocalDate().atStartOfDay(zone).toInstant().toEpochMilli()
        }
        return quickLog(
            familyId, "measurement", "measurements", stamped,
            confirmOffline = confirmOffline, headless = headless, frozenBodyJson = frozenBodyJson,
            explicitKey = idempotencyKey, awaitSync = awaitSync, takenNow = takenNow, dayStartMs = dayStartMs,
        ) { captured ->
            api.createMeasurement(familyId, captured.idempotencyKey,
                captured.sentBodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() }
        }
    }

    /** Log an ad-hoc dose; offline-capturable (capture-time `taken_at` when empty). */
    suspend fun logDose(familyId: String, body: DoseLogCreate, idempotencyKey: String? = null): QuickLogOutcome {
        val stamped = if (body.taken_at == null) body.copy(taken_at = nowIso()) else body
        return quickLog(familyId, "dose", "doses", stamped, explicitKey = idempotencyKey) { captured -> api.createDose(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }
    }

    /** Log a night of sleep; offline-capturable (`night_of` is required at capture, so the
     *  entry already carries its own date). The night editor closes on a capture without a
     *  receipt of its own, so this one still confirms with the system toast (tracked as an issue). */
    suspend fun logSleep(familyId: String, body: SleepEntryCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "sleep", "sleep-entries", body, confirmOffline = true, explicitKey = idempotencyKey, observeSend = true) { captured ->
            api.createSleep(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() }
        }

    /** Log a supplement/medication intake; offline-capturable (capture-time `taken_at` when
     *  the caller supplied neither a day nor a time). The regimen screen and the reminder both
     *  show their own receipt, so only the HEADLESS callers — the Meds widget's tap-to-tick and
     *  the reminder notification's "Taken" action — pass [confirmOffline], and [headless] with it. */
    suspend fun logSupplementIntake(
        familyId: String,
        supplementId: String,
        body: SupplementIntakeCreate,
        confirmOffline: Boolean = false,
        headless: Boolean = false,
        idempotencyKey: String? = null,
        awaitSync: Boolean = false,
    ): QuickLogOutcome {
        val stamped =
            if (body.taken_on == null && body.taken_at == null) body.copy(taken_at = nowIso()) else body
        return quickLog(
            familyId, "supplement_intake", "supplements/$supplementId/log", stamped,
            confirmOffline = confirmOffline, headless = headless, explicitKey = idempotencyKey,
            awaitSync = awaitSync,
        ) { captured ->
            api.logSupplement(familyId, supplementId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() }
        }
    }

    // --- The remaining quick-log flows (frozen contract). Each Create
    // body below REQUIRES its own capture date/time (`logged_on` / `entry_date` / `taken_at` /
    // `started_at`), so nothing is stamped here: the entry replays as the day the user chose.
    // Quick-log screens call these — never `repo.api.<x>` — so an offline tap is captured, not lost.

    /** Log an intimacy day; offline-capturable (per-day upsert on the server). */
    suspend fun logIntimacy(familyId: String, body: IntimacyLogCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "intimacy", "intimacy-log", body, explicitKey = idempotencyKey) { captured -> api.logIntimacy(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** Log a food entry; offline-capturable. */
    suspend fun logFood(familyId: String, body: FoodEntryCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "food_entry", "food-entries", body, explicitKey = idempotencyKey) { captured -> api.logFood(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** Log a saved meal preset as today's entry; offline-capturable. */
    suspend fun logMealPreset(familyId: String, presetId: String, body: MealPresetLog, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "meal_preset_log", "meal-presets/$presetId/log", body, explicitKey = idempotencyKey) { captured ->
            api.logMealPreset(familyId, presetId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() }
        }

    /** Condition-hub daily check-in; offline-capturable. */
    suspend fun logCheckin(familyId: String, body: DailyCheckinCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "checkin", "daily-checkins", body, explicitKey = idempotencyKey) { captured -> api.createCheckin(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** POTS active-stand test; offline-capturable. */
    suspend fun logStandTest(familyId: String, body: StandTestCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "stand_test", "stand-tests", body, explicitKey = idempotencyKey) { captured -> api.createStandTest(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** Log an episode (incl. the one-tap "I had one now"); offline-capturable. */
    suspend fun logEpisode(familyId: String, body: EpisodeCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "episode", "episodes", body, explicitKey = idempotencyKey) { captured -> api.createEpisode(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** Save a day's journal entry; offline-capturable. The server call is a PUT (whole-day
     *  replace), so the queued entry replays as a PUT too. */
    suspend fun saveJournalEntry(
        familyId: String,
        body: JournalEntryUpsert,
        idempotencyKey: String? = null,
        sealAuthorUserId: String? = null,
    ): QuickLogOutcome {
        val wireBody = if (!sealAuthorUserId.isNullOrBlank() && body.text.isNotEmpty() && body.encrypted_text.isNullOrBlank()) {
            val sealed = com.dossiermd.security.VaultCustody.encryptJournalText(
                sealAuthorUserId,
                body.entry_date,
                body.text,
                familyId,
                body.member_id,
            ) ?: throw IOException(com.dossiermd.security.VaultCustody.JOURNAL_KEY_LOCKED)
            body.copy(text = "", encrypted_text = sealed)
        } else {
            body
        }
        return quickLog(familyId, "journal_entry", "journal-entries", wireBody, method = "PUT", explicitKey = idempotencyKey) { captured ->
            api.upsertJournalEntry(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() }
        }
    }

    /** Log a cycle day; offline-capturable. The only cycle-day create (the health import is headless).
     *  [replaces]: the unsent save of the day this one takes the place of. */
    suspend fun logCycleDay(familyId: String, body: CycleLogCreate, idempotencyKey: String? = null, replaces: String? = null): QuickLogOutcome =
        quickLog(familyId, "cycle_log", "cycle-logs", body, explicitKey = idempotencyKey, replaces = replaces) { captured -> api.logCycle(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** Log a newborn feed / pump / nappy; offline-capturable. */
    suspend fun logNewborn(familyId: String, body: NewbornLogCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "newborn_log", "newborn-logs", body, explicitKey = idempotencyKey) { captured -> api.createNewbornLog(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** Log a pregnancy event (kicks, contraction, symptom); offline-capturable. The only pregnancy-log create. */
    suspend fun logPregnancyEvent(familyId: String, body: PregnancyLogCreate, idempotencyKey: String? = null): QuickLogOutcome =
        quickLog(familyId, "pregnancy_log", "pregnancy-logs", body, explicitKey = idempotencyKey) { captured -> api.createPregnancyLog(familyId, captured.idempotencyKey, captured.bodyJson.toRequestBody("application/json; charset=utf-8".toMediaType())).also { it.verifiedId() } }

    /** Record an onboarding step as "done" or "skipped". PATCH /me MERGES the map server-side,
     *  so this never clears other steps. The caller (MainViewModel.markOnboarding) reloads the
     *  session afterwards; other devices pick it up via the `profile` realtime event. */
    suspend fun markOnboarding(key: String, value: String) {
        api.updateProfile(ProfileUpdate(onboarding = mapOf(key to value)))
    }

    /** Dry run: parse + stage a health-export file and return what committing it WOULD do.
     *  Nothing is written until [commitMeasurementImport]. [filename] is the file's REAL name
     *  (it becomes the import-history row's label), not a placeholder. [format] null lets the
     *  server sniff. */
    suspend fun previewMeasurementImport(
        familyId: String,
        memberId: String,
        file: ByteArray,
        filename: String,
        format: String? = null,
    ): ImportPreviewOut {
        val text = "text/plain".toMediaType()
        val part = MultipartBody.Part.createFormData(
            "file", filename, file.toRequestBody("application/octet-stream".toMediaType()),
        )
        return api.previewMeasurementImport(
            familyId,
            memberId.toRequestBody(text),
            format?.toRequestBody(text),
            part,
        )
    }

    /** Write the readings staged by [previewMeasurementImport]. The run's member is immutable —
     *  changing the person re-runs the preview instead. */
    suspend fun commitMeasurementImport(familyId: String, runId: String): ImportRunOut =
        api.commitMeasurementImport(familyId, runId)

    /** Import history, newest first. Never includes `pending` staging rows. */
    suspend fun listImportRuns(
        familyId: String,
        memberId: String? = null,
        limit: Int? = null,
    ): ImportRunListOut = api.listImportRuns(familyId, memberId, limit)

    /** Upload a document (photo/scan/file) for a member. Returns the created docs
     *  (a .zip expands to several). [password] decrypts a protected file once. */
    suspend fun uploadDocument(
        familyId: String,
        memberId: String,
        documentType: String,
        filename: String,
        mime: String?,
        bytes: okio.ByteString,
        password: String?,
        documentDate: String? = null,
        idempotencyKey: String? = null,
        displayName: String? = null,
    ): List<DocumentOut> {
        val text = "text/plain".toMediaType()
        val part = MultipartBody.Part.createFormData(
            "file", filename, bytes.toRequestBody((mime ?: "application/octet-stream").toMediaType()),
        )
        return api.uploadDocument(
            familyId,
            memberId.toRequestBody(text),
            documentType.toRequestBody(text),
            documentDate?.takeIf { it.isNotBlank() }?.toRequestBody(text),
            password?.toRequestBody(text),
            part,
            idempotencyKey,
            displayName?.trim()?.takeIf { it.isNotEmpty() }?.toRequestBody(text),
        )
    }

    /** Upload several files (or a .zip) as one collection ("study") — e.g. a folder
     *  of DICOM slices. Each entry is (filename, mime, bytes). */
    suspend fun uploadCollection(
        familyId: String,
        memberId: String,
        name: String,
        documentType: String,
        collectionDate: String?,
        files: List<Triple<String, String?, okio.ByteString>>,
        idempotencyKey: String? = null,
    ): CollectionDetailOut {
        val text = "text/plain".toMediaType()
        val parts = files.map { (filename, mime, bytes) ->
            MultipartBody.Part.createFormData(
                "files", filename, bytes.toRequestBody((mime ?: "application/octet-stream").toMediaType()),
            )
        }
        return api.uploadCollection(
            familyId,
            memberId.toRequestBody(text),
            name.toRequestBody(text),
            documentType.toRequestBody(text),
            collectionDate?.toRequestBody(text),
            parts,
            idempotencyKey,
        )
    }

    /** Set/replace a person's profile photo from picked image bytes. Returns the
     *  updated member (has_photo flips true) so the avatar can refresh. */
    suspend fun uploadMemberPhoto(
        familyId: String,
        memberId: String,
        filename: String,
        mime: String?,
        bytes: ByteArray,
    ): MemberDto {
        val part = MultipartBody.Part.createFormData(
            "file", filename, bytes.toRequestBody((mime ?: "image/jpeg").toMediaType()),
        )
        return api.uploadMemberPhoto(familyId, memberId, part)
    }

    /** Upload the plate photo an estimate is run over. The caller transcodes to a ≤1024px
     *  JPEG first, which is what keeps HEIC working and the upload well under the
     *  large-transfer threshold. */
    suspend fun uploadMealPhoto(
        familyId: String,
        memberId: String,
        loggedOn: String,
        meal: String,
        bytes: okio.ByteString,
        idempotencyKey: String? = null,
    ): MealPhotoOut {
        val text = "text/plain".toMediaType()
        val part = MultipartBody.Part.createFormData(
            "file", "meal.jpg", bytes.toRequestBody("image/jpeg".toMediaType()),
        )
        return api.uploadMealPhoto(
            familyId,
            memberId.toRequestBody(text),
            loggedOn.toRequestBody(text),
            meal.toRequestBody(text),
            part,
            idempotencyKey,
        )
    }

    /**
     * The complete summaries for ONE exact scope (person, series, unit, window, zone,
     * options), with the versioned vault snapshot behind this wrapper; online it is the
     * live read, and callers validate the answer with `summaryForScope`.
     * TWIN: iOS `DossierMDRepository.measurementSummaries(familyId:scope:)`.
     */
    suspend fun measurementSummaries(familyId: String, scope: com.dossiermd.ui.SummaryScope, viaRaw: Boolean = false): List<SeriesSummaryOut> =
        // The vault's exact-scope envelope answers when DossierMD can't be reached.
        // [viaRaw] is for headless callers (the widget refresh): the raw client asks the server and never
        // the vault, and never latches the process offline (see widget/WidgetRefresh.kt).
        (if (viaRaw) null else api as? com.dossiermd.data.offline.OfflineFallbackApi)?.measurementSummariesFor(familyId, scope)
            ?: (if (viaRaw) rawApi else api).measurementsSummary(
                familyId, scope.memberId, scope.metric, scope.customMetric,
                start = scope.window.start, end = scope.window.end, tz = scope.window.tz,
                histBins = scope.histBins, agpSlots = scope.agpSlots,
            )

    /** Every series of one person over [window] (label-only); callers select and validate per scope. */
    suspend fun memberMeasurementSummaries(familyId: String, memberId: String, window: com.dossiermd.ui.MeasurementWindow): List<SeriesSummaryOut> =
        api.measurementsSummary(familyId, memberId, start = window.start, end = window.end, tz = window.tz, histBins = 12, agpSlots = 0)

    /** One metric's summary for everyone in the family over [window]. No saved copy: it fails offline. */
    suspend fun familyMeasurementSummaries(familyId: String, metric: String, window: com.dossiermd.ui.MeasurementWindow): List<SeriesSummaryOut> =
        api.measurementsSummary(familyId, metricType = metric, start = window.start, end = window.end, tz = window.tz, histBins = 12, agpSlots = 0)

    /** The validated state for one scope: selection by person/series/unit, then `summaryForScope`. */
    suspend fun measurementSummaryState(familyId: String, scope: com.dossiermd.ui.SummaryScope, viaRaw: Boolean = false): com.dossiermd.ui.SummaryState {
        val rows = try {
            measurementSummaries(familyId, scope, viaRaw)
        } catch (e: java.io.IOException) {
            // Unreachable with no saved summary for this exact window: say so, readings stay dated.
            if (e.message == com.dossiermd.ui.SUMMARY_UNAVAILABLE_OFFLINE) {
                return com.dossiermd.ui.SummaryState.Unavailable(com.dossiermd.ui.SUMMARY_UNAVAILABLE_OFFLINE)
            }
            throw e
        }
        return com.dossiermd.ui.summaryForScope(com.dossiermd.ui.selectScopeSummary(rows, scope), scope)
    }

    suspend fun measurements(familyId: String, memberId: String?, tz: String = com.dossiermd.ui.measurementRequestBounds().tz): List<MeasurementOut> =
        // Cap each metric series server-side (min/max decimation) so dense histories scale. With
        // no start/end/limit the server bounds this to the last 90 days — callers that need a
        // longer window (charts, growth) pass their own start via api.measurements directly.
        api.measurements(familyId, memberId, maxPoints = 1000, tz = tz)

    /** Bucketed aggregates for a metric series + the coverage envelope that says whether they
     *  may be drawn at all (`coverage.complete`). The `grain` comes from the CALL SITE's visible
     *  span (ui/Rollup.kt `grainForSpan`); with no start/end the server serves the last 5 years. */
    suspend fun measurementsDaily(
        familyId: String,
        memberId: String?,
        metricType: String?,
        customMetric: String? = null,
        grain: String = "day",
        start: String? = null,
        end: String? = null,
        limit: Int? = null,
    ): MeasurementDailyResponse =
        api.measurementsDaily(familyId, memberId, metricType, customMetric, grain, start, end, limit)

    /** Reissue this unit's recovery phrase (owner/admin, re-authed with the current login
     *  password). Returns the fresh 24-word phrase ONCE; the previous phrase is invalidated. */
    suspend fun reissueRecoveryPhrase(familyId: String, password: String): String {
        return api.reissueRecoveryPhrase(familyId, RecoveryReissueRequest(password)).recovery_phrase
    }

    /** Move a login member out to their own personal family (seeded with their slice; their
     *  person stays here as managed). Owner/admin of the family, or the member themselves.
     *  Returns the NEW family's one-time recovery phrase (shown ONCE) + connection details.
     *  [body] carries the caller's re-auth; never queued offline. */
    suspend fun moveOutMember(familyId: String, memberId: String, body: MoveOutRequest): MoveOutResult =
        api.moveOutMember(familyId, memberId, body)

    // --- cycle (menstrual tracking) -- thin wrappers over the API (cycle math is
    // derived client-side in ui/CycleScreen.kt; see web/src/lib/cycle.ts twin).
    suspend fun cycleLogs(familyId: String, memberId: String): List<CycleLogOut> =
        api.cycleLogs(familyId, memberId)

    /** One day however old, null when none is saved: [cycleLogs] holds only the latest days. */
    suspend fun cycleDay(familyId: String, memberId: String, day: String): CycleLogOut? =
        api.cycleLogs(familyId, memberId, since = day, until = day).firstOrNull { it.logged_on == day }

    suspend fun deleteCycle(familyId: String, entryId: String, expectedUpdatedAt: String) =
        api.deleteCycle(familyId, entryId, expectedUpdatedAt)

    // --- pregnancy -- thin wrappers (week/trimester/countdown math is client-side in
    // ui/PregnancyScreen.kt; see web/src/lib/pregnancy.ts twin).
    suspend fun pregnancies(familyId: String, memberId: String): CollectedHistory<PregnancyOut> =
        api.pregnancyHistory(familyId, memberId)

    suspend fun createPregnancy(familyId: String, body: PregnancyCreate, idempotencyKey: String? = null): PregnancyOut =
        api.createPregnancy(familyId, body, idempotencyKey)

    suspend fun updatePregnancy(familyId: String, id: String, body: PregnancyUpdate): PregnancyOut =
        api.updatePregnancy(familyId, id, body)

    suspend fun deletePregnancy(familyId: String, id: String) =
        api.deletePregnancy(familyId, id)

    suspend fun pregnancyLogs(familyId: String, pregnancyId: String, cursor: String? = null): CollectedHistory<PregnancyLogOut> =
        api.pregnancyLogHistory(familyId, pregnancyId, cursor = cursor)

    suspend fun deletePregnancyLog(familyId: String, id: String) =
        api.deletePregnancyLog(familyId, id)

    // --- immunizations -- thin wrappers (schedule/due-overdue math is client-side in
    // ui/ImmunizationsScreen.kt; see web/src/lib/immunizations.ts twin).
    suspend fun immunizations(familyId: String, memberId: String): List<ImmunizationOut> =
        api.immunizations(familyId, memberId)

    suspend fun createImmunization(
        familyId: String,
        body: ImmunizationCreate,
        idempotencyKey: String? = null,
    ): ImmunizationOut = api.createImmunization(familyId, body, idempotencyKey)

    suspend fun deleteImmunization(familyId: String, id: String) =
        api.deleteImmunization(familyId, id)

    // --- health-history intake -- thin wrappers (the wizard renders the catalog generically
    // in ui/IntakeWizard.kt; twin of the web IntakeWizard). Apply-mapping stays server-side.
    suspend fun intakeCatalog(familyId: String): IntakeCatalogOut =
        api.intakeCatalog(familyId)

    /** Owner/member fills a history in-app: applies immediately (status="applied"). */
    suspend fun submitIntake(
        familyId: String,
        memberId: String,
        answers: IntakeAnswers,
        idempotencyKey: String? = null,
    ): IntakeSubmissionOut = api.submitIntake(familyId, memberId, IntakeSubmissionCreate(answers), idempotencyKey)

    // The review list: metadata pages filtered by the server; `cursor` resumes "Load more".
    suspend fun intakeSubmissionHistory(
        familyId: String, memberId: String? = null, status: String? = null, cursor: String? = null,
    ): CollectedHistory<IntakeSubmissionSummaryOut> = api.intakeSubmissionHistory(familyId, memberId, status, cursor)

    suspend fun intakeSubmission(familyId: String, submissionId: String): IntakeSubmissionOut =
        api.intakeSubmission(familyId, submissionId)

    suspend fun applyIntakeSubmission(familyId: String, submissionId: String): IntakeSubmissionOut =
        api.applyIntakeSubmission(familyId, submissionId)

    suspend fun rejectIntakeSubmission(familyId: String, submissionId: String): IntakeSubmissionOut =
        api.rejectIntakeSubmission(familyId, submissionId)

    /** Mint a capability link (returns token/url/password ONCE); optionally emails it. */
    suspend fun createIntakeLink(familyId: String, memberId: String, body: IntakeLinkCreate, stepUpToken: String? = null): IntakeLinkOut =
        api.createIntakeLink(familyId, memberId, body, stepUpToken)

    suspend fun intakeLinks(familyId: String, memberId: String): List<IntakeLinkOut> =
        api.intakeLinks(familyId, memberId)

    suspend fun deleteIntakeLink(familyId: String, linkId: String) =
        api.deleteIntakeLink(familyId, linkId)

    /** Import reproductive-health records from Health Connect into the cycle log. Reads one
     *  merged day per local date, then upserts each via [ApiService.logCycle]. Only days that HAVE HC data
     *  are written; for those, HC values are MERGED onto the day's existing entry (the backend
     *  upsert replaces the whole payload, so we preserve manually-logged flow/symptoms/mood/
     *  notes the user already entered). Returns the days found and the days imported.
     *
     *  A failed read of the existing days ABORTS the import and reaches the caller.
     *  It used to read as "nothing logged yet", and every imported day was then replaced by
     *  Health Connect's values alone — the user's own symptoms and notes gone, and a day kept
     *  private made shareable again.
     *
     *  A day that could not be SAVED is not a day with no data. When none were saved the first
     *  failure reaches the caller; a partial import reports found against imported. */
    suspend fun importCycleFromHealthConnect(
        familyId: String,
        memberId: String,
        since: Instant,
        until: Instant,
    ): CycleImportResult =
        tokens.duringLogin { importCycleFromHealthConnectNow(familyId, memberId, since, until) }

    private suspend fun importCycleFromHealthConnectNow(
        familyId: String,
        memberId: String,
        since: Instant,
        until: Instant,
    ): CycleImportResult {
        val days = health.readCycleDays(since, until)
        if (days.isEmpty()) return CycleImportResult(found = 0, imported = 0)
        val existing = api.cycleLogs(familyId, memberId).associateBy { it.logged_on }
        var imported = 0
        var failure: Exception? = null
        for (d in days) {
            val iso = d.date.toString()
            val prev = existing[iso]
            // One key per imported day, minted before its write: a transport-level re-send of THIS
            // request replays its receipt. Another import is a new request (the day is an upsert).
            val idempotencyKey = java.util.UUID.randomUUID().toString()
            try {
                api.logCycle(
                    familyId,
                    idempotencyKey = idempotencyKey,
                    body = CycleLogCreate(
                        member_id = memberId,
                        logged_on = iso,
                        // HC value wins where present; otherwise keep what the user logged.
                        flow = d.flow ?: prev?.flow,
                        symptoms = prev?.symptoms ?: emptyList(),
                        mood = prev?.mood,
                        notes = prev?.notes,
                        bbt = d.bbt ?: prev?.bbt,
                        lh_test = d.lhTest ?: prev?.lh_test,
                        cervical_mucus = d.cervicalMucus ?: prev?.cervical_mucus,
                        sexual_activity = d.sexualActivity ?: prev?.sexual_activity,
                        // The upsert rewrites the flag too, so carry "Keep private" across or an
                        // imported day silently loses its opt-out (iOS already does). A new day
                        // sends none: the server applies the family's "Private by default".
                        exclude_from_processing = prev?.exclude_from_processing,
                        // Replace only the version read above; a day changed since is refused.
                        expected_updated_at = prev?.updated_at,
                    ),
                )
                imported++
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                if (failure == null) failure = e
            }
        }
        if (imported == 0 && failure != null) throw failure
        return CycleImportResult(found = days.size, imported = imported)
    }

    /** Send the last year again ("Re-import"), each reading in place of the one already stored. Nothing is
     *  deleted first: readings the phone no longer holds, or that are older than a year, stay. One run only:
     *  if it is cut short, the person asks again. A later sync that finished it would undo their corrections. */
    suspend fun resyncHealthFromScratch(session: Session): HealthSyncResult =
        tokens.duringLogin { healthSyncLock.withLock { syncHealthNow(session, reimport = true) } }

    /** One sync at a time: the app and its background worker, both on a first sync, would store the same year twice. */
    private val healthSyncLock = kotlinx.coroutines.sync.Mutex()

    /** Read Health Connect since the last sync and push to the encrypted record via
     *  the batch endpoint (stamped with our registered source). [HealthSyncResult.incremental]
     *  is true when we'd synced before, so a zero count means "no NEW data" rather
     *  than "Health Connect is empty". */
    suspend fun syncHealth(session: Session): HealthSyncResult =
        tokens.duringLogin { healthSyncLock.withLock { syncHealthNow(session) } }

    private suspend fun syncHealthNow(session: Session, reimport: Boolean = false): HealthSyncResult =
        runHealthSync(session, reimport).let {
            tokens.setHealthSources(health.lastSources.filter(String::isNotBlank).toSet())
            it.copy(unread = health.lastUnread)
        }

    private suspend fun runHealthSync(session: Session, reimport: Boolean): HealthSyncResult {
        val memberId = session.selfMemberId ?: error("no personal record to sync into")
        val run = HealthRun(
            familyId = session.activeFamilyId,
            memberId = memberId,
            sourceId = ensureSource(session.activeFamilyId, memberId),
            granted = health.getGrantedPermissions(),
            until = Instant.now(),
        )
        health.startSync()
        val zone = java.time.ZoneId.systemDefault()
        fun startOf(day: java.time.LocalDate) = day.atStartOfDay(zone).toInstant()
        // What another family still waits for is kept for the next sync there.
        val (ours, elsewhere) = tokens.healthPending().mapNotNull { PendingHealthDays.parse(it) }
            .partition { it.family == run.familyId }
        if (reimport) {
            val complete = importHealthWindow(run, run.until.minus(365, ChronoUnit.DAYS), run.until, HealthImportMode.REPLACE_ALL)
            // Also what a first import had left to send.
            if (complete && run.foundAny) {
                tokens.setLastSync(DateTimeFormatter.ISO_INSTANT.format(run.until), elsewhere.map { it.encoded() }.toSet())
            }
            run.readFailure?.let { throw it }
            return run.result(incremental = false, complete = complete)
        }
        val today = run.until.atZone(zone).toLocalDate()
        val yearStart = today.minusDays(365)
        val cursor = tokens.lastSync()?.let { runCatching { Instant.parse(it) }.getOrNull() }
        // Without a cursor each sync would read an empty year slice by slice, and use up Health Connect's read limit.
        if (cursor == null && !health.hasRecords(startOf(yearStart), run.until, run.granted)) {
            return run.result(incremental = false, complete = true)
        }
        var synced = cursor
        // What is still to send besides the last days: the first import at the start, then what is
        // left of it, and days that records were written for late.
        val pending = if (cursor == null) mutableSetOf(PendingHealthDays(run.familyId, yearStart, today)) else {
            ours.mapNotNull { it.within(yearStart, today) }.toMutableSet()
        }
        suspend fun save() = synced?.let {
            tokens.setLastSync(DateTimeFormatter.ISO_INSTANT.format(it), (pending + elsewhere).map { days -> days.encoded() }.toSet())
        }
        var complete = true
        // Of the last days: what the person started the sync for, so it is reported as a failed sync.
        var failure: Exception? = null
        if (cursor == null) {
            addChangedHealthDays(run, pending, elsewhere)
        } else {
            // Overlap the incremental window by a few days. Health Connect source apps (watches,
            // Fitbit, Oura, OMRON, Google Fit…) commonly write readings LATER but stamped with an
            // EARLIER time, which a pure time-cursor never sees. Re-reading a short window each
            // sync, with `overwrite` so re-reads replace rather than duplicate, catches them. The
            // changes feed names the older days; where it has expired, this window is what is left.
            val since = minOf(cursor, run.until.minus(BACKFILL_LOOKBACK_DAYS, ChronoUnit.DAYS))
            addChangedHealthDays(run, pending, elsewhere)
            complete = try {
                importHealthWindow(run, since, run.until, HealthImportMode.INCREMENTAL)
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                run.failed(e)
                if (run.blockedBy != null) throw e
                failure = e
                false
            }
            failure = failure ?: run.readFailure
            if (complete) {
                if (run.foundAny) synced = run.until
                // The late records of the last days went up with them.
                val sinceDay = since.atZone(zone).toLocalDate()
                pending.filter { it.changedSince != null && it.last > sinceDay }.forEach {
                    pending -= it
                    if (it.first <= sinceDay) pending += it.copy(last = sinceDay)
                }
                save()
            }
        }
        // Newest first, a slice at a time. What failed before goes last, so that one item that never
        // gets through does not keep the rest of the year away. Part of it may be stored already: by an
        // earlier login or another app, or from an archive. Nobody asked to replace it, so it stays as
        // it is, corrections included, and only what is missing is added.
        run.blockedBy = null
        for (days in pending.sortedWith(compareBy({ it.failed }, { -it.last.toEpochDay() }))) {
            var rest: PendingHealthDays? = days
            while (rest != null && run.blockedBy == null && run.heldForKeys == 0) {
                val first = maxOf(rest.last.minusDays(HEALTH_SLICE_DAYS - 1), rest.first)
                var refused: Exception? = null
                val sent = try {
                    importHealthWindow(
                        run, startOf(first), minOf(startOf(rest.last.plusDays(1)), run.until),
                        HealthImportMode.ADD_MISSING, rest.changedSince, rest.types,
                    )
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    run.failed(e)
                    refused = e
                    false
                }
                if (cursor == null && rest.last == today) failure = refused ?: run.readFailure
                // All of it waits for the keys.
                if (run.heldForKeys > 0) break
                pending -= rest
                if (!sent) pending += rest.copy(first = first, failed = true)
                rest = if (first > rest.first) rest.copy(last = first.minusDays(1)) else null
                if (rest != null) pending += rest
                // An empty sync must NOT pin the window to "now", or history that an app writes
                // later is never seen.
                if (synced == null && run.foundAny && refused == null) synced = run.until
                save()
            }
        }
        failure?.let { throw it }
        return run.result(incremental = cursor != null, complete = complete && pending.isEmpty(), moreToSend = pending.isNotEmpty())
    }

    /** Local days still to send. With [changedSince], only what an app wrote after that: the rest of
     *  those days was sent before, and the person may have corrected or deleted it since. With [types]
     *  ([com.dossiermd.health.HealthConnectManager.changeTypes]), only those: allowed later than the others. */
    private data class PendingHealthDays(
        val family: String, val first: java.time.LocalDate, val last: java.time.LocalDate,
        val changedSince: Instant? = null, val failed: Boolean = false,
        val zone: String = java.time.ZoneId.systemDefault().id, val types: Set<String> = emptySet(),
    ) {
        fun encoded() = listOf(first, last, changedSince ?: "", failed, zone, family, types.joinToString(",")).joinToString("|")

        /** The part between [from] and [today], or null. A day begins at another moment in another
         *  time zone, so after a journey one more day is taken on both sides. */
        fun within(from: java.time.LocalDate, today: java.time.LocalDate): PendingHealthDays? {
            val here = java.time.ZoneId.systemDefault().id
            val margin = if (zone == here) 0L else 1L
            return copy(first = maxOf(first.minusDays(margin), from), last = minOf(last.plusDays(margin), today), zone = here)
                .takeIf { it.first <= it.last }
        }

        companion object {
            fun parse(text: String): PendingHealthDays? = runCatching {
                val parts = text.split("|")
                val (first, last, changedSince, failed, zone) = parts
                PendingHealthDays(
                    parts[5], java.time.LocalDate.parse(first), java.time.LocalDate.parse(last),
                    changedSince.ifEmpty { null }?.let(Instant::parse), failed.toBoolean(), zone,
                    parts[6].split(",").filter(String::isNotEmpty).toSet(),
                )
            }.getOrNull()
        }
    }

    /** Adds to [pending] the days of the last year on which Health Connect says records were added or
     *  changed, and moves on in its feed. */
    private suspend fun addChangedHealthDays(
        run: HealthRun, pending: MutableSet<PendingHealthDays>, elsewhere: List<PendingHealthDays>,
    ) {
        val types = health.changeTypes(run.granted)
        // The feed names what was written after the last look at it. An hour more, in case the phone's clock was set back.
        val since = tokens.healthChangesAt()?.minus(1, ChronoUnit.HOURS) ?: Instant.EPOCH
        val at = Instant.now()
        val before = tokens.healthChangesTypes()
        val changes = health.changesSince(tokens.healthChangesToken(), before == types, run.granted) ?: return
        val today = run.until.atZone(java.time.ZoneId.systemDefault()).toLocalDate()
        val gone = tokens.healthTypesGone().toMutableMap()
        if (before.isEmpty()) {
            // The whole year is pending for every type. Without access to older data it reaches back 30 days.
            if (HealthConnectManager.HISTORY !in types) tokens.setHealthHistoryTo(today.minusDays(30))
        } else {
            // A type that still had days to send when it was taken back starts again from nothing.
            val unsent = (pending + elsewhere).filter { it.changedSince == null }
            (before - types).filter { type -> unsent.none { it.types.isEmpty() || type in it.types } }.forEach { gone[it] = since }
            // Allowed after the others: its whole year is still to send, or what was written since it was taken back.
            val yearStart = today.minusDays(365)
            (types - before - HealthConnectManager.HISTORY).groupBy { gone.remove(it) }.forEach { (last, added) ->
                pending += PendingHealthDays(run.familyId, yearStart, today, changedSince = last, types = added.toSet())
            }
            if (HealthConnectManager.HISTORY in types - before) {
                val last = gone.remove(HealthConnectManager.HISTORY)
                // Later days were sent, and the person may have deleted some of them since.
                val to = if (last != null) today else tokens.healthHistoryTo() ?: today.minusDays(30)
                if (to >= yearStart) pending += PendingHealthDays(run.familyId, yearStart, to, changedSince = last)
            }
        }
        val days = changes.days.filterTo(java.util.TreeSet()) { day ->
            day in today.minusDays(365)..today && pending.none { it.types.isEmpty() && day in it.first..it.last }
        }
        while (days.isNotEmpty()) {
            val first = days.first()
            var last = first
            while (last.plusDays(1) in days) last = last.plusDays(1)
            days.removeAll { it <= last }
            pending += PendingHealthDays(run.familyId, first, last, changedSince = since)
        }
        tokens.setHealthChanges(changes.token, types, at, (pending + elsewhere).map { it.encoded() }.toSet(), gone)
    }

    private enum class HealthImportMode {
        /** The last days: each reading in place of an earlier copy, without the family's keys where that works. */
        INCREMENTAL,

        /** The first import: with the keys, or the server does not find a reading that came from an
         *  archive or another app and stores it twice. What is stored stays. */
        ADD_MISSING,

        /** "Re-import": with the keys, in place of what is stored. */
        REPLACE_ALL,
    }

    /** What one sync has done so far, over all its windows. */
    private class HealthRun(
        val familyId: String, val memberId: String, val sourceId: String, val granted: Set<String>, val until: Instant,
    ) {
        var accepted = 0
        var skippedCloud = 0
        var readingsSkippedCloud = 0
        var skippedStored = 0
        var heldForKeys = 0
        var found = 0
        // Sleep sessions and workouts go up one POST per item, and each can fail on its own. Any
        // item a later sync could still send keeps its window open ([HealthItemUpload.UNSENT]).
        var sleepFound = false
        var sleepImported = 0
        var sleepFailed = 0
        var workoutsFailed = 0
        val refused = mutableListOf<RefusedHealthItem>()

        /** Set when the server cannot be reached or takes nothing now, so further slices would fail too. */
        var blockedBy: Exception? = null

        /** Health Connect could not read the nights or workouts of a window. The rest is still sent first. */
        var readFailure: Exception? = null

        fun failed(error: Exception) {
            if (error !is retrofit2.HttpException || error.code() in setOf(401, 403, 404, 408, 428, 429, 502, 503, 504)) blockedBy = error
        }

        fun refuse(what: String, day: String, error: retrofit2.HttpException) {
            refused += RefusedHealthItem(what, day, com.dossiermd.ui.friendlyWriteError(error, "no reason given"))
        }

        /** Nights count: a phone that shares only sleep has no readings. */
        val foundAny get() = found > 0 || sleepFound

        fun result(incremental: Boolean, complete: Boolean, moreToSend: Boolean = false) = HealthSyncResult(
            count = accepted,
            incremental = incremental,
            submitted = found - readingsSkippedCloud - skippedStored - heldForKeys,
            sleepImported = sleepImported,
            sleepFailed = sleepFailed,
            sleepFound = sleepFound,
            workoutsFailed = workoutsFailed,
            skippedCloud = skippedCloud + readingsSkippedCloud,
            skippedStored = skippedStored,
            heldForKeys = heldForKeys,
            refused = refused,
            complete = complete,
            moreToSend = moreToSend,
            blockedBy = blockedBy,
        )
    }

    /** Send what Health Connect holds from [since] to [until]. False when a part could not be read, or
     *  did not reach the server and still can. A failed upload of readings throws. With [changedSince],
     *  only what an app wrote after that, and the totals of the days it wrote for. */
    private suspend fun importHealthWindow(
        run: HealthRun, since: Instant, until: Instant, mode: HealthImportMode, changedSince: Instant? = null,
        types: Set<String> = emptySet(),
    ): Boolean {
        val granted = if (types.isEmpty()) run.granted else health.permissionsOf(types, run.granted)
        val familyId = run.familyId
        val memberId = run.memberId
        val keepStored = mode == HealthImportMode.ADD_MISSING
        var unsent = 0
        val foundBefore = run.found
        val heldBefore = run.heldForKeys
        // `rawApi`, like every background uploader here: `repo.api`'s known-offline
        // short-circuit fails the call without trying while the process is marked offline,
        // which a worker's process can stay for as long as it lives (no screen, no recovery).
        suspend fun upload(chunk: List<MeasurementCreate>, backgroundWrite: String?) {
            try {
                val receipt = boundedUpload { rawApi.batchDevice(
                    familyId,
                    MeasurementBatch(
                        source_id = run.sourceId,
                        keep_stored = keepStored && backgroundWrite == null,
                        measurements = chunk,
                    ),
                    backgroundWrite = backgroundWrite,
                ) }
                run.accepted += receipt.measurements.size
                run.readingsSkippedCloud += receipt.skipped_cloud
                run.skippedStored += receipt.skipped_stored
                receipt.rejected.forEach { refusal ->
                    chunk.getOrNull(refusal.index)?.let { row -> run.refused += refusedReading(row, refusal.detail) }
                }
            } catch (e: retrofit2.HttpException) {
                // Defence in depth: the server no longer 404s a batch over a deleted source
                // (app/api/measurement.py batch_log_measurements treats an unknown-but-not-
                // foreign source as "no source"), but if this id is ever reported gone, forget
                // it so the NEXT sync recreates one instead of reusing a dead id forever.
                if (e.code() == 404) tokens.clearHealthSourceId()
                throw e
            }
        }
        // Rows only the family's keys can replace ([needsVaultKeysToReplace]) travel apart: the
        // server refuses a whole keyless batch over a custom series, and drops a fuller day total.
        val keylessRows = mutableListOf<MeasurementCreate>()
        val keyedRows = mutableListOf<MeasurementCreate>()
        // Write-only: the marker keeps `X-Vault-Grant` off this upload whatever started
        // the sync, a worker or the Sync button, and tells the server to take it keyless.
        suspend fun sendKeyless(atLeast: Int) {
            while (keylessRows.size >= atLeast) {
                val chunk = keylessRows.take(healthUploadCut(keylessRows, HEALTH_BATCH))
                upload(chunk, Network.BACKGROUND_WRITE_VALUE)
                keylessRows.subList(0, chunk.size).clear()
            }
        }
        // An ordinary write: it carries the family's keys when this device holds them (an
        // unlocked app, or a worker on a phone with no app lock). A 428 means it does not, right
        // now: the rows stay on the phone and hold the cursor, so the next sync that has the
        // keys sends them. Any other failure fails the sync, as above.
        suspend fun sendKeyed(atLeast: Int) {
            // Once refused, the rest would be too: a full year has many.
            if (run.heldForKeys > 0) {
                run.heldForKeys += keyedRows.size
                keyedRows.clear()
            }
            // A replacement goes after the reading it replaces, which may still wait above.
            if (keyedRows.size >= atLeast) sendKeyless(1)
            while (keyedRows.size >= atLeast) {
                val chunk = keyedRows.take(healthUploadCut(keyedRows, HEALTH_BATCH))
                try {
                    upload(chunk, null)
                } catch (e: retrofit2.HttpException) {
                    if (e.code() != 428) throw e
                    run.heldForKeys += chunk.size
                }
                keyedRows.subList(0, chunk.size).clear()
            }
        }
        fun row(it: com.dossiermd.health.HcSample) = MeasurementCreate(
            member_id = memberId,
            metric_type = it.metricType,
            custom_metric = it.customMetric,
            value = it.value,
            value2 = it.value2,
            unit = it.unit,
            measured_at = DateTimeFormatter.ISO_INSTANT.format(it.measuredAt),
            source = "health_app",
            // The originating app under Health Connect (Fitbit / Samsung Health / …), for
            // per-reading provenance. Null for aggregated daily totals (no single origin).
            source_app = it.originApp?.take(120),
            total_day = it.totalDay?.toString(),
            // The server replaces only the same phone writer (health_app and device count as one
            // source family, keyed by source_app), so other apps' and manual readings at the
            // same time stay. A day's total grows, so every sync replaces it.
            overwrite = !keepStored || it.totalDay != null,
        )
        // Each part is sent as it is read: a year of heart rate does not fit in memory.
        val readComplete = health.readSamples(since, until, granted, changedSince) { part ->
            // Collapse only exact duplicates. Identical values from different writers stay apart
            // so the server can drop the cloud-covered one and keep the other.
            val samples = part.distinct()
            val rows = samples.map(::row)
            run.found += rows.size
            // A full year goes up with the keys: without them the server does not find a reading
            // that came from an archive or another app, and would store it twice.
            rows.forEach { (if (mode != HealthImportMode.INCREMENTAL || needsVaultKeysToReplace(it)) keyedRows else keylessRows) += it }
            sendKeyless(HEALTH_BATCH + 1)
            sendKeyed(HEALTH_BATCH + 1)
        }
        sendKeyless(1)
        sendKeyed(1)
        // Import sleep sessions with their stage segments (powers the hypnogram). Dedup by
        // night_of so re-syncs don't create duplicate health_app entries.
        val zone = java.time.ZoneId.systemDefault()
        fun asleepMinutes(s: com.dossiermd.health.HcSleepSession): Double? = com.dossiermd.ui.deviceStageMinutes(SleepEntryOut(
            id = "", member_id = memberId, night_of = "",
            sleep_start = DateTimeFormatter.ISO_INSTANT.format(s.start),
            sleep_end = DateTimeFormatter.ISO_INSTANT.format(s.end),
            stages = s.stages.map {
                SleepStage(it.stage, DateTimeFormatter.ISO_INSTANT.format(it.start), DateTimeFormatter.ISO_INSTANT.format(it.end))
            },
        ))
        // The server keeps one entry per night, so of several sessions ending on one day the most
        // sleep is offered first. A session without stages counts for half its length: a similar one
        // with stages wins over it, a nap with stages does not.
        // A night belongs to the window it ends in, and may begin before it.
        // From midnight, or a nap after [since] would take the place of that day's night.
        val sleepSince = since.atZone(zone).toLocalDate().atStartOfDay(zone).toInstant()
        val sessions = try {
            health.readSleepSessions(sleepSince.minus(1, ChronoUnit.DAYS), until, granted, changedSince)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            run.readFailure = run.readFailure ?: e
            unsent++
            emptyList()
        }
            .filter { it.end >= sleepSince && (until == run.until || it.end < until) }
            .sortedByDescending { asleepMinutes(it) ?: (java.time.Duration.between(it.start, it.end).seconds / 120.0) }
        val firstDay = since.atZone(zone).toLocalDate().toString()
        val lastDay = until.atZone(zone).toLocalDate().toString()
        if (sessions.isNotEmpty()) {
            run.sleepFound = true
            // A failed duplicate check sends no night: read as "none on the server yet" it
            // re-POSTed every night in the window (a whole year on a first sync) as a burst of
            // 409s. They are counted instead and hold the cursor, as the workout loop below does
            // and the iOS twin (DossierMDRepository.swift syncHealth) does.
            val existingNights = try {
                boundedUpload { rawApi.sleepEntries(familyId, memberId, start = firstDay, end = lastDay) }
                    .filter { it.source == "health_app" }
                    .map { it.night_of }
                    .toMutableSet()
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                run.failed(e)
                null
            }
            if (existingNights == null) {
                val nights = sessions.map { it.end.atZone(zone).toLocalDate() }.distinct().size
                run.sleepFailed += nights
                unsent += nights
            } else sessions.forEach { s ->
                val night = s.end.atZone(zone).toLocalDate().toString()
                if (night in existingNights) return@forEach
                // One key per night, minted before its write: a transport-level re-send of THIS
                // request replays its receipt. A later sync skips the night by the night_of read above.
                val idempotencyKey = java.util.UUID.randomUUID().toString()
                val stages = s.stages.map {
                    SleepStage(it.stage, DateTimeFormatter.ISO_INSTANT.format(it.start), DateTimeFormatter.ISO_INSTANT.format(it.end))
                }.ifEmpty { null }
                val asleep = asleepMinutes(s)
                val upload = uploadHealthItem(run::failed, { run.refuse("Sleep", night, it) }) {
                    rawApi.createSleep(
                        familyId,
                        idempotencyKey = idempotencyKey,
                        body = SleepEntryCreate(
                            member_id = memberId,
                            night_of = night,
                            sleep_start = DateTimeFormatter.ISO_INSTANT.format(s.start),
                            sleep_end = DateTimeFormatter.ISO_INSTANT.format(s.end),
                            duration_min = asleep,
                            duration_basis = if (asleep != null) "device" else "unknown",
                            stages = stages,
                            source = "health_app",
                            source_app = s.originApp?.take(120),
                        ),
                    )
                }
                when (upload) {
                    HealthItemUpload.STORED -> { existingNights += night; run.sleepImported++ }
                    HealthItemUpload.ALREADY_STORED -> existingNights += night
                    HealthItemUpload.SKIPPED_CLOUD -> run.skippedCloud++
                    HealthItemUpload.REFUSED -> run.sleepFailed++
                    // The next sync sends it. Another session of that night must not take its place now.
                    HealthItemUpload.UNSENT -> { existingNights += night; run.sleepFailed++; unsent++ }
                }
            }
        }
        // Import wearable WORKOUTS as real workout-sessions (type/duration/route) — not just
        // the flat exercise-minutes metric. Re-syncs skip a session whose Health Connect ID is on
        // the record, and one that is there without it ([StoredWorkout]). Route points ride the normal create path
        // (server computes the Tier-0 summary + encrypts the track).
        var workoutsListed = false
        var existing: MutableList<StoredWorkout>? = null
        // One that another app began just before midnight may be the same workout.
        val firstWorkoutDay = since.atZone(zone).toLocalDate().minusDays(1).toString()
        // Its distance and calories may be of types that were sent before.
        val workoutAccess = if (types.isEmpty() || HealthConnectManager.WORKOUTS in types) run.granted else emptySet()
        try { health.readExerciseSessions(since, until, workoutAccess, changedSince) { page ->
            // One that began before this window belongs to the one before it.
            val hcWorkouts = page.filter { mode != HealthImportMode.ADD_MISSING || it.start >= since }
            // The server refuses only a second copy of the same ID. So a lookup that failed is not
            // "none on the server yet": read that way, it would re-POST workouts that are stored
            // without one. Send none this time, and keep the window open instead.
            if (!workoutsListed && hcWorkouts.isNotEmpty()) {
                workoutsListed = true
                val listed = try {
                    // Every page of the window, or none: a prefix would re-POST the unread rest.
                    boundedUpload { rawApi.workoutSessionHistory(familyId, memberId, start = firstWorkoutDay, end = lastDay) }.takeIf { it.complete }?.items
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    run.failed(e)
                    null
                }
                existing = listed
                    ?.map {
                        val start = runCatching { Instant.parse(it.started_at) }.getOrNull()
                        val mins = it.duration_min?.toLong()
                            ?: runCatching {
                                java.time.Duration.between(start, Instant.parse(it.ended_at)).toMinutes()
                            }.getOrDefault(0L)
                        StoredWorkout(
                            it.external_id, it.activity_type, it.performed_on, start,
                            end = runCatching { Instant.parse(it.ended_at) }.getOrNull(), minutes = mins,
                        )
                    }
                    ?.toMutableList()
            }
            val known = existing
            // Of two copies of one workout the first is stored: let it be the one with the GPS track.
            hcWorkouts.sortedBy { it.route.isEmpty() }.forEach { w ->
                val minutes = java.time.Duration.between(w.start, w.end).toMinutes()
                if (minutes <= 0) return@forEach
                if (known == null) {
                    run.workoutsFailed++
                    unsent++
                    return@forEach
                }
                val day = w.start.atZone(zone).toLocalDate().toString()
                val workout = StoredWorkout(w.id.ifEmpty { null }, w.activityType, day, w.start, w.end, minutes)
                if (known.any { it.id != null && it.id == workout.id || it.overlaps(workout) }) return@forEach
                // One workout typed in by hand stands for one session, not for each like it that day.
                val typedIn = known.indexOfFirst { it.isTypedIn(workout) }
                if (typedIn >= 0) {
                    known[typedIn] = workout
                    return@forEach
                }
                // With its reading first: once the workout is known, a retry would leave the reading out.
                if (changedSince != null) {
                    run.found++
                    keyedRows += row(health.exerciseMinutes(w.start, w.end).copy(originApp = w.originApp))
                    sendKeyed(1)
                }
                // Keyed per synced workout, as each night above: a re-send of this request (an auth
                // refresh) replays its receipt; a later sync skips it by the read above.
                val idempotencyKey = java.util.UUID.randomUUID().toString()
                val upload = uploadHealthItem(run::failed, { run.refuse("Workout", day, it) }) {
                    rawApi.logWorkout(
                        familyId,
                        idempotencyKey = idempotencyKey,
                        body = WorkoutSessionCreate(
                            member_id = memberId,
                            performed_on = day,
                            activity_type = w.activityType,
                            started_at = DateTimeFormatter.ISO_INSTANT.format(w.start),
                            ended_at = DateTimeFormatter.ISO_INSTANT.format(w.end),
                            source = "health_app",
                            source_app = w.originApp?.take(120),
                            title = w.title ?: w.originLabel?.let { "$it workout" },
                            duration_min = minutes.toDouble(),
                            route = w.route
                                .map { RoutePoint(lat = it.lat, lng = it.lng, ele = it.ele, t = it.t.epochSecond.toDouble()) }
                                .ifEmpty { null },
                            // Past these the server refuses the whole workout.
                            distance_m = w.distanceM?.takeIf { it in 0.0..1_000_000.0 },
                            calories = w.calories?.takeIf { it in 0.0..100_000.0 },
                            external_id = w.id.ifEmpty { null },
                        ),
                    )
                }
                when (upload) {
                    HealthItemUpload.STORED, HealthItemUpload.ALREADY_STORED -> known += workout
                    HealthItemUpload.SKIPPED_CLOUD -> run.skippedCloud++
                    HealthItemUpload.REFUSED -> run.workoutsFailed++
                    HealthItemUpload.UNSENT -> { run.workoutsFailed++; unsent++ }
                }
            }
        } } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            if (e is java.io.IOException || e is retrofit2.HttpException) run.failed(e)
            run.readFailure = run.readFailure ?: e
            unsent++
        }
        // A successful batch commits every valid row; omitted rows are permanent validation
        // skips or validated duplicate merges (app/api/measurement.py), not transient failures.
        // Failed uploads throw; incomplete Health Connect reads, unsent sleep/workouts and
        // readings held for the family's keys keep the window open, so the cursor never moves
        // past data still eligible for retry.
        val complete = readComplete && unsent == 0 && run.heldForKeys == heldBefore
        if (complete && run.found == foundBefore && sessions.isNotEmpty()) {
            // Nights alone post no readings, and only the batch records the sync on the source. The
            // nights are stored already, so a failure here only leaves "last synced" behind.
            try {
                upload(emptyList(), Network.BACKGROUND_WRITE_VALUE)
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
            }
        }
        return complete
    }

    /** One request of a sync, bounded: on a link that trickles, the socket timeouts never fire. */
    private suspend fun <T : Any> boundedUpload(send: suspend () -> T): T =
        kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.LONG_REQUEST_DEADLINE_MS) { send() }
            ?: throw java.net.SocketTimeoutException("no answer in time")

    /** A workout on the record, as far as the Health Connect sync needs it to know it again. */
    private class StoredWorkout(
        val id: String?, val activity: String, val day: String,
        val start: Instant?, end: Instant?, val minutes: Long,
    ) {
        // [minutes] can be moving time, which leaves out the pauses.
        private val end = end ?: start?.plusSeconds(minutes * 60)

        /** One workout recorded twice, by two apps or here and on a watch: one type, and at least
         *  half of the longer one is in both. */
        fun overlaps(other: StoredWorkout): Boolean {
            if (activity != other.activity || start == null || end == null) return false
            if (other.start == null || other.end == null) return false
            val shared = java.time.Duration.between(maxOf(start, other.start), minOf(end, other.end)).seconds
            val longer = maxOf(java.time.Duration.between(start, end), java.time.Duration.between(other.start, other.end))
            return shared > 0 && shared * 2 >= longer.seconds
        }

        /** This one was typed in without a start, and has the type, day and length of [other]. */
        fun isTypedIn(other: StoredWorkout): Boolean = start == null && activity == other.activity &&
            day == other.day && kotlin.math.abs(minutes - other.minutes) <= 1
    }

    /** How one Health Connect sleep session's or workout's POST ended. */
    private enum class HealthItemUpload {
        /** Created on the server by this request. */
        STORED,

        /** A 409: the night was already on the record (the documented case is a connector
         *  re-syncing a night the user typed in, app/api/sleep.py), so nothing new was stored. A
         *  cloud-precedence 409 is SKIPPED_CLOUD instead. */
        ALREADY_STORED,

        /** A connected cloud account supplies this item for this period (409 cloud_precedence).
         *  Terminal for this attempt: neither failed nor unsent. */
        SKIPPED_CLOUD,

        /** DossierMD refused THIS item — a 4xx about its content (a night over 24 h, a GPS fix
         *  with an impossible elevation). The same body gets the same answer on every retry, so it
         *  is reported but cannot hold the cursor: that would re-read an ever-growing window on
         *  every sync, for good. */
        REFUSED,

        /** It never got there — a transport failure, a 5xx, an appliance's or an expired session's
         *  401/403, a timeout, a rate limit, or a 428 (this device holds no family keys right
         *  now). A later sync could still send it. */
        UNSENT,
    }

    private suspend fun uploadHealthItem(
        unsent: (Exception) -> Unit, refused: (retrofit2.HttpException) -> Unit, send: suspend () -> Unit,
    ): HealthItemUpload = try {
        boundedUpload { send() }
        HealthItemUpload.STORED
    } catch (cancelled: kotlinx.coroutines.CancellationException) {
        throw cancelled
    } catch (e: retrofit2.HttpException) {
        when (e.code()) {
            409 -> {
                val cloud = runCatching {
                    com.google.gson.JsonParser.parseString(e.response()?.errorBody()?.string())
                        .asJsonObject.getAsJsonObject("detail")?.get("code")?.asString == "cloud_precedence"
                }.getOrDefault(false)
                if (cloud) HealthItemUpload.SKIPPED_CLOUD else HealthItemUpload.ALREADY_STORED
            }
            401, 403, 408, 428, 429 -> { unsent(e); HealthItemUpload.UNSENT }
            in 400..499 -> { refused(e); HealthItemUpload.REFUSED }
            else -> { unsent(e); HealthItemUpload.UNSENT }
        }
    } catch (e: Exception) {
        unsent(e)
        HealthItemUpload.UNSENT
    }

    /** Reuse this device's registered Health Connect source, or create one once. Over `rawApi`
     *  for the reason the batch upload is: the sync runs headless.
     *
     *  A failed lookup aborts: read as "no source yet" it registered a SECOND one.
     *  Twin: iOS DossierMDRepository.swift `ensureSource`. */
    private suspend fun ensureSource(familyId: String, memberId: String): String {
        tokens.healthSourceId()?.let { return it }
        val existing = rawApi.healthSources(familyId, memberId)
            .firstOrNull { it.kind == "google_health" }
        val id = existing?.id ?: rawApi.registerHealthSource(
            familyId,
            HealthSourceCreate(
                member_id = memberId,
                kind = "google_health",
                label = "Android · Health Connect",
            ),
        ).id
        tokens.setHealthSourceId(id)
        return id
    }

    // --- On-device CGM (LibreView) sync -------------------------------------------------------
    // The pull runs here on the device (its own IP); the LibreView password stays sealed in the
    // Keystore ([CgmCredentialStore]) and never reaches this server. Readings flow through the same
    // /measurements/batch seam as Health Connect. This is the only LibreView live path.

    /** [stored] are the minutes the server has now; [early] the ones it refused only because its
     *  clock is behind this phone's. */
    private data class IngestOutcome(val stored: Set<Long>, val early: Set<Long>) {
        val created: Int get() = stored.size
        val maxMillis: Long? get() = stored.maxOrNull()?.times(60_000L)
    }

    private suspend fun ingestGlucose(
        familyId: String,
        memberId: String,
        readings: List<GlucoseReading>,
        watermark: Long?,
    ): IngestOutcome {
        val drafts = buildGlucoseDrafts(readings, memberId, watermark)
        if (drafts.isEmpty()) return IngestOutcome(emptySet(), emptySet())
        val sourceId = ensureCgmSource(familyId, memberId)
        val stored = mutableSetOf<Long>()
        val early = mutableSetOf<Long>()
        drafts.chunked(2000).forEach { chunk ->
            val receipt = try {
                // `rawApi`: the broadcast receiver and the CGM worker run with no screen, in a process
                // that may have been left marked offline, where `repo.api` fails every call without
                // trying — and a 1-minute feed then rolls unsent readings out of its buffer. They
                // retry on their own schedule, so they always make the attempt; `connectCgm`, the
                // one foreground caller, pays it too.
                rawApi.batchDevice(
                    familyId,
                    MeasurementBatch(source = "device", source_id = sourceId, measurements = chunk),
                    backgroundWrite = Network.BACKGROUND_WRITE_VALUE, // write-only: no keys ride it
                )
            } catch (e: retrofit2.HttpException) {
                // Defence in depth — see the syncHealth batch call for the full rationale.
                if (e.code() == 404) tokens.clearCgmSourceId()
                throw e
            }
            // The server answers 200 even when it leaves every row out, for a person who is not in
            // this family for one. Only what it has counts as sent. TWIN: iOS ingestGlucose.
            check(receipt.skipped_invalid < chunk.size) { "no reading was stored" }
            val minutes = chunk.map { Instant.parse(it.measured_at).epochSecond / 60L }
            stored += minutes - receipt.rejected.mapTo(HashSet()) { minutes[it.index] }
            receipt.rejected.filter { it.detail.loc == listOf("measured_at") }.mapTo(early) { minutes[it.index] }
        }
        return IngestOutcome(stored, early)
    }

    /** Connect this device to LibreView: validate the credentials with a live pull, and ONLY on
     *  success seal + persist them (so bad credentials are never stored and no background worker
     *  hammers LibreLinkUp with them). Runs an initial sync in the same step. */
    suspend fun connectCgm(
        session: Session,
        memberId: String,
        email: String,
        password: String,
        region: String?,
    ): CgmSyncResult =
        tokens.duringLogin { connectCgmNow(session, memberId, email, password, region) }

    private suspend fun connectCgmNow(
        session: Session,
        memberId: String,
        email: String,
        password: String,
        region: String?,
    ): CgmSyncResult {
        val store = cgmCreds ?: return CgmSyncResult(0, "CGM storage unavailable")
        val familyId = session.activeFamilyId
        // 1. Validate the credentials with a live login+pull. A LibreView-side failure (bad login,
        //    no follower) throws HERE, before anything is persisted — so bad creds are never stored.
        val pull = try {
            libre.fetchGlucose(email, password, region)
        } catch (e: LibreLinkUpException) {
            return CgmSyncResult(0, e.message ?: "Could not connect to LibreView", e)
        }
        // 2. Credentials are good — persist the connection (sealed creds + member + resolved region
        //    + the one followed patient it imports, so another patient can never land here later).
        val sealed = withContext(Dispatchers.IO) { store.seal(CgmCredentials(email, password)) }
        tokens.saveCgmConnection(sealed, pull.region ?: region, memberId, pull.patientId)
        // 3. Initial ingest. A failure HERE is our own backend/network (not the credentials), so it's
        //    SOFT: the connection stays (error==null so the caller schedules the worker + shows
        //    "Connected"), the error is recorded, and the 15-min worker retries — mirroring how the
        //    server-pull connector saves the row and reflects the sync outcome in its status. This
        //    avoids the inconsistent "connected but no worker, told it failed" state.
        return try {
            val outcome = ingestGlucose(familyId, memberId, pull.readings, watermark = null)
            outcome.maxMillis?.let { tokens.setCgmWatermark(it) }
            tokens.addCgmReadingCount(outcome.created)
            tokens.setCgmLastSync(DateTimeFormatter.ISO_INSTANT.format(Instant.now()))
            tokens.setCgmLastError(null)
            CgmSyncResult(outcome.created, null)
        } catch (e: Exception) {
            tokens.setCgmLastError("Connected, but the first sync didn't complete — it'll retry.")
            CgmSyncResult(0, null, e) // connection established; not a credential failure
        }
    }

    /** Pull new glucose since the watermark and push it. Swallows its own errors onto the stored
     *  status (called from the background worker + a manual "Sync now"), never throws. */
    suspend fun syncCgm(session: Session): CgmSyncResult =
        tokens.duringLogin { syncCgmNow(session) }

    private suspend fun syncCgmNow(session: Session): CgmSyncResult {
        val store = cgmCreds ?: return CgmSyncResult(0, "CGM storage unavailable")
        val familyId = session.activeFamilyId
        val memberId = tokens.cgmMemberId() ?: return CgmSyncResult(0, "Not connected")
        val sealed = tokens.cgmSealedCreds() ?: return CgmSyncResult(0, "Not connected")
        val creds = withContext(Dispatchers.IO) { store.open(sealed) } ?: run {
            val m = "Stored LibreView credentials are unreadable — reconnect."
            tokens.setCgmLastError(m)
            return CgmSyncResult(0, m)
        }
        val pinned = tokens.cgmPatientId()
        val pull = try {
            libre.fetchGlucose(creds.email, creds.password, tokens.cgmRegion(), pinned)
        } catch (e: LibreLinkUpException) {
            val m = e.message ?: "Sync failed"
            tokens.setCgmLastError(m)
            return CgmSyncResult(0, m, e)
        } catch (e: Exception) {
            tokens.setCgmLastError("Sync failed")
            return CgmSyncResult(0, "Sync failed", e)
        }
        tokens.setCgmRegion(pull.region)
        // A connection made before patients were pinned pins on its first unambiguous sync.
        // Only if this is still the same, unpinned connection: a reconnect during the pull owns the pin.
        if (pinned == null && tokens.cgmPatientId() == null && tokens.cgmSealedCreds() == sealed) {
            tokens.setCgmPatientId(pull.patientId)
        }
        return try {
            val outcome = ingestGlucose(familyId, memberId, pull.readings, tokens.cgmWatermark())
            outcome.maxMillis?.let { tokens.setCgmWatermark(it) }
            tokens.addCgmReadingCount(outcome.created)
            tokens.setCgmLastSync(DateTimeFormatter.ISO_INSTANT.format(Instant.now()))
            tokens.setCgmLastError(null)
            CgmSyncResult(outcome.created, null)
        } catch (e: Exception) {
            tokens.setCgmLastError("Could not save readings")
            CgmSyncResult(0, "Could not save readings", e)
        }
    }

    /**
     * Send the readings another app PUSHED to us (the `glucodata.Minute` broadcast — see
     * [com.dossiermd.notify.GlucoseBroadcastReceiver]), oldest first, in [flushSlices]. False when
     * some still wait: the caller tries again.
     *
     * Goes through the same [ingestGlucose] as the LibreView pull, but has no watermark: a slice
     * leaves the buffer once the server has it. Each path only knows what it sent itself, so a pull
     * fills the gaps of the feed ([storedSourceApp] keeps a minute that both send to one reading).
     */
    suspend fun sendBroadcastGlucose(sliceDeadlineMs: Long = FLUSH_SLICE_DEADLINE_MS): Boolean =
        tokens.duringLogin { sendBroadcastGlucoseNow(sliceDeadlineMs) }

    private suspend fun sendBroadcastGlucoseNow(sliceDeadlineMs: Long): Boolean {
        while (true) {
            val (target, waiting) = tokens.cgmBroadcastOutbox(hasSession()) ?: return true
            val slice = flushSlices(waiting).firstOrNull() ?: return true
            val libreMember = tokens.cgmMemberId()
            val outcome = try {
                kotlinx.coroutines.withTimeoutOrNull(sliceDeadlineMs) {
                    ingestGlucose(
                        target.familyId, target.memberId,
                        slice.map { it.copy(sourceApp = storedSourceApp(it.sourceApp, target.memberId, libreMember)) },
                        watermark = null,
                    )
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                null
            }
            if (outcome == null) {
                tokens.restartCgmBroadcastDebounce(System.currentTimeMillis())
                return false
            }
            val done = slice.filterNot { it.minute in outcome.early }
            tokens.clearCgmBroadcastReadings(target, done, outcome.stored)
            if (outcome.created > 0) {
                tokens.addCgmReadingCount(outcome.created)
                tokens.setCgmLastSync(DateTimeFormatter.ISO_INSTANT.format(Instant.now()))
            }
            if (outcome.early.isNotEmpty()) return false
        }
    }

    suspend fun disconnectCgm() = tokens.clearCgm()

    suspend fun cgmStatus(): CgmStatus? {
        if (!tokens.cgmConnected()) return null
        return CgmStatus(
            memberId = tokens.cgmMemberId(),
            lastSync = tokens.cgmLastSync(),
            lastError = tokens.cgmLastError(),
            readingCount = tokens.cgmReadingCount(),
        )
    }

    /** Reuse this device's registered CGM source, or create one once (kind="device"). Over
     *  `rawApi`, for [ingestGlucose]'s reason. */
    private suspend fun ensureCgmSource(familyId: String, memberId: String): String {
        tokens.cgmSourceId()?.let { return it }
        val existing = runCatching { rawApi.healthSources(familyId, memberId) }
            .onFailure { if (it is kotlinx.coroutines.CancellationException) throw it }
            .getOrDefault(emptyList())
            .firstOrNull { it.kind == "device" && it.label == CGM_SOURCE_LABEL }
        val id = existing?.id ?: rawApi.registerHealthSource(
            familyId,
            HealthSourceCreate(member_id = memberId, kind = "device", label = CGM_SOURCE_LABEL),
        ).id
        tokens.setCgmSourceId(id)
        return id
    }

    // --- On-device screen-time sync (Android UsageStats) --------------------------------------
    // Screen time isn't a Health Connect type, so it has its own on-device reader
    // ([ScreenTimeManager]). Only the daily minute total leaves the phone, as a `screen_time`
    // measurement (source=device, one per day, overwrite so re-syncing a day replaces it). iOS
    // can't do this (Apple restricts Screen Time), so it's Android-only + manual elsewhere.

    /** Whether "Usage access" is granted to this app on this device. */
    fun screenTimeAccessGranted(): Boolean =
        appContext?.let { ScreenTimeManager.hasUsageAccess(it) } ?: false

    suspend fun screenTimeStatus(): ScreenTimeStatus? {
        if (!tokens.screenTimeEnabled()) return null
        return ScreenTimeStatus(
            memberId = tokens.screenTimeMemberId(),
            lastSync = tokens.screenTimeLastSync(),
            lastError = tokens.screenTimeLastError(),
        )
    }

    /** Turn on screen-time sync for [memberId] and run an initial sync. Requires usage access. */
    suspend fun enableScreenTime(session: Session, memberId: String): ScreenTimeSyncResult =
        tokens.duringLogin { enableScreenTimeNow(session, memberId) }

    private suspend fun enableScreenTimeNow(session: Session, memberId: String): ScreenTimeSyncResult {
        val ctx = appContext ?: return ScreenTimeSyncResult(0, "Screen time unavailable on this device")
        if (!ScreenTimeManager.hasUsageAccess(ctx)) {
            return ScreenTimeSyncResult(0, "Usage access isn't granted yet")
        }
        tokens.setScreenTimeEnabled(true)
        tokens.setScreenTimeMemberId(memberId)
        return syncScreenTime(session)
    }

    suspend fun disableScreenTime() {
        tokens.setScreenTimeEnabled(false)
        tokens.setScreenTimeLastError(null)
    }

    /** Read daily screen time and push it as `screen_time` measurements. Swallows its own errors
     *  onto the stored status (called from the worker + a manual "Sync now"), never throws. */
    suspend fun syncScreenTime(session: Session): ScreenTimeSyncResult =
        tokens.duringLogin { syncScreenTimeNow(session) }

    private suspend fun syncScreenTimeNow(session: Session): ScreenTimeSyncResult {
        val ctx = appContext ?: return ScreenTimeSyncResult(0, "Screen time unavailable on this device")
        if (!ScreenTimeManager.hasUsageAccess(ctx)) {
            val m = "Usage access isn't granted — turn it on in Settings."
            tokens.setScreenTimeLastError(m)
            return ScreenTimeSyncResult(0, m)
        }
        val familyId = session.activeFamilyId
        val memberId = tokens.screenTimeMemberId() ?: session.selfMemberId
            ?: return ScreenTimeSyncResult(0, "No person selected")
        val zone = ZoneId.systemDefault()
        val until = Instant.now() // before the read, so a day it calls finished is
        val days = withContext(Dispatchers.IO) { ScreenTimeManager.dailyScreenMinutes(ctx, 7) }
        return uploadScreenTime(familyId, days, memberId, zone, until)
    }

    internal suspend fun uploadScreenTime(
        familyId: String,
        days: List<Pair<java.time.LocalDate, Int>>,
        memberId: String,
        zone: ZoneId,
        until: Instant,
    ): ScreenTimeSyncResult {
        val drafts = screenTimeDrafts(days, memberId, zone, until)
        if (drafts.isEmpty()) {
            tokens.setScreenTimeLastSync(DateTimeFormatter.ISO_INSTANT.format(Instant.now()))
            tokens.setScreenTimeLastError(null)
            return ScreenTimeSyncResult(0, null)
        }
        return try {
            // `rawApi`, for the reason `syncHealth`'s upload is: the worker runs headless.
            // With the family's keys, so each day's fuller figure replaces the earlier one.
            val sent = try {
                rawApi.batch(familyId, MeasurementBatch(source = "device", measurements = drafts))
                drafts
            } catch (e: retrofit2.HttpException) {
                if (e.code() !in setOf(403, 409, 428)) throw e
                // No usable keys. A figure stored without the keys is never replaced, so only
                // finished days go up. Waiting instead would lose days: the phone keeps this
                // history for about a week.
                val today = until.atZone(zone).toLocalDate()
                val finished = screenTimeDrafts(days.filter { it.first < today }, memberId, zone, until)
                if (finished.isNotEmpty()) {
                    rawApi.batch(
                        familyId,
                        MeasurementBatch(source = "device", measurements = finished),
                        backgroundWrite = Network.BACKGROUND_WRITE_VALUE,
                    )
                }
                finished
            }
            tokens.setScreenTimeLastSync(DateTimeFormatter.ISO_INSTANT.format(Instant.now()))
            tokens.setScreenTimeLastError(null)
            ScreenTimeSyncResult(sent.size, null)
        } catch (e: Exception) {
            tokens.setScreenTimeLastError("Sync failed")
            ScreenTimeSyncResult(0, "Sync failed", e)
        }
    }

    /** Stream an assistant answer: emits each SSE frame (token/done/error) from the API's
     *  `/assistant/chat/stream`. Reading happens on IO; collect on Main to update the UI. */
    fun assistantStream(familyId: String, body: AssistantChatRequest): Flow<AssistantStreamEvent> =
        flow {
            val response = api.assistantChatStream(familyId, body)
            response.use { rb ->
                val source = rb.source()
                while (!source.exhausted()) {
                    val line = source.readUtf8Line() ?: break
                    if (!line.startsWith("data:")) continue
                    val json = line.removePrefix("data:").trim()
                    if (json.isEmpty()) continue
                    val event = runCatching { gson.fromJson(json, AssistantStreamEvent::class.java) }
                        .getOrNull()
                    if (event != null) emit(event)
                }
            }
        }.flowOn(Dispatchers.IO)

    private val gson = AppGson
}
