package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.AuditEntryOut
import com.dossiermd.data.NEXT_CURSOR_HEADER
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.DossierMDTheme
import com.google.gson.JsonParser
import java.time.Instant
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Activity log's adaptive selection contract. [AuditRedesignTest] remains the owner of visual
 * grouping, full 502-row export, failure retry, and action-category coverage. This suite pins the
 * 839/840 behavior boundary, stable-id reconciliation, complete read owner, and the fact that
 * selecting a read-only audit entry never emits a write.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AuditAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val exportGates = mutableListOf<ExportPageGate>()
    private lateinit var api: FakeApi
    private lateinit var previousDateStyle: String
    private lateinit var previousTimeStyle: String
    private var previousTimeZone: String? = null

    @Before
    fun setup() {
        previousDateStyle = DateFormatPrefs.dateStyle
        previousTimeStyle = DateFormatPrefs.timeStyle
        previousTimeZone = DateFormatPrefs.timeZone
        DateFormatPrefs.dateStyle = "ymd"
        DateFormatPrefs.timeStyle = "h24"
        DateFormatPrefs.timeZone = "UTC"
        api = newApi().on(auditPath(), bothEntries())
    }

    @After
    fun teardown() {
        exportGates.forEach(ExportPageGate::open)
        DateFormatPrefs.dateStyle = previousDateStyle
        DateFormatPrefs.timeStyle = previousTimeStyle
        DateFormatPrefs.timeZone = previousTimeZone
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839KeepsTheExistingDialogAndBackDismissesItBeforeLeavingActivityLog() {
        lateinit var activity: ComponentActivity
        var atAudit by mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atAudit) { atAudit = false }
            if (atAudit) {
                AuditScreen(repo, testSession(), now = { FIXED_NOW })
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText(FIRST_LABEL, substring = false).performClick()

        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("Close", substring = false).assertExists()
        assertFirstDetail()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(FIRST_REASON, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_LABEL, substring = false).assertExists()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at1024CapturesTheSelectedAuditEntryPane() {
        val repo = api.repository()
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            AuditScreen(repo, testSession(), now = { FIXED_NOW })
        }
        compose.awaitText(SECOND_LABEL)
        val requestsBeforeSelection = api.requests.size

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        assertEquals("selection must not fetch or write", requestsBeforeSelection, api.requests.size)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsNotSelected()
        assertFirstDetail()
        val listLeft = compose.onNode(hasText(SECOND_LABEL) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_REASON, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("audit detail must be right of the retained activity list", detailLeft > listLeft)
        compose.capture("audit-adaptive-1024-entry-pane")
        assertOnlyGets()
    }

    @Test
    fun at840RetainsTheListReplacesTheSameRealDetailAndBackLeavesTheDestination() {
        lateinit var activity: ComponentActivity
        var atAudit by mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atAudit) { atAudit = false }
            if (atAudit) {
                AuditScreen(repo, testSession(), now = { FIXED_NOW })
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_LABEL)
        val requestsBeforeSelection = api.requests.size

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()

        assertEquals("selection must not fetch or write", requestsBeforeSelection, api.requests.size)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SECOND_LABEL, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Close", substring = false).assertDoesNotExist()
        assertFirstDetail()
        val listLeft = compose.onNode(hasText(SECOND_LABEL) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_REASON, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("audit detail must be right of the retained activity list", detailLeft > listLeft)
        compose.capture("audit-adaptive-840-entry-pane")

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(FIRST_RESOURCE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(FIRST_REASON, substring = false).assertDoesNotExist()
        assertSecondDetail()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RestoresAStableSelectedAuditEntryId() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { AuditScreen(repo, testSession(), now = { FIXED_NOW }) }
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        assertSecondDetail()
        val readsBeforeRestore = listReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            listReads(api) > readsBeforeRestore && compose.countOf(SECOND_REASON) > 0
        }
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        assertSecondDetail()
        assertOnlyGets()
    }

    @Test
    fun at840RestorationRejectsASelectedIdMissingFromTheCurrentPage() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { AuditScreen(repo, testSession(), now = { FIXED_NOW }) }
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        assertSecondDetail()
        val readsBeforeRestore = listReads(api)
        api.on(auditPath(), entries(firstEntry()))
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            listReads(api) > readsBeforeRestore &&
                compose.countOf(SECOND_LABEL) == 0 &&
                compose.countOf(FIRST_LABEL) > 0
        }
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SECOND_RESOURCE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_REASON, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun filteringAndFirstPageRefreshInvalidateSelectionAndStartAgainFromTheNewestPage() {
        api.onQuery(auditPath(), mapOf("limit" to "100"), page(100), nextCursor = OLDER_CURSOR)
            .onQuery(
                auditPath(),
                mapOf("limit" to "100", "cursor" to OLDER_CURSOR),
                entries(olderEntry()),
            )
            .onQuery(
                auditPath(),
                mapOf("actor" to "system"),
                entries(systemEntry()),
            )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AuditScreen(repo, testSession(), now = { FIXED_NOW })
        }
        compose.awaitText("Record 0")

        scrollTo("Load older entries")
        compose.onNodeWithText("Load older entries", substring = false).performClick()
        compose.waitUntil(20_000) { listReads(api) >= 2 }
        scrollTo(OLDER_LABEL)
        compose.onNode(hasText(OLDER_LABEL) and isSelectable()).performClick()
        compose.onNode(hasText(OLDER_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(OLDER_REASON, substring = false).assertExists()

        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(0)
        compose.onNodeWithText("Filter activity", substring = false).performClick()
        compose.onNodeWithText("System", substring = false).performClick()

        compose.onNodeWithText(OLDER_REASON, substring = false).assertDoesNotExist()
        compose.awaitText(SYSTEM_LABEL)
        compose.onNode(hasText(SYSTEM_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SYSTEM_REASON, substring = false).assertDoesNotExist()
        assertTrue(
            "loading older entries must send the page's cursor",
            auditUrls(api).any { it.queryParameter("cursor") == OLDER_CURSOR },
        )
        assertTrue(
            "a filter change must restart from the newest page",
            auditUrls(api).any {
                it.queryParameter("actor") == "system" && it.queryParameter("cursor") == null
            },
        )

        compose.onNode(hasText(SYSTEM_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText(SYSTEM_REASON, substring = false).assertExists()
        api.onQuery(
            auditPath(),
            mapOf("actor" to "system"),
            entries(refreshedEntry()),
        )
        compose.onNodeWithText("Refresh activity", substring = false).performClick()

        compose.onNodeWithText(SYSTEM_REASON, substring = false).assertDoesNotExist()
        compose.awaitText(REFRESHED_LABEL)
        compose.onNode(hasText(REFRESHED_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(REFRESHED_REASON, substring = false).assertDoesNotExist()
        compose.onNodeWithText("1 loaded · newest first", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun presetRangeUsesTheFrozenThroughDayInTheDisplayZone() {
        DateFormatPrefs.timeZone = "America/Los_Angeles"
        val frozenThrough = Instant.parse("2026-01-08T00:30:00Z")
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AuditScreen(repo, testSession(), now = { frozenThrough })
        }
        compose.awaitText(SECOND_LABEL)
        val readsBeforeRangeChange = listReads(api)

        compose.onNodeWithText("Filter activity", substring = false).performClick()
        compose.onNodeWithText("7D", substring = false).performClick()

        compose.waitUntil(20_000) {
            listReads(api) > readsBeforeRangeChange &&
                auditUrls(api).last().queryParameter("start") != null
        }
        val request = auditUrls(api).last()
        assertEquals("2025-12-31T08:00:00Z", request.queryParameter("start"))
        assertEquals("2026-01-08T00:30:00Z", request.queryParameter("end"))
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountFamilyAndRoleChangesHardCutBothPanesBeforeReplacementData() {
        var repo by mutableStateOf(api.repository())
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AuditScreen(repo, session, now = { FIXED_NOW })
        }
        compose.awaitText(SECOND_LABEL)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        assertFirstDetail()

        val replacementApi = newApi().on(
            auditPath(),
            entries(repositoryEntry()),
            bodyDelayMs = OWNER_DELAY_MS,
        )
        val replacementRepo = replacementApi.repository()
        compose.runOnIdle { repo = replacementRepo }

        assertGone(FIRST_LABEL, SECOND_LABEL, FIRST_REASON, FIRST_RESOURCE)
        compose.onNodeWithText("Loading activity…", substring = false).assertExists()
        compose.awaitText(REPOSITORY_LABEL)
        assertUnselectedWithoutDetail(REPOSITORY_LABEL, REPOSITORY_REASON)

        compose.onNode(hasText(REPOSITORY_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText(REPOSITORY_REASON, substring = false).assertExists()
        replacementApi.on(
            auditPath(),
            entries(accountEntry()),
            bodyDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "user-2"))
        }

        assertGone(REPOSITORY_LABEL, REPOSITORY_REASON, REPOSITORY_RESOURCE)
        compose.onNodeWithText("Loading activity…", substring = false).assertExists()
        compose.awaitText(ACCOUNT_LABEL)
        assertUnselectedWithoutDetail(ACCOUNT_LABEL, ACCOUNT_REASON)

        compose.onNode(hasText(ACCOUNT_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText(ACCOUNT_REASON, substring = false).assertExists()
        replacementApi.on(
            auditPath(SECOND_FAMILY_ID),
            entries(familyEntry()),
            bodyDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY_ID) }

        assertGone(ACCOUNT_LABEL, ACCOUNT_REASON, ACCOUNT_RESOURCE)
        compose.onNodeWithText("Loading activity…", substring = false).assertExists()
        compose.awaitText(FAMILY_LABEL)
        assertUnselectedWithoutDetail(FAMILY_LABEL, FAMILY_REASON)

        compose.onNode(hasText(FAMILY_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText(FAMILY_REASON, substring = false).assertExists()
        replacementApi.on(
            auditPath(SECOND_FAMILY_ID),
            entries(roleEntry()),
            bodyDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(FAMILY_LABEL, FAMILY_REASON, FAMILY_RESOURCE)
        compose.onNodeWithText("Loading activity…", substring = false).assertExists()
        compose.awaitText(ROLE_LABEL)
        assertUnselectedWithoutDetail(ROLE_LABEL, ROLE_REASON)
        assertOnlyGets()
    }

    @Test
    fun olderPage403HardCutsBothPanesAndRetryStartsFromTheFirstPageUnselected() {
        api.onQuery(auditPath(), mapOf("limit" to "100"), page(100), nextCursor = OLDER_CURSOR)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AuditScreen(repo, testSession(), now = { FIXED_NOW })
        }
        compose.awaitText("Record 0")
        compose.onNode(hasText("Record 0") and isSelectable()).performClick()
        compose.onNodeWithText("Page reason 0", substring = false).assertExists()

        api.on(auditPath(), """{"detail":"forbidden"}""", statusCode = 403)
        scrollTo("Load older entries")
        compose.onNodeWithText("Load older entries", substring = false).performClick()
        compose.awaitText("Could not load activity")

        assertGone("Record 0", "Record 99", "Page reason 0", "records/entry-0")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Try again", substring = false).assertExists()

        api.on(auditPath(), "[]", statusCode = 200)
            .onQuery(auditPath(), mapOf("limit" to "100"), entries(authRetryEntry()))
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(AUTH_RETRY_LABEL)

        assertUnselectedWithoutDetail(AUTH_RETRY_LABEL, AUTH_RETRY_REASON)
        assertEquals(
            "authorization retry must restart from the first page",
            null,
            auditUrls(api).last().queryParameter("cursor"),
        )
        assertOnlyGets()
    }

    @Test
    fun export401HardCutsListDetailAndDialogAndScreenRetryNeverReplaysTheExport() {
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AuditScreen(repo, testSession(), now = { FIXED_NOW }, onExportJson = {})
        }
        compose.awaitText(SECOND_LABEL)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        assertFirstDetail()

        compose.onNodeWithText("Export", substring = false).performClick()
        compose.onNodeWithText("Export activity", substring = false).assertExists()
        api.on(auditPath(), """{"detail":"expired"}""", statusCode = 401)
        compose.onNodeWithText("Export JSON", substring = false).performClick()

        compose.waitUntil(20_000) {
            compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() &&
                compose.countOf("Try again") == 1
        }
        assertGone(FIRST_LABEL, SECOND_LABEL, FIRST_REASON, FIRST_RESOURCE, "Export activity")
        assertEquals(1, exportReads(api))

        api.on(auditPath(), entries(authRetryEntry()), statusCode = 200)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(AUTH_RETRY_LABEL)

        assertUnselectedWithoutDetail(AUTH_RETRY_LABEL, AUTH_RETRY_REASON)
        assertEquals("screen retry must not replay the failed export", 1, exportReads(api))
        assertOnlyGets()
    }

    @Test
    fun selectedWideEntryKeepsFilteredExportAndPagingReadOnlyAndUnchanged() {
        api.onQuery(
            auditPath(),
            mapOf("actor" to "system", "q" to "laboratory"),
            entries(filteredEntry()),
        )
        var exported: String? = null
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AuditScreen(
                repo,
                testSession(role = "viewer"),
                now = { FIXED_NOW },
                onExportJson = { exported = it },
            )
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNodeWithText("Filter activity", substring = false).performClick()
        compose.onNodeWithText("System", substring = false).performClick()
        compose.onNodeWithText(
            "Search actions, resources or reasons",
            substring = false,
        ).performTextInput("laboratory")
        compose.awaitText(FILTERED_LABEL)

        val requestsBeforeSelection = api.requests.size
        compose.onNode(hasText(FILTERED_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText(FILTERED_REASON, substring = false).assertExists()
        compose.waitForIdle()
        assertEquals("opening a local audit detail must not call the API", requestsBeforeSelection, api.requests.size)

        api.onQuery(
            auditPath(),
            mapOf(
                "limit" to "500",
                "actor" to "system",
                "q" to "laboratory",
            ),
            entries(filteredEntry(), exportedEntry()),
        )
        compose.onNodeWithText("Export", substring = false).performClick()
        compose.onNodeWithText("Export JSON", substring = false).performClick()
        compose.waitUntil(20_000) { exported != null }
        compose.waitForIdle()

        val json = JsonParser.parseString(exported).asJsonObject
        assertEquals(FAMILY_ID, json["family_id"].asString)
        assertEquals("system", json["filters"].asJsonObject["actor"].asString)
        assertEquals("laboratory", json["filters"].asJsonObject["query"].asString)
        assertEquals(FIXED_NOW.toString(), json["filters"].asJsonObject["end"].asString)
        assertEquals(2, json["entries"].asJsonArray.size())
        assertTrue(
            "export must retain the active filters and its 500-row page size",
            auditUrls(api).any {
                it.queryParameter("limit") == "500" &&
                    it.queryParameter("cursor") == null &&
                    it.queryParameter("actor") == "system" &&
                    it.queryParameter("q") == "laboratory"
            },
        )
        compose.onNode(hasText(FILTERED_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(FILTERED_REASON, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableFirstExportPageStopsBeforeTheOlderPageAfterOwnerChange() {
        val gate = ExportPageGate().also { exportGates += it }
        val olderPageCalls = AtomicInteger()
        val repo = repositoryHoldingFirstExportPage(api, gate, olderPageCalls)
        var session by mutableStateOf(testSession())
        var exported: String? = null
        api.on(auditPath(SECOND_FAMILY_ID), entries(familyEntry()))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AuditScreen(
                repo,
                session,
                now = { FIXED_NOW },
                onExportJson = { exported = it },
            )
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNodeWithText("Export", substring = false).performClick()
        compose.onNodeWithText("Export JSON", substring = false).performClick()
        compose.waitUntil(5_000) { gate.entered.isCompleted }

        compose.runOnIdle {
            session = session.copy(
                me = session.me.copy(id = "user-2"),
                activeFamilyId = SECOND_FAMILY_ID,
            )
        }
        compose.awaitText(FAMILY_LABEL)
        assertUnselectedWithoutDetail(FAMILY_LABEL, FAMILY_REASON)

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        assertEquals("disposed export must stop before requesting the older page", 0, olderPageCalls.get())
        assertEquals("disposed export must not publish JSON", null, exported)
        assertGone(FIRST_LABEL, SECOND_LABEL, FIRST_REASON, "Export activity")
        assertOnlyGets()
    }

    private fun assertFirstDetail() {
        // The list row's subtitle is now "actor · reason", not the bare actor alone, so
        // the row match is a substring while the detail pane's plain actor line is still exact.
        compose.onAllNodesWithText(FIRST_ACTOR, substring = true).assertCountEquals(2)
        compose.onNodeWithText(FIRST_TIME, substring = false).assertExists()
        compose.onNodeWithText(FIRST_RESOURCE, substring = false).assertExists()
        compose.onNodeWithText(FIRST_REASON, substring = false).assertExists()
    }

    private fun assertSecondDetail() {
        compose.onAllNodesWithText(SECOND_ACTOR, substring = true).assertCountEquals(2)
        compose.onNodeWithText(SECOND_TIME, substring = false).assertExists()
        compose.onNodeWithText(SECOND_RESOURCE, substring = false).assertExists()
        compose.onNodeWithText(SECOND_REASON, substring = false).assertExists()
    }

    private fun assertUnselectedWithoutDetail(label: String, reason: String) {
        compose.onNode(hasText(label) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(reason, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertGone(vararg text: String) {
        text.forEach { compose.onAllNodesWithText(it, substring = true).assertCountEquals(0) }
    }

    private fun scrollTo(text: String) {
        if (compose.onAllNodesWithText(text, substring = false).fetchSemanticsNodes().isEmpty()) {
            compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText(text))
        }
    }

    private fun assertOnlyGets() {
        val requests = apis.flatMap { it.requests }
        assertTrue("Audit selection and export must stay read-only: $requests", requests.all { it.startsWith("GET ") })
    }

    private fun listReads(target: FakeApi): Int = auditUrls(target).count {
        it.queryParameter("limit") == "100"
    }

    private fun exportReads(target: FakeApi): Int = auditUrls(target).count {
        it.queryParameter("limit") == "500"
    }

    private fun auditUrls(target: FakeApi) = target.requestUrls.map { it.toHttpUrl() }.filter {
        it.encodedPath.trimStart('/').endsWith("/audit")
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun repositoryHoldingFirstExportPage(
        api: FakeApi,
        gate: ExportPageGate,
        olderPageCalls: AtomicInteger,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun auditLog(
                familyId: String,
                limit: Int,
                cursor: String?,
                action: String?,
                actor: String?,
                q: String?,
                start: String?,
                end: String?,
                view: String?,
            ): retrofit2.Response<List<AuditEntryOut>> {
                if (familyId == FAMILY_ID && limit == 500) {
                    if (cursor == null) return gate.hold(
                        retrofit2.Response.success(fullExportPage(), okhttp3.Headers.headersOf(NEXT_CURSOR_HEADER, OLDER_CURSOR)),
                    )
                    if (cursor == OLDER_CURSOR) {
                        olderPageCalls.incrementAndGet()
                        return retrofit2.Response.success(emptyList())
                    }
                }
                return raw.auditLog(familyId, limit, cursor, action, actor, q, start, end, view)
            }
        })
        return repo
    }

    private fun auditPath(familyId: String = FAMILY_ID) = "families/$familyId/audit"

    private fun entries(vararg rows: String) = rows.joinToString(",", "[", "]")

    private fun row(
        id: String,
        action: String,
        actor: String,
        stamp: String,
        resource: String,
        reason: String,
        actorType: String = "user",
    ) = """{"id":"$id","created_at":"$stamp","actor_type":"$actorType","actor_label":"$actor","action":"$action","resource":"$resource","reason":"$reason"}"""

    private fun firstEntry() = row(
        id = "audit-first",
        action = "record_update",
        actor = FIRST_ACTOR,
        stamp = "2026-09-08T10:30:00Z",
        resource = FIRST_RESOURCE,
        reason = FIRST_REASON,
    )

    private fun secondEntry() = row(
        id = "audit-second",
        action = "share_read",
        actor = SECOND_ACTOR,
        stamp = "2026-09-07T15:45:00Z",
        resource = SECOND_RESOURCE,
        reason = SECOND_REASON,
    )

    private fun bothEntries() = entries(firstEntry(), secondEntry())

    private fun page(count: Int) = (0 until count).joinToString(",", "[", "]") {
        row(
            id = "entry-$it",
            action = "record_$it",
            actor = "Page actor $it",
            stamp = "2026-09-08T10:30:00Z",
            resource = "records/entry-$it",
            reason = "Page reason $it",
        )
    }

    private fun fullExportPage() = (0 until 500).map {
        AuditEntryOut(
            id = "held-export-$it",
            created_at = "2026-09-08T09:15:00Z",
            actor_type = "user",
            actor_label = "Held export actor",
            action = "record_read",
            resource = "records/held-export-$it",
            reason = "Held old-owner export page",
        )
    }

    private fun olderEntry() = row(
        id = "audit-older",
        action = "older_record",
        actor = "Older page actor",
        stamp = "2026-09-06T09:00:00Z",
        resource = "records/older",
        reason = OLDER_REASON,
    )

    private fun systemEntry() = row(
        id = "audit-system",
        action = "system_maintenance",
        actor = "System worker",
        stamp = "2026-09-08T08:00:00Z",
        resource = "system/maintenance",
        reason = SYSTEM_REASON,
        actorType = "system",
    )

    private fun refreshedEntry() = row(
        id = "audit-refreshed",
        action = "policy_read",
        actor = "System policy worker",
        stamp = "2026-09-08T07:00:00Z",
        resource = "policies/latest",
        reason = REFRESHED_REASON,
        actorType = "system",
    )

    private fun repositoryEntry() = boundaryEntry(
        id = "audit-repository",
        action = "repository_read",
        actor = "Repository actor",
        resource = REPOSITORY_RESOURCE,
        reason = REPOSITORY_REASON,
    )

    private fun accountEntry() = boundaryEntry(
        id = "audit-account",
        action = "account_read",
        actor = "Account actor",
        resource = ACCOUNT_RESOURCE,
        reason = ACCOUNT_REASON,
    )

    private fun familyEntry() = boundaryEntry(
        id = "audit-family",
        action = "family_read",
        actor = "Family actor",
        resource = FAMILY_RESOURCE,
        reason = FAMILY_REASON,
    )

    private fun roleEntry() = boundaryEntry(
        id = "audit-role",
        action = "role_read",
        actor = "Role actor",
        resource = "roles/viewer",
        reason = ROLE_REASON,
    )

    private fun authRetryEntry() = boundaryEntry(
        id = "audit-auth-retry",
        action = "auth_retry_read",
        actor = "Retry actor",
        resource = "sessions/retry",
        reason = AUTH_RETRY_REASON,
    )

    private fun filteredEntry() = boundaryEntry(
        id = "audit-filtered",
        action = "laboratory_export",
        actor = "System laboratory worker",
        resource = "labs/filtered",
        reason = FILTERED_REASON,
        actorType = "system",
    )

    private fun exportedEntry() = boundaryEntry(
        id = "audit-exported",
        action = "laboratory_read",
        actor = "System laboratory worker",
        resource = "labs/exported",
        reason = "Second matching export entry",
        actorType = "system",
    )

    private fun boundaryEntry(
        id: String,
        action: String,
        actor: String,
        resource: String,
        reason: String,
        actorType: String = "user",
    ) = row(
        id = id,
        action = action,
        actor = actor,
        stamp = "2026-09-08T09:15:00Z",
        resource = resource,
        reason = reason,
        actorType = actorType,
    )

    private class ExportPageGate {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun <T> hold(page: T): T {
            entered.complete(Unit)
            return try {
                withContext(NonCancellable) {
                    release.await()
                    page
                }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        val FIXED_NOW: Instant = Instant.parse("2026-09-08T18:00:00Z")
        const val SECOND_FAMILY_ID = "fam-2"
        const val OLDER_CURSOR = "older"
        const val OUTSIDE = "Outside activity log"
        const val OWNER_DELAY_MS = 400L

        const val FIRST_LABEL = "Record updated"
        const val FIRST_ACTOR = "Alice Example"
        const val FIRST_TIME = "2026-09-08 10:30"
        const val FIRST_RESOURCE = "records/audit-first"
        const val FIRST_REASON = "Updated allergy history"

        const val SECOND_LABEL = "Share viewed"
        const val SECOND_ACTOR = "Bob Example"
        const val SECOND_TIME = "2026-09-07 15:45"
        const val SECOND_RESOURCE = "shares/audit-second"
        const val SECOND_REASON = "Opened the family report"

        const val OLDER_LABEL = "Older record"
        const val OLDER_REASON = "Loaded from the older page"
        const val SYSTEM_LABEL = "System maintenance"
        const val SYSTEM_REASON = "Matched the System filter"
        const val REFRESHED_LABEL = "Policy viewed"
        const val REFRESHED_REASON = "Arrived on the refreshed first page"

        const val REPOSITORY_LABEL = "Repository viewed"
        const val REPOSITORY_RESOURCE = "repositories/replacement"
        const val REPOSITORY_REASON = "Replacement repository activity"
        const val ACCOUNT_LABEL = "Account viewed"
        const val ACCOUNT_RESOURCE = "accounts/user-2"
        const val ACCOUNT_REASON = "Replacement account activity"
        const val FAMILY_LABEL = "Family viewed"
        const val FAMILY_RESOURCE = "families/fam-2"
        const val FAMILY_REASON = "Replacement family activity"
        const val ROLE_LABEL = "Role viewed"
        const val ROLE_REASON = "Viewer-role activity"

        const val AUTH_RETRY_LABEL = "Auth retry viewed"
        const val AUTH_RETRY_REASON = "Fresh activity after authorization retry"
        const val FILTERED_LABEL = "Laboratory export"
        const val FILTERED_REASON = "Matches the active laboratory search"
    }
}
