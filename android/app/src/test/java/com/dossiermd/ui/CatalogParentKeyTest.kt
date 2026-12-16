package com.dossiermd.ui

import com.dossiermd.data.SupplementCatalogCreate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

/**
 * A catalogue parent's key is reused only for an
 * identical, unrefused body; an edited body (after a correction or a Park → Start new) mints a new
 * key, so the server never replays the old item over the user's edit.
 * TWIN: web lib/catalogParent.test.ts / iOS CreateSubmitStoreTests
 * testCatalogParentKeyIsReusedOnlyForAnIdenticalBody — same vectors.
 */
class CatalogParentKeyTest {
    private val body = SupplementCatalogCreate(kind = "medication", name = "Fictional medicine", default_dose = 10.0, default_unit = "mg")
    private var n = 0
    private val mint = { "minted-${++n}" }

    @Test fun mintsAKeyForTheFirstSave() {
        assertEquals("minted-1", nextCatalogParentKey(null, null, false, false, null, body, null, mint))
    }

    @Test fun reusesTheParkedKeyForAnIdenticalBody() {
        assertEquals("parent-1", nextCatalogParentKey("parent-1", body.copy(), false, false, null, body, null, mint))
    }

    @Test fun mintsANewKeyForAnEditedBody() {
        assertNotEquals("parent-1", nextCatalogParentKey("parent-1", body, false, false, null, body.copy(name = "Edited medicine"), null, mint))
        assertNotEquals("parent-1", nextCatalogParentKey("parent-1", body, false, false, null, body.copy(default_dose = 8.0), null, mint))
    }

    @Test fun keepsAConfirmedParentForTheSameEntryAttemptEvenForAnEditedBody() {
        assertEquals("parent-1", nextCatalogParentKey("parent-1", body, false, true, "entry-1", body.copy(name = "Edited medicine"), "entry-1", mint))
    }

    @Test fun givesAConfirmedParentANewKeyForANewEntry() {
        assertNotEquals("parent-1", nextCatalogParentKey("parent-1", body, false, true, "entry-1", body, "entry-2", mint))
        assertNotEquals("parent-1", nextCatalogParentKey("parent-1", body, false, true, "entry-1", body, null, mint))
    }

    @Test fun aRefusalWinsOverAConfirmation() {
        assertNotEquals("parent-1", nextCatalogParentKey("parent-1", body, true, true, "entry-1", body, "entry-1", mint))
    }

    @Test fun mintsANewKeyAfterADefinitiveRefusalEvenForTheSameBody() {
        assertNotEquals("parent-1", nextCatalogParentKey("parent-1", body, true, false, null, body, null, mint))
    }
}
