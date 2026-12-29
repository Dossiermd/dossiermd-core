package com.dossiermd.ui

import com.dossiermd.data.NotificationOut
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

// Robolectric for android.net.Uri: the bell's supply route is built by regimenSearchRoute, which
// encodes through it (a plain JVM run returns null there).
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class NotificationRoutesTest {
    @Test fun apiTokenAddedAlertOpensTheExistingApiKeysScreenFromAndroidDelivery() {
        val note = NotificationOut("n", kind = "security_api_token")
        assertEquals("api-keys", notificationDestinationFor(note))
        assertTrue(isAllowedPendingRoute("api-keys"))
    }

    @Test fun deliveredApiTokenAddedAlertNamesTheActionAndWhereToReviewIt() {
        val note = NotificationOut("n", kind = "security_api_token")
        assertEquals("API token added" to "Review your API tokens in Settings → Advanced → API keys.",
            com.dossiermd.notify.notificationDeliveryText(note))
    }

    @Test fun accountSecurityNoticesOpenSecurityWithFixedNamelessCopy() {
        // Twin of web NotificationsBell.test.tsx; copy pinned by auth_messages_v1.json.
        for ((kind, title) in listOf(
            "session_reuse" to SESSION_REUSE_TITLE,
            "twofa_enable" to TWOFA_ENABLED_TITLE,
            "twofa_disable" to TWOFA_DISABLED_TITLE,
            "twofa_reissue" to TWOFA_REISSUE_TITLE,
            "emergency_changed" to EMERGENCY_CHANGED_TITLE,
        )) {
            val note = NotificationOut("n", kind = kind, member_name = "Alex")
            assertEquals(kind, if (kind == "emergency_changed") "connections" else "security", notificationDestinationFor(note))
            val (deliveredTitle, body) = com.dossiermd.notify.notificationDeliveryText(note)
            assertEquals(kind, title, deliveredTitle)
            assertEquals(kind, securityNoticeCopy(kind)!!.second, body)
            assertFalse(kind, body.contains("Alex"))
            assertEquals(kind, title to body, com.dossiermd.notify.reminderDeliveryText(true, kind, title, body))
        }
    }

    @Test fun deliveredAssessmentCarriesPersonAndQuestionnaire() {
        val note = NotificationOut("n", member_id = "mem-2", event_type = "assessment", questionnaire_key = "phq9")
        assertEquals("assessments/mem-2?take=phq9", notificationDestinationFor(note))
        assertTrue(isAllowedPendingRoute("assessments/mem-2?take=phq9"))
        assertNull(notificationDestinationFor(note.copy(member_id = null)))
        assertNull(notificationDestinationFor(note.copy(questionnaire_key = null)))
        assertNull(notificationDestinationFor(note.copy(member_id = "../mem-2")))
        assertNull(notificationDestinationFor(note.copy(questionnaire_key = "phq9&save=true")))
    }
    // In the app the bell opens the
    // ITEM, through the route Today's "Running low" rows use, on the alert's OWN person (a caregiver
    // lands on the right one). An OS tap goes through the return-destination allowlist, unwidened:
    // "medications" only where it is admitted EXACTLY, else null. Nothing routes to "notifications"
    // — pushed from the bell, it stacked a second copy of the list.
    @Test fun aSupplyAlertInTheBellOpensItsItemOnTheAlertsOwnPerson() {
        for (kind in listOf("supply_low", "supply_out")) {
            val note = NotificationOut("n", kind = kind, member_id = "mem-2", supplement_id = "s-1", regimen_kind = "medication")
            assertEquals(kind, "medications/mem-2?item=s-1", bellDestinationFor(note))
            // No kind (an older server) is a medication, as web's `regimen_kind ?? "medication"`.
            assertEquals(kind, "medications/mem-2?item=s-1", bellDestinationFor(note.copy(regimen_kind = null)))
            assertEquals(kind, "supplements/mem-2?item=s-1", bellDestinationFor(note.copy(regimen_kind = "supplement")))
            assertEquals(kind, regimenSearchRoute("medication", "mem-2", "s-1"), supplyAlertItemRoute(note))
            // An alert naming no person or item stays on the list.
            assertNull(kind, bellDestinationFor(note.copy(member_id = null)))
            assertNull(kind, bellDestinationFor(note.copy(supplement_id = " ")))
        }
        // Every other kind still opens where an OS tap would.
        val support = NotificationOut("n", kind = "support", ticket_id = "t-1")
        assertEquals(notificationDestinationFor(support), bellDestinationFor(support))
    }

    @Test fun aSupplyAlertOsTapOpensMedicationsOnlyWhereTheAllowlistAdmitsItExactly() {
        for (kind in listOf("supply_low", "supply_out")) {
            val note = NotificationOut("n", kind = kind, member_id = "mem-2", supplement_id = "s-1", regimen_kind = "medication")
            assertEquals(kind, "medications", notificationDestinationFor(note))
            assertTrue(kind, isAllowedPendingRoute("medications"))
            assertEquals(kind, "medications", notificationDestinationFor(note.copy(regimen_kind = null)))
            val supplement = note.copy(regimen_kind = "supplement")
            val expected = if (pendingNavDestination("supplements") == "supplements") "supplements" else null
            assertEquals(kind, expected, notificationDestinationFor(supplement))
            // Today the allowlist admits no "supplements" route, so the app opens normally.
            assertFalse(isAllowedPendingRoute("supplements"))
            assertNull(kind, notificationDestinationFor(supplement))
        }
        for (regimenKind in listOf("medication", "supplement", null, "unknown-kind")) {
            assertNotEquals(regimenKind, "notifications", supplyAlertDestination(regimenKind))
        }
        assertNull(supplyAlertDestination("unknown-kind"))
    }

    /** One `security_reset_hold` row serves a password reset AND a 72-hour recovery: it is worded
     *  from `/me`'s reset_hold_kind (the Security banner's sentence). TWIN: web NotificationsBell.test.tsx. */
    @Test fun theHoldRowIsWordedForTheKindOfHoldThatIsWaiting() {
        val n = NotificationOut("n", kind = "security_reset_hold", member_name = "Alex")
        assertEquals(RESET_HOLD_TITLE, notificationTitle(n))
        assertEquals(RESET_HOLD_NOTICE, notificationSubtitle(n))

        val recovery = heldNotice(com.dossiermd.data.Me(id = "u", email = "a@example.test", display_name = "A",
            reset_hold_kind = "recovery", reset_hold_release_at = "2026-11-09T14:00:00Z", units = emptyList()))
        assertEquals("recovery", recovery.kind)
        assertEquals(RECOVERY_HOLD_TITLE, notificationTitle(n, recovery))
        assertTrue(notificationSubtitle(n, recovery).startsWith("A 72-hour account recovery was requested. On "))
        assertFalse(notificationSubtitle(n, recovery).contains("Alex"))

        val ready = heldNotice(com.dossiermd.data.Me(id = "u", email = "a@example.test", display_name = "A",
            reset_hold_kind = "recovery_ready", units = emptyList()))
        assertEquals(RECOVERY_HOLD_TITLE, notificationTitle(n, ready))
        assertEquals(RecoveryEscrowCopy.banner_recovery_ready, notificationSubtitle(n, ready))

        // An older server: a release time alone is a reset hold.
        val reset = heldNotice(com.dossiermd.data.Me(id = "u", email = "a@example.test", display_name = "A",
            reset_hold_release_at = "2026-11-09T14:00:00Z", units = emptyList()))
        assertEquals("reset", reset.kind)
        assertEquals(RESET_HOLD_TITLE, notificationTitle(n, reset))
        assertTrue(notificationSubtitle(n, reset).startsWith("A password reset is waiting. It takes effect on "))
    }

    @Test fun aSupplyAlertIsTitledByItsItemAndNeverDated() {
        val low = NotificationOut("n", kind = "supply_low", member_name = "Alex", due_on = "2026-11-09",
            scheduled_time = "08:00", title = "Metformin", supplement_id = "s-1")
        assertEquals("Metformin is running low", notificationTitle(low))
        assertEquals("Metformin has run out", notificationTitle(low.copy(kind = "supply_out")))
        // An unknown or deleted item.
        assertEquals("A medication is running low", notificationTitle(low.copy(title = null)))
        // The person only: an alert raised after 21:00 surfaces the next morning, so a date lies.
        assertEquals("Alex", notificationSubtitle(low))
        assertEquals("Supply running low" to "Open DossierMD to see it.", com.dossiermd.notify.notificationDeliveryText(low))
        assertEquals("Supply ran out" to "Open DossierMD to see it.",
            com.dossiermd.notify.notificationDeliveryText(low.copy(kind = "supply_out")))
    }

    // Both supply alerts wear the "Alert" tag, toned as web's bell tones them —
    // running low ochre, run out clay — with the words, never the colour, carrying the meaning.
    @Test fun aSupplyAlertIsTaggedAlertOchreWhenLowAndClayWhenOut() {
        assertEquals("Alert" to com.dossiermd.ui.theme.Tone.OCHRE, notificationTag("supply_low"))
        assertEquals("Alert" to com.dossiermd.ui.theme.Tone.CLAY, notificationTag("supply_out"))
        assertEquals("Alert" to com.dossiermd.ui.theme.Tone.OCHRE, notificationTag("adherence_drop"))
    }

    @Test fun exportedActivityOnlyAcceptsNarrowReadOrEditorRoutes() {
        for (route in listOf("assessments/mem-2", "assessments/mem-2?take=",
            "assessments/../mem-2?take=phq9", "assessments/mem-2?take=phq9\n", "delete/mem-2", "https://example.test")) {
            assertFalse(route, isAllowedPendingRoute(route))
        }
        assertEquals("assessments/mem-2?take=phq9", pendingNavDestination("assessments/mem-2?take=phq9&save=true"))
        assertTrue(isAllowedPendingRoute("assessments/mem-2?take=phq9&save=true"))
        assertTrue(isAllowedPendingRoute("log/event-1"))
        assertTrue(isAllowedPendingRoute("support/ticket-1"))
        assertTrue(isAllowedPendingRoute("security"))
    }
}
