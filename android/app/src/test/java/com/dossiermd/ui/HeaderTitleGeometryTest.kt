package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.text.TextLayoutResult
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
class HeaderTitleGeometryTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val regimenDay = LocalDate.of(2026, 9, 7)

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
    }

    @Test fun peopleTitleUsesTheProminentGeometry() {
        api.on(
            "$base/members",
            """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""",
        ).on("$base/notifications", "[]")
        val vm = testViewModel(api.repository())

        compose.renderScreen {
            PeopleScreen(vm, testSession(), onOpenPerson = {}, onOpenTree = {}, detail = {})
        }
        compose.awaitText("1 tracked · 0 need attention")

        val style = titleLayout("People").layoutInput.style
        assertTrue(style.fontSize.isSp)
        assertEquals(26f, style.fontSize.value, 0f)
        assertTrue(style.lineHeight.isSp)
        assertEquals(28.6f, style.lineHeight.value, 0.001f)
    }

    @Test fun personTitleUsesTheProfileGeometry() {
        val maya = """{"id":"mem-2","display_name":"Maya Ellison"}"""
        api.on("$base/members", "[$maya]")
            .on("$base/members/mem-2", maya)
            .on("$base/relationships", "[]")
        val vm = testViewModel(api.repository())

        compose.renderScreen {
            PersonScreen(vm, testSession(), memberId = "mem-2", onBack = {}, onOpenTimeline = {})
        }
        compose.awaitText("Timeline")

        val style = titleLayout("Maya Ellison").layoutInput.style
        assertTrue(style.fontSize.isSp)
        assertEquals(23f, style.fontSize.value, 0f)
        assertTrue(style.lineHeight.isSp)
        assertEquals(25.3f, style.lineHeight.value, 0.001f)
    }

    @Test fun todayTitleUsesTheHomeGeometry() {
        val vm = testViewModel(api.repository())

        compose.renderScreen {
            TodayScreen(vm, testSession(), LocalDate.of(2026, 9, 7), onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {})
        }

        // "Today" for a household as for one person: the title no longer names either.
        val style = titleLayout("Today").layoutInput.style
        assertTrue(style.fontSize.isSp)
        assertEquals(25f, style.fontSize.value, 0f)
        assertTrue(style.lineHeight.isSp)
        assertEquals(28.75f, style.lineHeight.value, 0.001f)
    }

    @Test fun calendarTitleUsesTheProminentRouteGeometry() {
        api.stop()
        api = FakeApi().strict()
            .on("$base/events", "[]")
            .on("$base/members", "[]")
            .on("$base/usage", "{\"hide_past_reminders\":true}")
            // RegimenDisplayOwner reads the regimen for every calendar render.
            .on("$base/supplements", "[]")
        val repo = api.repository()

        compose.renderScreen {
            CalendarScreen(
                repo,
                testSession(),
                onOpenReminders = {},
                today = java.time.LocalDate.parse("2026-09-09"),
            )
        }
        compose.awaitText("0 events · 0 overdue")

        assertProminentTitle("Calendar")
        api.assertNoUnmatchedRequests()
    }

    @Test fun settingsTitleUsesTheProminentRouteGeometry() {
        api.stop()
        api = FakeApi().strict()
            .on(
                "$base/usage",
                """{"members_used":1,"users_used":1,"storage_used_bytes":0}""",
            )
            .on("auth/account-policy", """{"signup_enabled":false}""")
        val vm = testViewModel(api.repository())

        compose.renderScreen { SettingsScreen(vm, testSession()) }
        compose.awaitText("Profile")

        assertProminentTitle("Settings")
        api.assertNoUnmatchedRequests()
    }

    @Test fun medicationTodayTitleUsesTheProminentGeometry() {
        renderRegimen()

        assertTitleGeometry("Doses today", fontSize = 26f, lineHeight = 28.6f)
        assertReadOnlyRegimenFixture()
    }

    @Test fun medicationAllRegimensTitleKeepsTheStandardGeometry() {
        renderRegimen()
        compose.onNodeWithText("All regimens", substring = false).performClick()
        compose.awaitText("Finished antibiotic")

        assertTitleGeometry("All regimens", fontSize = 24f, lineHeight = 26.4f)
        assertReadOnlyRegimenFixture()
    }

    @Test fun supplementsTitleKeepsTheStandardGeometry() {
        renderRegimen(kind = "supplement")

        assertTitleGeometry("Supplements", fontSize = 24f, lineHeight = 26.4f)
        assertReadOnlyRegimenFixture()
    }

    @Test fun compactLandscapeMedicationTitleUsesCompactGeometry() {
        renderRegimen(width = 892, height = 412)

        assertTitleGeometry("Medications", fontSize = 19f, lineHeight = 20.9f)
        assertFalse(
            "The compact landscape medication title must remain fully visible",
            largestTextLayout("Medications").isLineEllipsized(0),
        )
        assertReadOnlyRegimenFixture()
    }

    @Test fun selectedCompactLandscapeMedicationKeepsTitleAndActionsReachable() {
        renderRegimen(width = 892, height = 412)

        compose.onNode(
            hasContentDescription("Lisinopril 10 mg", substring = true) and isSelectable(),
        ).performClick()
        compose.awaitText("Regimen details")

        assertFalse(
            "The selected compact-landscape list pane must keep the medication title fully visible",
            largestTextLayout("Medications").isLineEllipsized(0),
        )
        compose.onNodeWithContentDescription("Medication actions")
            .assertIsDisplayed().performClick()
        compose.onNodeWithText("Log Metformin 500 mg", substring = false).assertIsDisplayed()
        assertReadOnlyRegimenFixture()
    }

    private fun assertProminentTitle(title: String) {
        assertTitleGeometry(title, fontSize = 26f, lineHeight = 28.6f)
    }

    private fun assertTitleGeometry(title: String, fontSize: Float, lineHeight: Float) {
        val style = largestTextLayout(title).layoutInput.style
        assertTrue(style.fontSize.isSp)
        assertEquals(fontSize, style.fontSize.value, 0f)
        assertTrue(style.lineHeight.isSp)
        assertEquals(lineHeight, style.lineHeight.value, 0.001f)
    }

    private fun renderRegimen(
        kind: String = "medication",
        width: Int = 412,
        height: Int = 892,
    ) {
        api.stop()
        api = FakeApi().strict().withMedicationIntegrationFixture(regimenDay)
        val vm = testViewModel(api.repository())

        compose.renderScreen(widthDp = width, heightDp = height) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = kind,
                day = regimenDay,
                captureInstant = { "2026-09-07T12:00:00Z" },
            )
        }
        compose.awaitText(
            when {
                width > height -> "Lisinopril 10 mg"
                kind == "medication" -> "2 of 3 taken · everyone"
                else -> "1 of 2 scheduled doses taken · Maya Ellison"
            },
        )
        compose.waitUntil(20_000) {
            api.requestBodies.count { it.first == "GET" } >= 4
        }
        compose.waitForIdle()
    }

    private fun assertReadOnlyRegimenFixture() {
        api.assertNoUnmatchedRequests()
        assertTrue(
            "Header geometry must not issue writes: ${api.requests.joinToString()}",
            api.requestBodies.all { it.first == "GET" },
        )
    }

    private fun largestTextLayout(title: String): TextLayoutResult {
        return compose.onAllNodesWithText(title, substring = false, useUnmergedTree = true)
            .fetchSemanticsNodes()
            .flatMap { node ->
                val layouts = mutableListOf<TextLayoutResult>()
                node.config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
                layouts
            }
            .maxBy { it.layoutInput.style.fontSize.value }
    }

    private fun titleLayout(title: String): TextLayoutResult {
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(title, substring = false, useUnmergedTree = true)
            .fetchSemanticsNode()
            .config[SemanticsActions.GetTextLayoutResult]
            .action!!(layouts)
        return layouts.single()
    }
}
