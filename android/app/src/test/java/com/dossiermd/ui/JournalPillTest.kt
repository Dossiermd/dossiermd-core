package com.dossiermd.ui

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

/**
 * The mood row and the quick "+factor" row are the app's own filled `ChoicePill`
 * (design/Pill.kt), not bare Material `FilterChip`/`AssistChip`s in a `horizontalScroll` Row with
 * no overflow affordance — and they still toggle/add exactly as before.
 */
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
        compose.renderScreen { JournalScreen(repo, testSession()) }
        compose.awaitText("How was your day?")

        compose.onNodeWithText("😄 Great").performScrollTo().performClick().assertIsSelected()
        compose.onNodeWithText("😄 Great").performClick().assertIsNotSelected()

        // A quick-add factor pill is a one-shot "add"; once tapped it is already in the entry's
        // tags, so it drops out of its own suggestion row (ChoicePill(selected = false, Role.Button)).
        compose.onNodeWithText("+ good sleep").assertExists().performScrollTo().performClick()
        compose.onNodeWithText("+ good sleep").assertDoesNotExist()
    }
}
