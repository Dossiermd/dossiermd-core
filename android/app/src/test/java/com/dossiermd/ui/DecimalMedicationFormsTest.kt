package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import kotlinx.coroutines.CompletableDeferred
import okio.Buffer
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.Locale

/** Real editors and captured callbacks/HTTP bodies. Twin: DecimalMedicationFormsTests.swift. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DecimalMedicationFormsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val valid = listOf("6,2" to 6.2, "6.2" to 6.2, "2,5" to 2.5, " 6,2 " to 6.2, ",5" to 0.5,
        ".5" to 0.5, "6," to 6.0, "6." to 6.0, "1,234" to 1.234)
    private val invalid = listOf("1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234",
        "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２")
    private val nutrients = listOf("protein_g", "fiber_g") + MICRO_KEYS
    private val lab = LabPanelOut("panel", "mem-1", panel_type = "other", panel_name = "Synthetic panel",
        collected_on = "2026-10-01", results = listOf(LabResultOut("result", "synthetic", value = 1.0,
            ref_low = 0.0, ref_high = 10.0)))
    @Before fun setup() {
        api = FakeApi().on("$base/usage", """{"default_private":false}""")
            .on("$base/supplement-catalog", "[]").on("$base/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
        ActivePerson.memberId = "mem-1"; OfflineState.markOnline()
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }
    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
    private fun replace(label: String, raw: String) {
        field(label).performScrollTo().performTextReplacement(raw)
        field(label).assertTextContains(raw)
    }
    private fun error(label: String) = field(label).assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Error))
    private fun body(method: String, suffix: String) = JsonParser.parseString(
        api.requestBodies.last { it.first == method && it.second.endsWith(suffix) }.third).asJsonObject
    private fun count(method: String, suffix: String) = api.requestBodies.count { it.first == method && it.second.endsWith(suffix) }
    private fun supplement(kind: String = "supplement", value: Double = 1.0) = SupplementOut(
        id = "supp", member_id = "mem-1", name = "Vitamin C", kind = kind, dose = value, dose_unit = "mg",
        nutrients = nutrients.associateWith { value })

    // DECIMAL_FORM_CASE D06.value
    // DECIMAL_FORM_CASE D06.refLow
    // DECIMAL_FORM_CASE D06.refHigh
    @Test fun labRowAssociatesTheSharedHintWithEachNumberAndKeepsFieldErrors() {
        compose.renderScreen { AddLabPanelDialog("mem-1", LabCatalog(), {}, {}, panel = lab,
            onUpdate = { _, _ -> fail("Editing a field must not save") }) }
        compose.awaitText("Edit test results")
        val labels = listOf("Value", "Ref. low", "Ref. high")
        val hint = SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, DECIMAL_HINT)
        for (label in labels) {
            field(label).assert(hint)
            replace(label, "1e3")
            error(label)
            // The shared hint stays associated even when this field has its own error.
            compose.onAllNodes(hasSetTextAction() and hint).assertCountEquals(3)
            for (other in labels - label) {
                field(other).assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Error).not())
            }
            replace(label, "6,2")
        }
        // Helper copy is announced through the fields, not again as separate traversal stops.
        compose.onAllNodesWithText(DECIMAL_HINT, useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithText("Add analyte").performScrollTo().performClick()
        compose.onAllNodes(hasSetTextAction() and hint).assertCountEquals(6)
        compose.onNodeWithText("Add text result").performScrollTo().performClick()
        compose.onAllNodes(hasSetTextAction() and hint).assertCountEquals(6)
    }

    @Test fun labsCommaAndDotReachTheRealSave() {
        val scenario = mutableStateOf(0)
        val cases = listOf("Value", "Ref. low", "Ref. high").flatMap { label -> valid.map { Triple(label, it.first, it.second) } }
        val saves = mutableListOf<LabPanelUpdate>()
        compose.renderScreen { key(scenario.value) {
            AddLabPanelDialog("mem-1", LabCatalog(), {}, {}, panel = lab, onUpdate = { update, _ -> saves += update })
        } }
        for ((index, case) in cases.withIndex()) {
            if (index > 0) compose.runOnIdle { scenario.value = index }
            compose.awaitText("Edit test results")
            replace(case.first, case.second)
            compose.onNodeWithText("Save changes").performClick()
            compose.runOnIdle {
                assertEquals(index + 1, saves.size)
                val row = saves.last().results!!.single()
                assertEquals(case.third, when (case.first) { "Value" -> row.value; "Ref. low" -> row.ref_low; else -> row.ref_high }!!, 0.0)
            }
        }
    }
    @Test fun labsMalformedNonblankBlocksTheRealSave() {
        var writes = 0
        compose.renderScreen { AddLabPanelDialog("mem-1", LabCatalog(), {}, {}, panel = lab,
            onUpdate = { _, _ -> writes++ }) }
        compose.awaitText("Edit test results")
        for (label in listOf("Value", "Ref. low", "Ref. high")) {
            for (raw in invalid) {
                replace(label, raw); error(label)
                compose.onNodeWithText("Save changes").assertIsNotEnabled()
                compose.runOnIdle { assertEquals(0, writes) }
            }
            replace(label, "6,2")
        }
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle { assertEquals(1, writes) }
    }
    @Test fun labsBlankKeepsExistingMeaning() {
        var saved: LabPanelUpdate? = null
        compose.renderScreen { AddLabPanelDialog("mem-1", LabCatalog(), {}, {}, panel = lab,
            onUpdate = { update, _ -> saved = update }) }
        compose.awaitText("Edit test results")
        replace("Ref. low", ""); replace("Ref. high", "")
        compose.onNodeWithText("Add analyte").performScrollTo().performClick()
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle {
            assertEquals(1, saved!!.results!!.size)
            assertNull(saved!!.results!!.single().ref_low); assertNull(saved!!.results!!.single().ref_high)
        }
    }
    @Test fun labCreateTemplateAndExtractionUseTheSameFields() {
        val scenario = mutableStateOf(0)
        val sources = listOf("custom", "template", "extraction")
        val catalog = LabCatalog(analytes = listOf(AnalyteCatalogEntry("synthetic", "Synthetic", "widgets", 0.0, 10.0)),
            panels = listOf(PanelCatalogEntry("lipid", "Synthetic panel", listOf("synthetic"))))
        val seed = LabPanelSeed("lipid", "Synthetic panel", "2026-10-01", "doc",
            listOf(ExtractedLabResult("synthetic", "Synthetic", 1e-7, "widgets", 0.0, 10.0)))
        val saved = mutableListOf<LabPanelCreate>()
        compose.renderScreen { key(scenario.value) {
            AddLabPanelDialog("mem-1", if (sources[scenario.value] == "custom") LabCatalog() else catalog,
                {}, { saved += it }, seed = if (sources[scenario.value] == "extraction") seed else null)
        } }
        for ((index, source) in sources.withIndex()) {
            if (index > 0) compose.runOnIdle { scenario.value = index }
            compose.awaitText("Record test results")
            if (source == "custom") replace("Analyte name", "Synthetic")
            if (source == "extraction") field("Value").assertTextContains("0.0000001")
            val beforeSource = saved.size
            for (label in listOf("Value", "Ref. low", "Ref. high")) {
                for (raw in invalid) {
                    replace(label, raw); error(label)
                    compose.onNodeWithText("Save results").assertIsNotEnabled()
                    compose.runOnIdle { assertEquals(beforeSource, saved.size) }
                }
                replace(label, "6,2")
            }
            for ((raw, expected) in valid) {
                for (label in listOf("Value", "Ref. low", "Ref. high")) replace(label, raw)
                val before = saved.size
                compose.onNodeWithText("Save results").performClick()
                compose.runOnIdle {
                    assertEquals(before + 1, saved.size)
                    val row = saved.last().results.single()
                    assertEquals(expected, row.value!!, 0.0); assertEquals(expected, row.ref_low!!, 0.0); assertEquals(expected, row.ref_high!!, 0.0)
                    assertEquals("mem-1", saved.last().member_id)
                    if (source == "extraction") assertEquals("doc", saved.last().document_id)
                }
            }
        }
    }

    @Test fun nutrientCasesCoverEveryRenderedPerDoseField() {
        compose.renderScreen { EditSupplementDialog(supplement(), "Robin", false, {}, {}) }
        val labels = compose.onAllNodes(hasSetTextAction()).fetchSemanticsNodes()
            .flatMap { it.config.getOrNull(SemanticsProperties.Text).orEmpty() }
            .map { it.text }.filter { it.endsWith(" per dose") }
        assertEquals(nutrients.map { "${NUTRIENT_LABELS[it]} per dose" }.toSet(), labels.toSet())
        assertEquals(nutrients.size, labels.size)
    }

    // DECIMAL_FORM_CASE D07.dose
    // DECIMAL_FORM_CASE D07.nutrients
    @Test fun regimenCommaAndDotReachTheRealSave() {
        val scenario = mutableStateOf(0)
        val cases = listOf(Locale.US, Locale.GERMANY).flatMap { locale ->
            listOf("medication", "supplement").flatMap { kind -> valid.map { Triple(locale, kind, it) } }
        }
        val saves = mutableListOf<JsonObject>()
        compose.renderScreen { key(scenario.value) {
            EditSupplementDialog(supplement(cases[scenario.value].second), "Robin", false, {}, {
                val buffer = Buffer(); it.writeTo(buffer); saves += JsonParser.parseString(buffer.readUtf8()).asJsonObject
            })
        } }
        val previous = Locale.getDefault()
        try {
            for ((index, case) in cases.withIndex()) {
                Locale.setDefault(case.first)
                if (index > 0) compose.runOnIdle { scenario.value = index }
                replace("Dose", case.third.first)
                compose.onNodeWithText("Save changes").performClick()
                compose.runOnIdle {
                    assertEquals(index + 1, saves.size)
                    assertEquals(case.third.second, saves.last()["dose"].asDouble, 0.0)
                    assertFalse(saves.last().has("unii_code"))
                }
            }
        } finally { Locale.setDefault(previous) }
    }
    @Test fun regimenMalformedNonblankBlocksTheRealSave() {
        var writes = 0
        compose.renderScreen { EditSupplementDialog(supplement(), "Robin", false, {}, { writes++ }) }
        for (label in listOf("Dose") + nutrients.map { "${NUTRIENT_LABELS[it]} per dose" }) {
            for (raw in invalid) {
                replace(label, raw); error(label)
                compose.onNodeWithText("Save changes").assertIsNotEnabled()
                compose.runOnIdle { assertEquals(0, writes) }
            }
            replace(label, "6,2")
        }
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle { assertEquals(1, writes) }
    }
    @Test fun everyNutrientCommaAndDotReachTheRealSave() {
        val saves = mutableListOf<JsonObject>()
        compose.renderScreen { EditSupplementDialog(supplement(), "Robin", false, {}, {
            val buffer = Buffer(); it.writeTo(buffer); saves += JsonParser.parseString(buffer.readUtf8()).asJsonObject
        }) }
        for (k in nutrients) for ((raw, expected) in valid) {
            val before = saves.size
            replace("${NUTRIENT_LABELS[k]} per dose", raw)
            compose.onNodeWithText("Save changes").performClick()
            compose.runOnIdle {
                assertEquals(before + 1, saves.size)
                assertEquals(expected, saves.last()["nutrients"].asJsonObject[k].asDouble, 0.0)
            }
        }
    }
    @Test fun prefillRoundTripsWithoutExponent() {
        val scenario = mutableStateOf(0)
        val values = listOf(0.0001, 1e-7, 6.2, 1e20)
        var saved: JsonObject? = null
        compose.renderScreen { key(scenario.value) {
            EditSupplementDialog(supplement(value = values[scenario.value]), "Robin", false, {}, {
                val buffer = Buffer(); it.writeTo(buffer); saved = JsonParser.parseString(buffer.readUtf8()).asJsonObject
            })
        } }
        for ((index, value) in values.withIndex()) {
            if (index > 0) compose.runOnIdle { scenario.value = index; saved = null }
            for (label in listOf("Dose") + nutrients.map { "${NUTRIENT_LABELS[it]} per dose" })
                field(label).performScrollTo().assertTextContains(formatDecimalInput(value))
            compose.onNodeWithText("Save changes").performClick()
            compose.runOnIdle {
                assertFalse("an untouched dose is not sent", saved!!.has("dose") || saved!!.has("dose_unit"))
                for (k in nutrients) assertEquals(value, saved!!["nutrients"].asJsonObject[k].asDouble, 0.0)
            }
        }
    }
    @Test fun regimenBlankKeepsExistingMeaning() {
        var saved: JsonObject? = null
        compose.renderScreen { EditSupplementDialog(supplement(), "Robin", false, {}, {
            val buffer = Buffer(); it.writeTo(buffer); saved = JsonParser.parseString(buffer.readUtf8()).asJsonObject
        }) }
        compose.toggleDoseNotKnown()
        for (k in nutrients) replace("${NUTRIENT_LABELS[k]} per dose", "")
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle {
            assertTrue(saved!!["dose"].isJsonNull)
            assertTrue(saved!!["dose_unit"].isJsonNull)
            assertEquals(0, saved!!["nutrients"].asJsonObject.size())
            assertFalse(saved!!.has("unii_code"))
        }
    }

    // DECIMAL_FORM_CASE D07.defaultDose
    @Test fun customCatalogAndRegimenShareTheParsedDefaultDose() {
        api.onMethod("$base/supplements", "POST", Gson().toJson(supplement()))
        val repo = api.repository()
        val scenario = mutableStateOf(0)
        var completed = 0
        val cases = listOf(Locale.US, Locale.GERMANY).flatMap { locale ->
            listOf("supplement", "medication").flatMap { kind -> valid.map { Triple(locale, kind, it) } }
        }
        compose.renderScreen { key(scenario.value) {
            AddSupplementDialog(repo, FAMILY_ID, "mem-1", listOf(MemberDto("mem-1", "Robin")),
                {}, cases[scenario.value].second, false, { false }, {}, { completed++ })
        } }
        val previous = Locale.getDefault()
        try {
            for ((index, case) in cases.withIndex()) {
                Locale.setDefault(case.first)
                if (index > 0) compose.runOnIdle { scenario.value = index }
                compose.onNodeWithText("Custom").performClick()
                replace("Name", "Vitamin C")
                compose.onNode(hasText("mg", substring = false) and isSelectable()).performScrollTo().performClick()
                // ToggleRow's Text is not clickable; the named Switch owns the action.
                compose.onNodeWithContentDescription("Save to my ${case.second}s for next time")
                    .performScrollTo().assertIsOff().performClick().assertIsOn()
                val labels = listOf("Dose") + if (case.second == "supplement") nutrients.map { "${NUTRIENT_LABELS[it]} per dose" } else emptyList()
                if (index == 0) for (label in labels) {
                    for (raw in invalid) {
                        replace(label, raw); error(label)
                        compose.onNode(hasText("Add ${case.second}", substring = false) and hasClickAction()).assertIsNotEnabled()
                        assertEquals(0, count("POST", "/supplements"))
                    }
                    replace(label, "")
                }
                for (label in labels) replace(label, case.third.first)
                compose.onNode(hasText("Add ${case.second}", substring = false) and hasClickAction()).performClick()
                compose.waitUntil(10_000) { completed == index + 1 }
                assertEquals(index + 1, count("POST", "/supplements"))
                val saved = body("POST", "/supplements")
                assertEquals(case.third.second, saved["dose"].asDouble, 0.0)
                assertEquals("mem-1", saved["member_id"].asString)
                assertEquals(case.second, saved["kind"].asString)
                assertTrue(saved["save_to_catalog"].asBoolean)
                if (case.second == "supplement") for (k in nutrients)
                    assertEquals(case.third.second, saved["nutrients"].asJsonObject[k].asDouble, 0.0)
            }
        } finally { Locale.setDefault(previous) }
    }

    // TWIN: DecimalMedicationFormsTests.swift; saving locks the draft and the write keeps 500 mg.
    @Test fun medicationSaveKeepsTheValidatedAmountAndUnitTogether() =
        saveKeepsTheValidatedAmountAndUnitTogether("medication")

    @Test fun supplementSaveKeepsTheValidatedAmountAndUnitTogether() =
        saveKeepsTheValidatedAmountAndUnitTogether("supplement")

    private fun saveKeepsTheValidatedAmountAndUnitTogether(kind: String) {
        val gate = CompletableDeferred<Unit>()
        val entered = java.util.concurrent.atomic.AtomicBoolean()
        api.onMethod("$base/supplements", "POST", Gson().toJson(supplement(kind, 500.0)))
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun addSupplement(
                familyId: String, body: okhttp3.RequestBody, idempotencyKey: String?,
            ): SupplementOut {
                entered.set(true)
                gate.await()
                return raw.addSupplement(familyId, body, idempotencyKey)
            }
        })
        var completed = false
        compose.renderScreen {
            AddSupplementDialog(repo, FAMILY_ID, "mem-1", listOf(MemberDto("mem-1", "Robin")),
                {}, kind, false, { false }, {}, { completed = true })
        }
        try {
            compose.onNodeWithText("Custom").performClick()
            replace("Name", "Synthetic medicine")
            replace("Dose", "500")
            compose.onNode(hasText("mg", substring = false) and isSelectable()).performScrollTo().performClick()
            compose.onNodeWithContentDescription("Save to my ${kind}s for next time")
                .performScrollTo().assertIsOff().performClick().assertIsOn()
            val grams = compose.onNode(hasText("g", substring = false) and isSelectable())
            val milligrams = compose.onNode(hasText("mg", substring = false) and isSelectable())
            val setDose = field("Dose").performScrollTo().fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsActions.SetText].action!!
            compose.onNode(hasText("Add $kind", substring = false) and hasClickAction()).performClick()
            compose.waitUntil(10_000) { entered.get() }
            // Disabled text fields remove SetText; address the same field by its accessible name.
            val dose = compose.onNodeWithContentDescription("Dose")
            dose.performScrollTo().assertIsDisplayed().assertIsNotEnabled().assertTextContains("500")
            // An input action queued before Save must not edit the now-disabled field.
            compose.runOnIdle {
                setDose(androidx.compose.ui.text.AnnotatedString("0.5"))
            }
            dose.performScrollTo().assertIsDisplayed().assertIsNotEnabled().assertTextContains("500")
            grams.performScrollTo().assertIsDisplayed().assertIsNotEnabled().performTouchInput { click() }
            grams.assertIsNotSelected()
            milligrams.performScrollTo().assertIsDisplayed().assertIsNotEnabled().assertIsSelected()
            compose.onNodeWithContentDescription("Save to my ${kind}s for next time")
                .performScrollTo().assertIsNotEnabled().assertIsOn()
            assertFalse(completed)
            assertEquals(0, count("POST", "/supplements"))
            gate.complete(Unit)
            compose.waitUntil(10_000) { completed }
            assertEquals(1, count("POST", "/supplements"))
            val saved = body("POST", "/supplements")
            assertEquals(500.0, saved["dose"].asDouble, 0.0)
            assertEquals("mg", saved["dose_unit"].asString)
            assertTrue(saved["save_to_catalog"].asBoolean)
            assertEquals("mem-1", saved["member_id"].asString)
            assertEquals(kind, saved["kind"].asString)
            dose.performScrollTo().assertIsDisplayed().assertIsEnabled().assertTextContains("500")
            milligrams.performScrollTo().assertIsDisplayed().assertIsEnabled().assertIsSelected()
            grams.performScrollTo().assertIsDisplayed().assertIsEnabled()
            compose.onNodeWithContentDescription("Save to my ${kind}s for next time")
                .performScrollTo().assertIsEnabled().assertIsOn()
            replace("Dose", "0.5")
            grams.performScrollTo().performClick().assertIsSelected()
            assertEquals(1, count("POST", "/supplements"))
        } finally { gate.complete(Unit) }
    }

    /** The catalogue is the whole family's. Twin: web AddSupplementDialog.test.tsx. */
    @Test fun aPrivateItemOffersAndSendsNoCatalogueCopy() {
        api.onMethod("$base/supplements", "POST", Gson().toJson(supplement("medication", 500.0)))
        var completed = false
        compose.renderScreen {
            AddSupplementDialog(api.repository(), FAMILY_ID, "mem-1", listOf(MemberDto("mem-1", "Robin")),
                {}, "medication", false, { false }, {}, { completed = true })
        }
        compose.onNodeWithText("Custom").performClick()
        replace("Name", "Synthetic medicine")
        replace("Dose", "500")
        compose.onNode(hasText("mg", substring = false) and isSelectable()).performScrollTo().performClick()
        val box = "Save to my medications for next time"
        compose.onNodeWithContentDescription(box).performScrollTo().performClick().assertIsOn()
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick().assertIsOn()
        compose.onNodeWithContentDescription(box).assertDoesNotExist()
        compose.onNode(hasText("Add medication", substring = false) and hasClickAction()).performClick()
        compose.waitUntil(10_000) { completed }
        val saved = body("POST", "/supplements")
        assertTrue(saved["exclude_from_processing"].asBoolean)
        assertFalse(saved.has("save_to_catalog"))
    }

    @Test fun catalogDosePrefillAndCorrectionReachTheRealSave() {
        val values = listOf(0.0001, 1e-7, 6.2, 1e18, 1e20)
        val cases = listOf("medication", "supplement").flatMap { kind -> values.map { kind to it } }
        val scenario = mutableStateOf(0)
        val repo = api.repository()
        var completed = 0
        api.onMethod("$base/supplements", "POST", Gson().toJson(supplement()))
        fun seed(value: Double) {
            api.on("$base/supplement-catalog", """[{"id":"cat","name":"Synthetic catalog","default_dose":$value,"default_unit":"mg","unii":"CODE"}]""")
        }
        seed(cases.first().second)
        compose.renderScreen { key(scenario.value) {
            AddSupplementDialog(repo, FAMILY_ID, "mem-1", listOf(MemberDto("mem-1", "Robin")),
                {}, cases[scenario.value].first, false, { false }, {}, { completed++ })
        } }
        for ((index, case) in cases.withIndex()) {
            if (index > 0) { seed(case.second); compose.runOnIdle { scenario.value = index } }
            replace("Search ${case.first}s", "Synthetic")
            compose.awaitText("Synthetic catalog"); compose.onNodeWithText("Synthetic catalog").performClick()
            field("Dose").assertTextContains(formatDecimalInput(case.second))
            replace("Dose", "1e3"); error("Dose")
            compose.onNode(hasText("Add ${case.first}", substring = false) and hasClickAction()).assertIsNotEnabled()
            assertEquals(index, count("POST", "/supplements"))
            replace("Dose", formatDecimalInput(case.second))
            compose.onNode(hasText("Add ${case.first}", substring = false) and hasClickAction()).performClick()
            compose.waitUntil(10_000) { completed == index + 1 }
            val saved = body("POST", "/supplements")
            assertEquals(case.second, saved["dose"].asDouble, 0.0)
            assertEquals("CODE", saved["unii_code"].asString)
            assertEquals(case.first, saved["kind"].asString)
        }
    }

    // DECIMAL_FORM_CASE D08.amount
    @Test fun doseCommaAndDotReachTheRealSave() {
        val saves = mutableListOf<DoseLogCreate>()
        compose.renderScreen { LogDoseDialog("Robin", false, null, {}, { saves += it }) }
        replace("Name (e.g. Insulin rapid)", "Synthetic insulin")
        // This capture has no edit/prefill. The caller supplies member/time to the repository wrapper.
        field("Amount").assertTextContains("")
        for ((raw, expected) in valid) {
            val before = saves.size
            replace("Amount", raw); compose.onNodeWithText("Save dose").performClick()
            compose.runOnIdle {
                assertEquals(before + 1, saves.size)
                assertEquals(expected, saves.last().amount!!, 0.0)
                assertEquals("insulin", saves.last().kind); assertEquals("units", saves.last().unit)
            }
        }
    }
    @Test fun doseMalformedNonblankBlocksTheRealSave() {
        var writes = 0
        compose.renderScreen { LogDoseDialog("Robin", false, null, {}, { writes++ }) }
        replace("Name (e.g. Insulin rapid)", "Synthetic insulin")
        for (raw in invalid + listOf("0", "-0.5")) {
            replace("Amount", raw); compose.onNodeWithText("Save dose").performClick()
            error("Amount"); compose.runOnIdle { assertEquals(0, writes) }
        }
        replace("Amount", "6,2"); compose.onNodeWithText("Save dose").performClick()
        compose.runOnIdle { assertEquals(1, writes) }
    }
    @Test fun doseBlankKeepsExistingMeaning() {
        var saved: DoseLogCreate? = null
        compose.renderScreen { LogDoseDialog("Robin", false, null, {}, { saved = it }) }
        replace("Name (e.g. Insulin rapid)", "Synthetic insulin")
        compose.onNodeWithText("Medication").performClick()
        compose.onNodeWithText("Leave the amount blank for the usual dose.").assertExists()
        compose.onNodeWithText("Insulin").performClick()
        compose.onNodeWithText("Leave the amount blank for the usual dose. Insulin with no amount is left out of charts and totals.").assertExists()
        compose.onNodeWithText("Save dose").performClick()
        compose.runOnIdle { assertNotNull(saved); assertNull(saved!!.amount) }
    }

    // DECIMAL_FORM_CASE D09.dose
    @Test fun intakeCommaAndDotReachTheRealSave() = intake(false)
    @Test fun intakeDoseHighContrast() = intake(true)
    private fun intake(capture: Boolean) {
        val catalog = IntakeCatalogOut(version = 1, groups = listOf(
            IntakeGroup(key = "medications", label = "Medications", kind = "list", entry_fields = listOf(
                IntakeField("name", "medications", "text", "Name", optional = false),
                IntakeField("dose", "medications", "number", "Dose"),
            )),
            IntakeGroup(key = "procedures", label = "Procedures", kind = "list", entry_fields = listOf(
                IntakeField("name", "procedures", "text", "Procedure", optional = false),
                IntakeField("year", "procedures", "number", "Year"),
            )),
        ))
        api.on("$base/intake-catalog", Gson().toJson(catalog))
            .onMethod("$base/members/mem-1/intake-submissions", "POST", """{"id":"intake","member_id":"mem-1","status":"applied","source":"local","created_at":"2026-10-19T08:05:00Z"}""")
        val repo = api.repository()
        compose.renderScreen(highContrast = capture) { IntakeWizard(repo, FAMILY_ID, "mem-1", "Robin", {}, {}) }
        compose.awaitText("Add medication"); compose.onNodeWithText("Add medication").performClick()
        replace("Name *", "Synthetic medicine")
        if (capture) {
            replace("Dose", "6,2")
            compose.capture("decimal-intake-dose-high-contrast")
            assertEquals(0, count("POST", "/intake-submissions"))
            return
        }
        // No numeric prefill; every invalid optional value must survive navigation and refuse Submit.
        for (raw in invalid) {
            replace("Dose", raw); error("Dose")
            compose.onNodeWithText("Next").performClick(); compose.onNodeWithText("Next").performClick()
            compose.onNodeWithText("Submit").assertIsNotEnabled()
            assertEquals(0, count("POST", "/intake-submissions"))
            compose.onNodeWithText("Back").performClick(); compose.onNodeWithText("Back").performClick()
        }
        for ((raw, expected) in valid + listOf("" to Double.NaN)) {
            replace("Dose", raw)
            compose.onNodeWithText("Next").performClick()
            if (compose.onAllNodes(hasSetTextAction() and hasText("Year")).fetchSemanticsNodes().isEmpty()) {
                compose.onNodeWithText("Add procedure").performClick()
                replace("Procedure *", "Synthetic procedure"); replace("Year", "2020")
            }
            compose.onNodeWithText("Next").performClick()
            val before = count("POST", "/intake-submissions")
            compose.onNodeWithText("Submit").performClick()
            compose.waitUntil(10_000) { count("POST", "/intake-submissions") == before + 1 }
            val answers = body("POST", "/intake-submissions")["answers"].asJsonObject
            val med = answers["medications"].asJsonArray[0].asJsonObject
            if (raw.isEmpty()) assertFalse(med.has("dose")) else assertEquals(expected, med["dose"].asDouble, 0.0)
            assertEquals(2020, answers["procedures"].asJsonArray[0].asJsonObject["year"].asInt)
            compose.waitUntil(10_000) { compose.onAllNodesWithText("Submit").fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("Back").performClick(); compose.onNodeWithText("Back").performClick()
        }
    }
}
