package com.dossiermd.ui

import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.ui.theme.ThemeMode
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The production NutrientsCard keeps food, recorded doses and planned
 * doses apart, and one NutrientAssessment owner feeds both the rows and "Where to find it".
 * Real card, real endpoints over FakeApi; no helper-computed expectations. Twins: web
 * NutrientsCard.test.tsx, iOS NutrientInterpretationUiTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NutrientInterpretationUiTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members/mem-1", """{"id":"mem-1","display_name":"Maya","is_self":true,"birth_date":"1980-01-02","birth_year":1980}""")
        api.on("$base/food-catalog/sources", """[{"name":"Salmon","per_100g":600}]""")
    }
    @After fun teardown() = api.stop()

    private fun schedule(weekly: Boolean) = if (weekly) {
        """{"pattern":"weekdays","every":1,"weekdays":[4],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-10-16","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"}"""
    } else {
        """{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-10-16","slots":[],"remind":false,"tz":"Europe/London"}"""
    }

    private fun supplement(id: String, weekly: Boolean, d: Double) =
        """{"id":"$id","member_id":"mem-1","name":"Vitamin D3","active":true,"frequency":"${if (weekly) "weekly" else "as_needed"}",
            "schedule":${schedule(weekly)},"started_on":"2026-10-16","ended_on":null,
            "spans":[{"started_on":"2026-10-16","ended_on":null}],"dose":1,"dose_unit":"tablet",
            "nutrients":{"vitamin_d_iu":$d},"reminder_times":[],"exclude_from_processing":false}"""

    /** Mounts the production card for [day] with food D = [recordedD] (food is recorded intake)
     *  and a weekly Friday regimen planning D = [plannedD] per dose, with no recorded dose. */
    private fun mountNutrientCard(
        day: String,
        recordedD: Double,
        plannedD: Double,
        intakes: String = "[]",
        weekly: Boolean = true,
        goalD: Double? = null,
        fontScale: Float = 1f,
        theme: ThemeMode = ThemeMode.LIGHT,
    ) {
        api.on("$base/food-entries", if (recordedD > 0) {
            """[{"id":"f1","member_id":"mem-1","logged_on":"$day","meal":"breakfast","name":"Fortified milk","quantity":1,"source":"manual","nutrients":{"vitamin_d_iu":$recordedD}}]"""
        } else "[]")
        api.on("$base/supplements", "[${supplement("s1", weekly, plannedD)}]")
        api.on("$base/supplement-intakes", intakes)
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"protein_g":50,"carbs_g":275,"fat_g":78,"water_target_ml":2000,"dri_preset":"us","nutrient_targets":${goalD?.let { """{"vitamin_d_iu":$it}""" } ?: "{}"}}""")
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = fontScale) {
            ScreenColumn("Nutrients") {
                NutrientsCard(repo, FAMILY_ID, "mem-1", "US", day, "metric", view = "list", zone = "Europe/London")
            }
        }
        compose.awaitText(NUTRIENT_COPY.recorded)
    }

    private fun click(text: String, substring: Boolean = true) = compose.onNode(hasText(text, substring = substring) and hasClickAction())
        .performScrollTo().performClick()

    private fun chooseAdult() {
        // The person's profile read can land after the card first draws and reset the reference choice.
        compose.settleFakeApi()
        click(NUTRIENT_COPY.referenceTitle)
        compose.awaitText(NUTRIENT_COPY.adultChoice)
        click(NUTRIENT_COPY.adultChoice)
    }

    private fun onlyGets() = assertEquals(0, api.requests.count { !it.startsWith("GET ") })

    @Test fun recordedAndPlannedStaySeparate() {
        mountNutrientCard("2026-10-16", recordedD = 1000.0, plannedD = 4000.0)
        compose.onNodeWithText("Recorded intake").assertExists()
        compose.awaitText("Planned supplements — not recorded as taken")
        compose.onNodeWithText("Upper limit not assessed for this person").assertExists()
        assertEquals(0, compose.countOf(NUTRIENT_COPY.recordedEstimate))
        // One account day, by member, in the account zone.
        val read = api.requestUrls.first { "supplement-intakes" in it }
        assertTrue(read, "member_id=mem-1" in read && "start=2026-10-16" in read && "end=2026-10-16" in read &&
            ("day_timezone=Europe%2FLondon" in read || "day_timezone=Europe/London" in read))
        assertTrue(api.requestUrls.any { "supplements?" in it && "include_inactive=true" in it })
        // Adult comparison: only the hypothetical planned basis cautions.
        chooseAdult()
        click(NUTRIENT_COPY.planned)
        compose.awaitText(NUTRIENT_COPY.plannedAbove)
        assertEquals(0, compose.countOf("Above the reference upper limit —"))
        onlyGets()
    }

    @Test fun adultComparisonSuppressesSourceEncouragement() {
        mountNutrientCard(
            "2026-10-16", recordedD = 0.0, plannedD = 5000.0, weekly = false, goalD = 10000.0,
            intakes = """[{"id":"i1","supplement_id":"s1","member_id":"mem-1","taken_on":"2026-10-16","taken_at":"2026-10-16T08:05:00Z","source":"manual"}]""",
        )
        compose.awaitText(NUTRIENT_COPY.recordedEstimate)
        compose.awaitText("to go")
        click("Vitamin D ·")
        compose.awaitText("Foods commonly high in vitamin d")
        chooseAdult()
        compose.awaitText("Above the reference upper limit —")
        assertEquals(0, compose.countOf("to go"))
        assertEquals(0, compose.countOf("Foods commonly high in vitamin d"))
        assertEquals(0, compose.countOf("You're low on"))
        // Food scope: the combined recorded caution stays the authority.
        click("Food", substring = false)
        compose.awaitText("Above the reference upper limit —")
        assertEquals(0, compose.countOf("to go"))
        onlyGets()
    }

    @Test fun aFailedRegimenReadNeverRevealsAPrivateDose() {
        // The regimen read fails, so a private item's intake cannot be filtered: it must not be
        // passed at all (never shown as "could not be quantified"). Twin: web NutrientsCard.test.
        api.on("$base/supplements", """{"detail":"down"}""", statusCode = 503)
        api.on("$base/food-entries", """[{"id":"f1","member_id":"mem-1","logged_on":"2026-10-16","meal":"breakfast","name":"Milk","quantity":1,"source":"manual","nutrients":{"vitamin_d_iu":1000}}]""")
        api.on("$base/supplement-intakes", """[{"id":"i1","supplement_id":"s_private","member_id":"mem-1","taken_on":"2026-10-16","taken_at":"2026-10-16T08:05:00Z","source":"manual"}]""")
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"protein_g":50,"carbs_g":275,"fat_g":78,"water_target_ml":2000,"dri_preset":"us","nutrient_targets":{}}""")
        val repo = api.repository()
        compose.renderScreen {
            ScreenColumn("Nutrients") {
                NutrientsCard(repo, FAMILY_ID, "mem-1", "US", "2026-10-16", "metric", view = "list", zone = "Europe/London")
            }
        }
        compose.awaitText(NUTRIENT_COPY.incompleteRead)
        assertEquals(0, compose.countOf(NUTRIENT_COPY.incompleteDoses))
        assertEquals(0, compose.countOf(NUTRIENT_COPY.recordedEstimate))
        onlyGets()
    }

    private fun foodDay(day: String, nutrients: Map<String, Double>) = com.dossiermd.data.ReportNutritionDay(
        day = day,
        nutrient_interpretation = com.dossiermd.data.FoodNutrientInterpretationOut(
            reference_version = UPPER_LIMIT_VERSION,
            references = NUTRIENT_UPPER_LIMITS.map {
                com.dossiermd.data.NutrientUpperReferenceOut(it.key, it.amount, it.unit, it.min_age, it.max_age,
                    it.population, it.source, it.source_url, it.scope, it.form, it.availability, it.version)
            },
            days = listOf(com.dossiermd.data.FoodNutrientDayOut(day, nutrients)),
        ),
    )

    @Test fun reportFoodOnlyBlockComparesDayTotalsOnlyAfterAnAdultChoice() {
        // Report nutrition is recorded FOOD only and says so; the 5000 day is the
        // one exception after the explicit adult choice, never a window mean. Twin: web
        // ReportView.test "defaults to not assessed, then compares each day total…".
        val meta = reportFoodInterpretation(listOf(
            foodDay("2026-10-16", mapOf("vitamin_d_iu" to 5000.0, "magnesium_mg" to 1000.0)),
            foodDay("2026-10-15", mapOf("vitamin_d_iu" to 4000.0)),
        ))
        compose.renderScreen {
            ScreenColumn("Report") { FoodNutrientReference("report:test", meta, birthYear = 1980) }
        }
        compose.awaitText(NUTRIENT_COPY.foodOnlyScope)
        compose.onNodeWithText(NUTRIENT_COPY.supplementsExcluded).assertExists()
        compose.onNodeWithText(NUTRIENT_COPY.personUnknown).assertExists()
        assertEquals(0, compose.countOf("Above the reference upper limit —"))
        chooseAdult()
        compose.awaitText("Above the reference upper limit —")
        assertEquals(1, compose.countOf("Above the reference upper limit —"))
        compose.awaitText("Magnesium: " + NUTRIENT_COPY.supplementsOnly)
    }

    @Test fun anOldReportWithoutMetadataStatesTheScopeOnly() {
        compose.renderScreen {
            ScreenColumn("Report") { FoodNutrientReference("report:old", reportFoodInterpretation(listOf(
                com.dossiermd.data.ReportNutritionDay(day = "2026-10-16")))) }
        }
        compose.awaitText(NUTRIENT_COPY.foodOnlyScope)
        assertEquals(0, compose.countOf(NUTRIENT_COPY.referenceTitle))
    }

    // Isolated captures (recorded and inspected by hand; a no-op under testDebugUnitTest).
    @Test fun recordedPlannedLight() {
        mountNutrientCard("2026-10-16", recordedD = 1000.0, plannedD = 4000.0)
        compose.awaitText(NUTRIENT_COPY.planned)
        compose.awaitNoLoader()
        // The capture is about the planned figure: bring it into the frame (the card is taller than the screen).
        compose.onAllNodesWithText(NUTRIENT_COPY.planned, substring = true)[0].performScrollTo()
        compose.capture("nutrient-recorded-planned-light")
    }

    @Test fun upperLimitDarkLarge() {
        mountNutrientCard(
            "2026-10-16", recordedD = 0.0, plannedD = 5000.0, weekly = false, goalD = 10000.0,
            intakes = """[{"id":"i1","supplement_id":"s1","member_id":"mem-1","taken_on":"2026-10-16","taken_at":"2026-10-16T08:05:00Z","source":"manual"}]""",
            fontScale = 2f, theme = ThemeMode.DARK,
        )
        compose.awaitText(NUTRIENT_COPY.recordedEstimate)
        chooseAdult()
        compose.awaitText("Above the reference upper limit —")
        compose.awaitNoLoader()
        // The capture is about the upper-limit warning: bring it into the frame.
        compose.onNodeWithText("Above the reference upper limit —", substring = true).performScrollTo()
        compose.capture("nutrient-upper-limit-dark-large")
    }
}
