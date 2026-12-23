package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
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
class NutritionWaterPresetParityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val water = """{"id":"w1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":200,"measured_at":"2026-08-30T08:00:00Z","source":"manual"}"""
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"protein_g":0,"carbs_g":0,"fat_g":0,"water_target_ml":2000,"nutrient_targets":{}}""")
        api.on("$base/usage", """{"nutrition_units":"metric"}""")
        api.on("$base/measurements", canonicalReadingsJson("[$water]"))
        api.on("$base/food-entries", "[]")
        api.on("$base/meal-presets", "[]")
        api.onMethod("$base/measurements", "POST", water)
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun open(scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(fontScale = scale, theme = if(scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            NutritionScreen(vm, testSession(onboarding = mapOf("welcome" to "done", "nutrition" to "done")),
                currentDay = "2026-08-30")
        }
        compose.awaitText("10% of your daily target")
    }
    @Test fun fourReferenceAmountsWriteTheirExactCapturedVolumeAndDate() {
        open()
        compose.onNodeWithText("250 ml", substring = false).performScrollTo()
        val first = compose.onNodeWithText("250 ml", substring = false).getUnclippedBoundsInRoot()
        val last = compose.onNodeWithText("1 L", substring = false).getUnclippedBoundsInRoot()
        Assert.assertEquals(first.top.value, last.top.value, 1f)
        compose.capture("nutrition-water-reference-presets")
        listOf("250 ml" to 250.0, "500 ml" to 500.0, "750 ml" to 750.0, "1 L" to 1000.0).forEachIndexed { index, (label, amount) ->
            // The previous preset's write settles (and its re-read lands) before the next one is offered.
            compose.waitUntilShowing(10_000) { compose.onAllNodes(hasText(label, substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText(label, substring = false).performScrollTo().assertIsEnabled().performClick()
            compose.waitUntil(5000) { api.requestBodies.count { it.first == "POST" && it.second == "$base/measurements" } == index + 1 }
            compose.awaitText("Water saved.")
            val body = JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
            Assert.assertEquals(amount, body["value"].asDouble, 0.0)
            Assert.assertEquals("ml", body["unit"].asString)
            Assert.assertEquals("hydration", body["custom_metric"].asString)
            Assert.assertEquals("mem-1", body["member_id"].asString)
            Assert.assertEquals("2026-08-30T12:00:00Z", body["measured_at"].asString)
        }
        // Other surfaces retain their established defaults; only the screen was reskinned.
        Assert.assertEquals(listOf(200.0, 330.0, 500.0), waterQuickAdds(false).map { it.second })
    }
    @Test fun doubleTextReflowsPresetsAndKeepsCustomAndUndoInsideViewport() {
        open(2f)
        compose.onNodeWithText("250 ml", substring = false).performScrollTo()
        val top = compose.onNodeWithText("250 ml", substring = false).getUnclippedBoundsInRoot()
        val bottom = compose.onNodeWithText("750 ml", substring = false).getUnclippedBoundsInRoot()
        Assert.assertTrue("Presets reflow into two rows at 2×", bottom.top >= top.bottom)
        listOf("250 ml", "500 ml", "750 ml", "1 L", "Custom", "Undo").forEach { label ->
            val node = compose.onNodeWithText(label, substring = false).performScrollTo().assertIsDisplayed()
            val bounds = node.getUnclippedBoundsInRoot()
            Assert.assertTrue("$label stays within the phone width", bounds.left.value >= 0 && bounds.right.value <= 412)
        }
        compose.capture("nutrition-water-reference-presets-large")
        compose.onNodeWithText("Custom", substring = false).performClick()
        compose.onNodeWithContentDescription("Add custom water").performScrollTo().assertIsDisplayed()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
}
