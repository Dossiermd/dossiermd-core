package com.dossiermd.wear

import android.content.pm.PackageManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * The manifest IS the contract with the watch, and most of it is unenforceable by the compiler.
 *
 * On Wear OS 2 the *system* — not the AndroidX library — parses `SUPPORTED_TYPES` out of this
 * file, so a token order or a missing meta-data entry is a silent runtime failure on a fleet we
 * cannot test on. Three claims made elsewhere in the codebase are pinned here because they are
 * otherwise only prose: that the watch requests no INTERNET permission ("a renderer, never a
 * client"), that it is tethered rather than standalone, and that GOAL_PROGRESS is listed last so
 * a Wear 2 system that has never heard of the type still finds a usable one before it.
 *
 * The per-service sweeps run over the services the MANIFEST declares, so a newly added
 * complication is covered without anyone remembering to extend a list here.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36])
class WearManifestTest {

    private val context = RuntimeEnvironment.getApplication()

    private companion object {
        const val BIND_COMPLICATION = "com.google.android.wearable.permission.BIND_COMPLICATION_PROVIDER"
        const val BIND_TILE = "com.google.android.wearable.permission.BIND_TILE_PROVIDER"
        const val STANDALONE = "com.google.android.wearable.standalone"

        /** The exact type list each service must advertise, keyed by simple class name. */
        val EXPECTED_TYPES = mapOf(
            "ReadinessComplicationService" to "RANGED_VALUE,SHORT_TEXT",
            "DosesComplicationService" to "RANGED_VALUE,SHORT_TEXT",
            "NextReminderComplicationService" to "SHORT_TEXT,LONG_TEXT",
            "LatestReadingComplicationService" to "SHORT_TEXT,LONG_TEXT",
            "WaterComplicationService" to "SHORT_TEXT,RANGED_VALUE,GOAL_PROGRESS",
        )
    }

    // --- the derivation every other sweep depends on ---

    @Test
    fun `the manifest declares every complication the code ships`() {
        val declared = manifestComplicationClasses(context).toSet()

        assertEquals(
            "every complication service must be resolvable from the manifest",
            EXPECTED_COMPLICATION_COUNT,
            declared.size,
        )
        // THE reason COMPLICATION_SERVICES is internal. A complication missing from that list
        // still renders, but is never asked to re-read — so after a duress wipe it would sit on
        // the wrist still showing the data that was supposed to have been erased.
        assertEquals(
            "COMPLICATION_SERVICES (the duress refresh fan-out) must match the manifest",
            declared,
            COMPLICATION_SERVICES.toSet(),
        )
    }

    // --- complications ---

    @Test
    fun `every complication service is bindable by a watch face`() {
        manifestComplicationServices(context).forEach { info ->
            assertTrue("${info.name} must be exported", info.exported)
            // Without this permission ANY app could bind the service; with it, only the system's
            // watch-face host can.
            assertEquals("${info.name} permission", BIND_COMPLICATION, info.permission)
        }
    }

    @Test
    fun `no complication polls`() {
        manifestComplicationServices(context).forEach { info ->
            // The containsKey guard is essential: getInt's default is also 0, so without it a
            // service that declared no period at all would pass.
            assertTrue(
                "${info.name} must declare $UPDATE_PERIOD_META",
                info.metaData.containsKey(UPDATE_PERIOD_META),
            )
            // 0 = never wake us on a timer. The watch has no data source of its own; everything
            // arrives by push, so a period here would burn battery to re-read unchanged prefs.
            assertEquals("${info.name} update period", 0, info.metaData.getInt(UPDATE_PERIOD_META))
        }
    }

    @Test
    fun `each complication advertises exactly the types it can render`() {
        manifestComplicationServices(context).forEach { info ->
            val simpleName = info.name.substringAfterLast('.')
            val expected = EXPECTED_TYPES[simpleName]
                ?: error("$simpleName is declared in the manifest but has no expected type list here")
            assertEquals(
                "$simpleName $SUPPORTED_TYPES_META",
                expected,
                info.metaData.getString(SUPPORTED_TYPES_META),
            )
        }
    }

    @Test
    fun `water lists GOAL_PROGRESS last so a Wear 2 system reads a known type first`() {
        val types = declaredTypesOf(context, WaterComplicationService::class.java).map { it.name }

        // GOAL_PROGRESS is a Wear OS 4 type. On Wear OS 2 the SYSTEM parses this string, and what
        // it makes of an unknown trailing token is undefined — but everything BEFORE the token it
        // chokes on is types it does know. Leading with the legacy pair is what keeps the
        // complication usable there; reordering this list is a silent regression on old watches.
        assertEquals("GOAL_PROGRESS must be last", "GOAL_PROGRESS", types.last())
        assertTrue("a legacy type must come first", types.first() in setOf("SHORT_TEXT", "RANGED_VALUE"))
    }

    // --- tile ---

    @Test
    fun `the tile is bindable only by the tile host`() {
        val info = serviceInfoOf(context, ReadinessTileService::class.java)
        assertTrue("the tile must be exported", info.exported)
        assertEquals(BIND_TILE, info.permission)
    }

    // --- what the watch is ---

    @Test
    fun `the watch app is tethered, not standalone`() {
        @Suppress("DEPRECATION")
        val meta = context.packageManager
            .getApplicationInfo(context.packageName, PackageManager.GET_META_DATA).metaData

        // Claiming standalone would let Play install this on a watch paired to an iPhone, where it
        // could never receive a single payload and would show an empty face forever.
        // getBoolean defaults to false, so assert the key is really there before trusting it.
        assertTrue("standalone must be declared", meta.containsKey(STANDALONE))
        assertFalse("the watch app must not claim standalone", meta.getBoolean(STANDALONE))
    }

    @Test
    fun `the watch requests no INTERNET permission`() {
        @Suppress("DEPRECATION")
        val requested = context.packageManager
            .getPackageInfo(context.packageName, PackageManager.GET_PERMISSIONS)
            .requestedPermissions.orEmpty().toList()

        // "The watch is a renderer, never a client." Not asking for the permission is what makes
        // that claim checkable rather than merely stated — an API client cannot be added here
        // without this test going red.
        assertFalse(
            "the watch must not request INTERNET, got $requested",
            requested.contains("android.permission.INTERNET"),
        )
    }
}
