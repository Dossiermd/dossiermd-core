package com.dossiermd.ui.onboarding

import com.dossiermd.ui.RecapItem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// TWIN: web MoreDocumentsStep / EmailInStep / DeviceStep tests ↔ iOS OnboardingStepsTests.swift.
class DeviceMoreDocsEmailStepsTest {
    @Test fun documentCountLineHasRealPlurals() {
        assertEquals("1 document uploaded.", documentsUploadedLine(1))
        assertEquals("2 documents uploaded.", documentsUploadedLine(2))
    }

    @Test fun emailInIsOfferedOnlyToPeopleWhoCanEdit() {
        assertTrue(emailInAvailable(true))
        assertFalse(emailInAvailable(false))
        assertEquals("Email-in is not available on this account.", EMAIL_IN_UNAVAILABLE)
    }

    private val requested = setOf("read.steps", "read.sleep", "read.weight")

    @Test fun grantIsAllSomeOrNone() {
        assertEquals(DeviceGrant.ALL, deviceGrant(requested + "other", requested))
        assertEquals(DeviceGrant.SOME, deviceGrant(setOf("read.steps"), requested))
        assertEquals(DeviceGrant.NONE, deviceGrant(setOf("other"), requested))
        assertEquals(DeviceGrant.NONE, deviceGrant(emptySet(), requested))
        assertEquals(DeviceGrant.NONE, deviceGrant(emptySet(), emptySet()))
    }

    @Test fun aRecapItemExistsOnlyOnceSomethingIsGranted() {
        assertNull(deviceRecap(DeviceGrant.NONE))
        assertEquals(RecapItem("device", "health_connect", "Health Connect connected", "integrations"), deviceRecap(DeviceGrant.ALL))
        assertEquals("Health Connect connected (some data)", deviceRecap(DeviceGrant.SOME)!!.label)
    }

    @Test fun statusLineIsHonestAboutAvailability() {
        assertEquals(DEVICE_NOT_INSTALLED, deviceStatusLine(false, false, DeviceGrant.NONE))
        assertEquals(DEVICE_NEEDS_UPDATE, deviceStatusLine(false, true, DeviceGrant.NONE))
        assertEquals("Not connected yet.", deviceStatusLine(true, false, DeviceGrant.NONE))
        assertEquals("Connected.", deviceStatusLine(true, false, DeviceGrant.ALL))
        assertTrue(deviceStatusLine(true, false, DeviceGrant.SOME).startsWith("Connected for some data"))
    }

    @Test fun theCloudNoteSendsPeopleToIntegrations() {
        assertTrue(DEVICE_CLOUD_NOTE.contains("Integrations"))
    }
}
