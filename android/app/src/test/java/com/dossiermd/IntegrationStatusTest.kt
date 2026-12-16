package com.dossiermd

import com.dossiermd.data.IntegrationOut
import com.dossiermd.data.operatorFlagValue
import com.dossiermd.ui.DISCONTINUED_STATUS
import com.dossiermd.ui.FITBIT_RETIRED_NOTE
import com.dossiermd.ui.STRAVA_RETIRED_NOTE
import com.dossiermd.ui.IntegrationStatusPresentation
import com.dossiermd.ui.retiredConnectNote
import com.dossiermd.ui.connectActionLabel
import com.dossiermd.ui.integrationCallbackMessage
import com.dossiermd.ui.integrationStatus
import com.dossiermd.ui.integrationSyncMessage
import com.dossiermd.ui.betaNote
import com.dossiermd.ui.offerBetaNote
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Patient integration-state vocabulary. Web twin: `web/src/lib/integrations.test.ts`;
 * iOS twin: `ios/DossierMDTests/IntegrationStatusTests.swift`. Keep fixtures and copy identical.
 */
class IntegrationStatusTest {
    @Test
    fun `reports a manual retirement without claiming a successful sync`() {
        val discontinued = fixture(provider = "fitbit", status = DISCONTINUED_STATUS).copy(
            last_error = "Fitbit changed how apps connect, so this connection stopped on 30 October 2026.",
        )
        assertEquals(
            "Fitbit changed how apps connect, so this connection stopped on 30 October 2026.",
            integrationSyncMessage(discontinued),
        )
        assertEquals("Not syncing.", integrationSyncMessage(discontinued.copy(last_error = null)))
    }

    @Test
    fun `shows a vendor-retired connection as not syncing, with no sync or poll`() {
        val s = integrationStatus(fixture(provider = "fitbit", status = DISCONTINUED_STATUS))
        assertEquals("discontinued", DISCONTINUED_STATUS)
        assertEquals(IntegrationStatusPresentation("Not syncing", canSync = false), s)
    }

    @Test
    fun `offers no Fitbit connect and says why, in the twin copy`() {
        assertEquals(
            "Fitbit's Web API, which this connection uses, is turned off on 30 October 2026, so new Fitbit connections aren't offered. Fitbit data can also reach DossierMD through Health Connect, Apple Health or a Fitbit export file.",
            FITBIT_RETIRED_NOTE,
        )
        assertEquals(FITBIT_RETIRED_NOTE, retiredConnectNote("fitbit", offered = true))
        assertNull(retiredConnectNote("oura", offered = true))
    }

    @Test
    fun `offers no Strava connect and says why, in the twin copy`() {
        assertEquals(
            "DossierMD no longer syncs Strava, so new Strava connections aren't offered. Workouts already imported from Strava are kept, and a GPX or TCX file exported from Strava can still be imported as a workout.",
            STRAVA_RETIRED_NOTE,
        )
        assertEquals(STRAVA_RETIRED_NOTE, retiredConnectNote("strava", offered = false))
        // Once the server offers Strava again, it is a plain Beta offer.
        assertNull(retiredConnectNote("strava", offered = true))
        assertEquals(betaNote("Strava"), offerBetaNote("strava", "Strava", offered = true))
    }

    private val completedAt = "2026-09-10T08:30:00Z"
    private fun fixture(
        provider: String = "polar",
        status: String = "active",
        lastSyncedAt: String? = completedAt,
        readingCount: Int = 37,
    ) = IntegrationOut(
        id = "integration-1",
        provider = provider,
        member_id = "member-1",
        member_name = "Jane",
        status = status,
        last_synced_at = lastSyncedAt,
        last_error = if (provider == "polar") null else "Token expired",
        reading_count = readingCount,
    )

    @Test
    fun `missing target policy never offers a connector and explicit values are preserved`() {
        assertFalse(operatorFlagValue(emptyMap(), "integration_polar"))
        assertFalse(operatorFlagValue(emptyMap(), "integration_withings"))
        assertTrue(operatorFlagValue(mapOf("integration_polar" to true), "integration_polar"))
        assertFalse(operatorFlagValue(mapOf("integration_polar" to false), "integration_polar"))
    }

    @Test fun allProvidersUseDirectStatus() {
        listOf("polar", "withings", "oura", "fitbit", "dexcom", "strava").forEach { provider ->
            val row = fixture(provider = provider)
            val out = integrationStatus(row)
            assertEquals("active", out.label)
            assertTrue(out.canSync)
            assertEquals("Connected $provider — pulled 37 reading(s).", integrationCallbackMessage(row))
            assertEquals("Synced — 37 readings.", integrationSyncMessage(row))
            assertEquals("error", integrationStatus(fixture(provider = provider, status = "error")).label)
            assertEquals("Sync failed.", integrationSyncMessage(fixture(provider = provider, status = "error")))
        }
    }
    @Test fun partialSyncIsAnError() {
        val row = fixture(status = "error").copy(last_error = "partial: spo2")
        assertEquals("error", integrationStatus(row).label)
        assertEquals("Sync failed.", integrationSyncMessage(row))
    }
    @Test fun actionsRemainMemberScoped() {
        assertEquals("Reconnect Polar", connectActionLabel(listOf(fixture()), "polar", "Polar", "member-1"))
        assertEquals("Connect Polar", connectActionLabel(emptyList(), "polar", "Polar", "member-1"))
        assertEquals("Connect Polar", connectActionLabel(listOf(fixture()), "polar", "Polar", "member-2"))
        assertEquals("Connect Withings", connectActionLabel(listOf(fixture()), "withings", "Withings", "member-1"))
    }

    @Test
    fun beta_copy_matches_the_web_and_ios_twins() {
        for (label in listOf("Withings", "Dexcom", "Oura", "Fitbit", "Strava", "Polar")) {
            assertEquals(
                "Beta — this connection hasn't been checked against a real $label account yet. Compare your first sync with the $label app.",
                betaNote(label),
            )
        }
    }

    @Test
    fun offer_note_skips_the_retired_fitbit_and_strava_offers() {
        for ((key, label) in listOf("withings" to "Withings", "dexcom" to "Dexcom", "oura" to "Oura", "polar" to "Polar")) {
            assertEquals(betaNote(label), offerBetaNote(key, label, offered = true))
        }
        assertNull(offerBetaNote("fitbit", "Fitbit", offered = true))
        assertNull(offerBetaNote("strava", "Strava", offered = false))
        assertNull(offerBetaNote("libreview", "LibreView", offered = true))
    }

    @Test
    fun beta_decodes_true_false_and_an_older_cached_response() {
        val base = """{"id":"int-1","provider":"polar","member_id":"mem-1","status":"active"}"""
        val prefix = base.dropLast(1)
        assertTrue(Gson().fromJson("$prefix,\"beta\":true}", IntegrationOut::class.java).beta)
        assertFalse(Gson().fromJson("$prefix,\"beta\":false}", IntegrationOut::class.java).beta)
        assertFalse(Gson().fromJson(base, IntegrationOut::class.java).beta)
    }

    @Test fun ouraWorkoutUpgradeIsOfferedOnlyWhileTheGrantCannotReadWorkouts() {
        val blocked = fixture(provider = "oura", status = "active").copy(unavailable = listOf("workout"))
        assertEquals("Reconnect to add workouts",
            connectActionLabel(listOf(blocked), "oura", "Oura", "member-1"))
        assertEquals("Reconnect to add workouts",
            connectActionLabel(listOf(blocked.copy(status = "error")), "oura", "Oura", "member-1"))
        assertEquals("Connect Oura", connectActionLabel(listOf(blocked), "oura", "Oura", "member-2"))
        for (granted in listOf(blocked.copy(unavailable = emptyList()),
                               blocked.copy(unavailable = listOf("vO2_max")),
                               blocked.copy(unavailable = null))) {
            assertNotEquals("Reconnect to add workouts",
                connectActionLabel(listOf(granted), "oura", "Oura", "member-1"))
        }
        // A stale pre-existing duplicate row can't keep the nudge once the reused row reads workouts.
        val reused = blocked.copy(id = "reused", unavailable = emptyList())
        assertNotEquals("Reconnect to add workouts",
            connectActionLabel(listOf(reused, blocked.copy(id = "stale")), "oura", "Oura", "member-1"))
    }
    @Test fun polarExerciseHistoryCopyIsExact() {
        assertEquals(
            "Polar shares only exercises uploaded to Flow in the last 30 days and after connecting here. Earlier exercise history is unavailable.",
            com.dossiermd.ui.POLAR_HISTORY_NOTE,
        )
    }

    @Test fun cloudPrecedenceCopyNamesOnlyCoveredKinds() {
        val cases = listOf(
            Triple("withings", "Withings", "weight, height, body composition, blood pressure, SpO₂, temperature and VO₂ max"),
            Triple("dexcom", "Dexcom", "glucose readings"),
            Triple("oura", "Oura", "heart rate, resting heart rate, HRV, SpO₂, breathing rate, temperature deviation, VO₂ max, sleep and workouts"),
            Triple("fitbit", "Fitbit", "weight, BMI, resting heart rate, HRV, SpO₂, breathing rate and VO₂ max"),
            Triple("strava", "Strava", "workouts"),
            Triple("polar", "Polar", "heart rate, SpO₂, temperature, sleep and workouts"),
        )
        cases.forEach { (provider, label, kinds) ->
            val note = "While $label is connected here, it can supply $kinds. In Health Connect, while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs."
            assertEquals(note, com.dossiermd.ui.cloudPrecedenceNote(provider))
            assertEquals(note, com.dossiermd.ui.cloudPrecedenceNote(provider, "active"))
            assertEquals(
                "This connection is failing, so its $kinds may be missing for now. For the same $label data in Health Connect, while this connection covers these kinds and dates, the matching phone readings may be skipped. To use Health Connect instead, remove this connection. Readings skipped meanwhile can be restored with Re-import.",
                com.dossiermd.ui.cloudPrecedenceErrorNote(provider, "error"),
            )
            assertNull(com.dossiermd.ui.cloudPrecedenceErrorNote(provider, "active"))
            assertEquals(note, com.dossiermd.ui.cloudPrecedenceNote(provider, "error"))
            assertNull(com.dossiermd.ui.cloudPrecedenceNote(provider, "disabled"))
            assertNull(com.dossiermd.ui.cloudPrecedenceErrorNote(provider, "disabled"))
            assertFalse(com.dossiermd.ui.cloudPrecedenceErrorNote(provider, "error")!!.contains("reconnect", ignoreCase = true))
            // A retired connection covers nothing: no precedence copy, and never "reconnect".
            assertNull(com.dossiermd.ui.cloudPrecedenceNote(provider, DISCONTINUED_STATUS))
            assertNull(com.dossiermd.ui.cloudPrecedenceErrorNote(provider, DISCONTINUED_STATUS))
        }
        assertNull(com.dossiermd.ui.cloudPrecedenceNote("libreview"))
    }

    // A connect answer's authorize_url is opened only as an https address. Same vectors in web
    // integrations.test.ts and iOS IntegrationStatusTests.swift.
    @Test
    fun `opens only an https connect link`() {
        val vectors = listOf(
            "https://www.fitbit.com/oauth2/authorize?client_id=x&state=y" to true,
            "HTTPS://cloud.ouraring.com/oauth/authorize" to true,
            "https://flow.polar.com:443/oauth2/authorization" to true,
            "http://www.fitbit.com/oauth2/authorize" to false,
            "javascript:alert(document.cookie)" to false,
            " https://www.fitbit.com/" to false,
            "https://www.fitbit.com/\nx" to false,
            "https:///path" to false,
            "https://" to false,
            "intent://scan/#Intent;scheme=zxing;end" to false,
            "dossiermd://oauth?code=1" to false,
            "" to false,
        )
        for ((raw, ok) in vectors) {
            assertEquals(raw, if (ok) raw else null, com.dossiermd.ui.safeAuthorizeUrl(raw))
        }
    }
}
