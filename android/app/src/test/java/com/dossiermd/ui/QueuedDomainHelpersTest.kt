package com.dossiermd.ui

import com.dossiermd.data.Me
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.theme.Tone
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The thirteen per-kind queue helpers a domain list merges its captured rows with.
 * They are the seam the journal, cycle, newborn, episodes, nutrition,
 * hub and person screens all read, so this pins for each one: the kind string it looks for — which must
 * be a kind [projectQueuedEntries] also knows, or the same write would appear in one surface and
 * not the other — the Create DTO it decodes, the field it filters on, the family scope, and the
 * two-word status vocabulary.
 *
 * Robolectric because the registry's titles reach into the domain screens' own label twins
 * (`activityLabelW`, `newbornEntryLine`, `episodeKindLabel`), which live beside Compose code.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class QueuedDomainHelpersTest {
    private val fid = "fam-1"
    private val otherFamily = "fam-2"
    private val captured = 1_788_851_100_000L
    private val session = Session(Me("user-1", "robert@example.com", "Robert Ellison", units = emptyList()), fid, "m1", featureFlags = TEST_FEATURE_FLAGS, flagResolution = com.dossiermd.data.FlagResolution.RESOLVED)

    private fun write(kind: String, key: String, body: String, family: String = fid, failure: Int? = null) =
        OfflineQueue.PendingWrite(key, kind, family, kind, body, captured, failureStatus = failure)

    /** The same body shape each wrapper in [com.dossiermd.data.DossierMDRepository] sends, for
     *  `m1` and then for the person (or pregnancy) the helper must NOT return. */
    private fun bodies(who: String) = mapOf(
        "journal_entry" to """{"member_id":"$who","entry_date":"2026-09-18","text":"Slept badly","mood":2,"tags":[],"record_ids":[]}""",
        "cycle_log" to """{"member_id":"$who","logged_on":"2026-09-18","flow":"light","symptoms":[]}""",
        "intimacy" to """{"member_id":"$who","logged_on":"2026-09-18","sexual_activity":"protected"}""",
        "newborn_log" to """{"member_id":"$who","kind":"bottle","started_at":"2026-09-18T05:10:00Z","volume_ml":90.0}""",
        "episode" to """{"member_id":"$who","started_at":"2026-09-18T06:30:00Z","kind":"migraine","severity":6}""",
        "checkin" to """{"member_id":"$who","logged_on":"2026-09-18","stress":3,"toggles":{}}""",
        "stand_test" to """{"member_id":"$who","taken_at":"2026-09-18T08:15:00Z","supine_hr":64,"readings":[],"symptoms":[]}""",
        // `dose` is one of the FIVE original queue kinds and was the last without a helper: the
        // person screen's Doses section showed the offline receipt and "No doses logged." at once.
        "dose" to """{"member_id":"$who","name":"Insulin rapid","amount":6.0,"unit":"units","kind":"insulin","taken_at":"2026-09-18T07:40:00Z","source":"manual"}""",
        "food_entry" to """{"member_id":"$who","logged_on":"2026-09-18","meal":"lunch","name":"Lentil soup","quantity":1.0,"serving_unit":"bowl","nutrients":{"calories":320.0}}""",
        "meal_preset_log" to """{"member_id":"$who","logged_on":"2026-09-18","meal":"breakfast"}""",
        "sleep" to """{"member_id":"$who","night_of":"2026-09-17","duration_min":450.0,"source":"manual"}""",
        "workout" to """{"member_id":"$who","performed_on":"2026-09-18","activity_type":"running","status":"completed","started_at":"2026-09-18T07:00:00Z","source":"manual","exercises":[]}""",
    )

    private fun pregnancyLog(pregnancy: String) =
        """{"pregnancy_id":"$pregnancy","kind":"kick_session","started_at":"2026-09-18T20:00:00Z","count":10}"""

    /** One capture of every kind for `m1`, one for `m2`, and one for `m1` in another family. */
    private fun queue(): List<OfflineQueue.PendingWrite> =
        bodies("m1").map { (kind, body) -> write(kind, "$kind-m1", body) } +
            bodies("m2").map { (kind, body) -> write(kind, "$kind-m2", body) } +
            bodies("m1").map { (kind, body) -> write(kind, "$kind-elsewhere", body, family = otherFamily) } +
            listOf(
                write("pregnancy_log", "pregnancy_log-m1", pregnancyLog("preg-1")),
                write("pregnancy_log", "pregnancy_log-m2", pregnancyLog("preg-2")),
                write("pregnancy_log", "pregnancy_log-elsewhere", pregnancyLog("preg-1"), family = otherFamily),
            )

    @Test fun eachHelperReturnsOnlyItsOwnKindForThatPersonInThatFamily() {
        val pending = queue()
        assertEquals(listOf("queued:journal_entry-m1"), queuedJournalEntries(pending, fid, "m1").map { it.id })
        assertEquals("Slept badly", queuedJournalEntries(pending, fid, "m1").single().body.text)
        assertEquals(listOf("queued:cycle_log-m1"), queuedCycleLogs(pending, fid, "m1").map { it.id })
        assertEquals("light", queuedCycleLogs(pending, fid, "m1").single().body.flow)
        assertEquals(listOf("queued:intimacy-m1"), queuedIntimacyLogs(pending, fid, "m1").map { it.id })
        assertEquals("protected", queuedIntimacyLogs(pending, fid, "m1").single().body.sexual_activity)
        assertEquals(listOf("queued:newborn_log-m1"), queuedNewbornLogs(pending, fid, "m1").map { it.id })
        assertEquals("bottle", queuedNewbornLogs(pending, fid, "m1").single().body.kind)
        assertEquals(listOf("queued:episode-m1"), queuedEpisodes(pending, fid, "m1").map { it.id })
        assertEquals("migraine", queuedEpisodes(pending, fid, "m1").single().body.kind)
        assertEquals(listOf("queued:checkin-m1"), queuedCheckins(pending, fid, "m1").map { it.id })
        assertEquals(3, queuedCheckins(pending, fid, "m1").single().body.stress)
        assertEquals(listOf("queued:stand_test-m1"), queuedStandTests(pending, fid, "m1").map { it.id })
        assertEquals(64, queuedStandTests(pending, fid, "m1").single().body.supine_hr)
        assertEquals(listOf("queued:dose-m1"), queuedDoses(pending, fid, "m1").map { it.id })
        assertEquals("Insulin rapid", queuedDoses(pending, fid, "m1").single().body.name)
        assertEquals(6.0, queuedDoses(pending, fid, "m1").single().body.amount!!, 0.0)
        assertEquals(listOf("queued:food_entry-m1"), queuedFoodEntries(pending, fid, "m1").map { it.id })
        assertEquals("Lentil soup", queuedFoodEntries(pending, fid, "m1").single().body.name)
        assertEquals(listOf("queued:meal_preset_log-m1"), queuedMealPresetLogs(pending, fid, "m1").map { it.id })
        assertEquals("breakfast", queuedMealPresetLogs(pending, fid, "m1").single().body.meal)
        assertEquals(listOf("queued:sleep-m1"), queuedSleepEntries(pending, fid, "m1").map { it.id })
        assertEquals("2026-09-17", queuedSleepEntries(pending, fid, "m1").single().body.night_of)
        assertEquals(listOf("queued:workout-m1"), queuedWorkouts(pending, fid, "m1").map { it.id })
        assertEquals("running", queuedWorkouts(pending, fid, "m1").single().body.activity_type)
        assertEquals(listOf("queued:pregnancy_log-m1"), queuedPregnancyLogs(pending, fid, "preg-1").map { it.id })
        assertEquals(10, queuedPregnancyLogs(pending, fid, "preg-1").single().body.count)
        // Capture metadata survives the decode: a row renders at the moment it was taken.
        assertEquals(captured, queuedJournalEntries(pending, fid, "m1").single().capturedAtEpochMs)
    }

    @Test fun anotherPersonAndAnotherFamilyAreNeverReturned() {
        val pending = queue()
        assertEquals(listOf("queued:journal_entry-m2"), queuedJournalEntries(pending, fid, "m2").map { it.id })
        assertTrue(queuedJournalEntries(pending, fid, "nobody").isEmpty())
        // The other unit's captures share one durable queue, so the family scope is what keeps
        // them out of this unit's list — and reachable from their own.
        assertEquals(listOf("queued:cycle_log-elsewhere"), queuedCycleLogs(pending, otherFamily, "m1").map { it.id })
        assertTrue(queuedWorkouts(pending, "fam-3", "m1").isEmpty())
    }

    @Test fun pregnancyLogsAreFilteredByPregnancyNotByPerson() {
        val pending = queue()
        assertEquals(listOf("queued:pregnancy_log-m2"), queuedPregnancyLogs(pending, fid, "preg-2").map { it.id })
        // The body carries no member, so a member id must match nothing rather than everything.
        assertTrue(queuedPregnancyLogs(pending, fid, "m1").isEmpty())
    }

    @Test fun everyHelperKindIsAKindTheAllEntriesFeedAlsoProjects() {
        // A helper looking for a kind the registry does not know would show a captured row on its
        // own screen and count it as "undisplayed" in the feed — the same write, two truths.
        val kinds = bodies("m1") + mapOf("pregnancy_log" to pregnancyLog("preg-1"))
        assertEquals(13, kinds.size)
        for ((kind, body) in kinds) {
            val projected = projectQueuedEntries(listOf(write(kind, "$kind-1", body)), session, emptyMap())
            assertEquals("$kind was not projected", 1, projected.entries.size)
            assertEquals("$kind counted as undisplayed", 0, projected.undisplayed)
        }
    }

    @Test fun statusVocabularyMatchesTheFeedsWords() {
        val body = bodies("m1").getValue("episode")
        val queued = queuedEpisodes(listOf(write("episode", "waiting", body)), fid, "m1").single()
        assertEquals("Queued", queued.statusLabel)
        assertEquals(Tone.OCHRE, queued.tone)
        val refused = queuedEpisodes(listOf(write("episode", "refused", body, failure = 422)), fid, "m1").single()
        assertEquals("Needs review", refused.statusLabel)
        assertEquals(Tone.CLAY, refused.tone)
        assertEquals(422, refused.failureStatus)
        assertEquals("queued:refused", refused.id)
    }

    @Test fun anUndecodableBodyIsSkippedRatherThanFailingTheWholeList() {
        val pending = listOf(
            write("journal_entry", "null-body", "null"),
            write("journal_entry", "empty-body", ""),
            write("journal_entry", "not-json", "<html>"),
            write("journal_entry", "good", bodies("m1").getValue("journal_entry")),
        )
        assertEquals(listOf("queued:good"), queuedJournalEntries(pending, fid, "m1").map { it.id })
    }
}
