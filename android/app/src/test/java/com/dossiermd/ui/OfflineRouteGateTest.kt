package com.dossiermd.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The known-offline route gate ([offlineRouteAvailable]) as a pure table.
 *
 * Fresh routes need vault-backed reads or local navigation (Search). Retention of a mounted
 * online route is a separate capability; network-only writes remain separately gated.
 */
class OfflineRouteGateTest {

    @Test fun vaultBackedDomainRoutesPassTheGate() {
        val routes = listOf(
            // People detail: member + records + measurements + regimen + doses + events + sleep are vaulted.
            "person/{memberId}",
            // Condition hub: the record (vault copy), pinned metrics, medications, episodes, events.
            "condition/{recordId}?do={do}",
            // DIY hubs have saved per-person lists, layouts and last resolved data; writes stay gated.
            Dest.Hubs.route, Dest.Hub.route + "?do={do}",
            // Daily trackers whose lists now ride the vault.
            Dest.Journal.route, "journal/{memberId}",
            Dest.Cycle.route, "cycle/{memberId}",
            "newborn",
            Dest.Episodes.route, "episodes/{memberId}",
            Dest.Pregnancy.route, "pregnancy/{memberId}",
            // Growth charts read members + measurements only.
            Dest.Growth.route, "growth/{memberId}",
        )
        for (route in routes) assertTrue("$route must open offline", offlineRouteAvailable(route))
    }

    @Test fun serverOnlyRoutesStayWalled() {
        val routes = listOf(
            Dest.Assistant.route, Dest.Reports.route, Dest.DataExport.route,
            Dest.Sharing.route, Dest.Connections.route, Dest.Users.route, Dest.ApiKeys.route,
            Dest.Devices.route, Dest.Support.route, Dest.Integrations.route, Dest.ImportData.route,
            "extract", "extract/{documentId}", "document-share/{documentId}",
            // Complete-set readers (paged raw reads): the tree and family history.
            "family-tree", Dest.MedicalHistory.route, "history",
            // Not yet vaulted.
            Dest.Labs.route, Dest.Immunizations.route, Dest.Allergies.route, Dest.Travel.route,
            Dest.Screening.route, "nutrition/trends",
        )
        for (route in routes) assertFalse("$route needs the server", offlineRouteAvailable(route))
    }

    /** Security's app-lock cards (block screenshots, biometric/PIN/duress, auto-lock) read
     *  and write only on-device TokenStore/Keystore state, no network — the route must not be
     *  walled just because its Password/2FA/Devices/key-check cards need the server (they show
     *  their own per-card offline notice instead). */
    @Test fun securityPassesTheGateSoAppLockStaysReachableOffline() {
        assertTrue(offlineRouteAvailable(Dest.Security.route))
    }

    @Test fun localSearchNavigationPassesTheGate() {
        assertTrue(offlineRouteAvailable(Dest.Search.route))
    }

    @Test fun mountedReadsAndFreshUncachedReadsHaveDifferentCapabilities() {
        assertTrue(offlineRouteCanRender(Dest.Labs.route, offline = true, openedOnline = true))
        assertFalse(offlineRouteCanRender(Dest.Labs.route, offline = true, openedOnline = false))
        assertTrue(offlineRouteCanRender(Dest.Labs.route, offline = false, openedOnline = false))
    }
}
