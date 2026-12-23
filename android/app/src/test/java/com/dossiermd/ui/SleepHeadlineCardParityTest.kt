package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Regression: the headline sentence and the overview
 * card's own duration figure must never show two different numbers for the same window on the
 * same screen. Both derive from [avgSleepMetric] over every entry (per-entry weighting, a
 * cross-platform twin), so a night logged twice — this fixture's 2026-09-27 — must not make the
 * headline drift from the figure directly below it (that was the original bug: the headline had
 * been changed to average per NIGHT while the card's own figure stayed per ENTRY).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SleepHeadlineCardParityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val family = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$family/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$family/events", "[]")
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
    }

    @Test fun headlineDurationMatchesTheCardsOwnFigureForADuplicateNight() {
        // Recent nights relative to today: the card's window is the last 30 days, so fixed dates age out.
        val today = java.time.LocalDate.now(displayZone())
        val first = today.minusDays(4); val second = today.minusDays(3); val third = today.minusDays(2)
        api.on(
            "$family/sleep-entries",
            """[
              {"id":"a1","member_id":"mem-1","night_of":"$first","source":"manual","duration_basis":"reported","duration_min":500},
              {"id":"a2","member_id":"mem-1","night_of":"$first","source":"device","duration_basis":"device","duration_min":700},
              {"id":"b1","member_id":"mem-1","night_of":"$second","source":"manual","duration_basis":"reported","duration_min":400},
              {"id":"c1","member_id":"mem-1","night_of":"$third","source":"manual","duration_basis":"reported","duration_min":200}
            ]""",
        )
        compose.renderScreen {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        // 4 entries over 3 distinct nights (09-27 logged twice, 500 & 700): avgSleepMetric pools
        // all four → 450 min → "7h 30m", 30 min under the 8h target.
        compose.awaitText("Averaging 7h 30m — 0h 30m under your 8h target")
        // The standalone figure just below the headline — the card's own average — must show the
        // identical duration text, not a different (e.g. per-night) number.
        compose.onNodeWithText("7h 30m", substring = false).assertIsDisplayed()
    }
}
