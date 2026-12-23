package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import android.content.res.Configuration
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.unit.dp
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.assertFalse
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Real production navigation and screens; permission prompts/background services are outside this UI test. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ActualShellRedesignTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private var strictPeopleFixture = false
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        api = FakeApi()
        ActivePerson.memberId = "mem-1"; PendingAdd.target = null; PendingNav.route = null
        // Pin the date/time presentation this class's goldens were recorded under. These are
        // PROCESS globals and 18 test classes set them without restoring, so whatever ran before
        // us in the fork otherwise decides how our frames render dates — which showed up as
        // `people-adaptive-840-person-pane` and `actual-shell-feature-off-cycle` failing in a full
        // run while verifying clean in isolation. Defending the victim is deterministic; waiting
        // for every leaker to be fixed is not.
        DateFormatPrefs.timeZone = null
        DateFormatPrefs.dateStyle = "auto"
        DateFormatPrefs.timeStyle = "auto"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
        api.on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}""")
        api.on("$base/notifications", "[]").on("$base/usage", "{}")
        // The person page and Today read the measurement summary; with no personal range the
        // server delivers the general blood pressure reference.
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
    }
    @After fun close() {
        try {
            if (strictPeopleFixture) api.assertNoUnmatchedRequests()
        } finally {
            api.stop(); PendingNav.route = null; PendingAdd.target = null; ActivePerson.memberId = null
        }
    }
    /** Noon on the measurement fixture's newest day, so that its captures show the same dates every day. */
    private val fixtureNoon = { java.time.Instant.parse("2026-09-08T12:00:00Z").toEpochMilli() }

    private fun render(
        session: Session = testSession(),
        width: Int = 412,
        height: Int = 900,
        scale: Float = 1f,
        contrast: Boolean = false,
        theme: ThemeMode = ThemeMode.LIGHT,
        initialDestination: String? = null,
        nowMillis: () -> Long = System::currentTimeMillis,
    ) {
        api.onQuery("feature-flags", mapOf("family_id" to session.activeFamilyId), com.google.gson.Gson().toJson(session.featureFlags))
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(widthDp = width, heightDp = height, fontScale = scale) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            DossierMDTheme(mode = theme, highContrast = contrast) {
                    MainShell(
                        vm,
                        vm.auth as AuthState.LoggedIn,
                        foregroundServices = false,
                        initialDestination = initialDestination,
                        homeToday = { java.time.Instant.ofEpochMilli(nowMillis()).atZone(displayZone()).toLocalDate() },
                        nowMillis = nowMillis,
                    )
            }
        }
        // The shell starts on Today for everyone (it used to start on Me for a returning account).
        // Today's title names neither the household nor the signed-in person, so the roster landing
        // is proved by the household rail's own first name.
        if (initialDestination == null) compose.awaitText("Robert") else compose.waitForIdle()
    }

    @Test fun inboxOpensFromRecordsWithFullWaitingBadgeAndBackReturnsToRecords() {
        api.on("$base/inbox/counts", """{"ready":110,"held":5,"failed":5,"processing":9}""")
            .on("$base/inbox", "[]")
            .on("$base/records", "[]").on("$base/supplements", "[]").on("$base/lab-panels", "[]")
            .on("$base/documents", "[]").on("$base/collections", "[]")
        render(session = testSession().copy(featureFlags = mapOf("email_in" to true)))
        tab("Records").performClick()
        compose.awaitText("RESULTS & FILES")
        compose.onNode(hasText("Inbox", substring = false) and hasClickAction()).performScrollTo()
        // The badge comes from its own `inbox/counts` read, which can land after the index has
        // drawn (it did on CI's slower runner), so wait for it rather than assert straight away.
        compose.waitUntil(20_000) {
            compose.onAllNodesWithContentDescription("120 waiting").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("120 waiting").assertExists()
        compose.onNodeWithText("99+", useUnmergedTree = true).assertExists()
        compose.onNode(hasText("Inbox", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Nothing to file")
        tab("Records").assertIsSelected()
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("RESULTS & FILES")
        assertFalse(api.requestBodies.any { it.first == "POST" })
    }

    @Test fun documentItemRouteIsClosedWhenOperatorFlagIsAbsent() {
        render(session = testSession(featureFlags = TEST_FEATURE_FLAGS - "documents"), initialDestination = "document/doc-1")
        compose.awaitText("Robert")
        assertFalse(api.requests.any { it.contains("/documents") })
    }

    @Test fun documentItemRouteHiddenByUserOffersManageFeaturesWithoutReadingDocument() {
        val current = testSession()
        render(session = current.copy(me = current.me.copy(hidden_features = listOf("documents"))), initialDestination = "document/doc-1")
        compose.awaitText("Manage features")
        assertFalse(api.requests.any { it.contains("/documents") })
    }

    private fun tab(label: String) = compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())
    /** More's first heading: the index has drawn. */
    private val moreReady = "HOUSEHOLD"
    /** People left the bar; its front door is More › Household. */
    private fun openPeople() {
        tab("More").performClick()
        compose.awaitText(moreReady)
        compose.onNode(hasText("People", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Maya Ellison")
    }
    private fun awaitMoreSummaries() = compose.waitUntil(20_000) {
        compose.onAllNodesWithText("Loading summary…").fetchSemanticsNodes().isEmpty()
    }
    private fun addPeopleDetailFixtures() {
        strictPeopleFixture = true
        api.strict()
        api.on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"relationship_label":"Self profile"}""")
        api.on("$base/members/mem-2", """{"id":"mem-2","display_name":"Maya Ellison","relationship_label":"Daughter detail"}""")
        // Explicit production PersonScreen reads, including its expanded profile and the
        // Home route used by the existing shell-Back/restoration tests. No permissive [] fallback.
        listOf(
            "relationships", "measurements", "metric-ranges", "lab-panels", "records",
            "documents", "supplements", "supplement-intakes", "collections", "sleep-entries",
            "cycle-logs", "pregnancies", "food-entries", "workout-sessions", "events",
            "assessments", "intake-submissions", "doses", "measurement-annotations",
            "genetic-variants",
        ).forEach { api.on("$base/$it", "[]") }
        // Today's own day reads (the shell starts there), and More's live summaries (People's
        // front door is More › Household).
        listOf("treatment-cycles", "newborn-logs", "health-sources", "integrations").forEach { api.on("$base/$it", "[]") }
        api.on("$base/shares/overview", """{"items":[]}""")
        api.on("units/$FAMILY_ID/connections", "[]")
        api.on("support/tickets", "[]")
        api.on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
        api.on("$base/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Use local emergency services."}}""")
        api.on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
        listOf("mem-1", "mem-2").forEach { member ->
            api.on("$base/members/$member/hereditary-risk", "[]")
            api.on("$base/members/$member/social-history", """{"member_id":"$member"}""")
            api.on("$base/members/$member/weight-goal", """{"member_id":"$member","target_value":70,"unit":"kg","active":false}""")
            api.onQuery("$base/cycle-preference", mapOf("member_id" to member),
                """{"member_id":"$member","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""")
            api.onQuery("$base/nutrition-goal", mapOf("member_id" to member),
                """{"member_id":"$member","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}}""")
            api.onQuery("$base/workout-goal", mapOf("member_id" to member),
                """{"member_id":"$member","weekly_sessions_target":3,"weekly_active_minutes_target":150}""")
        }
    }
    @Test fun addDismissalRetainsActualMoreDestination() {
        render()
        tab("More").performClick()
        compose.awaitText(moreReady)
        awaitMoreSummaries()
        tab("More").assertIsSelected()
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("Add something")
        compose.onNodeWithText("For Robert Ellison", substring = true).assertExists()
        compose.onNode(isDialog()).performTouchInput { click(androidx.compose.ui.geometry.Offset(4f, 4f)) }
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        tab("More").assertIsSelected()
        compose.onNodeWithText(moreReady).assertExists()
        compose.onNodeWithText("Household, schedule, sharing, data and settings", substring = false).assertExists()
        compose.capture("actual-shell-more-after-add")
    }
    @Test fun addDismissalRestoresTheShellActionAndSelectedTab() {
        render()
        assertAddReturn()
        compose.capture("focus-targets-phone-light")
    }

    @Test fun railAddReturnsInDarkMode() {
        render(width = 600, height = 900, theme = ThemeMode.DARK)
        assertAddReturn()
        compose.capture("focus-targets-rail-dark")
    }

    @Test fun largeHighContrastAddReturnsWithoutBecomingASelectedTab() {
        render(scale = 2f, contrast = true)
        // At 2.0x the add sheet fills the window, leaving no scrim to tap: swipe it away instead.
        assertAddReturn(swipeToDismiss = true)
        compose.capture("focus-targets-phone-high-contrast-large")
    }

    @Test fun paneAndLandscapeExposeOneNavigationCollection() {
        render(width = 840, height = 412)
        assertAddReturn()
    }

    @Test fun openAddSurvivesPhoneRailResizeWithOneSelectedCollectionAndHeadingFallback() {
        var width by mutableStateOf(412)
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            val config = Configuration(LocalConfiguration.current).apply { screenWidthDp = width }
            CompositionLocalProvider(LocalConfiguration provides config) {
                Box(Modifier.width(width.dp)) {
                    MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false)
                }
            }
        }
        compose.awaitText("Robert")
        tab("More").performClick()
        compose.awaitText(moreReady)
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("Add something")
        compose.runOnIdle { width = 600 }
        compose.onNode(isDialog()).performTouchInput { click(androidx.compose.ui.geometry.Offset(4f, 4f)) }
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNode(hasText("More") and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading)).assertIsFocused()
        compose.onAllNodes(SemanticsMatcher.keyIsDefined(SemanticsProperties.SelectableGroup)).assertCountEquals(1)
        tab("More").assertIsSelected()
        compose.runOnIdle { width = 412 }
        compose.onAllNodes(SemanticsMatcher.keyIsDefined(SemanticsProperties.SelectableGroup)).assertCountEquals(1)
        tab("More").assertIsSelected()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    private fun assertAddReturn(swipeToDismiss: Boolean = false) {
        tab("More").performClick()
        compose.awaitText(moreReady)
        awaitMoreSummaries()
        val add = compose.onNodeWithContentDescription("Add something")
        add.assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button))
        add.assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.Selected))
        add.assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)
        add.performClick()
        compose.awaitText("Add something")
        if (swipeToDismiss) {
            compose.onNode(isDialog()).performTouchInput { swipeDown() }
        } else {
            compose.onNode(isDialog()).performTouchInput { click(androidx.compose.ui.geometry.Offset(4f, 4f)) }
        }
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        add.assertIsFocused()
        tab("More").assertIsSelected()
        val tabRole = SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Tab)
        compose.onAllNodes(tabRole and isSelected()).assertCountEquals(1)
        compose.onAllNodes(SemanticsMatcher.keyIsDefined(SemanticsProperties.SelectableGroup)).assertCountEquals(1)
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    @Test fun largeRegimenActionsRetainNamesAndMinimumTargets() {
        api.withMedicationIntegrationFixture(java.time.LocalDate.of(2026, 9, 7))
        render(scale = 2f, contrast = true, initialDestination = "medications/mem-1")
        compose.awaitText("Metformin 500 mg")
        compose.onNode(hasContentDescription("Metformin 500 mg", substring = true) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Earlier…")
        compose.onNodeWithText("Earlier…").assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)
        compose.onNodeWithText("Log dose").assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)
        compose.capture("focus-targets-regimen-large")
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    @Test fun environmentBadgeShowsInTheShellStripEvenOnAnEditableSession() {
        // `ShellStatusStrip` used to return before it could ever show the badge, because it
        // bailed out on `editable` first — so a full read/write session on staging (or, in a
        // debug build, any environment) carried no tell at all, unlike the login screen's own
        // badge. The badge check is now independent of `editable`.
        //
        // `MainViewModel.apiEnv` mirrors the process-global `ApiEnvironment.current` at
        // construction time and has a private setter (changed only via the logged-out
        // `switchEnvironment`), so the fixed environment for this test is set through
        // `ApiEnvironment.set` BEFORE the view model exists — restored after, since it is a
        // process global other test classes read too (like this file's own `DateFormatPrefs` note
        // above).
        val original = com.dossiermd.data.ApiEnvironment.current
        com.dossiermd.data.ApiEnvironment.set(com.dossiermd.data.ApiEnv.STAGING)
        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen(widthDp = 412, heightDp = 900) {
                DossierMDTheme(mode = ThemeMode.LIGHT) {
                    MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false)
                }
            }
            compose.awaitText("Robert")
            compose.onNodeWithText("STAGING").assertExists()
        } finally {
            com.dossiermd.data.ApiEnvironment.set(original)
        }
    }
    @Test fun selfHiddenCycleUsesCanonicalRecoveryAndKeepsSettingsReachable() {
        val session = testSession().let { it.copy(me = it.me.copy(hidden_features = listOf("cycle"))) }
        render(session = session, initialDestination = Dest.Cycle.route)
        compose.awaitText("Cycle tracking is switched off")
        compose.onNodeWithText("Nothing has been deleted", substring = true).assertExists()
        compose.onNodeWithText("Turn Cycle on").assertIsEnabled()
        tab("Track").assertIsSelected()
        // The header's person chip follows the roster read: capture only once it is drawn.
        compose.awaitText("Robert")
        compose.capture("actual-shell-feature-off-cycle")
        compose.onNodeWithText("Manage features").performClick()
        // The affordance deep-links to the toggles
        // (`settings?panel=features`), not the Settings root two taps above them. The panel still
        // names the surface it belongs to through its header eyebrow, so "settings reachable"
        // is proved on the screen the user actually lands on.
        compose.awaitText("Hide pages you don't need from your menu.")
        compose.onNodeWithText("Choose features", substring = false).assertExists()
        compose.onNodeWithText("Settings", substring = false).assertExists()
        tab("More").assertIsSelected()
    }

    @Test fun restoringAFeaturePreservesOtherHiddenPreferencesInOnePatch() {
        val session = testSession().let {
            it.copy(me = it.me.copy(hidden_features = listOf("cycle", "sleep")))
        }
        api.onMethod(
            "me",
            "PATCH",
            com.google.gson.Gson().toJson(session.me.copy(hidden_features = listOf("sleep"))),
            bodyDelayMs = 500,
        )
        api.onMethod("me", "GET", com.google.gson.Gson().toJson(session.me))
        render(session = session, initialDestination = Dest.Cycle.route)
        compose.awaitText("Cycle tracking is switched off")
        compose.onNodeWithText("Turn Cycle on").performClick()
        compose.onNodeWithText("Turning on…").assertIsNotEnabled()
        compose.waitForSessionCondition(10_000) {
            api.requestBodies.any { request -> request.first == "PATCH" && request.second == "me" }
        }
        val writes = api.requestBodies.filter { it.first == "PATCH" && it.second == "me" }
        Assert.assertEquals(1, writes.size)
        Assert.assertTrue(writes.single().third.contains("\"sleep\""))
        Assert.assertFalse(writes.single().third.contains("\"cycle\""))
    }

    @Test fun featureRestoreFailureStaysRecoverableAtLargeDarkText() {
        api.onMethod("me", "PATCH", "{}", statusCode = 503)
        val session = testSession().let { it.copy(me = it.me.copy(hidden_features = listOf("cycle"))) }
        api.onMethod("me", "GET", com.google.gson.Gson().toJson(session.me))
        render(
            session = session,
            height = 1200,
            scale = 2f,
            contrast = true,
            theme = ThemeMode.DARK,
            initialDestination = Dest.Cycle.route,
        )
        compose.awaitText("Cycle tracking is switched off")
        compose.onNodeWithText("Turn Cycle on").performClick()
        compose.awaitText("Couldn’t turn Cycle on. Try again.")
        compose.onNodeWithText("Turn Cycle on").assertIsEnabled()
        compose.capture("actual-shell-feature-off-cycle-dark-large-error")
    }

    @Test fun operatorDisabledCycleRedirectsWithoutAdvertisingIt() {
        render(
            session = testSession().copy(featureFlags = mapOf("cycle" to false)),
            initialDestination = Dest.Cycle.route,
        )
        compose.awaitText("Robert")
        tab("Today").assertIsSelected()
        compose.onNodeWithText("Cycle tracking is switched off").assertDoesNotExist()
    }

    @Test fun reducedMoreHidesFeatureRowsButKeepsSettingsRecovery() {
        val flags = HIDEABLE_FEATURES.associate { it.key to false } + mapOf(
            "documents" to true,
            "labs" to true,
            "condition_hubs" to true,
            "family_history" to true,
        )
        render(session = testSession().copy(featureFlags = flags), height = 1500)
        tab("More").performClick()
        compose.awaitText(moreReady)
        awaitMoreSummaries()
        compose.onNodeWithText("Assistant", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Household, schedule, sharing, data and settings", substring = false).assertDoesNotExist()
        val firstRowLeft = compose.onNodeWithText("People", substring = false, useUnmergedTree = true).fetchSemanticsNode().boundsInRoot.left
        Assert.assertTrue("More rows omit the icon column: " + firstRowLeft, firstRowLeft < 50f)
        compose.capture("actual-shell-more-reduced")
        compose.onNodeWithText("Settings", substring = false).performScrollTo().assertExists()
        // The Records rows left More for their own tab, where the same flags decide them.
        tab("Records").performClick()
        compose.awaitText("Profile & emergency info")
        compose.onNodeWithText("Documents", substring = false, useUnmergedTree = true).performScrollTo().assertExists()
        compose.onNodeWithText("Lab results", substring = false).performScrollTo().assertExists()
        compose.onNodeWithText("Insurance", substring = false).assertDoesNotExist()
    }

    /** Every tracker off: Trends still has its metric rows (Measurements has no flag), and its quiet
     *  row names what is off and leads to the toggles — no feature-off page is needed. */
    @Test fun reducedTrendsKeepsMetricsAndSettingsReachable() {
        val flags = HIDEABLE_FEATURES.associate { it.key to false } + ("measurements" to false)
        render(testSession().copy(featureFlags = flags))
        tab("Track").performClick()
        compose.awaitText("All metrics")
        // "All metrics" draws before the metric read lands; its count only after, so the capture
        // is the library, not its loading line.
        compose.awaitText("more you can track")
        tab("Track").assertIsSelected()
        compose.capture("actual-shell-track-reduced")
        compose.onNodeWithText("switched off", substring = true).performScrollTo().performClick()
        // Same deep link as the feature-off page above: the toggles, not the Settings root.
        compose.awaitText("Hide pages you don't need from your menu.")
        compose.onNodeWithText("Settings", substring = false).assertExists()
    }
    @Test fun landscapeUsesRealRailAndHighContrastMore() {
        render(width = 900, height = 412, contrast = true)
        tab("More").performClick()
        compose.awaitText(moreReady)
        awaitMoreSummaries()
        val today = tab("Today").fetchSemanticsNode().boundsInRoot
        val more = tab("More").fetchSemanticsNode().boundsInRoot
        Assert.assertEquals(today.left, more.left, 1f)
        Assert.assertTrue(more.top > today.top)
        compose.capture("actual-shell-landscape-high-contrast-more")
    }
    @Test fun backFromStartupTodayKeepsTodayWithoutMissingRoot() {
        render()
        compose.runOnIdle { back.onBackPressed() }
        compose.waitForIdle()
        tab("Today").assertIsSelected()
    }
    @Test fun backFromReducedTrendsReturnsToday() {
        render(testSession().copy(featureFlags = HIDEABLE_FEATURES.associate { it.key to false } + ("measurements" to false)))
        tab("Track").performClick()
        compose.awaitText("All metrics")
        compose.runOnIdle { back.onBackPressed() }
        compose.waitForIdle()
        tab("Today").assertIsSelected()
    }
    @Test fun moreRestoresSettingsAfterSwitchingTabs() {
        render()
        tab("More").performClick()
        compose.awaitText(moreReady)
        awaitMoreSummaries()
        compose.onNodeWithText("Settings", substring = false).performScrollTo().performClick()
        compose.openSettingsSection("appearance")
        compose.onNodeWithText("Accent colour").assertExists()
        compose.onNode(hasText("Appearance") and hasClickAction()).assertDoesNotExist()
        compose.runOnIdle { back.onBackPressed() }
        compose.onNode(hasText("Appearance") and hasClickAction()).assertExists()
        tab("Records").performClick()
        compose.awaitText("Profile & emergency info")
        tab("More").performClick()
        compose.openSettingsSection("appearance")
        compose.onNodeWithText("Accent colour").assertExists()
        tab("More").assertIsSelected()
    }
    @Test fun enlargedRailPreservesCompleteAccessibleDestinationNames() {
        render(width = 1024, height = 768, scale = 2f, contrast = true)
        tab("More").performClick()
        compose.awaitText(moreReady)
        awaitMoreSummaries()
        tab("Records").assertExists()
        val records = tab("Records").fetchSemanticsNode().boundsInRoot
        Assert.assertTrue(records.height >= 56f)
        compose.capture("actual-shell-large-high-contrast-more")
    }

    @Test fun actualPhoneMeasurementsCarriesTrendsChromeAndPersonSwitcher() {
        api.withAdaptiveMeasurementFixture()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
        render(initialDestination = "measurements/mem-1", nowMillis = fixtureNoon)
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Measurement chart, 5 hours", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.awaitMeasurementDetail()
        tab("Track").assertIsSelected()
        compose.onNodeWithText("Robert", substring = false).assertIsDisplayed()
        compose.capture("actual-shell-phone-measurements")
    }

    @Test fun actualPhoneHighContrastMeasurementsKeepsChartAndControlsReachable() {
        api.withAdaptiveMeasurementFixture()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
        render(contrast = true, initialDestination = "measurements/mem-1", nowMillis = fixtureNoon)
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Measurement chart, 5 hours", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.awaitMeasurementDetail()
        tab("Track").assertIsSelected()
        compose.onNodeWithText("Robert", substring = false).assertIsDisplayed()
        compose.capture("actual-shell-phone-high-contrast-measurements")
    }

    @Test fun actualTabletMetricSelectionDoesNotAddBackStackEntries() {
        api.withAdaptiveMeasurementFixture()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
        // The library reads every series as DAY buckets (the adaptive fixture only carries the hour
        // buckets the metric screen charts), so give it Robert's day of blood pressure.
        api.onQuery("$base/measurements/daily", mapOf("grain" to "day"),
            """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[
              {"member_id":"mem-1","metric_type":"blood_pressure","day":"2026-09-08","grain":"day","count":1,"mean":128,"min":128,"max":128,"first":128,"last":128,"unit":"mmHg","value2_mean":82,"value2_last":82}]}""")
        render(width = 1024, height = 768, contrast = true, nowMillis = fixtureNoon)
        // Trends is a library now: its Blood pressure row opens the metric screen.
        tab("Track").performClick()
        val bloodPressureRow = hasText("Blood pressure", substring = false) and hasClickAction()
        compose.waitUntil(20_000) { compose.onAllNodes(bloodPressureRow).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(bloodPressureRow).performScrollTo().performClick()
        compose.waitUntil(10000) { compose.onAllNodesWithContentDescription("Measurement chart, 5 hours", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.awaitMeasurementDetail()
        compose.onNodeWithTag("measurement-metric-blood_pressure").assertIsSelected().assertIsDisplayed()
        compose.capture("actual-shell-tablet-high-contrast-measurements")
        compose.onNodeWithTag("measurement-metric-weight").performClick()
        compose.onNodeWithTag("measurement-metric-weight").assertIsSelected()
        // Selecting a metric in place pushed nothing: one Back leaves the metric screen for the
        // library it was opened from, rather than stepping back to blood pressure.
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Everything tracked for")
        compose.onAllNodesWithContentDescription("Measurement chart", substring = true).assertCountEquals(0)
        tab("Track").assertIsSelected()
    }

    @Test fun actualPeopleAt840UsesProductionDetailRestoresSelectionAndBackLeavesPeople() {
        addPeopleDetailFixtures()
        render(width = 840, height = 900)
        openPeople()

        val mayaRow = compose.onNode(hasText("Maya Ellison") and hasClickAction())
        val robertRow = compose.onNode(hasText("Robert Ellison") and hasClickAction())
        selectMayaProductionDetail()
        robertRow.assertIsNotSelected()
        val listLeft = mayaRow.fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText("Daughter detail").fetchSemanticsNode().boundsInRoot.left
        Assert.assertTrue("production person detail should be right of the retained People list", detailLeft > listLeft)
        // Every in-flight loader, not just the Sleep card's. This capture
        // is THE recurring full-suite flake: it was photographed settled once and mid-load the
        // next run, from the same fixture. Waiting on one card's settled control fixed that card
        // and left the Nutrition and Exercise cards still spinning — and an indeterminate
        // CircularProgressIndicator is an infinite animation, so the frame captured depends on
        // where the test clock happened to be. `awaitNoLoader` is the idiom precisely because it
        // waits for ALL of them; the earlier note here (that these cards never settle, so it
        // would time out) was wrong — the fixture answers every read they make.
        compose.awaitText("Open Sleep")
        compose.awaitNoLoader()
        compose.capture("people-adaptive-840-person-pane")

        robertRow.performClick()
        compose.awaitText("Self profile")
        compose.onNodeWithText("Daughter detail").assertDoesNotExist()
        robertRow.assertIsSelected()
        mayaRow.assertIsNotSelected()

        tab("Today").performClick()
        tab("Today").assertIsSelected()
        // More keeps its own stack: People comes back with Robert still selected.
        tab("More").performClick()
        compose.awaitText("Self profile")
        robertRow.assertIsSelected()

        // People is pushed on More now, so Back leaves it for the More index — not for Today.
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText(moreReady)
        tab("More").assertIsSelected()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun actualPeopleAt839PushesProductionDetailAndBackRestoresDirectory() {
        addPeopleDetailFixtures()
        render(width = 839, height = 900)
        openPeople()
        compose.awaitText("Family tree")

        compose.onNode(hasText("Maya Ellison") and hasClickAction()).performClick()
        compose.awaitText("Daughter detail")
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`) can
        // make the empty-vitals card's own title collide with the "Vitals" tab's label (when
        // there's no vitals data), so `onFirst` tolerates either one or two matches — this is
        // just proving the tab/section is showing, not which node answered.
        compose.onAllNodesWithText("Vitals", substring = false).onFirst().assertExists()
        compose.onNodeWithText("Family tree").assertDoesNotExist()

        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Family tree")
        compose.onNodeWithText("Daughter detail").assertDoesNotExist()
        tab("More").assertIsSelected()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun actualPeopleAt1024CapturesProductionDetail() {
        addPeopleDetailFixtures()
        render(width = 1024, height = 768)
        openPeople()
        selectMayaProductionDetail()

        val mayaRow = peopleRow("Maya Ellison")
        val robertRow = peopleRow("Robert Ellison")
        robertRow.assertExists().assertIsNotSelected()
        mayaRow.assertIsSelected()
        val listLeft = robertRow.fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText("Daughter detail").fetchSemanticsNode().boundsInRoot.left
        Assert.assertTrue("production person detail should be right of the retained People list", detailLeft > listLeft)
        // Same race as the 840 capture above, and it bit here on 2026-09-19 AND again on
        // 2026-09-20: the committed frame had the Sleep card settled, the unqualified
        // verifyRoborazziDebug photographed it still loading, and nothing behind the screen had
        // changed. Waiting on one card's settled control fixed that card and left the Nutrition
        // and Exercise cards still spinning — and an indeterminate CircularProgressIndicator is
        // an infinite animation, so the frame captured depends on where the test clock happened
        // to be. Wait for ALL of them. (The earlier note here said those two cards never settle
        // so `awaitNoLoader` would time out; that was wrong — the fixture answers every read
        // they make, and it settles in well under a second.)
        compose.awaitText("Open Sleep")
        compose.awaitNoLoader()
        compose.capture("people-adaptive-1024-person-pane")
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun actualPeopleManagementDowngradeDisposesRealPersonDraft() =
        peopleRoleDowngrade(from = "owner", to = "member")

    @Test fun actualPeopleEditabilityDowngradeDisposesRealPersonDraft() =
        peopleRoleDowngrade(from = "member", to = "viewer")

    private fun peopleRoleDowngrade(from: String, to: String) {
        addPeopleDetailFixtures()
        var session by mutableStateOf(testSession(role = from))
        renderPeopleForLifecycle { session }
        selectMayaProductionDetail()
        compose.onNodeWithText("Edit details").performClick()
        compose.awaitText("Edit person")
        val draft = "Private previous-role draft"
        compose.onNode(hasText("Name") and hasSetTextAction()).performTextReplacement(draft)
        compose.onNodeWithText(draft).assertExists()
        compose.onNode(hasText("Save") and hasAnyAncestor(isDialog())).assertIsEnabled()
        assertPeopleReadAudit()

        val next = session.copy(role = to)
        Assert.assertNotEquals("Exactly the effective capability must change", session.role, next.role)
        if (from == "owner") {
            Assert.assertTrue(canManage(session))
            Assert.assertFalse(canManage(next))
            Assert.assertEquals(canEdit(session), canEdit(next))
        } else {
            Assert.assertEquals(canManage(session), canManage(next))
            Assert.assertTrue(canEdit(session))
            Assert.assertFalse(canEdit(next))
        }
        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { session = next }
            val started = compose.mainClock.currentTime
            compose.mainClock.advanceTimeUntil(timeoutMillis = 119) {
                compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() &&
                    compose.onAllNodesWithText(draft, useUnmergedTree = true).fetchSemanticsNodes().isEmpty()
            }
            Assert.assertTrue(compose.mainClock.currentTime - started < 120)
            compose.onNodeWithText("Edit person").assertDoesNotExist()
            compose.onNodeWithText(draft).assertDoesNotExist()
        } finally {
            compose.mainClock.autoAdvance = true
        }
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Select a person").assertExists()
        peopleRow("Maya Ellison").assertIsNotSelected()
        assertPeopleReadAudit()
    }

    @Test fun actualPeopleRoster401ClearsSelectionBeforeRecovery() = peopleRosterFailure(status = 401)

    @Test fun actualPeopleRosterFailureClearsSelectionBeforeRecovery() = peopleRosterFailure(status = 503)

    private fun peopleRosterFailure(status: Int) {
        addPeopleDetailFixtures()
        renderPeopleForLifecycle { testSession() }
        selectMayaProductionDetail()
        // The open detail reads the person for itself and again for its nutrient card; what
        // recovery must not add is another read of a detail that is no longer shown.
        val detailReads = awaitOpenDetailReads()
        val readsBeforeFailure = peopleGetCount("$base/members")
        api.on("$base/members", """{"detail":"Roster unavailable"}""", statusCode = status)
        compose.runOnIdle { MembersRefresh.bump() }
        awaitPeopleGets("$base/members", readsBeforeFailure + 2) // shell roster + directory
        compose.awaitText("Could not load people")
        compose.onNodeWithText("Daughter detail").assertDoesNotExist()

        restorePeopleRoster()
        val readsBeforeRetry = peopleGetCount("$base/members")
        compose.onNodeWithText("Try again").performClick()
        awaitPeopleGets("$base/members", readsBeforeRetry + 1) // only the directory retries
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Select a person").assertExists()
        peopleRow("Maya Ellison").assertIsNotSelected()
        compose.onNodeWithText("Daughter detail").assertDoesNotExist()
        Assert.assertEquals("Recovery must not silently reload the old detail", detailReads, peopleGetCount("$base/members/mem-2"))
        assertPeopleReadAudit()
    }

    @Test fun actualPeopleDisappearanceClearsSelectionBeforeReappearance() {
        addPeopleDetailFixtures()
        renderPeopleForLifecycle { testSession() }
        selectMayaProductionDetail()
        // See peopleRosterFailure: the open detail already reads the person twice.
        val detailReads = awaitOpenDetailReads()
        val readsBeforeRemoval = peopleGetCount("$base/members")
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
        compose.runOnIdle { MembersRefresh.bump() }
        awaitPeopleGets("$base/members", readsBeforeRemoval + 2)
        compose.awaitText("1 tracked · 0 need attention")
        compose.onNodeWithText("Select a person").assertExists()
        compose.onNodeWithText("Daughter detail").assertDoesNotExist()
        peopleRow("Maya Ellison").assertDoesNotExist()
        // The directory and shell read independently. The one-person directory alone does not
        // prove the shell consumed its response; wait for its removed-person fallback as well.
        compose.waitUntil(10_000) { ActivePerson.memberId == "mem-1" }
        compose.waitForIdle()

        restorePeopleRoster()
        val readsBeforeReturn = peopleGetCount("$base/members")
        compose.runOnIdle { MembersRefresh.bump() }
        compose.awaitText("Maya Ellison")
        compose.waitForIdle()
        Assert.assertEquals(
            "Reappearance should reread the shell roster and visible directory exactly once each",
            readsBeforeReturn + 2,
            peopleGetCount("$base/members"),
        )
        peopleRow("Maya Ellison").assertIsNotSelected()
        compose.onNodeWithText("Select a person").assertExists()
        compose.onNodeWithText("Daughter detail").assertDoesNotExist()
        Assert.assertEquals("Reappearance must not silently reload the old detail", detailReads, peopleGetCount("$base/members/mem-2"))
        assertPeopleReadAudit()
    }

    private fun renderPeopleForLifecycle(session: () -> Session) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(vm, AuthState.LoggedIn(session()), foregroundServices = false,
                initialDestination = Dest.People.route)
        }
        compose.awaitText("Maya Ellison")
        awaitPeopleGets("$base/members", 2)
        // The shell picks its own person once the roster lands, which would undo an earlier choice.
        compose.settleFakeApi()
        compose.onNodeWithText("Select a person").assertExists()
    }

    private fun selectMayaProductionDetail() {
        val rosterReadsBeforeSelection = peopleGetCount("$base/members")
        val detailReadsBeforeSelection = peopleGetCount("$base/members/mem-2")
        peopleRow("Maya Ellison").performClick()
        compose.awaitText("Daughter detail")
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`) can
        // make the empty-vitals card's own title collide with the "Vitals" tab's label (when
        // there's no vitals data), so `onFirst` tolerates either one or two matches — this is
        // just proving the tab/section is showing, not which node answered.
        compose.onAllNodesWithText("Vitals", substring = false).onFirst().assertExists()
        peopleRow("Maya Ellison").assertIsSelected()
        compose.waitUntil(10_000) { ActivePerson.memberId == "mem-2" }
        awaitPeopleGets("$base/members", rosterReadsBeforeSelection + 1) // detail's relationship roster
        // The open detail reads the person for itself and again for its nutrient card.
        awaitPeopleGets("$base/members/mem-2", detailReadsBeforeSelection + 2)
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Loading vitals…").fetchSemanticsNodes().isEmpty() }
        assertPeopleReadAudit()
    }

    /** The open Maya detail has read her twice (the detail, then its nutrient card): the count to hold. */
    private fun awaitOpenDetailReads(): Int {
        compose.waitUntil(10_000) { peopleGetCount("$base/members/mem-2") >= 2 }
        compose.waitForIdle()
        return peopleGetCount("$base/members/mem-2")
    }

    private fun restorePeopleRoster() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
    }

    private fun peopleRow(name: String) = compose.onNode(hasText(name) and hasClickAction())
    private fun peopleGetCount(path: String) = api.requests.count { it == "GET $path" }
    private fun awaitPeopleGets(path: String, count: Int) {
        compose.waitUntil(10_000) { peopleGetCount(path) >= count }
        Assert.assertEquals("Exact GET count for $path", count, peopleGetCount(path))
    }
    private fun assertPeopleReadAudit() {
        api.assertNoUnmatchedRequests()
        Assert.assertTrue("People selection/drafts must not write: ${api.requests}", api.requests.all { it.startsWith("GET ") })
    }

    @Test fun peopleAddOpensCanonicalEditorOnceAndCancelDoesNotReopenIt() {
        render()
        openPeople()
        // The tree fetches its own roster; its loading dialog is not the person editor.
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""", bodyDelayMs = 3_000)
        compose.onNodeWithText("Family tree", substring = false).performClick()
        compose.awaitText("Add a person")
        compose.onNodeWithText("Add a person", substring = false).performClick()
        compose.onNode(isDialog()).assertExists()
        compose.awaitText("Described by their relation to someone you track")
        compose.waitUntil { PendingAdd.target == null }
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Maya Ellison")
        // Away to another tab and back: More restores People, and the editor stays shut.
        tab("Today").performClick()
        tab("More").performClick()
        compose.awaitText("Maya Ellison")
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNodeWithText("Family tree", substring = false).performClick()
        compose.awaitText("Add a person")
        compose.onNodeWithText("Add a person", substring = false).performClick()
        compose.onNode(isDialog()).assertExists()
        compose.awaitText("Described by their relation to someone you track")
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }

}
