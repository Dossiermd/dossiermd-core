package com.dossiermd.ui

import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.ApiService
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubWindow
import com.dossiermd.data.RecordOut
import java.lang.reflect.Proxy
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

class HubShortcutsTest {
    private val asthma = RecordOut("a", "m1", "condition", title = "Asthma")
    private val diabetes = RecordOut("d", "m2", "condition", title = "Type 2 diabetes")

    @Test fun inherited_privacy_hides_only_launcher_publication() {
        val saved = HubSummaryOut("private", "m", title = "Private", inherited_private = true)
        assertEquals(listOf(saved), pinnedHubs(listOf("private"), listOf(saved)))
        assertTrue(launcherHubs(listOf("private"), listOf(saved), emptyList(), 4).isEmpty())
        assertEquals(listOf(saved.copy(inherited_private = false)), launcherHubs(listOf("private"), listOf(saved.copy(inherited_private = false)), emptyList(), 4))
    }

    @Test fun removingAServerHubAlsoRemovesItsLegacyAndRedirectedPins() {
        val ids = listOf("other", "record", "r:record:0", "uuid", "record")
        assertEquals(listOf("other"), toggledFavoriteHubs(ids, "uuid", aliases = listOf("record", "r:record:0")))
        assertEquals(listOf("other"), toggledFavoriteHubs(listOf("other", "record"), "uuid", aliases = listOf("record")))
        assertEquals(listOf("other", "uuid"), toggledFavoriteHubs(listOf("other"), "uuid", aliases = listOf("record")))
    }

    private fun redirectApi(requestedIds: MutableList<String>, reply: () -> HubOut = {
        HubOut("uuid", "m", record_id = "record", title = "Mine", default_window = HubWindow(preset = "90d"), inherited_private = false)
    }): ApiService = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, args ->
        assertEquals("hub", method.name)
        assertEquals("f", args!![0])
        requestedIds += args[1] as String
        reply()
    } as ApiService

    @Test fun virtualFavouriteResolvesToItsCustomisedServerId() = runBlocking {
        val current = HubSummaryOut("uuid", "m", record_id = "record", title = "Mine", inherited_private = false)
        val requests = mutableListOf<String>()
        val snapshot = resolveHubFavorites(redirectApi(requests), "f", listOf("r:record:0", "record", "uuid"), listOf(current))
        assertEquals(mapOf("r:record:0" to "uuid", "record" to "uuid", "uuid" to "uuid"), snapshot.aliases)
        assertEquals(listOf(current), pinnedHubs(listOf("r:record:0", "record", "uuid"), snapshot.hubs, snapshot.aliases))
        assertEquals(listOf("r:record:0"), requests)
        assertTrue(launcherHubs(listOf("r:record:0"), snapshot.hubs, emptyList(), 4, snapshot.aliases).isEmpty())
    }

    @Test fun revertingToAVirtualHubReplacesItsOlderFavouriteRedirect() = runBlocking {
        val virtual = HubSummaryOut("r:record:0", "m", record_id = "record", title = "Mine", inherited_private = false)
        val requests = mutableListOf<String>()
        val snapshot = resolveHubFavorites(redirectApi(requests), "f", listOf(virtual.id), listOf(virtual))
        val aliases = mapOf(virtual.id to "old-uuid") + snapshot.aliases
        assertEquals(listOf(virtual), pinnedHubs(listOf(virtual.id), listOf(virtual), aliases))
        assertTrue(requests.isEmpty())
    }

    @Test fun aConditionPinTheListLeavesOutIsAskedFor() = runBlocking {
        val record = "0a0b0101-0000-4000-8000-000000000202"
        val requests = mutableListOf<String>()
        val snapshot = resolveHubFavorites(redirectApi(requests), "f", listOf(record, "0a0b0101-0000-4000-8000-000000000303"), emptyList(), condition = record)
        assertEquals(mapOf(record to "uuid"), snapshot.aliases)
        assertEquals(listOf(record), requests)
    }

    @Test fun malformedVirtualPinsNeverBecomeHubRequests() = runBlocking {
        val requests = mutableListOf<String>()
        val snapshot = resolveHubFavorites(redirectApi(requests), "f", listOf("opaque", "r:../outside:0", "r:record:bad"), emptyList())
        assertTrue(snapshot.aliases.isEmpty())
        assertTrue(requests.isEmpty())
    }

    @Test fun cancelledRedirectReadCannotPublishAPartialSnapshot() = runBlocking {
        val requests = mutableListOf<String>()
        val failure = CancellationException("cancelled")
        try {
            resolveHubFavorites(redirectApi(requests) { throw failure }, "f", listOf("r:record:0"), emptyList())
            fail("Cancelled redirect returned a snapshot")
        } catch (caught: CancellationException) {
            assertSame(failure, caught)
        }
    }

    @Test fun aStarMayStandOnlyForAHubOfItsCondition() {
        val ids = listOf("r:record:1", "record", "r:record-2:0", "uuid")
        assertEquals(listOf("r:record:1", "record"), starsOfCondition(ids, "record"))
        assertEquals(emptyList<String>(), starsOfCondition(ids, null))
    }

    @Test fun toggleAddsAtTheEndAndDeduplicates() {
        assertEquals(listOf("d", "a"), toggledFavoriteHubs(listOf("d", "d"), "a"))
    }

    @Test fun toggleRemovesEveryCopyWithoutReorderingOtherPins() {
        assertEquals(listOf("d", "opaque"), toggledFavoriteHubs(listOf("d", "a", "a", "opaque", "d"), "a"))
    }

    @Test fun toggleCapsTheWholeReplacementAtFifty() {
        val ids = (1..50).map { "id-$it" }
        assertEquals(ids, toggledFavoriteHubs(ids, "extra"))
        assertEquals(ids, toggledFavoriteHubs(ids + "extra", "new"))
    }

    @Test fun removingFromAFullListMakesRoomForTheNextPin() {
        val ids = (1..50).map { "id-$it" }
        assertEquals(ids.drop(1) + "new", toggledFavoriteHubs(toggledFavoriteHubs(ids, "id-1"), "new"))
    }

    @Test fun resolutionDropsStaleAndUnsupportedIdsAndKeepsPinOrder() {
        val note = asthma.copy(id = "note", record_type = "note")
        val unknown = asthma.copy(id = "unknown", title = "Unmapped condition")
        assertEquals(listOf("d", "a"), pinnedHubs(listOf("gone", "d", "note", "unknown", "a", "d"),
            listOf(asthma, diabetes).map(::hubFixture)).map { it.id })
    }

    @Test fun resolutionDoesNotDropEndedOrPrivateConditionsOrOtherPeople() {
        val ended = asthma.copy(ended_on = "2026-09-01", exclude_from_processing = true)
        assertEquals(listOf(ended, diabetes).map(::hubFixture), pinnedHubs(listOf("a", "d"), listOf(ended, diabetes).map(::hubFixture)))
    }

    @Test fun launcherExcludesPrivateBeforeApplyingTheLimit() {
        val privateRecord = asthma.copy(exclude_from_processing = true)
        assertEquals(listOf(hubFixture(diabetes)), launcherHubs(listOf("a", "d"), listOf(privateRecord, diabetes).map(::hubFixture), listOf(privateRecord, diabetes), 1))
        assertEquals(listOf(privateRecord, diabetes).map(::hubFixture), pinnedHubs(listOf("a", "d"), listOf(privateRecord, diabetes).map(::hubFixture)))
    }

    @Test fun launcherKeepsOrderAndCapsAtFourOrTheActivityLimit() {
        val records = (1..6).map { asthma.copy(id = "id-$it") }
        val ids = records.reversed().map { it.id }
        assertEquals(listOf("id-6", "id-5", "id-4", "id-3"), launcherHubs(ids, records.map(::hubFixture), records, 10).map { it.id })
        assertEquals(listOf("id-6", "id-5"), launcherHubs(ids, records.map(::hubFixture), records, 2).map { it.id })
        assertTrue(launcherHubs(ids, records.map(::hubFixture), records, 0).isEmpty())
    }

    @Test fun plainHubAndExistingCheckinAreAcceptedPendingRoutes() {
        assertEquals("condition/a-123", pendingNavDestination("condition/a-123"))
        assertEquals("condition/a-123?do=checkin", pendingNavDestination("condition/a-123?do=checkin"))
    }

    @Test fun pendingRoutesStripUnknownFieldsButRejectTraversalAndExtraSegments() {
        for ((input, expected) in listOf("condition/a?do=evil" to "condition/a", "condition/a?" to "condition/a",
            "condition/a#fragment" to "condition/a", "condition/a?do=checkin&x=1" to "condition/a?do=checkin")) {
            assertEquals(expected, pendingNavDestination(input))
            assertTrue(isAllowedPendingRoute(input))
        }
        listOf("condition/../x", "condition/a/extra", "condition/", "condition/%2e%2e").forEach {
            assertNull(it, pendingNavDestination(it))
        }
    }

    @Test fun todayShortcutCardRequiresAResolvedPinEvenWhenPinned() {
        val prefs = TodayPrefs(pinned = setOf("shortcuts"))
        assertFalse(prefs.shows(TodayCard.SHORTCUTS, hasContent = false))
        assertTrue(prefs.shows(TodayCard.SHORTCUTS, hasContent = true))
        assertFalse(prefs.toggleHidden(TodayCard.SHORTCUTS).shows(TodayCard.SHORTCUTS, hasContent = true))
    }
    @Test fun serverHubIdsAndLegacyRecordPinsResolveWithoutDiagnosisMatching() {
        val custom = HubSummaryOut("my-hub", "m1", record_id = "old-record", title = "My goal", inherited_private = false)
        assertEquals(listOf(custom), pinnedHubs(listOf("old-record", "my-hub"), listOf(custom)))
        assertTrue(pinnedHubs(listOf("my-hub"), listOf(custom.copy(hidden = true))).isEmpty())
        assertTrue(launcherHubs(listOf("my-hub"), listOf(custom), emptyList(), 4).isEmpty())
        assertEquals("hubs/r%3Arec%3A0", pendingNavDestination(hubRoute("r:rec:0")))
        assertEquals("hubs/r%3Arec%3A0?do=checkin", pendingNavDestination(hubRoute("r:rec:0", true)))
        assertNull(pendingNavDestination("hubs/%2e%2e"))
    }
}
