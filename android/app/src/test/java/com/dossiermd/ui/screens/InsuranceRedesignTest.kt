package com.dossiermd.ui.screens

import com.dossiermd.data.InsuranceClaimOut
import com.dossiermd.data.InsurancePolicyOut
import com.dossiermd.data.MedicalExpenseOut
import com.dossiermd.ui.insuranceRecordSections
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.theme.Tone
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class InsuranceRedesignTest {
    @Test fun deductibleLeadsAndUsesOnlyThePolicyExpensesForThisYear() {
        val policy = InsurancePolicyOut("policy", insurer = "Meridian", deductible = 2000.0, out_of_pocket_max = 5000.0)
        val expenses = listOf(
            MedicalExpenseOut("a", policy_id = "policy", expense_date = "2026-08-01", category = "copay", amount = 1400.0, reimbursable = false),
            MedicalExpenseOut("b", policy_id = "other", expense_date = "2026-08-01", category = "copay", amount = 900.0, reimbursable = false),
            MedicalExpenseOut("c", policy_id = "policy", expense_date = "2025-08-01", category = "copay", amount = 900.0, reimbursable = false),
        )
        val sections = insuranceRecordSections(listOf(policy), listOf(InsuranceClaimOut("claim", status = "submitted")), expenses, 2026)
        assertEquals(listOf("Deductible & out-of-pocket · 2026", "Policies", "Claims"), sections.map { it.label })
        assertEquals(RowTrail.Tag("70%", Tone.SAGE), sections.first().rows.first().trail)
        assertEquals(RowTrail.Plain("28%"), sections.first().rows.last().trail)
    }

    @Test fun claimUsesAvailableDescriptionAndDoesNotInventSubmissionOrPolicyStatus() {
        val policy = InsurancePolicyOut("p", insurer = "Meridian", renewal_date = "2027-01-01")
        val claim = InsuranceClaimOut("c", status = "denied", provider = "Clinic", description = "Physiotherapy", service_date = "2026-08-01")
        val sections = insuranceRecordSections(listOf(policy), listOf(claim), emptyList(), 2026)
        assertNull(sections.first().rows.single().trail)
        assertEquals("Physiotherapy", sections.last().rows.single().title)
        assertEquals(RowTrail.Tag("Rejected", Tone.CLAY), sections.last().rows.single().trail)
    }
}
