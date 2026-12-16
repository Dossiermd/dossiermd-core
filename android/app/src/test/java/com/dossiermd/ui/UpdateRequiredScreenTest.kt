package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.ClientUpgradeState
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UPDATE_REQUIRED_BODY_ANDROID
import com.dossiermd.data.UPDATE_REQUIRED_CHECK_AGAIN
import com.dossiermd.data.UPDATE_REQUIRED_CHECK_FAILED
import com.dossiermd.data.UPDATE_REQUIRED_KEPT_NOTE
import com.dossiermd.data.UPDATE_REQUIRED_OPEN_STORE_ANDROID
import com.dossiermd.data.UPDATE_REQUIRED_STILL
import com.dossiermd.data.UPDATE_REQUIRED_TITLE
import kotlinx.coroutines.runBlocking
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
import org.robolectric.shadows.ShadowLooper

/**
 * The blocking "Update required" screen (ADR-0062): shown by the root instead of everything else
 * while [ClientUpgradeState] is set, with the fixture's copy, and it only ever opens the store or
 * asks again. It never signs out and never clears anything.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class UpdateRequiredScreenTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private var api: FakeApi? = null

    @Before fun raise() = ClientUpgradeState.raise()

    @After fun teardown() {
        ClientUpgradeState.clear()
        api?.stop()
    }

    private fun shown() = compose.onAllNodesWithTag("update.required").fetchSemanticsNodes().isNotEmpty()

    private fun awaitUi(condition: () -> Boolean) = compose.waitUntil(10_000) {
        ShadowLooper.idleMainLooper()
        androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
        condition()
    }

    @Test fun itShowsTheFixedCopyAndOpensTheStoreForThisAppOnly() {
        var opened = 0
        compose.renderScreen { UpdateRequiredScreen(check = { null }, onOpenStore = { opened++ }) }

        compose.onNodeWithTag("update.required").assertExists()
        compose.onNodeWithText(UPDATE_REQUIRED_TITLE).assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading))
        compose.onNodeWithText(UPDATE_REQUIRED_BODY_ANDROID).assertExists()
        compose.onNodeWithText(UPDATE_REQUIRED_KEPT_NOTE).assertExists()
        compose.onNodeWithText(UPDATE_REQUIRED_CHECK_AGAIN).performScrollTo().assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText(UPDATE_REQUIRED_OPEN_STORE_ANDROID).performScrollTo().assertIsDisplayed().performClick()
        assertEquals(1, opened)
        assertTrue("opening the store does not dismiss the screen", ClientUpgradeState.required)

        // The link is built from the app's own package name, the store app first.
        assertEquals(
            listOf("market://details?id=com.dossiermd", "https://play.google.com/store/apps/details?id=com.dossiermd"),
            storeListingUris("com.dossiermd"),
        )
    }

    @Test fun checkAgainStillBelowTheFloorSaysSoAndStays() {
        compose.renderScreen { UpdateRequiredScreen(check = { true }, onOpenStore = {}) }
        compose.onNodeWithTag("update.check").performScrollTo().performClick()
        awaitUi { compose.countOf(UPDATE_REQUIRED_STILL) > 0 }
        assertTrue(ClientUpgradeState.required)
        compose.onNodeWithTag("update.check").assertIsEnabled()
    }

    @Test fun checkAgainThatCannotReadThePolicySaysSoAndStays() {
        compose.renderScreen { UpdateRequiredScreen(check = { null }, onOpenStore = {}) }
        compose.onNodeWithTag("update.check").performScrollTo().performClick()
        awaitUi { compose.countOf(UPDATE_REQUIRED_CHECK_FAILED) > 0 }
        assertTrue(ClientUpgradeState.required)
    }

    @Test fun checkAgainAtOrAboveTheFloorClearsTheState() {
        compose.renderScreen { UpdateRequiredScreen(check = { false }, onOpenStore = {}) }
        compose.onNodeWithTag("update.check").performScrollTo().performClick()
        awaitUi { !ClientUpgradeState.required }
        assertEquals(0, compose.countOf(UPDATE_REQUIRED_STILL))
        assertEquals(0, compose.countOf(UPDATE_REQUIRED_CHECK_FAILED))
    }

    @Test fun viewOfflineCopyIsOfferedOnlyWhenThereIsSomethingToView() {
        compose.renderScreen { UpdateRequiredScreen(check = { null }, onOpenStore = {}, canViewOffline = { false }) }
        compose.onNodeWithText(UPDATE_REQUIRED_TITLE).assertExists()
        compose.waitForIdle()
        assertEquals(0, compose.onAllNodesWithTag("update.offline").fetchSemanticsNodes().size)
        assertFalse(ClientUpgradeState.viewingOffline)
    }

    @Test fun viewOfflineCopyEntersTheKnownOfflineModeAndKeepsTheUpdateRequired() {
        compose.renderScreen { UpdateRequiredScreen(check = { null }, onOpenStore = {}, canViewOffline = { true }) }
        awaitUi { compose.onAllNodesWithTag("update.offline").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(com.dossiermd.data.UPDATE_REQUIRED_VIEW_OFFLINE).performScrollTo().performClick()
        awaitUi { ClientUpgradeState.viewingOffline }
        assertTrue("the update is still required", ClientUpgradeState.required)
        assertTrue("reads must come from the vault", OfflineState.offline)
        OfflineState.markOnline()
    }

    @Test fun theRootRuleHasThreeStates() {
        // Not required: the normal app. Required: the screen. Viewing offline: the app again,
        // but never the sign-in form (nothing may be sent, so there is nothing to sign in with).
        assertFalse(showsUpdateRequired(required = false, viewingOffline = false, signedOut = false))
        assertFalse(showsUpdateRequired(required = false, viewingOffline = false, signedOut = true))
        assertTrue(showsUpdateRequired(required = true, viewingOffline = false, signedOut = false))
        assertTrue(showsUpdateRequired(required = true, viewingOffline = false, signedOut = true))
        assertFalse(showsUpdateRequired(required = true, viewingOffline = true, signedOut = false))
        assertTrue(showsUpdateRequired(required = true, viewingOffline = true, signedOut = true))
        // The flags: viewing needs a required update, raise() leaves it, clear() resets both.
        ClientUpgradeState.clear()
        ClientUpgradeState.viewOffline()
        assertFalse(ClientUpgradeState.viewingOffline)
        ClientUpgradeState.raise()
        ClientUpgradeState.viewOffline()
        ClientUpgradeState.raise()
        assertTrue(ClientUpgradeState.viewingOffline)
        ClientUpgradeState.leaveOffline()
        assertTrue(ClientUpgradeState.required)
        assertFalse(ClientUpgradeState.viewingOffline)
        ClientUpgradeState.viewOffline()
        ClientUpgradeState.clear()
        assertFalse(ClientUpgradeState.required || ClientUpgradeState.viewingOffline)
    }

    /** Viewing offline never bypasses the app lock: the root shows the lock screen, not the shell. */
    @Test fun theRootShowsTheLockScreenFirstWhileViewingOffline() {
        val api = FakeApi().also { this.api = it }
        val repo = api.repository()
        compose.clearSessionStore(repo.tokens)
        // A real PIN-armed session with its memory cleared: the cold start opens locked.
        compose.runSessionIo {
            com.dossiermd.data.NativeRefreshFixtures.armPinSession(repo.tokens)
            repo.tokens.clearMemory()
        }
        val vm = testViewModel(repo)
        awaitUi { vm.locked }
        ClientUpgradeState.viewOffline()
        val before = api.requests.size

        compose.renderScreen { AppRootContent(vm) }

        awaitUi { !shown() }
        compose.awaitText("Enter your PIN to continue.")
        assertTrue("viewing offline unlocked the app", vm.locked)
        assertEquals(0, compose.onAllNodesWithTag("update.offline.banner").fetchSemanticsNodes().size)
        assertEquals(emptyList<String>(), api.requests.toList().drop(before))
    }

    /** The banner replaces the ordinary offline banner, and its action goes back to the screen. */
    @Test fun theOfflineBannerIsReplacedAndItsActionReturnsToTheScreen() {
        ClientUpgradeState.viewOffline()
        OfflineState.markOffline(1_788_851_100_000L)
        try {
            compose.renderScreen {
                androidx.compose.foundation.layout.Column {
                    ShellOfflineBanner(queue = null, retrying = false, onRetry = {})
                    if (showsUpdateRequired(ClientUpgradeState.required, ClientUpgradeState.viewingOffline, signedOut = false)) {
                        UpdateRequiredScreen(check = { null }, onOpenStore = {})
                    }
                }
            }
            compose.onNodeWithText(com.dossiermd.data.UPDATE_REQUIRED_OFFLINE_BANNER)
                .assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.LiveRegion))
            assertEquals("both banners are showing", 0, compose.countOf("Retry"))
            compose.onNodeWithText("Offline ·", substring = true).assertDoesNotExist()
            assertFalse(shown())

            compose.onNodeWithTag("update.offline.back").assert(androidx.compose.ui.test.hasText(com.dossiermd.data.UPDATE_REQUIRED_OFFLINE_BACK)).performClick()
            awaitUi { shown() }
            assertFalse(ClientUpgradeState.viewingOffline)
            assertTrue(ClientUpgradeState.required)
            // Back on the screen the ordinary offline banner is the shell's again, not this one.
            assertEquals(0, compose.countOf(com.dossiermd.data.UPDATE_REQUIRED_OFFLINE_BANNER))
        } finally {
            OfflineState.markOnline()
        }
    }

    /** The root, signed in: the screen replaces the shell, reads only the public policy, and
     *  leaves the session exactly as it was. Clearing the state gives the app back. */
    @Test fun theRootShowsItInsteadOfEverythingAndTouchesNoSessionData() {
        val api = FakeApi().also { this.api = it }
            .on("client-policy", """{"minimum_versions":{"web":null,"android":"999.0","ios":null}}""")
        val repo = api.repository()
        compose.clearSessionStore(repo.tokens)
        val vm = testViewModel(repo)
        awaitUi { vm.auth == AuthState.LoggedOut }
        compose.runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
        val owner = repo.tokens.refreshOwner()
        val generation = repo.tokens.sessionOwnerGeneration()
        val before = api.requests.size

        compose.renderScreen { AppRootContent(vm) }

        compose.onNodeWithTag("update.required").assertExists()
        // Over the sign-in screen: none of it is composed.
        assertEquals(0, compose.countOf("Sign in"))
        compose.onNodeWithTag("update.check").performScrollTo().performClick()
        awaitUi { compose.countOf(UPDATE_REQUIRED_STILL) > 0 }
        assertTrue(shown())
        assertEquals(listOf("GET client-policy"), api.requests.toList().drop(before))
        assertEquals("the stored credentials changed", owner, repo.tokens.refreshOwner())
        assertEquals("the session generation moved", generation, repo.tokens.sessionOwnerGeneration())
        assertTrue("the session ended", runBlocking { repo.hasSession() })

        // The server accepts this build again: Check again gives the app back.
        api.on("client-policy", """{"minimum_versions":{"web":null,"android":null,"ios":null}}""")
        compose.onNodeWithTag("update.check").performScrollTo().performClick()
        awaitUi { !ClientUpgradeState.required }
        awaitUi { !shown() }
        assertEquals(owner, repo.tokens.refreshOwner())
        assertFalse(ClientUpgradeState.required)
    }
}
