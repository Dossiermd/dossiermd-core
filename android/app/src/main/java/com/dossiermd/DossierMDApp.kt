package com.dossiermd

import android.app.Application
import android.os.StrictMode
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.CgmCredentialStore
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.LibreLinkUpClient
import com.dossiermd.data.Network
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineReplay
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultKey
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.notify.OldFilesWorker
import com.dossiermd.notify.Reminders
import com.dossiermd.notify.ensureNotificationChannel
import kotlinx.coroutines.runBlocking

/** Lightweight manual DI: builds the API client + repository once and hands them
 *  to screens. (No Hilt — keeps the build simple on this AGP/Gradle setup.) */
class DossierMDApp : Application() {
    lateinit var repository: DossierMDRepository
        private set

    override fun onCreate() {
        super.onCreate()
        // First, so the startup path below is covered too.
        if (BuildConfig.DEBUG) enableDebugStrictMode()
        sharedScreenState()
        // Every PIN blob is sealed again under a Keystore key (see PinLock).
        com.dossiermd.data.PinLock.outer = com.dossiermd.data.KeystorePinWrap
        val tokens = TokenStore(this)
        // Resolve the persisted API environment BEFORE the first client is built, so every
        // network use (incl. background workers) hits the selected server. Synchronous one-row
        // DataStore read — the same startup pattern as MainActivity.applySecureScreen.
        runBlocking {
            ApiEnvironment.init(
                runCatching { tokens.apiEnvId() }.getOrNull(),
                runCatching { tokens.apiCustomUrl() }.getOrNull(),
            )
        }
        val clients = Network.build(tokens)
        repository = DossierMDRepository(
            clients.service,
            tokens,
            HealthConnectManager(this),
            LibreLinkUpClient(),
            CgmCredentialStore(this),
            // Offline vault: encrypted snapshot + write queue under
            // app-private storage, sealed under a software data key the Keystore key (VaultKey) wraps.
            vault = OfflineVault(java.io.File(filesDir, "offline_vault")) { VaultKey.get() },
            appContext = this,
            refreshClients = clients,
        )
        ensureNotificationChannel(this)
        Reminders.schedule(this)
        // Drain any quick-logs captured offline last session (network-constrained, KEEP).
        OfflineReplay.schedule(this)
        OldFilesWorker.schedule(this)
    }

    /** Switch the active API environment — a preset, or with [customBaseUrl] (an already
     *  normalised and checked address) "Your own server". Only reachable while LOGGED OUT (the
     *  picker lives on the auth screens): clears any stale tokens (a token minted by one server
     *  is junk — or worse — on another), wipes the offline vault and queue (so neither crosses
     *  servers), persists the choice, then rebuilds the Retrofit client so the login that follows
     *  (and everything after it) hits the new base URL. */
    suspend fun switchEnvironment(env: ApiEnv, customBaseUrl: String? = null) {
        require((env == ApiEnv.CUSTOM) == (customBaseUrl != null))
        if (ApiEnvironment.current == env && ApiEnvironment.customBaseUrl == customBaseUrl) return
        repository.tokens.clear() // safety: no cross-environment token reuse
        repository.wipeOfflineVault() // ditto: no cross-environment snapshot/queue reuse
        repository.tokens.setApiServer(env.id, customBaseUrl)
        if (customBaseUrl != null) ApiEnvironment.setCustom(customBaseUrl) else ApiEnvironment.set(env)
        val clients = Network.build(repository.tokens)
        repository.rebindApi(clients.service, clients)
    }

    companion object {
        fun repository(app: Application): DossierMDRepository = (app as DossierMDApp).repository
    }
}

/**
 * The screen state that code outside `ui/` also reaches, such as the network callbacks. Created in
 * onCreate, before any screen: when a background thread is the first to touch one while a screen
 * composes, that screen can't read the new state and the app crashes ("Reading a state that was
 * created after the snapshot was taken"). SharedScreenStateTest keeps the list complete.
 */
internal fun sharedScreenState(): List<Any> = listOf(
    com.dossiermd.data.ClientUpgradeState,
    com.dossiermd.data.FamilyKeyChange,
    com.dossiermd.data.VaultUnlockPrompt,
    com.dossiermd.notify.RouteRecorder,
    com.dossiermd.ui.DateFormatPrefs,
    com.dossiermd.ui.OfflineState,
    com.dossiermd.ui.PrivateOmitted,
)

/**
 * Debug builds report main-thread disk and network I/O, and leaked resources, to logcat.
 *
 * "Never on the UI thread" is written into the offline vault's and the queue's kdocs and was
 * enforced nowhere, so blocking reads on Main were only ever found as an ANR on a slow device.
 * LOG only: the app has existing violations, and a death or dialog
 * penalty would make every debug build unusable until they are all gone.
 *
 * Each builder starts from the CURRENT policy, never from an empty one — `Builder()` has no mask,
 * so a fresh policy would silently drop the platform defaults that throw
 * `NetworkOnMainThreadException` and `FileUriExposedException`, and a debug build would stop
 * crashing on bugs that crash a release build.
 */
internal fun enableDebugStrictMode() {
    StrictMode.setThreadPolicy(
        StrictMode.ThreadPolicy.Builder(StrictMode.getThreadPolicy())
            .detectDiskReads()
            .detectDiskWrites()
            .detectNetwork()
            .penaltyLog()
            .build(),
    )
    StrictMode.setVmPolicy(
        StrictMode.VmPolicy.Builder(StrictMode.getVmPolicy())
            .detectLeakedClosableObjects()
            .detectLeakedSqlLiteObjects()
            .detectActivityLeaks()
            .detectLeakedRegistrationObjects()
            .penaltyLog()
            .build(),
    )
}
