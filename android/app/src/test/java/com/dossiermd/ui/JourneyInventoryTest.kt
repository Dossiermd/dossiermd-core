package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

/**
 * The inventory of ways in — can a user actually *reach* every screen this app ships?
 *
 * The burger drawer used to answer that: it listed all of `navGroups`. The tab shell replaced it with
 * tabs and grouped indexes — today the Trends library, the Records index and More's index — and More
 * was once filtered through a ten-row whitelist, which left **twenty-five registered destinations
 * with no entry point anywhere in the app**: Users (so a co-member could not be invited),
 * Immunisations, Travel, Screening, Care team, Insurance, Medical history, Condition hubs, Genetics,
 * Reports, Year in review, Data quality, Import data, Your data, Plan & usage, Security, Devices,
 * Help, Support, Reminders, Me, Assistant, Search, Caregiver, Allergies.
 *
 * Nothing caught it. `ShellNavigationTest` asserted `tabOwning(route)` — which stayed correct for
 * every one of them — and `MoreCardParityTest` built its own entry list from the same whitelist, so
 * it passed on the truncated index. Registration, ownership and a golden of a hand-built list all
 * agree while the rendered menu quietly drops two thirds of the app.
 *
 * So this test drives `MainShell` and uses only what a finger can reach: it taps the visible More or
 * Records row, reads the title of the screen that comes up, and fails when a `navGroups` destination
 * has no edge into it at all. It is deliberately the slow, whole-shell kind — it is the one that
 * would have caught this.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class JourneyInventoryTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private var soloPeople = false

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        // Permissive on purpose: this test is about which doors exist, not about what is behind
        // them, and every screen has to render its own header before its reads land anyway.
        api = FakeApi()
            .on("$base/members", MEMBERS)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("support/tickets", "[]")
            // An object, not the default "[]": that failed the Cycle summary, and a failed summary
            // moves the row out of the catalog. The test then passed only while the read was pending.
            .on("$base/cycle-preference", """{"member_id":"mem-1"}""")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        ShadowToast.reset()
    }

    private fun render(session: Session = testSession()) {
        soloPeople = soloMembers(session.usage)
        // `loggedInTestViewModel`, not `testViewModel`: some screens read the session off the view
        // model rather than off the one the shell hands them (`DevicesScreen` bails out with
        // `vm.auth as? LoggedIn ?: return` and renders NOTHING), so a shell driven by a
        // signed-out view model silently has a blank destination in it.
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(heightDp = 1400) {
            DossierMDTheme {
                MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false)
            }
        }
        compose.waitForIdle()
    }

    private fun tab(label: String) =
        compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    private fun openMore() {
        tab("More").performClick()
        compose.awaitText("HOUSEHOLD")
    }

    private fun openRecords() {
        tab("Records").performClick()
        compose.awaitText("Profile & emergency info")
    }

    /** Moves utilities to contextual journeys, keeping Notifications in More. */
    private fun expectedRows(session: Session): List<Dest> =
        moreGroups.flatMap { group -> group.dests.filter {
            it.visible(session::flag) && (it.placement != NavPlacement.UTILITY || it == Dest.Notifications) &&
                !(it == Dest.Caregiver && soloMembers(session.usage)) &&
                !(it == Dest.Connections && soloMembers(session.usage) && soloUsers(session.usage))
        } }

    /** The rows the Records tab is registered to draw — the Records group that left More. */
    private fun expectedRecordsRows(session: Session): List<Dest> =
        recordsGroups.flatMap { group -> group.dests.filter {
            it.visible(session::flag) && it.placement != NavPlacement.UTILITY
        } }

    private fun moreRow(dest: Dest) = compose.onNode(
        hasText(if (dest == Dest.People && soloPeople) "My profile" else morePresentation(dest).first,
            substring = false) and hasClickAction(),
    )

    /** The LAST clickable carrying the label: the summary strip above the rows has its own tappable
     *  "Allergies" cell, which opens the same screen, and the index row comes after it. */
    private fun recordsRow(dest: Dest) = compose.onAllNodes(
        hasText(dest.label, substring = false) and hasClickAction(),
    ).onLast()

    // ---------------------------------------------------------------------------------------
    // The index itself
    // ---------------------------------------------------------------------------------------

    @Test fun everyRegisteredDestinationHasARowForAnOwnerWithEveryFeatureOn() {
        val session = testSession()
        render(session)
        openMore()
        val expected = expectedRows(session)
        val records = expectedRecordsRows(session)
        // The Records group left More for a tab of its own, so the two indexes together are what
        // the ten-row whitelist once truncated.
        val utilities = navGroups.flatMap { it.dests }.filter { it.placement == NavPlacement.UTILITY }
        assertTrue("Indexes and contextual journeys retain the full inventory", expected.size + records.size + utilities.size > 30)
        // The five headings, so a long list stays a filing index rather than one slab.
        // (These headings are `IndexGroupCard`'s own plain `Text(group.uppercase())` in HubScreens.kt —
        // NOT `SectionLabel`, so unlike the SectionCard titles elsewhere in this suite they are
        // NOT part of the Common.kt SectionLabel a11y fix and are still announced upper-cased.)
        // Checked BEFORE the row loop below: that loop scrolls the list all the way to its last
        // (System) entry, which can take the first heading out of composition — nothing would be
        // left for a later performScrollTo() to find.
        listOf("HOUSEHOLD", "SCHEDULE", "SHARING", "DATA", "SYSTEM").forEach {
            compose.onNodeWithText(it, substring = false).performScrollTo().assertExists()
        }
        expected.forEach { dest ->
            moreRow(dest).performScrollTo()
                .assertIsDisplayed()
        }
        // The rows that moved are on the Records tab instead, under its three headings.
        openRecords()
        listOf("CLINICAL", "RESULTS & FILES", "FAMILY & CARE").forEach {
            compose.onNodeWithText(it, substring = false).performScrollTo().assertExists()
        }
        records.forEach { dest -> recordsRow(dest).performScrollTo().assertIsDisplayed() }
    }

    @Test fun aReducedInstallDropsOnlyTheRowsItsFlagsTurnedOff() {
        val off = listOf("labs", "immunizations", "reports", "genetics", "travel")
        val session = testSession(featureFlags = TEST_FEATURE_FLAGS + off.associateWith { false })
        render(session)
        openMore()
        compose.onNodeWithText(morePresentation(Dest.Reports).first, substring = false).assertDoesNotExist()
        // Everything else still has its row: a hidden feature hides itself, not its neighbours.
        expectedRows(session).forEach { moreRow(it).performScrollTo().assertIsDisplayed() }
        // System never hides its own switches, whatever else is off.
        moreRow(Dest.Settings).assertExists()
        moreRow(Dest.Help).assertExists()
        moreRow(Dest.Security).assertDoesNotExist()
        // Records drops only its own switched-off rows too.
        openRecords()
        listOf(Dest.Labs, Dest.Immunizations, Dest.Genetics, Dest.Travel).forEach {
            compose.onNodeWithText(it.label, substring = false).assertDoesNotExist()
        }
        expectedRecordsRows(session).forEach { recordsRow(it).performScrollTo().assertIsDisplayed() }
        openMore()
        moreRow(Dest.Settings).performScrollTo().performClick()
        compose.openSettingsSection("security")
        compose.onNodeWithText("Open security settings", substring = false).performScrollTo().assertIsDisplayed()
    }

    @Test fun aViewerSeesTheSameIndexWithoutTheAddAction() {
        val session = testSession(role = "viewer")
        render(session)
        openMore()
        // Read-only is about writing, not about finding: a viewer must still be able to open
        // every screen they are allowed to read.
        expectedRows(session).forEach { moreRow(it).performScrollTo().assertIsDisplayed() }
        compose.onAllNodesWithContentDescription("Add something").assertCountEquals(0)
        openRecords()
        expectedRecordsRows(session).forEach { recordsRow(it).performScrollTo().assertIsDisplayed() }
    }

    @Test fun aSoloUnitKeepsTheWholeIndex() {
        api.on("$base/members", SOLO_MEMBERS)
        val session = testSession(
            usage = UsageOut(members_used = 1, member_seats = 1, users_used = 1, user_seats = 1),
        )
        render(session)
        openMore()
        // Retains the profile/tree instead of replacing access with an add-only dead end.
        moreRow(Dest.People).assertIsDisplayed()
        expectedRows(session).forEach { moreRow(it).performScrollTo().assertIsDisplayed() }
        listOf(Dest.Caregiver, Dest.Connections).forEach { moreRow(it).assertDoesNotExist() }
        // The bar is the same for every unit: no "My profile" tab — Records is where the profile is.
        compose.onAllNodes((hasText("My profile") or hasContentDescription("My profile")) and isSelectable()).assertCountEquals(0)
        openRecords()
        expectedRecordsRows(session).forEach { recordsRow(it).performScrollTo().assertIsDisplayed() }
    }

    // ---------------------------------------------------------------------------------------
    // The edges — one tap per destination, through the real shell
    // ---------------------------------------------------------------------------------------

    @Test fun tappingEveryMoreRowOpensThatDestination() {
        val session = testSession()
        render(session)
        val opened = mutableSetOf<String>()
        val failed = mutableListOf<String>()
        expectedRows(session).forEach { dest ->
            openMore()
            moreRow(dest).performScrollTo().performClick()
            val marker = requireNotNull(DESTINATION_MARKERS[dest.route]) {
                "No marker for ${dest.route} — add the text its screen renders"
            }
            // Most markers are also the row's own label, so prove the index has GONE before
            // looking for one — otherwise a row that navigated nowhere would still "pass".
            // Collect rather than throw: one run should name every broken door, not the first.
            val landed = runCatching {
                compose.waitUntil(10_000) {
                    compose.onAllNodesWithText("HOUSEHOLD", substring = false)
                        .fetchSemanticsNodes().isEmpty()
                }
                compose.waitUntil(10_000) { compose.countOf(marker) > 0 }
            }.isSuccess
            if (landed) opened += dest.route else failed += "${dest.route} → \"$marker\""
        }
        assertEquals("More rows that did not open their screen: $failed", emptyList<String>(), failed)
        assertEquals(expectedRows(session).map { it.route }.toSet(), opened)
        // Opening a screen is a read. A navigation that wrote would be a navigation with a
        // side effect, which no amount of care at the call site makes safe.
        assertTrue(
            "Navigation wrote: ${api.requests.filterNot { it.startsWith("GET ") }}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    @Test fun tappingEveryRecordsRowOpensThatDestination() {
        val session = testSession()
        render(session)
        val opened = mutableSetOf<String>()
        val failed = mutableListOf<String>()
        expectedRecordsRows(session).forEach { dest ->
            openRecords()
            recordsRow(dest).performScrollTo().performClick()
            val marker = requireNotNull(DESTINATION_MARKERS[dest.route]) {
                "No marker for ${dest.route} — add the text its screen renders"
            }
            // As above: prove the index has gone before looking for the marker.
            val landed = runCatching {
                compose.waitUntil(10_000) {
                    compose.onAllNodesWithText("Profile & emergency info", substring = false)
                        .fetchSemanticsNodes().isEmpty()
                }
                compose.waitUntil(10_000) { compose.countOf(marker) > 0 }
            }.isSuccess
            if (landed) opened += dest.route else failed += "${dest.route} → \"$marker\""
        }
        assertEquals("Records rows that did not open their screen: $failed", emptyList<String>(), failed)
        assertEquals(expectedRecordsRows(session).map { it.route }.toSet(), opened)
        assertTrue(
            "Navigation wrote: ${api.requests.filterNot { it.startsWith("GET ") }}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    // ---------------------------------------------------------------------------------------
    // The inventory
    // ---------------------------------------------------------------------------------------

    @Test fun noRegisteredDestinationIsWithoutAnEdgeIntoIt() {
        val session = testSession()
        render(session)

        val reached = mutableSetOf(Dest.Home.route)

        // The Trends library is the index for every tracker: the core ones always have a row, and the
        // rest are one tap further in its catalog until they have data.
        tab("Track").performClick()
        compose.awaitText("Everything tracked for")
        TrendTracker.entries.filter { it.core && it.enabled(session::flag) }.forEach { tracker ->
            // A row can still be composing on a slow runner; wait for it before scrolling to it.
            compose.waitUntil(20_000) {
                compose.onAllNodes(hasText(tracker.dest.label, substring = false) and hasClickAction())
                    .fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNode(hasText(tracker.dest.label, substring = false) and hasClickAction())
                .performScrollTo()
                .assertIsDisplayed()
            reached += tracker.dest.route
        }
        compose.onNode(hasText("Start tracking something new", substring = false) and hasClickAction())
            .performScrollTo().performClick()
        compose.awaitText("Everything you can track")
        TrendTracker.entries.filter { !it.core && it.enabled(session::flag) }.forEach { tracker ->
            compose.waitUntil(20_000) {
                compose.onAllNodes(hasText(tracker.dest.label, substring = false) and hasClickAction())
                    .fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNode(hasText(tracker.dest.label, substring = false) and hasClickAction())
                .performScrollTo()
                .assertIsDisplayed()
            reached += tracker.dest.route
        }
        // Every metric opens Measurements from the catalog's Metrics group.
        compose.onNode(hasText(metricLabel("blood_pressure"), substring = false) and hasClickAction())
            .performScrollTo().assertIsDisplayed()
        reached += Dest.Measurements.route

        // Records' index is the one for the selected person's dossier.
        openRecords()
        expectedRecordsRows(session).forEach { dest ->
            recordsRow(dest).performScrollTo().assertIsDisplayed()
            reached += dest.route
        }

        // More's index is the one for everything else.
        openMore()
        expectedRows(session).forEach { dest ->
            moreRow(dest).performScrollTo().assertIsDisplayed()
            reached += dest.route
        }

        // A relocated utility still needs a real edge. Use the captured pre-package inventory,
        // not an allowlist that silently excludes the routes removed from the primary menus.
        val leaves = requireNotNull(javaClass.getResourceAsStream("/settings_navigation_v1.json"))
            .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject["leaves"].asJsonArray }
        navGroups.flatMap { it.dests }.filter {
            it.placement == NavPlacement.UTILITY && it.visible(session::flag) && it.route !in reached
        }.forEach { dest ->
            val journey = leaves.map { it.asJsonObject }.single { it["android"]?.takeUnless { route -> route.isJsonNull }?.asString == dest.route }
            for (element in journey["android_steps"].asJsonArray) {
                val step = element.asString
                when {
                    step.startsWith("tab:") -> {
                        // The first tap restores that tab; the second returns to its index.
                        tab(step.removePrefix("tab:")).performClick()
                        tab(step.removePrefix("tab:")).performClick()
                    }
                    step.startsWith("section:") -> compose.openSettingsSection(step.removePrefix("section:"))
                    else -> {
                        val matcher = hasText(step, substring = false) and hasClickAction()
                        compose.waitUntil(20_000) { compose.onAllNodes(matcher).fetchSemanticsNodes().size == 1 }
                        val scrollParent = hasAnyAncestor(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsActions.ScrollBy))
                        val node = compose.onNode(matcher)
                        if (compose.onAllNodes(matcher and scrollParent).fetchSemanticsNodes().isNotEmpty()) node.performScrollTo()
                        node.assertIsDisplayed().performClick()
                    }
                }
            }
            compose.awaitText(journey["android_text"].asString)
            reached += dest.route
        }

        val stranded = navGroups.flatMap { it.dests }
            .filter { it.visible(session::flag) }
            .map { it.route }
            .distinct()
            .filterNot { it in reached }
        assertEquals(
            "Registered destinations a user cannot reach: $stranded",
            emptyList<String>(),
            stranded,
        )
        assertTrue("Navigation must not write", api.requests.all { it.startsWith("GET ") })
    }

    @Test fun theAddSheetAndSettingsCarryTheirOwnEdges() {
        val session = testSession()
        render(session)

        // Every add target the sheet offers is a door too, and each must be labelled and tappable.
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("Add something")
        quickAddTargets(session, "mem-1").forEach { target ->
            compose.onNode(hasText(target.label, substring = false) and hasClickAction())
                .performScrollTo()
                .assertIsDisplayed()
        }
        compose.onNode(isDialog()).performTouchInput {
            click(androidx.compose.ui.geometry.Offset(4f, 4f))
        }
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }

        // Settings is itself an index, and its rows have to arrive somewhere too.
        openMore()
        moreRow(Dest.Settings).performScrollTo().performClick()
        compose.awaitText("Profile")
        compose.openSettingsSection("security")
        compose.onNodeWithText("Open security settings", substring = false).performScrollTo().performClick()
        compose.awaitText("Two-factor authentication")
    }

    private companion object {
        val MEMBERS = """
            [{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},
             {"id":"mem-2","display_name":"Maya Ellison"}]
        """.trimIndent()
        val SOLO_MEMBERS =
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]"""

        /**
         * Route → a string only that destination's screen renders.
         *
         * These are the screens' own header titles (`ScreenColumn`'s first argument), except where
         * a screen has no header: Me is its counts tile, Search its field placeholder and Help its
         * intro line. Asserting the title rather than "something changed" is what makes a mis-wired
         * row — one that navigates to the wrong screen — fail rather than pass.
         */
        val DESTINATION_MARKERS = mapOf(
            Dest.People.route to "Maya Ellison",
            Dest.FamilyTree.route to "Family tree",
            Dest.Calendar.route to "Calendar options",
            Dest.Me.route to "Next appt.",
            Dest.Assistant.route to "Assistant",
            Dest.Search.route to "Search or jump to…",
            Dest.Caregiver.route to "Caregiver overview",
            Dest.Documents.route to "Documents",
            Dest.Labs.route to "Lab results",
            Dest.Allergies.route to "Allergies & intolerances",
            Dest.Immunizations.route to "Immunisations",
            Dest.Travel.route to "Travel health",
            Dest.Screening.route to "Screening",
            Dest.CareTeam.route to "Care team",
            Dest.Insurance.route to "Insurance",
            Dest.MedicalHistory.route to "Medical history",
            Dest.Hubs.route to "Condition hubs",
            Dest.History.route to "Family & heredity",
            Dest.Genetics.route to "Genetics",
            Dest.Connections.route to "Connections",
            Dest.Sharing.route to "Shared links",
            Dest.Users.route to "Users",
            Dest.Health.route to "Health Connect",
            Dest.Integrations.route to "Where readings come from",
            Dest.ImportData.route to "Import",
            Dest.DataExport.route to "Your data",
            Dest.Reports.route to "Reports",
            Dest.YearReview.route to "Year in review",
            Dest.DataQuality.route to "Data quality",
            Dest.Settings.route to "Dates, times & units",
            Dest.PlanUsage.route to "Plan & limits",
            Dest.Security.route to "Security",
            Dest.SignInProtection.route to PROTECT_INTRO,
            Dest.Devices.route to "Devices",
            Dest.Audit.route to "Activity log",
            Dest.Help.route to "Answers about your privacy and using the app",
            Dest.Support.route to "Support",
            Dest.Reminders.route to "Reminders",
            Dest.Notifications.route to "Notifications",
        )
    }
}
