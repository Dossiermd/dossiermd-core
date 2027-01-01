package com.dossiermd.ui

import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The entry's controls on the page and in its two sheets, and whose day the page asks about. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class JournalPillTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","user_id":"user-1","journal_visibility":"private"}]""")
        api.on("$base/journal-entries", "[]")
        api.on("$base/sleep-entries", "[]")
        api.on("$base/records", "[]")
    }

    @After fun teardown() { api.stop(); ActivePerson.memberId = null }

    @Test fun moodPillTogglesSelectedAndFactorPillAddsItsTag() {
        val repo = api.repository()
        compose.renderScreen { JournalScreen(repo, testSession(), todayDate = java.time.LocalDate.of(2026, 9, 7)) }
        compose.awaitText("How was your day?")

        compose.onNodeWithText("Great").performScrollTo().performClick().assertIsSelected()
        compose.onNodeWithText("Great").performClick().assertIsNotSelected()

        // A quick-add factor pill is a one-shot "add"; once tapped it is already in the entry's
        // tags, so it drops out of its own suggestion row (ChoicePill(selected = false, Role.Button)).
        compose.onNodeWithText("+ good sleep").assertExists().performScrollTo().performClick()
        compose.onNodeWithText("+ good sleep").assertDoesNotExist()
    }

    private val saves get() = api.requestBodies.filter { it.first == "PUT" && it.second.endsWith("/journal-entries") }

    @Test fun tagsAndConditionsPickedInTheSheetsAreSavedAndCanBeTakenOff() {
        api.on("$base/records", """[{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Migraine"},{"id":"r2","member_id":"mem-1","record_type":"condition","title":"Asthma"}]""")
        val repo = api.repository()
        compose.renderScreen { JournalScreen(repo, testSession(), todayDate = java.time.LocalDate.of(2026, 9, 7)) }
        compose.awaitText("How was your day?")

        compose.onNodeWithText("More tags").performScrollTo().performClick()
        compose.awaitText("Up to 10 tags on a day.")
        compose.capture("journal-tags")
        compose.onNode(hasText("Type a tag of your own") and hasSetTextAction()).performTextInput("garden")
        // Typed but not added: closing the sheet keeps it.
        compose.onNodeWithText("Done").performClick()
        compose.awaitText("garden ✕")
        compose.onNodeWithText("+ poor sleep").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Remove tag poor sleep").performScrollTo().performClick()
        compose.onNodeWithText("+ poor sleep").assertExists()

        compose.onNodeWithText("+ Link a condition").performScrollTo().performClick()
        compose.awaitText("Migraine")
        compose.capture("journal-conditions")
        compose.onNode(hasText("Search") and hasSetTextAction()).performTextInput("asth")
        compose.onNodeWithText("Migraine").assertDoesNotExist()
        compose.onNodeWithText("Asthma").performClick()
        compose.onNodeWithText("Done").performClick()
        compose.awaitText("Asthma ✕")
        compose.onNodeWithContentDescription("Unlink Asthma").assertExists()

        compose.onNodeWithText("· Saved", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Save today's entry").performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.waitForIdle(); saves.isNotEmpty() }
        val body = saves.single().third
        org.junit.Assert.assertTrue(body, body.contains("\"tags\":[\"garden\"]") && body.contains("\"record_ids\":[\"r2\"]"))
    }

    @Test fun savedIsSaidOnlyWhileTheWordsOnScreenAreTheSavedOnes() {
        api.on("$base/journal-entries", """[{"id":"j1","member_id":"mem-1","entry_date":"2026-09-07","text":"","mood":4,"tags":[],"record_ids":[],"updated_at":"r1"}]""")
        val repo = api.repository()
        compose.renderScreen { JournalScreen(repo, testSession(), todayDate = java.time.LocalDate.of(2026, 9, 7)) }
        compose.awaitText("Monday, September 7 · Saved")
        compose.onNodeWithText("Great").performScrollTo().performClick()
        compose.awaitText("Monday, September 7")
        compose.onNodeWithText("· Saved", substring = true).assertDoesNotExist()
        // An emptied form is not the saved entry either.
        compose.onNodeWithText("Great").performScrollTo().performClick()
        compose.onNodeWithText("Save today's entry").assertIsNotEnabled()
        compose.onNodeWithText("· Saved", substring = true).assertDoesNotExist()
    }

    @Test fun aCaregiversPageNamesThePersonNotTheWriter() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Nicole","journal_visibility":"private"}]""")
        val repo = api.repository()
        compose.renderScreen { JournalScreen(repo, testSession(), todayDate = java.time.LocalDate.of(2026, 9, 7)) }
        compose.awaitText("How was Nicole's day?")
        compose.awaitText("Caregivers only. Never in reports or shares.")
        compose.onNodeWithText("How was your day?").assertDoesNotExist()
        compose.onNodeWithText("Who can see this").performClick()
        compose.awaitText("Share with the family")
        compose.capture("journal-who-can-see")
        compose.awaitText("Caregivers with editing access can read and write until Nicole has their own account.")
        assertEquals("How did Nicole's body feel today?", promptForDate("2026-01-12", "Nicole"))
        assertEquals("How did your body feel today?", promptForDate("2026-01-12"))
    }
}
