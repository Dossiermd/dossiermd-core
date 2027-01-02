package com.dossiermd.ui

import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.design.StatusTagPlacement
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.createGraph
import androidx.navigation.navArgument
import androidx.navigation.compose.ComposeNavigator
import androidx.navigation.compose.composable

/**
 * The navigation rules that are not visual, and therefore not caught by a golden.
 *
 * A screenshot proves the bar looks right. It cannot prove that a pushed screen lights the tab it
 * belongs to, that a flag-reduced install drops an empty group rather than greying it, or that back
 * at a tab root goes to Today rather than out of the app. Those are the rules the model turns on,
 * so they are asserted here as pure functions over the destination tables.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ShellNavigationTest {
    // Policy twins: web/src/lib/nav.test.ts ↔ iOS TwinLogicTests.swift.
    private fun settingsNavigationFixture(): com.google.gson.JsonObject {
        val stream = requireNotNull(javaClass.getResourceAsStream("/settings_navigation_v1.json"))
        return stream.bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
    }

    @Test fun allCurrentRegistryLeavesHaveAnEntryPoint() {
        val rows = settingsNavigationFixture()["leaves"].asJsonArray.map { it.asJsonObject }
        val expected = rows.filter { row -> row["registry"].asJsonArray.any { it.asString == "android" } }
        val actual = navGroups.flatMap { it.dests }.flatMap { dest ->
            if (dest.hub.isEmpty()) listOf(dest.route) else dest.hub.map { it.route }
        }.toSet()
        assertEquals(expected.map { it["android"].asString }.toSet(), actual)
        assertEquals(actual.size, expected.size)
        for (row in rows) {
            assertTrue(row["id"].asString, row["journey"].asString.isNotBlank())
            if (listOf("web", "android", "ios").any { row[it].isJsonNull }) {
                assertTrue(row["id"].asString, row["reason"].asString.isNotBlank())
            }
        }
        for (row in expected) {
            val route = row["android"].asString
            val dest = navGroups.flatMap { it.dests }.first { d ->
                if (d.hub.isEmpty()) d.route == route else d.hub.any { it.route == route }
            }
            assertEquals(route, row["placement"].asString, dest.placement.name.lowercase())
            assertTrue(dest.visible { true }) // New placement is inert for existing consumers.
        }
        assertEquals(
            setOf(Dest.Settings, Dest.Help),
            navGroups.flatMap { it.dests }.filter { it.placement == NavPlacement.PINNED }.toSet(),
        )
        assertEquals(NavPlacement.UTILITY, Dest.ApiKeys.placement)
        assertEquals("intimacy", rows.first { it["id"].asString == "intimacy_log" }["android"].asString)
    }

    @Test fun intimacyIsAPrimaryTrackItemOnItsOwnFlagWhateverCycleDoes() {
        val track = navGroups.first { it.title == "Track" }.dests
        assertTrue(Dest.Intimacy in track)
        val cycleOnly = primaryNavGroups({ it == "cycle" }, false, false).flatMap { it.dests }
        assertFalse(Dest.Intimacy in cycleOnly)
        val intimacyOnly = primaryNavGroups({ it == "intimacy_log" }, false, false).flatMap { it.dests }
        assertTrue(Dest.Intimacy in intimacyOnly)
        assertFalse(Dest.ReproHub in intimacyOnly)
    }

    @Test fun loadingUsageHidesNothing() {
        assertFalse(soloMembers(null))
        assertFalse(soloUsers(null))
        assertTrue(navGroups.flatMap { it.dests }.all {
            navItemAvailable(it, { true }, soloMembers(null), soloUsers(null))
        })
        assertEquals("People", navItemLabel(Dest.People, { true }, false))
    }

    @Test fun downgradeKeepsExistingManagement() {
        for (element in settingsNavigationFixture()["usage_cases"].asJsonArray) {
            val row = element.asJsonObject
            val usage = com.google.gson.Gson().fromJson(row, com.dossiermd.data.UsageOut::class.java)
            val members = soloMembers(usage)
            val users = soloUsers(usage)
            assertEquals(!row["soloMembers"].asBoolean, navItemAvailable(Dest.Caregiver, { true }, members, users))
            assertEquals(!row["soloUsers"].asBoolean, navItemAvailable(Dest.Users, { true }, members, users))
            assertEquals(!(members && users), navItemAvailable(Dest.Connections, { true }, members, users))
            assertTrue(navItemAvailable(Dest.Sharing, { true }, members, users))
            assertEquals(if (members) "My profile" else "People", navItemLabel(Dest.People, { true }, members))
        }
    }

    @Test fun operatorOffWinsOverPersonallyVisible() {
        val flags = mapOf("medications" to false, "supplements" to false, "connections" to false, "support" to false)
        val flagOn: (String) -> Boolean = { com.dossiermd.data.operatorFlagValue(flags, it) }
        for (dest in listOf(Dest.MedsHub, Dest.Connections, Dest.Support)) {
            assertFalse(navItemAvailable(dest, flagOn, false, false))
        }
    }

    @Test fun singleEnabledRegimenChildHasItsOwnLabel() {
        for ((key, label) in listOf(
            "medications" to "Medications", "supplements" to "Supplements", "treatments" to "Treatment cycles",
        )) {
            assertEquals(label, navItemLabel(Dest.MedsHub, { it == key }, false))
            val projected = primaryNavGroups({ it == key }, false, false)
                .flatMap { it.dests }.single { it.route == key }
            assertEquals(label, projected.label)
            assertTrue(projected.hub.isEmpty())
        }
        assertEquals("Regimen", navItemLabel(Dest.MedsHub, { true }, false))
        assertFalse(navItemAvailable(Dest.MedsHub, { false }, false, false))
    }

    @Test fun treatmentCyclesIsARegimenChildInTheNav() {
        assertEquals(listOf("medications", "supplements", "treatments"), Dest.MedsHub.hub.map { it.route })
        assertFalse(Dest.Treatments in navGroups.flatMap { it.dests })
        assertEquals("treatments", flagByRoute["treatments"])
        assertEquals(TRENDS_ROUTE, tabOwning("treatments"))
        // The shared sub-view row reaches the page from either side, and a flagged-off child stays out.
        assertEquals(listOf("medications", "supplements", "treatments"), activeHubChildren("treatments") { true }.map { it.route })
        assertEquals(listOf("medications", "supplements"), activeHubChildren("medications") { it != "treatments" }.map { it.route })
    }

    @Test fun treatmentCyclesStillAnswersToItsOldNameInSearch() {
        assertTrue(navAliasMatches("treatments", "treatments"))
        assertFalse(navAliasMatches("medications", "treatments"))
    }

    @Test fun regimenKeepsOnlyEnabledChildrenWhenItsOwnRouteIsOff() {
        val flagOn: (String) -> Boolean = { it == "supplements" || it == "treatments" }
        assertEquals("Regimen", navItemLabel(Dest.MedsHub, flagOn, false))
        assertEquals(listOf("supplements", "treatments"), activeHubChildren("treatments", flagOn).map { it.route })
    }

    @Test fun primaryPolicyPreservesHiddenPreferencesAndTheCanonicalRegistry() {
        val fixture = settingsNavigationFixture()
        val hidden = fixture["existing_hidden"].asJsonArray.map { it.asString }
        val flagOn: (String) -> Boolean = { it !in hidden }
        val before = navGroups.map { it.title to it.dests.toList() }
        val groups = primaryNavGroups(flagOn, true, true)
        val routes = groups.flatMap { it.dests }.map { it.route }
        for (route in listOf("journal", "caregiver", "connections", "users", "audit", "settings", "help")) {
            assertFalse(route, route in routes)
        }
        assertTrue("measurements" in routes)
        assertTrue(groups.all { it.dests.isNotEmpty() })
        assertTrue(groups.flatMap { it.dests }.all { it.placement == NavPlacement.PRIMARY })
        assertEquals(fixture["existing_hidden"].asJsonArray.map { it.asString }, hidden)
        assertEquals(before, navGroups.map { it.title to it.dests.toList() })
        assertEquals("People", Dest.People.label)
        assertEquals(3, Dest.MedsHub.hub.size)
        // Hidden hub leaves retain their canonical route/flag entries for route recovery.
        assertEquals("cycle", flagByRoute["cycle"])
    }

    @Test fun starterSimulationUsesNativeAliasesWithoutChangingDefaults() {
        val fixture = settingsNavigationFixture()
        val visible = fixture["starter_simulation_visible_optional"].asJsonArray.map { it.asString }
        val hidden = fixture["hideable_keys"].asJsonArray.map { it.asString }.filter { it !in visible }
        val flagOn: (String) -> Boolean = { it !in hidden }
        assertEquals(
            listOf("Me", "Today", "Search", "My profile", "Measurements", "Medications", "Documents", "Medical history", "Calendar", "Your data"),
            primaryNavGroups(flagOn, true, true).flatMap { it.dests }.map { navItemLabel(it, flagOn, true) },
        )
        // Native aliases resolve stable section IDs; the screen displays the registry label.
        assertEquals("features", settingsPanelForArg("features"))
        assertEquals("Choose features", settingsSectionForArg("features")?.label)
        assertEquals("profile", settingsPanelForArg("profile"))
    }

    // -----------------------------------------------------------------------------------------
    // The bar itself
    // -----------------------------------------------------------------------------------------

    /** Four destinations, in order, identical for every unit. The centre add is an action, not one of these. */
    @Test fun theBarIsTodayTrendsRecordsMore() {
        assertEquals(listOf("home", "trends", "records", "more"), tabDestinations().map { it.route })
        assertEquals(listOf("Today", "Track", "Records", "More"), tabDestinations().map { it.label })
    }

    /** Four tabs, four glyphs: two tabs drawn alike would make the selected one ambiguous. */
    @Test fun theBarsIconsAreDistinct() {
        val icons = tabDestinations().map { it.icon.name }
        assertEquals(icons.size, icons.toSet().size)
    }

    // -----------------------------------------------------------------------------------------
    // Which tab owns a route (first match wins)
    // -----------------------------------------------------------------------------------------

    @Test fun ownershipFollowsTheSpec() {
        mapOf(
            "home" to "home", "me" to "home",
            "trends" to "trends", "trends/catalog" to "trends", "measurements/{memberId}" to "trends",
            "sleep" to "trends", "exercise/cardio" to "trends", "newborn" to "trends", "growth/{memberId}" to "trends",
            "all-entries" to "trends", "measurement-data" to "trends", "log/{eventId}" to "trends",
            "person/{memberId}/reading" to "trends",
            "records" to "records", "labs" to "records", "person/{memberId}" to "records",
            "person/{memberId}/timeline" to "records", "condition/{recordId}" to "records",
            "document/{documentId}" to "records", "collection/{collectionId}" to "records",
            "more" to "more", "people" to "more", "family-tree" to "more", "caregiver" to "more",
            "calendar" to "more", "reminders" to "more", "settings" to "more", "api-keys" to "more",
            "somewhere/else" to "home",
        ).forEach { (route, tab) -> assertEquals(route, tab, tabOwning(route)) }
        assertNull(tabOwning(null))
    }

    /**
     * The bar highlights the tab a *pushed* screen belongs to, not just a tab root. Without this a
     * user three screens deep in a tracker sees no tab selected and cannot tell where they are.
     */
    @Test
    fun `every trends destination including member routes is owned by the trends tab`() {
        trendsDests.forEach { dest ->
            val leaves = if (dest.hub.isEmpty()) listOf(dest.route) else dest.hub.map { it.route }
            leaves.forEach { route ->
                for (candidate in listOf(route, "$route/{memberId}", "$route/member-123")) {
                    assertEquals("$candidate should belong to Trends", TRENDS_ROUTE, tabOwning(candidate))
                }
            }
        }
    }

    /** Every Records leaf, member-scoped or not, lights Records. */
    @Test
    fun `every records destination including member routes is owned by the records tab`() {
        recordsDests.forEach { dest ->
            for (candidate in listOf(dest.route, "${dest.route}/{memberId}", "${dest.route}/member-123")) {
                assertEquals("$candidate should belong to Records", RECORDS_ROUTE, tabOwning(candidate))
            }
        }
    }

    /**
     * More indexes Me, but it does not own it: Me is the signed-in person's own view, the subject of
     * Today, so the bar lights Today while it is showing.
     */
    @Test
    fun `every more destination is owned by the more tab except me`() {
        moreGroups.flatMap { it.dests }.forEach { dest ->
            val expected = if (dest == Dest.Me) Dest.Home.route else MORE_ROUTE
            assertEquals("${dest.route} should belong to $expected", expected, tabOwning(dest.route))
        }
    }

    /** A person drill-down is their dossier (Records); logging a reading for them is Trends. */
    @Test
    fun `a person drill-down belongs to records and their reading page to trends`() {
        assertEquals(RECORDS_ROUTE, tabOwning("person/m-robert"))
        assertEquals(RECORDS_ROUTE, tabOwning("person/m-robert/timeline"))
        assertEquals(TRENDS_ROUTE, tabOwning("person/m-robert/reading?metric=weight"))
    }

    /**
     * Everything with no tab of its own falls to Today — which is also where back lands from a tab
     * root, so an unmapped screen can never leave the bar showing nothing.
     */
    @Test
    fun `an unmapped route falls back to today rather than to nothing`() {
        assertEquals(Dest.Home.route, tabOwning("unknown/abc"))
        assertEquals(Dest.Home.route, tabOwning("unknown"))
    }

    @Test fun contextualRoutesKeepTheirOwningTab() {
        for (route in listOf("collection/abc", "document/abc", "document-share/abc", "extract", "extract/abc", "condition/abc")) {
            assertEquals(route, RECORDS_ROUTE, tabOwning(route))
        }
        assertEquals(MORE_ROUTE, tabOwning("api-keys"))
        for (route in listOf("log/event-id", "measurement-data")) {
            assertEquals(route, TRENDS_ROUTE, tabOwning(route))
        }
    }

    @Test
    fun `optional assistant query routes retain More ownership`() {
        assertEquals(MORE_ROUTE, tabOwning("assistant?member={member}&ask={ask}"))
        assertEquals(MORE_ROUTE, tabOwning("assistant?member=mem-1&ask=lab%20results"))
    }

    @Test
    fun `only the matching tab switch entry pair hard cuts`() {
        val records = TabSwitchIntent("source", RECORDS_ROUTE)
        assertSame(EnterTransition.None, tabSwitchEnterTransition(records, "source", "person/{memberId}"))
        assertSame(ExitTransition.None, tabSwitchExitTransition(records, "source", "person/{memberId}"))
        val trends = TabSwitchIntent("source", TRENDS_ROUTE)
        assertSame(EnterTransition.None, tabSwitchEnterTransition(trends, "source", Dest.Measurements.route))
        assertSame(ExitTransition.None, tabSwitchExitTransition(trends, "source", Dest.Measurements.route))
        assertNull(tabSwitchEnterTransition(records, "other", "person/{memberId}"))
        assertNull(tabSwitchExitTransition(records, "source", MORE_ROUTE))
        assertNull(tabSwitchEnterTransition(null, "source", RECORDS_ROUTE))
        assertNull(tabSwitchExitTransition(null, "source", RECORDS_ROUTE))
    }

    // -----------------------------------------------------------------------------------------
    // Where back lands
    // -----------------------------------------------------------------------------------------

    /** No redirect, no special case: every tab's root is its own route. */
    @Test fun everyTabIsItsOwnRoot() {
        listOf("home", "trends", "records", "more").forEach { assertEquals(it, tabRootRoute(it)); assertTrue(isTabRoot(it, it)) }
        assertFalse(isTabRoot("sleep", "trends"))
    }

    /** Optional query arguments belong to the destination, not to another level of its stack. */
    @Test fun aQueryDoesNotTurnATabRootIntoADrillDown() {
        assertTrue(isTabRoot("trends?from=today", TRENDS_ROUTE))
        assertFalse(isTabRoot("sleep?log={log}", TRENDS_ROUTE))
        assertFalse(isTabRoot("trends/catalog", TRENDS_ROUTE))
        assertFalse(isTabRoot(null, TRENDS_ROUTE))
        assertFalse(isTabRoot(TRENDS_ROUTE, null))
    }

    /** No tab, no root — the bar shows nothing selected and back has nothing to compare against. */
    @Test
    fun `no tab has no root`() {
        assertNull(tabRootRoute(null))
    }

    // -----------------------------------------------------------------------------------------
    // The person chip and the hub row
    // -----------------------------------------------------------------------------------------

    @Test fun thePersonChipRidesTrendsAndPersonScopedRecords() {
        assertTrue(showsShellPersonChip("trends", "trends"))
        assertTrue(showsShellPersonChip("sleep/{memberId}", "trends"))
        assertFalse(showsShellPersonChip("all-entries", "trends"))
        assertFalse(showsShellPersonChip("medications/{memberId}", "trends"))   // places its own
        assertFalse(showsShellPersonChip("person/{memberId}/reading", "trends"))
        assertTrue(showsShellPersonChip("records", "records"))
        assertTrue(showsShellPersonChip("labs", "records"))
        assertTrue(showsShellPersonChip("history", "records"))
        assertFalse(showsShellPersonChip(FAMILY_HISTORY_PERSON_ROUTE, "records")) // names its person
        assertFalse(showsShellPersonChip("documents", "records"))                // family-level
        assertTrue(showsShellPersonChip("integrations", "more"))
        assertFalse(showsShellPersonChip("home", "home"))
        assertFalse(showsShellPersonChip("people", "more"))
    }

    /**
     * The person-scoped destinations More still holds: the rest of the old list moved to
     * Records with their group. Derived from the table rather than listed twice.
     */
    @Test fun thePersonScopedMoreDestinationsAreTheDataOnes() {
        assertEquals(setOf("integrations", "import-data", "yearreview"), personScopedMoreDests.map { it.route }.toSet())
        listOf("import-data", "yearreview", "integrations").forEach { assertTrue(it, showsShellPersonChip(it, MORE_ROUTE)) }
        listOf("settings", "connections", "users", "reports", "caregiver", "calendar")
            .forEach { assertFalse(it, showsShellPersonChip(it, MORE_ROUTE)) }
        assertFalse(showsShellPersonChip(null, TRENDS_ROUTE))
    }

    @Test fun hubsKeepTheirOneRowAndReproductiveHealthHasNone() {
        assertEquals(5, activeHubChildren("exercise/cardio") { true }.size)
        assertEquals(listOf("nutrition", "nutrition/trends"), activeHubChildren("nutrition") { true }.map { it.route })
        assertTrue(activeHubChildren("cycle") { true }.isEmpty())
    }

    @Test fun nutritionLeavesUseTodayAndTrendsIncludingPersonRoutes() {
        for (route in listOf("nutrition", "nutrition/trends", "nutrition/{memberId}")) {
            assertEquals(listOf("Today", "Trends"), activeHubChildren(route) { true }.map { it.label })
        }
        assertTrue(activeHubChildren("nutrition") { false }.isEmpty())
        assertTrue(activeHubChildren("measurements") { true }.isEmpty())
    }

    @Test fun aHubsRowDropsAChildWhoseFlagIsOff() {
        val children = activeHubChildren("exercise/strength") { it != "exercise_classes" }
        assertFalse(children.any { it.route == "exercise/classes" })
        assertEquals(listOf("supplements", "treatments"), activeHubChildren("medications") { it != "medications" }.map { it.route })
    }

    // -----------------------------------------------------------------------------------------
    // More
    // -----------------------------------------------------------------------------------------

    /**
     * `morePrimaryDestinations` is a presentation hint — the rows the design draws, which sort first
     * and carry live summaries — and never a gate. It used to be one, and twenty-five registered
     * destinations had no entry point anywhere in the app as a result. This asserts the inclusion.
     */
    @Test
    fun `more presentation labels every destination the index carries`() {
        assertEquals("Shared links", morePresentation(Dest.Sharing).first)
        assertEquals("Appearance, security and features", morePresentation(Dest.Settings).second)
        val indexed = moreGroups.flatMap { it.dests }
        listOf(Dest.People, Dest.FamilyTree, Dest.Me, Dest.Assistant, Dest.Search, Dest.Caregiver, Dest.Users,
            Dest.Reports, Dest.Help, Dest.Support, Dest.Reminders, Dest.Calendar)
            .forEach { assertTrue("${it.route} must be indexed by More", it in indexed) }
        // A row with no drawn label falls through to the destination's own, never to blank.
        indexed.forEach { assertTrue(it.route, morePresentation(it).first.isNotBlank()) }
        // Records owns Documents, Lab results and Family history now; the hint must not grow into a whitelist.
        assertEquals(7, morePrimaryDestinations.size)
        assertTrue(morePrimaryDestinations.none { it in recordsDests })
    }

    /**
     * Every registered destination has a tab or a row.
     *
     * With the drawer gone the only indexes are the four tabs, the Trends library, Records and More.
     * A destination in none of them is a screen the user cannot open. `JourneyInventoryTest` proves
     * the rows actually render and open; this is the cheap table-level half.
     */
    @Test
    fun `every registered destination is indexed by a tab trends records or more`() {
        val trendsRoutes = trendsDests.flatMap { d ->
            if (d.hub.isEmpty()) listOf(d.route) else d.hub.map { it.route } + d.route
        }
        val indexed = (moreGroups.flatMap { it.dests }.map { it.route } + trendsRoutes +
            recordsDests.map { it.route } + tabDestinations().map { it.route }).toSet()
        val stranded = navGroups.flatMap { it.dests }.map { it.route }.distinct()
            .filterNot { it in indexed }
        assertEquals("Destinations no index carries: $stranded", emptyList<String>(), stranded)
    }

    /**
     * Nothing is stranded behind the "fell through to Today" default. Today owns Me on purpose, so it
     * is a claim, not the fallback this test hunts for.
     */
    @Test
    fun `every destination the app ships belongs to a tab`() {
        val todaysOwn = setOf(Dest.Home.route, Dest.Me.route)
        val stranded = navGroups
            .flatMap { it.dests }
            .map { it.route }
            .distinct()
            .filter { tabOwning(it) == Dest.Home.route && it !in todaysOwn }
        assertEquals("Destinations with no way in: $stranded", emptyList<String>(), stranded)
    }

    // -----------------------------------------------------------------------------------------
    // The flag-reduced install
    // -----------------------------------------------------------------------------------------

    /** A group with no enabled children does not render — gone, not greyed. */
    @Test
    fun `a tracker whose flag is off is gone from trends`() {
        val enabledFlags = setOf("medications", "supplements")
        val visible = trendsDests.filter { it.visible { flag -> flag in enabledFlags } }

        assertTrue("Regimen survives", visible.any { it.route == Dest.MedsHub.route })
        assertFalse("Sleep is gone", visible.any { it.route == Dest.Sleep.route })
        assertFalse("Cycle is gone", visible.any { it.route == Dest.Cycle.route })
    }

    /**
     * Measurements carries no flag, so it survives a unit with everything switched off — which is
     * why Trends needs no feature-off screen of its own.
     */
    @Test
    fun `measurements survives a fully reduced install`() {
        assertEquals(listOf(Dest.Measurements.route), trendsDests.filter { it.visible { false } }.map { it.route })
    }

    /**
     * More's System group is never empty. A unit that switched something off has to be able to
     * switch it back on, and Settings is the only way — so it carries no flag and cannot be hidden.
     */
    @Test
    fun `the system group always has settings in it`() {
        val system = moreGroups.first { it.title == "System" }
        val visible = system.dests.filter { it.visible { false } }
        assertTrue(
            "Settings must survive every flag being off",
            visible.any { it.route == Dest.Settings.route },
        )
    }

    // -----------------------------------------------------------------------------------------
    // Offline and the bar's visibility
    // -----------------------------------------------------------------------------------------

    @Test fun offlineTabsAreAvailable() {
        listOf("home", "trends", "trends/catalog", "records", "more").forEach { assertTrue(it, offlineRouteAvailable(it)) }
        assertFalse(offlineRouteAvailable("track"))
    }

    @Test
    fun `standalone review routes hide the tab navigation`() {
        assertFalse(showShellNavigation("person/{memberId}/reading", soloPeople = false))
        assertFalse(showShellNavigation("log/{eventId}", soloPeople = false))
        assertFalse(showShellNavigation("extract", soloPeople = false))
        assertFalse(showShellNavigation("extract/{documentId}", soloPeople = false))
        assertFalse(showShellNavigation("document-share/{documentId}", soloPeople = false))
        // Opening a document (or a collection, or a condition hub) used to flash the bar
        // in, then out, then back in on the way to Share/Extract, which draw no bar — the design
        // never shows it on any of these pushed screens.
        assertFalse(showShellNavigation("document/{documentId}", soloPeople = false))
        assertFalse(showShellNavigation("collection/{collectionId}", soloPeople = false))
        assertFalse(showShellNavigation("condition/{recordId}", soloPeople = false))
        assertTrue(showShellNavigation("measurements", soloPeople = false))
        assertTrue(showShellNavigation("person/{memberId}", soloPeople = true))
        assertFalse(showShellNavigation("person/{memberId}", soloPeople = false))
    }

    // -----------------------------------------------------------------------------------------
    // Feature gates
    // -----------------------------------------------------------------------------------------

    @Test
    fun `feature guard resolves top level query member and drill down routes`() {
        assertEquals("assistant", featureFlagForRoute("assistant?member={member}&ask={ask}"))
        assertEquals("cycle", featureFlagForRoute("cycle/{memberId}"))
        assertEquals("exercise_classes", featureFlagForRoute("exercise/classes"))
        assertEquals("condition_hubs", featureFlagForRoute("condition/{recordId}"))
        assertEquals("documents", featureFlagForRoute("document/{documentId}"))
        assertEquals("documents", featureFlagForRoute("collection/{collectionId}"))
        assertEquals("lab_extraction", featureFlagForRoute("extract/{documentId}"))
        assertEquals("support", featureFlagForRoute("support/{ticketId}"))
        assertEquals("email_in", featureFlagForRoute("inbox"))
        assertEquals("email_in", featureFlagForRoute("inbox/{itemId}"))
        assertEquals(RECORDS_ROUTE, tabOwning("inbox/item-1"))
        assertFalse(showsShellPersonChip("inbox/item-1", RECORDS_ROUTE))
        assertFalse(offlineRouteAvailable("inbox"))
        assertFalse(offlineRouteAvailable("inbox/{itemId}"))
        assertNull(featureFlagForRoute("person/{memberId}"))
        assertNull(featureFlagForRoute("settings"))
    }

    @Test
    fun `every declared feature route resolves through the centralized guard`() {
        flagByRoute.forEach { (route, flag) ->
            assertEquals("$route should inherit $flag", flag, featureFlagForRoute(route))
            assertEquals("$route member route should inherit $flag", flag, featureFlagForRoute("$route/{memberId}"))
        }
    }

    @Test fun contextualSettingsKeepKeyManagementAndRawDataRetainsItsFeatureGate() {
        // Existing keys remain reviewable/revocable while public API creation is off.
        assertNull(featureFlagForRoute(Dest.ApiKeys.route))
        assertFalse(testSession(featureFlags = emptyMap()).canCreateApiKey)
        assertFalse(testSession(featureFlags = mapOf("public_api" to false)).canCreateApiKey)
        assertTrue(testSession(featureFlags = mapOf("public_api" to true)).canCreateApiKey)
        assertFalse(testSession(featureFlags = mapOf("public_api" to true)).copy(featureFlagsLive = false).canCreateApiKey)
        assertEquals("measurements", featureFlagForRoute(Dest.MeasurementData.route))
        // Measurement entry remains a core unflagged route, as declared in the navigation model.
        assertNull(featureFlagForRoute(Dest.Measurements.route))
    }

    // Every linked record type opens its own canonical read detail, flag-free.
    @Test fun linkedDocumentRecordsOpenTheirCanonicalRecordDetail() {
        assertEquals(
            "record/condition-1",
            linkedDocumentRecordRoute(
                RecordOut("condition-1", "mem-1", "condition", title = "Asthma"),
            ),
        )
        assertEquals(
            "record/note-1",
            linkedDocumentRecordRoute(
                RecordOut("note-1", "mem-2", "note", title = "Care note"),
            ),
        )
        assertNull(featureFlagForRoute("record/{recordId}"))
        assertEquals(RECORDS_ROUTE, tabOwning("record/{recordId}"))
        assertFalse(showShellNavigation("record/{recordId}", soloPeople = false))
        assertTrue(offlineRouteAvailable("record/{recordId}"))
    }

    // -----------------------------------------------------------------------------------------
    // Font scale
    // -----------------------------------------------------------------------------------------

    /**
     * The status tag leaves the trailing edge past 1.3x and sits under the value instead. At that
     * size a trailing pill either squeezes the title to two words or wraps, and once it is wide
     * enough to notice it reads as a button.
     */
    @Test
    fun `a status tag moves below the value past a 1_3x font scale`() {
        assertEquals(StatusTagPlacement.Trailing, StatusTagPlacement.forFontScale(1.0f))
        assertEquals(StatusTagPlacement.Trailing, StatusTagPlacement.forFontScale(1.3f))
        assertEquals(StatusTagPlacement.BelowValue, StatusTagPlacement.forFontScale(1.5f))
        assertEquals(StatusTagPlacement.BelowValue, StatusTagPlacement.forFontScale(2.0f))
    }

    // -----------------------------------------------------------------------------------------
    // Which rows accept a swipe
    // -----------------------------------------------------------------------------------------

    /**
     * `android/CLAUDE.md` (UI conventions) gives swipe-to-delete to user-entered records and withholds it from
     * "imported records and anything device-sourced". Measurements mixes both in one list, so
     * the rule is per row rather than per screen.
     */
    @Test
    fun `only a reading the person entered can be swiped away`() {
        assertTrue(isUserEntered("manual"))
        assertTrue(isUserEntered("home_test"))
        // The assistant is a way of typing, not a device.
        assertTrue(isUserEntered("voice"))

        assertFalse(isUserEntered("device"))
        assertFalse(isUserEntered("lab_import"))
        assertFalse(isUserEntered("health_app"))
    }

    /**
     * ObservationSource is stored `native_enum=False` so new sources never need a migration —
     * which means an unknown one will reach this client. It must not be swipeable by default:
     * whatever a future ingest adds, it is a source, and sources are not the user's to remove.
     */
    @Test
    fun `an unknown source is not swipeable`() {
        assertFalse(isUserEntered("some_future_wearable"))
        assertFalse(isUserEntered(""))
    }

    // -----------------------------------------------------------------------------------------
    // Chart pinch
    // -----------------------------------------------------------------------------------------

    private val day = 24L * 60 * 60 * 1000
    private val t0 = 1_700_000_000_000L

    /** Fingers apart narrows the window; fingers together widens it. */
    @Test
    fun `a pinch changes the window in the direction the fingers moved`() {
        val (inLo, inHi) = pinchWindow(t0, t0 + 10 * day, 2f, 0.5f, t0 - 50 * day, t0 + 50 * day)
        assertTrue("apart should show less time", inHi - inLo < 10 * day)

        val (outLo, outHi) = pinchWindow(t0, t0 + 10 * day, 0.5f, 0.5f, t0 - 50 * day, t0 + 50 * day)
        assertTrue("together should show more", outHi - outLo > 10 * day)
    }

    /** It never zooms past the data. A window wider than the series is just empty axis. */
    @Test
    fun `a pinch cannot open a window wider than the data`() {
        val dataMin = t0
        val dataMax = t0 + 10 * day
        val (lo, hi) = pinchWindow(t0, t0 + 10 * day, 0.01f, 0.5f, dataMin, dataMax)
        assertTrue(lo >= dataMin)
        assertTrue(hi <= dataMax)
    }

    /**
     * Nor can it collapse to nothing. Below the floor a run of readings taken minutes apart
     * lands on one pixel and the chart stops saying anything.
     */
    @Test
    fun `a pinch cannot collapse the window`() {
        val (lo, hi) = pinchWindow(t0, t0 + 10 * day, 20f, 0.5f, t0 - 50 * day, t0 + 50 * day)
        assertTrue("floor holds", hi - lo >= MIN_CHART_SPAN_MS)
    }

    /**
     * At an edge the window SLIDES rather than squashing. Shrinking the span because it ran off
     * the end would zoom by a different amount than the fingers asked for.
     */
    @Test
    fun `a pinch at the edge of the data slides instead of squashing`() {
        val dataMin = t0
        val dataMax = t0 + 10 * day
        // Focus hard left, so the naive window would start before dataMin.
        val (lo, hi) = pinchWindow(t0, t0 + 10 * day, 2f, 0f, dataMin, dataMax)
        assertEquals("pinned to the start", dataMin, lo)
        assertEquals("and kept the span the fingers asked for", 5 * day, hi - lo)
    }

    // -----------------------------------------------------------------------------------------
    // Icon identity
    // -----------------------------------------------------------------------------------------

    /**
     * **No two destinations may share a glyph unless the sharing is deliberate and recorded here.**
     *
     * The handoff names an icon for 31 destinations and then stops, listing eight screens with no
     * icon in the source: "Ask before choosing one. A wrong glyph on a medical row is a real
     * problem — an allergy row that reads as a note, a caregiver alert that reads as a setting."
     * Icons were chosen for all eight anyway, and three of them took a glyph the handoff had
     * already given to a different destination: Assessments wore Reports' `Assignment`,
     * Immunisations wore Treatments' `Vaccines`, and Condition hubs wore Measurements'
     * `MonitorHeart`. Two rows a tap apart rendered identically.
     *
     * A golden cannot catch this: each screen looks correct alone, and the collision only exists
     * between two screens. So it is asserted here, over the destination table, as an exact map —
     * a NEW share fails, and removing a sanctioned one fails too, because each is a decision.
     *
     * Scope is the top-level rows in [navGroups], which is where all eight of the unnamed
     * screens live and where all three collisions were. Destinations reached only as a hub
     * child (Medications, Supplements, Measurement data) and the sub-tab glyphs are excluded:
     * the handoff names every one of them, and they share only where it says to.
     */
    @Test
    fun `destination icons are unique except where the handoff shares them deliberately`() {
        val shared = navGroups.flatMap { it.dests }
            .groupBy { it.icon.name }
            .filterValues { it.size > 1 }
            .mapValues { (_, dests) -> dests.map { it.label }.sorted() }
            .toSortedMap()

        val sanctioned = sortedMapOf(
            // Listed twice in the More table, both as History.
            "Outlined.History" to listOf("Activity log", "Medical history"),
            // One row in the table: "Notifications / Reminders".
            "Outlined.Notifications" to listOf("Notifications", "Reminders"),
            // Pre-existing, and outside the handoff's table: it names only the People tab
            // and Me. Recorded so they cannot drift further, not endorsed.
            "Outlined.Group" to listOf("Connections", "People"),
            "Outlined.Favorite" to listOf("Family history", "Health", "Me"),
        )

        assertEquals(
            "a destination has taken a glyph another one already owns",
            sanctioned,
            shared,
        )
    }

    // -----------------------------------------------------------------------------------------
    // Route resolution
    // -----------------------------------------------------------------------------------------

    @Test fun staticHubLeavesWinOverMemberPlaceholdersInNavigation() {
        val controller = NavHostController(RuntimeEnvironment.getApplication())
        controller.navigatorProvider.addNavigator(ComposeNavigator())
        val graph = controller.createGraph(startDestination = "exercise") {
            composable("exercise") {}
            // Include the competing wildcard first: resolution must not rely on declaration order.
            composable("exercise/{memberId}") {}
            listOf("strength", "cardio", "classes", "sport").forEach { leaf ->
                composable("exercise/$leaf") {}
            }
            composable("nutrition/{memberId}") {}
            composable("nutrition/trends") {}
        }
        controller.setViewModelStore(androidx.lifecycle.ViewModelStore())
        val owner = object : androidx.lifecycle.LifecycleOwner {
            override val lifecycle = androidx.lifecycle.LifecycleRegistry(this)
        }
        owner.lifecycle.currentState = androidx.lifecycle.Lifecycle.State.RESUMED
        controller.setLifecycleOwner(owner)
        controller.graph = graph
        fun matched(route: String): androidx.navigation.NavBackStackEntry {
            controller.navigate(route)
            return requireNotNull(controller.currentBackStackEntry)
        }
        for (leaf in listOf("strength", "cardio", "classes", "sport")) {
            assertEquals("exercise/$leaf", matched("exercise/$leaf").destination.route)
        }
        assertEquals("nutrition/trends", matched("nutrition/trends").destination.route)
        assertEquals("exercise/{memberId}", matched("exercise/member-123").destination.route)
        assertEquals("member-123", matched("exercise/member-123").arguments?.getString("memberId"))
    }

    @Test fun populatedAssistantQueryWinsOverBareRouteAndDecodesPrompt() {
        val controller = NavHostController(RuntimeEnvironment.getApplication())
        controller.navigatorProvider.addNavigator(ComposeNavigator())
        val graph = controller.createGraph(startDestination = "assistant") {
            composable("assistant") {}
            composable("assistant?member={member}&ask={ask}", arguments = listOf(
                navArgument("member") { type = NavType.StringType; nullable = true; defaultValue = null },
                navArgument("ask") { type = NavType.StringType; nullable = true; defaultValue = null },
            )) {}
        }
        controller.setViewModelStore(androidx.lifecycle.ViewModelStore())
        val owner = object : androidx.lifecycle.LifecycleOwner {
            override val lifecycle = androidx.lifecycle.LifecycleRegistry(this)
        }
        owner.lifecycle.currentState = androidx.lifecycle.Lifecycle.State.RESUMED
        controller.setLifecycleOwner(owner)
        controller.graph = graph
        controller.navigate("assistant?member=member-123&ask=Labs%20%26%20sleep")
        val match = requireNotNull(controller.currentBackStackEntry)
        assertEquals("assistant?member={member}&ask={ask}", match.destination.route)
        assertEquals("member-123", match.arguments?.getString("member"))
        assertEquals("Labs & sleep", match.arguments?.getString("ask"))
    }

}
