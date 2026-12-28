package com.dossiermd

import com.dossiermd.data.ApiService
import com.dossiermd.data.AppGson
import com.dossiermd.data.HubDataRequest
import com.dossiermd.data.HubWindow
import com.dossiermd.data.offline.ExplanationFenceMoved
import com.dossiermd.data.offline.IncompleteSavedCopyException
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.RecordExplanationCache
import com.dossiermd.data.offline.SavedCopyUnreadableException
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.withoutPeople
import com.dossiermd.ui.OfflineState
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * A person DossierMD itself refused to show must not come back from the phone's saved copy when the
 * connection drops, after a restart included, until DossierMD answers for them again.
 * TWIN: iOS RefusedPeopleTests.
 */
class RefusedPeopleTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private var vault: OfflineVault? = null

    /** What the server answers for one person; null is a proxy that can't reach it. */
    @Volatile private var person: MockResponse? = null
    @Volatile private var roster: MockResponse? = null
    @Volatile private var hold: CountDownLatch? = null
    @Volatile private var onHubData: () -> Unit = {}
    private var keyFails = false
    private val asked = CountDownLatch(1)

    @Before fun setup() {
        OfflineState.markOnline()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when {
                request.path!!.endsWith("/members/m1") -> {
                    val answer = person
                    asked.countDown()
                    hold?.await(5, TimeUnit.SECONDS)
                    answer
                }
                request.path!!.endsWith("/members") -> roster
                request.path!!.contains("hub-data") -> { onHubData(); null }
                else -> null
            } ?: json(502, "<html></html>", "text/html")
        }
        saved().apply {
            setActiveScope("u", "f")
            write("u", "f", VaultDatasets.MEMBERS, """[${member("m1")},${member("m2")}]""")
            write("u", "f", VaultDatasets.RECORDS, """{"complete":true,"rows":[${record("m1")},${record("m2")}]}""")
        }
    }

    @After fun tearDown() {
        server.shutdown()
        OfflineState.markOnline()
    }

    private fun member(id: String) = """{"id":"$id","display_name":"Person $id"}"""
    private fun record(id: String) = """{"id":"r-$id","member_id":"$id","record_type":"allergy","title":"Peanuts"}"""
    private fun json(code: Int, body: String, type: String = "application/json") =
        MockResponse().setResponseCode(code).setHeader("Content-Type", type).setBody(body)
    private val gone get() = json(404, """{"detail":"Member not found"}""")

    private fun saved() = vault ?: OfflineVault(tmp.root) { if (keyFails) error("The key store is busy") else key }.also { vault = it }
    private fun restart() { vault = null }

    private fun api() = OfflineFallbackApi(
        Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build()
            .create(ApiService::class.java),
        saved(),
    )

    private suspend fun <T> read(call: suspend OfflineFallbackApi.() -> T): Result<T> {
        OfflineState.markOnline()
        return runCatching { api().call() }
    }

    private suspend fun status(call: suspend OfflineFallbackApi.() -> Any?) = (read(call).exceptionOrNull() as? HttpException)?.code()
    private suspend fun seen() = status { member("f", "m1") }
    private suspend fun refuse(answer: MockResponse = gone) { person = answer; seen(); person = null }

    @Test fun `a refused person stays hidden without a connection and after a restart`() = runBlocking {
        assertEquals("Person m1", read { member("f", "m1") }.getOrThrow().display_name)
        for ((answer, code) in listOf(gone to 404, json(403, """{"detail":"Not a member of this family"}""") to 403)) {
            refuse(answer)
            for (again in listOf(false, true)) {
                if (again) restart()
                assertEquals(code, seen())
                // Known offline: answered without a request.
                OfflineState.markOffline(1L)
                assertEquals(code, (runCatching { api().member("f", "m1") }.exceptionOrNull() as HttpException).code())
                assertEquals(listOf("m2"), read { members("f") }.getOrThrow().map { it.id })
                assertEquals(listOf("r-m2"), read { records("f") }.getOrThrow().map { it.id })
                // Without their rows, the copy no longer holds every record of the family.
                assertTrue(read { allRecords("f", null) }.exceptionOrNull() is IncompleteSavedCopyException)
                assertEquals("Person m2", read { member("f", "m2") }.getOrThrow().display_name)
            }
        }
    }

    @Test fun `every saved read about a refused person is refused, never empty`() = runBlocking {
        refuse()
        val reads: List<Pair<String, suspend OfflineFallbackApi.(String) -> Any?>> = listOf(
            "records" to { records("f", it) },
            "all records" to { allRecords("f", it) },
            "care team" to { careProviders("f", it) },
            "supplements" to { supplements("f", it) },
            "doses taken" to { supplementIntakes("f", memberId = it) },
            "measurements" to { measurements("f", it) },
            "events" to { events("f", it) },
            "injections" to { doses("f", it) },
            "sleep" to { sleepEntries("f", it) },
            "journal" to { journalEntries("f", it) },
            "cycle" to { cycleLogs("f", it) },
            "newborn" to { newbornLogs("f", it) },
            "episodes" to { episodes("f", it) },
            "pregnancies" to { pregnancies("f", it) },
            "check-ins" to { dailyCheckins("f", it) },
            "stand tests" to { standTests("f", it) },
            "food" to { foodEntries("f", it) },
            "food history" to { foodHistory("f", it, "2026-01-01", "2026-01-02") },
            "hubs" to { memberHubs("f", it) },
        )
        for ((name, call) in reads) {
            assertEquals(name, 404, status { call("m1") })
            assertFalse("$name of someone else", status { call("m2") } == 404)
        }

        // Hub data keeps its own list of refusals, which this must not add to.
        for (id in listOf("m1", "m2")) {
            saved().write("u", "f", VaultDatasets.hubData("h-$id", "90d"),
                """{"window":{"start":"2026-08-01T00:00:00Z","end":"2026-09-28T23:59:59Z","preset":"90d"},"tz":"UTC","generated_at":"2026-09-28T12:00:00Z","tiles":[]}""")
            val body = HubDataRequest(hub_id = "h-$id", window = HubWindow(preset = "90d"))
            assertEquals(id == "m2", read { hubData("f", id, body) }.isSuccess)
            assertFalse(saved().hasSnapshot("u", "f", VaultDatasets.hubAccess(id)))
        }
    }

    @Test fun `only an answer asked for after the refusal brings a person back`() = runBlocking {
        person = json(200, member("m1"))
        hold = CountDownLatch(1)
        val early = async(Dispatchers.IO) { runCatching { api().member("f", "m1") } }
        asked.await(5, TimeUnit.SECONDS)
        saved().refusedPeople.refuse("u", "f", "m1", 404)
        hold!!.countDown(); hold = null
        assertTrue(early.await().isSuccess)
        person = null
        assertEquals(404, seen())

        person = json(200, member("m1"))
        assertNull(seen())
        person = null
        restart()
        assertNull(seen())

        refuse()
        // A roster without them changes nothing; one with them does.
        roster = json(200, "[${member("m2")}]")
        read { members("f") }
        assertEquals(404, seen())
        roster = json(200, "[${member("m1")}]")
        read { members("f") }
        assertNull(seen())
    }

    @Test fun `an answer that is not about the person sets nothing`() = runBlocking {
        for (answer in listOf(
            json(403, "<html>Sign in to Guest Wi-Fi</html>", "text/html"),
            json(404, "<html>Not found</html>", "text/html"),
            json(401, """{"detail":"Not authenticated"}"""),
            json(403, """{"detail":{"code":"security_hold","message":"Not yet"}}"""),
            json(500, """{"detail":"Internal error"}"""),
        )) {
            refuse(answer)
            assertNull(answer.status, seen())
        }
        assertFalse(saved().hasSnapshot("u", "f", VaultDatasets.REFUSED_PEOPLE))
    }

    @Test fun `a refusal that can't be saved leaves nothing to show after a restart`() = runBlocking {
        // A directory in its place: the file can't be written.
        val list = File(tmp.root.walkTopDown().first { it.name == "${VaultDatasets.MEMBERS}.bin" }.parentFile, "${VaultDatasets.REFUSED_PEOPLE}.bin")
        File(list, "x").mkdirs()
        refuse()
        assertEquals(404, seen())
        assertFalse(saved().hasSnapshot("u", "f", VaultDatasets.MEMBERS))
        assertFalse(saved().hasSnapshot("u", "f", VaultDatasets.RECORDS))
    }

    @Test fun `a list of refusals that doesn't open shows nobody until DossierMD answers`() = runBlocking {
        refuse()
        tmp.root.walkTopDown().first { it.name == "${VaultDatasets.REFUSED_PEOPLE}.bin" }.writeBytes(ByteArray(40))
        restart()
        assertTrue(read { members("f") }.exceptionOrNull()!!.let { e -> generateSequence<Throwable>(e) { it.cause }.any { it is SavedCopyUnreadableException } })
        assertTrue(read { records("f", "m2") }.isFailure)
        roster = json(200, "[${member("m2")}]")
        read { members("f") }
        roster = null
        // Whoever was on the list is unknown, so the older copies are gone.
        assertFalse(saved().hasSnapshot("u", "f", VaultDatasets.RECORDS))
        assertTrue(read { members("f") }.isFailure)
    }

    @Test fun `a list that can't be opened for a moment is not damage`() = runBlocking {
        refuse()
        restart()
        keyFails = true
        roster = json(200, "[${member("m1")}]")
        assertTrue(read { members("f") }.isSuccess)
        roster = null
        keyFails = false
        assertEquals(404, seen())
        assertTrue(saved().hasSnapshot("u", "f", VaultDatasets.RECORDS))
    }

    @Test fun `a hub asked for before the refusal is not shown from the copy after it`() = runBlocking {
        saved().write("u", "f", VaultDatasets.hubData("h", "90d"),
            """{"window":{"start":"2026-08-01T00:00:00Z","end":"2026-09-28T23:59:59Z","preset":"90d"},"tz":"UTC","generated_at":"2026-09-28T12:00:00Z","tiles":[]}""")
        val body = HubDataRequest(hub_id = "h", window = HubWindow(preset = "90d"))
        assertTrue(read { hubData("f", "m1", body) }.isSuccess)
        onHubData = { saved().refusedPeople.refuse("u", "f", "m1", 403) }
        assertTrue(read { hubData("f", "m1", body) }.isFailure)
        assertFalse(saved().hasSnapshot("u", "f", VaultDatasets.hubAccess("m1")))
    }

    @Test fun `an explanation on the wire is not saved after the refusal`() = runBlocking {
        val cache = RecordExplanationCache(saved())
        val stamp = saved().scopeStamp()
        val asked = cache.revision(stamp)
        refuse()
        assertTrue(runCatching { cache.withRevision(stamp, asked) {} }.exceptionOrNull() is ExplanationFenceMoved)
    }

    @Test fun `a refusal for another family or after sign-out writes nothing`() {
        val vault = saved()
        vault.refusedPeople.refuse("u", "other", "m1", 404)
        vault.wipeAll()
        vault.refusedPeople.refuse("u", "f", "m1", 404)
        assertTrue(vault.refusedPeople.states.value.isEmpty())
        assertTrue(tmp.root.walkTopDown().none { it.name.startsWith(VaultDatasets.REFUSED_PEOPLE) })
    }

    @Test fun `rows are left out wherever they stand in a saved answer`() {
        val refused = setOf("m1")
        assertEquals("""[{"id":"m2"}]""", withoutPeople("""[{"id":"m1"},{"id":"m2"}]""", refused, VaultDatasets.MEMBERS))
        assertEquals("""{"rows":[{"member_id":"m2"}],"complete":true,"people_left_out":true}""",
            withoutPeople("""{"rows":[{"member_id":"m1"},{"member_id":"m2"}],"complete":true}""", refused, VaultDatasets.RECORDS))
        assertEquals("""[{"id":"n","member_id":null}]""", withoutPeople("""[{"id":"n","member_id":null}]""", refused, VaultDatasets.NOTIFICATIONS))
        assertNull(withoutPeople("""{"id":"h","member_id":"m1"}""", refused, VaultDatasets.hubLayout("h")))
        assertNotNull(withoutPeople("""{"id":"h","member_id":"m2"}""", refused, VaultDatasets.hubLayout("h")))
    }
}
