package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * A claim or expense with a `document_id` shows "Attached file" (accessible name "Open attached
 * file"), which opens that document through the screen's `onOpenDocument` — `AppRoot` routes it to
 * `document/{documentId}`. It is a read affordance, so a viewer gets it too, and it reads nothing.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class InsuranceAttachedFileTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi().strict()
    private val base = "families/$FAMILY_ID"

    @After fun teardown() = api.stop()

    private fun fixtures(claims: String, expenses: String) {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/insurance-policies", "[]")
            .on("$base/insurance-claims", claims)
            .on("$base/medical-expenses", expenses)
    }

    private fun links() = compose.onAllNodesWithContentDescription("Open attached file")

    @Test fun aClaimWithAFileOpensItFromTheSummaryAndFromItsRow() {
        fixtures(
            claims = """[
                {"id":"c1","provider":"St Mary's","status":"submitted","document_id":"doc-eob"},
                {"id":"c2","provider":"Clinic","status":"paid"}
            ]""",
            expenses = "[]",
        )
        val opened = mutableListOf<String>()
        val repo = api.repository()
        compose.renderScreen { InsuranceScreen(repo, testSession(role = "viewer"), onOpenDocument = { opened += it }) }
        compose.awaitText("St Mary's")

        // The summary's claim rows: only the claim with a file carries the link.
        assertEquals(1, links().fetchSemanticsNodes().size)
        assertEquals(1, compose.onAllNodesWithText("Attached file").fetchSemanticsNodes().size)
        links()[0].performScrollTo().performClick()
        assertEquals(listOf("doc-eob"), opened)

        // The claim's own row under "Manage claims" offers the same file.
        compose.onNodeWithText("Manage claims", substring = true).performScrollTo().performClick()
        compose.waitUntil(10_000) { links().fetchSemanticsNodes().size == 2 }
        links()[1].performScrollTo().performClick()
        assertEquals(listOf("doc-eob", "doc-eob"), opened)
        api.assertNoUnmatchedRequests()
    }

    @Test fun anExpenseWithAFileOpensItFromItsRow() {
        fixtures(
            claims = """[{"id":"c1","provider":"Clinic","status":"paid"}]""",
            expenses = """[
                {"id":"e1","expense_date":"2026-08-01","category":"copay","amount":20,"reimbursable":false,"document_id":"doc-receipt"},
                {"id":"e2","expense_date":"2026-08-02","category":"lab","amount":35,"reimbursable":false}
            ]""",
        )
        val opened = mutableListOf<String>()
        val repo = api.repository()
        compose.renderScreen { InsuranceScreen(repo, testSession(role = "viewer"), onOpenDocument = { opened += it }) }
        compose.awaitText("Clinic")
        assertEquals(0, links().fetchSemanticsNodes().size)

        compose.onNodeWithText("Expenses & spending", substring = true).performScrollTo().performClick()
        compose.waitUntil(10_000) { links().fetchSemanticsNodes().size == 1 }
        links()[0].performScrollTo().performClick()
        assertEquals(listOf("doc-receipt"), opened)
        api.assertNoUnmatchedRequests()
    }
}
