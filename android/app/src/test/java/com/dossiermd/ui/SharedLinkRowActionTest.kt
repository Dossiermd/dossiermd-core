package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36], application=android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SharedLinkRowActionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val overview = """{"items":[
        {"kind":"document_link","id":"doc-link","title":"Discharge summary","subtitle":"Robert · one document","status":"active","created_at":"2026-09-01","expires_at":"2026-09-15","access_count":2,"last_accessed_at":"2026-09-08"},
        {"kind":"report_link","id":"report-link","title":"Robert's health report","status":"active","created_at":"2026-09-01","access_count":0},
        {"kind":"document_link","id":"closed","title":"Older lab report","status":"expired","created_at":"2026-08-01","access_count":1}] }"""
    @Before fun setup() { api=FakeApi().on("$base/shares/overview", overview) }
    @After fun cleanup() { api.stop() }
    @Test fun rowRevokeRetainsExactDocumentAfterFailureAndRetries() = exercise(false)
    @Test fun rowRevokeAndDetailsRemainReachableInDarkDoubleText() = exercise(true)

    @Test fun activeLinksShareOneReferenceSectionCard() {
        compose.renderScreen { SharingScreen(api.repository(), testSession()) }
        compose.awaitText("Robert's health report")

        compose.onAllNodesWithTag("active-shared-links-card").assertCountEquals(1)
        compose.onNode(
            hasTestTag("active-shared-links-card") and
                hasAnyDescendant(hasText("Discharge summary", substring = false)) and
                hasAnyDescendant(hasText("Robert's health report", substring = false)),
        ).assertExists()
    }

    @Test fun bulkRevokeLivesInTheReferenceHeader() {
        compose.renderScreen { SharingScreen(api.repository(), testSession()) }
        compose.awaitText("Robert's health report")

        compose.onAllNodesWithContentDescription("Revoke all active links").assertCountEquals(1)
        val action = compose.onNodeWithContentDescription("Revoke all active links")
            .fetchSemanticsNode().boundsInRoot
        val section = compose.onNodeWithText("ACTIVE", substring = false)
            .fetchSemanticsNode().boundsInRoot
        assertTrue("header action precedes the active section", action.bottom <= section.top)
    }

    @Test fun fastPullDoesNotLeakRefreshingIntoHeldMutationReload() {
        val repo = api.repository()
        val path = "$base/document-share-links/doc-link"
        val refreshed = overview.replace("Robert's health report", "Updated health report")
        compose.renderScreen { SharingScreen(repo, testSession()) }
        compose.awaitText("Robert's health report")

        api.on("$base/shares/overview", refreshed)
        compose.onNodeWithTag(PULL_REFRESH_TAG).performTouchInput {
            swipe(
                start = percentOffset(0.5f, 0.28f),
                end = percentOffset(0.5f, 0.86f),
                durationMillis = 700,
            )
        }
        compose.waitUntil(5_000) {
            api.requests.count { it == "GET $base/shares/overview" } == 2
        }
        compose.awaitText("Updated health report")

        api.onMethod(path, "DELETE", "{}", statusCode = 503)
        api.on("$base/shares/overview", refreshed, bodyDelayMs = 1_200)
        compose.onNodeWithContentDescription("Revoke Discharge summary").performScrollTo().performClick()
        compose.onNode(hasText("Revoke") and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("1 revocation failed. Retry only these remaining items.")
        compose.waitUntil(5_000) {
            api.requests.count { it == "GET $base/shares/overview" } == 3
        }

        compose.onNodeWithTag(PULL_REFRESH_TAG).assert(
            SemanticsMatcher.expectValue(
                SemanticsProperties.StateDescription,
                "Pull to refresh",
            ),
        )
    }

    private fun exercise(large: Boolean) {
        val repo=api.repository()
        val path="$base/document-share-links/doc-link"
        api.onMethod(path, "DELETE", "{}", statusCode=503, bodyDelayMs=1000)
        compose.renderScreen(widthDp=412,heightDp=892,theme=if(large) ThemeMode.DARK else ThemeMode.LIGHT,fontScale=if(large) 2f else 1f) {
            SharingScreen(repo,testSession())
        }
        compose.awaitText("Robert's health report")
        api.on("$base/shares/overview", overview, bodyDelayMs = 1_200)
        compose.capture(if(large) "shared-link-row-actions-dark-large" else "shared-link-row-actions-light")
        compose.onNodeWithText("Discharge summary").performScrollTo().performClick()
        compose.awaitText("Status: Active")
        compose.onNodeWithText("Done").performClick()
        compose.onNodeWithContentDescription("Revoke Discharge summary").performScrollTo().performClick()
        compose.awaitText("Revoke access?")
        val confirm=hasText("Revoke") and hasAnyAncestor(isDialog())
        compose.onNode(confirm).performClick()
        compose.onNode(confirm).assertIsNotEnabled()
        compose.onNodeWithText("Keep access").assertIsNotEnabled()
        compose.awaitText("1 revocation failed. Retry only these remaining items.")
        compose.waitUntil(5_000) {
            api.requests.count { it == "GET $base/shares/overview" } == 2
        }
        compose.onNodeWithTag(PULL_REFRESH_TAG).assert(
            SemanticsMatcher.expectValue(
                SemanticsProperties.StateDescription,
                "Pull to refresh",
            ),
        )
        compose.onAllNodesWithText("1 revocation failed. Retry only these remaining items.")
            .assertCountEquals(1)
        compose.onNode(hasText("Discharge summary") and hasAnyAncestor(isDialog())).assertExists()
        assertEquals(1,api.requests.count { it=="DELETE $path" })
        assertFalse(api.requests.any { it=="DELETE $base/report-links/report-link" })
        compose.capture(if(large) "shared-link-row-retry-dark-large" else "shared-link-row-retry-light")
        api.onMethod(path,"DELETE","{}",statusCode=200,bodyDelayMs=0)
        api.on("$base/shares/overview",overview.replace("\"id\":\"doc-link\",\"title\":\"Discharge summary\",\"subtitle\":\"Robert · one document\",\"status\":\"active\"", "\"id\":\"doc-link\",\"title\":\"Discharge summary\",\"subtitle\":\"Robert · one document\",\"status\":\"revoked\""))
        compose.onNode(confirm).performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.awaitText("1 active · 2 expired or revoked")
        compose.onNodeWithContentDescription("Revoke Discharge summary").assertDoesNotExist()
        assertEquals(2,api.requests.count { it=="DELETE $path" })
        assertEquals(2,api.requests.count { it.startsWith("DELETE ") })
    }
    @Test fun nonManagerSeesDetailsWithoutAnyRevokeAffordance() {
        // A member revokes only links the server says are theirs (`can_revoke`);
        // these were made by someone else, so no Revoke appears anywhere.
        api.on("$base/shares/overview", overview.replace("\"status\":\"active\",", "\"status\":\"active\",\"can_revoke\":false,"))
        val repo=api.repository()
        compose.renderScreen { SharingScreen(repo,testSession(role="member")) }
        compose.awaitText("Robert's health report")
        compose.onAllNodesWithText("Revoke").assertCountEquals(0)
        compose.onNodeWithContentDescription("Revoke Older lab report").assertDoesNotExist()
        compose.onNodeWithText("Discharge summary").performClick()
        compose.awaitText("Status: Active")
        compose.onAllNodesWithText("Revoke").assertCountEquals(0)
    }
    @Test fun accountSwitchClearsExactPendingTargetEvenWithinSameFamily() {
        val repo=api.repository()
        val session=mutableStateOf(testSession())
        compose.renderScreen { SharingScreen(repo,session.value) }
        compose.awaitText("Discharge summary")
        compose.onNodeWithContentDescription("Revoke Discharge summary").performScrollTo().performClick()
        compose.awaitText("Revoke access?")
        api.on("$base/shares/overview","""{"items":[]}""")
        compose.runOnIdle { session.value=session.value.copy(me=session.value.me.copy(id="different-user")) }
        compose.awaitText("No active public links.")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Discharge summary").assertDoesNotExist()
        assertTrue(api.requests.none { it.startsWith("DELETE ") })
    }

    private companion object {
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
    }
}
