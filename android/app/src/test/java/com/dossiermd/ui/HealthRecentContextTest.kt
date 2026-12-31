package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.health.HealthConnectAccess
import com.dossiermd.ui.theme.ThemeMode
import java.time.Instant
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HealthRecentContextTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val now = Instant.parse("2026-09-09T10:00:00Z")
    private val path = "families/$FAMILY_ID/measurements"
    private val nightsPath = "families/$FAMILY_ID/sleep-entries"
    private fun night(id: String, end: String, source: String = "health_app", minutes: Int = 408, app: String = "Fitbit") =
        """{"id":"$id","member_id":"mem-1","night_of":"${end.take(10)}","source":"$source","source_app":"$app","duration_min":$minutes,"duration_basis":"device","sleep_start":"2026-09-01T22:00:00Z","sleep_end":"$end"}"""
    private val access = HealthConnectAccess(true, false, false, listOf("Blood Pressure", "Weight", "Steps", "Resting Heart Rate", "Sleep Session", "Blood Glucose", "Oxygen Saturation", "Body Temperature").map { it to (it != "Body Temperature") })
    private fun row(id: String, member: String = "mem-1", source: String = "hc", at: String = "2026-09-09T08:00:00Z", value: Int = 58) =
        """{"id":"$id","member_id":"$member","metric_type":"other","custom_metric":"resting_heart_rate","value":$value,"unit":"bpm","measured_at":"$at","source":"health_app","source_id":"$source","source_app":"Fitbit"}"""
    private fun metric(id: String, type: String, value: Double, unit: String, value2: Double? = null, custom: String? = null) =
        """{"id":"$id","member_id":"mem-1","metric_type":"$type","custom_metric":${custom?.let { "\"$it\"" } ?: "null"},"value":$value,"value2":${value2 ?: "null"},"unit":"$unit","measured_at":"2026-09-09T08:00:00Z","source":"health_app","source_id":"hc","source_app":"Fitbit"}"""
    @Before fun setup() {
        api = FakeApi()
            .on("families/$FAMILY_ID/health-sources", """[{"id":"hc","member_id":"mem-1","kind":"google_health","label":"Health Connect","reading_count":18772,"last_synced_at":"2026-09-09T09:00:00Z"}]""")
            .on(path, "[${row("latest")},${metric("bp", "blood_pressure", 118.0, "mmHg", 76.0)},${metric("weight", "weight", 72.4, "kg")},${metric("steps", "steps", 8240.0, "steps")},${metric("glucose", "blood_glucose", 5.2, "mmol/L")},${row("manual", source = "csv", value = 99)},${row("other-person", member = "mem-2", value = 101)},${row("old", at = "2026-08-01T08:00:00Z", value = 120)}]")
            .on(nightsPath, "[${night("older", "2026-09-08T06:30:00Z", minutes = 300)},${night("latest", "2026-09-09T08:30:00+02:00")},${night("typed", "2026-09-09T09:00:00Z", source = "manual", minutes = 200)},${night("iphone", "2026-09-09T09:30:00Z", app = "Apple Health")}]")
    }
    @After fun close() { api.stop() }
    @Test fun lightUsesSavedSourceValueWithoutInventingNewSyncCount() = render(false)
    @Test fun darkDoubleTextKeepsValueAndAllControlsReachable() = render(true)
    private fun render(large: Boolean) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            VitalsScreen(vm, testSession(), {}, accessReader = { access }, now = now)
        }
        compose.awaitText("Fitbit · 58 bpm")
        compose.onNodeWithText("18772").assertExists()
        compose.onNodeWithText("Total readings encrypted and filed").assertExists()
        compose.onNodeWithText("99 bpm", substring = true).assertDoesNotExist()
        compose.onNodeWithText("101 bpm", substring = true).assertDoesNotExist()
        compose.onNodeWithText("120 bpm", substring = true).assertDoesNotExist()
        compose.awaitText("Fitbit · Recorded asleep 6h 48m")
        compose.onNodeWithText("Not shared: body temperature.").assertExists()
        compose.onNodeWithText("No reading in past 7 days (1)", substring = true).assertExists()
        compose.onNodeWithText("8,240 steps today, as of", substring = true).assertExists()
        compose.onNodeWithText("Sync now").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Permissions").assertIsDisplayed().assertIsEnabled()
        compose.capture(if (large) "health-recent-context-dark-large" else "health-recent-context-light")
        compose.onNodeWithText("Fitbit · 58 bpm").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Fitbit · 58 bpm", substring = true).assertExists()
        assertTrue(api.requestUrls.any { it.contains("member_id=mem-1") && it.contains("limit=500") && it.contains("start=") && it.contains("end=") })
        assertFalse(api.requests.any { it.startsWith("POST ") })
    }
    @Test fun aTapOnATypeOpensItsHistory() {
        val opened = mutableListOf<String>()
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            VitalsScreen(vm, testSession(), {}, accessReader = { access }, now = now, onOpenMetric = { opened += it }, onOpenSleep = { opened += "sleep" })
        }
        compose.awaitText("Fitbit · 58 bpm")
        compose.awaitText("Fitbit · Recorded asleep 6h 48m")
        compose.onNodeWithText("8,240 steps today, as of", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Fitbit · 58 bpm").performScrollTo().performClick()
        compose.onNodeWithText("Fitbit · Recorded asleep 6h 48m").performScrollTo().performClick()
        compose.onNodeWithText("No reading in past 7 days (1)", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("SpO₂").performScrollTo().performClick()
        assertEquals(listOf("steps", "other:resting_heart_rate", "sleep", "oxygen_saturation"), opened)
    }
    @Test fun aTypeThatCouldNotBeReadIsNotCalledEmpty() {
        val vm = testViewModel(api.repository())
        MainViewModel::class.java.getDeclaredMethod("setAuth", AuthState::class.java).apply { isAccessible = true }
            .invoke(vm, AuthState.LoggedIn(testSession()))
        vm.recordHealthSync(testSession(), 4, true, unread = setOf("Oxygen Saturation"))
        compose.renderScreen { VitalsScreen(vm, testSession(), {}, accessReader = { access }, now = now) }
        compose.awaitText("Couldn't be read in the last sync")
        compose.onNodeWithText("No reading in past 7 days", substring = true).assertDoesNotExist()
    }
    @Test fun aDayTotalNamesItsDayAndTodaysTheTimeItWasCounted() {
        val oldZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "UTC"
            val steps = com.dossiermd.data.MeasurementOut("s", "mem-1", "steps", "steps", "2026-09-09T12:00:00Z", 198.0)
            val summary = healthReadingSummary(steps, "2026-09-09T09:20:00Z", now)
            assertEquals("198 steps today, as of ${fmtTime(java.time.LocalTime.of(9, 20))}", summary)
            assertEquals("198 steps today", healthReadingSummary(steps, null, now))
            assertEquals("198 steps today. Couldn't be read in the last sync",
                healthReadingSummary(steps, "2026-09-09T09:20:00Z", now, unread = true))
            assertEquals("198 steps on ${fmtDate("2026-09-08")}",
                healthReadingSummary(steps.copy(measured_at = "2026-09-08T12:00:00Z"), "2026-09-09T09:20:00Z", now))
        } finally { DateFormatPrefs.timeZone = oldZone }
    }
    @Test fun everyTypeOpensAHistory() {
        testViewModel(api.repository()).repo.health.readTypeLabels().filterNot(::isSleepLabel).forEach {
            assertNotNull(it, healthContextMetric(it))
        }
    }
    @Test fun whatIsNotAllowedIsNamedAndCanBeAllowed() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            VitalsScreen(vm, testSession(), {}, accessReader = { access.copy(history = false, background = false, routes = false) }, now = now)
        }
        compose.awaitText("Not shared: body temperature.")
        compose.onNodeWithText("Data from more than 30 days before you connected isn't shared.").assertExists()
        compose.onNodeWithText("Background sync isn't allowed, so readings sync when you open the app.").assertExists()
        compose.onNodeWithText("Allow access").performScrollTo().assertIsEnabled()
        compose.capture("health-missing-access-light")
    }
    @Test fun failedContextStaysUnknownAndRetryFetchesWithoutWriting() {
        api.on(path, "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { VitalsScreen(vm, testSession(), {}, accessReader = { access }, now = now) }
        compose.awaitText("Recent readings couldn't be loaded.")
        compose.awaitText("Total readings encrypted and filed")
        compose.onNodeWithText("18772").assertExists()
        compose.onNodeWithText("Source history couldn't be loaded.").assertDoesNotExist()
        compose.onAllNodesWithText("No reading in past 7 days", substring = true).assertCountEquals(0)
        compose.capture("health-recent-context-error-light")
        val readsBeforeRetry = api.requests.count { it == "GET $path" }
        api.on(path, "[${row("retried")}]")
        compose.onNodeWithText("Retry recent readings").performScrollTo().performClick()
        compose.awaitText("Fitbit · 58 bpm")
        compose.onNodeWithText("Recent readings couldn't be loaded.").assertDoesNotExist()
        assertEquals(readsBeforeRetry + 1, api.requests.count { it == "GET $path" })
        assertFalse(api.requests.any { it.startsWith("POST ") })
    }
    @Test fun failedNightsReadIsSaidOnTheSleepTileAndRetried() {
        api.on(nightsPath, "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { VitalsScreen(vm, testSession(), {}, accessReader = { access }, now = now) }
        compose.awaitText("Recent readings couldn't be loaded.")
        compose.awaitText("Recent data unavailable")
        compose.awaitText("Fitbit · 58 bpm")
        api.on(nightsPath, "[${night("latest", "2026-09-09T06:30:00Z")}]")
        compose.onNodeWithText("Retry recent readings").performScrollTo().performClick()
        compose.awaitText("Fitbit · Recorded asleep 6h 48m")
        compose.onNodeWithText("Recent readings couldn't be loaded.").assertDoesNotExist()
    }
    @Test fun sleepSwitchedOffNeverReadsNights() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { VitalsScreen(vm, testSession().copy(featureFlags = TEST_FEATURE_FLAGS + ("sleep" to false)), {}, accessReader = { access }, now = now) }
        compose.awaitText("Fitbit · 58 bpm")
        compose.onNodeWithText("Sleep").assertDoesNotExist()
        assertFalse(api.requests.any { it == "GET $nightsPath" })
    }
    @Test fun paginationKeepsTheInitialZoneWhenPreferencesChangeBetweenPages() = runBlocking {
        val oldZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            val transport = api.service()
            val zones = mutableListOf<String>()
            val bounds = mutableListOf<Pair<String?, String?>>()
            val paged = object : com.dossiermd.data.ApiService by transport {
                override suspend fun measurements(familyId: String, memberId: String?, metricType: String?, start: String?, end: String?, limit: Int?, offset: Int?, maxPoints: Int?, customMetric: String?, tz: String): List<com.dossiermd.data.MeasurementOut> {
                    zones += tz
                    bounds += start to end
                    DateFormatPrefs.timeZone = "Pacific/Honolulu"
                    val count = if (offset == 0) 500 else 1
                    val rows = (0 until count).map { com.dossiermd.data.MeasurementOut("$offset-$it", "mem-1", "weight", "kg", "2026-09-09T08:00:00Z", 80.0) }
                    return if (offset == 0) rows else rows + rows.first().copy(id = "exclusive-end", measured_at = now.toString())
                }
            }
            assertEquals(501, readHealthContext(paged, FAMILY_ID, "mem-1", now).size)
            assertEquals(listOf("Asia/Kathmandu", "Asia/Kathmandu"), zones)
            assertEquals(listOf("2026-09-02T10:00:00Z" to "2026-09-09T10:00:00Z", "2026-09-02T10:00:00Z" to "2026-09-09T10:00:00Z"), bounds)
        } finally { DateFormatPrefs.timeZone = oldZone }
    }

    @Test fun pagingKeepsMatchingReadingBeyondFirstFiveHundredAndRespectsWindow() = runBlocking {
        api.onQuery(path, mapOf("offset" to "0"), (0 until 500).joinToString(prefix = "[", postfix = "]") { row("csv-$it", source = "csv") })
        api.onQuery(path, mapOf("offset" to "500"), "[${row("beyond-page")}]")
        val result = readHealthContext(api.repository().api, FAMILY_ID, "mem-1", now)
        assertEquals(501, result.size)
        assertEquals("beyond-page", latestHealthReading("Resting Heart Rate", result, "mem-1", "hc")?.id)
        assertNull(latestHealthReading("Resting Heart Rate", result, "mem-2", "hc"))
        assertNull(latestHealthReading("Resting Heart Rate", result, "mem-1", null))
        assertEquals(2, api.requests.count { it == "GET $path" })
        assertEquals("steps", healthContextMetric("Steps"))
    }
    @Test fun missingSelfAndDisabledMeasurementsNeverReadHealthValues() {
        val vm = testViewModel(api.repository())
        val session = mutableStateOf(testSession(selfMemberId = null))
        compose.renderScreen { VitalsScreen(vm, session.value, {}, accessReader = { access }, now = now) }
        compose.awaitText("Link your login")
        assertFalse(api.requests.any { it == "GET $path" })
        compose.runOnIdle { session.value = testSession().copy(featureFlags = mapOf("measurements" to false)) }
        compose.awaitText("Total readings encrypted and filed")
        compose.onNodeWithText("18772").assertExists()
        compose.onNodeWithText("Fitbit · 58 bpm").assertDoesNotExist()
        assertFalse(api.requests.any { it == "GET $path" })
    }
    // "Connected" alone said nothing about whether a sync is actually current — the grid
    // below states per-type 7-day staleness independently, and together they read as unrelated
    // (or contradictory) facts. The hero now ties them to one verdict from the same readings.
    @Test fun connectedHeadlineNamesTheMostRecentReadingFromTheSameDataTheGridUses() {
        val connected = access.copy(allPermissions = true)
        val vm = testViewModel(api.repository())
        compose.renderScreen { VitalsScreen(vm, testSession(), {}, accessReader = { connected }, now = now) }
        compose.awaitText("Fitbit · 58 bpm")
        // The freshest "hc"-sourced reading for mem-1 in the fixture is 08:00, two hours before
        // `now` (10:00) — never the "csv"/other-person/8-days-old rows the grid also excludes.
        compose.awaitText("CONNECTED · last new reading 2 h ago")
    }
    @Test fun connectedHeadlineCountsASyncedNight() {
        api.on(path, "[]")
        val connected = access.copy(allPermissions = true)
        val vm = testViewModel(api.repository())
        compose.renderScreen { VitalsScreen(vm, testSession(), {}, accessReader = { connected }, now = now) }
        compose.awaitText("Fitbit · Recorded asleep 6h 48m")
        compose.awaitText("CONNECTED · last new reading 3 h ago")
    }
    @Test fun connectedHeadlineNamesNothingFiledWhenTheWindowIsEmpty() {
        api.on(path, "[]")
        api.on(nightsPath, "[]")
        val connected = access.copy(allPermissions = true)
        val vm = testViewModel(api.repository())
        compose.renderScreen { VitalsScreen(vm, testSession(), {}, accessReader = { connected }, now = now) }
        compose.awaitText("No reading in past 7 days (7)")
        compose.awaitText("CONNECTED · nothing filed in 7 days")
    }
    @Test fun accountSwitchDropsOldContextAndFailedSourceCannotRevealIt() {
        val session = mutableStateOf(testSession())
        val vm = testViewModel(api.repository())
        compose.renderScreen { VitalsScreen(vm, session.value, {}, accessReader = { access }, now = now) }
        compose.awaitText("Fitbit · 58 bpm")
        api.on("families/$FAMILY_ID/health-sources", "{}", statusCode = 403)
        api.on(path, "{}", statusCode = 403)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-account")) }
        compose.awaitText("Source history couldn't be loaded.")
        compose.onNodeWithText("Fitbit · 58 bpm").assertDoesNotExist()
        compose.onNodeWithText("18772").assertDoesNotExist()
        compose.onNodeWithText("Total readings encrypted and filed").assertDoesNotExist()
        compose.onAllNodesWithText("No reading in past 7 days", substring = true).assertCountEquals(0)
    }
}
