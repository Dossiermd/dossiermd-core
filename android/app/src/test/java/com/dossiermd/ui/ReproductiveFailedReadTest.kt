package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * A failed read of the member roster must never be presented as "there is nobody to
 * track" — that copy is for a genuinely empty family. Cycle, Pregnancy and Growth used to fall
 * straight through to "Add a person to start tracking." whenever `memberId` was null, which is
 * also what a cold start with no cached self-id and a failed `GET /members` looks like. Journal,
 * Assessments, Episodes and Newborn already guarded this; these three now route the same
 * `membersState` through `ListState` first, matching them.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ReproductiveFailedReadTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        // No cached self-id and no candidate from a (failed) roster read: memberId stays null.
        api.on("families/$FAMILY_ID/members", "{\"detail\":\"down\"}", 503)
    }

    @After fun teardown() { api.stop(); ActivePerson.memberId = null }

    private fun assertsFailureNotEmptyRoster() {
        compose.awaitText("Couldn't load this list")
        compose.onNodeWithText("Add a person to start tracking.").assertDoesNotExist()
        assertTrue(
            "a failed roster read must render as a failure, not silently as empty",
            compose.onAllNodesWithText("Couldn't load this list").fetchSemanticsNodes().isNotEmpty(),
        )
    }

    @Test fun cycleReportsTheFailedReadInsteadOfAnEmptyFamily() {
        val repo = api.repository()
        val vm = testViewModel(repo)
        compose.renderScreen { CycleScreen(vm, testSession(selfMemberId = null)) }
        assertsFailureNotEmptyRoster()
    }

    @Test fun pregnancyReportsTheFailedReadInsteadOfAnEmptyFamily() {
        val repo = api.repository()
        compose.renderScreen { PregnancyScreen(repo, testSession(selfMemberId = null)) }
        assertsFailureNotEmptyRoster()
    }

    @Test fun growthReportsTheFailedReadInsteadOfAnEmptyFamily() {
        val repo = api.repository()
        compose.renderScreen { GrowthScreen(repo, testSession(selfMemberId = null)) }
        assertsFailureNotEmptyRoster()
    }

    /** The retry button must actually re-issue the roster read, not just exist for show. */
    @Test fun tappingTryAgainReReadsTheRosterAndRecovers() {
        val repo = api.repository()
        compose.renderScreen { GrowthScreen(repo, testSession(selfMemberId = null)) }
        assertsFailureNotEmptyRoster()
        val attemptsBeforeRetry = api.requests.count { it == "GET families/$FAMILY_ID/members" }
        assertTrue("the initial failed read must itself have reached the fake server", attemptsBeforeRetry >= 1)

        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Theo Ellison","sex":"male"}]""")
        compose.onNodeWithText("Try again").performScrollTo().assertIsDisplayed().performClick()

        compose.waitUntil(10_000) {
            api.requests.count { it == "GET families/$FAMILY_ID/members" } > attemptsBeforeRetry
        }
        compose.onAllNodesWithText("Couldn't load this list").assertCountEquals(0)
    }
}
