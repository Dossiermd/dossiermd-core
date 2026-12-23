package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The bottom-bar "＋ → Food" used to open the food logger straight onto `addMeal = "snack"`
 * with no way to change it — the food logger was rebuilt onto `FullPageForm` (fixing the
 * offline/AlertDialog bugs `NutritionFoodLoggingTest` pins) but the meal-selection gap survived
 * that rebuild, so quick-logging breakfast or lunch from the primary entry point silently
 * misfiled it. This pins that the quick-add path now shows a meal picker (unlike the meal card's
 * own "Add", which stays locked to the meal it was tapped from) and that the picked meal is what
 * actually gets logged.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NutritionQuickAddMealPickerTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val session = testSession(onboarding = mapOf("welcome" to "done", "nutrition" to "done"))
    private val catalogItem =
        """{"id":"c1","name":"Porridge","brand":"Oatly","serving_qty":40,"serving_unit":"g","calories":150,"protein_g":5,"carbs_g":27,"fat_g":3}"""

    @Before fun setup() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"water_target_ml":2000,"nutrient_targets":{}}""")
        api.on("$base/food-entries", "[]")
        api.on("$base/usage", """{"nutrition_units":"metric"}""")
        api.on("$base/measurements", "[]")
        api.on("$base/meal-presets", "[]")
        api.on("$base/food-catalog", "[$catalogItem]")
        api.onMethod(
            "$base/food-entries",
            "POST",
            """{"id":"f9","member_id":"mem-1","logged_on":"2026-08-30","meal":"lunch","name":"Porridge","quantity":1,"serving_unit":"serving","source":"catalog","nutrients":{"calories":150}}""",
        )
    }

    @After fun cleanup() {
        OfflineState.markOnline()
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
    }

    private fun posts() = api.requestBodies.filter { it.first == "POST" && it.second == "$base/food-entries" }

    @Test fun `quick-add opens the food logger with a meal picker, not locked to Snack`() {
        PendingAdd.target = "food"
        compose.renderScreen { NutritionScreen(testViewModel(api.repository()), session, currentDay = "2026-08-30") }
        compose.awaitText("Log food")

        // Unlike a meal card's own "Add" (locked, no picker), quick-add shows every meal slot.
        compose.onNode(hasText("Breakfast", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .assertExists()
        compose.onNode(hasText("Lunch", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .assertExists()
        compose.onNode(hasText("Dinner", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .assertExists()
    }

    @Test fun `picking a meal in the quick-add picker logs the food under that meal, not Snack`() {
        PendingAdd.target = "food"
        compose.renderScreen { NutritionScreen(testViewModel(api.repository()), session, currentDay = "2026-08-30") }
        compose.awaitText("Log food")

        compose.onNode(hasText("Lunch", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performClick()

        compose.onNode(hasText("Search foods", substring = false) and hasSetTextAction() and hasAnyAncestor(isDialog()))
            .performTextInput("porridge")
        compose.awaitText("Oatly")
        compose.onNode(hasText("Porridge", substring = false) and hasClickAction()).performClick()
        compose.awaitText("kcal total")

        compose.onNode(hasText("Add to Lunch", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performClick()
        compose.waitUntil(10_000) { posts().isNotEmpty() }

        val body = JsonParser.parseString(posts().single().third).asJsonObject
        Assert.assertEquals("lunch", body["meal"].asString)
    }

    // --- guessMealForHour (pure logic; no compose/network) --------------------------------

    private val allMeals = listOf("breakfast", "lunch", "dinner", "snack")

    @Test fun `guessMealForHour picks breakfast, lunch, dinner and snack at their boundaries`() {
        Assert.assertEquals("breakfast", guessMealForHour(4, allMeals))
        Assert.assertEquals("breakfast", guessMealForHour(10, allMeals))
        Assert.assertEquals("lunch", guessMealForHour(11, allMeals))
        Assert.assertEquals("lunch", guessMealForHour(15, allMeals))
        Assert.assertEquals("dinner", guessMealForHour(16, allMeals))
        Assert.assertEquals("dinner", guessMealForHour(21, allMeals))
        Assert.assertEquals("snack", guessMealForHour(22, allMeals))
        Assert.assertEquals("snack", guessMealForHour(3, allMeals))
    }

    @Test fun `guessMealForHour falls back to the person's first slot when the guess isn't one of them`() {
        // A person who removed "Snack" from their configured meals must not be handed a meal
        // they don't have (e.g. at 23:00 the raw guess is "snack").
        Assert.assertEquals("breakfast", guessMealForHour(23, listOf("breakfast", "lunch", "dinner")))
    }
}
