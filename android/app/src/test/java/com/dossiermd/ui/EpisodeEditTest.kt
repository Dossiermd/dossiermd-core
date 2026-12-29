package com.dossiermd.ui

import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.MeasurementOut
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.time.Instant

/** Typed durations and what an edit sends. TWIN: web lib/episodes.test.ts and iOS
 *  EpisodeEditTests.swift, the same cases. */
class EpisodeEditTest {
    // 23:30:20 on 7 September in Athens, for two hours.
    private val stored = episode("2026-09-07T20:30:20Z", "2026-09-07T22:30:20Z")
        .copy(notes = "Bad", fields = mapOf("supplement_id" to "s1", "aura" to "yes"))

    private fun episode(started: String, ended: String? = null) = EpisodeOut("e", "m", started, ended, "migraine", 5)
    private fun changed(e: EpisodeOut = stored, change: EpisodeDraft.() -> EpisodeDraft) = episodeChanges(e, episodeDraft(e).change())
        .mapValues { (key, value) -> if (key.endsWith("_at") && value != null) Instant.ofEpochMilli(measuredMillis(value as String)).toString() else value }

    @Before fun zone() { DateFormatPrefs.timeZone = "Europe/Athens" }
    @After fun reset() { DateFormatPrefs.timeZone = null }

    @Test fun typed_durations_are_whole_minutes_up_to_thirty_days() {
        assertEquals(20L, episodeMinutes("20", "minutes"))
        assertEquals(372L, episodeMinutes("6,2", "hours"))
        assertEquals(43_200L, episodeMinutes("720", "hours"))
        for ((raw, unit) in listOf("720.1" to "hours", "1000000000000" to "hours", "43201" to "minutes")) {
            assertNull(raw, episodeMinutes(raw, unit))
            assertEquals("Enter 720 hours (30 days) or less.", episodeDurationError(raw, unit))
        }
        for (raw in listOf("0", "0.1", "-5", "1e3", "abc")) {
            assertNull(raw, episodeMinutes(raw, "minutes"))
            assertEquals("Enter a positive duration.", episodeDurationError(raw, "minutes"))
        }
        assertNull(episodeDurationError("", "hours"))
        assertNull(episodeDurationError("20", "minutes"))
    }

    @Test fun a_draft_shows_whole_hours_as_hours_and_anything_else_as_minutes() {
        assertEquals(EpisodeDraft("migraine", "2026-09-07", "23:30", false, "2", "hours", 5, "Bad", true), episodeDraft(stored))
        assertEquals("90" to "minutes", episodeDraft(episode("2026-09-07T20:00:00Z", "2026-09-07T21:30:00Z")).let { it.duration to it.unit })
        assertTrue(episodeDraft(episode("2026-09-07T20:00:00Z")).ongoing)
    }

    @Test fun a_value_put_back_after_a_save_without_an_answer_is_sent_as_it_was() {
        assertEquals(emptyMap<String, Any?>(), episodeResend(stored, emptySet(), emptyMap()))
        assertEquals(mapOf("severity" to 5, "ended_at" to stored.ended_at, "notes" to "New"),
            episodeResend(stored, setOf("severity", "ended_at", "notes"), mapOf("notes" to "New")))
    }

    @Test fun an_edit_sends_only_what_changed() {
        assertEquals(emptyMap<String, Any?>(), changed { this })
        assertEquals(mapOf("severity" to null, "notes" to null), changed { copy(severity = null, notes = " ") })
        assertEquals(emptyMap<String, Any?>(), changed { copy(duration = "120", unit = "minutes") })
        assertEquals(mapOf("kind" to "headache"), changed { copy(kind = "headache") })
        assertEquals(mapOf("ended_at" to "2026-09-07T20:50:20Z"), changed { copy(duration = "20", unit = "minutes") })
        assertEquals(mapOf("started_at" to "2026-09-07T19:00:00Z", "ended_at" to "2026-09-07T21:00:00Z"), changed { copy(time = "22:00") })
        assertEquals(mapOf("ended_at" to null), changed { copy(ongoing = true) })
        assertEquals(mapOf("ended_at" to "2026-09-07T21:00:00Z"),
            changed(episode("2026-09-07T20:00:00Z")) { copy(ongoing = false, duration = "1", unit = "hours") })
    }

    @Test fun an_edit_keeps_the_fields_it_does_not_know() {
        assertEquals(mapOf("fields" to mapOf("supplement_id" to "s1")), changed { copy(aura = false) })
        assertEquals(mapOf("kind" to "flu", "fields" to mapOf("supplement_id" to "s1")), changed { copy(kind = "flu") })
        assertEquals(mapOf("fields" to mapOf("supplement_id" to "s1", "aura" to "yes")),
            changed(stored.copy(fields = mapOf("supplement_id" to "s1"))) { copy(aura = true) })
        assertEquals(mapOf("fields" to null), changed(stored.copy(fields = mapOf("aura" to "yes"))) { copy(aura = false) })
    }

    @Test fun a_cleared_value_reaches_the_server_as_null() {
        val body = Buffer().also { episodePatch(mapOf("notes" to null, "ended_at" to null, "severity" to 3)).writeTo(it) }.readUtf8()
        assertEquals("""{"notes":null,"ended_at":null,"severity":3}""", body)
    }

    @Test fun a_stored_length_longer_than_can_be_typed_stays() {
        val long = episode("2026-01-01T00:00:00Z", "2026-03-02T00:00:00Z")
        assertTrue(keepsEpisodeLength(long, episodeDraft(long)))
        assertFalse(keepsEpisodeLength(long, episodeDraft(long).copy(duration = "721")))
        assertEquals(mapOf("notes" to "x"), changed(long) { copy(notes = "x") })
    }

    @Test fun glucose_is_looked_for_an_hour_around_the_episode_or_to_now() {
        assertEquals(Instant.parse("2026-09-07T19:30:20Z") to Instant.parse("2026-09-07T23:30:20Z"), episodeSurroundings(stored))
        val now = Instant.parse("2026-09-07T20:10:00Z")
        assertEquals(Instant.parse("2026-09-07T19:00:00Z") to now, episodeSurroundings(episode("2026-09-07T20:00:00Z"), now))
    }

    @Test fun a_listed_kind_is_stored_as_its_own_value() {
        assertEquals("ibd_flare", episodeKindValue("ibd flare "))
        assertEquals("cluster_headache", episodeKindValue("Cluster  headache"))
    }

    @Test fun months_show_the_year_where_it_begins_and_speak_every_year() {
        assertEquals(listOf("Dec", "Jan 2027"), listOf("2026-12", "2027-01").map(::episodeMonthLabel))
        assertEquals("May 2026: 0 episodes, Jun 2026: 1 episode", episodeMonthsSpoken(listOf("2026-05" to 0, "2026-06" to 1)))
    }

    @Test fun a_reading_counts_on_the_accounts_day_like_an_episode() {
        fun at(time: String, value: Double) = MeasurementOut(id = time, member_id = "m", metric_type = "heart_rate", unit = "bpm", measured_at = time, value = value)
        val series = listOf(at("2026-06-30T21:30:00Z", 60.0), at("2026-07-01T04:30:00Z", 80.0))
        // 23:30 ahead of UTC, and 00:30 behind it.
        for (zone in listOf("Europe/Berlin", "America/New_York")) {
            DateFormatPrefs.timeZone = zone
            assertEquals(zone, mapOf("2026-06-30" to 60.0, "2026-07-01" to 80.0), dailySeriesMap(series, false))
        }
        DateFormatPrefs.timeZone = "America/Los_Angeles"
        assertEquals(mapOf("2026-06-30" to 70.0), dailySeriesMap(series, false))
    }

    @Test fun metrics_with_too_many_readings_are_named() {
        assertEquals("Steps, HRV (RMSSD) and Mood had too many readings to include in this analysis.", tooManyReadings(listOf("steps", "hrv", "other:mood")))
        assertEquals("Steps had too many readings to include in this analysis.", tooManyReadings(listOf("steps")))
        assertNull(tooManyReadings(emptyList()))
        assertNull(tooManyReadings(null))
    }
}
