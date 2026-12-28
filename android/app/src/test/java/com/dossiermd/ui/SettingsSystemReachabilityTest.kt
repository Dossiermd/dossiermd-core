package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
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
 * The System journeys through the REAL shell, end to end.
 *
 * Each of these was a dead end on this branch: Users had no navigator but the unreachable
 * Plan & usage screen, so inviting a co-member was impossible; Help and Support were reachable only from a Security button or a
 * notification deep link; and "Manage features" landed on the Settings root, two taps
 * above the toggles it names. A screen-level test cannot catch any
 * of them — the defect is the EDGE, not the screen — so these drive `MainShell` itself.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SettingsSystemReachabilityTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private lateinit var back: androidx.activity.OnBackPressedDispatcher
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        WelcomeWizard.close()
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Maya Ellison","user_id":"user-2"}]""")
            .on("$base/notifications", "[]")
            .on("$base/usage", """{"members_used":2,"member_seats":5,"users_used":2,"user_seats":3,"preferred_taxonomy":"icd10","storage_used_bytes":0}""")
            .on("$base/memberships", """[{"user_id":"user-1","display_name":"Robert Ellison","email":"robert@example.com","role":"owner","is_self":true,"member_id":"mem-1"},{"user_id":"user-2","display_name":"Maya Ellison","email":"maya@example.com","role":"member","is_self":false,"member_id":"mem-2"}]""")
            .on("units/$FAMILY_ID/invitations", "[]")
            .on("support/tickets", "[]")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        WelcomeWizard.close()
        OfflineState.markOnline()
    }

    private fun render(session: Session = testSession(), initialDestination: String? = null) {
        // Devices (and several other System screens) read the session off the view model rather
        // than off the shell's state, so a shell test needs a signed-in one to reach them.
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen {
            back = androidx.activity.compose.LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            DossierMDTheme(mode = ThemeMode.LIGHT) {
                MainShell(
                    vm,
                    vm.auth as AuthState.LoggedIn,
                    foregroundServices = false,
                    initialDestination = initialDestination,
                    homeToday = { java.time.LocalDate.of(2026, 10, 19) },
                )
            }
        }
        if (initialDestination == null) awaitToday(session) else compose.waitForIdle()
    }

    private fun tab(label: String) =
        compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    private fun awaitToday(session: Session) {
        // Solo Today deliberately has no household rail. Wait for its actual screen heading;
        // family journeys still prove the roster loaded before leaving the landing screen.
        if (soloMembers(session.usage)) {
            val heading = hasText("Today", substring = false) and isSelectable().not()
            compose.waitUntil(20_000) { compose.onAllNodes(heading).fetchSemanticsNodes().size == 1 }
            compose.onNode(heading).assertIsDisplayed()
        } else compose.awaitText("Robert")
        tab("Today").assertIsSelected()
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
    }

    private fun openSettings() {
        tab("More").performClick()
        // The More index gives Settings a live, role-aware summary (MoreSummaries.kt).
        compose.awaitText("Owner · appearance and security")
        compose.onNode(hasText("Settings", substring = false) and hasClickAction())
            .performScrollTo().performClick()
        compose.awaitText("Profile")
    }

    @Test fun aboutInSettingsOpensTheOfflineLicenceReader() {
        render()
        openSettings()
        compose.openSettingsSection("security")
        compose.onNodeWithText("Third-party licences", substring = false).performScrollTo().performClick()
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        val intent = org.robolectric.Shadows.shadowOf(app).nextStartedActivity
        org.junit.Assert.assertEquals(com.dossiermd.licences.OpenSourceLicencesActivity::class.java.name,
            intent.component?.className)
    }

    @Test fun healthConnectSourcesRemainReachableThroughYourData() {
        render()
        openSettings()
        compose.onNodeWithText("Apps feeding Health Connect", ignoreCase = true).assertDoesNotExist()
        compose.openSettingsSection("data")
        compose.onNodeWithText("Apps feeding Health Connect", ignoreCase = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("No apps in this phone's last sync").performScrollTo().assertIsDisplayed()
        compose.onNode(hasText("Manage in Health Connect") and hasClickAction())
            .performScrollTo().assertIsDisplayed()
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun anOwnerReachesInviteThroughSettingsPlanAndUsageAndThroughManageUsers() {
        render()
        openSettings()

        // The unit row is the frame's own route to the plan, and the plan's seat roster is
        // what leads to Users.
        compose.openSettingsSection("plan")
        compose.onNode(hasText("Plan & limits") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("One seat spare")
        // The roster and the quota are independent reads; wait for the one under test.
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Maya Ellison", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Can edit", substring = false).assertExists()

        compose.onNodeWithText("Manage", substring = false).performScrollTo().performClick()
        compose.awaitText("People who can sign in to this family")
        compose.onNodeWithText("Invite", substring = false).assertIsDisplayed().performClick()
        compose.awaitText("Invite someone")
        assertTrue(
            "Reaching the invite form must not write: ${api.requests.joinToString()}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    @Test fun manageUsersInSettingsAccountReachesUsersDirectly() {
        render()
        openSettings()

        compose.openSettingsSection("family")
        compose.onNodeWithText("People with sign-in access", substring = false).performScrollTo().performClick()
        compose.awaitText("People who can sign in to this family")
        compose.onNodeWithText("Invite", substring = false).assertIsDisplayed()
    }

    @Test fun helpAndSupportRowReachesANewSupportTicket() {
        render()
        openSettings()

        compose.openSettingsSection("security")
        compose.onNodeWithText("Help & support", substring = false).performScrollTo().performClick()
        compose.awaitText("Contact support")
        compose.onNodeWithText("Contact support", substring = false).performScrollTo().performClick()
        compose.awaitText("New ticket")
        compose.onNodeWithText("New ticket", substring = false).assertIsDisplayed()
    }

    @Test fun manageFeaturesFromASwitchedOffTrackerLandsOnTheToggles() {
        val hidden = testSession().let { it.copy(me = it.me.copy(hidden_features = listOf("cycle"))) }
        render(session = hidden, initialDestination = Dest.Cycle.route)
        compose.awaitText("Cycle tracking is switched off")

        compose.onNodeWithText("Manage features", substring = false).performScrollTo().performClick()

        // The toggles themselves, not the Settings root two taps above them.
        compose.awaitText("Hide pages you don't need from your menu.")
        compose.onNodeWithText("Advanced").assertDoesNotExist()
        compose.onNodeWithContentDescription("Menstrual cycle").performScrollTo().assertIsOff()
    }

    @Test fun securityDevicesRowOpensTheDevicesScreenInsteadOfARosterInsideSecurity() {
        api.on("me/devices", """[{"id":"this","label":"Pixel phone","platform":"android","current":true,"created_at":"2026-08-01T10:00:00Z","last_seen_at":"2026-09-08T10:00:00Z"}]""")
            .on("auth/2fa/status", """{"enabled":false}""")
        render(initialDestination = Dest.Security.route)
        compose.awaitText("Signed-in devices")

        compose.onNodeWithText("Pixel phone", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Signed-in devices", substring = false).performScrollTo().performClick()
        compose.awaitText("Pixel phone")
        compose.onNodeWithText("Where you're signed in", substring = false).assertExists()
    }
    @Test fun settingsAndUsersOpenTheCanonicalPlanWithoutChangingSelectedPerson() {
        api.on("$base/usage", com.google.gson.Gson().toJson(portabilityUsageStates()[0]))
        render(initialDestination = Dest.Settings.route)
        compose.openSettingsSection("plan")
        compose.awaitText("Early access")
        compose.onNodeWithText("Plan & limits").performScrollTo().performClick()
        compose.awaitText("Maya Ellison")
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        compose.onNodeWithText("Manage users").performScrollTo().performClick()
        compose.awaitText("People who can sign in to this family")
        compose.onNodeWithText("Plan & limits").performScrollTo().performClick()
        compose.awaitText("Maya Ellison")
        assertTrue(api.requests.none { it.contains("/billing") || !it.startsWith("GET ") })
    }
    @Test fun soloViewerStillReachesPlanThroughSettings() {
        val usage = portabilityUsageStates()[0].copy(members_used = 1, member_seats = 1, users_used = 1, user_seats = 1)
        api.on("$base/usage", com.google.gson.Gson().toJson(usage))
        render(testSession(role = "viewer", usage = usage), Dest.Settings.route)
        compose.openSettingsSection("plan")
        compose.awaitText("Early access")
        compose.onNodeWithText("Manage users").assertDoesNotExist()
        compose.onNodeWithText("Plan & limits").performScrollTo().performClick()
        compose.awaitText("No seats spare")
        compose.onNodeWithText("Invite a co-member").assertDoesNotExist()
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
    }
    @Test fun legacyPlanUsageStillReachesTheSameBodyAndBackStack() {
        api.on("$base/usage", com.google.gson.Gson().toJson(portabilityUsageStates()[0]))
        render(initialDestination = Dest.PlanUsage.route)
        compose.awaitText("Early access")
        compose.onNodeWithText("Plan & limits").assertExists()
        org.junit.Assert.assertEquals(MORE_ROUTE, tabOwning(Dest.PlanUsage.route))
        org.junit.Assert.assertEquals(MORE_ROUTE, tabOwning(Dest.PlanLimits.route))
        compose.onNodeWithText("Manage users").performScrollTo().performClick()
        compose.awaitText("People who can sign in to this family")
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Early access")
        compose.onNodeWithText("Plan & limits").assertExists()
    }

    @Test fun moreFeaturesAndSettingsShareOneChooserWithoutWriting() {
        val hidden = listOf("cycle", "journal", "future_key")
        val session = testSession().let { it.copy(me = it.me.copy(hidden_features = hidden)) }
        render(session)
        tab("More").performClick()
        compose.onNode(hasText("More features") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Choose features")
        compose.onNodeWithContentDescription("Journal").performScrollTo().assertIsOff()
        compose.onNodeWithText("Back to settings").performClick()
        compose.openSettingsSection("features")
        compose.onNodeWithContentDescription("Journal").performScrollTo().assertIsOff()
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun soloAccountCanReviewExistingGrantsThroughSettings() = accessReview("solo")
    @Test fun familyCanReviewExistingGrantsThroughSettings() = accessReview("family")
    @Test fun unknownUsageCanReviewExistingGrantsThroughSettings() = accessReview("loading")
    @Test fun peopleDowngradeCanReviewExistingGrantsThroughSettings() = accessReview("people-downgrade")
    @Test fun loginsDowngradeCanReviewExistingGrantsThroughSettings() = accessReview("logins-downgrade")
    private fun accessReview(usageCase: String) {
        val usage = installUsage(usageCase)
        api.on("$base/shares/overview", """{"items":[{"id":"con-1","kind":"connection","title":"Other family","status":"active","created_at":"2026-10-19T12:00:00Z"}],"report_schedules":[]}""")
            .on("units/$FAMILY_ID/connections", """[{"id":"con-1","status":"accepted","direction":"outgoing","other_family_id":"other-1","other_family_name":"Other family"}]""")
        val session = testSession(usage = usage).let { it.copy(me = it.me.copy(hidden_features = listOf("connections"))) }
        render(session)
        tab("More").performClick()
        compose.onNodeWithText("Connections", substring = false).assertDoesNotExist()
        if (soloMembers(usage)) compose.onNode(hasText("My profile") and hasClickAction()).assertExists()
        compose.onNode(hasText("Settings") and hasClickAction()).performScrollTo().performClick()
        compose.openSettingsSection("family")
        compose.onNodeWithText("Sharing & access").performScrollTo().performClick()
        compose.awaitText("Shared links")
        // The overview lands after the page header: wait for the row instead of racing the read.
        compose.awaitText("Connected families and record shares")
        compose.onNodeWithText("Connected families and record shares").performScrollTo().performClick()
        compose.onNode(hasText("Other family") and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.awaitText("Disconnect from Other family?")
        compose.onNodeWithText("Keep their people in my tree").assertIsDisplayed()
        compose.onNodeWithText("Remove from my tree").performClick()
        compose.onNodeWithText("Also revoke records you shared with Other family").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("Disconnect from Other family?").assertDoesNotExist()
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.contains("GET units/$FAMILY_ID/connections"))
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun emailInHelpActionOpensNotificationsAndExistingCardWithoutWriting() {
        api.on("me/inbound-address", emailInFixture()).on("me/trusted-senders", "[]")
        render(testSession().copy(featureFlags = mapOf("email_in" to true)))
        tab("More").performClick()
        compose.onNode(hasText("Help", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Search help").performTextInput("Forward emails")
        compose.onNode(hasText("Forward emails into DossierMD") and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Settings → Email in").performScrollTo().performClick()
        compose.awaitText("Notifications & reminders")
        compose.onNodeWithText("Email in", substring = false).performScrollTo().assertIsDisplayed()
        compose.awaitText(EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).performScrollTo().assertIsDisplayed().assertIsNotEnabled()
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertIsOff()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun receivingOffEmailAliasKeepsManagementAndInboxReachable() {
        api.on("me/inbound-address", emailInFixture(enabled = true, available = false))
            .on("me/trusted-senders", """[{"id":"s1","address":"sender@example.test","origin":"own","confirmed":true}]""")
            .on("$base/inbox", "[]")
        render(testSession().copy(featureFlags = mapOf("email_in" to false)))
        tab("More").performClick()
        compose.onNode(hasText("Help", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Search help").performTextInput("Forward emails")
        compose.onNode(hasText("Forward emails into DossierMD") and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Settings → Email in").performScrollTo().performClick()
        compose.awaitText(EMAIL_IN_UNAVAILABLE_NOTE)
        compose.onNodeWithContentDescription("Email in").assertIsFocused()
        compose.awaitText("sender@example.test")
        compose.onNodeWithContentDescription("Remove sender@example.test").performScrollTo().assertIsEnabled()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
        compose.onNodeWithText("forward@example.test").assertDoesNotExist()
        compose.onNodeWithContentDescription("Copy Your address").assertDoesNotExist()
        compose.onNodeWithText("Open Inbox").performScrollTo().performClick()
        compose.awaitText("Nothing to file")
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.contains("GET me/inbound-address"))
        assertTrue(api.requests.contains("GET $base/inbox"))
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun apiKeyManagementRemainsReachableWhenPublicApiIsOff() {
        api.on("me/api-tokens", "[]")
        render(testSession().copy(featureFlags = mapOf("public_api" to false)))
        openSettings()
        compose.openSettingsSection("advanced")
        compose.onNodeWithText("API keys", substring = false).performScrollTo().performClick()
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key", substring = false).assertDoesNotExist()
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.contains("GET me/api-tokens"))
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun medicalHistoryKeepsAnAllergiesReadPathForViewers() {
        render(testSession(role = "viewer"))
        tab("Records").performClick()
        compose.onNode(hasText("Medical history") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Diagnoses, procedures and bounded episodes on one timeline.")
        compose.onNode(hasText("Allergies") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Allergies & intolerances")
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun yourDataKeepsImportAndIntegrationEntryPoints() {
        render()
        tab("More").performClick()
        compose.onNode(hasText("Your data") and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Import data", substring = false).performScrollTo().performClick()
        compose.awaitText("Import")
        compose.runOnIdle { back.onBackPressed() }
        compose.onNodeWithText("Integrations", substring = false).performScrollTo().performClick()
        compose.awaitText("Where readings come from")
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    // Shared pre-package inventory. Primary rows use the real search projection; utilities
    // must use their permanent Settings/Help/context edges. No injected destination.
    private fun everyPrePackageFeatureIsReachable(id: String) {
        val fixture = requireNotNull(javaClass.getResourceAsStream("/settings_navigation_v1.json"))
            .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        val row = fixture["leaves"].asJsonArray.map { it.asJsonObject }.single { it["id"].asString == id }
        api.on("families/$FAMILY_ID/shares/overview", """{"items":[],"report_schedules":[]}""")
            .on("families/$FAMILY_ID/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
            .on("families/$FAMILY_ID/tree/connected", """{"root_logical_id":"mem-1","nodes":[],"edges":[],"units":[]}""")
            .on("families/$FAMILY_ID/family-history", """{"entries":[]}""")
            .on("assistant/status", """{"configured":false,"reachable":false,"chat_provider":"none"}""")
            .on("auth/2fa/status", """{"enabled":false}""")
            .on("me/inbound-address", """{"enabled":false,"address":null}""")
        render(testSession(featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true)))
        for (element in row["android_steps"].asJsonArray) {
            val step = element.asString
            when {
                step.startsWith("tab:") -> tab(step.removePrefix("tab:")).performClick()
                step.startsWith("section:") -> compose.openSettingsSection(step.removePrefix("section:"))
                step == "search" -> compose.onNodeWithContentDescription("Search").performClick()
                else -> {
                    val matcher = hasText(step, substring = false) and hasClickAction()
                    compose.waitUntil(20_000) { compose.onAllNodes(matcher).fetchSemanticsNodes().size == 1 }
                    val node = compose.onNode(matcher)
                    // Pinned shell controls have no scroll ancestor; scroll body rows only.
                    val scrollParent = hasAnyAncestor(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsActions.ScrollBy))
                    if (compose.onAllNodes(matcher and scrollParent).fetchSemanticsNodes().isNotEmpty()) node.performScrollTo()
                    node.assertIsDisplayed().performClick()
                }
            }
        }
        compose.awaitText(row["android_text"].asString)
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue("Navigation must not write: $id", api.requests.all { it.startsWith("GET ") })
    }
    @Test fun journeyHome() = everyPrePackageFeatureIsReachable("home")
    @Test fun journeyPeople() = everyPrePackageFeatureIsReachable("people")
    @Test fun journeyAssistant() = everyPrePackageFeatureIsReachable("assistant")
    @Test fun journeyCaregiver() = everyPrePackageFeatureIsReachable("caregiver")
    @Test fun journeyMeasurements() = everyPrePackageFeatureIsReachable("measurements")
    @Test fun journeyAssessments() = everyPrePackageFeatureIsReachable("assessments")
    @Test fun journeyEpisodes() = everyPrePackageFeatureIsReachable("episodes")
    @Test fun journeySleep() = everyPrePackageFeatureIsReachable("sleep")
    @Test fun journeyJournal() = everyPrePackageFeatureIsReachable("journal")
    @Test fun journeyNutrition() = everyPrePackageFeatureIsReachable("nutrition")
    @Test fun journeyNutritionTrends() = everyPrePackageFeatureIsReachable("nutrition-trends")
    @Test fun journeyMedications() = everyPrePackageFeatureIsReachable("medications")
    @Test fun journeySupplements() = everyPrePackageFeatureIsReachable("supplements")
    @Test fun journeyExercise() = everyPrePackageFeatureIsReachable("exercise")
    @Test fun journeyExerciseStrength() = everyPrePackageFeatureIsReachable("exercise/strength")
    @Test fun journeyExerciseCardio() = everyPrePackageFeatureIsReachable("exercise/cardio")
    @Test fun journeyExerciseClasses() = everyPrePackageFeatureIsReachable("exercise/classes")
    @Test fun journeyExerciseSport() = everyPrePackageFeatureIsReachable("exercise/sport")
    @Test fun journeyTreatments() = everyPrePackageFeatureIsReachable("treatments")
    @Test fun journeyCycle() = everyPrePackageFeatureIsReachable("cycle")
    @Test fun journeyGrowth() = everyPrePackageFeatureIsReachable("growth")
    @Test fun journeyPregnancy() = everyPrePackageFeatureIsReachable("pregnancy")
    @Test fun journeyNewborn() = everyPrePackageFeatureIsReachable("newborn")
    @Test fun journeyMedicalHistory() = everyPrePackageFeatureIsReachable("medical-history")
    @Test fun journeyHubs() = everyPrePackageFeatureIsReachable("hubs")
    @Test fun journeyDocuments() = everyPrePackageFeatureIsReachable("documents")
    @Test fun journeyInbox() = everyPrePackageFeatureIsReachable("inbox")
    @Test fun journeyLabs() = everyPrePackageFeatureIsReachable("labs")
    @Test fun journeyImmunizations() = everyPrePackageFeatureIsReachable("immunizations")
    @Test fun journeyTravel() = everyPrePackageFeatureIsReachable("travel")
    @Test fun journeyScreening() = everyPrePackageFeatureIsReachable("screening")
    @Test fun journeyInsurance() = everyPrePackageFeatureIsReachable("insurance")
    @Test fun journeyGenetics() = everyPrePackageFeatureIsReachable("genetics")
    @Test fun journeyCareTeam() = everyPrePackageFeatureIsReachable("care-team")
    @Test fun journeyFamilyHistory() = everyPrePackageFeatureIsReachable("family-history")
    @Test fun journeyCalendar() = everyPrePackageFeatureIsReachable("calendar")
    @Test fun journeyConnections() = everyPrePackageFeatureIsReachable("connections")
    @Test fun journeyReports() = everyPrePackageFeatureIsReachable("reports")
    @Test fun journeyYearReview() = everyPrePackageFeatureIsReachable("year-review")
    @Test fun journeyDataQuality() = everyPrePackageFeatureIsReachable("data-quality")
    @Test fun journeyYourData() = everyPrePackageFeatureIsReachable("your-data")
    @Test fun journeyAllergies() = everyPrePackageFeatureIsReachable("allergies")
    @Test fun journeyReminders() = everyPrePackageFeatureIsReachable("reminders")
    @Test fun journeyNotifications() = everyPrePackageFeatureIsReachable("notifications")
    @Test fun journeySharing() = everyPrePackageFeatureIsReachable("sharing")
    @Test fun journeyUsers() = everyPrePackageFeatureIsReachable("users")
    @Test fun journeyIntegrations() = everyPrePackageFeatureIsReachable("integrations")
    @Test fun journeyImportData() = everyPrePackageFeatureIsReachable("import-data")
    @Test fun journeyAudit() = everyPrePackageFeatureIsReachable("audit")
    @Test fun journeySupport() = everyPrePackageFeatureIsReachable("support")
    @Test fun journeySettings() = everyPrePackageFeatureIsReachable("settings")
    @Test fun journeyHelp() = everyPrePackageFeatureIsReachable("help")
    @Test fun journeySecurity() = everyPrePackageFeatureIsReachable("security")
    @Test fun journeyDeveloper() = everyPrePackageFeatureIsReachable("developer")
    @Test fun journeyPlan() = everyPrePackageFeatureIsReachable("plan")
    @Test fun journeyDevices() = everyPrePackageFeatureIsReachable("devices")
    @Test fun journeyMe() = everyPrePackageFeatureIsReachable("me")
    @Test fun journeySearch() = everyPrePackageFeatureIsReachable("search")
    @Test fun journeyHealth() = everyPrePackageFeatureIsReachable("health")
    @Test fun journeyFamilyTree() = everyPrePackageFeatureIsReachable("family-tree")
    @Test fun journeyAllEntries() = everyPrePackageFeatureIsReachable("all-entries")

    private fun installUsage(usageCase: String): com.dossiermd.data.UsageOut? {
        val fixture = requireNotNull(javaClass.getResourceAsStream("/settings_navigation_v1.json"))
            .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        val row = fixture["usage_cases"].asJsonArray.map { it.asJsonObject }.firstOrNull { it["id"].asString == usageCase }
        val usage = row?.let { com.google.gson.Gson().fromJson(it, com.dossiermd.data.UsageOut::class.java) }
        api.on("$base/usage", row?.toString() ?: "{}", if (usageCase == "loading") 503 else 200)
        if (row?.get("soloMembers")?.asBoolean == true) {
            api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]""")
        }
        return usage
    }

    private fun shellMountAndSectionNavigationNeverPatchHiddenList(usageCase: String) {
        val usage = installUsage(usageCase)
        val hidden = listOf("cycle", "journal", "future_key")
        val session = testSession(usage = usage).let { it.copy(me = it.me.copy(hidden_features = hidden)) }
        api.on("me", com.google.gson.Gson().toJson(session.me))
        render(session)
        openSettings()
        SETTINGS_SECTIONS.forEach { section ->
            compose.openSettingsSection(section.id)
            compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        }
        compose.openSettingsSection("family")
        compose.onNodeWithText("Sharing & access").performScrollTo().assertExists()
        org.junit.Assert.assertEquals(hidden, session.me.hidden_features)
        org.junit.Assert.assertEquals("mem-1", ActivePerson.memberId)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun shellNavigationNeverWritesSolo() = shellMountAndSectionNavigationNeverPatchHiddenList("solo")
    @Test fun shellNavigationNeverWritesFamily() = shellMountAndSectionNavigationNeverPatchHiddenList("family")
    @Test fun shellNavigationNeverWritesUnknownUsage() = shellMountAndSectionNavigationNeverPatchHiddenList("loading")
    @Test fun shellNavigationNeverWritesPeopleDowngrade() = shellMountAndSectionNavigationNeverPatchHiddenList("people-downgrade")
    @Test fun shellNavigationNeverWritesLoginsDowngrade() = shellMountAndSectionNavigationNeverPatchHiddenList("logins-downgrade")

    @Test fun viewerCanChooseMenuThenReachTheEnabledTracker() = chooseThenOpen("family", "viewer")
    @Test fun chooserReopensTheTrackerForSolo() = chooseThenOpen("solo", "owner")
    @Test fun chooserReopensTheTrackerForFamily() = chooseThenOpen("family", "owner")
    @Test fun chooserReopensTheTrackerForUnknownUsage() = chooseThenOpen("loading", "owner")
    @Test fun chooserReopensTheTrackerForPeopleDowngrade() = chooseThenOpen("people-downgrade", "owner")
    @Test fun chooserReopensTheTrackerForLoginsDowngrade() = chooseThenOpen("logins-downgrade", "owner")
    private fun chooseThenOpen(usageCase: String, role: String) {
        val usage = installUsage(usageCase)
        val initial = testSession(role = role, usage = usage).let { it.copy(me = it.me.copy(hidden_features = listOf("journal", "future_key"))) }
        val confirmed = initial.me.copy(hidden_features = listOf("future_key"))
        api.onMethod("me", "GET", com.google.gson.Gson().toJson(initial.me))
        api.onQuery("feature-flags", mapOf("family_id" to FAMILY_ID), com.google.gson.Gson().toJson(initial.featureFlags))
        api.onMethod("me", "PATCH", com.google.gson.Gson().toJson(confirmed))
        val vm = compose.loggedInTestViewModel(api.repository(), initial)
        compose.renderScreen { MainShell(vm, vm.auth as AuthState.LoggedIn, foregroundServices = false,
            initialDestination = null, homeToday = { java.time.LocalDate.of(2026, 10, 19) }) }
        awaitToday(initial)
        tab("More").performClick()
        compose.onNode(hasText("More features") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Menu features")
        compose.onNodeWithContentDescription("Journal").performScrollTo().performClick()
        compose.waitForSessionCondition { (vm.auth as AuthState.LoggedIn).session.me.hidden_features == listOf("future_key") }
        tab("Track").performClick()
        compose.onNode(hasText("Journal") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Journal")
        org.junit.Assert.assertEquals(1, api.requests.count { it == "PATCH me" })
        assertTrue(api.requests.all { it.startsWith("GET ") || it == "PATCH me" })
    }

    @Test fun searchUsesTheSamePrimaryProjection() {
        render()
        compose.onNodeWithContentDescription("Search").performClick()
        compose.awaitText("Go to")
        compose.onNode(hasText("Allergies") and hasClickAction()).assertDoesNotExist()
        compose.onNode(hasText("Activity log") and hasClickAction()).assertDoesNotExist()
        compose.onNode(hasText("More features") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Menu features")
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun operatorOffCannotBeReenabled() {
        render(testSession().copy(featureFlags = mapOf("journal" to false, "support" to false)))
        tab("More").performClick()
        compose.onNode(hasText("More features") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Menu features")
        compose.onNodeWithContentDescription("Journal").assertDoesNotExist()
        tab("More").performClick()
        compose.onNode(hasText("Help", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Search help")
        compose.onNodeWithText("Contact support").assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

}
