package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.CaregiverMemberRow
import com.dossiermd.data.CaregiverOverviewOut
import com.dossiermd.data.UsageOut
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Paired with web CaregiverPage.test.tsx and iOS CaregiverScreenTests.swift.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CaregiverScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val opened = mutableListOf<String>()
    private val path = "families/$FAMILY_ID/caregiver/overview"

    @Before fun setup() { api = FakeApi(); api.on("families/$FAMILY_ID/members", "[]") }
    @After fun stop() = api.stop()

    private fun row(id: String, name: String) = CaregiverMemberRow(id, name, supplements_assessed = 0, supplements_unassessed = 0)

    private fun body(vararg rows: CaregiverMemberRow, canAdd: Boolean = true) = compose.renderScreen {
        ScreenColumn("Caregiver overview") {
            CaregiverOverviewBody(
                Result.success(CaregiverOverviewOut("2026-10-19", rows.toList(), 14)),
                canAddPerson = canAdd, onRetry = {}, onOpenPerson = { opened += it },
                onOpenCalendar = {}, onOpenMedications = { opened += "medications/$it" },
                onAddPerson = { opened += "add" }, avatar = {},
            )
        }
    }

    private fun absent(text: String) = compose.onAllNodesWithText(text).fetchSemanticsNodes().let { assertTrue(text, it.isEmpty()) }

    @Test fun flaggedResultsAreToReviewNeverOnTrack() {
        body(row("p", "Robin").copy(labs_recent = 3, abnormal_labs_recent = 2))
        compose.shows("Results to review")
        absent("On track")
    }

    @Test fun theFigureSaysWhatItCovers() {
        body(row("p", "Robin").copy(
            supplements_tracked = 7, supplements_assessed = 4, supplements_unassessed = 3,
            supplements_behind = 2, supplement_adherence = 0.4,
        ))
        compose.shows("2 of 7 items behind; 3 not yet assessed")
        compose.onNode(hasContentDescription("Adherence 40% Lowest assessed item, Over the last 14 days", substring = true))
            .performScrollTo().performClick()
        assertEquals(listOf("medications/p"), opened)
        // No labs in the window is not "0 abnormal".
        compose.shows("none in last 90 days")
    }

    @Test fun aSparseRegimenNamesItsWiderWindow() {
        body(row("p", "Robin").copy(supplements_tracked = 1, supplements_assessed = 1, supplement_adherence = 1.0, supplement_adherence_window_days = 28))
        compose.onNode(hasContentDescription("Over the last 28 days", substring = true)).assertHasClickAction()
    }

    @Test fun nothingAssessedShowsNoFigureAndNoReassurance() {
        body(row("p", "Robin").copy(supplements_tracked = 7, supplements_unassessed = 7))
        compose.shows("Assessment incomplete")
        compose.shows("7 items tracked; none assessed yet")
        compose.onNode(hasContentDescription("Adherence — ", substring = true)).assertExists()
        absent("No flagged issues")
    }

    @Test fun peopleWithNothingOnRecordAreListedTogetherByName() {
        body(
            row("a", "Alex").copy(labs_recent = 1),
            row("c", "Robin").copy(last_lab_on = "2025-05-03"),
            row("b", "Sam"),
        )
        compose.shows("No tracking data yet")
        compose.shows(caregiverLastRecorded(fmtDate("2025-05-03"), null)!!)
        assertEquals("only Alex has a grid", 1, compose.onAllNodesWithText("Upcoming").fetchSemanticsNodes().size)
        for (name in listOf("Robin", "Sam")) compose.onNode(hasText(name) and hasClickAction()).performScrollTo().performClick()
        assertEquals(listOf("c", "b"), opened)
        absent("On track")
    }

    @Test fun nobodyElseExplainsThePageAndOffersToAddSomeone() {
        body(row("me", "Robin").copy(is_self = true, labs_recent = 1))
        compose.shows("Caregiver overview brings together the people you help care for.")
        // The missed-dose notification opens this page, so their own figures stay.
        compose.shows("No flagged issues")
        compose.onNodeWithText("View my health").performScrollTo()
        compose.onNodeWithText("View my health").performClick()
        compose.onNodeWithText("Add a person").performClick()
        assertEquals(listOf("me", "add"), opened)
    }

    @Test fun anEmptyOverviewOffersOnlyWhatItCan() {
        body(canAdd = false)
        compose.shows("Caregiver overview brings together the people you help care for.")
        absent("View my health")
        absent("Add a person")
    }

    private fun screen(role: String = "owner", usage: UsageOut? = UsageOut(member_seats = 5, members_used = 1)) {
        api.on(path, """{"generated_on":"2026-10-19","members":[{"member_id":"me","member_name":"Robin","is_self":true}]}""")
        val vm = testViewModel(api.repository())
        compose.renderScreen { CaregiverScreen(vm, testSession(role = role, usage = usage), onAddPerson = {}) {} }
        compose.awaitText("View my health")
    }

    @Test fun aFlaggedCountIsNeverHiddenByAMissingTotal() {
        body(row("p", "Robin").copy(abnormal_labs_recent = 4, critical_labs_recent = 1))
        compose.shows("4 (1 crit)")
        absent("none in last 90 days")
    }

    @Test fun addIsOfferedWithRoomToAdd() { screen(); compose.shows("Add a person") }
    @Test fun addIsNotOfferedToAViewer() { screen(role = "viewer"); absent("Add a person") }
    @Test fun addIsNotOfferedInAFullFamily() { screen(usage = UsageOut(member_seats = 1, members_used = 1)); absent("Add a person") }
    @Test fun addIsNotOfferedWhenUsageFailed() { screen(usage = null); absent("Add a person") }

    @Test fun aFailedOverviewIsAnErrorWithRetry() {
        api.on(path, "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { CaregiverScreen(vm, testSession()) {} }
        compose.awaitText("Couldn't load this list")
        absent(caregiverSoloNote)
        api.on(path, """{"generated_on":"2026-10-19","members":[{"member_id":"p","member_name":"Alex","labs_recent":1}]}""")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("No flagged issues")
    }

    @Test fun aSwitchOfFamilyDropsTheOldPeople() {
        api.on(path, """{"generated_on":"2026-10-19","members":[{"member_id":"p","member_name":"Old person","labs_recent":1}]}""")
        api.on("families/fam-2/members", "[]")
        api.on("families/fam-2/caregiver/overview", """{"generated_on":"2026-10-19","members":[{"member_id":"q","member_name":"New person","labs_recent":1}]}""")
        val vm = testViewModel(api.repository())
        var session by mutableStateOf(testSession())
        compose.renderScreen { CaregiverScreen(vm, session) {} }
        compose.awaitText("Old person")
        compose.mainClock.autoAdvance = false
        compose.runOnUiThread {
            session = session.copy(activeFamilyId = "fam-2")
            Snapshot.sendApplyNotifications()
        }
        compose.mainClock.advanceTimeByFrame()
        compose.mainClock.advanceTimeByFrame()
        absent("Old person")
        compose.mainClock.autoAdvance = true
        compose.awaitText("New person")
    }

    @Test fun lastRecordedCopy() {
        assertEquals("Last lab result 3 May · Last appointment 1 Apr", caregiverLastRecorded("3 May", "1 Apr"))
        assertEquals("Last appointment 1 Apr", caregiverLastRecorded(null, "1 Apr"))
        assertNull(caregiverLastRecorded(null, null))
        assertEquals("No tracking data yet", caregiverUntrackedTitle)
        assertEquals("No appointments, recent lab results or scheduled regimen on record yet.", caregiverUntrackedNote)
        assertEquals("Caregiver overview brings together the people you help care for.", caregiverSoloNote)
        assertTrue(caregiverIsSolo(emptyList()))
        assertFalse(caregiverIsSolo(listOf(row("p", "Alex"))))
    }
}
