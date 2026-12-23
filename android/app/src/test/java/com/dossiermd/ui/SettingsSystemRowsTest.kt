package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.JsonParser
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

/**
 * Settings' system rows: where they go, and the two preferences that had no Android surface.
 *
 * The unit row and the Advanced "Plan & limits" row both used to open an inline `PlanUsagePanel`
 * keyed "Plan & data" — a lesser copy of the real screen with no seat roster and no way through to
 * Users, which is why inviting a co-member was impossible from ordinary navigation.
 * Help and Support had no plain entry at
 * all, "Replay setup" had no trigger anywhere in the app although `WelcomeWizard.forceOpen`
 * has always been read, the Advanced disclosure announced no state, and the
 * weekly summary email and the coding system were web-only despite riding the same DTOs.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SettingsSystemRowsTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val usage =
        """{"members_used":4,"users_used":2,"nutrition_units":"metric","preferred_taxonomy":"icd10","hide_past_reminders":true,"caregiver_digest_enabled":false,"digest_email_enabled":false,"storage_used_bytes":0}"""

    @Before fun setup() {
        WelcomeWizard.forceOpen = false
        api = FakeApi().on("$base/usage", usage)
            .on("me", """{"id":"user-1","email":"robert@example.com","display_name":"Robert Ellison","units":[]}""")
    }

    @After fun teardown() {
        try {
            api.stop()
        } finally {
            WelcomeWizard.forceOpen = false
        }
    }

    @Test fun bothPlanRowsOpenTheDedicatedScreenAndNoPanelStandsInForIt() {
        var plan = 0
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session, onOpenPlanUsage = { plan++ }) }
        repeat(2) {
            compose.openSettingsSection("plan")
            compose.onNode(hasText("Plan & limits") and hasClickAction()).performScrollTo().performClick()
            assertEquals(it + 1, plan)
            compose.onNodeWithText("Plan & data").assertDoesNotExist()
            compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        }
    }

    // Feedback goes to the operators of a hosted service; a core-only server
    // (no `feedback` flag) has nowhere to send it, so the card is absent.
    @Test fun feedbackCardShowsWhenTheFeedbackFlagIsOn() {
        renderSecurityPanel(feedback = true)
        compose.onNodeWithText("Send feedback…").performScrollTo().assertExists()
    }

    @Test fun feedbackCardIsAbsentWithoutTheFeedbackFlag() {
        renderSecurityPanel(feedback = false)
        compose.onNodeWithText("Help & support").performScrollTo().assertExists()
        compose.onNodeWithText("Send feedback…").assertDoesNotExist()
    }

    private fun renderSecurityPanel(feedback: Boolean) {
        val session = testSession().copy(featureFlags = mapOf("feedback" to feedback))
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("security")
    }

    private fun policy(terms: String?, privacy: String?) = com.google.gson.Gson().toJson(com.dossiermd.data.AccountPolicyOut(
        minimum_age = 18, terms_version = "1", privacy_version = "1", health_consent_version = "1",
        age_statement = "Age", terms_statement = "Terms statement", health_consent_statement = "Health",
        terms_url = terms, privacy_url = privacy))

    private fun renderIndex(opened: MutableList<String> = mutableListOf()) {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        val handler = object : androidx.compose.ui.platform.UriHandler { override fun openUri(uri: String) { opened += uri } }
        compose.renderScreen {
            androidx.compose.runtime.CompositionLocalProvider(androidx.compose.ui.platform.LocalUriHandler provides handler) {
                SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session)
            }
        }
    }

    // Twins: web SettingsPage.test.tsx ↔ iOS SettingsSectionsTests.
    @Test fun legalRowsOpenThisServersPrivacyPolicyAndTerms() {
        api.on("auth/account-policy", policy("https://health.example/terms", "https://health.example/privacy"))
        val opened = mutableListOf<String>()
        renderIndex(opened)
        compose.awaitText("Privacy policy")
        compose.onNodeWithText("Privacy policy").performScrollTo().performClick()
        compose.onNodeWithText("Terms").performScrollTo().performClick()
        assertEquals(listOf("https://health.example/privacy", "https://health.example/terms"), opened)
    }

    @Test fun aBlankLegalAddressHasNoRow() {
        api.on("auth/account-policy", policy("", "https://health.example/privacy"))
        renderIndex()
        compose.awaitText("Privacy policy")
        compose.onNodeWithText("Terms").assertDoesNotExist()
    }

    @Test fun aServerThatNamesNoDocumentHasNoLegalGroup() {
        api.on("auth/account-policy", policy(null, null))
        assertNoLegalGroup()
    }

    @Test fun aFailedPolicyReadShowsNoLegalGroup() {
        api.on("auth/account-policy", policy("https://health.example/terms", "https://health.example/privacy"), 503)
        assertNoLegalGroup()
    }

    private fun assertNoLegalGroup() {
        renderIndex()
        compose.waitUntil(10_000) { "GET auth/account-policy" in api.requests }
        compose.waitForIdle()
        compose.onNodeWithText("LEGAL").assertDoesNotExist()
        compose.onNodeWithText("Privacy policy").assertDoesNotExist()
    }

    @Test fun accountCarriesManageUsersAndSettingsCarriesHelpAndSupport() {
        var users = 0; var help = 0
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session, onOpenUsers = { users++ }, onOpenHelp = { help++ }) }
        compose.openSettingsSection("family")
        compose.onNodeWithText("People with sign-in access").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.openSettingsSection("security")
        compose.onNodeWithText("Help & support").performScrollTo().performClick()
        assertEquals(listOf(1, 1), listOf(users, help))
    }

    @Test fun aOneLoginUnitDropsTheManageUsersRowAndKeepsHelp() {
        val usage = com.dossiermd.data.UsageOut(members_used = 1, member_seats = 1, users_used = 1, user_seats = 1)
        api.on("$base/usage", com.google.gson.Gson().toJson(usage))
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(usage = usage))
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("family")
        compose.awaitNoLoader()
        compose.onNodeWithText("People with sign-in access").assertDoesNotExist()
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.openSettingsSection("security")
        compose.onNodeWithText("Help & support").performScrollTo().assertIsDisplayed()
    }

    @Test fun recoveryPhraseRowNamesWhereItLands() {
        var security = 0
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session, onOpenSecurity = { security++ }) }
        compose.openSettingsSection("security")
        compose.onNodeWithText("Check your saved phrase on the Security page").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Review your recovery options").assertDoesNotExist()
        compose.onNodeWithText("Recovery phrase").performScrollTo().performClick()
        assertEquals(1, security)
    }

    @Test fun replaySetupArmsTheWelcomeWizardAndSendsTheUserToHome() {
        var replayed = 0
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session, onReplaySetup = { replayed++ }) }
        compose.openSettingsSection("features")
        assertFalse(WelcomeWizard.forceOpen)
        compose.onNodeWithText("Replay setup").performScrollTo().performClick()
        assertTrue("The dashboard opens the wizard from this flag", WelcomeWizard.forceOpen)
        assertEquals(1, replayed)
    }

    @Test fun advancedDisclosureAnnouncesWhetherItIsOpen() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        // Advanced is a section now: opening it exposes a heading and an explicit return action.
        compose.openSettingsSection("advanced")
        compose.onNode(hasText("Advanced") and SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.Heading)).assertExists()
        compose.onNodeWithContentDescription("Back to settings").assertIsDisplayed().performClick()
        compose.onNode(hasText("Advanced") and hasClickAction()).performScrollTo().assertIsDisplayed()
    }

    @Test fun weeklySummaryEmailWritesTheUnitPreference() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.awaitText("Profile")
        compose.openSettingsSection("notifications")
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Weekly summary email").fetchSemanticsNodes().size == 1
        }

        compose.onNodeWithContentDescription("Weekly summary email").assertIsOff()
        api.on("units/$FAMILY_ID", """{"id":"$FAMILY_ID","name":"Ellison household"}""")
        api.on("$base/usage", usage.replace("\"digest_email_enabled\":false", "\"digest_email_enabled\":true"))
        compose.onNodeWithContentDescription("Weekly summary email").performScrollTo().performClick()
        compose.waitUntil(10_000) { api.requests.any { it == "PATCH units/$FAMILY_ID" } }

        val body = api.requestBodies.last { it.first == "PATCH" && it.second == "units/$FAMILY_ID" }.third
        assertEquals(JsonParser.parseString("""{"digest_email_enabled":true}"""), JsonParser.parseString(body))
        compose.awaitText("Saved")
        compose.onNodeWithContentDescription("Weekly summary email").assertIsOn()
        val patch = api.requests.indexOf("PATCH units/$FAMILY_ID")
        assertTrue(api.requests.drop(patch + 1).contains("GET $base/usage"))
    }

    @Test fun codingSystemIsEditableHereAndRejectionLeavesTheStoredValue() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.awaitText("Profile")
        compose.openSettingsSection("advanced")
        compose.awaitText("SNOMED CT")

        compose.onNodeWithText("ICD-10").performScrollTo().assertIsSelected()
        api.on("units/$FAMILY_ID", "{}", 503)
        compose.onNodeWithText("SNOMED CT").performScrollTo().performClick()
        compose.waitUntil(10_000) { api.requests.any { it == "PATCH units/$FAMILY_ID" } }
        compose.awaitText("Couldn't save. Try again.")
        compose.onNodeWithText("Retry: SNOMED CT").assertExists()
        compose.onNodeWithText("ICD-10").assertIsSelected()

        api.on("units/$FAMILY_ID", """{"id":"$FAMILY_ID","name":"Ellison household"}""")
        api.on("$base/usage", usage.replace("\"preferred_taxonomy\":\"icd10\"", "\"preferred_taxonomy\":\"snomed\""))
        compose.onNodeWithText("SNOMED CT").performScrollTo().performClick()
        compose.waitUntil(10_000) {
            api.requests.count { it == "PATCH units/$FAMILY_ID" } == 2
        }
        val body = api.requestBodies.last { it.first == "PATCH" && it.second == "units/$FAMILY_ID" }.third
        assertEquals("snomed", JsonParser.parseString(body).asJsonObject["preferred_taxonomy"].asString)
    }

    @Test fun viewerSeesTheCodingSystemWithoutBeingAbleToChangeIt() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(role = "viewer"))
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.awaitText("Profile")
        compose.openSettingsSection("advanced")
        compose.awaitText("SNOMED CT")

        compose.onNodeWithText("SNOMED CT").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("ICD-10").assertIsSelected()
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }

    @Test fun theFeaturesArgumentOpensTheTogglesDirectly() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen {
            SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session, initialPanel = settingsPanelForArg("features"))
        }
        // No Advanced tap, no Features row tap: the toggles are what the route opened on.
        compose.awaitText("Hide pages you don't need from your menu.")
        compose.onNodeWithText("Journal", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Advanced").assertDoesNotExist()
    }

    @Test fun panelArgumentsAreAWhitelistAndAnythingElseOpensTheRoot() {
        assertEquals("features", settingsPanelForArg("features"))
        assertNull(settingsPanelForArg(null))
        assertNull(settingsPanelForArg(""))
        assertNull(settingsPanelForArg("Close account"))
        assertEquals("settings?panel=features", settingsPanelRoute("features"))
    }
}
