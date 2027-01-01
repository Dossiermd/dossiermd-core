package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant

/**
 * The route-hosted reading page must be able to log EVERY metric, not the three on its tiles: the
 * rest of `METRIC_OPTIONS`, a series of the person's own, and the unit the reading was taken in.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ManualReadingAllMetricsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val stamp = Instant.parse("2026-09-08T08:12:00Z")
    private val people = """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Maya Ellison"}]"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", people)
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}""")
            .on("$base/measurements", "[]")
            .on("$base/metric-ranges", "[]")
            // The band under a typed pair is the summary's delivered policy for the person.
            .onSummaryPolicies(FAMILY_ID) { m, metric ->
                if (m == "mem-1" && metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, 70.0, 85.0, label = "Personal target") else null
            }
    }
    @After fun teardown() {
        api.stop(); ActivePerson.memberId = null; PendingAdd.target = null; OfflineState.markOnline()
    }

    private fun render(metric: String = "blood_pressure", theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = scale) {
            PersonReadingScreen(repo, testSession(), "mem-1", {}, stamp, initialMetric = metric)
        }
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty()
        }
    }
    /** The band row is the draft's own comparison, so it exists only once a pair is typed;
     *  settle it before scrolling, because it changes the page's height. */
    private fun typePairAndSettleBand() {
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("138")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextInput("86")
        compose.awaitText("Personal target · 110–135 / 70–85")
        compose.waitForIdle()
    }
    private fun savedBody() = JsonParser.parseString(
        api.requestBodies.last { it.first == "POST" }.third,
    ).asJsonObject

    @Test fun thePageOffersEveryMetricAndTheCustomSeriesWhileBloodPressureIsSelected() {
        render()
        compose.onNode(hasText("Blood pressure") and isSelected()).assertIsDisplayed()
        listOf("Temperature", "Oxygen saturation", "Peak flow", "Steps").forEach { name ->
            compose.pickMeasurement(name)
            compose.onNode(hasText(name) and isSelected()).assertExists()
        }
        compose.pickMeasurement("Blood pressure")
        // Settle the band read BEFORE scrolling: it changes the page's height, so scrolling first
        // leaves the capture a few pixels off and the golden flips with no change to the screen.
        typePairAndSettleBand()
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().assertIsDisplayed()
        compose.waitForIdle()
        compose.capture("person-manual-reading-all-metrics")
    }

    @Test fun theCatalogueAndUnitOptionsStayReachableAtDoubleTextInTheDark() {
        render(theme = ThemeMode.DARK, scale = 2f)
        typePairAndSettleBand()
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("All measurements").performScrollTo().assertIsDisplayed()
        compose.waitForIdle()
        compose.capture("person-manual-reading-all-metrics-large-dark")
    }

    @Test fun savingTemperatureCarriesItsMetricAndTheUnitChosenOnThePage() {
        api.onMethod("$base/measurements", "POST", """{"id":"t1","member_id":"mem-1","metric_type":"temperature","unit":"°F","value":99.1,"source":"manual","measured_at":"${stamp}"}""")
        render()
        compose.pickMeasurement("Temperature")
        compose.onNodeWithContentDescription("Temperature value").performScrollTo().performTextInput("99.1")
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().performClick()
        // Both supported choices are offered; a reading in °F is not forced into °C.
        compose.onNode(hasText("°C", substring = false) and isSelectable()).performScrollTo().assertExists()
        compose.onNode(hasText("°F", substring = false) and isSelectable()).performScrollTo().assertExists()
        compose.onNode(hasText("°F", substring = false) and isSelectable()).performScrollTo().performClick()
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" } }
        val body = savedBody()
        Assert.assertEquals("temperature", body["metric_type"].asString)
        Assert.assertEquals("°F", body["unit"].asString)
        Assert.assertEquals(99.1, body["value"].asDouble, 0.001)
    }

    @Test fun savingACustomSeriesNamesIt() {
        api.onMethod("$base/measurements", "POST", """{"id":"k1","member_id":"mem-1","metric_type":"other","custom_metric":"Ketones","unit":"mmol/L","value":1.4,"source":"manual","measured_at":"${stamp}"}""")
        render()
        compose.pickMeasurement(NEW_OWN_MEASUREMENT, search = "other")
        // Save cannot enable until the series has a name — and the field to give it one exists.
        compose.onNodeWithContentDescription("Other value").performScrollTo().performTextInput("1.4")
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        compose.onNodeWithText("Measurement name").performScrollTo().performTextInput("Ketones")
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" } }
        val body = savedBody()
        Assert.assertEquals("other", body["metric_type"].asString)
        Assert.assertEquals("Ketones", body["custom_metric"].asString)
    }

    @Test fun anOwnSeriesLastLoggedLongAgoIsInTheListWithItsUnit() {
        api.on("$base/measurements/index", """{"complete":true,"readings":[]}""")
        api.on("$base/measurements/latest", """[{"id":"k0","member_id":"mem-1","metric_type":"other","custom_metric":"Ketones","unit":"mmol/L","value":1.4,"source":"manual","measured_at":"2026-01-08T08:12:00Z"}]""")
        render()
        compose.awaitText("Ketones")
        compose.pickMeasurement("Ketones")
        compose.onNodeWithContentDescription("Ketones value").assertExists()
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().performClick()
        compose.onNode(hasSetTextAction() and hasText("mmol/L")).assertExists()
    }

    @Test fun aRefusedIndexStillListsThePersonsOwnSeries() {
        api.on("$base/measurements/index", """{"detail":"busy"}""", 429)
        api.on("$base/measurements/latest", """[{"id":"k0","member_id":"mem-1","metric_type":"other","custom_metric":"Ketones","unit":"mmol/L","value":1.4,"source":"manual","measured_at":"2026-01-08T08:12:00Z"}]""")
        render()
        compose.awaitText("Ketones")
    }

    @Test fun switchingThePersonNeverShowsTheLastPersonsReadings() {
        val row = """[{"id":"k0","member_id":"mem-1","metric_type":"other","custom_metric":"Ketones","unit":"mmol/L","value":1.4,"source":"manual","measured_at":"2026-01-08T08:12:00Z"}]"""
        api.on("$base/measurements/latest", row)
        render()
        compose.awaitText("Ketones")
        api.onMethod("$base/measurements/latest", "GET", "[]", bodyDelayMs = 4_000)
        compose.onNodeWithText("Robert ▾", substring = false).performClick()
        compose.onNodeWithText("Maya Ellison", substring = false).performClick()
        compose.awaitText("Maya ▾")
        compose.onNodeWithText("Ketones").assertDoesNotExist()
        compose.onNodeWithContentDescription("All measurements").performClick()
        compose.onNodeWithText("Ketones", substring = true).assertDoesNotExist()
    }

    @Test fun tappingTheTileOfANewSeriesAgainKeepsWhatWasTyped() {
        render()
        compose.onNodeWithContentDescription("All measurements").performClick()
        compose.onNodeWithText("Search measurements").performTextInput("Mood")
        compose.onNodeWithText("Add “Mood” as your own measurement").performClick()
        compose.onNodeWithContentDescription("Mood value").performTextInput("7")
        compose.onNode(hasText("Other") and isSelected()).performClick()
        compose.onNodeWithContentDescription("Mood value").assertTextContains("7")
    }

    @Test fun aCustomSeriesRouteArrivesPreNamedSoSaveCanEnable() {
        api.onMethod("$base/measurements", "POST", """{"id":"k1","member_id":"mem-1","metric_type":"other","custom_metric":"Ketones","value":1.4,"source":"manual","measured_at":"${stamp}"}""")
        // `?metric=other:Ketones` — the FULL series key, as the chart hands it over.
        render(metric = "other:Ketones")
        compose.onNodeWithContentDescription("Ketones value").performScrollTo().performTextInput("1.4")
        compose.onNodeWithText("Save reading").assertIsEnabled().performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" } }
        val body = savedBody()
        Assert.assertEquals("other", body["metric_type"].asString)
        Assert.assertEquals("Ketones", body["custom_metric"].asString)
        Assert.assertEquals(1.4, body["value"].asDouble, 0.001)
    }

    @Test fun aLockedCustomReminderNamesTheSeriesInsteadOfSayingOther() {
        val repo = api.repository()
        compose.renderScreen {
            AddMeasurementDialog(
                "mem-1", {}, {}, lockedMetric = "other", defaultCustom = "Ketones",
                repo = repo, familyId = FAMILY_ID, initialCapturedAt = stamp,
            )
        }
        compose.awaitText("Log Ketones")
        compose.onNodeWithText("Other", substring = false).assertDoesNotExist()
    }

    @Test fun switchingThePersonKeepsTheTypedReading() {
        render()
        compose.onNodeWithContentDescription("Systolic value").performTextInput("99")
        compose.onNodeWithContentDescription("Diastolic value").performTextInput("66")
        compose.onNodeWithText("Robert ▾", substring = false).performClick()
        compose.onNodeWithText("Maya Ellison", substring = false).performClick()
        compose.awaitText("Maya ▾")
        // The header chip re-targets the reading; it does not throw it away.
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("99")
        compose.onNodeWithContentDescription("Diastolic value").assertTextContains("66")
    }

    @Test fun savingMarksTheGettingStartedStepDone() {
        api.onMethod("$base/measurements", "POST", gson.toJson(
            com.dossiermd.data.MeasurementOut("w1", "mem-1", "weight", "kg", stamp.toString(), 82.0),
        ))
        var saved = 0
        val repo = api.repository()
        compose.renderScreen {
            PersonReadingScreen(repo, testSession(onboarding = emptyMap()), "mem-1", {}, stamp,
                initialMetric = "weight", onSaved = { saved++ })
        }
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Weight value").performScrollTo().performTextInput("82")
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(20_000) { saved == 1 }
        Assert.assertEquals(
            "weight",
            gson.fromJson(api.requestBodies.last { it.first == "POST" }.third, MeasurementCreate::class.java).metric_type,
        )
    }
}
