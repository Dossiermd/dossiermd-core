package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NutritionFormRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val goal = """{"member_id":"mem-1","calorie_target":2100,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{"iron_mg":18},"meals":["breakfast","lunch","dinner","snack"]}"""
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true},{"id":"mem-2","display_name":"Robert"}]""")
        api.on("$base/nutrition-goal", goal)
        api.on("$base/food-entries", """[{"id":"f1","member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Porridge","quantity":1,"source":"manual","nutrients":{"calories":350}}]""")
        api.on("$base/usage", """{"nutrition_units":"metric"}""")
        api.on("$base/measurements", "[]")
        api.on("$base/meal-presets", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun open(scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(fontScale = scale, theme = if (scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            NutritionScreen(vm, testSession(), currentDay = "2026-08-30")
        }
        compose.awaitText("Porridge")
        compose.awaitNoLoader()
        // Settle the independent reads before scrolling: targets alter the summary's height,
        // and the saved-meal placeholder must not reflow underneath an already open dialog.
        targetsRow().assertExists()
        compose.awaitText("No saved meals yet")
    }
    private fun writes(method: String, endpoint: String) = api.requestBodies.filter { it.first == method && it.second == "$base/$endpoint" }
    private fun same(method: String, endpoint: String) {
        val rows = writes(method, endpoint)
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
    }
    private fun awaitClosed(title: String) = compose.waitUntil(10_000) {
        compose.onAllNodes(hasText(title, substring = false) and hasAnyAncestor(isDialog())).fetchSemanticsNodes().isEmpty()
    }
    /** The day's own Targets foot row — NOT `NutrientsCard`'s own "Targets" button, which now
     *  comes first in document order (the row moved to the foot, after
     *  `NutrientsCard`). Its subtitle carries "kcal" once the goal read lands; the other button
     *  never does. The goal read is a separate request from whatever `open()` already awaited, so
     *  wait for it here rather than assume it has landed. */
    private fun targetsRow(): SemanticsNodeInteraction {
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasText("Targets") and hasClickAction() and hasText("kcal", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        return compose.onNode(hasText("Targets") and hasClickAction() and hasText("kcal", substring = true))
    }

    @Test fun targetsFailureRetainsDraftAndDoesNotMarkOnboardingDone() {
        api.onMethod("$base/nutrition-goal", "PUT", "{}", 503)
        open(2f)
        // Targets moved into the body, at the foot — scroll to it before tapping.
        targetsRow().performScrollTo().performClick()
        val micronutrientLayout = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText("Micro-\nnutrients").fetchSemanticsNode()
            .config[SemanticsActions.GetTextLayoutResult].action!!(micronutrientLayout)
        Assert.assertEquals("The 2× tab label must use its intentional hyphenated break", 2, micronutrientLayout.single().lineCount)
        compose.onNodeWithContentDescription("Micronutrients").assertIsDisplayed()
        compose.onNodeWithText("Calorie target (kcal)").performTextReplacement("2300")
        compose.onNodeWithText("Save targets").performClick()
        compose.awaitText("Couldn't save nutrition targets.")
        compose.onNode(hasText("Calorie target (kcal)") and hasSetTextAction()).assert(hasText("2300"))
        Assert.assertTrue(api.requestBodies.none { it.first == "PATCH" && it.second == "me" })
        compose.captureDialog("nutrition-target-save-failed-large", nodeOnly = true)
        api.onMethod("$base/nutrition-goal", "PUT", goal, 200, 1200)
        compose.onNodeWithText("Save targets").performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        awaitClosed("Daily nutrition targets")
        same("PUT", "nutrition-goal")
        Assert.assertEquals(2300, JsonParser.parseString(writes("PUT", "nutrition-goal").last().third).asJsonObject["calorie_target"].asInt)
    }

    @Test fun mealSlotFailureKeepsNamesAndUnrelatedTargets() {
        api.onMethod("$base/nutrition-goal", "PUT", "{}", 503)
        open(2f)
        // Meals moved into the body — scroll to it before tapping.
        compose.onNodeWithText("Meal slots", substring = false).performScrollTo().performClick()
        compose.onNode(hasText("breakfast", substring = false) and hasSetTextAction()).performTextReplacement("Morning feed")
        compose.onNode(hasText("Save", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Couldn't save meal slots.")
        compose.onNodeWithText("Morning feed", substring = false).assertExists()
        compose.captureDialog("nutrition-meal-slots-save-failed-large", nodeOnly = true)
        api.onMethod("$base/nutrition-goal", "PUT", goal, 200, 1200)
        compose.onNode(hasText("Save", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        awaitClosed("Meals")
        same("PUT", "nutrition-goal")
        val body = JsonParser.parseString(writes("PUT", "nutrition-goal").last().third).asJsonObject
        Assert.assertEquals("Morning feed", body["meals"].asJsonArray[0].asString)
        Assert.assertEquals(2100, body["calorie_target"].asInt)
        Assert.assertEquals(18, body["nutrient_targets"].asJsonObject["iron_mg"].asInt)
    }

    @Test fun savedMealCreationFailureKeepsNameMacrosAndExactRequest() {
        api.onMethod("$base/meal-presets", "POST", "{}", 503)
        open()
        compose.onNodeWithText("New saved meal").performScrollTo().performClick()
        compose.onNodeWithText("Name", substring = false).performTextInput("Usual lunch")
        compose.onNodeWithText("Calories (kcal)").performTextInput("450")
        compose.onNode(hasText("Save", substring = false) and hasAnyAncestor(isDialog())).performClick()
        // The create is a keyed attempt, so a 5xx is an unknown outcome; the form locks
        // and Retry resends the frozen attempt.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Usual lunch", substring = false).assertExists()
        api.onMethod("$base/meal-presets", "POST", """{"id":"p1","name":"Usual lunch","meal":"breakfast","nutrients":{"calories":450}}""", 200, 1200)
        compose.onNode(hasText("Retry", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        awaitClosed("New saved meal")
        same("POST", "meal-presets")
        val body = JsonParser.parseString(writes("POST", "meal-presets").last().third).asJsonObject
        Assert.assertEquals("Usual lunch", body["name"].asString)
        Assert.assertEquals(450.0, body["nutrients"].asJsonObject["calories"].asDouble, 0.0)
    }

    @Test fun sharedNutrientCardTargetsAlsoRetainFailedSave() {
        api.onMethod("$base/nutrition-goal", "PUT", "{}", 503)
        val repo = api.repository()
        compose.renderScreen {
            ScreenColumn("Nutrients") { NutrientsCard(repo, FAMILY_ID, "mem-1", "US", "2026-08-30", "metric", view = "list") }
        }
        // The card draws nothing — its Targets button included — until its food and supplement
        // reads land, and an idle composition does not mean they have. The button then waits for
        // the saved goal.
        compose.waitUntil(20_000) { compose.onAllNodes(hasText("Targets", substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Targets", substring = false).performClick()
        compose.onNodeWithText("Calories & macros").performClick()
        compose.onNodeWithText("Calorie target (kcal)").performTextReplacement("2250")
        compose.onNodeWithText("Save targets").performClick()
        compose.awaitText("Couldn't save nutrition targets.")
        compose.onNode(hasText("Calorie target (kcal)") and hasSetTextAction()).assert(hasText("2250"))
        api.onMethod("$base/nutrition-goal", "PUT", goal, 200)
        compose.onNodeWithText("Save targets").performClick()
        awaitClosed("Daily nutrition targets")
        same("PUT", "nutrition-goal")
    }

    @Test fun switchingPersonDropsPreviousPersonsOpenTargetDraft() {
        val selected = mutableStateOf("mem-1")
        val vm = testViewModel(api.repository())
        compose.renderScreen { NutritionScreen(vm, testSession(), preselectMemberId = selected.value, currentDay = "2026-08-30") }
        compose.awaitText("Porridge")
        // Targets moved into the body, at the foot — scroll to it before tapping.
        targetsRow().performScrollTo().performClick()
        compose.onNodeWithText("Calorie target (kcal)").performTextReplacement("2999")
        compose.runOnIdle { selected.value = "mem-2" }
        awaitClosed("Daily nutrition targets")
        Assert.assertTrue(writes("PUT", "nutrition-goal").isEmpty())
    }
}
