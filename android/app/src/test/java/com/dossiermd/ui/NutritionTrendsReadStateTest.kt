package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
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
 * Nutrition trends must not typeset a loading or failed read as an empty diary.
 *
 * The screen derived its summary from `entries?.getOrNull().orEmpty()`, so a read still in flight —
 * every person switch since the reads were keyed on the person — or one that failed drew
 * "Nothing logged yet" and "Logged 0 of 7 days", and a failed goal read silently drew the DRI
 * defaults as if they were the person's own targets.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class NutritionTrendsReadStateTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val food = """[{"id":"food-30","member_id":"mem-1","logged_on":"2026-08-30","meal":"lunch","name":"Logged meal","quantity":1,"serving_unit":"plate","source":"catalog","nutrients":{"calories":1600,"protein_g":92,"carbs_g":210,"fat_g":58}}]"""

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}}""")
        api.on("$base/food-entries", food)
        api.on("$base/measurements", "[]")
    }

    @After fun teardown() {
        api.stop()
        OfflineState.markOnline()
    }

    @Test fun `a failed food read is not an empty diary and offers a retry`() {
        api.on("$base/food-entries", "{}", 503)
        render()
        compose.awaitText("Couldn't load your nutrition history")
        compose.onNodeWithText("Nothing logged yet").assertDoesNotExist()
        compose.onNodeWithText("Logged 0 of", substring = true).assertDoesNotExist()

        api.on("$base/food-entries", food)
        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()
        compose.awaitText("Logged 1 of 7 days")
    }

    @Test fun `a stalled read never says nothing was logged`() {
        api.on("$base/food-entries", food, bodyDelayMs = 4_000)
        render()
        compose.waitUntil(10_000) { api.requestUrls.any { it.contains("/food-entries?") } }
        val until = System.currentTimeMillis() + 2_000
        compose.waitUntil(12_000) {
            Assert.assertEquals(0, compose.countOf("Logged 0 of"))
            Assert.assertEquals(0, compose.countOf("Nothing logged yet"))
            System.currentTimeMillis() >= until
        }
        compose.awaitText("Logged 1 of 7 days")
    }

    // `load` keeps the last SUCCESSFUL value while a re-keyed read is in flight, so a window change
    // used to score the new window from the old window's rows: an empty 7-day read followed by a
    // slow 30-day read said "Logged 0 of 30 days" before the 30-day diary was ever read.
    @Test fun `a window change while the new read is in flight never says nothing was logged`() {
        api.on("$base/food-entries", "[]")
        render()
        compose.awaitText("Logged 0 of 7 days")

        api.on("$base/food-entries", food, bodyDelayMs = 4_000)
        // The window is now the `RangeMenu` pill in the chart card, not a header chip.
        compose.onNodeWithContentDescription("Time range, 7 days. Change").performClick()
        compose.onNodeWithText("30 days", substring = false).performClick()
        // Settles the popup's dismissal before polling requests below.
        compose.onNodeWithContentDescription("Time range, 30 days. Change").assertExists()
        compose.waitUntil(10_000) { api.requestUrls.any { it.contains("/food-entries?") && it.contains("2026-08-01") } }
        val until = System.currentTimeMillis() + 2_000
        compose.waitUntil(12_000) {
            Assert.assertEquals(0, compose.countOf("Logged 0 of"))
            Assert.assertEquals(0, compose.countOf("Nothing logged yet"))
            System.currentTimeMillis() >= until
        }
        compose.awaitText("Logged 1 of 30 days")
    }

    // A pending goal read is not the person's targets: the calorie-target count is withheld until
    // it settles rather than scored against the DRI defaults and then silently changed.
    @Test fun `a pending goal read does not score days against the defaults`() {
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":1500,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}}""", bodyDelayMs = 4_000)
        render()
        compose.awaitText("Logged 1 of 7 days")
        Assert.assertEquals(0, compose.countOf("within calorie target"))
        compose.awaitText("Logged 1 of 7 days · 1 within calorie target")
    }

    @Test fun `a failed goal read says the targets are defaults`() {
        api.on("$base/nutrition-goal", "{}", 503)
        render()
        compose.awaitText("Logged 1 of 7 days")
        compose.awaitText("Couldn't load your targets — showing the recommended defaults.")
    }

    private fun render() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 900) {
            NutritionTrendsScreen(vm, testSession(onboarding = mapOf("nutrition" to "done")), currentDay = "2026-08-30")
        }
    }
}
