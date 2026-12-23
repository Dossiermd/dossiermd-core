package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Test
import org.junit.Rule
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Regression coverage for the sleep hero and holistic read:
 *
 *  - A failed overnight HR/SpO2 read must say so (Retry), never look identical to a
 *    night with no sensor data at all.
 *  - The night-detail hero must show a target StatusTag and a "vs. your 28-day average"
 *    sentence, not just the bare duration — but only once there's a real baseline
 *    (>= MIN_BASELINE_NIGHTS distinct nights in the last 28 days); hidden below that floor.
 *  - The delete confirmation now goes through the shared `ConfirmDialog` (busy-disabled
 *    confirm while the write is in flight), not a hand-rolled `AlertDialog`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SleepHeroAndHolisticReadTest {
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

    @Test fun manualOnlyNightShowsInBedWithoutAsleepOrEfficiencyClaim() {
        val day=java.time.LocalDate.now().toString()
        api.on("$family/sleep-entries", """[{"id":"e1","member_id":"mem-1","night_of":"$day","source":"manual",
            "sleep_start":"2026-07-01T23:00:00Z","sleep_end":"2026-07-02T07:00:00Z","duration_basis":"unknown",
            "duration_min":null,"latency_min":60,"awakenings":4}]""")
        compose.renderScreen { SleepScreen(api.repository(),testSession(),preselectMemberId="mem-1") }
        compose.awaitText(fmtDate(day)); compose.onNodeWithText(fmtDate(day),substring=false).performClick()
        compose.awaitText("Time asleep isn't known from bed and wake times alone.")
        compose.onNodeWithText("Sleep efficiency unavailable — awake time wasn't measured.").assertIsDisplayed()
        compose.onNodeWithText("Below target").assertDoesNotExist()
    }

    @Test fun unreadable409IsReadFailureWithoutEndingSession() {
        api.onMethod("$family/sleep-entries","GET","""{"detail":{"code":"sleep_data_unreadable"}}""",409)
        compose.renderScreen { SleepScreen(api.repository(),testSession(),preselectMemberId="mem-1") }
        compose.awaitText("Couldn't load this list")
        compose.onNodeWithText("No sleep logged",substring=true).assertDoesNotExist()
    }

    @Test fun measuredAsleepTotalDoesNotSubtractLatencyAgain() {
        val day=java.time.LocalDate.now().toString()
        api.on("$family/sleep-entries", """[{"id":"e1","member_id":"mem-1","night_of":"$day","source":"device",
            "sleep_start":"2026-07-01T23:00:00Z","sleep_end":"2026-07-02T07:00:00Z","duration_basis":"device",
            "duration_min":420,"latency_min":60}]""")
        api.on("$family/measurements","[]")
        compose.renderScreen { SleepScreen(api.repository(),testSession(),preselectMemberId="mem-1") }
        compose.awaitText(fmtDate(day)); compose.onNodeWithText(fmtDate(day),substring=false).performClick()
        compose.awaitText("Recorded asleep 7h")
        compose.onNodeWithText("87.5%").assertIsDisplayed()
    }

    @Test fun inconsistentImportedAsleepTotalIsShownUnchangedAndExcluded() {
        val day=java.time.LocalDate.now().toString()
        api.on("$family/sleep-entries", """[{"id":"e1","member_id":"mem-1","night_of":"$day","source":"device",
            "sleep_start":"2026-07-01T23:00:00Z","sleep_end":"2026-07-02T07:00:00Z","duration_basis":"device",
            "duration_min":600}]""")
        api.on("$family/measurements","[]")
        compose.renderScreen { SleepScreen(api.repository(),testSession(),preselectMemberId="mem-1") }
        compose.awaitText(fmtDate(day)); compose.onNodeWithText(fmtDate(day),substring=false).performClick()
        compose.awaitText("Recorded asleep 10h")
        compose.onNodeWithText("Recorded asleep time exceeds time in bed — excluded from calculations.").assertIsDisplayed()
        compose.onNodeWithText("100%").assertDoesNotExist()
    }

    @Test fun overnightSensorReadFailureShowsRetryNotSilence() {
        api.on(
            "$family/sleep-entries",
            """[{"id":"night-1","member_id":"mem-1","night_of":"2026-01-01","source":"device",
                "sleep_start":"2026-01-01T23:00:00Z","sleep_end":"2026-01-02T07:00:00Z",
                "duration_min":480}]""",
        )
        // Both overnight signal reads fail outright (a transient blip) — distinct from a night
        // that simply has no sensor data, which must still be silent.
        api.onMethod("$family/measurements", "GET", "{}", 500)

        compose.renderScreen {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Try again")
        compose.onNodeWithText(
            "This night's sensor readings couldn't be loaded, so sleep quality isn't shown.",
            substring = false,
        ).assertIsDisplayed()
    }

    @Test fun heroShowsBelowTargetTagRegardlessOfBaselineSize() {
        val today = java.time.LocalDate.now()
        val recentNight = today.toString()
        val olderNight = today.minusDays(5).toString()
        api.on(
            "$family/sleep-entries",
            """[
                {"id":"e1","member_id":"mem-1","night_of":"$recentNight","source":"manual","duration_basis":"reported","duration_min":420},
                {"id":"e2","member_id":"mem-1","night_of":"$olderNight","source":"manual","duration_basis":"reported","duration_min":480}
            ]""",
        )

        compose.renderScreen {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText(fmtDate(recentNight))
        compose.onNodeWithText(fmtDate(recentNight), substring = false).performClick()
        // 420 min is below the 8h (480 min) target — independent of the baseline gate below.
        compose.awaitText("Below target")
        // Only 2 distinct nights logged, well under MIN_BASELINE_NIGHTS (14): a "28-day average"
        // sentence off two nights would be a claim the data can't back — must be hidden, not
        // shown thin. This is the case that would pass silently if the floor were ever reverted.
        compose.onNodeWithText("your 28-day average", substring = true).assertDoesNotExist()
    }

    @Test fun heroShowsAverageComparisonAtMinimumBaselineNights() {
        val today = java.time.LocalDate.now()
        val recentNight = today.toString()
        val entries = buildString {
            append(
                """{"id":"e0","member_id":"mem-1","night_of":"$recentNight","source":"manual","duration_basis":"reported","duration_min":420}""",
            )
            // 13 more distinct nights inside the last 28 days -> 14 total, MIN_BASELINE_NIGHTS.
            for (i in 1..13) {
                append(",")
                append(
                    """{"id":"e$i","member_id":"mem-1","night_of":"${today.minusDays(i.toLong())}",""" +
                        """"source":"manual","duration_basis":"reported","duration_min":450}""",
                )
            }
        }
        api.on("$family/sleep-entries", "[$entries]")

        compose.renderScreen {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText(fmtDate(recentNight))
        compose.onNodeWithText(fmtDate(recentNight), substring = false).performClick()
        compose.awaitText("Below target")
        // (420 + 13*450) / 14 = 447.857.., rounds to 448 -> 28 minutes above this night's 420.
        compose.onNodeWithText("28 minutes below your 28-day average.", substring = false).assertIsDisplayed()
    }

    @Test fun deleteConfirmationShowsBusyStateWhileWriting() {
        api.on(
            "$family/sleep-entries",
            """[{"id":"e1","member_id":"mem-1","night_of":"2026-01-01","source":"manual","duration_basis":"reported","duration_min":400}]""",
        )
        api.onMethod("$family/sleep-entries/e1", "DELETE", "{}", 200, 1200)

        compose.renderScreen {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText(fmtDate("2026-01-01"))
        compose.onNodeWithContentDescription("More options for this night", substring = false).performClick()
        compose.onNodeWithText("Delete night", substring = false).performClick()
        compose.awaitText("Delete sleep entry?")
        compose.onNode(hasText("Delete", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performClick()
        compose.awaitText("Delete…")
        compose.onNodeWithText("Delete…", substring = false).assertIsNotEnabled()

        compose.waitUntil(timeoutMillis = 20_000) {
            compose.onAllNodesWithText("Delete sleep entry?", substring = false).fetchSemanticsNodes().isEmpty()
        }
        Assert.assertEquals(1, api.requests.count { it == "DELETE families/$FAMILY_ID/sleep-entries/e1" })
    }
}
