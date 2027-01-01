package com.dossiermd

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplementUpdate
import com.dossiermd.data.SupplyIn
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.AdherenceAvailabilityOut
import com.dossiermd.ui.ADHERENCE_BUILDING
import com.dossiermd.ui.supplementAdherencePill
import com.dossiermd.ui.QUICK_DOSE_COUNT_UNKNOWN
import com.dossiermd.ui.QuickDoseRow
import com.dossiermd.ui.RegimenDose
import com.dossiermd.ui.customMetricNames
import com.dossiermd.ui.derivedSupplementNutrient
import com.dossiermd.ui.doseLine
import com.dossiermd.ui.initialSchedule
import com.dossiermd.ui.intakeDayLevel
import com.dossiermd.ui.isoAtLocal
import com.dossiermd.ui.legacyTiming
import com.dossiermd.ui.legacyTimingLabel
import com.dossiermd.ui.nowClock
import com.dossiermd.ui.parseAmount
import com.dossiermd.ui.quickDoseDay
import com.dossiermd.ui.quickDoseRows
import com.dossiermd.ui.quickDoseTimeProblem
import com.dossiermd.ui.regimenDose
import com.dossiermd.ui.regimenQueuedCounts
import com.dossiermd.ui.scheduleProblem
import com.dossiermd.ui.supplementAdherenceLabel
import com.dossiermd.ui.supplementEditBody
import com.dossiermd.ui.takenAsNeeded
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import okio.Buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Pins the tracked-dose quick-add sheet's list (ui/QuickDoseSheet.kt `quickDoseRows`): only
 * active items, medications before supplements, each by name, and the three status lines. iOS
 * implements the same function from the same rules — `ios/DossierMDTests/QuickDoseRowsTests.swift`
 * pins the same cases; web's `QuickDoseDialog.test.tsx` the same strings.
 *
 * Also pins the Supplements screen's intake-heatmap day level (`intakeDayLevel`): a day the
 * schedule doesn't expect a dose on is never a miss; the quick-add reading's custom-name
 * suggestions (`customMetricNames`); and the edit dialog's PATCH body (`supplementEditBody` /
 * `legacyTiming`): the legacy `timing` is cleared with an explicit null once a dose says when,
 * and every optional field the user emptied goes as an explicit null, as web's body sends it.
 * Then the edit dialog's starting schedule (`initialSchedule`: a reminded dose without a time
 * gets one on open), the sheet's no-future-time guard (`quickDoseTimeProblem`) and
 * the summary's legacy time-of-day rule (`legacyTimingLabel`) — all three pinned case for case
 * by the iOS file too. Also: a stale server `due_today` never decides the status,
 * the Dose field's decimal comma (on every locale — "1,000" means 1.0)
 * and never-null-unless-emptied rule, the sheet's ASCII default
 * time in a locale with its own digits (the "Log dose" crash), and the adherence badge.
 */
class QuickDoseRowsTest {
    // TWIN: QuickDoseRowsTests.swift. The quick-dose row and its prefill both call doseLine.
    @Test
    fun `a skipped dose is named beside today's count`() {
        val item = SupplementOut("i", "m", name = "Example", frequency = "daily", target_per_day = 1)
        assertEquals("0 of 1 today · 1 skipped",
            quickDoseRows(listOf(item), "2026-09-07", emptyMap(), mapOf("i" to 1)).single().status)
    }

    @Test fun quickDoseDisplayNeverTrapsOrClampsLargeOrNonfiniteStoredAmounts() {
        val integers = listOf(
            5.0 to "5", 2.5 to "2.5", 0.0 to "0", -0.0 to "0",
            Long.MIN_VALUE.toDouble() to "-9223372036854775808",
            Math.nextDown(Long.MAX_VALUE.toDouble()) to "9223372036854774784",
        )
        val fallback = listOf(
            1e20, -1e20, Long.MAX_VALUE.toDouble(), Math.nextDown(Long.MIN_VALUE.toDouble()),
            Double.MAX_VALUE, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY, Double.NaN,
        )
        for ((value, expected) in integers + fallback.map { it to it.toString() }) {
            val supplement = item("Synthetic medicine").copy(dose = value, dose_unit = "mg")
            val row = quickDoseRows(listOf(supplement), today, mapOf(supplement.id to 0)).single()
            assertEquals("$expected mg", doseLine(row.supplement))
        }
    }

    private val today = "2026-09-10" // a Thursday

    private fun item(
        name: String,
        kind: String = "medication",
        active: Boolean = true,
        courseComplete: Boolean = false,
        schedule: DoseScheduleDto = daily(1),
        dosesToday: Int = 0,
        dueToday: Boolean? = null,
    ) = SupplementOut(
        id = name.lowercase(),
        member_id = "m1",
        kind = kind,
        active = active,
        course_complete = courseComplete,
        is_course = courseComplete,
        name = name,
        started_on = "2026-09-07",
        schedule = schedule,
        doses_today = dosesToday,
        target_per_day = if (schedule.pattern == "as_needed") null else schedule.slots.size,
        due_today = dueToday,
    )

    private fun daily(n: Int) = DoseScheduleDto(
        pattern = "daily",
        anchor_date = "2026-09-07",
        slots = listOf("08:00", "20:00", "14:00").take(n).map { DoseSlotDto(it) },
    )

    private val mondaysOnly = DoseScheduleDto(
        pattern = "weekdays",
        weekdays = listOf(0),
        anchor_date = "2026-09-07",
        slots = listOf(DoseSlotDto("09:00")),
    )

    private val asNeeded = DoseScheduleDto(pattern = "as_needed", anchor_date = "2026-09-07")

    private val stack = listOf(
        item("vitamin D", kind = "supplement"),
        item("Metformin", schedule = daily(2), dosesToday = 1),
        item("Magnesium", kind = "supplement", schedule = asNeeded),
        item("amlodipine", schedule = mondaysOnly),
        item("Old med", active = false),
        item("Amoxicillin", courseComplete = true),
    )

    // The count each row states is the caller's (the sheet's landed intakes + queued doses); these
    // fixtures state it as `doses_today` so the twin-pinned cases read the same on every platform.
    private fun rows(items: List<SupplementOut> = stack): List<QuickDoseRow> =
        quickDoseRows(items, today, items.associate { it.id to it.doses_today })

    @Test
    fun `medications come first, then supplements, each by name ignoring case`() {
        assertEquals(
            listOf("amlodipine", "Metformin", "Magnesium", "vitamin D"),
            rows().map { it.supplement.name },
        )
    }

    @Test
    fun `stopped items and finished courses are not offered`() {
        val names = rows().map { it.supplement.name }
        assertFalse("Old med" in names)
        assertFalse("Amoxicillin" in names)
    }

    @Test
    fun `each row says how today is going`() {
        assertEquals(
            listOf("Not due today", "1 of 2 today", "As needed", "0 of 1 today"),
            rows().map { it.status },
        )
    }

    @Test
    fun `the schedule decides the status, never a stale server due_today`() {
        // The server's `due_today` was its own (UTC) date, and an offline snapshot's
        // is the day it was cached.
        assertEquals("0 of 2 today", rows(listOf(item("Metformin", schedule = daily(2), dueToday = false))).single().status)
        assertEquals("Not due today", rows(listOf(item("amlodipine", schedule = mondaysOnly, dueToday = true))).single().status)
    }

    @Test
    fun `nothing tracked gives no rows`() {
        assertEquals(emptyList<QuickDoseRow>(), rows(emptyList()))
    }

    // --- intake heatmap day level (Supplements screen) -----------------------------------------

    private fun level(day: String, count: Int, target: Int?) =
        intakeDayLevel(day, count, target, effStart = "2026-09-01", endedOn = null, today = today)

    @Test
    fun `a day with no dose expected is never a miss`() {
        assertEquals(0, level("2026-09-08", count = 0, target = 0))
        assertEquals(2, level("2026-09-08", count = 1, target = 0))
    }

    @Test
    fun `a past dose day below target is incomplete, at target full`() {
        assertEquals(1, level("2026-09-07", count = 0, target = 1))
        assertEquals(1, level("2026-09-07", count = 1, target = 2))
        assertEquals(2, level("2026-09-07", count = 2, target = 2))
    }

    @Test
    fun `today's shortfall is not a miss yet`() {
        assertEquals(0, level(today, count = 0, target = 1))
        assertEquals(2, level(today, count = 1, target = 1))
    }

    @Test
    fun `as needed only lights up days with a dose`() {
        assertEquals(0, level("2026-09-07", count = 0, target = null))
        assertEquals(2, level("2026-09-07", count = 1, target = null))
    }

    @Test
    fun `days outside the regimen are off`() {
        assertEquals(0, level("2026-08-31", count = 0, target = 1))
        assertEquals(0, level("2026-09-11", count = 0, target = 1))
        assertEquals(
            0,
            intakeDayLevel("2026-09-09", 0, 1, effStart = "2026-09-01", endedOn = "2026-09-08", today = today),
        )
    }

    // --- quick-add reading: the person's custom series names ----------------------------------

    private fun reading(metric: String, custom: String?) = MeasurementOut(
        id = "r-$custom",
        member_id = "m1",
        metric_type = metric,
        measured_at = "2026-09-10T08:00:00Z",
        value = 1.0,
        custom_metric = custom,
    )

    @Test
    fun `custom names are offered once per series, sorted, without promoted or standard metrics`() {
        val names = customMetricNames(
            listOf(
                reading("other", "keytones"),
                reading("other", "Peak flow"),
                reading("other", " Keytones "), // the same series as "keytones"
                reading("other", "hrv"), // now the first-class HRV metric
                reading("weight", null),
                reading("other", "  "),
            ),
        )
        assertEquals(listOf("keytones", "Peak flow"), names)
    }

    // --- edit dialog body: the legacy time of day (Supplements screen) ------------------------

    private fun oneDose(slot: DoseSlotDto) =
        DoseScheduleDto(pattern = "daily", anchor_date = "2026-09-07", slots = listOf(slot))

    private fun legacyItem(timing: String?, slot: DoseSlotDto) =
        item("Metformin", schedule = oneDose(slot)).copy(timing = timing)

    /** What goes over the wire: the body through `ApiService.updateSupplement`'s DECLARED
     *  `@Body` type and the app's converter (Network.kt: `GsonConverterFactory.create(AppGson)`).
     *  Checking the in-memory JSON tree proves nothing: a default Gson writer silently drops a
     *  `JsonNull` member, so a `JsonObject` body whose tree holds `timing: null` still sends no
     *  `timing` at all. */
    private fun sent(body: Any): JsonObject {
        val bodyType = ApiService::class.java.methods.first { it.name == "updateSupplement" }.genericParameterTypes[2]
        val retrofit = Retrofit.Builder()
            .baseUrl("http://localhost/")
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
        val request = retrofit.requestBodyConverter<Any>(bodyType, emptyArray(), emptyArray()).convert(body)!!
        assertEquals("json", request.contentType()?.subtype)
        val buffer = Buffer()
        request.writeTo(buffer)
        return JsonParser.parseString(buffer.readUtf8()).asJsonObject
    }

    private fun editBody(slot: DoseSlotDto, legacy: String?) =
        sent(supplementEditBody(SupplementUpdate(name = "Metformin", schedule = oneDose(slot)), legacy, dose = RegimenDose(null, null)))

    @Test
    fun `once a dose says when, the legacy time of day is cleared with an explicit null`() {
        // A label, a time, or both (web regimenBody `slotsSayWhen`). Omitting the key would
        // leave the stale value on the server: the PATCH reads omitted as unchanged.
        listOf(DoseSlotDto(label = "bedtime"), DoseSlotDto("22:00"), DoseSlotDto("22:00", "bedtime")).forEach {
            val body = editBody(it, legacy = "morning")
            assertTrue(body.has("timing"))
            assertTrue(body.get("timing").isJsonNull)
        }
    }

    @Test
    fun `while no dose says when, the legacy time of day goes back as it was`() {
        assertEquals("noon", editBody(DoseSlotDto(), legacy = "noon").get("timing").asString)
    }

    @Test
    fun `an untouched schedule is omitted, and so is its legacy time of day`() {
        // An unrelated save never re-sends the schedule (no zone stamp, no echo of a
        // stored label/time conflict) and never clears `timing` behind it.
        val body = sent(supplementEditBody(SupplementUpdate(name = "Metformin"), legacyTiming = null, dose = RegimenDose(null, null)))
        assertFalse(body.has("schedule"))
        assertFalse(body.has("timing"))
        assertTrue(body.get("brand").isJsonNull)
    }

    @Test
    fun `a time of day moved onto a dose is cleared when that dose loses its label`() {
        val body = editBody(DoseSlotDto(), legacy = null)
        assertTrue(body.has("timing"))
        assertTrue(body.get("timing").isJsonNull)
    }

    // The dialog's optional fields. Web's edit body (AddSupplementDialog.tsx) sends each one as
    // `x.trim() || null`, so an emptied field reaches the server as an explicit null.
    private val optionalFields = listOf(
        "brand", "dose", "dose_unit", "form", "timing", "intake_timing",
        "route", "prescriber", "source_url", "notes", "storage",
    )

    @Test
    fun `an emptied optional field is sent as an explicit null, like web's edit body`() {
        val body = editBody(DoseSlotDto(label = "bedtime"), legacy = "morning")
        optionalFields.forEach { key ->
            assertTrue("$key is sent", body.has(key))
            assertTrue("$key is null", body.get(key).isJsonNull)
        }
    }

    @Test
    fun `a filled field goes as its value, and fields the dialog doesn't edit stay omitted`() {
        val update = SupplementUpdate(
            name = "Metformin",
            brand = "Acme",
            notes = "with food",
            schedule = oneDose(DoseSlotDto("08:00")),
        )
        val body = sent(supplementEditBody(update, legacyTiming = null, dose = RegimenDose(500.0, "mg")))
        assertEquals("Metformin", body.get("name").asString)
        assertEquals("Acme", body.get("brand").asString)
        assertEquals(500.0, body.get("dose").asDouble, 0.0)
        assertEquals("with food", body.get("notes").asString)
        // Omitted means unchanged, so a field the dialog never edits must not be wiped.
        listOf("unii_code", "unii_display", "nutrients", "reminder_times", "frequency", "ended_on", "active").forEach {
            assertFalse("$it is omitted", body.has(it))
        }
    }

    // --- edit dialog body: supply ----------

    @Test
    fun `switching Track supply off sends an explicit supply null`() {
        val body = sent(supplementEditBody(SupplementUpdate(name = "Metformin"), legacyTiming = null, dose = RegimenDose(null, null), stopSupply = true))
        assertTrue("supply is sent", body.has("supply"))
        assertTrue("supply is null", body.get("supply").isJsonNull)
    }

    @Test
    fun `an untouched Track supply section sends no supply at all`() {
        // Omitted means unchanged: a null here would stop tracking on every unrelated edit.
        val body = sent(supplementEditBody(SupplementUpdate(name = "Metformin"), legacyTiming = null, dose = RegimenDose(null, null)))
        assertFalse(body.has("supply"))
    }

    @Test
    fun `a changed supply sends all five settings, a blank one as null, and no count unless set`() {
        val update = SupplementUpdate(name = "Metformin", supply = SupplyIn(unit = "tablet", per_dose = 0.5, warn_days = 10))
        val supply = sent(supplementEditBody(update, legacyTiming = null, dose = RegimenDose(null, null))).getAsJsonObject("supply")
        assertEquals(setOf("unit", "per_dose", "pack_size", "warn_days", "warn_left"), supply.keySet())
        assertEquals("tablet", supply["unit"].asString)
        assertEquals(0.5, supply["per_dose"].asDouble, 0.0)
        assertTrue(supply["pack_size"].isJsonNull)
        assertEquals(10, supply["warn_days"].asInt)
        assertTrue(supply["warn_left"].isJsonNull)
        // A count goes with them only when the editor sets one (tracking starts, the unit changes, or
        // the person changed the number).
        val counted = sent(supplementEditBody(update.copy(supply = update.supply!!.copy(on_hand = 30.0, pack_size = 30.0)),
            legacyTiming = null, dose = RegimenDose(null, null))).getAsJsonObject("supply")
        assertEquals(30.0, counted["on_hand"].asDouble, 0.0)
        assertEquals(30.0, counted["pack_size"].asDouble, 0.0)
    }

    // --- edit dialog body: the dose ---------------

    @Test fun amountGrammarIsIndependentOfTheDeviceSeparator() {
        for (locale in listOf(java.util.Locale.US, java.util.Locale.GERMANY)) {
            val previous = java.util.Locale.getDefault()
            try {
                java.util.Locale.setDefault(locale)
                assertEquals(2.5, parseAmount("2,5")!!, 0.0)
                assertEquals(1.234, parseAmount("1,234")!!, 0.0)
                assertNull(parseAmount("1,234,567"))
                assertNull(parseAmount("1e3"))
                assertEquals(RegimenDose(1.234, "mg"), regimenDose("1,234", "mg", unknown = false))
                assertEquals("vitamin_c_mg" to 6.2, derivedSupplementNutrient("Vitamin C", "6,2", "mg"))
                assertNull(derivedSupplementNutrient("Vitamin C", "1e3", "mg"))
            } finally { java.util.Locale.setDefault(previous) }
        }
    }

    @Test
    fun `an untouched dose is left out, so an old half-filled one stays as stored`() {
        // An explicit null CLEARS the stored dose; an omitted key reads as unchanged.
        val body = sent(supplementEditBody(SupplementUpdate(name = "Metformin"), legacyTiming = null, dose = null))
        assertFalse(body.has("dose"))
        assertFalse(body.has("dose_unit"))
        // Every other emptied field still clears.
        assertTrue(body.get("notes").isJsonNull)
    }

    @Test
    fun `a legacy time of day moves onto the first dose only while no dose says when`() {
        // Moved: that dose's label owns it now, so there is nothing to send back.
        assertEquals(null, legacyTiming(legacyItem("morning", DoseSlotDto())))
        // Kept (the doses already say when, so the body clears it), or nothing to keep.
        assertEquals("morning", legacyTiming(legacyItem("morning", DoseSlotDto("08:00"))))
        assertEquals(null, legacyTiming(legacyItem("", DoseSlotDto("08:00"))))
        assertEquals(null, legacyTiming(legacyItem(null, DoseSlotDto())))
    }

    // --- edit dialog: a legacy row with reminders on opens valid -----------------

    @Test
    fun `a reminded dose without a time gets one when the edit dialog opens`() {
        // A legacy twice-daily with ONE reminder time: reminders on, the second dose untimed.
        // Opened as it is, Save would stay blocked ("Add a time to every dose to get reminders.").
        val legacy = item("Metformin").copy(schedule = null, frequency = "twice_daily", reminder_times = listOf("09:00"))
        val opened = initialSchedule(legacy)
        assertEquals(listOf("09:00", "08:00"), opened.slots.map { it.time })
        assertTrue(opened.remind)
        assertEquals(null, scheduleProblem(opened))
        // The silent collision shift is gone: bedtime keeps its own 22:00 and
        // the duplicate stays visible, never a 23:00 the label would contradict.
        val bedtime = DoseScheduleDto(
            pattern = "daily",
            anchor_date = "2026-09-07",
            slots = listOf(DoseSlotDto("22:00"), DoseSlotDto(label = "bedtime")),
            remind = true,
        )
        val collided = initialSchedule(item("Metformin", schedule = bedtime))
        assertEquals(listOf("22:00", "22:00"), collided.slots.map { it.time })
        assertEquals("Each time can only be used once.", scheduleProblem(collided))
        // Without reminders an untimed dose is fine ("any time") and stays untimed.
        val quiet = bedtime.copy(remind = false)
        assertEquals(listOf("22:00", null), initialSchedule(item("Metformin", schedule = quiet)).slots.map { it.time })
    }

    // --- below: cases twinned from iOS QuickDoseRowsTests.swift (parity) -------------

    @Test
    fun `a dose later than now is refused`() {
        // The Date field stops at today but the Time field doesn't. Web QuickDoseDialog refuses
        // the same way, with the same words.
        val now = java.time.Instant.parse("2026-09-10T08:00:00Z")
        assertEquals("A dose can't be logged in the future.", quickDoseTimeProblem("2026-09-10T08:01:00Z", now))
        assertEquals(null, quickDoseTimeProblem("2026-09-10T08:00:00Z", now))
        assertEquals(null, quickDoseTimeProblem("2026-09-09T23:00:00Z", now))
    }

    @Test
    fun `the legacy time of day shows only while no dose says when`() {
        assertEquals("Bedtime", legacyTimingLabel(legacyItem("bedtime", DoseSlotDto()), today))
        // A row from before schedules (no schedule, no reminder times) still says when this way.
        assertEquals("Bedtime", legacyTimingLabel(legacyItem("bedtime", DoseSlotDto()).copy(schedule = null), today))
        // Once a dose says when, the legacy value would repeat or contradict it ("… · at
        // bedtime · Bedtime").
        assertEquals(null, legacyTimingLabel(legacyItem("bedtime", DoseSlotDto(label = "bedtime")), today))
        assertEquals(null, legacyTimingLabel(legacyItem("morning", DoseSlotDto("08:00")), today))
        assertEquals(null, legacyTimingLabel(legacyItem("", DoseSlotDto()), today))
        assertEquals(null, legacyTimingLabel(legacyItem(null, DoseSlotDto()), today))
    }

    // --- the dose sheet in a locale with its own digits ----------

    @Test
    fun `the dose sheet's default time is ASCII HH-MM, so Log dose parses it in any locale`() {
        // The sheet's Time field starts at nowClock() (ui/DateFormat.kt, the account's zone — the
        // one clock helper, shared with Log earlier). Formatted in the default locale it came
        // out as "۰۹:۳۰" (fa-IR) or "٠٩:٣٠" (ar-EG), and LocalTime.parse threw inside "Log dose"'s
        // click handler — an uncaught crash on the default path (the time left as it is).
        val saved = java.util.Locale.getDefault()
        try {
            for (tag in listOf("fa-IR", "ar-EG", "bn-BD", "mr-IN")) {
                java.util.Locale.setDefault(java.util.Locale.forLanguageTag(tag))
                val time = nowClock()
                assertTrue("$tag: $time", Regex("^[0-9]{2}:[0-9]{2}$").matches(time))
                assertTrue(tag, isoAtLocal(today, time).startsWith("2026-09-"))
            }
        } finally {
            java.util.Locale.setDefault(saved)
        }
    }

    // --- adherence badge -----------------------------------------------------------

    @Test
    fun `only an as-needed schedule reads As needed, and a scheduled item with no figure says not enough history`() {
        // The server's 30-day adherence is null for a scheduled item nothing was due for yet
        // (created on a non-dose day, most of an every-12-weeks cycle) — it is not PRN. It reads
        // as the branch's one no-history vocabulary, never a blank badge; iOS pins the same
        // (`…SaysNotEnoughHistory`).
        // It now says WHY, from the server's fixed availability metadata.
        val monOnly = item("amlodipine", schedule = mondaysOnly).copy(
            adherence_availability = AdherenceAvailabilityOut("waiting", 15, "2026-09-21"),
        )
        assertFalse(takenAsNeeded(monOnly))
        assertEquals("Not enough history yet — adherence appears after 15 days", supplementAdherenceLabel(monOnly))
        assertEquals(ADHERENCE_BUILDING, supplementAdherencePill(monOnly))
        // No start date: never an arbitrary day count.
        val noStart = monOnly.copy(started_on = null, adherence_availability = null)
        assertEquals("Add a start date to show adherence.", supplementAdherenceLabel(noStart))
        val prn = item("Magnesium", kind = "supplement", schedule = asNeeded)
        assertTrue(takenAsNeeded(prn))
        assertEquals("As needed", supplementAdherenceLabel(prn))
        // A row from before schedules reads its legacy frequency.
        assertEquals("As needed", supplementAdherenceLabel(prn.copy(schedule = null, frequency = "as_needed")))
        assertEquals("75% (30d)", supplementAdherenceLabel(monOnly.copy(adherence_30d = 0.75)))
    }

    // --- the day a quick dose is filed under (Android integration) -------------------------

    @Test
    fun `a quick dose is filed on its schedule's own day`() {
        // A zoned schedule's dose is dated on that zone's calendar at the dose's instant — the day
        // its reminder is keyed on — whatever day the account's zone shows; a zoneless (legacy)
        // one on the day picked. 23:30Z on 09-09 is already 09-10 in Sydney.
        val sydney = item("amlodipine", schedule = daily(1).copy(tz = "Australia/Sydney"))
        assertEquals("2026-09-10", quickDoseDay(sydney, "2026-09-09T23:30:00Z", "2026-09-09"))
        // 23:30 in London on the 9th is already the 10th in Auckland.
        val auckland = item("amlodipine", schedule = daily(1).copy(tz = "Pacific/Auckland"))
        assertEquals("2026-09-10", quickDoseDay(auckland, "2026-09-09T22:30:00Z", "2026-09-09"))
        val legacy = item("amlodipine", schedule = daily(1))
        assertEquals("2026-09-09", quickDoseDay(legacy, "2026-09-09T23:30:00Z", "2026-09-09"))
        // An unreadable instant keeps the picked day rather than guessing.
        assertEquals("2026-09-09", quickDoseDay(sydney, "not-an-instant", "2026-09-09"))
    }

    // --- the sheet's count is the checklist's, never the list's doses_today (merge review) -------

    @Test
    fun `a dose saved offline counts in the sheet though the list says none were taken`() {
        // Offline, the list is the vault's copy: its doses_today never holds a queued dose. The
        // sheet counts the landed intakes (none here) plus the queue, so the dose just saved offline
        // reads "1 of 2 today", never "0 of 2 today" — which offered it again.
        val metformin = item("Metformin", schedule = daily(2), dosesToday = 0)
        val queued = regimenQueuedCounts(
            listOf(
                OfflineQueue.PendingWrite(
                    "k1", "supplement_intake", "fam", "supplements/metformin/log",
                    """{"taken_at":"2026-09-10T09:00:00Z"}""", 0,
                ),
            ),
            "fam",
            java.time.LocalDate.parse(today),
            listOf(metformin),
        )
        val taken = mapOf("metformin" to 0 + (queued["metformin"] ?: 0))
        assertEquals("1 of 2 today", quickDoseRows(listOf(metformin), today, taken).single().status)
    }

    @Test
    fun `an unknown count never reads as none taken`() {
        // The intakes read failed, is pending, or began before the last settled dose: a due item
        // says what the checklist says, never "0 of N". Not-due and as-needed rows need no count.
        assertEquals(
            listOf(QUICK_DOSE_COUNT_UNKNOWN, QUICK_DOSE_COUNT_UNKNOWN, "As needed", "Not due today")
                .sorted(),
            quickDoseRows(stack, today, null).map { it.status }.sorted(),
        )
        assertEquals("Might already be taken", QUICK_DOSE_COUNT_UNKNOWN)
    }
}
