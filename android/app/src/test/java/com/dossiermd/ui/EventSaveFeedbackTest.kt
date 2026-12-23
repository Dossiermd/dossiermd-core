package com.dossiermd.ui

import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** A failed event write is visible at the pinned Save, even at the bottom of a long form. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class EventSaveFeedbackTest {
    @get:Rule val compose = createComposeRule()
    @Before fun setup() { OfflineState.markOnline() }
    @After fun cleanup() { OfflineState.markOnline() }

    @Test fun createKeySurvivesTheSameConfigurationRestoreAsItsDraft() {
        val restoration = StateRestorationTester(compose)
        var key = ""
        restoration.setContent { key = rememberSaveableCreateKey("event-owner") }
        compose.waitForIdle()
        val captured = key
        restoration.emulateSavedInstanceStateRestore()
        compose.runOnIdle { assertEquals(captured, key) }
    }

    @Test fun legacyCreateKeyIsFreshWhenItsPlainDraftDoesNotRestore() {
        val restoration = StateRestorationTester(compose)
        var key = ""
        restoration.setContent { key = rememberCreateKey("plain-draft-owner") }
        compose.waitForIdle()
        val captured = key
        restoration.emulateSavedInstanceStateRestore()
        compose.runOnIdle { assertNotEquals(captured, key) }
    }

    @Test fun eventTitleSurvivesConfigurationRestoreAndConnectivityChanges() {
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                AddEventDialog(listOf(MemberDto("mem-1", "Maya")), "mem-1", {}, {})
            }
        }
        compose.onNodeWithText("Title", substring = false).performTextInput("Appointment draft")
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("Appointment draft", substring = false).assertExists()
        repeat(2) {
            compose.runOnIdle { OfflineState.markOffline(1L) }
            compose.onNodeWithText("Appointment draft", substring = false).assertExists()
            compose.runOnIdle { OfflineState.markOnline() }
            compose.onNodeWithText("Appointment draft", substring = false).assertExists()
        }
    }

    @Test fun saveFailureStaysVisibleBesideSaveAndAnnouncesWithoutLosingInput() {
        compose.renderScreen {
            val write = rememberFormWrite("event")
            AddEventDialog(
                listOf(MemberDto("mem-1", "Maya")), "mem-1", {},
                onSave = { write.run("Could not save this event. Try again.", { error("Could not save this event. Try again.") }, {}) },
                busy = write.busy, error = write.error,
            )
        }
        compose.onNodeWithText("Title", substring = false).performTextInput("Appointment draft")
        compose.onNodeWithText("Every N (blank = no repeat)").performScrollTo()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Could not save this event. Try again.")
        compose.onNodeWithText("Could not save this event. Try again.").assertIsDisplayed()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
        compose.onNodeWithText("Save", substring = false).assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Title", substring = false).performScrollTo()
        compose.onNodeWithText("Appointment draft", substring = false).assertExists()
    }

    @Test fun knownOfflineGatesSaveWhileEventFieldsRemainEditable() {
        compose.runOnIdle { OfflineState.markOffline(1L) }
        compose.renderScreen {
            AddEventDialog(listOf(MemberDto("mem-1", "Maya")), "mem-1", {}, {})
        }
        compose.onNodeWithText("Title", substring = false).performTextInput("Appointment draft")
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Saving needs a connection. Your draft stays here.").assertIsDisplayed()
        compose.onNodeWithText("Appointment draft", substring = false).assertExists()
    }
}
