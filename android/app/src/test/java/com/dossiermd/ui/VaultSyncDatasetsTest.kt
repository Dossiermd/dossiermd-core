package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.DailyCheckinOut
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.NewbornLogOut
import com.dossiermd.data.PregnancyLogOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.StandTestOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import com.google.gson.Gson
import com.google.gson.reflect.TypeToken
import java.time.LocalDate
import java.time.ZoneOffset
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

/**
 * The daily-tracker datasets the vault refresher snapshots: each is
 * fetched over its BOUNDED window, the per-person ones walk the roster this refresh synced (never a
 * linked-in person, never a journal the server refuses), and a roster failure leaves them untouched.
 *
 * Robolectric, like every other suite that reaches into `ScreenHarness.kt`: [testSession] is a
 * top-level function, so touching it initialises `ScreenHarnessKt` — whose Roborazzi options need
 * the Android runtime. Without the runner every case here died in class initialisation instead of
 * running.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class VaultSyncDatasetsTest {
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val base = "families/$FAMILY_ID"
    private val today: LocalDate = LocalDate.now()
    private val gson = Gson()

    private fun day(minus: Long) = today.minusDays(minus).toString()
    private fun instant(minus: Long) = today.minusDays(minus).atStartOfDay(ZoneOffset.UTC).toInstant().toString()

    @Before fun setup() {
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }
        api = FakeApi()
            .on("$base/members", """[
                {"id":"m1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},
                {"id":"m2","display_name":"Maya Ellison"},
                {"id":"m3","display_name":"Linked person","linked_unit_name":"Another unit"}]""")
            .onQuery("$base/journal-entries", mapOf("member_id" to "m1"),
                """[{"id":"j-m1","member_id":"m1","entry_date":"${day(1)}","text":"m1","tags":[],"record_ids":[]}]""")
            .onQuery("$base/journal-entries", mapOf("member_id" to "m2"),
                """[{"id":"j-m2","member_id":"m2","entry_date":"${day(1)}","text":"m2","tags":[],"record_ids":[]}]""")
            .on("$base/cycle-logs", """[{"id":"c1","member_id":"m1","logged_on":"${day(3)}","flow":"light","symptoms":[]}]""")
            // The server applies `start`; the fixture answers what it would send.
            .on("$base/newborn-logs", """[
                {"id":"n-recent","member_id":"m2","kind":"bottle","started_at":"${instant(1)}","volume_ml":90.0}]""")
            .on("$base/episodes", """[{"id":"e1","member_id":"m1","started_at":"${instant(2)}","kind":"migraine"}]""")
            .on("$base/food-entries", """[
                {"id":"f1","member_id":"m1","logged_on":"${day(1)}","meal":"lunch","name":"Soup","nutrients":{"calories":300}},
                {"id":"f2","member_id":"m2","logged_on":"${day(2)}","meal":"lunch","name":"Rice","nutrients":{"calories":200}}]""")
            .on("$base/pregnancies", """[
                {"id":"preg-1","member_id":"m2","started_on":"${day(100)}","active":true},
                {"id":"preg-2","member_id":"m1","started_on":"2024-01-01","active":false,"ended_on":"2024-10-01"}]""")
            .onQuery("$base/pregnancy-logs", mapOf("pregnancy_id" to "preg-1"), """[
                {"id":"pl-recent","member_id":"m2","pregnancy_id":"preg-1","kind":"kick_session","started_at":"${instant(1)}","count":10}]""")
            .onQuery("$base/daily-checkins", mapOf("member_id" to "m1"), """[
                {"id":"d-recent","member_id":"m1","logged_on":"${day(2)}","stress":3,"toggles":{}},
                {"id":"d-old","member_id":"m1","logged_on":"${day(40)}","stress":1,"toggles":{}}]""")
            .onQuery("$base/daily-checkins", mapOf("member_id" to "m2"),
                """[{"id":"d-m2","member_id":"m2","logged_on":"${day(1)}","stress":2,"toggles":{}}]""")
            .onQuery("$base/stand-tests", mapOf("member_id" to "m1"), """[
                {"id":"s-recent","member_id":"m1","taken_at":"${instant(2)}","supine_hr":64,"readings":[],"symptoms":[]},
                {"id":"s-old","member_id":"m1","taken_at":"${instant(60)}","supine_hr":70,"readings":[],"symptoms":[]}]""")
            .onQuery("$base/stand-tests", mapOf("member_id" to "m2"), "[]")
    }

    @After fun teardown() { api.stop(); OfflineState.markOnline() }

    private inline fun <reified T> stored(dataset: String): List<T> {
        val json = vault.read("user-1", FAMILY_ID, dataset)?.first ?: error("$dataset was not written")
        return gson.fromJson(json, object : TypeToken<List<T>>() {}.type)
    }
    private fun query(path: String, key: String): List<String?> =
        api.requestUrls.filter { it.contains("/$path") }.map { it.toHttpUrl().queryParameter(key) }

    /** A replay in a cold process has not applied the account's zone to the app. */
    @Test fun theFoodDiaryEndsOnTheAccountsDay() = runBlocking {
        // Never the same day: these zones are 26 hours apart.
        for (zone in listOf("Pacific/Kiritimati", "Etc/GMT+12")) {
            val session = testSession().let { it.copy(me = it.me.copy(timezone = zone)) }
            VaultSync.refresh(api.service(), vault, session)
            val end = LocalDate.now(java.time.ZoneId.of(zone)).toString()
            assertEquals(end, com.dossiermd.data.offline.foodSnapshot(vault.read("user-1", FAMILY_ID, VaultDatasets.FOOD_ENTRIES)!!.first)!!.end)
        }
    }

    @Test fun trackerDatasetsAreSnapshottedOverTheirBoundedWindows() = runBlocking {
        VaultSync.refresh(api.service(), vault, testSession())

        // Journal: one request per READABLE person of the synced roster, 30 days, never the linked person.
        assertEquals(listOf("j-m1", "j-m2"), stored<JournalEntryOut>(VaultDatasets.JOURNAL_ENTRIES).map { it.id })
        assertEquals(setOf("m1", "m2"), query("journal-entries", "member_id").toSet())
        assertTrue(query("journal-entries", "start").all { it == day(30) })
        assertTrue(query("journal-entries", "end").all { it == today.toString() })

        // Cycle: one family-wide request bounded by `since` (12 months).
        assertEquals(listOf("c1"), stored<CycleLogOut>(VaultDatasets.CYCLE_LOGS).map { it.id })
        assertEquals(listOf(day(365)), query("cycle-logs", "since"))

        // Newborn: 30 days via the server's `start` bound, read page by page (limit 500).
        assertEquals(listOf("n-recent"), stored<NewbornLogOut>(VaultDatasets.NEWBORN_LOGS).map { it.id })
        assertEquals(listOf(instant(30)), query("newborn-logs", "start"))
        assertEquals(listOf("500"), query("newborn-logs", "limit"))

        // Episodes: 90 days via the server's `start` bound.
        assertEquals(listOf("e1"), stored<EpisodeOut>(VaultDatasets.EPISODES).map { it.id })
        assertEquals(listOf(instant(90)), query("episodes", "start"))

        // Food diary: the whole family, 30 days up to today, stored with the days it covers.
        val food = com.dossiermd.data.offline.foodSnapshot(vault.read("user-1", FAMILY_ID, VaultDatasets.FOOD_ENTRIES)!!.first)!!
        assertEquals(listOf("f1", "f2"), food.rows.map { it.id })
        assertEquals(day(30) to today.toString(), food.start to food.end)
        assertEquals(listOf(day(30)), query("food-entries", "start"))
        assertEquals(listOf(today.toString()), query("food-entries", "end"))
        assertEquals(listOf(null), query("food-entries", "member_id"))

        // Pregnancies: all; their logs only for the ACTIVE pregnancy, 90 days.
        assertEquals(listOf("preg-1", "preg-2"), stored<PregnancyOut>(VaultDatasets.PREGNANCIES).map { it.id })
        assertEquals(listOf("pl-recent"), stored<PregnancyLogOut>(VaultDatasets.PREGNANCY_LOGS).map { it.id })
        assertEquals(listOf("preg-1"), query("pregnancy-logs", "pregnancy_id"))
        assertEquals(listOf(instant(90)), query("pregnancy-logs", "start"))

        // Condition-hub check-ins + stand tests: per person, 30 days.
        assertEquals(listOf("d-recent", "d-m2"), stored<DailyCheckinOut>(VaultDatasets.DAILY_CHECKINS).map { it.id })
        assertEquals(listOf("s-recent"), stored<StandTestOut>(VaultDatasets.STAND_TESTS).map { it.id })
        assertEquals(setOf("m1", "m2"), query("daily-checkins", "member_id").toSet())
        assertEquals(setOf("m1", "m2"), query("stand-tests", "member_id").toSet())
        assertFalse("a linked-in person has no per-person fetch", api.requestUrls.any { it.contains("member_id=m3") })
    }

    @Test fun aHistoryThatCannotBeReadToItsEndLeavesThePreviousSnapshotUntouched() = runBlocking {
        // A vaulted history is published only COMPLETE. Page one lands, the older page
        // fails — a prefix must never replace the last complete snapshot.
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.EPISODES, """[{"id":"previous","member_id":"m1","started_at":"${instant(3)}","kind":"migraine"}]""")
        api.onMethodResponse("$base/episodes", "GET") { request ->
            if (request.requestUrl?.queryParameter("cursor") == null) {
                okhttp3.mockwebserver.MockResponse().setResponseCode(200)
                    .setHeader("Content-Type", "application/json")
                    .setHeader("X-Next-Cursor", "older")
                    .setBody("""[{"id":"e-new","member_id":"m1","started_at":"${instant(1)}","kind":"migraine"}]""")
            } else {
                okhttp3.mockwebserver.MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
            }
        }

        VaultSync.refresh(api.service(), vault, testSession())

        assertEquals(listOf("previous"), stored<EpisodeOut>(VaultDatasets.EPISODES).map { it.id })
        assertEquals(listOf(null, "older"), query("episodes", "cursor"))
        // A complete history beside it still refreshes.
        assertEquals(listOf("n-recent"), stored<NewbornLogOut>(VaultDatasets.NEWBORN_LOGS).map { it.id })
    }

    @Test fun aJournalTheServerRefusesIsSkippedWithoutLosingTheOthers() = runBlocking {
        val live = api.service()
        val refusing = object : ApiService by live {
            override suspend fun journalEntries(familyId: String, memberId: String, start: String?, end: String?): List<JournalEntryOut> =
                if (memberId == "m2") throw HttpException(Response.error<List<JournalEntryOut>>(403, "{}".toResponseBody("application/json".toMediaType())))
                else live.journalEntries(familyId, memberId, start, end)
        }
        VaultSync.refresh(refusing, vault, testSession())
        assertEquals(listOf("j-m1"), stored<JournalEntryOut>(VaultDatasets.JOURNAL_ENTRIES).map { it.id })
    }

    @Test fun theJournalTopsUpOnItsOwnAfterAnOnlineSave() = runBlocking {
        // The journal PUT replaces a whole day, so a snapshot taken at sign-in is not a
        // stale list — it is the base of a silent overwrite the next time the day is opened
        // offline. `journal_entry` therefore re-reads its dataset immediately, roster and all.
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES, "[]")

        VaultSync.refreshDataset(api.service(), vault, "user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES)

        assertEquals(listOf("j-m1", "j-m2"), stored<JournalEntryOut>(VaultDatasets.JOURNAL_ENTRIES).map { it.id })
        assertEquals(setOf("m1", "m2"), query("journal-entries", "member_id").toSet())
        assertTrue("the same 30-day window as the full sweep", query("journal-entries", "start").all { it == day(30) })
        assertFalse("a linked-in person has no per-person fetch", api.requestUrls.any { it.contains("member_id=m3") })
    }

    @Test fun aRosterFailureLeavesThePerPersonSnapshotsUntouched() = runBlocking {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES, """[{"id":"previous","member_id":"m1","entry_date":"${day(2)}","text":"kept","tags":[],"record_ids":[]}]""")
        vault.write("user-1", FAMILY_ID, VaultDatasets.DAILY_CHECKINS, """[{"id":"previous-checkin","member_id":"m1","logged_on":"${day(2)}","toggles":{}}]""")
        api.on("$base/members", "{}", statusCode = 503)

        VaultSync.refresh(api.service(), vault, testSession())

        assertEquals(listOf("previous"), stored<JournalEntryOut>(VaultDatasets.JOURNAL_ENTRIES).map { it.id })
        assertEquals(listOf("previous-checkin"), stored<DailyCheckinOut>(VaultDatasets.DAILY_CHECKINS).map { it.id })
        assertFalse("no per-person fetch may run over a stale roster", api.requestUrls.any { it.contains("journal-entries") })
        // Family-wide datasets still refresh: they do not depend on the roster.
        assertEquals(listOf("c1"), stored<CycleLogOut>(VaultDatasets.CYCLE_LOGS).map { it.id })
    }

    // TWIN: iOS VaultSyncTests.testTheCareTeamIsSavedOnlyWhileTheFeatureIsOn.
    @Test fun theCareTeamIsSavedOnlyWhileTheFeatureIsOn() = runBlocking {
        api.on("$base/care-providers", """[{"id":"cp-1","member_id":"m1","name":"Rosa Whitaker","roles":["emergency_contact"],"record_ids":[]}]""")
        fun session(on: Boolean) = testSession(featureFlags = TEST_FEATURE_FLAGS + ("care_team" to on))
        VaultSync.refresh(api.service(), vault, session(true))
        assertEquals(listOf("cp-1"), stored<com.dossiermd.data.CareProviderOut>(VaultDatasets.CARE_PROVIDERS).map { it.id })
        VaultSync.refresh(api.service(), vault, session(false))
        assertFalse(vault.hasSnapshot("user-1", FAMILY_ID, VaultDatasets.CARE_PROVIDERS))
    }

    // TWIN: iOS VaultSyncTests.testARosterWithAPersonLiftsTheirRefusal.
    @Test fun aRosterWithAPersonLiftsTheirRefusal() = runBlocking {
        vault.setActiveScope("user-1", FAMILY_ID)
        for (person in listOf("m1", "gone")) vault.refusedPeople.refuse("user-1", FAMILY_ID, person, 404)
        VaultSync.refresh(api.service(), vault, testSession())
        assertEquals(setOf("gone"), vault.refusedPeople.of("user-1", FAMILY_ID).keys)
    }

    @Test fun aLaterChangeReplacesAReadStillUnderWay() {
        vault.setActiveScope("user-1", FAMILY_ID)
        val reads = java.util.concurrent.atomic.AtomicInteger()
        fun list(name: String) = """[{"id":"s","member_id":"m1","kind":"medication","name":"$name"}]"""
        api.onMethodResponse("$base/supplements", "GET") {
            val answer = okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
            if (reads.incrementAndGet() == 1) answer.setBody(list("Before")).setHeadersDelay(1, java.util.concurrent.TimeUnit.SECONDS)
            else answer.setBody(list("After"))
        }
        val repo = api.repository(vault)
        repo.refreshVaultDataset(VaultDatasets.SUPPLEMENTS)
        val until = System.currentTimeMillis() + 5_000
        while (reads.get() == 0 && System.currentTimeMillis() < until) Thread.sleep(10)
        repo.refreshVaultDataset(VaultDatasets.SUPPLEMENTS)
        Thread.sleep(1_500)
        assertEquals(listOf("After"), stored<com.dossiermd.data.SupplementOut>(VaultDatasets.SUPPLEMENTS).map { it.name })
        assertEquals(2, reads.get())
    }

    // TWIN: iOS VaultSyncTests.testThePerPersonCopiesOfSomeoneWhoLeftAreDeleted.
    @Test fun thePerPersonCopiesOfSomeoneWhoLeftAreDeleted() = runBlocking {
        vault.setActiveScope("user-1", FAMILY_ID)
        fun save(dataset: String, json: String) = vault.write("user-1", FAMILY_ID, dataset, json)
        save(VaultDatasets.MEMBERS, """[{"id":"m1"},{"id":"gone"}]""")
        val summary = com.dossiermd.data.offline.SUMMARY_SNAPSHOT_PREFIX
        fun copies(person: String) = listOf(VaultDatasets.hubList(person), VaultDatasets.hubLayout("$person-hub"), VaultDatasets.hubData("$person-hub", "90d"),
            VaultDatasets.hubLayout("$person-old"), VaultDatasets.hubData("$person-old", "30d"), VaultDatasets.hubAccess(person), summary + person)
        for (person in listOf("m1", "gone", "earlier")) {
            for (name in copies(person)) save(name, """{"member_id":"$person"}""")
            save(VaultDatasets.hubList(person), """[{"id":"$person-hub","member_id":"$person"}]""")
        }
        save(VaultDatasets.journalDraft("gone", "2026-12-01"), "{}")
        val noHubs = testSession(featureFlags = TEST_FEATURE_FLAGS + ("condition_hubs" to false))
        // While the saved copies can't be opened, nothing tells whose they are: none is deleted.
        temp.root.walk().first { it.name == VaultDatasets.MEMBERS + ".bin" }.writeText("x")
        VaultSync.refresh(api.service(), vault, noHubs)
        for (name in copies("gone")) assertTrue(name, vault.hasSnapshot("user-1", FAMILY_ID, name))
        VaultSync.refresh(api.service(), vault, noHubs)
        // "earlier" is in neither roster: they left before the last sweep.
        for (name in copies("gone") + copies("earlier")) assertFalse(name, vault.hasSnapshot("user-1", FAMILY_ID, name))
        for (name in copies("m1")) assertTrue(name, vault.hasSnapshot("user-1", FAMILY_ID, name))
        assertTrue(vault.hasSnapshot("user-1", FAMILY_ID, VaultDatasets.journalDraft("gone", "2026-12-01")))
    }

    // TWIN: iOS VaultSyncTests.testADamagedListOfRefusalsKeepsTheRosterJustRead.
    @Test fun aDamagedListOfRefusalsKeepsTheRosterJustRead() = runBlocking {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.refusedPeople.refuse("user-1", FAMILY_ID, "gone", 404)
        temp.root.walkTopDown().first { it.name == "${VaultDatasets.REFUSED_PEOPLE}.bin" }.writeBytes(ByteArray(40))
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }
        VaultSync.refresh(api.service(), vault, testSession())
        assertEquals(listOf("m1", "m2", "m3"), stored<com.dossiermd.data.MemberDto>(VaultDatasets.MEMBERS).map { it.id })
        assertTrue(vault.refusedPeople.of("user-1", FAMILY_ID).isEmpty())
    }

    // TWIN: iOS VaultSyncTests.testAContactChangedDuringASweepKeepsItsNewNumber.
    @Test fun aContactChangedDuringASweepKeepsItsNewNumber() = runBlocking {
        fun contact(phone: String) = """{"id":"cp-1","member_id":"m1","name":"Rosa Whitaker","phone":"$phone","roles":["emergency_contact"],"record_ids":[]}"""
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.CARE_PROVIDERS, "[${contact("555-0123")}]")
        api.onMethodResponse("$base/care-providers", "GET") {
            vault.editRows("user-1", FAMILY_ID, VaultDatasets.CARE_PROVIDERS, "cp-1", gson.fromJson(contact("555-0199"), com.dossiermd.data.CareProviderOut::class.java))
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody("[${contact("555-0123")}]")
        }
        VaultSync.refresh(api.service(), vault, testSession(featureFlags = TEST_FEATURE_FLAGS + ("care_team" to true)))
        assertEquals(listOf("555-0199"), stored<com.dossiermd.data.CareProviderOut>(VaultDatasets.CARE_PROVIDERS).map { it.phone })
    }

    /** A family with [count] records; reading from [failFrom] on fails. */
    private fun recordsApi(count: Int, failFrom: Int = Int.MAX_VALUE): ApiService {
        val live = api.service()
        return object : ApiService by live {
            override suspend fun records(familyId: String, memberId: String?, limit: Int?, offset: Int?): List<com.dossiermd.data.RecordOut> {
                val from = offset ?: 0
                if (from >= failFrom) throw java.io.IOException("Synthetic lost connection")
                return (from until minOf(from + limit!!, count)).map {
                    com.dossiermd.data.RecordOut(id = "r$it", member_id = "m1", record_type = "note", title = "Note $it")
                }
            }
        }
    }

    // TWIN: iOS VaultSyncTests.testEveryPageOfTheRecordsIsSavedOrTheCopySaysItStops.
    @Test fun everyPageOfTheRecordsIsSavedOrTheCopySaysItStops() = runBlocking {
        vault.setActiveScope("user-1", FAMILY_ID)
        suspend fun saved(server: ApiService): Pair<Int, Boolean> {
            runCatching { VaultSync.refreshDataset(server, vault, "user-1", FAMILY_ID, VaultDatasets.RECORDS) }
            val copy = com.google.gson.JsonParser.parseString(vault.read("user-1", FAMILY_ID, VaultDatasets.RECORDS)!!.first).asJsonObject
            return copy["rows"].asJsonArray.size() to copy["complete"].asBoolean
        }
        assertEquals(4_500 to true, saved(recordsApi(4_500)))
        assertEquals("a page that fails keeps the copy before", 4_500 to true, saved(recordsApi(4_600, failFrom = 2_001 - 2)))
        val (rows, complete) = saved(recordsApi(30_000))
        assertFalse(complete)
        assertTrue("$rows", rows in 10_000..12_000)
    }
}
