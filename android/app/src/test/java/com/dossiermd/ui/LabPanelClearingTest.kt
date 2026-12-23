package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import com.google.gson.JsonParser
import okio.Buffer
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LabPanelClearingTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val panel = LabPanelOut("panel", "mem-1", panel_type = "other", panel_name = "Synthetic panel",
        collected_on = "2026-10-01", lab_name = "Synthetic lab", notes = "Synthetic notes",
        results = listOf(LabResultOut("result", "synthetic", value = 1.0)))

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robin"}]""")
            .on("families/$FAMILY_ID/lab-panels", Gson().toJson(listOf(panel)))
            .on("families/$FAMILY_ID/lab-catalog", Gson().toJson(LabCatalog()))
            .onMethod("families/$FAMILY_ID/lab-panels/panel", "PATCH", Gson().toJson(panel))
    }
    @After fun teardown() = api.stop()

    private fun edit(blank: String) {
        compose.renderScreen { LabsScreen(api.repository(), testSession()) }
        compose.awaitText("Synthetic panel")
        compose.onNodeWithText("Synthetic panel").performClick()
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Edit panel").performClick()
        // The editor waits for the separately loaded catalogue before it mounts.
        compose.awaitText("Lab / provider (optional)")
        compose.onNodeWithText("Lab / provider (optional)").performScrollTo().performTextReplacement(blank)
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextReplacement(blank)
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(10_000) { api.requestBodies.any { it.first == "PATCH" } }
        val body = JsonParser.parseString(api.requestBodies.first { it.first == "PATCH" }.third).asJsonObject
        assertTrue("An emptied lab name must reach PATCH as null", body.has("lab_name") && body["lab_name"].isJsonNull)
        assertTrue("Emptied notes must reach PATCH as null", body.has("notes") && body["notes"].isJsonNull)
        assertFalse("A field the editor does not touch stays omitted", body.has("document_id"))
    }

    @Test fun emptyTextClearsTheRecordedFieldsOnTheWire() = edit("")
    @Test fun whitespaceClearsTheRecordedFieldsOnTheWire() = edit("   ")

    @Test fun unchangedEditKeepsEveryRowIncludingSmallAndLargeDecimalValues() {
        val values = listOf(0.0001, 1e-7, 1.2345678901234568e20, 75.5, -0.5, 0.0, -0.0, Double.MIN_VALUE)
        val recorded = panel.copy(results = values.mapIndexed { i, value ->
            LabResultOut("result-$i", "synthetic_$i", value = value, ref_low = 1e-7, ref_high = 1.2345678901234568e20)
        })
        api.on("families/$FAMILY_ID/lab-panels", Gson().toJson(listOf(recorded)))
        compose.renderScreen { LabsScreen(api.repository(), testSession()) }
        compose.awaitText("Synthetic panel")
        compose.onNodeWithText("Synthetic panel").performClick()
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Edit panel").performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(10_000) { api.requestBodies.any { it.first == "PATCH" } }
        val body = JsonParser.parseString(api.requestBodies.single { it.first == "PATCH" }.third).asJsonObject
        val results = body["results"].asJsonArray
        assertEquals(values.size, results.size())
        values.forEachIndexed { i, value ->
            val result = results[i].asJsonObject
            assertEquals("synthetic_$i", result["analyte"].asString)
            assertEquals(value.toRawBits(), result["value"].asDouble.toRawBits())
            assertEquals(1e-7, result["ref_low"].asDouble, 0.0)
            assertEquals(1.2345678901234568e20, result["ref_high"].asDouble, 0.0)
        }
    }

    @Test fun nonFiniteEditValueKeepsTheDraftWithoutWritingOrCrashing() {
        compose.renderScreen { LabsScreen(api.repository(), testSession()) }
        compose.awaitText("Synthetic panel")
        compose.onNodeWithText("Synthetic panel").performClick()
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Edit panel").performClick()
        compose.awaitText("Edit test results")
        for (value in listOf("NaN", "Infinity", "1e999")) {
            compose.onNodeWithText("Value", substring = false).performScrollTo().performTextReplacement(value)
            compose.onNodeWithText("Save changes").tapEvenIfDisabled()
            compose.onNodeWithText("Edit test results").assertExists()
            compose.onNodeWithText(value, substring = false).assertExists()
            compose.onNodeWithText("Save changes").assertIsNotEnabled()
            assertTrue(api.requestBodies.none { it.first == "PATCH" })
        }
    }

    @Test fun nonFiniteReferencesBlockTheWholePanelUntilCorrected() {
        api.onMethod("families/$FAMILY_ID/lab-panels/panel", "PATCH", "{}", 503)
        compose.renderScreen { LabsScreen(api.repository(), testSession()) }
        compose.awaitText("Synthetic panel")
        compose.onNodeWithText("Synthetic panel").performClick()
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Edit panel").performClick()
        compose.awaitText("Edit test results")
        compose.onNodeWithText("Ref. low").performScrollTo().performTextReplacement("NaN")
        compose.onNodeWithText("Ref. high").performScrollTo().performTextReplacement("1e999")
        compose.onNodeWithText("Save changes").tapEvenIfDisabled()
        compose.onNodeWithText("NaN", substring = false).assertExists()
        compose.onNodeWithText("1e999", substring = false).assertExists()
        compose.onNodeWithText("Save changes").assertIsNotEnabled()
        assertTrue(api.requestBodies.none { it.first == "PATCH" })
        compose.onNodeWithText("Ref. low").performScrollTo().performTextReplacement("0,5")
        compose.onNodeWithText("Ref. high").performScrollTo().performTextReplacement("1,5")
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Could not save results. Try again.")
        val body = JsonParser.parseString(api.requestBodies.single { it.first == "PATCH" }.third).asJsonObject
        val result = body["results"].asJsonArray[0].asJsonObject
        assertEquals(1.0, result["value"].asDouble, 0.0)
        assertEquals(0.5, result["ref_low"].asDouble, 0.0)
        assertEquals(1.5, result["ref_high"].asDouble, 0.0)
    }

    @Test fun clearSetPreservesValuesAndOmitsUntouchedFields() {
        val buffer = Buffer()
        LabPanelUpdate(lab_name = "Synthetic lab", notes = "Synthetic notes")
            .toBody(clear = setOf("lab_name", "notes")).writeTo(buffer)
        val body = JsonParser.parseString(buffer.readUtf8()).asJsonObject
        assertEquals("Synthetic lab", body["lab_name"].asString)
        assertEquals("Synthetic notes", body["notes"].asString)
        assertFalse(body.has("document_id"))
        val unchanged = Buffer()
        LabPanelUpdate().toBody().writeTo(unchanged)
        assertEquals("{}", unchanged.readUtf8())
    }

    @Test fun createStillOmitsBlankOptionalFields() {
        val body = JsonParser.parseString(Gson().toJson(LabPanelCreate(
            member_id = "mem-1", panel_type = "other", panel_name = "Synthetic panel", collected_on = "2026-10-01",
        ))).asJsonObject
        assertFalse(body.has("lab_name"))
        assertFalse(body.has("notes"))
    }
}
