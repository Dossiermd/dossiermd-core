package com.dossiermd.ui

import com.dossiermd.data.Me
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.OfflineQueue
import org.junit.Assert.*
import org.junit.Test
import java.time.Instant
import java.time.ZoneId

class EntryFeedStateTest {
    private val captured = "2026-09-07T23:45:00Z"
    private fun session(flags: Map<String, Boolean> = TEST_FEATURE_FLAGS) =
        Session(Me("user", "me@example.com", "Me", units = emptyList()), "family", "member", flags, flagResolution = com.dossiermd.data.FlagResolution.RESOLVED)
    private fun queued(kind: String, body: String, key: String = kind,
        family: String = "family", path: String = kind, failureStatus: Int? = null) = OfflineQueue.PendingWrite(
        key, kind, family, path, body, Instant.parse(captured).toEpochMilli(), failureStatus)
    private fun entry(id: String, date: String = "2026-09-07", scope: String = id.substringBefore(":")) =
        FeedEntry(id, "member", date, id, null, "", "", scope = scope)

    @Test fun `timed records use display timezone while date only records retain their day`() {
        val zone = ZoneId.of("Pacific/Auckland")
        assertEquals("2026-09-08", feedDay(captured, zone))
        assertEquals("2026-09-07", feedDay("2026-09-07", zone))
        assertEquals("2026-09-07", feedDay("2026-09-07T23:45:00", zone))
        assertEquals(Instant.parse("2026-09-07T11:45:00Z"), feedInstant("2026-09-07T23:45:00", zone))
        val rows = listOf(entry("day", "2026-09-08"), entry("early", captured),
            entry("late", "2026-09-08T01:00:00Z"), entry("old", "2026-09-07"))
        assertEquals(listOf("late", "early", "day", "old"), sortFeedEntries(rows, zone).map { it.id })
    }

    @Test fun `only failed sources retain old rows and successful deletions stay removed`() {
        val old = EntryFeed(listOf(entry("measurement:old"), entry("sleep:deleted"),
            entry("journal:old", scope = "journal:member"), entry("workout:old", scope = "workout:member")), emptyList())
        val next = EntryFeed(listOf(entry("measurement:new")), listOf("Measurements"),
            setOf("measurement", "people"))
        val merged = retainFailedFeed(old, next)
        assertEquals(setOf("measurement:old", "measurement:new", "journal:old", "workout:old"),
            merged.entries.map { it.id }.toSet())
        assertEquals(3, merged.retained)
        assertEquals(next, retainFailedFeed(null, next))
        assertTrue(retainFailedFeed(old, EntryFeed(emptyList(), emptyList())).entries.isEmpty())
    }

    @Test fun `failed doses retain regimen metadata while successful empty doses clear it`() {
        val regimen = SupplementOut("regimen", "member", name = "Vitamin D")
        val old = EntryFeed(listOf(entry("dose:one")), emptyList(), regimens = mapOf(regimen.id to regimen))
        assertEquals(old.regimens, retainFailedFeed(old,
            EntryFeed(emptyList(), listOf("Doses"), setOf("dose"))).regimens)
        assertTrue(retainFailedFeed(old, EntryFeed(emptyList(), emptyList())).regimens.isEmpty())
    }

    @Test fun `queue uses capture time only when body omits timestamp and keeps date only sleep`() {
        val pending = listOf(
            queued("measurement", """{"member_id":"member","metric_type":"weight","value":71.2,"unit":"kg","source":"manual"}"""),
            queued("dose", """{"member_id":"member","name":"Example","taken_at":"2026-09-06T09:15:00Z"}"""),
            queued("sleep", """{"member_id":"member","night_of":"2026-09-06","duration_min":420}"""))
        val result = projectQueuedEntries(pending, session(), emptyMap())
        assertEquals(0, result.undisplayed)
        assertEquals(listOf(captured, "2026-09-06T09:15:00Z", "2026-09-06"), result.entries.map { it.date })
        assertTrue(result.entries.all { it.queued && it.id.startsWith("queued:") && it.route.isEmpty() })
        assertEquals("member", result.entries.first().memberId)
        assertTrue(result.entries.first().title.contains("71.2"))
        // The create body declares "manual", which is what the server records for it too.
        assertEquals("Manual", result.entries[1].provenance)
    }

    @Test fun `projection respects active family and disabled or personally hidden domains`() {
        val body = """{"member_id":"member","metric_type":"weight","value":71.2}"""
        val pending = listOf(queued("measurement", body, family = "other"),
            queued("measurement", body, key = "local"),
            queued("sleep", """{"member_id":"member","night_of":"2026-09-06"}"""))
        val operatorOff = session(mapOf("measurements" to false, "sleep" to false))
        assertEquals(PendingFeedProjection(emptyList(), 0), projectQueuedEntries(pending, operatorOff, emptyMap()))
        val hidden = session().let { it.copy(me = it.me.copy(hidden_features = listOf("measurements", "sleep"))) }
        assertTrue(projectQueuedEntries(pending, hidden, emptyMap()).entries.isEmpty())
        assertEquals(2, projectQueuedEntries(pending, session(), emptyMap()).entries.size)
    }

    @Test fun `missing resolved flags do not display queued domains`() {
        val pending = listOf(
            queued("measurement", """{"member_id":"member","metric_type":"weight","value":71.2}"""),
            queued("sleep", """{"member_id":"member","night_of":"2026-09-06"}"""),
        )
        assertEquals(PendingFeedProjection(emptyList(), 0),
            projectQueuedEntries(pending, session(emptyMap()), emptyMap()))
    }

    @Test fun `regimen projection gates medication and supplement metadata independently`() {
        val med = SupplementOut("med", "member", kind = "medication", name = "Medicine")
        val supp = SupplementOut("supp", "member", name = "Vitamin")
        fun intake(id: String) = queued("supplement_intake",
            """{"taken_on":"2026-09-06","taken_at":"09:00:00","dose":"1 tablet"}""",
            key = id, path = "supplements/$id/log")
        val pending = listOf(intake("med"), intake("supp"), intake("unknown"))
        val map = mapOf("med" to med, "supp" to supp)
        val enabled = projectQueuedEntries(pending, session(TEST_FEATURE_FLAGS + ("medications" to false)), map)
        assertEquals(listOf("queued:supp"), enabled.entries.map { it.id })
        assertEquals("2026-09-06T09:00:00", enabled.entries.single().date)
        assertEquals("member", enabled.entries.single().memberId)
        val all = projectQueuedEntries(pending, session(), map)
        assertEquals(3, all.entries.size)
        assertEquals("", all.entries.last().memberId)
    }

    @Test fun `a queued dose without visible regimen metadata withholds its private amount`() {
        val pending = listOf(queued("supplement_intake", """{"taken_on":"2026-09-07","dose":"7.5 mg"}""",
            path = "supplements/private/log"))
        assertEquals("Dose taken", projectQueuedEntries(pending, session(), emptyMap()).entries.single().title)
        val visible = SupplementOut("private", "member", name = "Own medicine")
        assertEquals("Own medicine 7.5 mg taken",
            projectQueuedEntries(pending, session(), mapOf(visible.id to visible)).entries.single().title)
        val skipped = listOf(queued("supplement_intake", """{"taken_on":"2026-09-07","status":"skipped"}""",
            path = "supplements/private/log"))
        assertEquals("Own medicine skipped",
            projectQueuedEntries(skipped, session(), mapOf(visible.id to visible)).entries.single().title)
    }

    /**
     * The FIFTH silent-drop funnel, and the reason it was the worst one.
     *
     * A refused medication dose reaches `kind.project(...)`, whose supplement_intake projector
     * returns null when the domain is hidden — a path the flag gate above never covers, because
     * that kind's flag lambda is an OR. So the row was dropped silently and uncounted, and nothing
     * anywhere in the app could clear it: the refusal notification named a control that existed
     * nowhere for it.
     *
     * The aggravating factor is worse than the base case: `regimens` comes from the feed read, so a
     * FAILED or offline feed collapses `hidden` to "either domain off", dropping EVERY refused dose.
     */
    @Test fun `a refused dose in a hidden domain is reachable instead of silently dropped`() {
        val med = SupplementOut("med", "member", kind = "medication", name = "Medicine")
        val refused = queued(
            "supplement_intake",
            """{"taken_on":"2026-09-06","taken_at":"09:00:00","dose":"1 tablet"}""",
            key = "med", path = "supplements/med/log", failureStatus = 422,
        )
        val hiddenMeds = session(TEST_FEATURE_FLAGS + ("medications" to false))

        val projected = projectQueuedEntries(listOf(refused), hiddenMeds, mapOf("med" to med))

        // No row — there is nothing to draw in a domain the user switched off…
        assertTrue(projected.entries.isEmpty())
        // …but the key is reachable, so All-entries can offer Retry / Discard.
        assertEquals(listOf("med"), projected.undisplayedRefused.map { it.idempotencyKey })
        assertEquals(422, projected.undisplayedRefused.single().failureStatus)
        // And it is NOT added to the count Home renders as "remains queued for syncing": the
        // server has refused it, so that promise would be false.
        assertEquals(0, projected.undisplayed)
    }

    /** The same entry UNREFUSED stays entirely silent — hiding a domain must still declutter. */
    @Test fun `an unrefused dose in a hidden domain is neither drawn nor counted`() {
        val med = SupplementOut("med", "member", kind = "medication", name = "Medicine")
        val waiting = queued(
            "supplement_intake",
            """{"taken_on":"2026-09-06","taken_at":"09:00:00","dose":"1 tablet"}""",
            key = "med", path = "supplements/med/log",
        )
        val projected =
            projectQueuedEntries(listOf(waiting), session(TEST_FEATURE_FLAGS + ("medications" to false)), mapOf("med" to med))
        assertEquals(PendingFeedProjection(emptyList(), 0), projected)
    }

    @Test fun `malformed queued timestamps are undisplayed instead of assigned a fabricated day`() {
        val pending = listOf(
            queued("measurement", """{"member_id":"member","metric_type":"weight","value":71.2,"measured_at":"bad-date"}"""),
            queued("dose", """{"member_id":"member","name":"Example","taken_at":"not-an-instant"}"""),
            queued("supplement_intake", """{"taken_at":"09:00:00"}""", path = "supplements/unknown/log"))
        val result = projectQueuedEntries(pending, session(), emptyMap())
        assertTrue(result.entries.isEmpty())
        assertEquals(3, result.undisplayed)
        assertEquals(3, pending.size)
    }

    @Test fun `malformed enabled bodies are counted without mutating durable queue or hiding valid rows`() {
        val pending = listOf(queued("measurement", "{", key = "broken"),
            queued("measurement", """{"member_id":"member"}""", key = "missing"),
            queued("sleep", """{"member_id":"member","night_of":"invalid"}""", key = "date"),
            queued("supplement_intake", "{}", path = "wrong/path"),
            queued("dose", """{"member_id":"member","name":"Example"}""", key = "valid"))
        val before = pending.toList()
        val projected = projectQueuedEntries(pending, session(), emptyMap())
        assertEquals(4, projected.undisplayed)
        assertEquals(listOf("queued:valid"), projected.entries.map { it.id })
        assertEquals(captured, projected.entries.single().date)
        assertEquals(before, pending)
    }
}
