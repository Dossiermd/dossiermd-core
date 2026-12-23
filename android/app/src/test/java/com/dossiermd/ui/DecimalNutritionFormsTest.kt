package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Production forms, actual callbacks/HTTP bodies; twin: DecimalNutritionFormsTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DecimalNutritionFormsTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val valid = listOf("6,2" to 6.2, "6.2" to 6.2, " 6,2 " to 6.2, ",5" to 0.5,
        ".5" to 0.5, "6," to 6.0, "6." to 6.0, "1,234" to 1.234)
    private val invalid = listOf("1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234",
        "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２")
    private val allKeys = MACRO_KEYS + MICRO_KEYS
    private val targetKeys = MACRO_KEYS.drop(4) + MICRO_KEYS
    private val food = """{"id":"food","name":"Synthetic oats","serving_qty":100,"serving_unit":"g","calories":100,"protein_g":10,"source":"seed"}"""
    private val savedRow = """{"id":"entry","member_id":"mem-1","logged_on":"2026-10-01","meal":"breakfast","name":"Synthetic oats","quantity":1,"serving_unit":"g","nutrients":{}}"""
    @Before fun setup() {
        ActivePerson.memberId = null; OfflineState.markOnline()
        api = FakeApi().on("$base/food-catalog", "[$food]")
            .on("$base/food-entries", "[]").on("$base/food-estimate/status", """{"text":true,"photo":false}""")
            .on("$base/food-barcode/0012345678901", food)
            .onMethod("$base/food-entries", "POST", savedRow)
            .onMethod("$base/food-catalog", "POST", food)
            .onMethod("$base/food-entries/batch", "POST", "[$savedRow]")
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }
    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
    private fun replace(label: String, raw: String) {
        val input = field(label)
        // AlertDialog fields may have no scroll container; long page forms still need scrolling.
        if (hasAnyAncestor(hasScrollAction()).matches(input.fetchSemanticsNode())) input.performScrollTo()
        input.assertIsDisplayed().performTextReplacement(raw)
        input.assertTextContains(raw)
    }
    private fun label(key: String) = "${NUTRIENT_LABELS[key]} (${NUTRIENT_UNITS[key]})"
    private fun count(suffix: String) = api.requestBodies.count { it.first == "POST" && it.second == "$base/$suffix" }
    private fun body(suffix: String) = JsonParser.parseString(api.requestBodies.last { it.first == "POST" && it.second == "$base/$suffix" }.third).asJsonObject
    private fun hint(label: String) = field(label).assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, DECIMAL_HINT))
    private fun error(label: String) = field(label).assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Error))

    @Test fun decimalCaseKeysCoverTheCompleteNutrientRegistry() {
        assertEquals(NUTRIENT_LABELS.keys, allKeys.toSet())
        assertEquals(allKeys.size, allKeys.toSet().size)
        assertEquals(NUTRIENT_LABELS.keys - setOf("calories", "protein_g", "carbs_g", "fat_g"), targetKeys.toSet())
    }

    // DECIMAL_FORM_CASE D10.quantity
    // Catalog/custom/saved-meal/water forms open new drafts; they have no stored numeric prefill.
    @Test fun catalogAndBarcodeCommaAndDotReachTheRealSave() {
        val scenario = mutableStateOf(0); var completed = 0
        val repo = api.repository()
        compose.renderScreen { key(scenario.value) {
            AddFoodDialog(repo, false, FAMILY_ID, "mem-1", "Maya", "2026-10-01", "breakfast", false,
                onDismiss = {}, onLogged = { _, _ -> completed++ })
        } }
        for ((index, barcode) in listOf(false, true).withIndex()) {
            if (index > 0) compose.runOnIdle { scenario.value = index }
            if (barcode) {
                compose.onNodeWithText("Scan barcode").performScrollTo().performClick()
                replace("Barcode number", "0012345678901")
                compose.onNodeWithText("Look up").performClick()
            } else {
                replace("Search foods", "oats"); compose.awaitText("Synthetic oats")
                compose.onNode(hasText("Synthetic oats") and hasClickAction()).performClick()
            }
            compose.awaitText("Amount"); hint("Amount")
            for (raw in invalid) {
                replace("Amount", raw); error("Amount")
                compose.onNodeWithText("Add to Breakfast").assertIsNotEnabled()
                assertEquals(completed, count("food-entries"))
            }
            for ((raw, expected) in valid + ("1,5" to 1.5)) {
                replace("Amount", raw); val before = completed
                compose.onNodeWithText("Add to Breakfast").performClick()
                compose.waitUntilShowing(10_000) { completed == before + 1 }
                val saved = body("food-entries")
                assertEquals(expected, saved["quantity"].asDouble, 0.0)
                assertEquals(100 * expected, saved["nutrients"].asJsonObject["calories"].asDouble, 1e-9)
                assertEquals(10 * expected, saved["nutrients"].asJsonObject["protein_g"].asDouble, 1e-9)
                assertEquals(if (barcode) "barcode" else "catalog", saved["source"].asString)
                assertEquals("mem-1", saved["member_id"].asString); assertEquals("serving", saved["serving_unit"].asString)
            }
        }
    }

    // DECIMAL_FORM_CASE D11.quantity
    // DECIMAL_FORM_CASE D11.nutrients
    @Test fun customFoodCommaAndDotReachTheRealSaveAndMalformedNonblankBlocksBothWrites() {
        var completed = 0; val repo = api.repository()
        compose.renderScreen { AddFoodDialog(repo, false, FAMILY_ID, "mem-1", "Maya", "2026-10-01", "breakfast", false,
            onDismiss = {}, onLogged = { _, _ -> completed++ }) }
        compose.onNodeWithText("Custom", substring = false).performClick()
        replace("Food name", "Synthetic lunch")
        compose.onNodeWithText("Micronutrients (optional)").performScrollTo().performClick()
        compose.onNode(isToggleable()).performScrollTo().performClick()
        replace("Number of servings", "1,5")
        for (key in allKeys) {
            for (raw in invalid) {
                replace(label(key), raw); error(label(key))
                compose.onNodeWithText("Add to Breakfast").assertIsNotEnabled()
                assertEquals(completed, count("food-catalog")); assertEquals(completed, count("food-entries"))
            }
            for ((raw, expected) in valid) {
                replace(label(key), raw); hint(label(key)); val before = completed
                compose.onNodeWithText("Add to Breakfast").performClick(); compose.waitUntilShowing(10_000) { completed == before + 1 }
                assertEquals(expected, body("food-catalog")[key].asDouble, 0.0)
                assertEquals(1.0, body("food-catalog")["serving_qty"].asDouble, 0.0)
                assertEquals("g", body("food-catalog")["serving_unit"].asString)
                assertEquals(1.5, body("food-entries")["quantity"].asDouble, 0.0)
                assertEquals(expected * 1.5, body("food-entries")["nutrients"].asJsonObject[key].asDouble, 1e-9)
            }
            replace(label(key), "")
        }
        for (raw in invalid) {
            replace("Number of servings", raw); error("Number of servings")
            compose.onNodeWithText("Add to Breakfast").assertIsNotEnabled()
        }
        for ((raw, expected) in valid + ("" to 1.0)) {
            replace("Number of servings", raw); val before = completed
            compose.onNodeWithText("Add to Breakfast").performClick(); compose.waitUntilShowing(10_000) { completed == before + 1 }
            assertEquals(expected, body("food-entries")["quantity"].asDouble, 0.0)
            allKeys.forEach { assertEquals(0.0, body("food-entries")["nutrients"].asJsonObject[it].asDouble, 0.0) }
        }
    }

    // DECIMAL_FORM_CASE D12.nutrients
    @Test fun savedMealCommaAndDotReachTheRealSaveAndBlankKeepsExistingMeaning() {
        val saves = mutableListOf<MealPresetCreate>()
        compose.renderScreen { CreateMealPresetDialog({}, { saves += it }) }
        replace("Name", "Synthetic lunch")
        for (key in MACRO_KEYS.take(4)) {
            for (raw in invalid) {
                replace(label(key), raw); error(label(key)); compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
            }
            for ((raw, expected) in valid + ("" to 0.0)) {
                replace(label(key), raw); val before = saves.size
                compose.onNodeWithText("Save", substring = false).performClick(); compose.waitUntilShowing(10_000) { saves.size == before + 1 }
                val json = JsonParser.parseString(Gson().toJson(saves.last())).asJsonObject
                assertEquals(expected, json["nutrients"].asJsonObject[key].asDouble, 0.0)
            }
        }
    }

    // DECIMAL_FORM_CASE D14.nutrientTargets
    // DECIMAL_FORM_CASE D14.water
    @Test fun targetsCommaAndDotReachTheRealSaveAndMalformedNonblankBlocksTheRealSave() {
        val saves = mutableListOf<NutritionGoalUpdate>(); val imperial = mutableStateOf(false)
        compose.renderScreen { key(imperial.value) {
            NutritionTargetsDialog(NutritionGoalOut("mem-1"), "GB", defaultTab = "micros", imperial = imperial.value, onDismiss = {}, onSave = { saves += it })
        } }
        for (key in targetKeys) {
            val label = "${NUTRIENT_LABELS[key]} daily target"
            for (raw in invalid) {
                replace(label, raw); error(label); compose.onNodeWithText("Save targets").assertIsNotEnabled()
            }
            for ((raw, expected) in valid) {
                replace(label, raw); val before = saves.size
                compose.onNodeWithText("Save targets").performClick(); compose.waitUntilShowing(10_000) { saves.size == before + 1 }
                assertEquals(expected, saves.last().nutrient_targets!![key]!!, 0.0)
            }
            replace(label, ""); val before = saves.size
            compose.onNodeWithText("Save targets").performClick(); compose.waitUntilShowing(10_000) { saves.size == before + 1 }
            assertFalse(saves.last().nutrient_targets!!.containsKey(key))
        }
        for (units in listOf(false, true)) {
            if (units) compose.runOnIdle { imperial.value = true }
            compose.onNodeWithText("Calories & macros").performClick()
            for (raw in invalid) {
                replace("Water target (${waterUnit(units)})", raw); compose.onNodeWithText("Save targets").assertIsNotEnabled()
            }
            for ((raw, expected) in valid) {
                replace("Water target (${waterUnit(units)})", raw); val before = saves.size
                compose.onNodeWithText("Save targets").performClick(); compose.waitUntilShowing(10_000) { saves.size == before + 1 }
                assertEquals(waterFromDisplay(expected, units).toInt(), saves.last().water_target_ml)
            }
            for (label in listOf("Calorie target (kcal)", "Protein (g)", "Carbs (g)", "Fat (g)")) {
                for (raw in listOf("6.2", "6,2")) {
                    val before = saves.size
                    replace(label, raw); error(label)
                    compose.onNodeWithText("Enter a whole number.").assertExists()
                    compose.onNodeWithText("Save targets").assertIsNotEnabled().tapEvenIfDisabled()
                    compose.runOnIdle { assertEquals(before, saves.size) }
                }
                for (raw in listOf("6", "")) {
                    replace(label, raw)
                    field(label).assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.Error))
                    compose.onNodeWithText("Enter a whole number.").assertDoesNotExist()
                    compose.onNodeWithText("Save targets").assertIsEnabled()
                }
            }
        }
    }
    @Test fun targetsPrefillRoundTripsWithoutExponent() {
        val values = listOf(0.0, 0.0001, 1e-7, 6.2, 1e20, -6.2, -0.0); val scenario = mutableStateOf(0)
        val saves = mutableListOf<NutritionGoalUpdate>()
        compose.renderScreen { key(scenario.value) {
            NutritionTargetsDialog(NutritionGoalOut("mem-1", 2000, 100, 250, 67,
                nutrient_targets = targetKeys.associateWith { values[scenario.value] }), "GB", "micros",
                onDismiss = {}, onSave = { saves += it })
        } }
        values.forEachIndexed { index, value ->
            if (index > 0) compose.runOnIdle { scenario.value = index }
            targetKeys.forEach { field("${NUTRIENT_LABELS[it]} daily target").performScrollTo().assertTextContains(formatDecimalInput(value)) }
            compose.onNodeWithText("Save targets").performClick(); compose.waitUntilShowing(10_000) { saves.size == index + 1 }
            // Preserve the sign of zero, just like the formatter/parser twins.
            assertEquals(targetKeys.associateWith { value }, saves.last().nutrient_targets)
            targetKeys.forEach { assertEquals(value.toRawBits(), saves.last().nutrient_targets!![it]!!.toRawBits()) }
        }
    }

    // DECIMAL_FORM_CASE D13.quantity
    // DECIMAL_FORM_CASE D13.nutrients
    @Test fun estimatePrefillRoundTripsTinyLargeAndAllowedNegativeValues() {
        val values = listOf(0.0001, 1e-7, 6.2, 1e20, -6.2, -0.0); val scenario = mutableStateOf(0)
        var completed = 0; val repo = api.repository()
        compose.renderScreen { key(scenario.value) { ScreenColumn("Estimate") {
            EstimateTab(repo, FAMILY_ID, "mem-1", "2026-10-01", "breakfast", null, false, null, {}, {}, { completed++ })
        } } }
        values.forEachIndexed { index, value ->
            val response = Gson().toJson(mapOf("items" to listOf(mapOf("name" to "Synthetic oats", "raw_text" to "oats",
                "quantity" to value, "serving_unit" to "g", "source" to "text_estimate", "confidence" to 0.8,
                "nutrients" to allKeys.associateWith { value }))))
            api.onMethod("$base/food-estimate", "POST", response)
            if (index > 0) compose.runOnIdle { scenario.value = index }
            replace("Describe your meal", "Synthetic oats")
            compose.onNode(hasText("Estimate", substring = false) and hasClickAction()).performScrollTo().performClick()
            compose.awaitText("Amount")
            compose.onNodeWithText("Protein, carbs, fat…").performScrollTo().performClick()
            (listOf("Amount") + MACRO_KEYS.map(::label)).forEach {
                field(it).performScrollTo().assertTextContains(formatDecimalInput(value))
            }
            compose.onNodeWithText("Save 1 item(s)").performScrollTo().performClick()
            compose.waitUntilShowing(10_000) { completed == index + 1 }
            val row = body("food-entries/batch")["entries"].asJsonArray[0].asJsonObject
            assertEquals(value, row["quantity"].asDouble, 0.0)
            allKeys.forEach { assertEquals(value, row["nutrients"].asJsonObject[it].asDouble, 0.0) }
        }
    }
    @Test fun estimatePrefillRoundTripsWithoutExponentAndEveryEditableNumberReachesTheRealSave() {
        val values = allKeys.associateWith { 1e-7 }
        val response = Gson().toJson(mapOf("items" to listOf(mapOf("name" to "Synthetic oats", "raw_text" to "oats",
            "quantity" to 1e-7, "serving_unit" to "g", "source" to "text_estimate", "confidence" to 0.8, "nutrients" to values))))
        api.onMethod("$base/food-estimate", "POST", response)
        var completed = 0; val repo = api.repository()
        compose.renderScreen { ScreenColumn("Estimate") {
            EstimateTab(repo, FAMILY_ID, "mem-1", "2026-10-01", "breakfast", null, false, null, {}, {}, { completed++ })
        } }
        replace("Describe your meal", "Synthetic oats")
        compose.onNode(hasText("Estimate", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Amount"); field("Amount").assertTextContains("0.0000001")
        compose.onNodeWithText("Save 1 item(s)").performScrollTo().performClick(); compose.waitUntilShowing(10_000) { completed == 1 }
        val first = body("food-entries/batch")["entries"].asJsonArray[0].asJsonObject
        assertEquals(1e-7, first["quantity"].asDouble, 0.0)
        allKeys.forEach { assertEquals(1e-7, first["nutrients"].asJsonObject[it].asDouble, 0.0) }
        compose.onNodeWithText("Protein, carbs, fat…").performScrollTo().performClick()
        for (label in listOf("Amount") + MACRO_KEYS.map(::label)) {
            for (raw in invalid) {
                replace(label, raw); error(label); compose.onNodeWithText("Save 1 item(s)").assertIsNotEnabled()
                assertEquals(completed, count("food-entries/batch"))
            }
            for ((raw, expected) in valid) {
                replace(label, raw); val before = completed
                compose.onNodeWithText("Save 1 item(s)").performScrollTo().performClick(); compose.waitUntilShowing(10_000) { completed == before + 1 }
                val row = body("food-entries/batch")["entries"].asJsonArray[0].asJsonObject
                if (label == "Amount") assertEquals(expected, row["quantity"].asDouble, 0.0)
                else assertEquals(expected, row["nutrients"].asJsonObject[MACRO_KEYS.single { this.label(it) == label }].asDouble, 0.0)
                MICRO_KEYS.forEach { assertEquals(1e-7, row["nutrients"].asJsonObject[it].asDouble, 0.0) }
            }
        }
    }

    // DECIMAL_FORM_CASE D15.water
    @Test fun waterCommaAndDotReachTheRealSaveAndMalformedNonblankBlocksTheRealSave() {
        val imperial = mutableStateOf(false); val values = mutableListOf<Double>()
        compose.renderScreen { key(imperial.value) { ScreenColumn("Water test") {
            WaterCard(rememberNutritionInlineWrite("decimal"), emptyList(), "2026-10-01", imperial.value,
                true, 2000.0, { values += it }, {})
        } } }
        for (units in listOf(false, true)) {
            if (units) compose.runOnIdle { imperial.value = true }
            compose.onNodeWithText("Custom", substring = false).performScrollTo().performClick()
            for (raw in invalid + listOf("", "0", "-1")) {
                replace(waterUnit(units), raw); compose.onNodeWithContentDescription("Add custom water").assertIsNotEnabled()
            }
            for ((raw, expected) in valid) {
                replace(waterUnit(units), raw); hint(waterUnit(units)); val before = values.size
                compose.onNodeWithContentDescription("Add custom water").performScrollTo().performClick()
                compose.runOnIdle { assertEquals(before + 1, values.size); assertEquals(waterFromDisplay(expected, units), values.last(), 0.0) }
            }
        }
    }
}
