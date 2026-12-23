package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CaptureSearchIdentityTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi() }
    @After fun close() { api.stop() }

    // Twin: iOS SearchRoutingTests — old responses and non-regimen hits remain decodable.
    @Test fun searchHitDecodesMissingNullAndKnownRegimenKinds() {
        val gson = com.google.gson.Gson()
        for (kind in listOf("record", "supplement")) {
            for (extra in listOf("", """, "regimen_kind": null""")) {
                val old = gson.fromJson(
                    """{"kind":"$kind","id":"s1","title":"Fixture"$extra}""",
                    SearchHit::class.java,
                )
                assertNull(old.regimen_kind)
                assertEquals(kind, old.kind)
            }
        }
        for (regimenKind in listOf("medication", "supplement")) {
            val hit = gson.fromJson(
                """{"kind":"supplement","id":"s1","title":"Fixture","member_id":"m1","regimen_kind":"$regimenKind"}""",
                SearchHit::class.java,
            )
            assertEquals(regimenKind, hit.regimen_kind)
            assertEquals("supplement", hit.kind)
            assertEquals("m1", hit.member_id)
        }
        assertNull(SearchHit("record", "r1", "Fixture").regimen_kind)
    }

    // Twins: web api.test.ts / iOS SearchRoutingTests; API defaults remain private-free.
    @Test fun privateRegimenSearchRequiresExplicitOptIn() = compose.runSessionIo {
        api.on("families/$FAMILY_ID/search", """{"query":"Zinnia & fixture","hits":[],"truncated":false}""")
        val transport = api.service()
        transport.search(FAMILY_ID, "Zinnia & fixture")
        transport.search(FAMILY_ID, "Zinnia & fixture", includeOwnPrivateRegimen = false)
        transport.search(FAMILY_ID, "Zinnia & fixture", includeOwnPrivateRegimen = true)
        val urls = api.requestUrls.map { it.toHttpUrl() }.filter { it.encodedPath.endsWith("/search") }
        assertEquals(listOf("false", "false", "true"), urls.map { it.queryParameter("include_own_private_regimen") })
        assertTrue(urls.all { it.queryParameter("q") == "Zinnia & fixture" })
    }

    @Test fun sameFamilyAccountChangeRemovesSearchResultsAndRecentQueries() {
        val session = mutableStateOf(testSession())
        val repo = api.repository()
        api.on("families/$FAMILY_ID/search", """{"query":"private","truncated":false,"hits":[{"id":"doc-private","kind":"document","title":"First account letter"}]}""")
        compose.renderScreen {
            SearchScreen(repo, session.value, "mem-1", emptyList(), {}, {}, {}, { _, _ -> })
        }
        compose.onNodeWithText("Search or jump to…").performTextInput("private")
        compose.awaitText("First account letter")
        compose.onNodeWithText("First account letter").performClick()
        // Foreground search never persists queries, including after a successful selection.
        compose.onNodeWithText("Recent").assertDoesNotExist()
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "different-user")) }
        compose.onNodeWithText("First account letter").assertDoesNotExist()
        compose.onNodeWithText("Recent").assertDoesNotExist()
        compose.onAllNodesWithText("private", substring = false).assertCountEquals(0)
    }

    @Test fun readingQuickActionOpensTheStandalonePageDirectly() {
        var route = ""
        compose.renderScreen {
            SearchScreen(api.repository(), testSession(), "mem-1", emptyList(), {}, {}, { route = it }, { _, _ -> })
        }

        compose.onNodeWithText("Log a reading", substring = false).performClick()
        assertEquals("person/mem-1/reading", route)
    }

    @Test fun sameFamilyAccountChangeDiscardsUnconfirmedCapture() {
        val session = mutableStateOf(testSession())
        val repo = api.repository()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Wilson","is_self":true}]""")
        api.onMethod("families/$FAMILY_ID/voice-intent", "POST", """{"kind":"measurement","confidence":0.9,"transcript":"private reading","summary":"Weight reading","candidates":[],"member_id":"mem-1","member_name":"Maya Wilson","metric_type":"weight","value":71.2,"unit":"kg"}""")
        compose.renderScreen { VoiceAssistant(repo, session.value, {}, initialMemberId = "mem-1") }
        compose.awaitText("Recording for Maya")
        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo().performTextInput("private reading")
        compose.onNodeWithText("Parse").performClick()
        compose.awaitText("90% sure")
        compose.onNodeWithTag("voice-confirm-save").assertExists()
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "different-user")) }
        compose.onNodeWithTag("voice-confirm-save").assertDoesNotExist()
        compose.onNodeWithText("Heard: “private reading”").assertDoesNotExist()
        // The account switch remounts the capture screen fresh (idle, typing collapsed again),
        // rather than leaving a disabled Parse button bound to the discarded proposal.
        compose.onNodeWithText("Parse").assertDoesNotExist()
        assertFalse(api.requestBodies.any { it.second.endsWith("/apply") })
    }
    @Test fun regimenRoutesKeepSubtypePersonAndExactEncodedItem() {
        assertTrue(searchHitOpensDirectly("supplement"))
        assertEquals("medications/p%2F2?item=m%2F2", regimenSearchRoute("medication", "p/2", "m/2"))
        assertEquals("supplements/p2?item=s2", regimenSearchRoute("supplement", "p2", "s2"))
        assertNull(regimenSearchRoute("custom", "p2", "s2"))
        assertNull(searchResultDestination(SearchHit("supplement", "old", "Fixture", member_id = "p2")))
        assertEquals("medications/p2?item=m2", searchResultDestination(SearchHit("supplement", "m2", "Fixture", member_id = "p2", regimen_kind = "medication")))
    }

    @Test fun medicationAndSupplementResultsHaveTheirOwnLabels() = assertRegimenLabels(412, 1f)
    @Test fun medicationAndSupplementResultsHaveTheirOwnLabelsStacked() = assertRegimenLabels(320, 2f)

    // Twins: web GlobalSearch.failure.test.tsx / iOS SearchRoutingTests.
    @Test fun emptyTruncatedSearchWarnsAndWhitespaceEditStartsAFreshRead() {
        api.on("families/$FAMILY_ID/search", """{"query":"fixture","truncated":true,"hits":[]}""")
        val repo = api.repository()
        compose.renderScreen { SearchScreen(repo, testSession(), "mem-1", emptyList(), {}, {}, {}, { _, _ -> }) }
        compose.onNodeWithText("Search or jump to…").performTextInput("fixture")
        compose.awaitText("Some results are not shown. Refine your search.")
        compose.onNodeWithText("No matches.").assertDoesNotExist()

        api.on("families/$FAMILY_ID/search", """{"query":"fixture","truncated":false,"hits":[
            {"kind":"document","id":"fresh","title":"Refreshed fixture"}]}""")
        // Once it holds text the field no longer shows its placeholder, so it is found by its action.
        compose.onNode(androidx.compose.ui.test.hasSetTextAction()).performTextReplacement("fixture ")
        compose.awaitText("Refreshed fixture")
        compose.onNodeWithText("Some results are not shown. Refine your search.").assertDoesNotExist()
        assertEquals(2, api.requestUrls.count { it.contains("/search?") })
    }

    @Test fun emptyCompleteSearchDoesNotClaimTruncation() {
        api.on("families/$FAMILY_ID/search", """{"query":"fixture","truncated":false,"hits":[]}""")
        val repo = api.repository()
        compose.renderScreen { SearchScreen(repo, testSession(), "mem-1", emptyList(), {}, {}, {}, { _, _ -> }) }
        compose.onNodeWithText("Search or jump to…").performTextInput("fixture")
        compose.waitUntil(10_000) { api.requestUrls.count { it.contains("/search?") } == 1 }
        compose.awaitText("No matches.")
        compose.onNodeWithText("Some results are not shown. Refine your search.").assertDoesNotExist()
    }

    private fun assertRegimenLabels(widthDp: Int, fontScale: Float) {
        api.on("families/$FAMILY_ID/search", """{"query":"fixture","truncated":true,"hits":[
            {"kind":"supplement","regimen_kind":"medication","id":"m2","member_id":"mem-2","title":"Fixture medicine"},
            {"kind":"supplement","regimen_kind":"supplement","id":"s2","member_id":"mem-2","title":"Fixture vitamin"}]}""")
        val repo = api.repository()
        compose.renderScreen(widthDp = widthDp, fontScale = fontScale) {
            SearchScreen(repo, testSession(), "mem-1", emptyList(), {}, {}, {}, { _, _ -> })
        }
        compose.onNodeWithText("Search or jump to…").performTextInput("fixture")
        compose.awaitText("Fixture medicine")
        compose.onNodeWithTag("search-kind-m2", useUnmergedTree = true).assertTextEquals("Medication")
        compose.onNodeWithTag("search-kind-s2", useUnmergedTree = true).assertTextEquals("Supplement")
        compose.onNodeWithText("Private entries are excluded.", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Your own private medications and supplements are included", substring = true).assertExists()
        compose.onNodeWithText("Some results are not shown. Refine your search.").assertExists()
        assertTrue(api.requestUrls.filter { it.contains("/search?") }.all { it.toHttpUrl().queryParameter("include_own_private_regimen") == "true" })
    }

    private fun legacySearch(body: String = """[{"id":"old","member_id":"mem-2","kind":"medication","name":"Same name","active":false}]""", status: Int = 200) {
        api.on("families/$FAMILY_ID/search", """{"query":"fixture","hits":[{"kind":"supplement","id":"old","member_id":"mem-2","title":"Fixture result"}]}""")
        api.on("families/$FAMILY_ID/supplements", body, statusCode = status)
    }
    private fun selectLegacy() {
        compose.onNodeWithText("Search or jump to…").performTextInput("fixture")
        compose.awaitText("Fixture result")
        compose.onNodeWithText("Fixture result").performClick()
    }

    @Test fun legacyLookupUsesExactStoppedIdentityAndNotEqualName() {
        legacySearch("""[{"id":"first","member_id":"mem-2","kind":"supplement","name":"Same name","active":true},
            {"id":"old","member_id":"mem-2","kind":"medication","name":"Same name","active":false}]""")
        var opened: SearchHit? = null
        val repo = api.repository()
        compose.renderScreen { SearchScreen(repo, testSession(), "mem-1", emptyList(), {}, { opened = it }, {}, { _, _ -> }) }
        selectLegacy()
        compose.waitUntil(10_000) { opened != null }
        assertEquals("medications/mem-2?item=old", searchResultDestination(opened!!))
        val lookup = api.requestUrls.map { it.toHttpUrl() }.single { it.encodedPath.endsWith("/supplements") }
        assertEquals("mem-2", lookup.queryParameter("member_id"))
        assertEquals("true", lookup.queryParameter("include_inactive"))
        assertNull(lookup.queryParameter("kind"))
        compose.onNodeWithText("Recent").assertDoesNotExist()
    }

    @Test fun missingOrForeignLegacyItemCannotOpenAnotherRecord() {
        legacySearch("""[{"id":"old","member_id":"foreign","kind":"medication","name":"Same name","active":true}]""")
        var opened = false
        val repo = api.repository()
        compose.renderScreen { SearchScreen(repo, testSession(), "mem-1", emptyList(), { opened = true }, { opened = true }, {}, { _, _ -> }) }
        selectLegacy()
        compose.awaitText("This item is no longer available.")
        assertFalse(opened)
    }

    @Test fun failedLegacyLookupRetriesWithoutNavigating() {
        legacySearch("""{"detail":"unavailable"}""", 503)
        var opened: SearchHit? = null
        val repo = api.repository()
        compose.renderScreen { SearchScreen(repo, testSession(), "mem-1", emptyList(), {}, { opened = it }, {}, { _, _ -> }) }
        selectLegacy()
        compose.awaitText("Couldn't open this item. Try again.")
        assertNull(opened)
        legacySearch()
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntil(10_000) { opened != null }
        assertEquals("old", opened?.id)
    }

    @Test fun accountChangeRetiresPendingLegacyLookup() = pendingLookupBoundary("account")
    @Test fun familyChangeRetiresPendingLegacyLookup() = pendingLookupBoundary("family")
    @Test fun selfChangeRetiresPendingLegacyLookup() = pendingLookupBoundary("self")
    @Test fun personChangeRetiresPendingLegacyLookup() = pendingLookupBoundary("person")
    @Test fun signOutRetiresPendingLegacyLookup() = pendingLookupBoundary("sign-out")
    @Test fun closeRetiresPendingLegacyLookup() = pendingLookupBoundary("close")

    private fun pendingLookupBoundary(boundary: String) {
        legacySearch()
        val held = ControlledResponse()
        api.onMethodResponse("families/$FAMILY_ID/supplements", "GET") {
            held.respond("""[{"id":"old","member_id":"mem-2","kind":"medication","name":"Fixture","active":false}]""")
        }
        val session = mutableStateOf(testSession())
        val person = mutableStateOf("mem-1")
        val visible = mutableStateOf(true)
        var opened = false
        val repo = api.repository()
        compose.renderScreen {
            if (visible.value) SearchScreen(repo, session.value, person.value, emptyList(), {}, { opened = true }, {}, { _, _ -> }, onCancel = { visible.value = false })
        }
        try {
            selectLegacy()
            compose.waitUntil(5_000) { held.isPending }
            if (boundary == "close") compose.onNodeWithText("Cancel").performClick()
            else compose.runOnIdle {
                when (boundary) {
                    "account" -> session.value = session.value.copy(me = session.value.me.copy(id = "replacement"))
                    "family" -> session.value = session.value.copy(activeFamilyId = "replacement")
                    "self" -> session.value = session.value.copy(selfMemberId = "mem-2")
                    "person" -> person.value = "mem-2"
                    "sign-out" -> repo.tokens.clearMemory(sessionEnding = true)
                }
            }
            // Let the boundary recompose (key() disposes the old SearchContent) before the
            // response lands. Releasing in the same frame raced the dispose on a loaded runner.
            compose.waitForIdle()
        } finally { held.release() }
        compose.waitForIdle()
        compose.onNodeWithText("Fixture result").assertDoesNotExist()
        assertFalse(opened)
    }

    @Test fun operatorOffLegacyKindStaysUnavailable() {
        legacySearch()
        val repo = api.repository()
        var opened = false
        compose.renderScreen { SearchScreen(repo, testSession().copy(featureFlags = mapOf("medications" to false)), "mem-1", emptyList(), {}, { opened = true }, {}, { _, _ -> }) }
        selectLegacy()
        compose.awaitText("This item is currently unavailable.")
        assertFalse(opened)
    }

}
