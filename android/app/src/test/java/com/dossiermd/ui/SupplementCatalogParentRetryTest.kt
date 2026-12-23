package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList

/**
 * A custom regimen's "Save to my medications"
 * catalogue item is the PARENT of the regimen create, under its own key. Its failure used to be
 * swallowed (best effort), so a lost parent answer followed by a child refusal let the next Save
 * mint a NEW parent key and file a second catalogue item. Now a parent failure reaches the keyed
 * runner, and only a definitive parent refusal frees the next Save to mint a new parent.
 * TWIN: iOS Screens/SupplementDialogs.swift AddSupplementDialog (catalogParent.refused).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SupplementCatalogParentRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val parentJson = """{"id":"catalog-1","kind":"medication","name":"Fictional medicine","is_custom":true}"""
    private val childJson = """{"id":"supp-1","member_id":"mem-1","kind":"medication","active":true,"name":"Fictional medicine","frequency":"daily","target_per_day":1,"started_on":"2026-10-16"}"""
    private val parents = CopyOnWriteArrayList<String>()
    private val children = CopyOnWriteArrayList<String>()
    private var saved = 0

    @Before fun setup() {
        OfflineState.markOnline(); ActivePerson.memberId = "mem-1"
        api = FakeApi().on("$base/supplement-catalog", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun json(status: Int, body: String) = MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)

    /** [parent] / [child] answer the n-th (0-based) request to their endpoint. */
    private fun open(parent: (Int) -> MockResponse, child: (Int) -> MockResponse) {
        api.onMethodResponse("$base/supplement-catalog", "POST") { request ->
            parents.add(request.getHeader("Idempotency-Key").orEmpty()); parent(parents.size - 1)
        }
        api.onMethodResponse("$base/supplements", "POST") { request ->
            children.add(request.getHeader("Idempotency-Key").orEmpty()); child(children.size - 1)
        }
        val repo = api.repository(client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
        compose.renderScreen(heightDp = 1200) {
            AddSupplementDialog(repo, FAMILY_ID, "mem-1", listOf(MemberDto("mem-1", "Fictional person", is_self = true)), {},
                kind = "medication", defaultPrivate = false, onAuthorizationError = { false }, onDismiss = {}, onSaved = { saved++ })
        }
        click("Custom")
        compose.onNode(hasText("Name", substring = false) and hasSetTextAction()).performTextReplacement("Fictional medicine")
        compose.toggleDoseNotKnown()
        val save = hasContentDescription("Save to my medications for next time")
        if (compose.onAllNodes(save and hasAnyAncestor(hasScrollAction())).fetchSemanticsNodes().isNotEmpty()) {
            compose.onNode(save and hasAnyAncestor(hasScrollAction())).performScrollTo()
        }
        compose.onNode(save).performClick()
    }
    private fun click(label: String) {
        val matcher = hasText(label, substring = false) and hasClickAction()
        compose.waitUntil(10_000) { compose.onAllNodes(matcher and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        val target = matcher and isEnabled()
        // Pinned dialog buttons have no scroll ancestor; scroll only when one exists.
        if (compose.onAllNodes(target and hasAnyAncestor(hasScrollAction())).fetchSemanticsNodes().isNotEmpty()) {
            compose.onAllNodes(target and hasAnyAncestor(hasScrollAction())).onLast().performScrollTo().performClick()
        } else compose.onAllNodes(target).onLast().performClick()
    }

    @Test fun aLostParentAnswerIsRetriedUnderTheSameParentKey() {
        open(parent = { n -> if (n == 0) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST) else json(201, parentJson) },
            child = { json(201, childJson) })
        click("Add medication")
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        Assert.assertTrue("the child never went out after a lost parent", children.isEmpty())
        click("Retry")
        compose.waitUntil(10_000) { saved == 1 }
        Assert.assertEquals(2, parents.size)
        Assert.assertEquals("one catalogue item: Retry keeps the parent key", parents[0], parents[1])
        Assert.assertEquals(1, children.size)
    }

    @Test fun aConfirmedParentIsNotRecreatedWhenTheChildIsCorrected() {
        open(parent = { json(201, parentJson) },
            child = { n -> if (n == 0) json(422, """{"detail":"Check the fictional dose"}""") else json(201, childJson) })
        click("Add medication")
        compose.waitUntil(10_000) { children.size == 1 }
        compose.waitForIdle()
        click("Add medication")
        compose.waitUntil(10_000) { saved == 1 }
        Assert.assertEquals("the confirmed parent is never posted again", 1, parents.size)
        Assert.assertEquals(2, children.size)
        Assert.assertEquals("a correction keeps the regimen attempt's key", children[0], children[1])
    }

    @Test fun onlyADefinitiveParentRefusalMintsANewParentKey() {
        open(parent = { n -> if (n == 0) json(422, """{"detail":"Check the fictional name"}""") else json(201, parentJson) },
            child = { json(201, childJson) })
        click("Add medication")
        compose.waitUntil(10_000) { parents.size == 1 }
        compose.waitForIdle()
        click("Add medication")
        compose.waitUntil(10_000) { saved == 1 }
        Assert.assertEquals(2, parents.size)
        Assert.assertNotEquals("nothing was filed, so the corrected parent is a new intent", parents[0], parents[1])
        Assert.assertEquals(1, children.size)
    }
}
