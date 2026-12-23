package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.JsonParser
import org.junit.*
import org.robolectric.RobolectricTestRunner
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Real forms and captured Retrofit JSON, not parser-only coverage. Swift twin: DecimalMeasurementFormsTests. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DecimalMeasurementFormsTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    private val models = androidx.lifecycle.ViewModelStore()
    private var ownedTokens: TokenStore? = null
    private lateinit var previousPreferences: AccountFormatPreferences
    private lateinit var previousRuntime: DisplayRuntime
    private lateinit var previousTemperatureUnit: String
    private lateinit var previousUnitSystem: String
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val invalid = listOf("1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234",
        "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２")
    @Before fun setup() {
        val format = DateFormatPrefs.context
        previousPreferences = AccountFormatPreferences(format.country, format.dateStyle, format.timeStyle, DateFormatPrefs.timeZone)
        previousRuntime = deviceDisplayRuntime(); previousTemperatureUnit = TempUnitPrefs.unit; previousUnitSystem = UnitSystemPrefs.system
        api = FakeApi(); ActivePerson.memberId = "mem-1"; OfflineState.markOnline() }
    @After fun close() {
        try {
            models.clear(); ownedTokens?.let { compose.clearSessionStore(it) }
        } finally {
            DateFormatPrefs.apply(previousPreferences, previousRuntime); TempUnitPrefs.set(previousTemperatureUnit); UnitSystemPrefs.set(previousUnitSystem)
            ActivePerson.memberId = null; OfflineState.markOnline(); api.stop()
        }
    }
    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = true))
    private fun writes() = api.requestBodies.filter { it.first == "POST" && it.second == "$base/measurements" }
    private fun lastBody() = JsonParser.parseString(writes().last().third).asJsonObject
    private fun setupForm() {
        api.onMethod("$base/measurements", "POST", """{"id":"reading","member_id":"mem-1","metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","measured_at":"2026-10-19T08:05:00Z"}""", 200)
        val vm = testViewModel(api.repository()).also { models.put("setup", it); ownedTokens = it.repo.tokens }
        val session = testSession(onboarding = emptyMap()).let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-10-19T08:05:00Z")) }
        compose.renderScreen { GettingStartedCard(vm, session, true, listOf(MemberDto("mem-1", "Alex", is_self = true)), emptyList(), emptyList(), emptyList()) }
        repeat(3) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("Log a measurement")
    }

    // DECIMAL_FORM_CASE D03.value
    // DECIMAL_FORM_CASE D03.value2
    // Setup has no numeric prefill; the fresh form is blank.
    @Test fun commaAndDotReachTheRealSave() {
        setupForm()
        compose.onNodeWithText("Blood glucose", substring = false).performScrollTo().performClick()
        field("Value").performTextReplacement("6,2")
        compose.onNodeWithText("Save", substring = false).performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { writes().isNotEmpty() }
        Assert.assertEquals(6.2, lastBody()["value"].asDouble, 0.0)
        Assert.assertEquals("mmol/L", lastBody()["unit"].asString)
        Assert.assertEquals("mem-1", lastBody()["member_id"].asString)
        Assert.assertEquals(1, writes().size)
    }
    @Test fun malformedNonblankBlocksTheRealSave() {
        setupForm()
        compose.onNodeWithText("Blood pressure", substring = false).performScrollTo().performClick()
        field("Systolic").performTextReplacement("120,5")
        for (raw in invalid) {
            field("Diastolic").performTextReplacement(raw)
            compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
            field("Diastolic").assertTextContains(raw)
            Assert.assertTrue(writes().isEmpty())
        }
        field("Diastolic").performTextReplacement("80,5")
        compose.onNodeWithText("Save", substring = false).performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { writes().size == 1 }
        Assert.assertEquals(120.5, lastBody()["value"].asDouble, 0.0)
        Assert.assertEquals(80.5, lastBody()["value2"].asDouble, 0.0)
    }
    @Test fun blankKeepsExistingMeaning() {
        setupForm(); field("Value").assertTextContains("")
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        Assert.assertTrue(writes().isEmpty())
    }

    @Test fun failedSetupSaveRetainsTheCommaDraftForRetry() {
        setupForm()
        api.onMethod("$base/measurements", "POST", "{}", 503)
        compose.onNodeWithText("Blood glucose", substring = false).performScrollTo().performClick()
        field("Value").performTextReplacement("6,2")
        compose.onNodeWithText("Save", substring = false).performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { writes().size == 1 }
        compose.onNodeWithText("Log a measurement").assertExists()
        // The unconfirmed attempt freezes the form: a locked field no longer offers SetText, so it is
        // found by its label and the comma draft it still shows.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(hasText("Value", substring = true) and hasText("6,2")).assertExists()
        api.onMethod("$base/measurements", "POST", """{"id":"r","member_id":"mem-1","metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","measured_at":"2026-10-19T08:05:00Z"}""", 200)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(10_000) { writes().size == 2 }
        Assert.assertEquals(6.2, lastBody()["value"].asDouble, 0.0)
    }

    // DECIMAL_FORM_CASE D02.low
    // DECIMAL_FORM_CASE D02.high
    // DECIMAL_FORM_CASE D02.target
    // DECIMAL_FORM_CASE D02.v2Low
    // DECIMAL_FORM_CASE D02.v2High
    @Test fun rangeCommaAndDotReachTheRealSave() {
        val repo = api.repository()
        api.onMethod("$base/metric-ranges", "PUT", """{"id":"r","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg"}""", 200)
        compose.renderScreen { EditRangeDialog(repo, FAMILY_ID, "mem-1", "Alex", "blood_pressure", null, "mmHg", null, {}, {}) }
        val fields = listOf("Systolic low" to "104,2", "Systolic high" to "126,2", "Target" to "115,2", "Diastolic low" to "64,2", "Diastolic high" to "86,2")
        for ((label, value) in fields) field(label).performScrollTo().performTextReplacement(value)
        for ((label, value) in fields) {
            field(label).performScrollTo().performTextReplacement("1e3")
            compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
            field(label).performTextReplacement(value)
        }
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "PUT" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "PUT" }.third).asJsonObject
        for ((key, expected) in listOf("low" to 104.2, "high" to 126.2, "target" to 115.2, "value2_low" to 64.2, "value2_high" to 86.2))
            Assert.assertEquals(expected, body[key].asDouble, 0.0)
    }

    // DECIMAL_FORM_CASE D04.value
    // DECIMAL_FORM_CASE D04.value2
    @Test fun ocrMalformedNonblankBlocksTheWholeApproval() {
        val path = "$base/documents/decimal"
        val doc = """{"id":"decimal","member_id":"mem-1","filename":"Synthetic.txt","document_type":"lab","content_type":"text/plain","scan_status":"clean","size_bytes":10}"""
        api.on(path, doc).on("$base/documents", "[$doc]")
            .on("$path/extract", """{"member_id":"mem-1","text_preview":"","candidates":[{"metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","label":"Glucose","context":"Glucose","source":"regex"},{"metric_type":"blood_pressure","value":120.5,"value2":80.5,"unit":"mmHg","label":"BP","context":"BP","source":"regex"}]}""")
            .on("$path/lab-extract", """{"member_id":"mem-1","candidates":[]}""", bodyDelayMs = 500)
            .on("$base/lab-panels", "[]").on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            // Each import write is a keyed create: its answer must be a full receipt with an id.
            .onMethod("$base/measurements", "POST", """{"id":"reading","member_id":"mem-1","metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","measured_at":"2026-10-19T08:05:00Z"}""", 200)
        val repo = api.repository()
        compose.renderScreen { ParseDocumentScreen(repo, testSession(), initialDocumentId = "decimal") }
        compose.awaitText("Import 2 readings")
        // The footer count arrives before lab extraction finishes; wait for the editable
        // candidate itself, not the footer while the body still shows its loader.
        compose.waitUntilShowing(10_000) {
            compose.onAllNodes(hasSetTextAction() and hasText("Value", substring = true)).fetchSemanticsNodes().size == 1
        }
        val value = field("Value")
        for (raw in invalid) {
            value.performScrollTo().performTextReplacement(raw)
            compose.onNodeWithText("Import 2 readings").assertIsNotEnabled()
            Assert.assertTrue(writes().isEmpty())
        }
        value.performTextReplacement("6,2")
        val second = field("Diastolic")
        for (raw in invalid) {
            second.performScrollTo().performTextReplacement(raw)
            compose.onNodeWithText("Import 2 readings").assertIsNotEnabled()
            Assert.assertTrue(writes().isEmpty())
        }
        second.performTextReplacement("80,5")
        compose.onNodeWithText("Import 2 readings").performClick()
        compose.waitUntilShowing(10_000) { writes().size == 2 }
        Assert.assertEquals(6.2, JsonParser.parseString(writes()[0].third).asJsonObject["value"].asDouble, 0.0)
        Assert.assertEquals(80.5, JsonParser.parseString(writes()[1].third).asJsonObject["value2"].asDouble, 0.0)
    }
    // DECIMAL_FORM_CASE D05.value
    // DECIMAL_FORM_CASE D05.value2
    // DECIMAL_FORM_CASE D05.water
    // DECIMAL_FORM_CASE D05.doseAmount
    // DECIMAL_FORM_CASE D05.quantity
    // DECIMAL_FORM_CASE D05.kcal
    // DECIMAL_FORM_CASE D05.distance
    // DECIMAL_FORM_CASE D26.voiceHours
    // DECIMAL_FORM_CASE D26.voiceMinutes
    @Test fun voiceMalformedNonblankBlocksTheRealSave() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Alex","is_self":true}]""")
        api.onMethod("$base/voice-intent/apply-batch", "POST", """{"results":[{"kind":"food","summary":"Saved","resource":"nutrition","created_id":"food","created_ids":["food"]}]}""")
        val repo = api.repository()
        val scenario = androidx.compose.runtime.mutableStateOf(0)
        compose.renderScreen { androidx.compose.runtime.key(scenario.value) { VoiceAssistant(repo, testSession(), {}, initialMemberId = "mem-1") } }
        val forms = listOf(
            "measurement" to listOf("Systolic" to "120,5", "Diastolic" to "80,5"),
            "sleep" to listOf("Hours" to "6,2", "Minutes" to "6,2"),
            "water" to listOf("Amount (ml)" to "6,2"), "dose" to listOf("Amount" to "6,2"),
            "food" to listOf("Qty" to "6,2", "kcal" to "6,2"), "exercise" to listOf("Distance (km)" to "6,2"))
        val variants = listOf("6,2" to 6.2, "6.2" to 6.2, " 6,2 " to 6.2, ",5" to 0.5,
            ".5" to 0.5, "6," to 6.0, "6." to 6.0, "1,234" to 1.234)
        val cases = forms.flatMap { (kind, fields) ->
            (if (kind == "measurement") variants.take(2) else variants).map { Triple(kind, fields, it) }
        }
        for ((index, form) in cases.withIndex()) {
            val (kind, fields, variant) = form
            val action = """{"kind":"$kind","confidence":0.9,"transcript":"Synthetic entry","summary":"Synthetic entry","member_id":"mem-1","member_name":"Alex","metric_type":"blood_pressure","value":120.5,"value2":80.5,"unit":"mmHg","dose_name":"Synthetic dose","duration_min":30,"activity_type":"walking","candidates":[],"journal_tags":[],"food_items":[{"name":"Synthetic food","quantity":1,"serving_unit":"serving","nutrients":{"calories":100}}]}"""
            api.onMethod("$base/voice-intent", "POST", action)
            if (index > 0) compose.runOnIdle { scenario.value = index }
            compose.awaitText("Type instead")
            compose.onNodeWithText("Type instead").performClick()
            field("Type what to log").performScrollTo().performTextReplacement("Synthetic entry")
            compose.onNodeWithText("Parse", substring = false).performClick()
            compose.awaitText("90% sure")
            val before = api.requestBodies.count { it.second.endsWith("/apply-batch") }
            for ((label, comma) in fields) {
                val valid = if (kind == "measurement") { if (variant.first == "6,2") comma else comma.replace(',', '.') } else variant.first
                for (raw in if (variant.first == "6,2") invalid else emptyList()) {
                    field(label).performScrollTo().performTextReplacement(raw)
                    compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
                    Assert.assertEquals(before, api.requestBodies.count { it.second.endsWith("/apply-batch") })
                }
                field(label).performTextReplacement(valid)
            }
            compose.onNodeWithTag("voice-confirm-save").performClick()
            compose.waitUntilShowing(10_000) { api.requestBodies.count { it.second.endsWith("/apply-batch") } == before + 1 }
            val body = JsonParser.parseString(api.requestBodies.last { it.second.endsWith("/apply-batch") }.third).asJsonObject
            val saved = body["actions"].asJsonArray[0].asJsonObject
            when (kind) {
                "measurement" -> { Assert.assertEquals(120.5, saved["value"].asDouble, 0.0); Assert.assertEquals(80.5, saved["value2"].asDouble, 0.0) }
                "sleep" -> Assert.assertEquals(Math.round(variant.second * 61).toInt(), saved["duration_min"].asInt)
                "water" -> Assert.assertEquals(variant.second, saved["value"].asDouble, 0.0)
                "dose" -> Assert.assertEquals(variant.second, saved["dose_amount"].asDouble, 0.0)
                "exercise" -> Assert.assertEquals(variant.second * 1000, saved["distance_m"].asDouble, 0.0)
                "food" -> { val food = saved["food_items"].asJsonArray[0].asJsonObject
                    Assert.assertEquals(variant.second, food["quantity"].asDouble, 0.0)
                    Assert.assertEquals(variant.second, food["nutrients"].asJsonObject["calories"].asDouble, 0.0) }
            }
        }
    }

    /** Quantity alone must scale nutrients; editing kcal here would mask a stale basis. Swift/web twins cover the same save. */
    @Test fun voiceQuantityOnlyCorrectionScalesNutrientsInTheRealSave() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Alex","is_self":true}]""")
        api.onMethod("$base/voice-intent", "POST", """{"kind":"food","confidence":0.9,"transcript":"Synthetic entry","summary":"Synthetic entry","member_id":"mem-1","member_name":"Alex","candidates":[],"journal_tags":[],"food_items":[{"name":"Synthetic food","quantity":1,"serving_unit":"serving","nutrients":{"calories":100,"protein_g":10}}]}""")
        api.onMethod("$base/voice-intent/apply-batch", "POST", """{"results":[{"kind":"food","summary":"Saved","resource":"nutrition","created_id":"food","created_ids":["food"]}]}""")
        val repo = api.repository()
        compose.renderScreen { VoiceAssistant(repo, testSession(), {}, initialMemberId = "mem-1") }
        compose.awaitText("Type instead")
        compose.onNodeWithText("Type instead").performClick()
        field("Type what to log").performScrollTo().performTextReplacement("Synthetic entry")
        compose.onNodeWithText("Parse", substring = false).performClick()
        compose.awaitText("90% sure")
        field("Qty").performScrollTo().performTextReplacement("1e3")
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
        Assert.assertTrue(api.requestBodies.none { it.second.endsWith("/apply-batch") })
        field("Qty").assertTextContains("1e3")
        field("Qty").performTextReplacement("2,5")
        field("kcal").assertTextContains("250")
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.second.endsWith("/apply-batch") } }
        val body = JsonParser.parseString(api.requestBodies.single { it.second.endsWith("/apply-batch") }.third).asJsonObject
        val item = body["actions"].asJsonArray[0].asJsonObject["food_items"].asJsonArray[0].asJsonObject
        Assert.assertEquals(2.5, item["quantity"].asDouble, 0.0)
        Assert.assertEquals(250.0, item["nutrients"].asJsonObject["calories"].asDouble, 0.0)
        Assert.assertEquals(25.0, item["nutrients"].asJsonObject["protein_g"].asDouble, 0.0)
    }

    // DECIMAL_FORM_CASE D01.value
    // DECIMAL_FORM_CASE D01.value2
    @Test fun prefillRoundTripsWithoutExponent() {
        var saved: MeasurementCreate? = null
        val reading = MeasurementOut("r", "mem-1", "other", "trace", "2026-10-19T08:05:00Z", 1e-7, custom_metric = "Synthetic")
        compose.renderScreen { AddMeasurementDialog("mem-1", {}, { saved = it }, editing = reading) }
        compose.onNode(hasSetTextAction() and hasText("0.0000001")).assertExists()
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle { Assert.assertEquals(1e-7, saved?.value) }
    }
    @Test fun measurementPairCommaAndDotReachTheRealSave() {
        var saved: MeasurementCreate? = null
        compose.renderScreen { AddMeasurementDialog("mem-1", {}, { saved = it }, lockedMetric = "blood_pressure") }
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("120,5")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("80,5")
        compose.onNodeWithText("Save reading").performClick()
        compose.runOnIdle { Assert.assertEquals(120.5, saved?.value); Assert.assertEquals(80.5, saved?.value2) }
        // One visible shared hint, with the editable hero nodes carrying its accessible association.
        compose.onAllNodesWithText(DECIMAL_HINT, useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithContentDescription("Systolic value").assert(
            SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, DECIMAL_HINT))
    }

    @Test fun swappedDecimalPairRequiresTheExistingSecondConfirmation() {
        var saved: MeasurementCreate? = null
        compose.renderScreen { AddMeasurementDialog("mem-1", {}, { saved = it }, lockedMetric = "blood_pressure") }
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("80,5")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("120,5")
        compose.onNodeWithText("Save reading").performClick()
        compose.runOnIdle { Assert.assertNull(saved) }
        compose.onNodeWithText("Save anyway").performClick()
        compose.runOnIdle { Assert.assertEquals(80.5, saved?.value); Assert.assertEquals(120.5, saved?.value2) }
    }

}
