package com.dossiermd.ui

import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextClearance
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.dossiermd.data.InsuranceClaimOut
import com.dossiermd.data.InsurancePolicyOut
import com.dossiermd.data.MedicalExpenseCreate
import com.dossiermd.data.MedicalExpenseOut
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The Insurance page's own claim and expense edits: what the PATCH says, and when the editor opens. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class InsurancePageEditTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi().strict()
    private val base = "families/$FAMILY_ID"
    private val claim = """{"id":"c1","member_id":"mem-1","policy_id":"p1","provider":"St Mary's","status":"submitted",
        "service_date":"2026-08-01","billed_amount":120,"patient_owes":20}"""
    private val expense = """{"id":"e1","member_id":"mem-1","policy_id":"p1","claim_id":"c1","expense_date":"2026-08-02",
        "category":"copay","amount":20,"reimbursable":true,"reimbursed_amount":5,"paid_to":"Corner Pharmacy"}"""

    @After fun teardown() = api.stop()

    private fun open(policies: String = """[{"id":"p1","insurer":"Meridian Health"}]""", policiesStatus: Int = 200, tab: String) {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/insurance-policies", policies, policiesStatus)
            .on("$base/insurance-claims", "[$claim]")
            .on("$base/medical-expenses", "[$expense]")
            .onMethod("$base/insurance-claims/c1", "PATCH", claim)
            .onMethod("$base/medical-expenses/e1", "PATCH", expense)
        val repo = api.repository()
        compose.renderScreen { InsuranceScreen(repo, testSession(), onOpenDocument = {}) }
        compose.awaitText(tab)
        compose.onNodeWithText(tab, substring = true).performScrollTo().performClick()
        val edits = compose.onAllNodesWithContentDescription("Edit", substring = true)
        compose.waitUntil(10_000) { edits.fetchSemanticsNodes().isNotEmpty() }
        edits[edits.fetchSemanticsNodes().lastIndex].performScrollTo().performClick()
    }

    private fun clear(label: String) =
        compose.onNode(hasSetTextAction() and hasText(label)).performScrollTo().performTextClearance()

    private fun patch(path: String): JsonObject {
        compose.waitUntil(10_000) { api.requestBodies.any { it.first == "PATCH" && it.second == "$base/$path" } }
        return JsonParser.parseString(api.requestBodies.single { it.first == "PATCH" }.third).asJsonObject
    }

    private fun JsonObject.assertCleared(vararg keys: String) =
        keys.forEach { assertTrue("$it must be sent as null: $this", has(it) && get(it).isJsonNull) }

    @Test fun anEmptiedClaimFieldIsClearedOnTheServer() {
        open(tab = "Manage claims")
        compose.awaitText("Edit claim")
        clear("Billed (optional)")
        compose.onNodeWithText("Save changes").performClick()
        val body = patch("insurance-claims/c1")
        body.assertCleared("billed_amount")
        assertEquals("p1", body["policy_id"].asString)
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals(20.0, body["patient_owes"].asDouble, 0.0)
        api.assertNoUnmatchedRequests()
    }

    @Test fun anEmptiedExpenseFieldIsClearedOnTheServer() {
        open(tab = "Expenses & spending")
        compose.awaitText("Edit expense")
        clear("Reimbursed so far (optional)")
        compose.onNodeWithText("Save changes").performClick()
        val body = patch("medical-expenses/e1")
        body.assertCleared("reimbursed_amount")
        assertEquals("c1", body["claim_id"].asString)
        api.assertNoUnmatchedRequests()
    }

    @Test fun aLinkTheListDoesNotHoldIsLeftAloneNotCleared() {
        open(policies = """[{"id":"p9","insurer":"Other Mutual"}]""", tab = "Manage claims")
        compose.awaitText("Edit claim")
        clear("Billed (optional)")
        compose.onNodeWithText("Save changes").performClick()
        val body = patch("insurance-claims/c1")
        assertTrue(!body.has("policy_id"))
        body.assertCleared("billed_amount")
    }

    @Test fun anEditWaitsForThePolicyListAndOffersRetryWhenItFailed() {
        open(policies = "{}", policiesStatus = 500, tab = "Manage claims")
        compose.awaitText("Edit claim")
        compose.onNodeWithText("Save changes").assertDoesNotExist()
        compose.onNodeWithText("Provider (who billed)").assertDoesNotExist()
        api.on("$base/insurance-policies", """[{"id":"p1","insurer":"Meridian Health"}]""")
        val retries = compose.onAllNodes(hasText("Retry") or hasText("Try again"))
        retries[retries.fetchSemanticsNodes().lastIndex].performClick()
        compose.awaitText("Save changes")
        compose.onNodeWithText("Save changes").performClick()
        assertEquals("p1", patch("insurance-claims/c1")["policy_id"].asString)
    }

    @Test fun anUntouchedPolicyAndClaimComeBackWhenTheListsGrow() {
        var policies by mutableStateOf(listOf(InsurancePolicyOut("p1", insurer = "Meridian Health")))
        var claims by mutableStateOf(emptyList<InsuranceClaimOut>())
        var saved: MedicalExpenseCreate? = null
        compose.renderScreen {
            ExpenseDialog(
                existing = MedicalExpenseOut("e1", policy_id = "p2", claim_id = "c2", amount = 20.0, expense_date = "2026-08-02", category = "copay", reimbursable = true),
                policies = policies, claims = claims, members = emptyList(),
                onDismiss = {}, onSave = { saved = it }, onDraft = { saved = it },
            )
        }
        compose.awaitText("Edit expense")
        compose.onNodeWithText("Meridian Health").performScrollTo().performClick()
        compose.runOnIdle {
            policies = policies + InsurancePolicyOut("p2", insurer = "Late Mutual")
            claims = listOf(InsuranceClaimOut("c2", provider = "Late Clinic", status = "submitted"))
        }
        compose.awaitText("Late Mutual")
        compose.onNodeWithText("Meridian Health").assertIsSelected()
        compose.onNodeWithText("Late Clinic", substring = true).performScrollTo().assertIsSelected()
        compose.onNodeWithText("Save changes").performClick()
        assertEquals("p1", saved?.policy_id)
        assertEquals("c2", saved?.claim_id)
    }
}
