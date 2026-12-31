package com.dossiermd.ui

import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineQueue
import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate
import java.time.ZoneId

class RegimenPresentationTest {
    @Test fun `private checklist keeps the actual dose and never mutates its record`() {
        val item = regimen().copy(name = "Zinnia private", dose = 7.5, dose_unit = "mg", exclude_from_processing = true)
        val row = regimenDoseRows(listOf(item), emptyList(), day).single()
        assertEquals("Zinnia private 7.5 mg", row.title)
        assertTrue(row.regimen.exclude_from_processing)
        assertEquals("Zinnia private", item.name)
    }

    @Test fun `pending completion ticks the same row used by the summary`() {
        val row = regimenDoseRows(listOf(regimen()), emptyList(), day, queued = mapOf("med" to 1)).single()
        assertTrue(row.taken)
        assertEquals("Pending", row.status)
        assertFalse(row.actionable)
    }

    @Test fun `person and regimen summaries use human classes for the row kind`() {
        assertTrue(supplementSummary(regimen().copy(kind = "medication", supplement_class = "ace_inhibitor")).contains("ACE inhibitor"))
        assertTrue(supplementSummary(regimen().copy(kind = "medication", supplement_class = "vitamin")).contains("Other medicine"))
        assertTrue(supplementSummary(regimen().copy(kind = "supplement", supplement_class = "future_code")).contains("Other supplement"))
        assertFalse(supplementSummary(regimen().copy(kind = "medication", supplement_class = "future_code")).contains("future_code"))
    }


    @Test fun `next due requires known current history on actual checklist rows`() {
        val row = regimen("weekly", "weekly", null).let { it.copy(schedule = it.schedule!!.copy(tz = "Europe/London")) }
        val at = java.time.Instant.parse("2026-09-07T06:00:00Z")
        assertNull(regimenNextDueLabel(row, null, at))
        assertTrue(regimenDoseRows(listOf(row), emptyList(), day, intakesKnown = true, now = at).single().subtitle.contains("Next due:"))
        assertFalse(regimenDoseRows(listOf(row), emptyList(), day, intakesKnown = false, now = at).single().subtitle.contains("Next due:"))
        assertEquals("Not due today", regimenDoseRows(listOf(row), emptyList(), day, now = at).single().status)
    }

    // TWIN: web HomePage/SupplementsPage boundary mounts, iOS RegimenPresentationTests.
    @Test fun `legacy Sunday with Monday server count withholds next due on checklist rows`() {
        val previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "America/Los_Angeles"
        try {
            val at = java.time.Instant.parse("2026-09-07T00:30:00Z")
            val sunday = LocalDate.of(2026, 9, 6)
            val row = regimen("sunday", "weekly", 1).copy(started_on = "2026-09-01", doses_today = 0,
                schedule = DoseScheduleDto(pattern = "weekdays", weekdays = listOf(6), anchor_date = "2026-09-06",
                    slots = listOf(DoseSlotDto(null)), tz = null))
            val taken = dose(regimen = row.id, date = sunday.toString())
            assertNull(regimenNextDueLabel(row, row.doses_today, at))
            val actual = regimenDoseRows(listOf(row), listOf(taken), sunday, now = at).single()
            assertTrue(actual.taken)
            assertFalse(actual.subtitle.contains("Next due:"))
        } finally { DateFormatPrefs.timeZone = previousZone }
    }

    private val day = LocalDate.of(2026, 9, 7)
    // The schedule the server now always sends: the frequency's own (one dose a day for daily,
    // two for twice-daily, Saturdays — the start's weekday — for weekly), no reminders. The
    // reminder times below only feed the rows' "Reminders …" context.
    private fun regimen(id: String = "med", frequency: String = "daily", target: Int? = 1) =
        SupplementOut(id, "member", name = "Example", frequency = frequency, target_per_day = target,
            started_on = "2026-08-01", reminder_times = listOf("08:00", "20:00"),
            schedule = legacySchedule(frequency, "2026-08-01"))
    private fun dose(id: String = "dose", regimen: String = "med", date: String = day.toString()) =
        SupplementIntakeOut(id, regimen, "member", date, taken_at = date + "T07:15:00Z")

    @Test fun `actual dose times do not claim a reminder slot was taken`() {
        val rows = regimenDoseRows(listOf(regimen(frequency = "twice_daily", target = 2)), listOf(dose()), day, ZoneId.of("UTC"))
        assertEquals(2, rows.size)
        assertTrue(rows.first().taken)
        assertEquals("Taken", rows.first().status)
        assertEquals("1 of 2 doses due", rows.last().status)
        assertTrue(rows.last().subtitle.contains("Reminders"))
        assertFalse(rows.last().status.contains("Missed"))
    }

    @Test fun `a skipped dose is neither taken nor due, and counts as not taken`() {
        val twice = regimen(frequency = "twice_daily", target = 2)
        val skipped = dose("skip").copy(status = "skipped")
        val rows = regimenDoseRows(listOf(twice), listOf(skipped), day, ZoneId.of("UTC"))
        assertEquals(listOf("Skipped", "1 of 2 doses due"), rows.map { it.status })
        assertTrue(rows.first().let { it.skipped && !it.taken && !it.actionable })
        assertEquals(1, regimenDoseRows(listOf(regimen()), listOf(skipped), day, ZoneId.of("UTC")).size)
        assertEquals("1 of 2 taken", dosesTakenLine(listOf(twice), listOf(skipped, dose()), day))
        // Skipped days score like missed ones.
        val past = (1L..10L).map { dose("t$it", date = day.minusDays(it).toString()) }
        val adherence = regimenAdherence(listOf(regimen()), past, day)
        assertEquals(adherence, regimenAdherence(listOf(regimen()),
            past + (11L..20L).map { dose("s$it", date = day.minusDays(it).toString()).copy(status = "skipped") }, day))
        // A queued one is projected as skipped too.
        val write = com.dossiermd.data.offline.OfflineQueue.PendingWrite("key-0001", "supplement_intake", "fam",
            "supplements/med/log", """{"status":"skipped","taken_on":"$day"}""", 0)
        assertFalse(projectIntakes(emptyList(), listOf(write), listOf(regimen()), "fam", day).single().isTaken)
    }

    @Test fun `single reminder appears once while multiple reminder context is preserved`() {
        val one = regimenDoseRows(listOf(regimen().copy(reminder_times = listOf("08:00"))), emptyList(), day).single()
        assertTrue(one.time.isNotBlank())
        assertFalse(one.subtitle.contains("Reminders"))
        val multiple = regimenDoseRows(listOf(regimen()), emptyList(), day).single()
        assertEquals("", multiple.time)
        assertTrue(multiple.subtitle.contains("Reminders"))
    }

    @Test fun `large text status keeps status before its time like the reference`() {
        val row = RegimenDoseRow("due:med", regimen(), "Example", "morning", "8:00 AM", "Due", false, true)
        assertEquals("Due 8:00 AM", regimenLargeStatusLine(row))
    }

    @Test fun `weekly and as needed regimens never invent daily targets`() {
        // The weekly one (anchored on its start, Saturday 2026-08-01) is owed nothing on Monday: it
        // says so, stays loggable, and is never drawn as a due dose.
        val rows = regimenDoseRows(listOf(regimen("weekly", "weekly", null), regimen("prn", "as_needed", null)), emptyList(), day)
        assertEquals(listOf("Not due today", "As needed"), rows.map { it.status })
        assertTrue(rows.all { it.actionable && !it.taken })
        assertEquals(listOf(true, false), rows.map { it.offDay })
        // On its own weekday it is one dose due, even with no target_per_day (an older server's).
        val saturday = regimenDoseRows(listOf(regimen("weekly", "weekly", null)), emptyList(), LocalDate.of(2026, 9, 12))
        assertEquals(listOf("Due"), saturday.map { it.status })
        assertFalse(saturday.single().offDay)
    }

    @Test fun `a day the schedule skips owes nothing, and nothing says Due`() {
        // Mon/Wed/Fri, from the schedule on its own day — never the server's due_today.
        val mwf = regimen("mwf").copy(
            schedule = DoseScheduleDto(pattern = "weekdays", weekdays = listOf(0, 2, 4), anchor_date = "2026-09-07",
                slots = listOf(DoseSlotDto("08:00"))),
            due_today = true,
        )
        val tuesday = day.plusDays(1)
        assertEquals(0, dueTargetOn(mwf, tuesday))
        assertEquals(1, dueTargetOn(mwf, day))
        assertNull(dueTargetOn(regimen("prn", "as_needed", null), day))
        val row = regimenDoseRows(listOf(mwf), emptyList(), tuesday).single()
        assertEquals("Not due today", row.status)
        assertTrue(row.offDay && row.actionable)
        // Even while today's intakes are unknown: not due is not "Might already be taken".
        assertEquals("Not due today", regimenDoseRows(listOf(mwf), emptyList(), tuesday, intakesKnown = false).single().status)
        // A dose taken anyway on an off day is shown as taken, with no placeholder beside it.
        val taken = regimenDoseRows(listOf(mwf), listOf(dose("x", "mwf", tuesday.toString())), tuesday)
        assertEquals(listOf("Taken"), taken.map { it.status })
        // Its adherence expects the Mon/Wed/Fri doses only: 09-07..09-13 holds three.
        assertEquals(3, scoredDoses(mwf.copy(started_on = "2026-09-01"), emptyMap(), day, day.plusDays(6), day.plusDays(7))!!.expected)
    }

    @Test fun `extra intakes survive and queued doses reserve remaining targets`() {
        assertEquals(3, regimenDoseRows(listOf(regimen()), List(3) { dose(it.toString()) }, day).size)
        val rows = regimenDoseRows(listOf(regimen()), emptyList(), day, queued = mapOf("med" to 1))
        assertEquals("Pending", rows.single().status)
        assertFalse(rows.single().actionable)
        assertTrue(rows.single().taken)
    }

    @Test fun `weighted adherence follows frequency active days and per regimen cap`() {
        val once = regimen("once").copy(started_on = day.toString())
        val twice = regimen("twice", "twice_daily", 2).copy(started_on = day.toString())
        val result = regimenAdherence(listOf(once, twice), List(4) { dose("a$it", "once") } + List(3) { dose("b$it", "twice") }, day.plusDays(3), 4)
        assertEquals(2.0/3.0, result.fraction!!, 0.000001)
        assertEquals(200.0/3.0, result.points.single(), 0.000001)
    }

    // TWIN: tests/test_adherence_scored_days.py, web supplements.test.ts.
    @Test fun `pauses older schedules and a dose still due today are not missed`() {
        fun fraction(row: SupplementOut, vararg taken: Int) = regimenAdherence(
            listOf(row), taken.mapIndexed { i, ago -> dose("$i", date = day.minusDays(ago.toLong()).toString()) }, day,
        ).fraction
        fun ago(days: Long) = day.minusDays(days).toString()
        val paused = regimen().copy(started_on = ago(29),
            spans = listOf(SupplementSpanOut(ago(29), ago(25)), SupplementSpanOut(ago(10), null)))
        assertEquals(1.0, fraction(paused, *(25..29).toList().toIntArray(), *(0..10).toList().toIntArray())!!, 1e-9)
        // A dose logged during the pause makes up for none missed outside it.
        assertEquals(15.0 / 16.0, fraction(paused, *(25..29).toList().toIntArray(), *(0..9).toList().toIntArray(), 15)!!, 1e-9)
        // Twice a day for 10 days, once a day before that.
        val changed = regimen("med", "twice_daily", 2).copy(started_on = ago(29), schedule_from = ago(9))
        assertEquals(1.0, fraction(changed, *(0..29).toList().toIntArray(), *(0..9).toList().toIntArray())!!, 1e-9)
        val daily = regimen().copy(started_on = ago(3))
        assertEquals(2.0 / 3.0, fraction(daily, 3, 2)!!, 1e-9)
        assertEquals(0.75, fraction(daily, 3, 2, 0)!!, 1e-9)
    }

    @Test fun `too little history is building, not one hundred percent or nothing scheduled`() {
        // The first morning: a dose is due, nothing is scored yet.
        val first = regimenAdherence(listOf(regimen().copy(started_on = day.toString())), emptyList(), day)
        assertEquals(null to ADHERENCE_BUILDING, first.fraction to first.noFigure)
        // Changed yesterday after a month: one day under the new schedule.
        val changed = regimen().copy(started_on = day.minusDays(29).toString(), schedule_from = day.minusDays(1).toString())
        val second = regimenAdherence(listOf(changed), listOf(dose("a", date = day.minusDays(1).toString())), day)
        assertEquals(null to ADHERENCE_BUILDING, second.fraction to second.noFigure)
        assertNull(regimenAdherence(listOf(regimen("prn", "as_needed", null)), emptyList(), day).noFigure)
        // A monthly item never has three doses in seven weeks, so it does not build either.
        val start = day.minusDays(300).toString()
        val monthly = regimen("monthly", "custom", null).copy(started_on = start,
            schedule = DoseScheduleDto(pattern = "interval", every = 28, anchor_date = start, slots = listOf(DoseSlotDto("08:00"))))
        assertEquals(ADHERENCE_TOO_SPARSE, regimenAdherence(listOf(monthly), emptyList(), day, 49).noFigure)
    }

    @Test fun `weekly expectation is its own weekday and private or stopped rows are excluded`() {
        val weekly = regimen("weekly","weekly",null).copy(started_on = day.minusDays(20).toString())
        val private = regimen("private").copy(exclude_from_processing = true)
        val stopped = regimen("stopped").copy(active = false)
        val result = regimenAdherence(listOf(weekly, private, stopped), listOf(2L, 9, 16).map { dose("w$it", "weekly", day.minusDays(it).toString()) }, day, 21)
        assertEquals(1.0, result.fraction!!, 0.000001)
        assertNull(regimenAdherence(listOf(regimen("prn","as_needed",null)), emptyList(), day).fraction)
    }

    /**
     * The Everyone scope mirrors the caregiver overview, which excludes private regimens. One
     * person's OWN scope must not: the per-row ring already reports a private regimen's
     * adherence, so an aggregate that dropped it said "No scheduled doses in this period."
     * beside a row reading 100%.
     */
    @Test fun `a persons own scope counts their private regimens in the aggregate`() {
        val open = regimen("open").copy(started_on = day.toString())
        val private = regimen("private").copy(started_on = day.toString(), exclude_from_processing = true)
        val everyone = regimenAdherence(listOf(open, private), List(3) { dose("a$it", "open") }, day.plusDays(3), 4)
        assertEquals(1.0, everyone.fraction!!, 0.000001)
        val ownScope = regimenAdherence(
            listOf(open, private), List(3) { dose("a$it", "open") }, day.plusDays(3), 4, includePrivate = true,
        )
        assertEquals(0.5, ownScope.fraction!!, 0.000001)
        // A person whose ONLY regimen is private no longer reads as having nothing scheduled.
        assertNull(regimenAdherence(listOf(private), emptyList(), day.plusDays(3), 4).fraction)
        assertEquals(
            0.0,
            regimenAdherence(listOf(private), emptyList(), day.plusDays(3), 4, includePrivate = true).fraction!!,
            0.000001,
        )
    }

    @Test fun `new daily regimen without adherence is not described as as needed`() {
        // It says why, from the fixed availability metadata.
        val waiting = regimen().copy(adherence_availability = com.dossiermd.data.AdherenceAvailabilityOut("waiting", 3, "2026-09-09"))
        assertEquals("Not enough history yet — adherence appears after 3 days", supplementAdherenceLabel(waiting))
        assertEquals("Building history", supplementAdherencePill(waiting))
        assertEquals("As needed", supplementAdherenceLabel(regimen("prn","as_needed",null)))
    }

    @Test fun `queued projection keeps family and recorded day boundaries`() {
        fun write(key: String, family: String, body: String) = OfflineQueue.PendingWrite(key, "supplement_intake", family,
            "supplements/med/log", body, 0)
        val rows = listOf(write("valid","family","""{"taken_on":"2026-09-07"}"""),
            write("other","other","""{"taken_on":"2026-09-07"}"""),
            write("old","family","""{"taken_on":"2026-09-06"}"""), write("bad","family","{"))
        assertEquals(mapOf("med" to 1), regimenQueuedCounts(rows, "family", day))
    }

    /**
     * Merge review: a dose is FILED on its schedule's own day (the server, the quick-dose sheet) and
     * must be COUNTED there. The schedule here is in UTC while the checklist's day is a fixed
     * account day that is not today in UTC; counted on the account's day, the dose just taken was
     * missing and the row said "Due" again — a second tick.
     */
    @Test fun `a dose filed on its schedule's own day is counted there, not on the account's day`() {
        val zoned = regimen("zoned").copy(schedule = legacySchedule("daily", "2026-08-01").copy(tz = "UTC"))
        val scheduleDay = todayIn("UTC")
        assertNotEquals("the fixture needs the two days to differ", day.toString(), scheduleDay)
        val rows = regimenDoseRows(listOf(zoned), listOf(dose("x", "zoned", scheduleDay)), day)
        assertEquals(listOf("Taken"), rows.map { it.status })
    }

    @Test fun `the checklist, the queue and the read window share the schedule's day`() {
        // 23:30Z on 09-07 is already 09-08 13:30 in Kiritimati (UTC+14): the account's day is 09-07.
        val now = java.time.Instant.parse("2026-09-07T23:30:00Z")
        val kiritimati = regimen("kir").copy(
            schedule = legacySchedule("daily", "2026-08-01").copy(tz = "Pacific/Kiritimati"),
        )
        assertEquals("2026-09-08", scheduleDayOf(kiritimati, day.toString(), now))
        assertEquals(day.toString(), scheduleDayOf(regimen(), day.toString(), now))
        // The read covers both days; the account-zone-only case stays a single day.
        assertEquals(day to day.plusDays(1), doseReadWindow(listOf(regimen(), kiritimati), day, now))
        assertEquals(day to day, doseReadWindow(listOf(regimen()), day, now))
        // A dose on the account's day is NOT today's for the Kiritimati regimen; one on 09-08 is.
        assertEquals(listOf("Due"), regimenDoseRows(listOf(kiritimati), listOf(dose("a", "kir", "2026-09-07")), day, now = now).map { it.status })
        assertEquals(listOf("Taken"), regimenDoseRows(listOf(kiritimati), listOf(dose("b", "kir", "2026-09-08")), day, now = now).map { it.status })
        // A one-tap dose queued offline (taken_at only) is projected onto the same day.
        val write = OfflineQueue.PendingWrite("k", "supplement_intake", "family", "supplements/kir/log",
            """{"taken_at":"2026-09-07T23:29:00Z"}""", 0)
        assertEquals(mapOf("kir" to 1), regimenQueuedCounts(listOf(write), "family", day, listOf(kiritimati), now))
        assertEquals(listOf("Pending"), regimenDoseRows(listOf(kiritimati), emptyList(), day,
            queued = regimenQueuedCounts(listOf(write), "family", day, listOf(kiritimati), now), now = now).map { it.status })
        // The quick-dose sheet files a dose on the very same day.
        assertEquals("2026-09-08", quickDoseDay(kiritimati, "2026-09-07T23:30:00Z", "2026-09-07"))
    }

    // TWIN: iOS DateGridTests, web supplements.test.ts `inForce`.
    @Test fun aPauseOrAnOlderScheduleIsNotAMissedDay() {
        val row = SupplementOut(id = "r", member_id = "m", name = "N", frequency = "twice_daily", started_on = "2026-09-01",
            spans = listOf(SupplementSpanOut("2026-09-01", "2026-09-05"), SupplementSpanOut("2026-09-10", null)),
            schedule_from = "2026-09-04")
        val once = SupplementIntakeOut(id = "i", supplement_id = "r", member_id = "m", taken_on = "2026-09-03")
        val level = intakeLevelOf(row, listOf(once), "2026-09-20")
        // Under the older schedule (neither full nor missed), scored, paused, scored again.
        assertEquals(listOf(0, 0, 1, 0, 1), listOf("2026-09-02", "2026-09-03", "2026-09-04", "2026-09-07", "2026-09-10").map(level))
        // The day sheet and the spoken label name the same target: none in a pause.
        val target = { day: String -> doseTargetLabel(row, scheduleOf(row, day), day) }
        assertEquals(listOf("earlier schedule", "2 expected", "not scheduled", "2 expected"), listOf("2026-09-03", "2026-09-04", "2026-09-07", "2026-09-10").map(target))
        val asNeeded = row.copy(frequency = "as_needed")
        assertEquals("as needed", doseTargetLabel(asNeeded, scheduleOf(asNeeded, "2026-09-07"), "2026-09-07"))
    }

    @Test fun adherenceEndsOnTheRegimensOwnDay() {
        // 11 September in Auckland is still the 10th in New York, whose dose may yet be taken.
        val now = java.time.Instant.parse("2026-09-10T14:00:00Z")
        val row = SupplementOut(id = "r", member_id = "m", name = "N", started_on = "2026-09-01",
            schedule = com.dossiermd.data.DoseScheduleDto(pattern = "daily", anchor_date = "2026-09-01",
                slots = listOf(com.dossiermd.data.DoseSlotDto("20:00", null)), tz = "America/New_York"))
        val taken = (1..9).map { SupplementIntakeOut(id = "$it", supplement_id = "r", member_id = "m", taken_on = "2026-09-0$it") }
        assertEquals(1.0, regimenAdherence(listOf(row), taken, LocalDate.parse("2026-09-11"), now = now).fraction!!, 0.0001)
        // Started before the window: the history read must reach the first day of the regimen's own
        // window (12 August), a day before the account's.
        val older = row.copy(started_on = "2026-01-01")
        val (from, to) = doseReadWindow(listOf(older), LocalDate.parse("2026-09-11"), now, length = 30)
        assertEquals(LocalDate.parse("2026-08-12") to LocalDate.parse("2026-09-11"), from to to)
        val read = generateSequence(from) { it.plusDays(1) }.takeWhile { it < LocalDate.parse("2026-09-10") }
            .map { SupplementIntakeOut(id = "$it", supplement_id = "r", member_id = "m", taken_on = "$it") }.toList()
        assertEquals(1.0, regimenAdherence(listOf(older), read, LocalDate.parse("2026-09-11"), now = now).fraction!!, 0.0001)
    }
}
