package com.dossiermd

import com.dossiermd.widget.DosesSnap
import com.dossiermd.widget.GLUCOSE_FRESH_MS
import com.dossiermd.widget.MedSnap
import com.dossiermd.widget.ReadinessSnap
import com.dossiermd.widget.VitalSnap
import com.dossiermd.widget.WaterSnap
import com.dossiermd.widget.WearDeadlines
import com.dossiermd.widget.WidgetFreshness
import com.dossiermd.widget.WidgetItem
import com.dossiermd.widget.WidgetMode
import com.dossiermd.widget.WidgetSnapshot
import com.dossiermd.widget.canWriteFromWidget
import com.dossiermd.widget.appLockDueAt
import com.dossiermd.widget.hostIsKeyguard
import com.dossiermd.widget.nextWidgetDeadline
import com.dossiermd.widget.redactedCount
import com.dossiermd.widget.wearDeadlines
import com.dossiermd.widget.widgetFreshness
import com.dossiermd.widget.widgetMode
import com.dossiermd.widget.withDoseLogged
import java.time.Instant
import java.time.ZoneId
import java.time.ZoneOffset
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The widget's disclosure rules and snapshot schema.
 *
 * Widget *rendering* is device-only, but everything that decides HOW MUCH a widget reveals is
 * pure and lives in `widget/WidgetData.kt` — so the part that could leak health data onto a
 * locked phone is covered here, without a device. The snapshot is also the Wear contract, so its
 * round-trip is pinned too.
 */
class WidgetDataTest {

    // Twin: ios/DossierMDTests/WidgetDataTests.swift.
    @Test
    fun `a background timeout hides lock-screen widgets and refuses taps even with live tokens`() {
        val backgrounded = 1_000_000L
        for (minutes in listOf(0, 1, 5, 15)) {
            val due = appLockDueAt(backgrounded, minutes)
            assertEquals(backgrounded + minutes * 60_000L, due)
            for (now in listOf(due, due + 1)) {
                assertEquals(WidgetMode.LOCKED, widgetMode(true, true, true, true, due, now))
                assertEquals("the home screen keeps the last values", WidgetMode.FULL, widgetMode(true, true, false, true, due, now, pinLock = false))
                assertFalse(canWriteFromWidget(true, true, due, now))
            }
        }
    }

    @Test
    fun `an armed session inside its timeout remains usable`() {
        val due = appLockDueAt(1_000_000L, 1)
        assertEquals(WidgetMode.FULL, widgetMode(true, true, false, true, due, due - 1))
        assertTrue(canWriteFromWidget(true, true, due, due - 1))
        assertEquals(WidgetMode.FULL, widgetMode(false, true, false, true, due, due))
        assertTrue(canWriteFromWidget(false, true, due, due))
    }

    @Test
    fun `the next render includes the lock deadline without any health data`() {
        assertEquals(1_060_000L, nextWidgetDeadline(WidgetSnapshot(), 1_000_000, ZoneOffset.UTC, 1_060_000))
        assertNull(nextWidgetDeadline(WidgetSnapshot(), 1_060_000, ZoneOffset.UTC, 1_060_000))
    }

    // --- disclosure decision -----------------------------------------------------------

    @Test
    fun `a shut app lock hides everything on the lock screen and a PIN lock on the home screen too`() {
        for (detail in listOf(true, false)) {
            assertEquals(
                WidgetMode.FULL,
                widgetMode(lockArmed = true, hasSession = false, onKeyguard = false, lockScreenDetail = detail, pinLock = false),
            )
            // Values that went blank at the duress PIN would give the decoy away.
            assertEquals(
                WidgetMode.LOCKED,
                widgetMode(lockArmed = true, hasSession = false, onKeyguard = false, lockScreenDetail = detail, pinLock = true),
            )
        }
        // Not even a count.
        assertEquals(
            WidgetMode.LOCKED,
            widgetMode(lockArmed = true, hasSession = false, onKeyguard = true, lockScreenDetail = false),
        )
        assertEquals(
            WidgetMode.LOCKED,
            widgetMode(lockArmed = true, hasSession = false, onKeyguard = true, lockScreenDetail = true),
        )
    }

    @Test
    fun `an armed but unlocked app shows normally`() {
        // The user unlocked this session — the lock is armed but not currently shut.
        assertEquals(
            WidgetMode.FULL,
            widgetMode(lockArmed = true, hasSession = true, onKeyguard = false, lockScreenDetail = false),
        )
    }

    @Test
    fun `no lock armed means no gating`() {
        // Someone who chose not to lock the app must not be locked out of their own widget.
        assertEquals(
            WidgetMode.FULL,
            widgetMode(lockArmed = false, hasSession = false, onKeyguard = false, lockScreenDetail = false),
        )
    }

    @Test
    fun `lock screen redacts by default`() {
        assertEquals(
            WidgetMode.REDACTED,
            widgetMode(lockArmed = false, hasSession = true, onKeyguard = true, lockScreenDetail = false),
        )
    }

    @Test
    fun `lock screen shows detail only when the user opted in`() {
        assertEquals(
            WidgetMode.FULL,
            widgetMode(lockArmed = false, hasSession = true, onKeyguard = true, lockScreenDetail = true),
        )
    }

    @Test
    fun `opting in to lock-screen detail never defeats the app lock`() {
        // Regression guard: the opt-in is about the keyguard, not about the app lock. If these
        // two were checked in the wrong order, a duressed/locked phone would show real data.
        assertEquals(
            WidgetMode.LOCKED,
            widgetMode(lockArmed = true, hasSession = false, onKeyguard = true, lockScreenDetail = true),
        )
    }

    @Test
    fun `an unknown host counts as the lock screen`() {
        val home = android.appwidget.AppWidgetProviderInfo.WIDGET_CATEGORY_HOME_SCREEN
        val keyguard = android.appwidget.AppWidgetProviderInfo.WIDGET_CATEGORY_KEYGUARD
        assertFalse(hostIsKeyguard(home))
        for (category in listOf(0, keyguard, home or keyguard)) assertTrue("$category", hostIsKeyguard(category))
    }

    // --- the WRITE half of the same policy ----------------------

    @Test
    fun `a widget tap writes only on the far side of an unlock`() {
        // A live session IS the proof the lock was passed: under an app lock the tokens exist
        // only in memory, so hasSession cannot be true while locked. All four combinations,
        // because the shipped bug was an inversion, not an omission — `hasSession && !lockArmed`
        // can never both hold for a lock user, so every widget quick-log was dead for the life
        // of the install while widgetMode happily drew the tappable rows.
        assertTrue(canWriteFromWidget(lockArmed = true, hasSession = true))
        assertTrue(canWriteFromWidget(lockArmed = false, hasSession = true))
        assertFalse(canWriteFromWidget(lockArmed = true, hasSession = false))
        assertFalse(canWriteFromWidget(lockArmed = false, hasSession = false))
    }

    @Test
    fun `a hidden lock-screen widget never writes and a visible one does`() {
        // On the lock screen the two policies read as one sentence, so pin them as one: whenever
        // the widget is LOCKED it must not write, and whenever it renders anything a tap must land.
        for (lockArmed in listOf(true, false)) {
            for (hasSession in listOf(true, false)) {
                val mode = widgetMode(lockArmed, hasSession, onKeyguard = true, lockScreenDetail = true)
                val writes = canWriteFromWidget(lockArmed, hasSession)
                if (mode == WidgetMode.LOCKED) {
                    assertFalse("LOCKED must not write (armed=$lockArmed session=$hasSession)", writes)
                } else {
                    assertEquals(
                        "a rendered widget's tap must land (armed=$lockArmed session=$hasSession)",
                        hasSession, writes,
                    )
                }
            }
        }
    }

    // --- redacted phrasing ---------------------------------------------------------------

    @Test
    fun `redacted counts pluralise`() {
        assertEquals("1 reminder due", redactedCount(1, "reminder", "reminders", "due"))
        assertEquals("3 reminders due", redactedCount(3, "reminder", "reminders", "due"))
        assertEquals("0 readings logged", redactedCount(0, "reading", "readings", "logged"))
    }

    // --- snapshot schema -------------------------------------------------------------------

    private fun sample() = WidgetSnapshot(
        events = listOf(WidgetItem("GP appointment", "Thu · 14:30")),
        reminders = listOf(WidgetItem("Sertraline 50mg", "Today · 09:00")),
        measurements = listOf(WidgetItem("Weight", "82.4 kg · Today")),
        eventsTotal = 1,
        remindersTotal = 9,
        measurementsTotal = 4,
        readiness = ReadinessSnap(72, "ready", "Ready — a normal day for you"),
        doses = DosesSnap(taken = 1, target = 3),
    )

    @Test
    fun `snapshot round-trips`() {
        val out = WidgetSnapshot.parse(sample().toJson())
        assertEquals(sample(), out)
    }

    @Test
    fun `totals survive the row cap`() {
        // The lists are capped at what a widget draws; the redacted count must report the TRUE
        // number or "6 reminders due" would be a lie when there are nine.
        val out = WidgetSnapshot.parse(sample().toJson())
        assertEquals(1, out.reminders.size)
        assertEquals(9, out.remindersTotal)
    }

    @Test
    fun `absent readiness and doses stay null rather than becoming zero`() {
        // A zeroed readiness would render as a real score of 0 — "take it easy" — which is worse
        // than showing nothing.
        val out = WidgetSnapshot.parse(WidgetSnapshot(events = listOf(WidgetItem("a", "b"))).toJson())
        assertNull(out.readiness)
        assertNull(out.doses)
    }

    @Test
    fun `parsing never throws`() {
        // A crashing widget leaves a permanent error tile on the home screen.
        for (bad in listOf(null, "", "   ", "not json", "[]", "{\"events\":\"nope\"}", "{")) {
            val out = WidgetSnapshot.parse(bad)
            assertTrue("input=$bad", out.events.isEmpty() && out.readiness == null)
        }
    }

    @Test
    fun `a snapshot written before counts existed falls back to list length`() {
        // Forward-compat with a blob cached by the previous app version.
        val legacy = """{"events":[{"title":"a","sub":"b"}],"reminders":[],"measurements":[]}"""
        val out = WidgetSnapshot.parse(legacy)
        assertEquals(1, out.eventsTotal)
        assertEquals(0, out.remindersTotal)
    }

    @Test
    fun `readiness survives the trip with its score intact`() {
        // The Wear complication renders this number directly, so it must not be stringified.
        val out = WidgetSnapshot.parse(sample().toJson())
        assertEquals(72, out.readiness?.score)
        assertEquals("ready", out.readiness?.band)
        assertEquals(1, out.doses?.taken)
        assertEquals(3, out.doses?.target)
    }

    // --- the richer surfaces (agenda / water / meds / vitals) -----------------------------

    private fun rich() = WidgetSnapshot(
        events = listOf(WidgetItem("GP appointment", "Thu · 14:30", time = "14:30", tone = "primary")),
        eventsTotal = 1,
        agenda = listOf(
            WidgetItem("Metformin 500 mg", "supplement", time = "08:00", tone = "plum", mark = "✓", done = true),
            WidgetItem("Dr. Rowe", "appointment", time = "10:30", tone = "primary", mark = "49m"),
        ),
        water = WaterSnap(
            loggedMl = 1200,
            targetMl = 2000,
            display = "1200 ml",
            unit = "2000 ml",
            quickAddMl = 200,
            quickAddLabel = "+200 ml",
        ),
        meds = listOf(
            MedSnap(id = "s1", time = "08:00", name = "Metformin", taken = true, dosesToday = 1, perDay = 1),
            MedSnap(id = "s2", time = "20:00", name = "Lisinopril", taken = false, dosesToday = 0, perDay = 1),
            // No daily target (weekly / as needed): the null has to survive, or a local count would
            // put a weekly dose into the daily tally.
            MedSnap(id = "s3", time = "", name = "Vitamin D", taken = false, dosesToday = 0),
        ),
        vitals = listOf(
            VitalSnap(
                key = "blood_pressure",
                label = "BLOOD PRESSURE",
                value = "122/78",
                unit = "mmHg",
                delta = "▼ 4",
                deltaTone = "sage",
                status = "IN RANGE",
                tone = "ochre",
                series = listOf(132.0, 128.0, 126.0, 122.0),
                bandLow = 110.0,
                bandHigh = 130.0,
                target = null,
                latest = 122.0,
            ),
            // A metric we deliberately do NOT band — the nulls have to survive as nulls, or the
            // sparkline would draw a reference band that does not exist.
            VitalSnap(
                key = "hrv",
                label = "HRV",
                value = "48",
                unit = "ms",
                delta = "▲ 3",
                deltaTone = "sage",
                status = "",
                tone = "primary",
                series = listOf(44.0, 46.0, 48.0),
            ),
        ),
        adherence = listOf(0.5),
        adherencePct = 82,
        familyId = "fam-1",
        memberId = "mem-1",
        zone = "Europe/London",
    )

    @Test
    fun `the richer snapshot round-trips`() {
        assertEquals(rich(), WidgetSnapshot.parse(rich().toJson()))
    }

    @Test
    fun `an unbanded metric keeps null bounds through the round trip`() {
        val hrv = WidgetSnapshot.parse(rich().toJson()).vitals.first { it.key == "hrv" }
        assertNull("a band must not be invented for HRV", hrv.bandLow)
        assertNull(hrv.bandHigh)
        assertNull(hrv.target)
    }

    @Test
    fun `quick-action targets survive so a tap knows what to write`() {
        // The widget process has no session; the family and member it writes for ride in the
        // snapshot. Lose them and every quick-log tap silently no-ops.
        val out = WidgetSnapshot.parse(rich().toJson())
        assertEquals("fam-1", out.familyId)
        assertEquals("mem-1", out.memberId)
        assertEquals("s2", out.meds.first { !it.taken }.id)
        assertEquals(200, out.water?.quickAddMl)
    }

    @Test
    fun `a snapshot written before the redesign still parses`() {
        // The cached blob outlives an app update, so the first render after upgrading reads a
        // snapshot with none of these keys. It must degrade to "nothing to show", not throw.
        val legacy = """{"events":[{"title":"a","sub":"b"}],"reminders":[],"measurements":[],
            |"counts":{"events":1,"reminders":0,"measurements":0}}""".trimMargin()
        val out = WidgetSnapshot.parse(legacy)
        assertEquals(1, out.eventsTotal)
        assertTrue(out.agenda.isEmpty())
        assertTrue(out.vitals.isEmpty())
        assertTrue(out.meds.isEmpty())
        assertNull(out.water)
        assertNull(out.adherencePct)
        assertEquals("", out.familyId)
    }

    @Test
    fun `the next item rides the snapshot so a fast refresh can reproduce it`() {
        // The FAST refresh path (new readings from a CGM / Health Connect / the realtime event)
        // patches only the measurement slices and does NOT refetch the event list. Before these
        // two fields existed, every such push sent nextReminderTime=null and the watch's next-item
        // complication blanked — at CGM cadence, every few minutes. Regression guard.
        val builtAt = Instant.parse("2026-09-23T08:00:00Z").toEpochMilli()
        val snap = rich().copy(nextTime = "10:30", nextTitle = "Dr. Rowe · Cardiology", syncedAt = builtAt)
        val out = WidgetSnapshot.parse(snap.toJson())
        assertEquals("10:30", out.nextTime)
        assertEquals("Dr. Rowe · Cardiology", out.nextTitle)

        // …and the payload built from a snapshot alone carries them, with no event list in hand.
        val payload = org.json.JSONObject(
            com.dossiermd.widget.buildWearPayload(
                snapshot = out,
                nextReminderTime = out.nextTime.ifBlank { null },
                latestReading = null,
                nextTitle = out.nextTitle.ifBlank { null },
                nowMs = builtAt + 60_000,
                zone = ZoneOffset.UTC,
            ),
        )
        assertEquals("10:30", payload.getString("nextReminderTime"))
        assertEquals("Dr. Rowe · Cardiology", payload.getString("nextTitle"))
    }

    // --- freshness ----------------------------------------------

    @Test
    fun theSnapshotCarriesItsSyncTime() {
        // The snapshot outlives the network: when the phone cannot reach DossierMD the background
        // refresh stops, and the cached blob is re-rendered and re-pushed as it stands. Without
        // the stamps, nothing downstream can tell a figure fetched a minute ago from one fetched
        // yesterday — which is how the wrist came to assert an hours-old glucose as current.
        val json = """{"familyId":"fam-1","syncedAt":1758614400000,"readingsSyncedAt":1758618000000,
            |"latestReadingAt":1758617400000,"latestReadingMetric":"blood_glucose"}""".trimMargin()

        val parsed = WidgetSnapshot.parse(json)
        val out = org.json.JSONObject(parsed.toJson())

        assertEquals("when the day's figures were fetched", 1758614400000, out.optLong("syncedAt"))
        assertEquals("when the readings were fetched", 1758618000000, out.optLong("readingsSyncedAt"))
        assertEquals("when the latest reading was TAKEN", 1758617400000, out.optLong("latestReadingAt"))
        assertEquals("and what it measured", "blood_glucose", out.optString("latestReadingMetric"))
        assertEquals(parsed, WidgetSnapshot.parse(parsed.toJson()))
        // A blob cached before the stamps existed reads as "age unknown", never as "just now".
        val legacy = WidgetSnapshot.parse("""{"familyId":"fam-1"}""")
        assertEquals(0L, legacy.syncedAt)
        assertEquals(0L, legacy.readingsSyncedAt)
        assertEquals(0L, legacy.latestReadingAt)
    }

    @Test
    fun `the day's figures stand until midnight of the day they were built, in that day's zone`() {
        // Built at 22:30 UTC on 23 Sep. In London (BST) that is 23:30 the same day, so the figures
        // go at London's midnight — 23:00 UTC. In Auckland it is already 10:30 on the 24th, so they
        // stand until Auckland's midnight at the END of the 24th. The zone is the one `today()`
        // built them in; any other would expire them against a different day's midnight.
        val built = Instant.parse("2026-09-23T22:30:00Z").toEpochMilli()
        val snap = WidgetSnapshot(syncedAt = built, readingsSyncedAt = built)

        val london = wearDeadlines(snap, ZoneId.of("Europe/London"))
        val londonMidnight = Instant.parse("2026-09-23T23:00:00Z").toEpochMilli()
        assertEquals(londonMidnight, london.readiness)
        assertEquals(londonMidnight, london.doses)
        assertEquals(londonMidnight, london.nextItem)
        assertEquals(londonMidnight, london.water)

        val auckland = wearDeadlines(snap, ZoneId.of("Pacific/Auckland"))
        assertEquals(Instant.parse("2026-09-24T12:00:00Z").toEpochMilli(), auckland.doses)
    }

    @Test
    fun `a glucose stands for thirty minutes from when it was taken, any other reading for its day`() {
        val taken = Instant.parse("2026-09-23T07:55:00Z").toEpochMilli()
        val glucose = WidgetSnapshot(latestReadingAt = taken, latestReadingMetric = "blood_glucose")
        assertEquals(taken + GLUCOSE_FRESH_MS, wearDeadlines(glucose, ZoneOffset.UTC).latestReading)
        assertEquals("30 minutes", 30 * 60_000L, GLUCOSE_FRESH_MS)

        // The slot shows no date, so a weight may stand for the day it was taken on — and no longer.
        val weight = glucose.copy(latestReadingMetric = "weight")
        assertEquals(
            Instant.parse("2026-09-24T00:00:00Z").toEpochMilli(),
            wearDeadlines(weight, ZoneOffset.UTC).latestReading,
        )
    }

    @Test
    fun `a figure of unknown age has no deadline`() {
        // A blob cached before the stamps existed, or a readings read that failed: nothing vouches
        // for these figures, so nothing may present them as current.
        val undated = wearDeadlines(sample(), ZoneOffset.UTC)
        assertEquals(WearDeadlines(null, null, null, null, null), undated)
        // Each stamp governs only its own figures: the day's build does not vouch for the readings.
        val dayOnly = wearDeadlines(sample().copy(syncedAt = 1L), ZoneOffset.UTC)
        assertNull(dayOnly.water)
        assertNull(dayOnly.latestReading)
    }

    @Test
    fun `a snapshot's day ends at the midnight of the zone it was built in, wherever it is read`() {
        // Built at 21:00 in New York on 23 Sep. A push from a process whose account zone was never
        // primed — a widget tap captured offline, a cold CGM broadcast — reads the DEVICE zone,
        // here a traveller's London, and ended "today" at London's midnight at the end of the 24th:
        // 19:00 the next day in New York, most of a day of yesterday's tally shown as today's. The
        // snapshot says which zone its day was, so every reader ends it at the same midnight.
        val built = Instant.parse("2026-09-24T01:00:00Z").toEpochMilli() // 21:00 EDT on the 23rd
        val snap = WidgetSnapshot(syncedAt = built, readingsSyncedAt = built, zone = "America/New_York")
        val newYorkMidnight = Instant.parse("2026-09-24T04:00:00Z").toEpochMilli()

        val readInLondon = wearDeadlines(snap, ZoneId.of("Europe/London"))
        assertEquals(newYorkMidnight, readInLondon.doses)
        assertEquals(newYorkMidnight, readInLondon.water)
        assertEquals("America/New_York", WidgetSnapshot.parse(snap.toJson()).zone)
        // A snapshot cached before it said falls back to the reader's zone, as before.
        assertEquals(
            Instant.parse("2026-09-24T23:00:00Z").toEpochMilli(),
            wearDeadlines(snap.copy(zone = ""), ZoneId.of("Europe/London")).doses,
        )
    }

    @Test
    fun `a phone widget shows the day's figures only on the day they were built`() {
        // The widgets have no clock of their own, and a phone that cannot reach DossierMD stops
        // rebuilding: the Meds widget went on showing yesterday's "✓ Warfarin" and "1/1" the next
        // morning, which reads as today's dose already taken. The wrist's deadlines decide it.
        val built = Instant.parse("2026-09-23T21:00:00Z").toEpochMilli()
        val snap = WidgetSnapshot(syncedAt = built, readingsSyncedAt = built, zone = "UTC")
        val midnight = Instant.parse("2026-09-24T00:00:00Z").toEpochMilli()

        assertEquals(WidgetFreshness(day = true, water = true), widgetFreshness(snap, midnight - 1, ZoneOffset.UTC))
        assertEquals(WidgetFreshness(day = false, water = false), widgetFreshness(snap, midnight, ZoneOffset.UTC))
        // Each stamp governs its own figures, and an unknown one vouches for nothing.
        assertEquals(
            WidgetFreshness(day = true, water = false),
            widgetFreshness(snap.copy(readingsSyncedAt = 0L), midnight - 1, ZoneOffset.UTC),
        )
        assertEquals(
            WidgetFreshness(day = false, water = false),
            widgetFreshness(WidgetSnapshot(), built, ZoneOffset.UTC),
        )
    }

    @Test
    fun `the widgets are re-rendered at the first instant a figure they show goes stale`() {
        // Glance renders only when asked, so something has to ask at the deadline — or the check
        // above would wait for the next push, which an offline phone never sends.
        val built = Instant.parse("2026-09-23T21:00:00Z").toEpochMilli()
        val snap = WidgetSnapshot(syncedAt = built, readingsSyncedAt = built, zone = "UTC")
        val midnight = Instant.parse("2026-09-24T00:00:00Z").toEpochMilli()
        assertEquals(midnight, nextWidgetDeadline(snap, built, ZoneOffset.UTC))

        // With the day's figures gone, the next change is the readings' own midnight.
        val oneAm = midnight + 3_600_000L
        val readingsToday = snap.copy(readingsSyncedAt = midnight + 1_800_000L)
        assertEquals(midnight + 86_400_000L, nextWidgetDeadline(readingsToday, oneAm, ZoneOffset.UTC))

        // Nothing left to expire, or nothing dated: nothing to wake for.
        assertNull(nextWidgetDeadline(snap, oneAm, ZoneOffset.UTC))
        assertNull(nextWidgetDeadline(WidgetSnapshot(), built, ZoneOffset.UTC))
    }

    @Test
    fun `a dose logged on the widget ticks off only the dose it logged`() {
        // When the rebuild that would confirm a widget tap cannot land — a slow link, or a tap
        // captured offline — the tile used to keep "○ Metformin", still bound to log it, and the
        // server does not dedupe intakes: the next deliberate tap logged the dose twice. So the tap
        // is counted in locally, exactly as the rebuild counts it.
        val snap = WidgetSnapshot(
            doses = DosesSnap(taken = 1, target = 4),
            meds = listOf(
                MedSnap("once", "08:00", "Metformin", taken = false, dosesToday = 0, perDay = 1),
                MedSnap("twice", "08:00", "Amoxicillin", taken = false, dosesToday = 0, perDay = 2),
                MedSnap("weekly", "", "Vitamin D", taken = false, dosesToday = 0, perDay = null),
                MedSnap("legacy", "", "Aspirin", taken = false),
            ),
        )

        val once = snap.withDoseLogged("once")
        assertTrue("its only dose today is ticked off", once.meds.first { it.id == "once" }.taken)
        assertEquals(DosesSnap(taken = 2, target = 4), once.doses)

        val twice = snap.withDoseLogged("twice")
        assertFalse("one tap does not finish a twice-daily dose", twice.meds.first { it.id == "twice" }.taken)
        assertEquals(1, twice.meds.first { it.id == "twice" }.dosesToday)
        assertEquals(DosesSnap(taken = 2, target = 4), twice.doses)
        assertTrue("the second tap does", twice.withDoseLogged("twice").meds.first { it.id == "twice" }.taken)

        val weekly = snap.withDoseLogged("weekly")
        assertTrue(weekly.meds.first { it.id == "weekly" }.taken)
        assertEquals("a regimen with no daily target is not in the daily tally", snap.doses, weekly.doses)

        assertEquals("progress cached before it was recorded is never guessed at", snap, snap.withDoseLogged("legacy"))
        assertEquals(snap, snap.withDoseLogged("not-on-the-widget"))
    }

    @Test
    fun `agenda styling fields survive`() {
        val row = WidgetSnapshot.parse(rich().toJson()).agenda.first()
        assertEquals("08:00", row.time)
        assertEquals("plum", row.tone)
        assertTrue(row.done)
    }
    @Test fun legacyCachedRegimenNamesAreOmittedUntilRebuilt() {
        val old = WidgetSnapshot(
            safeLabelVersion = 0,
            meds = listOf(com.dossiermd.widget.MedSnap("s", "08:00", "private fixture", false)),
            reminders = listOf(WidgetItem("private fixture", "", tone = "plum"), WidgetItem("unknown legacy fixture", "")),
            agenda = listOf(WidgetItem("private fixture", "", tone = "plum"), WidgetItem("unknown legacy fixture", "")),
            nextTitle = "private fixture", nextTime = "08:00",
        )
        val json = org.json.JSONObject(old.toJson()).apply { remove("safeLabelVersion") }.toString()
        val cached = WidgetSnapshot.parse(json)
        assertTrue(cached.meds.isEmpty())
        assertTrue(cached.reminders.isEmpty())
        assertTrue(cached.agenda.isEmpty())
        assertTrue(cached.nextTitle.isEmpty())
        val rebuilt = old.copy(safeLabelVersion = com.dossiermd.widget.SAFE_REGIMEN_LABEL_VERSION,
            meds = listOf(com.dossiermd.widget.MedSnap("s", "08:00", "Medication reminder", false)))
        assertEquals("Medication reminder", WidgetSnapshot.parse(rebuilt.toJson()).meds.single().name)
    }
}
