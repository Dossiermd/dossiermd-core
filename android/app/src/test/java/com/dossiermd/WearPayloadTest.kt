package com.dossiermd

import com.dossiermd.widget.DosesSnap
import com.dossiermd.widget.ReadinessSnap
import com.dossiermd.widget.WaterSnap
import com.dossiermd.widget.WidgetItem
import com.dossiermd.widget.GLUCOSE_FRESH_MS
import com.dossiermd.widget.WEAR_PAYLOAD_VERSION
import com.dossiermd.widget.WidgetSnapshot
import com.dossiermd.widget.buildWearPayload
import com.dossiermd.widget.emptyWearPayload
import java.time.Instant
import java.time.ZoneOffset
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * What the phone puts on a wrist.
 *
 * **This file used to assert the opposite.** Until 2026-07-30 the payload was a redaction boundary
 * — scores, counts and a clock time, never a title or a label — and the tests here asserted that
 * nothing identifying survived. An explicit product decision replaced that with the design's full
 * complication set, so these tests now pin the NEW contract. Two things are worth knowing if you
 * are reading this after a security review:
 *
 *  - the change was deliberate, not a regression;
 *  - what remains withheld (the readiness headline) and what must still work (the duress wipe) are
 *    asserted below, because those are the parts that were NOT traded away.
 */
class WearPayloadTest {

    private val snapshot = WidgetSnapshot(
        events = listOf(WidgetItem("Oncology follow-up", "12 Jul 2026 · 09:00 · appointment")),
        reminders = listOf(WidgetItem("Sertraline 50mg", "12 Jul 2026 · 09:00 · supplement")),
        measurements = listOf(WidgetItem("Blood glucose", "6.1 mmol/L · 12 Jul 2026")),
        eventsTotal = 1,
        remindersTotal = 3,
        measurementsTotal = 4,
        readiness = ReadinessSnap(62, "moderate", "Sleep was short — take it easy today"),
        doses = DosesSnap(taken = 2, target = 5),
        water = WaterSnap(
            loggedMl = 1200,
            targetMl = 2000,
            display = "1200 ml",
            unit = "2000 ml",
            quickAddMl = 200,
            quickAddLabel = "+200 ml",
        ),
        // Built at 08:00 on 12 Jul, the glucose taken at 07:55 — all of it current at [NOW].
        syncedAt = SYNCED,
        readingsSyncedAt = SYNCED,
        latestReadingAt = TAKEN,
        latestReadingMetric = "blood_glucose",
    )

    private fun payload(snap: WidgetSnapshot = snapshot, nowMs: Long = NOW) = JSONObject(
        buildWearPayload(
            snap,
            nextReminderTime = "09:00",
            latestReading = "6.1 mmol/L",
            nextTitle = "Oncology follow-up",
            metricLabel = "Blood glucose",
            nowMs = nowMs,
            zone = ZoneOffset.UTC,
        ),
    )

    @Test
    fun `labelled detail crosses to the wrist`() {
        // The 2026-07-30 decision: the design's LONG_TEXT and labelled SHORT_TEXT slots need the
        // title and the metric name, so both are sent unconditionally.
        val o = payload()
        assertEquals("Oncology follow-up", o.getString("nextTitle"))
        assertEquals("Blood glucose", o.getString("metricLabel"))
        assertEquals("6.1 mmol/L", o.getString("latestReading"))
    }

    @Test
    fun `the readiness headline is still withheld`() {
        // A score is a number; the headline is a SENTENCE about the user's night. Sentences grow
        // into leaks, and no complication slot needs one — this is the line that did not move.
        val o = payload()
        assertEquals(62, o.getJSONObject("readiness").getInt("score"))
        assertEquals("moderate", o.getJSONObject("readiness").getString("band"))
        assertFalse(o.getJSONObject("readiness").has("headline"))
        assertFalse(
            "the readiness headline must never cross",
            o.toString().contains("take it easy"),
        )
    }

    @Test
    fun `scores, counts and hydration cross`() {
        val o = payload()
        assertEquals(2, o.getJSONObject("doses").getInt("taken"))
        assertEquals(5, o.getJSONObject("doses").getInt("target"))
        assertEquals("09:00", o.getString("nextReminderTime"))
        assertEquals(3, o.getJSONObject("counts").getInt("reminders"))
        // Hydration drives the GOAL_PROGRESS complication: raw ml for the arc, plus the display
        // string the phone already rendered in the family's units.
        assertEquals(1200, o.getJSONObject("water").getInt("loggedMl"))
        assertEquals(2000, o.getJSONObject("water").getInt("targetMl"))
        assertEquals("1200 ml", o.getJSONObject("water").getString("display"))
    }

    @Test
    fun `absent sections are omitted rather than sent as nulls`() {
        // A complication must render EMPTY, not "null" or "" — an omitted key is what produces
        // NoDataComplicationData on the watch.
        val o = JSONObject(buildWearPayload(WidgetSnapshot(), null, null, nowMs = NOW, zone = ZoneOffset.UTC))
        assertFalse(o.has("readiness"))
        assertFalse(o.has("doses"))
        assertFalse(o.has("water"))
        assertFalse(o.has("nextReminderTime"))
        assertFalse(o.has("nextTitle"))
        assertFalse(o.has("latestReading"))
        assertFalse(o.has("metricLabel"))
        assertEquals(0, o.getJSONObject("counts").getInt("events"))
    }

    @Test
    fun `blank strings are treated as absent`() {
        // Dated, so it is the blankness — not the age — that keeps them off the wrist.
        val o = JSONObject(
            buildWearPayload(
                WidgetSnapshot(syncedAt = SYNCED, latestReadingAt = TAKEN),
                "",
                "",
                nextTitle = "  ",
                metricLabel = "",
                nowMs = NOW,
                zone = ZoneOffset.UTC,
            ),
        )
        assertFalse(o.has("nextReminderTime"))
        assertFalse(o.has("latestReading"))
        assertFalse(o.has("metricLabel"))
    }

    @Test
    fun `the duress payload carries nothing but the schema version`() {
        // The guarantee that did NOT change: a duressed phone empties the wrist. `clearWidgets`
        // pushes this, and every complication falls back to no-data.
        val o = JSONObject(emptyWearPayload())
        assertEquals(3, o.getInt("v"))
        assertTrue("duress payload must be empty, got $o", o.length() == 1)
    }

    @Test
    fun aStalePayloadYieldsNoDataRatherThanANumber() {
        // A snapshot built on 1 Jan 2020 — the day's figures, the readings, and a glucose taken
        // that morning. Re-pushed as it stands (a settings toggle, a widget tap captured offline),
        // every one of them would reach the wrist claiming to be current: "2 of 5 doses taken
        // today", a glucose from years ago. An omitted figure is what empties the slot.
        val stale = WidgetSnapshot.parse(
            """{"familyId":"fam-1","syncedAt":1577872800000,"readingsSyncedAt":1577872800000,
            |"latestReadingAt":1577871000000,"latestReadingMetric":"blood_glucose",
            |"measurements":[{"title":"Blood glucose","sub":"6.1 mmol/L · 1 Jan 2020"}],
            |"readiness":{"score":62,"band":"moderate","headline":"x"},
            |"doses":{"taken":2,"target":5},
            |"water":{"loggedMl":1200,"targetMl":2000,"display":"1200 ml","unit":"2000 ml",
            |"quickAddMl":200,"quickAddLabel":"+200 ml"},
            |"nextTime":"09:00","nextTitle":"Oncology follow-up"}""".trimMargin(),
        )

        val o = JSONObject(
            buildWearPayload(
                stale,
                nextReminderTime = "09:00",
                latestReading = "6.1 mmol/L",
                nextTitle = "Oncology follow-up",
                metricLabel = "Blood glucose",
                nowMs = NOW,
                zone = ZoneOffset.UTC,
            ),
        )

        listOf("readiness", "doses", "water", "nextReminderTime", "nextTitle", "latestReading", "metricLabel")
            .forEach { assertFalse("a stale $it must not cross to the wrist, got $o", o.has(it)) }
        assertFalse("nothing crossed, so nothing is dated", o.has("until"))
    }

    @Test
    fun `every figure that crosses carries the instant it stops being true`() {
        // The watch cannot be told again once the phone is offline, so each figure has to arrive
        // knowing when to leave: the day's figures at midnight, the glucose 30 minutes after it
        // was TAKEN (not synced).
        val until = payload().getJSONObject("until")
        val midnight = Instant.parse("2026-07-13T00:00:00Z").toEpochMilli()
        assertEquals(midnight, until.getLong("readiness"))
        assertEquals(midnight, until.getLong("doses"))
        assertEquals(midnight, until.getLong("next"))
        assertEquals(midnight, until.getLong("water"))
        assertEquals(TAKEN + GLUCOSE_FRESH_MS, until.getLong("latestReading"))
    }

    @Test
    fun `a glucose goes stale in minutes while the day's figures stand until midnight`() {
        // Half an hour after the reading was taken: the same snapshot, re-pushed, loses its glucose
        // and keeps everything that describes the day.
        val o = payload(nowMs = TAKEN + GLUCOSE_FRESH_MS)
        assertFalse("a 30-minute-old glucose must not cross, got $o", o.has("latestReading"))
        assertFalse(o.has("metricLabel"))
        assertEquals(62, o.getJSONObject("readiness").getInt("score"))
        assertEquals("09:00", o.getString("nextReminderTime"))
        assertFalse(o.getJSONObject("until").has("latestReading"))

        // …and at midnight the day's figures go too — they described yesterday.
        val nextDay = payload(nowMs = Instant.parse("2026-07-13T00:00:00Z").toEpochMilli())
        listOf("readiness", "doses", "water", "nextReminderTime", "nextTitle")
            .forEach { assertFalse("yesterday's $it must not cross, got $nextDay", nextDay.has(it)) }
    }

    @Test
    fun `the payload announces its schema version`() {
        // The watch ignores a payload it cannot read; bumping this is how an old watch is told to
        // skip fields it has never heard of. v3 dated every figure.
        assertEquals(3, WEAR_PAYLOAD_VERSION)
        assertEquals(3, payload().getInt("v"))
    }

    private companion object {
        /** 12 Jul 2026, 08:00 UTC — when the snapshot was built. */
        val SYNCED = Instant.parse("2026-07-12T08:00:00Z").toEpochMilli()

        /** The glucose at the head of the readings was taken five minutes before that. */
        val TAKEN = Instant.parse("2026-07-12T07:55:00Z").toEpochMilli()

        /** Ten minutes after the build: everything in [snapshot] is still current. */
        val NOW = Instant.parse("2026-07-12T08:10:00Z").toEpochMilli()
    }
    @Test fun legacySnapshotCannotPushARegimenTitleToWear() {
        val legacy = snapshot.copy(safeLabelVersion = 0, nextTitle = "private fixture", nextTime = "09:00")
        val pushed = JSONObject(buildWearPayload(legacy, legacy.nextTime, "6.1 mmol/L", legacy.nextTitle,
            "Blood glucose", NOW, ZoneOffset.UTC))
        assertFalse(pushed.has("nextTitle"))
        assertFalse(pushed.has("nextReminderTime"))
        assertFalse(pushed.toString().contains("private fixture"))
        assertTrue(pushed.has("latestReading")) // paired Wear keeps its deliberate idle-lock exception
    }
}
