package com.dossiermd

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.EmergencyReleaseOut
import com.dossiermd.data.OutwardShares
import com.dossiermd.data.ReportLinkPrepare
import com.dossiermd.security.OutwardSeal
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.mintOutcomeUnconfirmed
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.net.URLDecoder
import java.nio.ByteBuffer
import java.util.concurrent.TimeUnit

/**
 * The device-sealed outward flows (ADR-0061) over a wire-level fake server: prepare → seal →
 * upload → activate, the reservation checks (the server never chooses what is shared), the
 * link key only in the URL fragment, and which failures may have left a live link.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class OutwardSharesTest {
    private val app = RuntimeEnvironment.getApplication()
    private lateinit var server: MockWebServer
    private lateinit var api: ApiService

    private val fid = "11111111-2222-4333-8444-555555555555"
    private val mid = "22222222-2222-4333-8444-555555555555"
    private val link = "33333333-2222-4333-8444-555555555555"
    private val blobA = "44444444-2222-4333-8444-555555555555"
    private val blobB = "55555555-2222-4333-8444-555555555555"
    private val docA = "66666666-2222-4333-8444-555555555555"
    private val docB = "77777777-2222-4333-8444-555555555555"
    private val docC = "88888888-2222-4333-8444-555555555555"
    private val sid = "99999999-2222-4333-8444-555555555555"
    private val run = "aaaaaaaa-2222-4333-8444-555555555555"
    private val grant = "bbbbbbbb-2222-4333-8444-555555555555"
    private val asOf = "2026-12-05T10:00:00Z"
    private val origin = "https://app.example"

    @Before
    fun setUp() {
        server = MockWebServer().also { it.start() }
        api = Retrofit.Builder().baseUrl(server.url("/"))
            .client(OkHttpClient.Builder().retryOnConnectionFailure(false).callTimeout(5, TimeUnit.SECONDS).build())
            .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
    }

    @After
    fun tearDown() {
        server.shutdown()
        VaultCustody.clearAll(app)
        VaultCustody.resetPinsForTest(app)
        com.dossiermd.data.EmergencyApprovalSeqs.clear(app)
    }

    private fun json(body: String) = MockResponse().setBody(body).addHeader("Content-Type", "application/json")
    private fun ok204() = MockResponse().setResponseCode(204)
    /** Every request recorded since the last call. */
    private fun requests(): List<RecordedRequest> =
        generateSequence { server.takeRequest(200, TimeUnit.MILLISECONDS) }.toList()

    private fun reportPrepared(
        sections: String = "[\"profile\"]",
        documentIds: String = "[]",
        blobIds: String = "[\"$blobA\"]",
        linkId: String? = link,
        purpose: String = "report",
        memberId: String = mid,
    ) = """{"purpose":"$purpose","member_id":"$memberId","link_id":${linkId?.let { "\"$it\"" } ?: "null"},"blob_id":"$blobA","blob_ids":$blobIds,
        "document_ids":$documentIds,"as_of":"$asOf","expires_at":"2026-12-19T10:00:00Z",
        "report":{"member_name":"Alex","sections":$sections,"generated_at":"$asOf"}}"""

    private fun created() = """{"link_id":"$link","token":"tok_1","expires_at":"2026-12-19T10:00:00Z","as_of":"$asOf"}"""

    private fun fragment(url: String): Map<String, String> =
        url.substringAfter('#').split('&').associate { it.substringBefore('=') to URLDecoder.decode(it.substringAfter('='), "UTF-8") }

    /** No request carries the link key, the password or anything derived from it but the verifier. */
    private fun assertNoSecretOnWire(reqs: List<RecordedRequest>, secrets: List<String>) {
        for (r in reqs) {
            val text = r.body.clone().readByteArray().toString(Charsets.ISO_8859_1) + r.path + r.headers.toString()
            for (s in secrets) assertFalse("secret leaked in ${r.method} ${r.path}", text.contains(s))
        }
    }

    @Test
    fun a_report_link_is_sealed_on_the_device_and_its_key_is_only_in_the_fragment() = runBlocking {
        server.enqueue(json(reportPrepared()))
        server.enqueue(ok204())
        server.enqueue(json(created()))
        var activating = false
        val out = OutwardShares.shareReport(
            api, fid, mid, ReportLinkPrepare(sections = listOf("profile"), password = true, review_token = "r"),
            subjectLabel = null, stepUp = "su", origin = origin, onActivating = { activating = true },
        )
        assertTrue(activating)
        assertTrue(out.url.startsWith("$origin/report#token=tok_1&k="))
        val k = TnoCrypto.b64uDecode(fragment(out.url).getValue("k"))
        val password = requireNotNull(out.password)
        assertEquals(14, password.length)
        val reqs = requests()
        assertEquals(listOf("POST", "PUT", "POST"), reqs.map { it.method })
        assertEquals("/families/$fid/members/$mid/report-links/prepare", reqs[0].path)
        assertEquals("/families/$fid/outward-blobs/$blobA", reqs[1].path)
        assertEquals("/families/$fid/report-links/$link/activate", reqs[2].path)
        val envelope = reqs[1].body.readByteArray()
        val head = OutwardSeal.parseHeader(envelope)
        assertEquals("report", head.purpose)
        assertEquals(OutwardSeal.FLAG_LINK_KEY or OutwardSeal.FLAG_PASSWORD, head.flags)
        val act = JsonParser.parseString(reqs[2].body.readUtf8()).asJsonObject
        val keys = OutwardSeal.passwordKeys(password, TnoCrypto.b64uDecode(act.get("auth_salt").asString))
        assertEquals(TnoCrypto.b64uEncode(keys.verifier), act.get("auth_verifier").asString)
        val opened = OutwardSeal.unframe(OutwardSeal.open(envelope, k, keys.pwRoot))
        assertEquals("application/json", opened.meta.get("content_type").asString)
        assertEquals("Alex", JsonParser.parseString(opened.body.toString(Charsets.UTF_8)).asJsonObject.get("member_name").asString)
        assertNoSecretOnWire(reqs, listOf(fragment(out.url).getValue("k"), password, password.replace("-", "")))
    }

    @Test
    fun a_report_reservation_that_is_not_what_was_asked_is_refused_before_anything_is_sealed() = runBlocking {
        for (bad in listOf(
            reportPrepared(sections = "[\"profile\",\"labs\"]"),
            reportPrepared(documentIds = "[\"$docA\"]"),
            reportPrepared(blobIds = "[\"$blobA\",\"$blobB\"]"),
            reportPrepared(linkId = null),
            // another person's report, or a copy of another kind
            reportPrepared(memberId = "eeeeeeee-2222-4333-8444-555555555555"),
            reportPrepared(purpose = "document"),
            reportPrepared().replace("\"purpose\":\"report\",", ""),
        )) {
            server.enqueue(json(bad))
            val before = server.requestCount
            try {
                OutwardShares.shareReport(api, fid, mid, ReportLinkPrepare(sections = listOf("profile")), null, null, origin)
                fail("accepted a mismatched reservation")
            } catch (e: OutwardShares.NotActivatedException) {
                assertTrue(e.cause is OutwardShares.PreparedMismatchException)
                assertFalse(mintOutcomeUnconfirmed(e))
            }
            assertEquals(before + 1, server.requestCount)
        }
        assertTrue(requests().all { it.method == "POST" && it.path!!.endsWith("/prepare") })
    }

    private fun docPrepared(ids: List<String>, blobs: List<String>) =
        """{"purpose":"document","member_id":"$mid","link_id":"$link","blob_id":"${blobs.firstOrNull() ?: blobA}","blob_ids":${blobs.joinToString(",", "[", "]") { "\"$it\"" }},
        "document_ids":${ids.joinToString(",", "[", "]") { "\"$it\"" }},"as_of":"$asOf","expires_at":"2026-12-19T10:00:00Z"}"""

    @Test
    fun a_file_is_read_with_its_location_removed_before_it_is_sealed() = runBlocking {
        server.enqueue(json("""{"id":"$docA","member_id":"$mid","filename":"photo.jpg","content_type":"image/jpeg","document_type":"other","scan_status":"clean"}"""))
        server.enqueue(MockResponse().setBody("cleaned").addHeader("Content-Type", "image/jpeg"))
        val file = OutwardShares.readDocument(api, fid, docA)
        assertEquals("cleaned", String(file.bytes))
        assertEquals(
            listOf("/families/$fid/documents/$docA", "/families/$fid/documents/$docA/content?for_sharing=true"),
            requests().map { it.path },
        )
    }

    @Test
    fun a_busy_photo_cleaner_says_when_to_retry() = runBlocking {
        server.enqueue(json(docPrepared(listOf(docA), listOf(blobA))))
        server.enqueue(json("""{"id":"$docA","member_id":"$mid","filename":"photo.jpg","content_type":"image/jpeg","document_type":"other","scan_status":"clean"}"""))
        server.enqueue(json("""{"detail":{"code":"parser_busy","message":"Busy."}}""").setResponseCode(503).addHeader("Retry-After", "5"))
        val failure = runCatching {
            OutwardShares.shareDocuments(
                api, fid, OutwardShares.PreparedExpectation.Document(docA),
                { api.prepareCollectionLink(fid, coll, com.dossiermd.data.SealedDocumentLinkPrepare(7, false)) },
                password = false, readFile = { OutwardShares.readDocument(api, fid, it) }, origin = origin,
            )
        }.exceptionOrNull()!!
        assertTrue(failure is OutwardShares.NotActivatedException)
        assertTrue(com.dossiermd.ui.AuthRetryState().record("share", OutwardShares.userFacing(failure)))
        assertEquals(3, requests().size)
    }

    private val coll = "cccccccc-2222-4333-8444-555555555555"

    /** One expected id is a single-document link; more is a collection the dialog showed. */
    private suspend fun shareDocs(expected: List<String>, read: MutableList<String>) = OutwardShares.shareDocuments(
        api, fid,
        expect = if (expected.size == 1) OutwardShares.PreparedExpectation.Document(expected[0])
        else OutwardShares.PreparedExpectation.Collection(expected),
        prepare = { api.prepareCollectionLink(fid, coll, com.dossiermd.data.SealedDocumentLinkPrepare(7, false)) },
        password = false,
        readFile = { id -> read += id; OutwardShares.SealedFile("bytes-$id".toByteArray(), "$id.pdf", "application/pdf") },
        origin = origin,
    )

    private fun collectionBody(ids: List<String>) = """{"id":"$coll","member_id":"$mid","name":"Scan","document_type":"imaging",
        "documents":${ids.joinToString(",", "[", "]") { """{"id":"$it","member_id":"$mid","filename":"$it.dcm","content_type":"application/dicom","document_type":"imaging","scan_status":"clean"}""" }}}"""

    @Test
    fun a_collection_that_changed_since_it_was_shown_prepares_nothing_until_reconfirmed() = runBlocking {
        // Shown: A and B. Now the scan holds A, B and C.
        server.enqueue(json(collectionBody(listOf(docA, docB, docC))))
        val read = mutableListOf<String>()
        try {
            OutwardShares.shareCollection(
                api, fid, coll, listOf(docA, docB),
                prepare = { api.prepareCollectionLink(fid, coll, com.dossiermd.data.SealedDocumentLinkPrepare(7, false)) },
                password = false,
                readFile = { id -> read += id; OutwardShares.SealedFile(ByteArray(1), "$id.pdf", "application/pdf") },
                origin = origin,
            )
            fail("shared a list that was not shown")
        } catch (e: OutwardShares.CollectionChangedException) {
            assertEquals(listOf(docA, docB, docC), e.current.map { it.id })
            assertFalse(mintOutcomeUnconfirmed(e))
        }
        assertTrue(read.isEmpty())
        assertEquals(listOf("GET"), requests().map { it.method })

        // Reconfirmed with the new list: now it prepares, seals all three and activates.
        server.enqueue(json(collectionBody(listOf(docA, docB, docC))))
        server.enqueue(json(docPrepared(listOf(docA, docB, docC), listOf(blobA, blobB, "dddddddd-2222-4333-8444-555555555555"))))
        repeat(3) { server.enqueue(ok204()) }
        server.enqueue(json(created()))
        OutwardShares.shareCollection(
            api, fid, coll, listOf(docA, docB, docC),
            prepare = { api.prepareCollectionLink(fid, coll, com.dossiermd.data.SealedDocumentLinkPrepare(7, false)) },
            password = false,
            readFile = { id -> read += id; OutwardShares.SealedFile(ByteArray(1), "$id.pdf", "application/pdf") },
            origin = origin,
        )
        assertEquals(listOf(docA, docB, docC), read)
        assertEquals(listOf("GET", "POST", "PUT", "PUT", "PUT", "POST"), requests().map { it.method })
    }

    @Test
    fun check_prepared_targets_pairs_each_reserved_file_with_its_blob() {
        val p = com.google.gson.Gson().fromJson(docPrepared(listOf(docA, docB), listOf(blobA, blobB)), com.dossiermd.data.OutwardPrepared::class.java)
        assertEquals(
            listOf(blobA to docA, blobB to docB),
            OutwardShares.checkPreparedTargets(p, OutwardShares.PreparedExpectation.Collection(listOf(docB, docA))),
        )
        for (bad in listOf<OutwardShares.PreparedExpectation>(
            OutwardShares.PreparedExpectation.Document(docA),
            OutwardShares.PreparedExpectation.Collection(listOf(docA)),
            OutwardShares.PreparedExpectation.Collection(listOf(docA, docC)),
            OutwardShares.PreparedExpectation.Collection(listOf(docA, docB), memberId = "eeeeeeee-2222-4333-8444-555555555555"),
            OutwardShares.PreparedExpectation.Schedule(sid),
            OutwardShares.PreparedExpectation.Emergency(grant),
            OutwardShares.PreparedExpectation.Report(mid, listOf("profile")),
        )) {
            try { OutwardShares.checkPreparedTargets(p, bad); fail("accepted $bad") } catch (_: OutwardShares.PreparedMismatchException) {}
        }
    }

    @Test
    fun a_collection_link_seals_exactly_the_files_this_device_expects() = runBlocking {
        server.enqueue(json(docPrepared(listOf(docA, docB), listOf(blobA, blobB))))
        server.enqueue(ok204()); server.enqueue(ok204())
        server.enqueue(json(created()))
        val read = mutableListOf<String>()
        val out = shareDocs(listOf(docB, docA), read)
        assertEquals(listOf(docA, docB), read)
        assertNull(out.password)
        assertTrue(out.url.startsWith("$origin/share#token=tok_1&k="))
        val k = TnoCrypto.b64uDecode(fragment(out.url).getValue("k"))
        val reqs = requests()
        assertEquals(listOf("POST", "PUT", "PUT", "POST"), reqs.map { it.method })
        val opened = OutwardSeal.unframe(OutwardSeal.open(reqs[2].body.readByteArray(), k, null))
        assertEquals("$docB.pdf", opened.meta.get("filename").asString)
        assertEquals("bytes-$docB", opened.body.toString(Charsets.UTF_8))
        assertEquals("{}", reqs[3].body.readUtf8())
        assertNoSecretOnWire(reqs, listOf(fragment(out.url).getValue("k")))
    }

    @Test
    fun a_document_reservation_with_a_wrong_extra_missing_or_repeated_file_reads_and_sends_nothing() = runBlocking {
        val cases = listOf(
            // mismatched id: the single document asked for is not the one reserved
            listOf(docA) to (listOf(docC) to listOf(blobA)),
            // extra id
            listOf(docA, docB) to (listOf(docA, docB, docC) to listOf(blobA, blobB, "dddddddd-2222-4333-8444-555555555555")),
            // missing id
            listOf(docA, docB) to (listOf(docA) to listOf(blobA)),
            // duplicate id
            listOf(docA, docB) to (listOf(docA, docA) to listOf(blobA, blobB)),
            // one file, two copies
            listOf(docA) to (listOf(docA) to listOf(blobA, blobB)),
        )
        for ((expected, reserved) in cases) {
            server.enqueue(json(docPrepared(reserved.first, reserved.second)))
            val read = mutableListOf<String>()
            val before = server.requestCount
            try {
                shareDocs(expected, read)
                fail("accepted $reserved for $expected")
            } catch (e: OutwardShares.NotActivatedException) {
                assertTrue(e.cause is OutwardShares.PreparedMismatchException)
                assertFalse(mintOutcomeUnconfirmed(e))
            }
            assertTrue("read a file for $reserved", read.isEmpty())
            assertEquals(before + 1, server.requestCount)
        }
        assertTrue(requests().none { it.method == "PUT" || it.path!!.endsWith("/activate") })
    }

    @Test
    fun only_a_failure_from_the_activate_on_may_have_left_a_live_link() = runBlocking {
        // Upload fails: nothing activated, a plain retry is safe.
        server.enqueue(json(reportPrepared()))
        server.enqueue(MockResponse().setResponseCode(500))
        var activating = false
        try {
            OutwardShares.shareReport(api, fid, mid, ReportLinkPrepare(sections = listOf("profile"), password = false),
                null, null, origin, onActivating = { activating = true })
            fail()
        } catch (e: Exception) {
            assertTrue(e is OutwardShares.NotActivatedException)
            assertFalse(activating)
            assertFalse(mintOutcomeUnconfirmed(e))
        }
        // Activate fails with a 5xx: it may have been applied — the latch engages.
        server.enqueue(json(reportPrepared()))
        server.enqueue(ok204())
        server.enqueue(MockResponse().setResponseCode(502))
        try {
            OutwardShares.shareReport(api, fid, mid, ReportLinkPrepare(sections = listOf("profile"), password = false),
                null, null, origin, onActivating = { activating = true })
            fail()
        } catch (e: Exception) {
            assertTrue(activating)
            assertFalse(e is OutwardShares.NotActivatedException)
            assertTrue(mintOutcomeUnconfirmed(e))
        }
        // DossierMD's own refusal of the prepare stays the server's answer (mapped by the flow).
        server.enqueue(MockResponse().setResponseCode(409)
            .setBody("""{"detail":{"code":"sealing_not_available","message":"m"}}"""))
        try {
            OutwardShares.shareReport(api, fid, mid, ReportLinkPrepare(), null, null, origin)
            fail()
        } catch (e: retrofit2.HttpException) {
            assertEquals(409, e.code())
            assertFalse(mintOutcomeUnconfirmed(e))
        }
    }

    // --- keys held on this device ---------------------------------------------------------------

    private val dkStd = ByteArray(32) { 0x11 }
    private val vaultSeed = ByteArray(32) { 0x33 }
    private val recoveryKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x44 })
    private val pinOrigin = "https://outward.example.test"

    private fun holdFamilyKeys(dkPrivate: ByteArray? = null) {
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { (it + 11).toByte() }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 22).toByte() }).publicKey
        val kid = "epout00000000001"
        val msg = TnoCrypto.concat(
            "dm-grant-epoch-v1|".toByteArray(Charsets.US_ASCII), kid.toByteArray(Charsets.US_ASCII),
            ByteBuffer.allocate(8).putLong(nowSec - 60).array(), ByteBuffer.allocate(8).putLong(nowSec + 3600).array(), epochPk,
        )
        val ep = TnoCrypto.SignedGrantEpochWire(kid, nowSec - 60, nowSec + 3600, TnoCrypto.b64uEncode(epochPk),
            TnoCrypto.b64uEncode(issuerPub), TnoCrypto.b64uEncode(TnoCrypto.ed25519Sign(issuerSeed, msg)))
        VaultCustody.confirmServerKeyPin("https://outward.example.test", TnoCrypto.b64uEncode(issuerPub),
            TnoCrypto.b64uEncode(recoveryKp.publicKey), app)
        VaultCustody.storeBundles(listOf(TnoCrypto.VaultKeyBundle(fid, 1, dkStd.copyOf(), dkPrivate?.copyOf(), vaultSeed.copyOf(), null)), ep, app)
        assertTrue(OutwardShares.sealsOnDevice(fid))
    }

    @Test
    fun a_schedule_run_is_sealed_under_the_device_made_password_alone() = runBlocking {
        holdFamilyKeys()
        val secret = OutwardShares.newScheduleSecret()
        assertEquals(14, secret.password.length)
        // The password is set on the existing schedule: keys wrapped for its real id, no password.
        server.enqueue(json("""{"id":"$sid","member_id":"$mid","template_id":"template-1","template_name":"Monthly","recipient_email":"reader@example.test",
            "cadence":"monthly","next_run_at":"2026-12-06","created_at":"2026-11-06"}"""))
        OutwardShares.bindScheduleKeys(api, fid, sid, secret)
        val patch = requests().single()
        assertEquals("PATCH", patch.method)
        assertEquals("/families/$fid/report-schedules/$sid", patch.path)
        val keys = com.google.gson.Gson().fromJson(
            JsonParser.parseString(patch.body.readUtf8()).asJsonObject.get("sealed_keys"), com.dossiermd.data.SealedScheduleKeys::class.java)
        server.enqueue(json("""{"purpose":"schedule","schedule_id":"$sid","run_id":"$run","blob_id":"$blobA","blob_ids":["$blobA"],"as_of":"$asOf",
            "expires_at":"2026-12-06T10:00:00Z","report":{"member_name":"Alex","sections":["profile"]},
            "wrapped_key":"${keys.wrapped_schedule_key}"}"""))
        server.enqueue(ok204()); server.enqueue(ok204())
        OutwardShares.prepareScheduleRun(api, fid, sid)
        val reqs = requests()
        assertEquals("/families/$fid/report-schedules/$sid/runs/$run/activate", reqs[2].path)
        val envelope = reqs[1].body.readByteArray()
        assertEquals(OutwardSeal.FLAG_PASSWORD, OutwardSeal.parseHeader(envelope).flags)
        val pw = OutwardSeal.passwordKeys(secret.password, TnoCrypto.b64uDecode(keys.kdf_salt))
        assertEquals(keys.auth_verifier, TnoCrypto.b64uEncode(pw.verifier))
        assertEquals("schedule", OutwardSeal.parseHeader(envelope).purpose)
        assertNotNull(OutwardSeal.open(envelope, null, pw.pwRoot))
        assertNoSecretOnWire(reqs, listOf(secret.password, secret.password.replace("-", "")))
    }

    @Test
    fun a_schedule_key_wrapped_for_another_schedule_or_a_link_shaped_run_is_refused() = runBlocking {
        holdFamilyKeys()
        val secret = OutwardShares.newScheduleSecret()
        val other = OutwardShares.scheduleKeys(fid, "eeeeeeee-2222-4333-8444-555555555555", secret)
        val bound = OutwardShares.scheduleKeys(fid, sid, secret)
        assertEquals(other.kdf_salt, bound.kdf_salt)
        assertEquals(other.auth_verifier, bound.auth_verifier)
        // Another schedule's wrap does not open as this schedule's key: nothing is sealed or sent.
        server.enqueue(json("""{"purpose":"schedule","schedule_id":"$sid","run_id":"$run","blob_id":"$blobA","as_of":"$asOf","expires_at":"2026-12-06T10:00:00Z",
            "report":{"member_name":"Alex","sections":[]},"wrapped_key":"${other.wrapped_schedule_key}"}"""))
        runCatching { OutwardShares.prepareScheduleRun(api, fid, sid) }.onSuccess { fail("sealed under a foreign key") }
        // A run reservation shaped as a link is refused before the key is touched.
        server.enqueue(json("""{"purpose":"schedule","schedule_id":"$sid","run_id":"$run","link_id":"$link","blob_id":"$blobA","as_of":"$asOf","expires_at":"2026-12-06T10:00:00Z",
            "report":{"member_name":"Alex","sections":[]},"wrapped_key":"${bound.wrapped_schedule_key}"}"""))
        try { OutwardShares.prepareScheduleRun(api, fid, sid); fail() } catch (_: OutwardShares.PreparedMismatchException) {}
        assertEquals(2, server.requestCount)
        assertTrue(requests().none { it.method == "PUT" })
    }

    @Test
    fun an_emergency_copy_is_sealed_under_the_epoch_key_and_activated_for_that_epoch() = runBlocking {
        holdFamilyKeys()
        val k = ByteArray(32) { (it * 3).toByte() }
        val wrapped = OutwardSeal.wrapUnderFamilyKey(dkStd, OutwardSeal.SLOT_STANDARD, k, OutwardSeal.emergencyKeyAad(grant, 4))
        server.enqueue(json("""{"blob_id":"$blobA","blob_ids":["$blobA"],"as_of":"$asOf","expires_at":"2027-01-01T00:00:00Z",
            "purpose":"emergency","grant_id":"$grant","epoch":4,"wrapped_key":"${TnoCrypto.b64uEncode(wrapped)}","report":{"member_name":"Alex","sections":["profile"]}}"""))
        server.enqueue(ok204()); server.enqueue(ok204())
        OutwardShares.refreshEmergencySnapshot(api, fid, grant)
        val reqs = requests()
        val envelope = reqs[1].body.readByteArray()
        assertEquals("emergency", OutwardSeal.parseHeader(envelope).purpose)
        assertNotNull(OutwardSeal.open(envelope, k, null))
        val act = JsonParser.parseString(reqs[2].body.readUtf8()).asJsonObject
        assertEquals(blobA, act.get("blob_id").asString)
        assertEquals(4, act.get("epoch").asInt)
        // A key wrapped for another epoch is refused: nothing more is uploaded.
        server.enqueue(json("""{"blob_id":"$blobB","as_of":"$asOf","expires_at":"2027-01-01T00:00:00Z",
            "purpose":"emergency","grant_id":"$grant","epoch":5,"wrapped_key":"${TnoCrypto.b64uEncode(wrapped)}","report":{"member_name":"Alex","sections":[]}}"""))
        runCatching { OutwardShares.refreshEmergencySnapshot(api, fid, grant) }.onSuccess { fail("sealed under a stale epoch") }
        assertEquals(1, requests().size)
    }

    @Test
    fun pending_work_is_skipped_without_family_keys_and_a_release_without_a_copy_has_no_url() = runBlocking {
        assertEquals(0, OutwardShares.processPending(api, fid))
        assertEquals(0, server.requestCount)
        val release = EmergencyReleaseOut(run, fid, 1, "AA", "AA", snapshot = null)
        assertNull(OutwardShares.contactReleaseUrl(fid, fid, grant, release, origin))
    }

    // --- prepare echoes, server page URLs, emergency keys ---------------------------------------

    @Test
    fun a_run_or_snapshot_reserved_for_another_schedule_or_grant_is_refused_before_any_key_is_used() = runBlocking {
        holdFamilyKeys()
        val other = "eeeeeeee-2222-4333-8444-555555555555"
        server.enqueue(json("""{"purpose":"schedule","schedule_id":"$other","run_id":"$run","blob_id":"$blobA","as_of":"$asOf",
            "expires_at":"2026-12-06T10:00:00Z","report":{"member_name":"Alex","sections":[]},"wrapped_key":"AA"}"""))
        try { OutwardShares.prepareScheduleRun(api, fid, sid); fail() } catch (_: OutwardShares.PreparedMismatchException) {}
        server.enqueue(json("""{"purpose":"emergency","grant_id":"$other","epoch":1,"blob_id":"$blobA","as_of":"$asOf",
            "expires_at":"2026-12-06T10:00:00Z","report":{"member_name":"Alex","sections":[]},"wrapped_key":"AA"}"""))
        try { OutwardShares.refreshEmergencySnapshot(api, fid, grant); fail() } catch (_: OutwardShares.PreparedMismatchException) {}
        assertEquals(listOf("POST", "POST"), requests().map { it.method })
    }

    @Test
    fun the_key_goes_only_to_this_devices_origin_and_a_misshapen_server_url_is_refused() {
        val k = ByteArray(32) { 7 }
        val key = TnoCrypto.b64uEncode(k)
        assertEquals(
            "$origin/report#token=a%2Bb&k=$key",
            OutwardShares.keyedUrl("$origin/report#token=a%2Bb", "a+b", OutwardSeal.LANDING_REPORT, k, origin),
        )
        // A well-shaped URL on a foreign host: ignored, the key stays on this device's origin.
        val foreign = OutwardShares.keyedUrl("https://evil.example/report#token=a%2Bb", "a+b", OutwardSeal.LANDING_REPORT, k, origin)
        assertEquals("$origin/report#token=a%2Bb&k=$key", foreign)
        assertFalse(foreign.contains("evil.example"))
        // An older server sends no page URL: built on the origin as before.
        assertEquals("$origin/share#token=t&k=$key", OutwardShares.keyedUrl(null, "t", OutwardSeal.LANDING_DOCUMENT, k, origin))
        for (bad in listOf(
            "https://web.example/share#token=t",          // another landing
            "https://web.example/report/#token=t",        // an extra slash
            "https://web.example/report?x=1#token=t",     // a query
            "https://web.example/report#token=other",     // another token
            "https://web.example/report#token=t&k=AAAA",  // a key already there
            "javascript:alert(1)//report#token=t",
            "https://u@web.example/report#token=t",
        )) {
            try {
                OutwardShares.keyedUrl(bad, "t", OutwardSeal.LANDING_REPORT, k, origin)
                fail("gave the key to $bad")
            } catch (_: OutwardShares.PreparedMismatchException) {}
        }
    }

    private val connection = "cccccccc-3333-4333-8444-555555555555"
    private val contactFamily = "dddddddd-3333-4333-8444-555555555555"
    private val ownerId = "ffffffff-3333-4333-8444-555555555555"

    private fun grantOut(
        epoch: Int,
        delay: Int = 24,
        private: Boolean = false,
        member: String = mid,
        sealedApproval: String? = null,
    ) = com.dossiermd.data.BreakGlassGrantOut(
        id = grant, member_id = member, connection_id = connection, delay_hours = delay, include_private = private,
        link_expires_days = 7, active = true, key_epoch = epoch, rekey_required = true, sealed_approval = sealedApproval,
    )

    private fun submitted(delay: Int = 24, private: Boolean = false, shown: ByteArray = contactKp.publicKey) =
        OutwardShares.EmergencyApprovalSource.Submitted(mid, connection, delay, private, OutwardSeal.contactKeySha256(shown))

    @Test
    fun a_grant_gets_its_next_key_epoch_and_the_contact_opens_the_copy_with_both_shares() = runBlocking {
        holdFamilyKeys()
        // This family stands in for the contact as well, so its own vault seed opens Share A.
        val contactKp = TnoCrypto.xwingKeygenDerand(vaultSeed)
        server.enqueue(json("""{"family_id":"$contactFamily","key_epoch":1,"pub_vault":"${TnoCrypto.b64uEncode(contactKp.publicKey)}"}"""))
        server.enqueue(json("""{"epoch":{},"pub_recovery":"${TnoCrypto.b64uEncode(recoveryKp.publicKey)}"}"""))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(3))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(2), OutwardShares.GrantOwner(ownerId, "Owner@Example.com"), pinOrigin,
            contactFamily, submitted(shown = contactKp.publicKey), app)
        val reqs = requests()
        assertEquals("/families/$fid/break-glass-contacts/$connection/key", reqs[0].path)
        assertEquals("PATCH", reqs[2].method)
        val keys = JsonParser.parseString(reqs[2].body.readUtf8()).asJsonObject.getAsJsonObject("emergency_keys")
        assertEquals(3, keys.get("epoch").asInt)
        val shareA = TnoCrypto.unwrapKeyFromXwing(contactKp, TnoCrypto.b64uDecode(keys.get("wrapped_share_a").asString),
            OutwardSeal.shareAAad(grant, 3).toByteArray(Charsets.US_ASCII))
        val framed = TnoCrypto.unwrapKeyFromXwing(recoveryKp, TnoCrypto.b64uDecode(keys.get("wrapped_share_b").asString),
            OutwardSeal.shareBAad(grant, 3).toByteArray(Charsets.US_ASCII))
        val shareB = framed.copyOfRange(framed.size - 32, framed.size)
        assertTrue(framed.copyOfRange(0, framed.size - 32).contentEquals(
            OutwardSeal.shareBFrameV5(grant, ownerId, TnoCrypto.recoveryContactHash("owner@example.com"), 24 * 3600, 3, shareB)
                .copyOfRange(0, framed.size - 32)))
        val k = OutwardSeal.emergencyKey(shareA, shareB, fid, grant, 3)
        val (_, held) = OutwardSeal.unwrapUnderFamilyKey(dkStd, TnoCrypto.b64uDecode(keys.get("wrapped_emergency_key").asString),
            OutwardSeal.emergencyKeyAad(grant, 3))
        assertTrue(held.contentEquals(k))

        // The release: the server re-wraps Share B to the contact for this request.
        val request = "abababab-3333-4333-8444-555555555555"
        val rewrapped = TnoCrypto.wrapKeyToXwing(contactKp.publicKey, shareB,
            OutwardSeal.shareBReleaseAad(grant, request, 3).toByteArray(Charsets.US_ASCII))
        fun release(owner: String?, url: String = "https://web.example/report#token=tok") = EmergencyReleaseOut(request, owner, 3,
            keys.get("wrapped_share_a").asString, TnoCrypto.b64uEncode(rewrapped), com.dossiermd.data.EmergencySnapshotLink("tok", asOf, asOf, url))
        // The server's page is on another host: the key still goes only to this device's origin.
        val opened = OutwardShares.contactReleaseUrl(fid, fid, grant, release(fid), origin)
        assertEquals("$origin/report#token=tok&k=${TnoCrypto.b64uEncode(k)}", opened)
        assertFalse(opened!!.contains("web.example"))
        // A misshapen page URL is not opened at all.
        assertNull(OutwardShares.contactReleaseUrl(fid, fid, grant, release(fid, "https://web.example/share#token=tok"), origin))
        // A release naming another owner family is not opened.
        assertNull(OutwardShares.contactReleaseUrl(fid, fid, grant, release(contactFamily), origin))
        // Nor one that names no owner family at all (TWIN: web `emergencyReleaseUrl`).
        assertNull(OutwardShares.contactReleaseUrl(fid, fid, grant, release(null), origin))
        assertNoSecretOnWire(reqs, listOf(TnoCrypto.b64uEncode(k), TnoCrypto.b64uEncode(shareA), TnoCrypto.b64uEncode(shareB)))
    }

    @Test
    fun a_recovery_key_the_device_has_not_pinned_or_this_familys_own_key_makes_no_grant_keys() = runBlocking {
        holdFamilyKeys()
        val stranger = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x66 })
        val contact = """{"family_id":"$contactFamily","key_epoch":1,"pub_vault":"${TnoCrypto.b64uEncode(stranger.publicKey)}"}"""
        server.enqueue(json(contact))
        server.enqueue(json("""{"epoch":{},"pub_recovery":"${TnoCrypto.b64uEncode(stranger.publicKey)}"}"""))
        runCatching {
            OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(0), OutwardShares.GrantOwner(ownerId, "o@example.com"), pinOrigin,
                contactFamily, submitted(shown = stranger.publicKey), app)
        }.onSuccess { fail("sealed Share B to an unpinned key") }
        server.enqueue(json(contact.replace(contactFamily, fid)))
        runCatching {
            OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(0), OutwardShares.GrantOwner(ownerId, "o@example.com"), pinOrigin,
                contactFamily, submitted(shown = stranger.publicKey), app)
        }.onSuccess { fail("wrapped Share A to this family's own key") }
        assertTrue(requests().none { it.method == "PATCH" })
    }

    // --- approved settings --------------------------------------------------------

    private val contactKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x55 })
    private val owner = OutwardShares.GrantOwner(ownerId, "o@example.com")
    private fun contactJson(family: String = contactFamily, pub: ByteArray = contactKp.publicKey) =
        """{"family_id":"$family","key_epoch":1,"pub_vault":"${TnoCrypto.b64uEncode(pub)}"}"""
    private fun epochJson() = """{"epoch":{},"pub_recovery":"${TnoCrypto.b64uEncode(recoveryKp.publicKey)}"}"""

    /** An approval a person sealed earlier on this device, for [grantOut]'s grant. */
    private fun approval(
        delay: Int = 24,
        private: Boolean = false,
        member: String = mid,
        family: String = contactFamily,
        pub: ByteArray = contactKp.publicKey,
        dk: ByteArray = dkStd,
        seq: Int = 1,
    ): String = TnoCrypto.b64uEncode(OutwardSeal.sealEmergencyApproval(dk, OutwardSeal.SLOT_STANDARD, fid,
        OutwardSeal.EmergencyApproval(seq, grant, connection, family, OutwardSeal.contactKeySha256(pub), member, delay, private)))

    private fun patchedKeys(r: RecordedRequest) =
        JsonParser.parseString(r.body.readUtf8()).asJsonObject.getAsJsonObject("emergency_keys")

    private fun openSent(keys: com.google.gson.JsonObject): OutwardSeal.EmergencyApproval? =
        OutwardSeal.openEmergencyApproval(TnoCrypto.b64uDecode(keys.get("approval").asString), fid, grant) {
            if (it == OutwardSeal.SLOT_STANDARD) dkStd else null
        }

    /** The automatic pass with [g] and the contact key answer [contact]: refused, no keys sent. */
    private fun assertAutomaticRefused(what: String, g: com.dossiermd.data.BreakGlassGrantOut, contact: String = contactJson(), known: String? = contactFamily) = runBlocking {
        // Only the contact key is answered: a refusal comes before the recovery key is asked for.
        server.enqueue(json(contact))
        try {
            OutwardShares.rekeyEmergencyGrant(api, fid, g, owner, pinOrigin, known, OutwardShares.EmergencyApprovalSource.Stored, app)
            fail("made keys: $what")
        } catch (_: OutwardShares.EmergencySettingsMismatchException) {}
        val reqs = requests()
        assertTrue(what, reqs.none { it.method == "PATCH" })
        assertTrue("$what: asked for the recovery key", reqs.none { it.path == "/auth/vault-epoch" })
    }

    @Test
    fun the_automatic_pass_makes_keys_only_against_the_stored_approval_and_sends_it_again() = runBlocking {
        holdFamilyKeys()
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        val stored = approval()
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(3, sealedApproval = stored))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(2, sealedApproval = stored), owner, pinOrigin, contactFamily,
            OutwardShares.EmergencyApprovalSource.Stored, app)
        val reqs = requests()
        assertEquals("PATCH", reqs[2].method)
        val keys = patchedKeys(reqs[2])
        // The person's approval travels verbatim.
        assertEquals(stored, keys.get("approval").asString)
        assertEquals(OutwardSeal.EmergencyApproval(1, grant, connection, contactFamily,
            OutwardSeal.contactKeySha256(contactKp.publicKey), mid, 24, false), openSent(keys))
    }

    @Test
    fun the_automatic_pass_refuses_every_difference_from_the_approval() {
        holdFamilyKeys()
        val stranger = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x66 })
        assertAutomaticRefused("swapped contact key", grantOut(2, sealedApproval = approval()), contactJson(pub = stranger.publicKey))
        assertAutomaticRefused("shorter delay", grantOut(2, delay = 1, sealedApproval = approval()))
        assertAutomaticRefused("private scope", grantOut(2, private = true, sealedApproval = approval()))
        assertAutomaticRefused("another person", grantOut(2, member = docA, sealedApproval = approval()))
        assertAutomaticRefused("no approval", grantOut(2, sealedApproval = null))
        assertAutomaticRefused("approval sealed under another key", grantOut(2, sealedApproval = approval(dk = ByteArray(32) { 0x7a })))
        assertAutomaticRefused("not an approval at all", grantOut(2, sealedApproval = "AAAA"))
        assertAutomaticRefused("approval names another contact family", grantOut(2, sealedApproval = approval(family = docB)))
        assertAutomaticRefused("contact is not the connection's other family", grantOut(2, sealedApproval = approval()), known = docB)
        assertAutomaticRefused("connection unknown on this device", grantOut(2, sealedApproval = approval()), known = null)
        assertAutomaticRefused("this family's own key", grantOut(2, sealedApproval = approval(family = fid)),
            contactJson(family = fid), known = fid)
    }

    @Test
    fun a_human_save_whose_returned_grant_differs_from_what_was_submitted_sends_no_keys() = runBlocking {
        holdFamilyKeys()
        for ((what, returned) in listOf(
            "delay" to grantOut(0, delay = 1),
            "private" to grantOut(0, private = true),
            "person" to grantOut(0, member = docA),
        )) {
            server.enqueue(json(contactJson()))
            try {
                OutwardShares.rekeyEmergencyGrant(api, fid, returned, owner, pinOrigin, contactFamily, submitted(), app)
                fail("made keys for a changed $what")
            } catch (_: OutwardShares.EmergencySettingsMismatchException) {}
            assertTrue(what, requests().none { it.method == "PATCH" || it.path == "/auth/vault-epoch" })
        }
    }

    @Test
    fun a_human_save_sends_the_submitted_settings_as_the_approval_and_an_edit_carries_them_with_the_keys() = runBlocking {
        holdFamilyKeys()
        // Create: the server returned the grant as submitted.
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(1))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(0), owner, pinOrigin, contactFamily, submitted(), app)
        val created = requests()
        assertEquals(OutwardSeal.EmergencyApproval(1, grant, connection, contactFamily,
            OutwardSeal.contactKeySha256(contactKp.publicKey), mid, 24, false), openSent(patchedKeys(created[2])))
        // Edit: a new delay rides the same update as the keys made for it.
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(2, delay = 48))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(1), owner, pinOrigin, contactFamily, submitted(delay = 48), app,
            settings = com.dossiermd.data.BreakGlassGrantUpdate(delay_hours = 48, link_expires_days = 7))
        val patch = requests()[2]
        val body = JsonParser.parseString(patch.body.clone().readUtf8()).asJsonObject
        assertEquals(48, body.get("delay_hours").asInt)
        val keys = body.getAsJsonObject("emergency_keys")
        assertEquals(2, keys.get("epoch").asInt)
        assertEquals(48, openSent(keys)!!.delayHours)
        val framed = TnoCrypto.unwrapKeyFromXwing(recoveryKp, TnoCrypto.b64uDecode(keys.get("wrapped_share_b").asString),
            OutwardSeal.shareBAad(grant, 2).toByteArray(Charsets.US_ASCII))
        assertEquals(48 * 3600, ByteBuffer.wrap(framed, 6 + 16 + 16 + 32, 4).int)
        // The server answered with other settings than the edit sent: the form must say so.
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(3, delay = 24))))
        try {
            OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(2, delay = 48), owner, pinOrigin, contactFamily, submitted(delay = 12), app,
                settings = com.dossiermd.data.BreakGlassGrantUpdate(delay_hours = 12))
            fail("accepted other saved settings")
        } catch (_: OutwardShares.EmergencySettingsMismatchException) {}
        // The refused answer is the PATCH itself; nothing follows it.
        assertEquals(3, requests().size)
    }

    @Test
    fun pending_work_rekeys_only_against_the_connection_this_device_knows() = runBlocking {
        holdFamilyKeys()
        val pending = """{"schedules":[],"emergency":[{"grant_id":"$grant","reason":"rekey_required"}]}"""
        val grants = "[${com.google.gson.Gson().toJson(grantOut(2, sealedApproval = approval()))}]"
        // The connection's other family, as this family's connections list says, is not the one
        // the contact key names: no keys, nothing prepared.
        server.enqueue(json(pending))
        server.enqueue(json(grants))
        server.enqueue(json("""[{"id":"$connection","status":"accepted","direction":"outgoing","other_family_id":"$docB","other_family_name":"B"}]"""))
        server.enqueue(json(contactJson()))
        assertEquals(0, OutwardShares.processPending(api, fid, owner, pinOrigin, app))
        val reqs = requests()
        assertEquals("/units/$fid/connections", reqs[2].path)
        assertTrue(reqs.none { it.method == "PATCH" || it.path!!.contains("snapshot") })
    }

    /** TWIN: iOS TnoCryptoTwinTests (the keyless batch test). */
    @Test
    fun the_pending_pass_refreshes_a_private_copy_only_with_the_private_key() = runBlocking {
        // Without the private key the server is not asked for private copies.
        holdFamilyKeys()
        server.enqueue(json("""{"schedules":[],"emergency":[]}"""))
        assertEquals(0, OutwardShares.processPending(api, fid))
        assertEquals("/families/$fid/outward/pending?private_keys=false", requests().single().path)

        val dkPrivate = ByteArray(32) { 0x44 }
        holdFamilyKeys(dkPrivate)
        val k = ByteArray(32) { (it * 5).toByte() }
        val wrapped = OutwardSeal.wrapUnderFamilyKey(dkPrivate, OutwardSeal.SLOT_PRIVATE, k, OutwardSeal.emergencyKeyAad(grant, 4))
        server.enqueue(json("""{"schedules":[],"emergency":[{"grant_id":"$grant","reason":"stale"}]}"""))
        server.enqueue(json("""{"blob_id":"$blobA","blob_ids":["$blobA"],"as_of":"$asOf","expires_at":"2027-01-01T00:00:00Z",
            "purpose":"emergency","grant_id":"$grant","epoch":4,"wrapped_key":"${TnoCrypto.b64uEncode(wrapped)}","report":{"member_name":"Alex","sections":["profile"]}}"""))
        server.enqueue(ok204()); server.enqueue(ok204())
        assertEquals(1, OutwardShares.processPending(api, fid))
        val reqs = requests()
        assertEquals("/families/$fid/outward/pending?private_keys=true", reqs[0].path)
        assertNotNull(OutwardSeal.open(reqs[2].body.readByteArray(), k, null))
        assertEquals(4, reqs.size)
    }

    @Test
    fun a_human_save_makes_keys_only_for_the_contact_key_the_form_showed() = runBlocking {
        holdFamilyKeys()
        val other = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x77 })
        // The form showed contactKp's code; the save now fetches another key for the same family.
        server.enqueue(json(contactJson(pub = other.publicKey)))
        try {
            OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(0), owner, pinOrigin, contactFamily, submitted(), app)
            fail("made keys for a key the form never showed")
        } catch (_: OutwardShares.EmergencySettingsMismatchException) {}
        val reqs = requests()
        assertEquals(1, reqs.size)
        assertTrue(reqs.none { it.method == "PATCH" || it.path == "/auth/vault-epoch" })
    }

    @Test
    fun a_human_save_seals_the_next_seq_above_the_stored_and_remembered_ones() = runBlocking {
        holdFamilyKeys()
        val seqs = com.dossiermd.data.EmergencyApprovalSeqs
        // Stored 4, remembered 6: the save writes 7 and remembers it.
        seqs.remember(app, ownerId, grant, 6)
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(2))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(1, sealedApproval = approval(seq = 4)), owner, pinOrigin, contactFamily, submitted(), app)
        assertEquals(7, openSent(patchedKeys(requests()[2]))!!.seq)
        assertEquals(7, seqs.remembered(app, ownerId, grant))
        // Stored 9 (sealed on another device), remembered 7: the save writes 10.
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(3))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(2, sealedApproval = approval(seq = 9)), owner, pinOrigin, contactFamily, submitted(), app)
        assertEquals(10, openSent(patchedKeys(requests()[2]))!!.seq)
        assertEquals(10, seqs.remembered(app, ownerId, grant))
        // The remembered seq is per signed-in user: another login on this device starts from the stored one.
        assertEquals(0, seqs.remembered(app, docC, grant))
    }

    @Test
    fun the_automatic_pass_refuses_an_older_seq_and_remembers_a_newer_one() = runBlocking {
        holdFamilyKeys()
        val seqs = com.dossiermd.data.EmergencyApprovalSeqs
        seqs.remember(app, ownerId, grant, 5)
        // An older approval replayed after this device saw seq 5: refused, review required.
        assertAutomaticRefused("an older approval", grantOut(2, sealedApproval = approval(seq = 2)))
        assertTrue(OutwardShares.needsReview(grantOut(2, sealedApproval = approval(seq = 2)), fid,
            com.dossiermd.data.EmergencyContactKeyOut(contactFamily, 1, TnoCrypto.b64uEncode(contactKp.publicKey)), contactFamily, 5))
        assertEquals(5, seqs.remembered(app, ownerId, grant))
        // The same seq and a newer one are accepted; the newer one is remembered.
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(3, sealedApproval = approval(seq = 8)))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(2, sealedApproval = approval(seq = 8)), owner, pinOrigin, contactFamily,
            OutwardShares.EmergencyApprovalSource.Stored, app)
        assertEquals(8, openSent(patchedKeys(requests()[2]))!!.seq)
        assertEquals(8, seqs.remembered(app, ownerId, grant))
        assertFalse(OutwardShares.needsReview(grantOut(2, sealedApproval = approval(seq = 8)), fid,
            com.dossiermd.data.EmergencyContactKeyOut(contactFamily, 1, TnoCrypto.b64uEncode(contactKp.publicKey)), contactFamily, 8))
        // Signing out forgets it.
        seqs.clear(app)
        assertEquals(0, seqs.remembered(app, ownerId, grant))
    }

    private fun snapshotPrepared(epoch: Int, k: ByteArray, blob: String = blobA): String {
        val wrapped = OutwardSeal.wrapUnderFamilyKey(dkStd, OutwardSeal.SLOT_STANDARD, k, OutwardSeal.emergencyKeyAad(grant, epoch))
        return """{"blob_id":"$blob","blob_ids":["$blob"],"as_of":"$asOf","expires_at":"2027-01-01T00:00:00Z",
            "purpose":"emergency","grant_id":"$grant","epoch":$epoch,"wrapped_key":"${TnoCrypto.b64uEncode(wrapped)}","report":{"member_name":"Alex","sections":[]}}"""
    }

    @Test
    fun a_snapshot_prepare_at_an_epoch_older_than_this_device_remembers_seals_nothing() = runBlocking {
        holdFamilyKeys()
        val seqs = com.dossiermd.data.EmergencyApprovalSeqs
        val k = ByteArray(32) { (it + 9).toByte() }
        // No memory yet: the prepare's epoch is accepted and remembered.
        server.enqueue(json(snapshotPrepared(4, k)))
        server.enqueue(ok204()); server.enqueue(ok204())
        OutwardShares.refreshEmergencySnapshot(api, fid, grant, ownerId, app)
        assertEquals(3, requests().size)
        assertEquals(4, seqs.rememberedEpoch(app, ownerId, grant))
        // The device has since keyed epoch 5; a server still holding epoch 4's wrapped key (one a
        // contact may already have) is refused before anything is sealed or uploaded.
        seqs.rememberEpoch(app, ownerId, grant, 5)
        server.enqueue(json(snapshotPrepared(4, k, blobB)))
        try {
            OutwardShares.refreshEmergencySnapshot(api, fid, grant, ownerId, app)
            fail("sealed under an epoch older than this device has seen")
        } catch (e: OutwardShares.EmergencyReviewRequiredException) {
            assertEquals("stale_epoch", e.reason)
        }
        assertEquals(listOf("POST"), requests().map { it.method })
        assertEquals(5, seqs.rememberedEpoch(app, ownerId, grant))
        // The remembered epoch itself is accepted; memory is per user.
        server.enqueue(json(snapshotPrepared(5, k)))
        server.enqueue(ok204()); server.enqueue(ok204())
        OutwardShares.refreshEmergencySnapshot(api, fid, grant, ownerId, app)
        assertEquals(3, requests().size)
        assertEquals(0, seqs.rememberedEpoch(app, docC, grant))
        // Signing out forgets it.
        seqs.clear(app)
        assertEquals(0, seqs.rememberedEpoch(app, ownerId, grant))
    }

    @Test
    fun keys_are_made_above_the_remembered_epoch_and_remembered_only_after_the_save() = runBlocking {
        holdFamilyKeys()
        val seqs = com.dossiermd.data.EmergencyApprovalSeqs
        seqs.remember(app, ownerId, grant, 3)
        seqs.rememberEpoch(app, ownerId, grant, 6)
        // A failed save: nothing new is remembered, so the stored approval (seq 3) stays usable.
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json("""{"detail":"boom"}""").setResponseCode(500))
        runCatching {
            OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(2, sealedApproval = approval(seq = 3)), owner, pinOrigin, contactFamily, submitted(), app)
        }.onSuccess { fail("a failed save succeeded") }
        // The server reports key_epoch 2, below the 6 this device keyed: the keys go to epoch 7.
        assertEquals(7, patchedKeys(requests()[2]).get("epoch").asInt)
        assertEquals(3, seqs.remembered(app, ownerId, grant))
        assertEquals(6, seqs.rememberedEpoch(app, ownerId, grant))
        // A save that lands remembers both.
        server.enqueue(json(contactJson()))
        server.enqueue(json(epochJson()))
        server.enqueue(json(com.google.gson.Gson().toJson(grantOut(7))))
        OutwardShares.rekeyEmergencyGrant(api, fid, grantOut(6, sealedApproval = approval(seq = 3)), owner, pinOrigin, contactFamily, submitted(), app)
        val keys = patchedKeys(requests()[2])
        assertEquals(7, keys.get("epoch").asInt)
        assertEquals(4, openSent(keys)!!.seq)
        assertEquals(4, seqs.remembered(app, ownerId, grant))
        assertEquals(7, seqs.rememberedEpoch(app, ownerId, grant))
    }
}
