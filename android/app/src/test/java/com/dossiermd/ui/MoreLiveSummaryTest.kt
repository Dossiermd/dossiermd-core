package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MoreLiveSummaryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    /** Every registered destination, in the order the More route builds them: the drawn rows
     *  first inside their group, then the rest as plain rows with no summary. */
    private fun entries() = moreGroups.flatMap { group ->
        group.dests.sortedBy { if (it in morePrimaryDestinations) 0 else 1 }.map {
            val (label, summary) = morePresentation(it)
            HubEntry(it.route, label, it.icon, group.title.orEmpty(), summary.ifBlank { null })
        }
    }
    private fun document(id: String) = """{"id":"$id","member_id":"mem-1","filename":"report.pdf","content_type":"application/pdf","size_bytes":1024,"document_type":"lab","linked_record_ids":[]}"""
    @Before fun setup() {
        // OfflineState is process-global and shared across every class in the fork.
        OfflineState.markOnline()
        api = FakeApi().strict().on("$base/documents", "[${document("doc-1")}]")
            .on("$base/lab-panels", """[{"id":"lab-1","member_id":"mem-1","panel_type":"metabolic","panel_name":"Metabolic panel","collected_on":"2026-08-24","results":[]}]""")
            .on("$base/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
            .on("$base/records", "[]")
            .on("$base/family-history", """{"entries":[]}""")
            .on("units/$FAMILY_ID/connections", """[{"id":"in","status":"pending","direction":"incoming","other_family_id":"other","other_family_name":"Other family"},{"id":"out","status":"pending","direction":"outgoing","other_family_id":"other2","other_family_name":"Another family"}]""")
            .on("$base/shares/overview", """{"items":[{"id":"active","kind":"document_link","title":"Document","status":"active","created_at":"2026-09-01T08:00:00Z"},{"id":"expired","kind":"report_link","title":"Report","status":"expired","created_at":"2026-08-01T08:00:00Z"},{"id":"connection","kind":"connection","title":"Family","status":"active","created_at":"2026-08-01T08:00:00Z"}]}""")
            .on("$base/health-sources", """[{"id":"wrong","member_id":"mem-2","kind":"google_health","label":"Other person's phone","last_synced_at":"2026-09-09T12:00:00Z"},{"id":"self","member_id":"mem-1","kind":"google_health","label":"My phone","last_synced_at":"2026-09-08T10:00:00Z"}]""")
            .on("$base/integrations", """[{"id":"i1","member_id":"mem-1","provider":"oura","status":"active"},{"id":"i2","member_id":"mem-1","provider":"fitbit","status":"error"}]""")
    }
    @After fun close() { api.stop(); OfflineState.markOnline() }

    /**
     * Offline is not an error. "Connect to view details" belongs only on a row whose screen really
     * needs the network — telling the user that of a screen that renders from the vault sent them
     * away from one that works (it was said of Documents, which has since moved to Records; Health
     * Connect is More's row of that kind now). Settings keeps its role line, which is device-local
     * either way.
     */
    @Test fun offlineOnlyTellsRowsThatNeedTheNetworkToConnect() {
        OfflineState.markOffline(null)
        compose.renderScreen {
            MoreScreen(entries(), moreGroups.mapNotNull { it.title }, {}, api.repository(), testSession())
        }
        compose.awaitText("More")

        // Vault-served destinations keep their plain description and stay tappable.
        assertTrue(offlineRouteAvailable(Dest.Health.route))
        compose.onNodeWithText("Permissions and recent sync", substring = false).assertExists()
        compose.onNodeWithText("Appearance, security and features", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Owner · appearance and security", substring = false).assertExists()
        // A server-only destination says so, once per such row and never on Health Connect.
        assertFalse(offlineRouteAvailable(Dest.Integrations.route))
        val connect = compose.onAllNodesWithText("Connect to view details", substring = false)
            .fetchSemanticsNodes().size
        assertTrue("Server-only rows must still say to connect", connect > 0)
        compose.onNode(
            hasText("Connect to view details", substring = false) and hasAnyAncestor(
                hasClickAction() and hasAnyDescendant(hasText("Health Connect", substring = false)),
            ),
            useUnmergedTree = true,
        ).assertDoesNotExist()
        // Offline must not have gone to the network for a summary it could not have got.
        assertTrue(api.requests.isEmpty())
    }
    /** The solo Household row is an action, not a screen with details to fetch: offline it keeps its own line. */
    @Test fun offlineSoloAddAPersonRowKeepsItsOwnLine() {
        OfflineState.markOffline(null)
        val addPerson = HubEntry(ADD_PERSON_ACTION, "Add a person", Dest.People.icon, "Household", "Track someone else's health too")
        compose.renderScreen { MoreScreen(listOf(addPerson), listOf("Household"), {}, api.repository(), testSession()) }
        compose.awaitText("Add a person")
        compose.onNodeWithText("Track someone else's health too", substring = false).assertExists()
        compose.onNodeWithText("Connect to view details", substring = false).assertDoesNotExist()
    }

    @Test fun loadedLightHasRealSummariesAndExactNavigation() = populated(false)
    @Test fun loadedDarkDoubleTextKeepsSummariesAndActionsReachable() = populated(true)

    @Test fun headerVariantRequiresEveryCanonicalPrimaryRouteRatherThanAListSize() {
        val full = canonicalPrimaryEntries()
        val missingConnections = full.filterNot { it.route == Dest.Connections.route }
        val missingNotifications = full.filterNot { it.route == Dest.Notifications.route }
        // A duplicate of a row that is NOT the one missing below, so it cannot stand in for it.
        val duplicate = full.first { it.route == Dest.Sharing.route }.copy()
        val extra = full.first().copy(route = Dest.Support.route)
        val cases = listOf(
            Triple("full", full, ScreenTitleVariant.PROMINENT),
            Triple("full with duplicate and extra", full + duplicate + extra, ScreenTitleVariant.PROMINENT),
            Triple("missing with duplicate", missingConnections + duplicate, ScreenTitleVariant.STANDARD),
            Triple("missing with unrelated extra", missingConnections + extra, ScreenTitleVariant.STANDARD),
            Triple("missing notifications", missingNotifications, ScreenTitleVariant.STANDARD),
        )

        cases.forEach { (label, renderedEntries, expected) ->
            assertEquals(label, expected, moreHeaderTitleVariant(renderedEntries))
        }
    }

    @Test fun fullFinalPrimarySetUsesProminentTitleAndIntro() {
        compose.renderScreen {
            MoreScreen(entries(), moreGroups.mapNotNull { it.title }, {}, api.repository(), testSession())
        }
        awaitSummaries()

        compose.onNodeWithText("Household, schedule, sharing, data and settings", substring = false).assertExists()
        assertMoreTitleGeometry(fontSize = 26f, lineHeight = 28.6f)
        api.assertNoUnmatchedRequests()
    }

    @Test fun movingUtilitiesOutOfMoreKeepsTheFullMenuHeader() {
        val projected = entries().filter { entry ->
            moreGroups.flatMap { it.dests }.any {
                it.route == entry.route && (it.placement != NavPlacement.UTILITY || it == Dest.Notifications)
            }
        } + HubEntry(settingsPanelRoute("features"), "More features", Dest.Settings.icon, "System")
        assertEquals(ScreenTitleVariant.PROMINENT, moreHeaderTitleVariant(projected))
        // Utility placement is not a feature being hidden. A genuinely reduced menu still
        // uses the standard header, even if another route or duplicate fills the list.
        val reduced = projected.filterNot { it.route == Dest.Connections.route }
        assertEquals(ScreenTitleVariant.STANDARD, moreHeaderTitleVariant(reduced + projected.first()))
        compose.renderScreen { MoreScreen(projected, moreGroups.mapNotNull { it.title }, {}) }
        compose.onNodeWithText("Household, schedule, sharing, data and settings", substring = false).assertExists()
        assertMoreTitleGeometry(fontSize = 26f, lineHeight = 28.6f)
    }

    @Test fun recursivelyFilteredMissingPrimaryRouteUsesStandardTitleWithoutIntro() {
        compose.renderScreen {
            MoreScreen(
                entries(),
                moreGroups.mapNotNull { it.title },
                {},
                api.repository(),
                testSession().copy(featureFlags = mapOf("connections" to false)),
            )
        }
        awaitSummaries()

        compose.onNodeWithText("Connections", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Household, schedule, sharing, data and settings", substring = false).assertDoesNotExist()
        assertMoreTitleGeometry(fontSize = 24f, lineHeight = 26.4f)
        api.assertNoUnmatchedRequests()
    }

    private fun populated(large: Boolean) {
        val repo = api.repository()
        val selected = mutableListOf<String>()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MoreScreen(entries(), moreGroups.mapNotNull { it.title }, selected::add, repo, testSession())
        }
        compose.awaitText("1 waiting on you")
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Loading summary…").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("1 waiting on you").assertExists()
        compose.onNodeWithText("1", substring = false).assertExists()
        assertEquals("1", pendingConnectionBadge("1 waiting on you"))
        assertNull(pendingConnectionBadge("0 connected families"))
        compose.onNodeWithText("1 active link").assertExists()
        compose.onNodeWithText("1 active connection").assertExists()
        compose.onAllNodesWithText("Summary unavailable", substring = true).assertCountEquals(0)
        // Documents, Lab results and Family history left More with the Records group.
        compose.onNodeWithText("1 file · 1 KB").assertDoesNotExist()
        compose.capture(if (large) "more-live-summaries-dark-large" else "more-live-summaries-light")
        entries().forEach { entry ->
            compose.onNode(hasText(entry.label, substring = false) and hasClickAction()).performScrollTo().performClick()
            assertEquals(entry.route, selected.last())
        }
        assertTrue(api.requestUrls.any { it.contains("health-sources") && it.contains("member_id=mem-1") })
        assertFalse(api.requests.any { !it.startsWith("GET ") })
    }

    /** The live summaries that left More with the Records group carry on in the Records index — the
     *  same Documents summary, and the selected person's latest lab panel read with a limit of one. */
    @Test fun recordsRowsCarryTheSummariesThatLeftMore() {
        api.on("$base/supplements", "[]")
        compose.renderScreen(heightDp = 1400) {
            RecordsScreen(api.repository(), testSession(), "mem-1", null, solo = false, onOpen = {})
        }
        compose.awaitText("1 file · 1 KB")
        compose.awaitText("Metabolic panel")
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Loading summary…").fetchSemanticsNodes().isEmpty() }
        compose.onAllNodesWithText("Summary unavailable", substring = true).assertCountEquals(0)
        assertTrue(api.requestUrls.any { it.contains("lab-panels") && it.contains("limit=1") && it.contains("member_id=mem-1") })
        api.assertNoUnmatchedRequests()
        assertFalse(api.requests.any { !it.startsWith("GET ") })
    }
    /** Documents left More for Records, so the rule is held on a row More still summarises. */
    @Test fun failedConnectionsSummaryIsUnknownAndAccountChangeClearsPriorSummary() {
        val repo = api.repository()
        val session = mutableStateOf(testSession())
        val connectionsOnly = entries().filter { it.route == Dest.Connections.route }
        var selected: String? = null
        compose.renderScreen { MoreScreen(connectionsOnly, listOf("Sharing"), { selected = it }, repo, session.value) }
        compose.awaitText("1 waiting on you")
        api.on("units/$FAMILY_ID/connections", "{}", statusCode = 403)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "different-account")) }
        compose.awaitText("Summary unavailable · open details")
        compose.onNodeWithText("1 waiting on you").assertDoesNotExist()
        compose.onNodeWithText("0 connected families", substring = true).assertDoesNotExist()
        compose.capture("more-summary-failed-light")
        compose.onNodeWithText("Connections").performClick()
        assertEquals(Dest.Connections.route, selected)
        assertEquals(setOf("GET units/$FAMILY_ID/connections"), api.requests.toSet())
    }
    @Test fun missingSelfDoesNotReadOtherHealthSources() = runBlocking {
        val summary = moreRowSummary(api.repository(), testSession(selfMemberId = null), Dest.Health)
        assertEquals("Link your profile to sync", summary)
        assertFalse(api.requests.any { it.contains("health-sources") })
    }
    @Test fun cappedDocumentListDoesNotClaimCompleteTotalBytes() = runBlocking {
        api.on("$base/documents", (0 until 2000).joinToString(prefix = "[", postfix = "]") { document("doc-$it") })
        assertEquals("At least 2000 files", moreRowSummary(api.repository(), testSession(), Dest.Documents))
    }
    @Test fun disabledConnectionRowDoesNotReadItsData() {
        val repo = api.repository()
        compose.renderScreen {
            MoreScreen(entries().filter { it.route == Dest.Connections.route }, listOf("Sharing"), {}, repo,
                testSession().copy(featureFlags = mapOf("connections" to false)))
        }
        compose.awaitText("More")
        compose.onNodeWithText("Connections", substring = false).assertDoesNotExist()
        compose.onNodeWithText("1 waiting on you").assertDoesNotExist()
        assertTrue(api.requests.isEmpty())
    }

    private fun canonicalPrimaryEntries(): List<HubEntry> = listOf(
        Dest.Connections,
        Dest.Sharing,
        Dest.Health,
        Dest.Integrations,
        Dest.Settings,
        Dest.Audit,
        Dest.Notifications,
    ).map { destination ->
        val (label, summary) = morePresentation(destination)
        HubEntry(destination.route, label, destination.icon, "Test", summary)
    }

    private fun awaitSummaries() {
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("Loading summary…").fetchSemanticsNodes().isEmpty()
        }
        compose.waitForIdle()
    }

    private fun assertMoreTitleGeometry(fontSize: Float, lineHeight: Float) {
        val style = compose.onAllNodesWithText("More", substring = false, useUnmergedTree = true)
            .fetchSemanticsNodes()
            .flatMap { node ->
                val layouts = mutableListOf<TextLayoutResult>()
                node.config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
                layouts
            }
            .maxBy { it.layoutInput.style.fontSize.value }
            .layoutInput.style
        assertTrue(style.fontSize.isSp)
        assertEquals(fontSize, style.fontSize.value, 0f)
        assertTrue(style.lineHeight.isSp)
        assertEquals(lineHeight, style.lineHeight.value, 0.001f)
    }
}
