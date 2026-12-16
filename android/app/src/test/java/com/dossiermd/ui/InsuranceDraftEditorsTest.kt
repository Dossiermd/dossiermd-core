package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.InsuranceClaimCreate
import com.dossiermd.data.InsuranceClaimOut
import com.dossiermd.data.InsurancePolicyOut
import com.dossiermd.data.MedicalExpenseCreate
import com.dossiermd.data.MedicalExpenseOut
import com.dossiermd.data.MemberDto
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The Insurance claim and expense editors in draft mode. The Inbox opens these
 * canonical editors to confirm a record that is saved only when the email is filed, so draft mode
 * hides the person picker (the Inbox's "File to" owns the person), keeps the editor's own
 * title, fields and confirm label, and hands the body to `onDraft` instead of `onSave`. The bodies
 * carry no `member_id`: the server stamps the filing person, and an update may not name one.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class InsuranceDraftEditorsTest {
    @get:Rule val compose = createComposeRule()

    private val members = listOf(
        MemberDto(id = "mem-1", display_name = "Robert Ellison", is_self = true),
        MemberDto(id = "mem-2", display_name = "Alex Ellison"),
    )
    private val policies = listOf(InsurancePolicyOut("p1", insurer = "Meridian Health"))

    private fun assertNoPersonPicker() {
        compose.onNodeWithText("Covers").assertDoesNotExist()
        compose.onNodeWithText("Whole family").assertDoesNotExist()
        compose.onNodeWithText("Alex Ellison").assertDoesNotExist()
    }

    @Test fun aClaimDraftHidesWhoItCoversAndHandsTheBodyBackWithoutSaving() {
        var saved: InsuranceClaimCreate? = null
        var drafted: InsuranceClaimCreate? = null
        compose.renderScreen {
            ClaimDialog(
                existing = null, policies = policies, members = members,
                onDismiss = {}, onSave = { saved = it }, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Add a claim")
        assertNoPersonPicker()
        compose.onNode(hasSetTextAction() and hasText("Provider (who billed)")).performTextInput("City Hospital")
        compose.onNode(hasSetTextAction() and hasText("Billed (optional)")).performScrollTo().performTextInput("240")
        compose.onNodeWithText("Add claim").performClick()

        assertNull(saved)
        assertEquals(
            InsuranceClaimCreate(provider = "City Hospital", status = "submitted", billed_amount = 240.0),
            drafted,
        )
    }

    @Test fun aClaimUpdateDraftOpensOnTheClaimAndNamesNoPerson() {
        var saved: InsuranceClaimCreate? = null
        var drafted: InsuranceClaimCreate? = null
        val claim = InsuranceClaimOut(
            "c1", member_id = "mem-2", policy_id = "p1", provider = "St Mary's", status = "in_review",
            billed_amount = 820.0, currency = "GBP", notes = "Old note",
        )
        compose.renderScreen {
            ClaimDialog(
                existing = claim, policies = policies, members = members,
                onDismiss = {}, onSave = { saved = it }, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit claim")
        assertNoPersonPicker()
        compose.onNode(hasSetTextAction() and hasText("Notes (optional)")).performScrollTo().performTextClearance()
        compose.onNodeWithText("Save changes").performClick()

        assertNull(saved)
        // On an edit a blank text field goes back as "" (Gson drops null), so the update clears
        // the notes; and the body names no person.
        assertEquals(
            InsuranceClaimCreate(
                policy_id = "p1", provider = "St Mary's", status = "in_review", claim_number = "",
                billed_amount = 820.0, currency = "GBP", notes = "",
            ),
            drafted,
        )
    }

    @Test fun aReopenedClaimDraftShowsWhatWasTypedAndSavesItUnchanged() {
        var drafted: InsuranceClaimCreate? = null
        val draft = InsuranceClaimCreate(
            policy_id = "p1", provider = "City Hospital", status = "denied", billed_amount = 240.5,
            claim_number = "CL-1", notes = "Appeal by May",
        )
        compose.renderScreen {
            ClaimDialog(
                existing = null, policies = policies, members = members,
                onDismiss = {}, onSave = {}, draft = draft, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Add a claim")
        compose.onNode(hasSetTextAction() and hasText("City Hospital")).assertExists()
        compose.onNode(hasSetTextAction() and hasText("240.5")).assertExists()
        compose.onNodeWithText("Denied").assertIsSelected()
        compose.onNodeWithText("Meridian Health").assertIsSelected()
        compose.onNodeWithText("Add claim").performClick()

        assertEquals(draft, drafted)
    }

    @Test fun aReopenedUpdateDraftShowsWhatWasSavedOverTheClaim() {
        var drafted: InsuranceClaimCreate? = null
        val claim = InsuranceClaimOut("c1", provider = "St Mary's", status = "in_review", notes = "Old note")
        // What the first Save of this update draft handed back: a new provider, the notes cleared.
        val saved = InsuranceClaimCreate(provider = "St Mary's Hospital", status = "paid", claim_number = "", notes = "")
        compose.renderScreen {
            ClaimDialog(
                existing = claim, policies = policies, members = members,
                onDismiss = {}, onSave = {}, draft = saved, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit claim")
        compose.onNode(hasSetTextAction() and hasText("St Mary's Hospital")).assertExists()
        compose.onNodeWithText("Old note").assertDoesNotExist()
        compose.onNodeWithText("Paid").assertIsSelected()
        compose.onNodeWithText("Save changes").performClick()

        assertEquals(saved.copy(currency = ""), drafted)
    }

    @Test fun outsideDraftModeTheClaimEditorStillAsksWhoItCovers() {
        var saved: InsuranceClaimCreate? = null
        compose.renderScreen {
            ClaimDialog(existing = null, policies = policies, members = members, onDismiss = {}, onSave = { saved = it })
        }
        compose.awaitText("Add a claim")
        compose.onNodeWithText("Covers").assertExists()
        compose.onNodeWithText("Alex Ellison").performScrollTo().performClick()
        compose.onNodeWithText("Add claim").performClick()

        assertEquals("mem-2", saved?.member_id)
    }

    @Test fun anExpenseDraftOpensOnTheGivenDateAndStillNeedsAnAmount() {
        var saved: MedicalExpenseCreate? = null
        var drafted: MedicalExpenseCreate? = null
        compose.renderScreen {
            ExpenseDialog(
                existing = null, policies = policies, claims = emptyList(), members = members,
                onDismiss = {}, onSave = { saved = it }, onDraft = { drafted = it },
                defaultDate = "2026-10-02",
            )
        }
        compose.awaitText("Add an expense")
        assertNoPersonPicker()
        compose.onNodeWithText("Add expense").assertIsNotEnabled()
        compose.onNode(hasSetTextAction() and hasText("Amount")).performTextInput("45.50")
        compose.onNodeWithText("Add expense").assertIsEnabled().performClick()

        assertNull(saved)
        assertEquals(
            MedicalExpenseCreate(expense_date = "2026-10-02", category = "copay", amount = 45.5, reimbursable = false),
            drafted,
        )
    }

    @Test fun aReopenedExpenseDraftShowsWhatWasTypedAndSavesItUnchanged() {
        var drafted: MedicalExpenseCreate? = null
        val draft = MedicalExpenseCreate(
            policy_id = "p1", expense_date = "2026-09-30", category = "prescription", amount = 12.0,
            currency = "GBP", paid_to = "High Street Pharmacy", reimbursable = true, reimbursed_amount = 4.0,
            notes = "Repeat prescription",
        )
        compose.renderScreen {
            ExpenseDialog(
                existing = null, policies = policies, claims = emptyList(), members = members,
                onDismiss = {}, onSave = {}, draft = draft, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Add an expense")
        compose.onNode(hasSetTextAction() and hasText("High Street Pharmacy")).assertExists()
        compose.onNodeWithText("Prescription").assertIsSelected()
        compose.onNodeWithText("Add expense").performClick()

        assertEquals(draft, drafted)
    }

    @Test fun anExpenseUpdateDraftOpensOnTheExpenseAndNamesNoPerson() {
        var saved: MedicalExpenseCreate? = null
        var drafted: MedicalExpenseCreate? = null
        val expense = MedicalExpenseOut(
            "e1", member_id = "mem-1", expense_date = "2026-08-01", category = "lab", amount = 35.0,
            paid_to = "Path lab", reimbursable = false,
        )
        compose.renderScreen {
            ExpenseDialog(
                existing = expense, policies = policies, claims = emptyList(), members = members,
                onDismiss = {}, onSave = { saved = it }, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit expense")
        assertNoPersonPicker()
        compose.onNode(hasSetTextAction() and hasText("Path lab")).performTextClearance()
        compose.onNodeWithText("Save changes").performClick()

        assertNull(saved)
        assertEquals(
            MedicalExpenseCreate(
                expense_date = "2026-08-01", category = "lab", amount = 35.0, paid_to = "", currency = "",
                notes = "", reimbursable = false,
            ),
            drafted,
        )
    }

    // --- Regressions -------------------------------------------------------------------------------

    /** A claim with every field the editor manages set — and the ones it doesn't (description, the
     *  person, the linked document, created_at). */
    private val fullClaim = InsuranceClaimOut(
        "c1", member_id = "mem-2", policy_id = "p1", provider = "St Mary's", status = "in_review",
        service_date = "2026-09-30", claim_number = "CLM-7", billed_amount = 820.5, allowed_amount = 700.0,
        insurer_paid = 560.25, patient_owes = 140.0, currency = "GBP", description = "Knee scan",
        notes = "Appeal by May", document_id = "doc-1", created_at = "2026-10-01T09:00:00Z",
    )

    private val fullExpense = MedicalExpenseOut(
        "e1", member_id = "mem-1", policy_id = "p1", claim_id = "c1", expense_date = "2026-08-01", category = "lab",
        amount = 35.25, currency = "GBP", paid_to = "Path lab", reimbursable = true, reimbursed_amount = 10.0,
        description = "Bloods", notes = "Fasting", document_id = "doc-2", created_at = "2026-08-02T09:00:00Z",
    )

    @Test fun anUntouchedClaimUpdateChangesNothing() {
        var drafted: InsuranceClaimCreate? = null
        compose.renderScreen {
            ClaimDialog(
                existing = fullClaim, policies = policies, members = members,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit claim")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()

        assertEquals(JsonObject(), claimChanges(fullClaim, requireNotNull(drafted)))
    }

    @Test fun anUntouchedExpenseUpdateChangesNothing() {
        var drafted: MedicalExpenseCreate? = null
        compose.renderScreen {
            ExpenseDialog(
                existing = fullExpense, policies = policies, claims = listOf(fullClaim), members = members,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit expense")
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()

        assertEquals(JsonObject(), expenseChanges(fullExpense, requireNotNull(drafted)))
    }

    @Test fun aClaimWhosePolicyIsNoLongerOfferedOpensOnNoneAndSavesNone() {
        var drafted: InsuranceClaimCreate? = null
        val stale = fullClaim.copy(policy_id = "p-deleted")
        compose.renderScreen {
            ClaimDialog(
                existing = stale, policies = policies, members = members,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit claim")
        // What the chips show is what Save sends: "—", never the deleted policy behind it.
        compose.onNodeWithText("—").performScrollTo().assertIsSelected()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()

        assertNull(requireNotNull(drafted).policy_id)
        assertEquals(JsonParser.parseString("""{"policy_id":null}""").asJsonObject, claimChanges(stale, drafted!!))
    }

    @Test fun anExpenseWhosePolicyAndClaimAreNoLongerOfferedOpensOnNone() {
        var drafted: MedicalExpenseCreate? = null
        val stale = fullExpense.copy(policy_id = "p-deleted", claim_id = "c-deleted")
        compose.renderScreen {
            ExpenseDialog(
                existing = stale, policies = policies, claims = listOf(fullClaim), members = members,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
            )
        }
        compose.awaitText("Edit expense")
        compose.onAllNodesWithText("—")[0].performScrollTo().assertIsSelected()
        compose.onAllNodesWithText("—")[1].performScrollTo().assertIsSelected()
        compose.onNodeWithText("Save changes").performClick()
        compose.waitForIdle()

        val body = requireNotNull(drafted)
        assertNull(body.policy_id)
        assertNull(body.claim_id)
    }

    @Test fun anExpenseWithNoDateCannotBeSaved() {
        var drafted: MedicalExpenseCreate? = null
        compose.renderScreen {
            ExpenseDialog(
                existing = null, policies = policies, claims = emptyList(), members = members,
                onDismiss = {}, onSave = {}, onDraft = { drafted = it },
                draft = MedicalExpenseCreate(expense_date = "", category = "copay", amount = 45.0, reimbursable = false),
            )
        }
        compose.awaitText("Add an expense")
        compose.onNode(hasSetTextAction() and hasText("45")).assertExists()
        compose.onNodeWithText("Add expense").assertIsNotEnabled()
        assertNull(drafted)
    }

}
