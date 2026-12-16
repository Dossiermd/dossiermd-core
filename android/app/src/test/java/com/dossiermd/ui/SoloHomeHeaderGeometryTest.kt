package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.design.DossierShell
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
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SoloHomeHeaderGeometryTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = null
        WelcomeWizard.forceOpen = false
    }

    @After fun cleanup() {
        if (::api.isInitialized) api.stop()
        ActivePerson.memberId = null
        WelcomeWizard.forceOpen = false
    }

    // Today is titled "Today" for everyone; a one-person unit still gets its own, quieter
    // title geometry and no household rail.
    @Test fun confirmedSoloUsesTheSoloGeometry() {
        renderHome(
            usage = UsageOut(members_used = 1, member_seats = 1),
            members = """[{"id":"mem-1","display_name":"Priya Basran","is_self":true}]""",
            memberCount = 1,
        )

        assertTitleGeometry("Today", fontSize = 20f, lineHeight = 22f)
        compose.onNodeWithText("Priya Basran", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Ellison household", substring = false).assertDoesNotExist()
        assertReadOnlyFixture()
    }

    @Test fun familyUsageKeepsTheOrdinaryHomeGeometry() {
        renderHome(
            usage = UsageOut(members_used = 2, member_seats = 5),
            members = """[
                {"id":"mem-1","display_name":"Priya Basran","is_self":true},
                {"id":"mem-2","display_name":"Maya Basran","is_self":false}
            ]""",
            memberCount = 2,
        )

        assertTitleGeometry("Today", fontSize = 25f, lineHeight = 28.75f)
        assertReadOnlyFixture()
    }

    @Test fun unknownUsageKeepsTheOrdinaryHomeGeometry() {
        renderHome(
            usage = null,
            members = """[{"id":"mem-1","display_name":"Priya Basran","is_self":true}]""",
            memberCount = 1,
        )

        assertTitleGeometry("Today", fontSize = 25f, lineHeight = 28.75f)
        assertReadOnlyFixture()
    }

    @Test fun foldableFamilyPutsThePersonSwitcherAboveTheProminentTitle() {
        renderHome(
            usage = UsageOut(members_used = 2, member_seats = 5),
            members = """[
                {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
                {"id":"mem-2","display_name":"Maya Ellison","is_self":false}
            ]""",
            memberCount = 2,
            widthDp = 720,
            heightDp = 840,
            withShell = true,
        )

        val date = fmtDayHeading("2026-09-07")
        assertTitleGeometry("Today", fontSize = 26f, lineHeight = 28.6f)
        val switcher = compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person")
            .getUnclippedBoundsInRoot()
        // The date is the eyebrow now, above the title; the switcher sits above both.
        val eyebrow = compose.onNodeWithText(date, substring = false).getUnclippedBoundsInRoot()
        val title = compose.onNode(hasText("Today", substring = false) and !isSelectable()).getUnclippedBoundsInRoot()
        assertTrue("The selected-person switcher must sit above the date", switcher.bottom <= eyebrow.top)
        assertTrue("The date must sit above the title", eyebrow.bottom <= title.top)
        compose.onNodeWithText("Ellison household", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Maya", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Settings", substring = false).assertDoesNotExist()
        assertReadOnlyFixture()
    }

    private fun renderHome(
        usage: UsageOut?,
        members: String,
        memberCount: Int,
        widthDp: Int = 412,
        heightDp: Int = 892,
        withShell: Boolean = false,
    ) {
        // Every read Today makes, answered empty (strict: an unanswered one fails the audit below).
        api = FakeApi().strict()
            .onMethod("$base/members", "GET", members)
            .onMethod("$base/measurements", "GET", "[]")
            .onMethod("$base/metric-ranges", "GET", "[]")
            // Today reads steps summaries; there is nothing to total here.
            .onSummaryPolicies(FAMILY_ID) { _, _ -> null }
            .onMethod("$base/sleep-entries", "GET", "[]")
            .onMethod("$base/events", "GET", "[]")
            .onMethod("$base/supplements", "GET", "[]")
            .onMethod("$base/supplement-intakes", "GET", "[]")
            .onMethod("$base/treatment-cycles", "GET", "[]")
            .onMethod("$base/nutrition-goal", "GET", """{"member_id":"mem-1"}""")
            .onMethod("$base/food-entries", "GET", "[]")
            .onMethod("$base/workout-sessions", "GET", "[]")
            .onMethod("$base/cycle-logs", "GET", "[]")
            .onMethod("$base/pregnancies", "GET", "[]")
            .onMethod("$base/cycle-preference", "GET", """{"member_id":"mem-1"}""")
            .onMethod("$base/newborn-logs", "GET", "[]")
        val vm = testViewModel(api.repository())
        val session = testSession(
            // Deliberately differs from the profile: the solo title belongs to the
            // tracked self member, not merely to the account object.
            displayName = "Account Owner",
            selfMemberId = "mem-1",
            usage = usage,
        )
        val home: @Composable () -> Unit = {
            TodayScreen(vm, session, LocalDate.of(2026, 9, 7), onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {})
        }

        compose.renderScreen(widthDp = widthDp, heightDp = heightDp) {
            if (withShell) {
                DossierShell(tabDestinations(), Dest.Home.route, {}, {}) { padding ->
                    Box(Modifier.fillMaxSize().padding(padding)) { home() }
                }
            } else {
                home()
            }
        }

        // The household check reads each person's blood pressure; the day so far reads steps,
        // water and glucose for the selected person.
        val expectedReads = mapOf(
            "$base/members" to 1,
            "$base/measurements" to memberCount + 3,
            "$base/metric-ranges" to 1,
            "$base/sleep-entries" to 1,
            "$base/events" to 1,
            "$base/supplements" to 1,
            "$base/supplement-intakes" to 1,
            "$base/nutrition-goal" to 1,
            "$base/food-entries" to 1,
            "$base/workout-sessions" to 1,
            "$base/treatment-cycles" to 1,
            "$base/cycle-logs" to 1,
            "$base/pregnancies" to 1,
            "$base/cycle-preference" to 1,
            "$base/newborn-logs" to 1,
        )
        compose.waitUntil(20_000) {
            expectedReads.all { (path, count) ->
                api.requestBodies.count { (method, requestPath, _) ->
                    method == "GET" && requestPath == path
                } >= count
            }
        }
        compose.waitForIdle()
    }

    private fun assertTitleGeometry(title: String, fontSize: Float, lineHeight: Float) {
        val style = largestTextLayout(title).layoutInput.style
        assertTrue(style.fontSize.isSp)
        assertEquals(fontSize, style.fontSize.value, 0f)
        assertTrue(style.lineHeight.isSp)
        assertEquals(lineHeight, style.lineHeight.value, 0.001f)
    }

    private fun largestTextLayout(title: String): TextLayoutResult =
        compose.onAllNodesWithText(title, substring = false, useUnmergedTree = true)
            .fetchSemanticsNodes()
            .flatMap { node ->
                val layouts = mutableListOf<TextLayoutResult>()
                node.config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
                layouts
            }
            .maxBy { it.layoutInput.style.fontSize.value }

    private fun assertReadOnlyFixture() {
        api.assertNoUnmatchedRequests()
        assertTrue(
            "Today header geometry must not issue writes: ${api.requests.joinToString()}",
            api.requestBodies.all { it.first == "GET" },
        )
    }
}
