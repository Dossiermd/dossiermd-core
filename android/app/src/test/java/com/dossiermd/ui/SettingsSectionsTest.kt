package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Twins: web SettingsPage.test.tsx / SettingsShell.test.tsx ↔ iOS SettingsSectionsTests.swift.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SettingsSectionsTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/usage", "{}")
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]""")
            .on("families/$FAMILY_ID/notifications", "[]")
        OfflineState.markOnline()
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null }
    @Test fun everySectionOpensAndReturnsWithoutWriting() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        SETTINGS_SECTIONS.forEach { section ->
            compose.openSettingsSection(section.id)
            compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        }
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun dirtyProfileRejectsRealShellTabExitAndRetainsInput() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { MainShell(vm, vm.auth as AuthState.LoggedIn, foregroundServices = false,
            initialDestination = "settings", homeToday = { java.time.LocalDate.of(2026, 10, 19) }) }
        compose.openSettingsSection("profile")
        compose.onNodeWithText("Display name").performTextReplacement("Draft name")
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).performClick()
        compose.awaitText("Keep editing")
        compose.onNodeWithText("Keep editing").performClick()
        compose.onNodeWithText("Draft name").assertExists()
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }
    @Test fun intimacyHistoryProtectsTheProfileDraftThroughTheRealShell() {
        assertIntimacyHistoryProtectsDraft("profile", "Display name")
    }
    @Test fun intimacyHistoryProtectsTheFamilyDraftThroughTheRealShell() {
        assertIntimacyHistoryProtectsDraft("family", "Family name")
    }
    private fun assertIntimacyHistoryProtectsDraft(panel: String, field: String) {
        api.on("families/$FAMILY_ID/cycle-logs", "[]")
        val session = testSession().copy(featureFlags = mapOf("intimacy_log" to true))
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen { MainShell(vm, vm.auth as AuthState.LoggedIn, foregroundServices = false,
            initialDestination = "settings", homeToday = { java.time.LocalDate.of(2026, 10, 19) }) }
        compose.openSettingsSection(panel)
        compose.onNode(hasText(field) and hasSetTextAction()).performTextReplacement("Unsaved draft")
        fun viewHistory() {
            compose.onNodeWithContentDescription("Add something").performClick()
            compose.onNode(hasText("Intimacy") and hasClickAction() and hasAnyAncestor(isDialog()))
                .performScrollTo().performClick()
            // This action is in the fixed FormDialog body, not the scrollable add sheet.
            compose.onNodeWithText("View intimacy history").assertIsDisplayed().performClick()
        }
        viewHistory()
        compose.awaitText("Keep editing")
        compose.onNodeWithText("Keep editing").performClick()
        compose.onNodeWithText("Unsaved draft").assertExists()
        compose.onNodeWithText("Your logged intimacy days.").assertDoesNotExist()
        viewHistory()
        compose.onNodeWithText("Discard changes").performClick()
        compose.awaitText("Your logged intimacy days.")
        compose.onNodeWithText("Unsaved draft").assertDoesNotExist()
        assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun dirtySectionBackRequiresDeliberateDiscard() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("profile")
        compose.onNodeWithText("Display name").performTextReplacement("Unsaved name")
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.onNodeWithText("Keep editing").performClick()
        compose.onNodeWithText("Unsaved name").assertExists()
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.onNodeWithText("Discard changes").performClick()
        compose.openSettingsSection("profile")
        compose.onNodeWithText("Unsaved name").assertDoesNotExist()
    }
    @Test fun advancedShowsMedicalCodeExplanationAndViewerCannotWrite() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(role = "viewer"))
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("advanced")
        compose.awaitText("Codes identify conditions and tests consistently. Most people can leave this unchanged.")
        compose.awaitText("SNOMED CT")
        compose.onNodeWithText("SNOMED CT").performScrollTo().assertIsNotEnabled()
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }
    @Test fun familyNameIsAnExplicitManagementForm() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(role = "viewer"))
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("family")
        // Disabled fields retain their value semantics, but do not expose the SetText action.
        compose.onNode(hasText("Family name") and hasText("Ellison household")).assertIsNotEnabled()
        compose.onNodeWithText("Save family").assertIsNotEnabled()
        compose.onNodeWithText("Sharing & access").performScrollTo().assertExists()
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }
    @Test fun legacyEmailLinkFromHelpOpensTheLoadedCardWithoutWrites() {
        val session = testSession().copy(featureFlags = mapOf("email_in" to true))
        api.on("me/inbound-address", emailInFixture()).on("me/trusted-senders", "[]")
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen { MainShell(vm, vm.auth as AuthState.LoggedIn, foregroundServices = false,
            initialDestination = Dest.Help.route, homeToday = { java.time.LocalDate.of(2026, 10, 19) }) }
        compose.onNodeWithText("Search help").performTextInput("Forward emails")
        compose.onNode(hasText("Forward emails into DossierMD") and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Settings → Email in").performScrollTo().performClick()
        compose.awaitText(EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsNotEnabled()
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertIsOff()
        compose.onNodeWithContentDescription("Email in").assertIsFocused()
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.onNodeWithText("Notifications & reminders").performScrollTo().assertExists()
        assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun operatorOffEmailAliasOpensNotificationsWithoutAnAddressRead() {
        // Keeps owned management available while receiving is off; viewers still
        // have no editable Email-in card and retain the Notifications heading focus.
        val session = testSession(role = "viewer").copy(featureFlags = mapOf("email_in" to false))
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen { SettingsScreen(vm, session, initialPanel = "email-in") }
        compose.onNode(hasText("Notifications & reminders") and SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.Heading)).assertIsFocused()
        assertTrue(api.requests.none { it.contains("inbound-address") || it.startsWith("PATCH ") })
    }
    @Test fun familySaveWaitsForTheConfirmedFamilyAndKeepsFailedDraft() {
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("family")
        compose.onNode(hasText("Family name") and hasSetTextAction()).performTextReplacement(" New family ")
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
        api.on("units/$FAMILY_ID", "{}", 503)
        compose.onNodeWithText("Save family").performScrollTo().performClick()
        compose.awaitText("Couldn't save. Try again.")
        compose.onNodeWithText(" New family ").assertExists()
        api.on("units/$FAMILY_ID", """{"id":"$FAMILY_ID","name":"New family"}""")
        api.on("me", com.google.gson.Gson().toJson(session.me.copy(units = session.me.units.map { it.copy(name = "New family") })))
        compose.onNodeWithText("Save family").performScrollTo().performClick()
        compose.awaitText("Saved")
        compose.onNodeWithText("Unsaved changes").assertDoesNotExist()
        val body = api.requestBodies.last { it.first == "PATCH" }.third
        assertEquals(com.google.gson.JsonParser.parseString("""{"name":"New family"}"""), com.google.gson.JsonParser.parseString(body))
    }

    @Test fun familiesCardDataActionCannotDropAnUnsavedFamilyName() {
        api.on("auth/close-account/preview", """{"erase":[{"family_id":"$FAMILY_ID","name":"Family","members":1,"records":0,"documents":0}],"shared":[]}""")
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        var data = 0
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session,
            onOpenData = { data++ }) }
        compose.openSettingsSection("family")
        compose.onNode(hasText("Family name") and hasSetTextAction()).performTextReplacement("Draft family")
        // FamiliesCard's action arrives with its preview, after the section heading.
        compose.awaitText("Your data")
        compose.onNodeWithText("Your data").performScrollTo().performClick()
        compose.onNodeWithText("Keep editing").performClick()
        assertEquals(0, data)
        compose.onNodeWithText("Draft family").assertExists()
        compose.onNodeWithText("Your data").performScrollTo().performClick()
        compose.onNodeWithText("Discard changes").performClick()
        assertEquals(1, data)
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }

    @Test fun notificationNavigationAlsoProtectsTheProfileDraft() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { MainShell(vm, vm.auth as AuthState.LoggedIn, foregroundServices = false,
            initialDestination = "settings", homeToday = { java.time.LocalDate.of(2026, 10, 19) }) }
        compose.openSettingsSection("profile")
        compose.onNodeWithText("Display name").performTextReplacement("Draft name")
        compose.runOnIdle { PendingNav.route = "security" }
        compose.awaitText("Keep editing")
        compose.onNodeWithText("Keep editing").performClick()
        compose.onNodeWithText("Draft name").assertExists()
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }

    @Test fun guardRetainsOnStayAndClearsOnlyOnDiscard() {
        val guard = SettingsDraftGuard()
        var left = false
        guard.dirty = true
        guard.requestLeave { left = true }
        assertFalse(left)
        guard.stay()
        assertTrue(guard.dirty)
        guard.requestLeave { left = true }
        guard.discardAndLeave()
        assertTrue(left)
        assertFalse(guard.dirty)
    }
}
