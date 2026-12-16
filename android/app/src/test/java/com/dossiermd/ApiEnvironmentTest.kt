package com.dossiermd

import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.environmentBadge
import com.dossiermd.data.stagingBaseUrlFor
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Runtime API-environment selection (data/Environments.kt): defaults per build type,
 *  persisted-id round-trip, the debug-only DEV entry, and the staging badge rule. */
class ApiEnvironmentTest {

    @After
    fun resetHolder() {
        // ApiEnvironment is a process-wide singleton — restore the build default so
        // holder mutations can't leak between tests.
        ApiEnvironment.init(null)
    }

    @Test
    fun defaultPerBuildType() {
        assertEquals(ApiEnv.PROD_EU, ApiEnv.defaultFor(debug = false))
        assertEquals(ApiEnv.DEV, ApiEnv.defaultFor(debug = true))
    }

    @Test
    fun regionLabelsMatchTheWebTwin() {
        // TWIN: web/src/lib/regions.ts REGIONS labels + site REGION_APPS names. UK users are
        // served from the EU region, so its visible label names the UK too.
        assertEquals(listOf("Europe & UK", "United States"), ApiEnv.REGIONS.map { it.label })
    }

    @Test
    fun resolveRoundTripsEveryPersistedId() {
        for (env in ApiEnv.entries.filter { it.isConfigured }) {
            assertEquals(env, ApiEnv.resolve(env.id, debug = true))
        }
        // Release builds round-trip everything except DEV (which doesn't exist there).
        for (env in ApiEnv.entries.filter { it != ApiEnv.DEV && it.isConfigured }) {
            assertEquals(env, ApiEnv.resolve(env.id, debug = false))
        }
    }

    @Test
    fun stagingExistsOnlyWhenTheBuildNamesItsHost() {
        assertNull(stagingBaseUrlFor(""))
        assertNull(stagingBaseUrlFor("  "))
        assertEquals("https://staging.example.org/api/", stagingBaseUrlFor("staging.example.org"))
        // The unit-test build names no staging host: no entry, and a persisted choice falls back.
        assertFalse(ApiEnv.STAGING.isConfigured)
        assertFalse(ApiEnv.available(debug = true).contains(ApiEnv.STAGING))
        assertEquals(ApiEnv.PROD_EU, ApiEnv.resolve(ApiEnv.STAGING.id, debug = false))
        assertTrue(stagingBaseUrlFor("staging.example.org")!!.startsWith("https://"))
    }

    @Test
    fun resolveUnknownOrAbsentIdFallsBackToBuildDefault() {
        assertEquals(ApiEnv.PROD_EU, ApiEnv.resolve(null, debug = false))
        assertEquals(ApiEnv.PROD_EU, ApiEnv.resolve("garbage", debug = false))
        assertEquals(ApiEnv.DEV, ApiEnv.resolve(null, debug = true))
        assertEquals(ApiEnv.DEV, ApiEnv.resolve("garbage", debug = true))
    }

    @Test
    fun devIsDebugOnly() {
        assertFalse(ApiEnv.available(debug = false).contains(ApiEnv.DEV))
        assertTrue(ApiEnv.available(debug = true).contains(ApiEnv.DEV))
        // A persisted "dev" on a release build (debug install upgraded) maps to the default.
        assertEquals(ApiEnv.PROD_EU, ApiEnv.resolve(ApiEnv.DEV.id, debug = false))
    }

    @Test
    fun baseUrlsEndWithSlashForRetrofit() {
        // Retrofit requires the base URL to end in '/'; SSE + web-link builders assume it too.
        for (env in ApiEnv.available(debug = true)) {
            assertTrue("${env.id} baseUrl must end with /", env.baseUrl.endsWith("/"))
        }
    }

    @Test
    fun releaseBuildBadgesOnlyStagingAndAStrayDev() {
        assertEquals("STAGING", environmentBadge(ApiEnv.STAGING, debug = false))
        assertNull(environmentBadge(ApiEnv.PROD_EU, debug = false))
        assertNull(environmentBadge(ApiEnv.PROD_US, debug = false))
        // DEV should be impossible in a release build (resolve() remaps it) — flag it anyway.
        assertEquals("DEV", environmentBadge(ApiEnv.DEV, debug = false))
    }

    @Test
    fun debugBuildAlwaysNamesTheServerItTargets() {
        // REGRESSION: a debug build sitting on a persisted PROD_EU used to badge nothing, so it
        // looked identical to a correctly-configured local build — the app "just couldn't
        // connect" with nothing on screen saying it was dialling production.
        assertEquals("PROD_EU", environmentBadge(ApiEnv.PROD_EU, debug = true))
        assertEquals("PROD_US", environmentBadge(ApiEnv.PROD_US, debug = true))
        assertEquals("STAGING", environmentBadge(ApiEnv.STAGING, debug = true))
        assertEquals("DEV", environmentBadge(ApiEnv.DEV, debug = true))
    }

    @Test
    fun everyDebugBadgeIsNonEmptyForEveryEnv() {
        // The chip is the only always-on signal of the target server in a debug build; a null
        // or blank label for any env would silently reopen the hole above.
        for (env in ApiEnv.entries) {
            val badge = environmentBadge(env, debug = true)
            assertTrue("${env.id} must be badged in a debug build", !badge.isNullOrBlank())
        }
    }

    /**
     * PREMISE for the shipped network-security-config's `cleartextTrafficPermitted="false"`: a
     * release build has nowhere cleartext to go.
     *
     * Both halves matter, because the release APK still CARRIES the dev http URL —
     * `buildConfigField` sits in `defaultConfig`, so `ApiEnv.DEV.baseUrl` is a real http string in
     * a release binary. What makes it unreachable is `available`/`resolve` filtering DEV out. That
     * is two lines of code standing between the app and plaintext PHI over the wire, so they are
     * pinned here rather than left to a future simplification of `resolve`.
     */
    @Test
    fun everyEnvironmentAReleaseBuildCanReachIsHttps() {
        for (env in ApiEnv.available(debug = false)) {
            assertTrue("${env.id} must be https", env.baseUrl.startsWith("https://"))
        }
        // DEV is excluded because it IS the http dev loop — and it cannot be selected in release.
        assertFalse(ApiEnv.available(debug = false).contains(ApiEnv.DEV))
        assertEquals(ApiEnv.PROD_EU, ApiEnv.resolve(ApiEnv.DEV.id, debug = false))
    }

    @Test
    fun holderInitResolvesPersistedIdAndSetSwitches() {
        ApiEnvironment.init(ApiEnv.PROD_US.id)
        assertEquals(ApiEnv.PROD_US, ApiEnvironment.current)
        assertEquals(ApiEnv.PROD_US.baseUrl, ApiEnvironment.baseUrl)
        ApiEnvironment.set(ApiEnv.STAGING)
        assertEquals(ApiEnv.STAGING.baseUrl, ApiEnvironment.baseUrl)
    }

    @Test
    fun ownServerResolvesFromItsStoredAddressOnly() {
        ApiEnvironment.init(ApiEnv.CUSTOM.id, "https://health.example.org/api/")
        assertEquals(ApiEnv.CUSTOM, ApiEnvironment.current)
        assertEquals("https://health.example.org/api/", ApiEnvironment.baseUrl)
        // Never a row of the hidden picker: it has its own entry beside the regions.
        assertFalse(ApiEnv.available(debug = true).contains(ApiEnv.CUSTOM))
        // An ordinary production choice: no developer badge in a release build.
        assertNull(environmentBadge(ApiEnv.CUSTOM, debug = false))
        // Choosing a preset forgets the address.
        ApiEnvironment.set(ApiEnv.PROD_EU)
        assertNull(ApiEnvironment.customBaseUrl)
        assertFalse(ApiEnv.CUSTOM.isConfigured)
    }

    @Test
    fun ownServerWithNoUsableAddressFallsBackToTheDefault() {
        ApiEnvironment.init(ApiEnv.CUSTOM.id, null)
        assertEquals(ApiEnv.defaultFor(), ApiEnvironment.current)
        // A stored address that is not https never becomes the base URL.
        ApiEnvironment.init(ApiEnv.CUSTOM.id, "http://health.example.org/api/")
        assertEquals(ApiEnv.defaultFor(), ApiEnvironment.current)
        assertNull(ApiEnvironment.customBaseUrl)
    }
}
