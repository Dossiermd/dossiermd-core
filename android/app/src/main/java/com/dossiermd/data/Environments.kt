package com.dossiermd.data

// TWIN: web/src/lib/regions.ts (REGIONS ids/labels/hosts — the web auth-page region
// selector redirects between the same origins; ids drive its cross-origin stamp).
// Change both together.

import com.dossiermd.BuildConfig

/**
 * The API servers one signed build can talk to — runtime selection replaces per-build server
 * baking.
 *
 * - The two production regions (EU default, US) are the user-visible data-residency choice
 *   on the auth screens.
 * - CUSTOM is "Your own server": a self-hosted DossierMD server whose address the person typed
 *   on the sign-in screen ([normalizeServerAddress], checked by [probeServer] before it is
 *   chosen). Its base URL lives in [ApiEnvironment.customBaseUrl]; with none it is unconfigured.
 *   TWIN: iOS Data/Environments.swift.
 * - STAGING is testers-only, unlocked by the hidden 7-tap on the auth screen's version text. Its
 *   host is not in source: a tester build supplies it (`mm.stagingHost`, see app/build.gradle.kts);
 *   without it there is no staging entry.
 * - DEV exists only in debug builds and keeps the local.properties / emulator loop working
 *   exactly as before (`mm.apiBaseUrl` → BuildConfig.API_BASE_URL).
 */
enum class ApiEnv(val id: String, val label: String, private val fixedUrl: String?) {
    PROD_EU("prod_eu", "Europe & UK", "https://app.eu.dossiermd.com/api/"),
    PROD_US("prod_us", "United States", "https://app.us.dossiermd.com/api/"),
    STAGING("staging", "Staging (internal)", stagingBaseUrlFor(BuildConfig.STAGING_HOST)),

    /** "Your own server": the typed address, held in [ApiEnvironment.customBaseUrl]. */
    CUSTOM("custom", ServerAddressCopy.own_server_label, null),

    /** Debug builds only — the `-Pmm.apiBaseUrl` / local.properties dev loop. */
    DEV("dev", "Dev", null),
    ;

    /** Retrofit base URL (always trailing-slash). DEV resolves the build-time dev URL, CUSTOM
     *  the typed address (empty while none is set — [isConfigured] is then false). */
    val baseUrl: String get() = when (this) {
        CUSTOM -> ApiEnvironment.customBaseUrl.orEmpty()
        else -> fixedUrl ?: BuildConfig.API_BASE_URL
    }

    /** False for STAGING in a build that was given no staging host, and for CUSTOM with no
     *  address set. */
    val isConfigured: Boolean get() = when (this) {
        STAGING -> fixedUrl != null
        CUSTOM -> ApiEnvironment.customBaseUrl != null
        else -> true
    }

    /** The service runs its own servers and backups, so the app leaves out advice only someone who
     *  runs a server can act on. TWIN: web `eeWeb.managedService`. */
    val isManagedService: Boolean get() = this != CUSTOM && this != DEV

    companion object {
        /** The two production regions — the visible data-residency choice on the auth screens. */
        val REGIONS: List<ApiEnv> = listOf(PROD_EU, PROD_US)

        /** Environments offered by the (unlocked) full picker. DEV only exists in debug builds;
         *  CUSTOM has its own entry beside the regions, never a row here. */
        fun available(debug: Boolean = BuildConfig.DEBUG): List<ApiEnv> =
            entries.filter { it.isConfigured && it != CUSTOM && (debug || it != DEV) }

        /** Release default = Production EU; debug default = the local dev server. */
        fun defaultFor(debug: Boolean = BuildConfig.DEBUG): ApiEnv = if (debug) DEV else PROD_EU

        /** Resolve a persisted id. Unknown/absent id — or DEV persisted but the build isn't
         *  debug (e.g. a debug install upgraded to release), STAGING persisted while this build
         *  has no staging host, or CUSTOM with no address — falls back to the build default. */
        fun resolve(id: String?, debug: Boolean = BuildConfig.DEBUG): ApiEnv {
            val env = entries.firstOrNull { it.id == id } ?: return defaultFor(debug)
            return if ((env == DEV && !debug) || !env.isConfigured) defaultFor(debug) else env
        }
    }
}

/** The staging API base URL for a build-supplied host; null (no staging entry) when blank. */
internal fun stagingBaseUrlFor(host: String): String? =
    host.trim().takeIf { it.isNotEmpty() }?.let { "https://$it/api/" }

/** Non-null when the active environment must be visibly flagged so a tester can never
 *  mistake it. The returned text is what the [com.dossiermd.ui.EnvironmentBadge] chip shows
 *  on the auth screens + app shell.
 *
 *  DEBUG builds badge EVERY environment. The selection is persisted in DataStore and outlives
 *  reinstalls, so a debug build left on PROD_EU used to look identical to a correctly
 *  configured local one — "can't reach my dev server" with nothing on screen to explain it.
 *  The chip is the only always-on statement of which server is being dialled.
 *
 *  RELEASE builds badge only the abnormal: STAGING always, and DEV if it ever survived into a
 *  release (impossible — [ApiEnv.resolve] already remaps it — but guard anyway). Production
 *  stays unbadged so ordinary users never see developer chrome. */
fun environmentBadge(env: ApiEnv, debug: Boolean = BuildConfig.DEBUG): String? = when {
    debug -> env.id.uppercase()
    env == ApiEnv.STAGING -> "STAGING"
    env == ApiEnv.DEV -> "DEV"
    else -> null
}

/**
 * Synchronous in-memory holder for the active environment, so the three base-URL consumers
 * (Retrofit builder, SSE URL, web-link builder) stay synchronous. Initialised at app start
 * from DataStore ([TokenStore.apiEnvId]) BEFORE the first client is built
 * (see [com.dossiermd.DossierMDApp.onCreate]), and updated only by the logged-out
 * environment switch ([com.dossiermd.DossierMDApp.switchEnvironment]), which also rebuilds
 * the Retrofit client — so a live session never changes base URL under its feet.
 */
object ApiEnvironment {
    @Volatile
    var current: ApiEnv = ApiEnv.defaultFor()
        private set

    /** The own server's API base URL (`https://host[:port]/api/`), or null when none is set. */
    @Volatile
    var customBaseUrl: String? = null
        private set

    val baseUrl: String get() = current.baseUrl

    /** Prime from the persisted id and own-server address (null = never chosen → build default).
     *  A stored address that no longer reads as one is dropped. */
    fun init(persistedId: String?, persistedCustomUrl: String? = null) {
        customBaseUrl = persistedCustomUrl?.let { (normalizeServerAddress(it) as? ServerAddress.Ok)?.baseUrl }
        current = ApiEnv.resolve(persistedId)
    }

    /** Select a preset; the own server's address is forgotten. */
    fun set(env: ApiEnv) {
        require(env != ApiEnv.CUSTOM) { "use setCustom" }
        customBaseUrl = null
        current = env
    }

    /** Select "Your own server" at [baseUrl], an already normalised address. */
    fun setCustom(baseUrl: String) {
        customBaseUrl = baseUrl
        current = ApiEnv.CUSTOM
    }
}
