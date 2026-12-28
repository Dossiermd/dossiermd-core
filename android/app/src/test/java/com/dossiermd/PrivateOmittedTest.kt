package com.dossiermd

import com.dossiermd.data.HubDataRequest
import com.dossiermd.data.HubWindow
import com.dossiermd.data.Network
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.PAGES_WITH_PRIVATE_ENTRIES
import com.dossiermd.ui.PRIVATE_OMITTED_HEADER
import com.dossiermd.ui.PRIVATE_OMITTED_MESSAGE
import com.dossiermd.ui.PrivateOmitted
import com.dossiermd.ui.omittedRead
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File
import javax.crypto.spec.SecretKeySpec

/** `ui/PrivateOmitted.kt` on `tests/fixtures/private_omitted_v1.json`. TWINS: web
 *  `privateOmitted.test.ts`, iOS `PrivateOmittedTests.swift`. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PrivateOmittedTest {
    private val fid = "11111111-2222-3333-4444-555555555555"
    private val family = "/families/$fid"
    private val ana = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    private val ben = "bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee"
    private val fixture = JsonParser.parseString(
        sequenceOf(
            File("../tests/fixtures/private_omitted_v1.json"),
            File("../../tests/fixtures/private_omitted_v1.json"),
        ).first { it.exists() }.readText(),
    ).asJsonObject

    @After fun reset() {
        PrivateOmitted.clear()
        OfflineState.markOnline()
    }

    @Test fun theHeaderTheCopyThePathRuleAndThePagesAreShared() {
        assertEquals(fixture["header"].asString, PRIVATE_OMITTED_HEADER)
        assertEquals(fixture["message"].asString, PRIVATE_OMITTED_MESSAGE)
        for (read in fixture["reads"].asJsonArray.map { it.asJsonObject }) {
            val got = omittedRead(read["path"].asString)!!
            assertEquals(read["resource"].asString, got.resource)
            assertEquals(read["member_id"].takeUnless { it.isJsonNull }?.asString, got.memberId)
        }
        val pages = fixture["phone_pages"].asJsonObject.entrySet().associate { (page, reads) ->
            page to (reads.asJsonObject["resources"].asJsonArray.map { it.asString } to reads.asJsonObject.has("family"))
        }
        assertEquals(pages, PAGES_WITH_PRIVATE_ENTRIES.mapValues { it.value.resources to it.value.family })
    }

    @Test fun everyPageIsOnOneOfTheTwoLists() {
        val source = File("src/main/java/com/dossiermd/ui/AppRoot.kt").readText()
        val routes = Regex("""appComposable\(\s*"([^"/?{]+)""").findAll(source).map { it.groupValues[1] } +
            Regex("""Dest\("([^"/?{]+)""").findAll(source).map { it.groupValues[1] } + listOf("more", "records", "trends")
        val known = PAGES_WITH_PRIVATE_ENTRIES.keys + fixture["phone_pages_without"].asJsonArray.map { it.asString }
        assertTrue(routes.count() > 60)
        assertEquals(emptyList<String>(), routes.filter { it !in known }.distinct().toList())
    }

    @Test fun aReadCountsForItsListAndItsPersonUntilItComesBackWhole() {
        PrivateOmitted.note("/api$family/lab-panels?member_id=$ana", omitted = true)
        assertTrue(PrivateOmitted.has(listOf("lab-panels"), ana))
        assertFalse(PrivateOmitted.has(listOf("lab-panels"), ben))
        assertFalse(PrivateOmitted.has(listOf("records"), ana))
        PrivateOmitted.note("/api$family/lab-panels?member_id=$ana", omitted = false)
        assertFalse(PrivateOmitted.has(listOf("lab-panels"), ana))
        PrivateOmitted.note("$family/members/$ana/hub-data", omitted = true, hubId = "hub-1")
        assertTrue(PrivateOmitted.has(listOf("hub-data/hub-1"), null))
        assertFalse(PrivateOmitted.has(listOf("hub-data/hub-2"), null))
        PrivateOmitted.clear()
        assertFalse(PrivateOmitted.has(listOf("hub-data/hub-1"), null))
    }

    @Test fun theNoteStaysWhenTheKeyArrivesUntilEveryOpenListIsReadAgain() {
        val recovery = OfflineState.recoveryVersion
        PrivateOmitted.keyArrived(fid)
        assertEquals("nothing was left out", recovery, OfflineState.recoveryVersion)
        val (records, events) = listOf(Any(), Any())
        PrivateOmitted.note("$family/records?member_id=$ana", omitted = true)
        PrivateOmitted.answered(records, PrivateOmitted.begin(records))
        PrivateOmitted.answered(events, PrivateOmitted.begin(events))
        PrivateOmitted.keyArrived(fid.uppercase())
        assertEquals("the open lists are read again", recovery + 1, OfflineState.recoveryVersion)
        // A read beside the page's own, such as the background copy, says nothing about its rows.
        PrivateOmitted.note("$family/records?member_id=$ana", omitted = false)
        assertTrue(PrivateOmitted.has(listOf("records"), ana))
        PrivateOmitted.answered(records, PrivateOmitted.begin(records))
        assertTrue(PrivateOmitted.has(listOf("records"), ana))
        PrivateOmitted.closed(events)
        assertFalse(PrivateOmitted.has(listOf("records"), ana))
        PrivateOmitted.closed(records)
    }

    @Test fun aReadSentBeforeTheKeyArrivedIsAskedForAgainOnce() {
        val sentAt = PrivateOmitted.arrivals
        PrivateOmitted.begin(this) // the page's first read, still on its way
        PrivateOmitted.keyArrived(fid)
        val recovery = OfflineState.recoveryVersion
        PrivateOmitted.note("$family/records?member_id=$ana", omitted = true, sentAt = sentAt)
        PrivateOmitted.note("$family/events?member_id=$ana", omitted = true, sentAt = sentAt)
        assertEquals(recovery + 1, OfflineState.recoveryVersion)
        assertTrue("paging still knows the page was short", PrivateOmitted.pageLeftOut(fid, "events", 0))
        assertTrue(PrivateOmitted.has(listOf("records"), ana))
        assertTrue(PrivateOmitted.has(listOf("events"), ana))
        PrivateOmitted.answered(this, PrivateOmitted.begin(this))
        assertFalse(PrivateOmitted.has(listOf("records", "events"), ana))
        PrivateOmitted.closed(this)
    }

    @Test fun rowsFromAnOfflineCopyKeepTheirNoteOnlineUntilTheListIsRead() {
        PrivateOmitted.show(fid, mapOf("supplements" to "supplements"))
        assertFalse(PrivateOmitted.has(listOf("supplements"), ana))
        OfflineState.markOffline(1L)
        val offline = PrivateOmitted.begin(this) // its first read, which can fail over to the copy
        OfflineState.markOnline()
        assertTrue(PrivateOmitted.has(listOf("supplements"), ana))
        // An answer asked for while offline is still the copy.
        PrivateOmitted.answered(this, offline)
        assertTrue(PrivateOmitted.has(listOf("supplements"), ana))
        PrivateOmitted.answered(this, PrivateOmitted.begin(this))
        assertFalse(PrivateOmitted.has(listOf("supplements"), ana))
        PrivateOmitted.closed(this)
    }

    @Test fun aWholeFamilysReadCountsForTheFamilyOnScreenOnly() {
        PrivateOmitted.note("$family/events", omitted = true)
        PrivateOmitted.show(fid, emptyMap())
        assertTrue(PrivateOmitted.has(listOf("events"), null))
        PrivateOmitted.show("22222222-2222-3333-4444-555555555555", emptyMap())
        assertFalse(PrivateOmitted.has(listOf("events"), null))
    }

    @Test fun aPageThatLeftEntriesOutIsKnownByItsOffset() {
        PrivateOmitted.note("$family/records?limit=500&offset=500", omitted = true)
        assertTrue(PrivateOmitted.pageLeftOut(fid, "records", 500))
        assertFalse(PrivateOmitted.pageLeftOut(fid, "records", 0))
        assertFalse(PrivateOmitted.pageLeftOut(fid, "documents", 500))
    }

    @Test fun anOfflineCopyKeepsItsNoteUntilThatCopyIsWrittenAgain() {
        val vault = OfflineVault(File(RuntimeEnvironment.getApplication().cacheDir, "omitted-vault")) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user", fid)
        VaultSync.writeCopy(vault, "user", fid, VaultDatasets.SUPPLEMENTS, "[]", omitted = true)
        VaultSync.writeCopy(vault, "user", fid, VaultDatasets.EVENTS, "[]", omitted = true)
        assertFalse(PrivateOmitted.has(listOf("supplements"), ana))
        OfflineState.markOffline(1L)
        assertTrue(PrivateOmitted.has(listOf("supplements"), ana))
        // The private key arriving doesn't change what the copy holds, and neither does a restart.
        PrivateOmitted.keyArrived(fid)
        assertTrue(PrivateOmitted.has(listOf("supplements"), ana))
        PrivateOmitted.clear()
        assertFalse(PrivateOmitted.has(listOf("supplements"), ana))
        VaultSync.showPrivateOmitted(vault, "user", fid)
        assertTrue(PrivateOmitted.has(listOf("supplements"), ana))
        VaultSync.writeCopy(vault, "user", fid, VaultDatasets.SUPPLEMENTS, "[]", omitted = false)
        assertFalse(PrivateOmitted.has(listOf("supplements"), ana))
        assertTrue(PrivateOmitted.has(listOf("events"), ana))
    }

    @Test fun theAnswerToAReadIsNoted() {
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse =
                MockResponse().setHeader("Content-Type", "application/json").setHeader(PRIVATE_OMITTED_HEADER, "1")
                    .setBody(if (request.method == "POST") "{}" else "[]")
        }
        server.start()
        try {
            val base = server.url("/api/").toString()
            val api = Network.build(TokenStore(RuntimeEnvironment.getApplication(), apiBase = { base }), base).service
            val answers = PrivateOmitted.answers("records")
            runBlocking {
                api.records(fid, ana)
                runCatching { api.hubData(fid, ana, HubDataRequest(hub_id = "hub-1", window = HubWindow(preset = "90d"))) }
            }
            assertTrue(PrivateOmitted.has(listOf("records"), ana))
            assertEquals(answers + 1, PrivateOmitted.answers("records"))
            assertTrue(PrivateOmitted.has(listOf("hub-data/hub-1"), null))
            assertNull(omittedRead(""))
            // The note stays with the rows when the key arrives, and is only that person's.
            val read = runBlocking { com.dossiermd.ui.withReadObservation("records", ana) { api.records(fid, ana) } }
            PrivateOmitted.keyArrived(fid)
            assertTrue(read.observation.privateLeftOut)
            assertFalse(runBlocking { com.dossiermd.ui.withReadObservation("supplements", ana) { api.records(fid, ana) } }.observation.privateLeftOut)
        } finally {
            server.shutdown()
        }
    }
}
