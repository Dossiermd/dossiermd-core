package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.HubSubTabs
import com.dossiermd.ui.design.SCREEN_HEADER_TAG
import com.dossiermd.ui.design.SubTab
import com.dossiermd.ui.theme.ThemeMode
import okhttp3.HttpUrl.Companion.toHttpUrl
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
class NutritionTrendsRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var logFood = 0
    private val previousZone = DateFormatPrefs.timeZone

    @Before fun setup() {
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("families/$FAMILY_ID/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}}""")
        val food = listOf(20 to 1800, 24 to 1800, 25 to 1950, 26 to 2000, 27 to 2200, 29 to 2500, 30 to 1600)
        api.on("families/$FAMILY_ID/food-entries", food.joinToString(prefix = "[", postfix = "]") { (day, calories) ->
            """{"id":"food-$day","member_id":"mem-1","logged_on":"2026-08-$day","meal":"lunch","name":"Logged meal","quantity":1,"serving_unit":"plate","source":"catalog","nutrients":{"calories":$calories,"protein_g":92,"carbs_g":210,"fat_g":58,"sodium_mg":1500,"potassium_mg":2400}}"""
        })
        val water = listOf(20 to 2000, 24 to 1900, 25 to 2100, 26 to 1200, 27 to 1700, 28 to 900, 29 to 2400, 30 to 1450)
        api.on("families/$FAMILY_ID/measurements", canonicalReadingsJson(water.joinToString(prefix = "[", postfix = "]") { (day, ml) ->
            """{"id":"water-$day","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":$ml,"measured_at":"2026-08-${day}T12:00:00Z"}"""
        }))
    }
    @After fun teardown() { api.stop(); DateFormatPrefs.timeZone = previousZone }

    @Test fun `each nutrient has a row that opens its own chart`() {
        render("screen-nutrition-trends")
        compose.shows("Aug 24 – Aug 30")
        compose.shows("2,008 kcal")
        // Calories open by itself, and its chart says each day and which met the target.
        compose.onNodeWithContentDescription("Calories (kcal).", substring = true)
            .assert(hasContentDescription("08/24/2026: 1,800 kcal, on target, 08/25/2026: 1,950 kcal, on target", substring = true))
            .assert(hasContentDescription("08/29/2026: 2,500 kcal, 08/30/2026: 1,600 kcal.", substring = true))
        // The unlogged day is a gap, never a zero.
        compose.onNodeWithContentDescription("08/28/2026: 0 kcal", substring = true).assertDoesNotExist()

        compose.onNodeWithText("Protein", substring = false).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Protein (g).", substring = true).assertExists()
        compose.onNodeWithContentDescription("Calories (kcal).", substring = true).assertDoesNotExist()
        // A second tap closes it.
        compose.onNodeWithText("Protein", substring = false).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Protein (g).", substring = true).assertDoesNotExist()
    }

    @Test fun `another nutrient is searched for and gets a row of its own`() {
        render(null)
        compose.onNodeWithText("Other nutrients", substring = false).performScrollTo().performClick()
        compose.awaitText("1,500 mg average")
        compose.capture("screen-nutrition-trends-other-nutrients")
        compose.onNodeWithText("Sodium", substring = false).performClick()
        compose.awaitText("Limit 2,000 mg")
        compose.onNodeWithContentDescription("Sodium (mg).", substring = true).assertExists()
    }

    @Test fun `a newly picked nutrient does not open on the last ones zoom`() {
        fun pick(name: String) {
            compose.onNodeWithText("Other nutrients", substring = false).performScrollTo().performClick()
            compose.awaitText("1,500 mg average")
            compose.onNodeWithText(name, substring = false).performClick()
        }
        render(null)
        pick("Sodium")
        compose.onNodeWithContentDescription("Sodium (mg).", substring = true).performScrollTo().performTouchInput {
            down(0, percentOffset(0.32f, 0.5f))
            down(1, percentOffset(0.68f, 0.5f))
            updatePointerTo(0, percentOffset(0.20f, 0.5f))
            updatePointerTo(1, percentOffset(0.80f, 0.5f))
            move()
            up(1)
            up(0)
        }
        compose.awaitText("Reset zoom")
        pick("Potassium")
        compose.onNodeWithContentDescription("Potassium (mg).", substring = true).assertExists()
        compose.onNodeWithText("Reset zoom", substring = false).assertDoesNotExist()
    }

    /** A nutrient no logged food names is not one the person ate none of. */
    @Test fun `a nutrient the food does not list is not charted as zero`() {
        render(null)
        compose.onNodeWithText("Other nutrients", substring = false).performScrollTo().performClick()
        compose.awaitText("1,500 mg average")
        compose.onNodeWithText("Vitamin D", substring = false).performScrollTo().performClick()
        compose.awaitText(UNLISTED_NUTRIENT)
        compose.onNodeWithContentDescription("Vitamin D (IU).", substring = true).assertDoesNotExist()
        compose.onNodeWithText("0 IU", substring = false).assertDoesNotExist()
    }

    @Test fun `nothing logged is one card with a way to start and keeps the water`() {
        api.on("families/$FAMILY_ID/food-entries", "[]")
        render("screen-nutrition-trends-empty", waitFor = "No food logged in these 7 days")
        compose.onNodeWithText("Calories", substring = false).assertDoesNotExist()
        compose.onNodeWithText("days logged").assertDoesNotExist()
        compose.onNodeWithText("Log food").performClick()
        compose.runOnIdle { org.junit.Assert.assertEquals(1, logFood) }
        compose.onNodeWithText("Water per day").performScrollTo().assertIsDisplayed()
    }

    @Test fun `protein carbs and fat follow the familys food units on the row and the chart`() {
        api.on("families/$FAMILY_ID/usage", """{"nutrition_units":"imperial"}""")
        render(null, water = "56 fl oz on average")
        compose.awaitText("Target 3.5 oz")
        compose.onNodeWithText("Protein", substring = false).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Protein (oz).", substring = true)
            .assert(hasContentDescription("08/24/2026: 3.2 oz, on target", substring = true))
    }

    @Test fun `trends dark phone`() = render("screen-nutrition-trends-dark", ThemeMode.DARK)
    @Test fun `trends enlarged phone and water axes`() {
        render("screen-nutrition-trends-large-text", fontScale = 2f)
        compose.onNodeWithText("Target 2 L", substring = false).performScrollTo()
        compose.capture("screen-nutrition-trends-large-text-water")
    }
    @Test fun `one selected window drives averages consistency and water`() {
        render(null)
        compose.onNodeWithContentDescription("Time range, 7 days. Change").performClick()
        compose.onNodeWithText("14 days", substring = false).performClick()
        compose.awaitText("7 of 14")
        compose.shows("5 of 7")
        compose.shows("1,979 kcal")
        compose.onNodeWithText("1.71 L on average").performScrollTo()
        compose.capture("screen-nutrition-trends-14-days")
    }

    // The header holds at most one row of controls — here the Today/Trends hub
    // pills passed via `below` in the test harness. The old "Window" label + `TimeRangeChips` row
    // is gone; the `RangeMenu` pill is the page's first row instead.
    @Test fun `header holds only the hub pills — the range control sits above the cards`() {
        render(null)
        // A positive anchor first, so the negative checks below cannot vacuously pass on a
        // layout that carries no header tag at all.
        compose.onNode(hasText("Trends") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertExists()
        compose.onNode(hasText("Window") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertDoesNotExist()
        compose.onNode(
            hasContentDescription("Time range, 7 days. Change") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG)),
        ).assertDoesNotExist()
        compose.onNodeWithContentDescription("Time range, 7 days. Change").assertExists()
    }

    @Test fun `custom selector sends displayed dates to both food and hydration reads`() {
        render(null)
        // The account zone is installed once the screen is up (the window follows the ACCOUNT zone, read when the
        // custom range is applied); `render` has already waited for the cold-start restore, which clears it.
        compose.runOnIdle { DateFormatPrefs.timeZone = "Asia/Kathmandu" }
        compose.waitForIdle()
        val pickerDay = todayDate()
        val from = pickerDay.minusDays(14).toString()
        val to = pickerDay.toString()
        // The window is the `RangeMenu` pill at the top of the page; "Custom…"
        // opens a dialog that must be applied, unlike the old inline chip.
        compose.onNodeWithContentDescription("Time range, 7 days. Change").performClick()
        compose.onNodeWithText("Custom…", substring = false).performClick()
        compose.onNodeWithText("Apply", substring = false).performClick()
        compose.waitForIdle()
        // The picker uses its actual account day; the screen's fixture day is deliberately different.
        // Previously these dates were reduced to a span and incorrectly fetched August 16–30.
        compose.waitUntilShowing(10_000) {
            val urls = api.requestUrls.map { it.toHttpUrl() }
            urls.any { it.encodedPath.endsWith("/food-entries") && it.queryParameter("start") == from && it.queryParameter("end") == to } &&
                urls.any {
                    it.encodedPath.endsWith("/measurements") && it.queryParameter("member_id") == "mem-1" &&
                        it.queryParameter("metric_type") == "other" && it.queryParameter("tz") == "Asia/Kathmandu" &&
                        it.queryParameter("start") == "${pickerDay.minusDays(15)}T18:15:00Z" &&
                        it.queryParameter("end") == "${pickerDay}T18:15:00Z"
                }
        }
    }

    private fun render(name: String?, theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f,
        waitFor: String = "6 of 7", water: String = "1.66 L on average") {
        val vm = testViewModel(api.repository())
        // The cold-start restore finds no session and ends in `fallbackToLogin`, which clears
        // DateFormatPrefs. It runs asynchronously, so it can land after a test has installed its own
        // account zone; let it settle first and then (re)install the fixture zone.
        compose.waitForSessionCondition(20_000) { vm.auth == AuthState.LoggedOut }
        DateFormatPrefs.timeZone = "UTC"
        compose.renderScreen(heightDp = 900, theme = theme, fontScale = fontScale,
            below = {
                HubSubTabs(
                    activeHubChildren("nutrition/trends") { true }.map { SubTab(it.label, it.route) },
                    selected = "nutrition/trends", onSelect = {},
                )
            },
        ) {
            NutritionTrendsScreen(vm, testSession(onboarding = mapOf("nutrition" to "done")), currentDay = "2026-08-30", onLogFood = { logFood++ })
        }
        compose.awaitText(waitFor)
        compose.awaitText(water)
        name?.let { compose.capture(it) }
    }
}
