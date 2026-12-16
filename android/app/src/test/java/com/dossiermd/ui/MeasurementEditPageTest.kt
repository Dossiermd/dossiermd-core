package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementOut
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.time.LocalDate

/**
 * Correcting a reading uses the SAME page as logging one — including the taken date and time,
 * which a raw four-field dialog left unreachable, so the only way to fix a wrong timestamp was
 * to delete the row and type it again.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementEditPageTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val day = LocalDate.of(2026, 9, 8)
    private val now = Instant.parse("2026-09-08T12:00:00Z").toEpochMilli()
    private val reading = MeasurementOut("w-1", "mem-1", "weight", "kg", "2026-09-08T08:00:00Z", 82.0, source = "manual")

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]""")
            .on("$base/measurements", canonicalReadingsJson(gson.toJson(listOf(reading))))
            .on("$base/metric-ranges", "[]")
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
    }
    @After fun teardown() {
        api.stop(); ActivePerson.memberId = null; OfflineState.markOnline()
        androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
            .getSharedPreferences("mm_unit_prefs", android.content.Context.MODE_PRIVATE).edit().clear().commit()
    }

    private fun openEditor() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MeasurementsScreen(
                vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "weight", currentDay = day, currentTimeMillis = now,
                onLogReading = { _, _, _ -> }, readClock = { now },
            )
        }
        compose.awaitText("82 kg")
        compose.onNode(hasText("82 kg", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Edit reading")
    }

    @Test fun theEditorPrefillsTheStoredReadingAndItsSeriesIsFixed() {
        openEditor()
        compose.onNodeWithContentDescription("Weight value").assertTextContains("82")
        // The series is not a thing to change here: that would move the row to another chart.
        compose.onNodeWithText("More measurements", substring = true).assertDoesNotExist()
        compose.onNodeWithText("BP", substring = false).assertDoesNotExist()
        // Settle the reference read, or the golden flips between its loading line and the
        // settled card with no change to the screen.
        compose.waitUntil(20_000) { compose.countOf("Loading reference range") == 0 }
        compose.waitForIdle()
        compose.capture("measurement-edit-page")
        compose.shows("Edit reading")
    }

    @Test fun editingChangesTheTakenTimeAndTheValue() {
        api.onMethod("$base/measurements/w-1", "PATCH",
            gson.toJson(reading.copy(value = 81.5, measured_at = "2026-09-06T08:00:00Z")))
        openEditor()
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("81,5")
        compose.onNodeWithText("Taken", substring = false).performScrollTo().performClick()
        // Drive the real shared picker rather than a bare text field — the whole point of the fix is
        // that the stored timestamp is now reachable at all.
        compose.onNodeWithContentDescription("Taken date picker").performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasText("Date", substring = false)).performTextReplacement("09062026")
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "PATCH" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "PATCH" }.third).asJsonObject
        // A comma decimal is the same number, exactly as the add form reads it.
        Assert.assertEquals(81.5, body["value"].asDouble, 0.001)
        Assert.assertTrue(body["measured_at"].asString, body["measured_at"].asString.startsWith("2026-09-06"))
    }

    @Test fun aRefusedEditKeepsTheEditorOpenWithTheTypedValue() {
        api.onMethod("$base/measurements/w-1", "PATCH", "{}", 503)
        openEditor()
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("81.5")
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Couldn't save the change.")
        compose.onNodeWithContentDescription("Weight value").assertTextContains("81.5")
        compose.onNodeWithText("Edit reading").assertExists()
    }

    @Test fun aStoredNullUnitMeansCanonicalEvenWhenAnotherUnitWasRemembered() {
        val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
        rememberUnit(context, "weight", "lb")
        val repo = api.repository()
        compose.renderScreen { EditMeasurementPage(repo, FAMILY_ID, reading.copy(unit = null), onDone = {}) }
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().performClick()
        compose.onNode(hasText("kg", substring = false) and isSelectable()).assertIsSelected()
        compose.onNodeWithContentDescription("Weight value").assertTextContains("82")
    }

    @Test fun aTypedRefusedEditKeepsTheCommaDraftAndCorrectedRetrySaves() {
        api.onMethod("$base/measurements/w-1", "PATCH", """{"detail":{"code":"measurement_value_out_of_bounds","metric_type":"weight","field":"value","entered_unit":"kg","allowed_units":["kg","lb","st","g"],"min":0.2,"max":650}}""", 422)
        openEditor()
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("81,5")
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Enter Weight between 0.2 and 650 kg.")
        compose.onNodeWithContentDescription("Weight value").assertTextContains("81,5")
        compose.onNodeWithText("Edit reading").assertExists()
        api.onMethod("$base/measurements/w-1", "PATCH", gson.toJson(reading.copy(value = 81.6)), 200)
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("81,6")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(20_000) { api.requestBodies.count { it.first == "PATCH" } == 2 }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "PATCH" }.third).asJsonObject
        Assert.assertEquals(81.6, body["value"].asDouble, 0.0)
        Assert.assertEquals("2026-09-08T08:00:00Z", body["measured_at"].asString)
        compose.waitUntil(20_000) { compose.countOf("Edit reading") == 0 }
    }

    @Test fun aHardRefusalKeepsTheEditedDraftAndNeverPatches() {
        openEditor()
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("651")
        compose.onNodeWithText("Enter Weight between 0.2 and 650 kg.").assertExists()
        compose.onNodeWithContentDescription("Weight value").assertTextContains("651")
        compose.onNodeWithText("Save changes").assertIsNotEnabled()
        compose.onNodeWithText("Edit reading").assertExists()
        Assert.assertFalse(api.requestBodies.any { it.first == "PATCH" })
    }

    @Test fun clearingDiastolicSendsExplicitNullInThePatchBody() {
        val bp = reading.copy(metric_type = "blood_pressure", value = 120.0, value2 = 80.0, unit = "mmHg")
        api.onMethod("$base/measurements/w-1", "PATCH", gson.toJson(bp.copy(value2 = null)))
        val repo = api.repository()
        compose.renderScreen { EditMeasurementPage(repo, FAMILY_ID, bp, onDone = {}) }
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "PATCH" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "PATCH" }.third).asJsonObject
        Assert.assertTrue(body.has("value2"))
        Assert.assertTrue(body["value2"].isJsonNull)
        Assert.assertFalse(body.has("clearValue2"))
    }

    @Test fun anUntouchedDiastolicIsOmittedFromThePatchBody() {
        val bp = reading.copy(metric_type = "blood_pressure", value = 120.0, value2 = 80.0, unit = "mmHg")
        api.onMethod("$base/measurements/w-1", "PATCH", gson.toJson(bp.copy(value = 121.0)))
        val repo = api.repository()
        compose.renderScreen { EditMeasurementPage(repo, FAMILY_ID, bp, onDone = {}) }
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("121")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "PATCH" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "PATCH" }.third).asJsonObject
        Assert.assertFalse(body.has("value2"))
    }

    @Test fun thePatchEncoderOmitsUnsetFieldsAndKeepsChangedDiastolic() {
        val empty = JsonParser.parseString(gson.toJson(com.dossiermd.data.MeasurementUpdate())).asJsonObject
        Assert.assertEquals(0, empty.size())
        val changed = JsonParser.parseString(gson.toJson(com.dossiermd.data.MeasurementUpdate(value2 = 81.5))).asJsonObject
        Assert.assertEquals(81.5, changed["value2"].asDouble, 0.0)
        Assert.assertEquals(1, changed.size())
    }

    // Deleting a reading must be reachable from the edit page too, not only by
    // swiping the row in the list behind it.
    @Test fun theEditorOffersDeleteForAUserEnteredReadingAndRemovesIt() {
        api.onMethod("$base/measurements/w-1", "DELETE", "{}")
        openEditor()
        compose.onNodeWithText("Delete reading", substring = false).performClick()
        compose.shows("Delete reading?")
        compose.onNode(hasText("Delete", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "DELETE" } }
        compose.onNodeWithText("Edit reading").assertDoesNotExist()
    }

    @Test fun theEditorHidesDeleteForADeviceSourcedReading() {
        api.stop()
        val deviceReading = reading.copy(id = "w-2", source = "device")
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]""")
            .on("$base/measurements", canonicalReadingsJson(gson.toJson(listOf(deviceReading))))
            .on("$base/metric-ranges", "[]")
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
        openEditor()
        compose.onNodeWithText("Delete reading", substring = false).assertDoesNotExist()
    }
}
