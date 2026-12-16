package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.offline.OfflineVault
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import javax.crypto.spec.SecretKeySpec

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementUnitEntryTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val vault by lazy {
        OfflineVault(tmp.newFolder("measurement-entry")) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            .also { it.setActiveScope("user-1", FAMILY_ID) }
    }
    private val base = "families/$FAMILY_ID"
    private var completed by mutableIntStateOf(0)
    private val created = """{"id":"g1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","value":6.3,"source":"manual","measured_at":"2026-09-08T08:12:00Z"}"""
    private val stamp = Instant.parse("2026-09-08T08:12:00Z")
    @Before fun setup() {
        completed = 0
        ActivePerson.memberId = "mem-1"; OfflineState.markOnline()
        androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
            .getSharedPreferences("mm_unit_prefs", android.content.Context.MODE_PRIVATE).edit().clear().commit()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Alex","is_self":true,"user_id":"user-1"}]""").on("$base/measurements", "[]").on("$base/metric-ranges", "[]")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }
    private fun open(metric: String = "blood_glucose", showReceipt: Boolean = false) {
        repo = api.signedInRepository(vault)
        compose.renderScreen {
            if (completed == 0 || !showReceipt) {
                PersonReadingScreen(repo, testSession(), "mem-1", { completed += 1 }, stamp, initialMetric = metric)
            } else {
                rememberPendingCaptures(repo, FAMILY_ID, "user-1").writes.filter { it.failureStatus != null }.forEach {
                    RefusedCaptureReceipt(repo, it, "Needs review", "reading")
                }
            }
        }
        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Close").fetchSemanticsNodes().isNotEmpty() }
    }
    private fun captures() = runBlocking { repo.offlineQueue()!!.snapshot() }
    private fun assertNotCaptured() {
        Assert.assertTrue(captures().isEmpty())
        Assert.assertFalse(api.requestBodies.any { it.first == "POST" })
        compose.runOnIdle { Assert.assertEquals(0, completed) }
        compose.onNodeWithText("Save reading").assertExists()
    }
    @Test fun allKnownMetricsHaveOnlyRegistryChoicesAndCustomAloneAcceptsText() {
        var metric by mutableStateOf("weight")
        var unit by mutableStateOf("")
        compose.renderScreen { MeasurementUnitField(metric, unit, { unit = it }) }
        for ((key, descriptor) in MEASUREMENT_REGISTRY_V1) {
            compose.runOnIdle { metric = key; unit = "" }
            compose.onAllNodes(hasSetTextAction()).assertCountEquals(0)
            descriptor.allowed_units.forEach { allowed ->
                compose.onNodeWithText(allowed.ifEmpty { "No unit" }, substring = false).assertExists()
            }
        }
        compose.runOnIdle { metric = "other"; unit = "cups" }
        compose.onNode(hasSetTextAction()).performTextReplacement("scoops")
        compose.runOnIdle { Assert.assertEquals("scoops", unit) }
    }
    @Test fun commaDecimalIsSavedAndKnownUnitsHaveNoCustomField() {
        api.onMethod("$base/measurements", "POST", created, 200)
        open()
        compose.onNodeWithContentDescription("Blood glucose value").performScrollTo().performTextReplacement("6,2")
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("mg/dL", substring = false).assertExists()
        compose.onNodeWithText("Custom unit", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
        Assert.assertEquals(6.2, body["value"].asDouble, 0.0)
    }
    @Test fun mixedPunctuationKeepsTheTextAndExplainsTheRefusal() {
        open()
        compose.onNodeWithContentDescription("Blood glucose value").performScrollTo().performTextReplacement("1.234,5")
        compose.onNodeWithContentDescription("Blood glucose value").assertTextContains("1.234,5")
        compose.onAllNodesWithText(DECIMAL_HINT).assertCountEquals(1)
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        assertNotCaptured()
    }
    @Test fun pairedHeroShowsOneSharedParserErrorAndRecoversWithoutLosingEitherDraft() {
        open("blood_pressure")
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("120,5")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("80,2")
        compose.onNodeWithText(DECIMAL_HINT).assertDoesNotExist()
        compose.onNodeWithText("Save reading").assertIsEnabled()
        for ((field, valid) in listOf("Systolic" to "120,5", "Diastolic" to "80,2")) {
            compose.onNodeWithContentDescription("$field value").performTextReplacement("1e3")
            compose.onAllNodesWithText(DECIMAL_HINT).assertCountEquals(1)
            compose.onNodeWithContentDescription("$field value").assertTextContains("1e3")
            compose.onNodeWithText("Save reading").assertIsNotEnabled()
            assertNotCaptured()
            compose.onNodeWithContentDescription("$field value").performTextReplacement(valid)
            compose.onNodeWithText(DECIMAL_HINT).assertDoesNotExist()
            compose.onNodeWithText("Save reading").assertIsEnabled()
        }
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("120,5")
        compose.onNodeWithContentDescription("Diastolic value").assertTextContains("80,2")
    }
    @Test fun hardLimitIsInlineAndCannotWrite() {
        open()
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("mg/dL", substring = false).performClick()
        compose.onNodeWithContentDescription("Blood glucose value").performScrollTo().performTextReplacement("1081.0920001")
        compose.onNodeWithText("Enter Blood glucose between 5.40546 and 1081.092 mg/dL.").assertExists()
        compose.onNodeWithContentDescription("Blood glucose value").assertTextContains("1081.0920001")
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        assertNotCaptured()
    }
    @Test fun unsupportedStoredUnitRefusesTheSharedEditorAndCorrectionKeepsTheDraft() {
        val reading = MeasurementOut("g1", "mem-1", "blood_glucose", "oz", stamp.toString(), 6.2)
        api.onMethod("$base/measurements/g1", "PATCH", created, 200)
        repo = api.signedInRepository(vault)
        compose.renderScreen { EditMeasurementPage(repo, FAMILY_ID, reading, onDone = { completed += 1 }) }
        compose.awaitText("Edit reading")
        compose.onNodeWithContentDescription("Blood glucose value").performScrollTo().performTextReplacement("6,2")
        compose.onNodeWithText("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.").assertExists()
        compose.onNodeWithContentDescription("Blood glucose value").assertTextContains("6,2")
        compose.onNodeWithText("Save changes").assertIsNotEnabled()
        Assert.assertTrue(captures().isEmpty())
        Assert.assertFalse(api.requestBodies.any { it.first == "PATCH" || it.first == "POST" })
        compose.runOnIdle { Assert.assertEquals(0, completed) }
        compose.onNodeWithText("Unit options", substring = true).performScrollTo().performClick()
        compose.onNode(hasText("mmol/L", substring = false) and isSelectable()).performClick()
        compose.onNodeWithContentDescription("Blood glucose value").assertTextContains("6,2")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(20_000) { completed == 1 && api.requestBodies.any { it.first == "PATCH" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "PATCH" }.third).asJsonObject
        Assert.assertEquals(6.2, body["value"].asDouble, 0.0)
        Assert.assertEquals("mmol/L", body["unit"].asString)
        Assert.assertEquals(stamp.toString(), body["measured_at"].asString)
        Assert.assertTrue(captures().isEmpty())
    }
    @Test fun pairedHardRefusalKeepsBothValuesNotesAndCaptureTimeBeforeRetry() {
        api.onMethod("$base/measurements", "POST", created, 200)
        open("blood_pressure")
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("120,5")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("221")
        compose.onNodeWithText("Note", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Optional note").performTextReplacement("resting")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText("Enter Blood pressure between 10 and 220 mmHg.").assertExists()
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("120,5")
        compose.onNodeWithContentDescription("Diastolic value").assertTextContains("221")
        compose.onNodeWithText("resting", substring = false).assertExists()
        assertNotCaptured()
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextReplacement("80,2")
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
        Assert.assertEquals(120.5, body["value"].asDouble, 0.0)
        Assert.assertEquals(80.2, body["value2"].asDouble, 0.0)
        Assert.assertEquals("resting", body["notes"].asString)
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals(stamp.toEpochMilli(), measuredMillis(body["measured_at"].asString))
    }
    @Test fun registryDriftAfterCaptureClosesTheFormAndShowsTheServerCopyInTheReceipt() {
        val refusal = "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here."
        api.onMethod("$base/measurements", "POST", """{"detail":{"code":"measurement_unit_unsupported","metric_type":"blood_glucose","field":"unit","entered_unit":"mmol/L","allowed_units":["mmol/L","mg/dL"]}}""", 422)
        open(showReceipt = true)
        compose.onNodeWithContentDescription("Blood glucose value").performScrollTo().performTextReplacement("6,2")
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(20_000) { completed == 1 && captures().firstOrNull()?.failureStatus == 422 }
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        compose.onNodeWithText("Needs review").assertExists()
        compose.awaitText(refusal)
        val captured = captures().single()
        Assert.assertFalse(captured.willReplay)
        Assert.assertEquals(6.2, JsonParser.parseString(captured.bodyJson).asJsonObject["value"].asDouble, 0.0)
        Assert.assertEquals(captured.idempotencyKey, api.requestIdempotencyKeys.single { it.first == "$base/measurements" }.second)
    }
    @Test fun unusualWinsOverSwapAndGoBackDoesNotWrite() {
        open("blood_pressure")
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("220")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("220")
        compose.onNodeWithText("220 mmHg is outside the usual entry range of 80–200 mmHg. Check the value and unit before saving.").assertExists()
        compose.onNodeWithText(SWAP_PROMPT).assertDoesNotExist()
        compose.onNodeWithText("Save reading").performClick()
        compose.onNodeWithText("Go back").performClick()
        compose.onNodeWithText("Save reading").assertExists()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("220")
        assertNotCaptured()
    }
    @Test fun measurementRefusalsAreReadableThroughTheReceiptMapper() {
        val unsupported = """{"detail":{"code":"measurement_unit_unsupported","metric_type":"blood_glucose","field":"unit","entered_unit":"mmol/L","allowed_units":["mmol/L","mg/dL"]}}"""
        Assert.assertEquals("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.", serverDetail(unsupported))
        val hard = """{"detail":{"code":"measurement_value_out_of_bounds","metric_type":"blood_glucose","field":"value","entered_unit":"mg/dL","allowed_units":["mmol/L","mg/dL"],"min":5.40546,"max":1081.092}}"""
        Assert.assertEquals("Enter Blood glucose between 5.40546 and 1081.092 mg/dL.", serverDetail(hard))
    }
    @Test fun theUnusualPromptKeepsTheTypedCommaDecimal() {
        open("temperature")
        compose.onNodeWithContentDescription("Temperature value").performScrollTo().performTextReplacement("41,5")
        compose.onNodeWithText("41,5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.").assertExists()
        assertNotCaptured()
    }
    @Test fun pureEntryDecisionsUseTheParserRegistryAndPromptOrder() {
        Assert.assertEquals("mmol/L", normaliseMeasurementUnit("blood_glucose", "  "))
        Assert.assertNull(measurementDraftError("blood_glucose", "6,2", null, "  "))
        Assert.assertEquals(DECIMAL_HINT, measurementDraftError("blood_glucose", "1.234,5", null, "mmol/L")?.message)
        listOf("Kilogrammes", "lbs").forEach { Assert.assertNull(measurementDraftError("weight", "82", null, it)) }
        Assert.assertNull(measurementDraftError("temperature", "98,6", null, "deg F"))
        Assert.assertNull(measurementDraftError("blood_glucose", "90,091", null, "MG/DL"))
        Assert.assertNull(measurementDraftError("inr", "1,2", null, ""))
        Assert.assertEquals("unit", measurementDraftError("heart_rate", "60", null, "/min")?.field)
        Assert.assertTrue(measurementSoftPrompt("blood_pressure", 220.0, 220.0, "mmHg", null, 0)!!.startsWith("220 mmHg is outside"))
        Assert.assertEquals(SWAP_PROMPT, measurementSoftPrompt("blood_pressure", 120.0, 130.0, "mmHg", null, 0))
        val prev = canonicalReadingFixture(MeasurementOut("p", "m", "weight", "kg", stamp.toString(), 82.5))
        Assert.assertTrue(measurementSoftPrompt("weight", 181.0, null, "kg", prev, stamp.toEpochMilli())!!.contains("Did you mean 181 lb?"))
    }
}
