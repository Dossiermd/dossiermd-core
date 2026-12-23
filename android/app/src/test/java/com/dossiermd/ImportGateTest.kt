package com.dossiermd

import com.dossiermd.data.Me
import com.dossiermd.data.Session
import com.dossiermd.ui.fileImportEnabled
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * ONE predicate gates file import on Android.
 *
 * Regression: `ImportFromFileCard` had three call sites and only ONE of them
 * (`IntegrationsScreen.kt:174`) honoured `integration_file_import` — `Screens.kt:751`
 * (Vitals) and `Screens.kt:2900` (Import data) did not, so an operator disabling file import
 * left it reachable on two screens. The fix is not "add the check twice"; it is one named
 * predicate (`fileImportEnabled`), called by the one site that mounts `ImportFromFileCard`
 * (`Screens.kt:2899`) and by the Integrations cross-link that navigates to it
 * (`IntegrationsScreen.kt:169`). The card itself checks nothing, so this test pins the
 * predicate's behaviour, not that a future call site is forced to use it. A further surface
 * can still forget the check.
 */
class ImportGateTest {

    private fun sessionWith(
        role: String = "member",
        flags: Map<String, Boolean> = mapOf("integration_file_import" to true),
        hidden: List<String> = emptyList(),
    ) = Session(
        me = Me(id = "u1", email = "a@example.com", display_name = "A", hidden_features = hidden, units = emptyList()),
        activeFamilyId = "f1",
        selfMemberId = "m1",
        featureFlags = flags,
        role = role,
        flagResolution = com.dossiermd.data.FlagResolution.RESOLVED,
    )

    @Test
    fun `a member with the resolved import flag enabled may import`() {
        assertTrue(fileImportEnabled(sessionWith()))
        assertTrue(fileImportEnabled(sessionWith(flags = mapOf("integration_file_import" to true))))
    }

    @Test
    fun `a member may import only with an explicitly enabled flag`() {
        assertFalse(fileImportEnabled(sessionWith(flags = emptyMap())))
        assertTrue(fileImportEnabled(sessionWith(flags = mapOf("integration_file_import" to true))))
    }

    @Test
    fun `a missing resolved import flag denies import`() {
        assertFalse(fileImportEnabled(sessionWith(flags = emptyMap())))
        assertFalse(fileImportEnabled(sessionWith(role = "owner", flags = emptyMap())))
    }

    @Test
    fun `pending and failed availability cannot reuse an enabled import flag`() {
        val enabled = sessionWith(flags = mapOf("integration_file_import" to true))
        for (state in listOf(com.dossiermd.data.FlagResolution.PENDING, com.dossiermd.data.FlagResolution.ERROR)) {
            assertFalse(fileImportEnabled(enabled.copy(flagResolution = state)))
        }
    }

    @Test
    fun `the operator switching the integration off hides it for everyone`() {
        assertFalse(fileImportEnabled(sessionWith(flags = mapOf("integration_file_import" to false))))
        assertFalse(
            fileImportEnabled(sessionWith(role = "owner", flags = mapOf("integration_file_import" to false))),
        )
    }

    @Test
    fun `a read-only viewer never gets the import affordance`() {
        assertFalse(fileImportEnabled(sessionWith(role = "viewer")))
        assertFalse(
            fileImportEnabled(sessionWith(role = "viewer", flags = mapOf("integration_file_import" to true))),
        )
    }

    @Test
    fun `a user who hid the integration for themselves does not see it`() {
        assertFalse(fileImportEnabled(sessionWith(hidden = listOf("integration_file_import"))))
        assertFalse(fileImportEnabled(sessionWith(flags = mapOf("integration_file_import" to true), hidden = listOf("integration_file_import"))))
    }
}
