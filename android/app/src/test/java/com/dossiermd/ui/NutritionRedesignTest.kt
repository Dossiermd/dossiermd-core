package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.design.HubSubTabs
import com.dossiermd.ui.design.SCREEN_HEADER_TAG
import com.dossiermd.ui.design.SubTab
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class NutritionRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("families/$FAMILY_ID/nutrition-goal", """{
            "member_id":"mem-1","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}
        }""")
        api.on("families/$FAMILY_ID/food-entries", """[
            {"id":"f1","member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Porridge with blueberries","quantity":1,"serving_unit":"bowl","source":"catalog","nutrients":{"calories":350,"protein_g":16,"carbs_g":54,"fat_g":10}},
            {"id":"f2","member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Greek yoghurt","quantity":150,"serving_unit":"g","source":"catalog","nutrients":{"calories":150,"protein_g":15,"carbs_g":8,"fat_g":6}},
            {"id":"f3","member_id":"mem-1","logged_on":"2026-08-30","meal":"lunch","name":"Salmon and rice","quantity":1,"serving_unit":"plate","source":"manual","nutrients":{"calories":620,"protein_g":40,"carbs_g":65,"fat_g":24}},
            {"id":"f4","member_id":"mem-1","logged_on":"2026-08-30","meal":"snack","name":"Fruit and nuts","quantity":1,"serving_unit":"serving","source":"manual","nutrients":{"calories":300,"protein_g":7,"carbs_g":39,"fat_g":9}}
        ]""")
        api.on("families/$FAMILY_ID/measurements", canonicalReadingsJson("""[
            {"id":"w1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":1450,"measured_at":"2026-08-30T12:00:00Z"},
            {"id":"energy1","member_id":"mem-1","metric_type":"other","custom_metric":"calories_burned","unit":"kcal","value":1800,"measured_at":"2026-08-30T18:00:00Z"}
        ]"""))
    }
    @After fun teardown() = api.stop()

    /** The day's own Targets foot row — NOT `NutrientsCard`'s own "Targets" button, which comes
     *  first in document order (the row moved to the foot, after
     *  `NutrientsCard`). Its subtitle carries "kcal" once the goal read lands; the other button
     *  never does. The goal read is a separate request from whatever `render()` already awaited
     *  (which shares a DEFAULT with it, so is not proof it landed) — wait for it here. */
    private fun targetsRow(): SemanticsNodeInteraction {
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasText("Targets") and hasClickAction() and hasText("kcal", substring = true))
                .fetchSemanticsNodes().isNotEmpty()
        }
        return compose.onNode(hasText("Targets") and hasClickAction() and hasText("kcal", substring = true))
    }

    @Test fun `nutrition phone summary and water`() {
        render("screen-nutrition")
        compose.shows("1,420 / 2,000 kcal")
        compose.shows("580")
        // The tracker template's header: a serif title, not a second
        // breadcrumb-only band — Nutrition is on it.
        compose.onNodeWithText("Nutrition", substring = false).assertIsDisplayed()
        // TalkBack heading navigation: `ScreenHeader`'s title carries
        // the heading semantics property.
        compose.onNode(
            hasText("Nutrition", substring = false) and
                SemanticsMatcher("is heading") { it.config.contains(SemanticsProperties.Heading) },
        ).assertExists()
        // The eyebrow is drawn in capitals but announced as written.
        compose.onNodeWithText("Track · Nutrition", substring = false).assertIsDisplayed()
        // Both moved into the body, Targets at the FOOT after `NutrientsCard`
        // — off the first screenful now, so scroll first. The row is read-honest: a successful
        // goal read states the real figures, not a placeholder.
        targetsRow().performScrollTo().assertIsDisplayed().assertIsEnabled()
        targetsRow().assert(hasText("2,000 kcal · water 2 L", substring = true))
        compose.onNodeWithText("Meal slots").performScrollTo().assertIsDisplayed().assertIsEnabled()
        // The header now holds only the Today/Trends hub pills — the day
        // stepper and Targets/Meals moved into the body. A positive anchor first, so these
        // negative checks cannot vacuously pass on a header with no tag at all.
        compose.onNode(hasText("Today") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertExists()
        compose.onNode(hasText("‹ Prev") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertDoesNotExist()
        compose.onNode(hasText("Targets") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertDoesNotExist()
        compose.onNode(hasText("Meal slots") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertDoesNotExist()
        compose.onNodeWithText("Custom", substring = false).performScrollTo()
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`).
        val water = compose.onNodeWithText("Water", substring = false).fetchSemanticsNode().boundsInRoot
        val custom = compose.onNodeWithText("Custom", substring = false).fetchSemanticsNode().boundsInRoot
        org.junit.Assert.assertTrue("Secondary water action shares heading row", custom.top < water.bottom && custom.bottom > water.top)
        compose.shows("Porridge with blueberries")
        compose.onNodeWithText("Custom", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("ml", substring = false).assertExists()
    }
    // The Targets foot row is read-honest — a
    // failed goal read must say so, never invent the default figures.
    @Test fun `targets row states a failed goal read honestly, never inventing figures`() {
        api.on("families/$FAMILY_ID/nutrition-goal", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 900) {
            NutritionScreen(vm, testSession(onboarding = mapOf("nutrition" to "done")), currentDay = "2026-08-30")
        }
        compose.awaitText("Porridge with blueberries")
        // The goal read is a separate request from the food entries above — wait for its own
        // failure text rather than assuming it has already landed.
        compose.awaitText("Couldn't load targets")
        // A read that lands after the scroll can push the row off screen again.
        compose.settleFakeApi()
        // It opens nothing either: an editor seeded from an unread goal would save over it.
        compose.onNodeWithText("Couldn't load targets")
            .performScrollTo().assertIsDisplayed().assertHasNoClickAction()
    }

    @Test fun `nutrition dark phone`() = render("screen-nutrition-dark", ThemeMode.DARK)
    @Test fun `nutrition enlarged phone`() {
        render("screen-nutrition-large-text", fontScale = 2f)
        compose.onNodeWithText("Greek yoghurt", substring = false).performScrollTo()
        compose.capture("screen-nutrition-large-text-meals")
        compose.onNodeWithContentDescription("Add to Breakfast").assertIsDisplayed()
    }

    @Test fun `nutrition retains synced calorie balance`() {
        render(null)
        // Expenditure loads independently of the food/goal and WaterCard queries.
        compose.awaitText("-380")
        compose.onNodeWithText("-380", substring = false).performScrollTo()
        compose.shows("Expended")
        compose.shows("Net (kcal)")
        compose.capture("screen-nutrition-balance")
    }

    @Test fun mixed_energy_discloses_rejected_originals_with_the_saved_balance() {
        api.on("families/$FAMILY_ID/measurements", """[
            {"id":"w1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":1450,"measured_at":"2026-08-30T12:00:00Z","canonical_status":"custom","canonical_version":1},
            {"id":"valid","member_id":"mem-1","metric_type":"calories_burned","unit":"kcal","value":100,"measured_at":"2026-08-30T18:00:00Z","canonical_value":100,"canonical_unit":"kcal","canonical_status":"ready","canonical_version":1},
            {"id":"custom","member_id":"mem-1","metric_type":"other","custom_metric":"calories_burned","unit":"kJ","value":400,"measured_at":"2026-08-30T18:01:00Z","canonical_status":"custom","canonical_version":1}
        ]""")
        render(null)
        compose.awaitText("1 excluded from kcal calculations — other units or readings need review.")
        compose.onNodeWithText("1 excluded from kcal calculations — other units or readings need review.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Expended", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("100", substring = false).assertExists()
        compose.onNodeWithText("+1,320", substring = false).assertExists()
    }

    private fun render(name: String?, theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 900, theme = theme, fontScale = fontScale,
            below = {
                HubSubTabs(
                    activeHubChildren("nutrition") { true }.map { SubTab(it.label, it.route) },
                    selected = "nutrition", onSelect = {},
                )
            },
        ) {
            NutritionScreen(vm, testSession(onboarding = mapOf("nutrition" to "done")), currentDay = "2026-08-30")
        }
        compose.awaitText("1,420 / 2,000 kcal")
        compose.awaitText("73% of your daily target")
        name?.let { compose.capture(it) }
    }
}
