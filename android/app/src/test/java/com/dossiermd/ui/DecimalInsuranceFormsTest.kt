package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.JsonParser
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DecimalInsuranceFormsTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val valid = listOf("6,2" to 6.2, "6.2" to 6.2, " 6,2 " to 6.2, ",5" to 0.5, ".5" to 0.5, "6," to 6.0, "6." to 6.0, "1,234" to 1.234)
    private val invalid = listOf("1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２")
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/insurance-policies", "[]").on("$base/insurance-claims", "[]").on("$base/medical-expenses", "[]")
            .on("$base/sleep-entries", "[]").on("$base/events", "[]").on("$base/newborn-logs", "[]")
            .on("$base/episodes", "[]").on("$base/measurements", "[]")
    }
    @After fun close() { api.stop(); OfflineState.markOnline() }
    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
    private fun replace(label: String, raw: String) {
        // A dialog opened by the previous tap composes on the next frame; wait for its field.
        compose.waitUntilShowing(10_000) {
            compose.onAllNodes(hasSetTextAction() and hasText(label, substring = false)).fetchSemanticsNodes().isNotEmpty()
        }
        val node = field(label)
        if (hasAnyAncestor(hasScrollAction()).matches(node.fetchSemanticsNode())) node.performScrollTo()
        node.performTextReplacement(raw)
        node.assertTextContains(raw)
    }
    private fun tap(label: String) {
        val matcher = hasText(label, substring = false) and hasClickAction()
        // The one tapped (the last) must be enabled: an action tapped while still disabled is a silent no-op.
        compose.waitUntilShowing(10_000) {
            compose.onAllNodes(matcher).fetchSemanticsNodes().lastOrNull()?.let { isEnabled().matches(it) } == true
        }
        val node = compose.onAllNodes(matcher).onLast()
        if (hasAnyAncestor(hasScrollAction()).matches(node.fetchSemanticsNode())) node.performScrollTo()
        node.performClick()
    }
    private fun writes(path: String) = api.requestBodies.filter { it.first in listOf("POST", "PUT", "PATCH") && it.second == "$base/$path" }


    @Test fun expenseDarkLarge() {
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK, widthDp = 412, heightDp = 900, fontScale = 2f) {
            InsuranceScreen(repo, testSession(), today = { java.time.LocalDate.of(2026, 9, 7) })
        }
        compose.awaitText("▸  Expenses & spending"); tap("▸  Expenses & spending")
        tap("Add expense")
        replace("Amount", "6,2")
        val claimable = compose.onNodeWithContentDescription("Claimable back (reimbursable)")
        if (hasAnyAncestor(hasScrollAction()).matches(claimable.fetchSemanticsNode())) claimable.performScrollTo()
        claimable.performClick()
        replace("Reimbursed so far (optional)", "1e3")
        field("Reimbursed so far (optional)").assert(SemanticsMatcher.expectValue(SemanticsProperties.Error, "Enter a number."))
        field("Amount").assertTextContains("6,2")
        compose.onAllNodesWithText("Add expense").onLast().assertIsNotEnabled()
        // Policy follows the supporting error. Bring that lower edge into view too, not only the input.
        val policy = compose.onNodeWithText("Policy", substring = false)
        policy.assert(hasAnyAncestor(hasScrollAction())).performScrollTo().assertIsDisplayed()
        val reimbursed = field("Reimbursed so far (optional)").assertIsDisplayed()
        assertTrue(reimbursed.getUnclippedBoundsInRoot().bottom < policy.getUnclippedBoundsInRoot().top)
        compose.capture("decimal-insurance-expense-dark-large")
        assertTrue(writes("medical-expenses").isEmpty())
    }

    // DECIMAL_FORM_CASE D22.deductible
    // DECIMAL_FORM_CASE D22.oopMax
    // DECIMAL_FORM_CASE D22.premium
    // DECIMAL_FORM_CASE D23.billed
    // DECIMAL_FORM_CASE D23.allowed
    // DECIMAL_FORM_CASE D23.insurerPaid
    // DECIMAL_FORM_CASE D23.patientOwes
    // DECIMAL_FORM_CASE D24.amount
    // DECIMAL_FORM_CASE D24.reimbursed
    @Test fun allMoneyFieldsCreateAndEditThroughTheRealSave() {
        val scenario = mutableStateOf(0); val repo = api.repository()
        compose.renderScreen { key(scenario.value) { InsuranceScreen(repo, testSession()) } }
        val groups = listOf(
            Triple("insurance-policies", "Manage policies", listOf("Deductible (optional)" to "deductible", "Out-of-pocket max (optional)" to "out_of_pocket_max", "Premium (optional)" to "premium")),
            Triple("insurance-claims", "Manage claims", listOf("Billed (optional)" to "billed_amount", "Allowed (optional)" to "allowed_amount", "Insurer paid (optional)" to "insurer_paid", "You owe (patient responsibility)" to "patient_owes")),
            Triple("medical-expenses", "Expenses & spending", listOf("Amount" to "amount", "Reimbursed so far (optional)" to "reimbursed_amount")),
        )
        for ((path, section, fields) in groups) for ((label, jsonKey) in fields) for (edit in listOf(false, true)) {
            val singular = if (path == "insurance-policies") "policy" else if (path == "insurance-claims") "claim" else "expense"
            val fixture = """{"id":"row","insurer":"Synthetic insurer","provider":"Synthetic provider","status":"submitted","expense_date":"2026-10-01","category":"copay","amount":0.0000001,"reimbursable":true,"currency":"GBP","$jsonKey":0.0000001}"""
            val writePath = path + if (edit) "/row" else ""
            api.on("$base/$path", if (edit) "[$fixture]" else "[]").onMethod("$base/$writePath", if (edit) "PATCH" else "POST", fixture)
            compose.runOnIdle { scenario.value++ }
            for ((raw, expected) in valid + listOf("0" to 0.0)) {
                // ExpandSection includes its disclosure arrow in the actual button text.
                compose.awaitText("▸  $section"); tap("▸  $section")
                if (edit) {
                    val description = if (singular == "policy") "Edit Synthetic insurer" else "Edit $singular"
                    compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription(description).fetchSemanticsNodes().isNotEmpty() }
                    val node = compose.onNodeWithContentDescription(description)
                    if (hasAnyAncestor(hasScrollAction()).matches(node.fetchSemanticsNode())) node.performScrollTo()
                    node.performClick()
                    // An edit opens once the lists its links come from are loaded.
                    compose.waitUntilShowing(10_000) {
                        compose.onAllNodes(hasSetTextAction() and hasText(label, substring = false)).fetchSemanticsNodes().isNotEmpty()
                    }
                    field(label).assertTextContains("0.0000001")
                } else {
                    tap("Add $singular")
                    if (singular == "policy") replace("Insurer", "Synthetic insurer")
                    if (singular == "expense") {
                        replace("Amount", "1")
                        val reimbursable = compose.onNodeWithContentDescription("Claimable back (reimbursable)")
                        reimbursable.performScrollTo().assertIsOff().performClick()
                        reimbursable.assertIsOn()
                    }
                }
                val save = if (edit) "Save changes" else "Add $singular"
                val before = writes(writePath).size
                if (raw == valid.first().first) for (bad in invalid) {
                    replace(label, bad); field(label).assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Error))
                    compose.onAllNodesWithText(save).onLast().assertIsNotEnabled(); assertEquals(before, writes(writePath).size)
                }
                replace(label, raw); tap(save)
                compose.waitUntil(10_000) { writes(writePath).size == before + 1 }
                val body = JsonParser.parseString(writes(writePath).last().third).asJsonObject
                assertEquals(expected, body[jsonKey].asDouble, 0.0)
                if (edit) assertEquals("GBP", body["currency"].asString)
                compose.runOnIdle { scenario.value++ }
            }
            api.on("$base/$path", "[]")
        }
    }
}
