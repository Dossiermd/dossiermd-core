package com.dossiermd

import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.VoiceAction
import com.dossiermd.data.VoiceApplyOut
import com.dossiermd.data.VoiceFoodItem
import com.dossiermd.data.VoiceIntentCandidate
import com.dossiermd.data.VoiceIntentOut
import com.dossiermd.ui.clampDose
import com.dossiermd.ui.VoiceDraft
import com.dossiermd.ui.VoiceFoodDraft
import com.dossiermd.ui.VoiceLabels
import com.dossiermd.ui.doseAmountProblem
import com.dossiermd.ui.isVoiceOffline
import com.dossiermd.ui.occurredAtIso
import com.dossiermd.ui.selectSupplement
import com.dossiermd.ui.rescaleFoodItem
import com.dossiermd.ui.spokenCountNote
import com.dossiermd.ui.softPrompt
import com.dossiermd.ui.toAction
import com.dossiermd.ui.toApplyRequest
import com.dossiermd.ui.DECIMAL_HINT
import com.dossiermd.ui.measurementProblem
import com.dossiermd.ui.valid
import com.dossiermd.ui.voiceDraft
import com.dossiermd.ui.voiceDrafts
import com.dossiermd.ui.voiceUndoTargets
import com.dossiermd.ui.whenError
import com.dossiermd.ui.withKind
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/**
 * Pins the voice confirm card's pure logic (ui/VoiceCard.kt): the kind labels and headlines —
 * VERBATIM with iOS `VoiceCardTests.swift` and web `lib/voice.ts`, same vectors — plus the row
 * model: time bounds, the apply body, the Type picker, validation, the soft confirm, Undo.
 */
class VoiceCardTest {
    // ↔ web voiceDraft.test.ts ↔ iOS VoiceCardTests.swift: identical measurement vectors.
    @Test fun measurement_entry_uses_the_decimal_parser_and_registry_refusals() {
        data class Vector(val metric: String, val value: String, val value2: String, val unit: String, val problem: String?, val numeric: Double?)
        listOf(
            Vector("blood_glucose", "6,2", "", "mmol/L", null, 6.2),
            Vector("blood_glucose", "1.234,5", "", "mmol/L", DECIMAL_HINT, null),
            Vector("blood_glucose", "6e0", "", "mmol/L", DECIMAL_HINT, null),
            Vector("blood_glucose", "6,2", "", "cups", "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.", 6.2),
            Vector("blood_glucose", "1081.0920001", "", "mg/dL", "Enter Blood glucose between 5.40546 and 1081.092 mg/dL.", 1081.0920001),
            Vector("blood_pressure", "120,5", "80,5", "mmHg", null, 120.5),
            Vector("blood_pressure", "120", "1.234,5", "mmHg", DECIMAL_HINT, 120.0),
            Vector("blood_glucose", "6,2", "", "", null, 6.2),
            Vector("blood_glucose", "90,091", "", "MG/DL", null, 90.091),
            Vector("inr", "1,2", "", "", null, 1.2),
            Vector("temperature", "41,5", "", "°C", null, 41.5),
        ).forEach { v ->
            val d = voiceDraft(action("measurement"), 0, zone, today, false).copy(
                metricType = v.metric, value = v.value, value2 = v.value2, unit = v.unit,
            )
            assertEquals(v.problem, d.measurementProblem())
            assertEquals(v.problem == null, d.valid())
            assertEquals(v.numeric, d.toApplyRequest(zone, "Europe/London", now, false).value)
            if (v.metric == "blood_pressure" && v.problem == null) {
                assertEquals(80.5, d.toApplyRequest(zone, "Europe/London", now, false).value2)
            }
        }
        val fever = voiceDraft(action("measurement"), 0, zone, today, false).copy(metricType = "temperature", value = "41,5", unit = "°C")
        assertEquals("41,5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.", fever.softPrompt(null, zone, now))
    }

    // ↔ iOS VoiceCardTests.swift testClampDoseAtTheFieldLimit
    @Test fun `dose field truncates a long paste at 120 characters`() {
        val atLimit = "x".repeat(120)
        assertEquals(atLimit, clampDose(atLimit + "extra"))
        assertEquals(atLimit, clampDose(atLimit))
        assertEquals(" 500 mg ", clampDose(" 500 mg "))
        assertEquals("", clampDose(""))
    }

    private fun action(kind: String, who: String = "Alex") =
        VoiceAction(kind = kind, confidence = 0.9, summary = "", member_id = "m1", member_name = who)

    private val zone: ZoneId = ZoneId.of("Europe/London")
    private val today: LocalDate = LocalDate.parse("2026-09-28")
    private val now: Long = Instant.parse("2026-09-28T12:00:00Z").toEpochMilli()

    // ↔ web voiceDraft.test.ts ↔ iOS VoiceCardTests.swift
    private fun partialAction() = action("supplement").copy(
        supplement_id = "a", intake_dose = "1000 IU (half dose)",
        candidates = listOf(
            VoiceIntentCandidate("a", "Vitamin D3", "1000 IU (half dose)"),
            VoiceIntentCandidate("b", "Vitamin D2", "500 IU (half dose)"),
            VoiceIntentCandidate("c", "Fish Oil"),
        ),
    )
    private fun partialRow() = voiceDraft(partialAction(), 0, zone, today, false)

    // ↔ web voiceDraft.test.ts ↔ iOS VoiceCardTests.swift.
    @Test fun `food quantity correction retains the last valid nutrient basis`() {
        val item = VoiceFoodDraft("Rice", "1", "cup", "100", mapOf("calories" to 100.0, "protein_g" to 10.0, "fat_g" to null), null)
        for (raw in listOf("1e3", "", "0")) {
            val invalid = rescaleFoodItem(item, raw)
            assertEquals(raw, invalid.quantity)
            assertEquals(item.nutrients, invalid.nutrients)
            val corrected = rescaleFoodItem(invalid, "2,5")
            assertEquals(mapOf("calories" to 250.0, "protein_g" to 25.0, "fat_g" to null), corrected.nutrients)
            assertEquals("250", corrected.kcal)
            assertEquals(mapOf("calories" to 300.0, "protein_g" to 30.0, "fat_g" to null), rescaleFoodItem(corrected, "3").nutrients)
        }
    }

    @Test fun `partial dose prefills from action`() {
        assertEquals("1000 IU (half dose)", partialRow().dose)
    }
    @Test fun `candidate switch replaces even a manual dose edit`() {
        val d = partialRow().copy(dose = "750 IU").selectSupplement("b")
        assertEquals("b", d.supplementId)
        assertEquals("500 IU (half dose)", d.dose)
        assertEquals("", d.selectSupplement("c").dose)
    }
    @Test fun `manual dose edit is trimmed and blank omitted`() {
        val d = partialRow().copy(dose = " 750 IU ")
        assertEquals("750 IU", d.toApplyRequest(zone, "Europe/London", now, false).intake_dose)
        assertEquals("Log Vitamin D3 · 750 IU for Alex", VoiceLabels.headline(d.toAction(false)))
        assertNull(d.copy(dose = "  ").toApplyRequest(zone, "UTC", now, false).intake_dose)
    }
    @Test fun `usual dose is blank and omitted`() {
        val d = voiceDraft(action("supplement").copy(supplement_id = "a"), 0, zone, today, false)
        assertEquals("", d.dose)
        assertNull(d.toApplyRequest(zone, "UTC", now, false).intake_dose)
    }
    @Test fun `spoken count note is verbatim`() {
        assertEquals("You said two — this logs one dose. Log it again if you took both.", spokenCountNote(2))
        assertEquals("You said three — this logs one dose. Log it again for each one you took.", spokenCountNote(3))
        assertEquals("You said 4 — this logs one dose. Log it again for each one you took.", spokenCountNote(4))
        assertNull(spokenCountNote(1))
        assertNull(spokenCountNote(null))
    }
    @Test fun `type switch clears dose and only supplements send it`() {
        val d = partialRow().withKind("water", today)
        assertEquals("", d.dose)
        assertNull(d.copy(dose = "half dose").toApplyRequest(zone, "UTC", now, false).intake_dose)
    }
    @Test fun `top level action keeps dose count and candidate doses`() {
        val out = VoiceIntentOut(
            kind = "supplement", confidence = 0.9, transcript = "t", member_id = "m1", member_name = "Alex", summary = "",
            supplement_id = "a", intake_dose = "1000 IU (half dose)", spoken_count = 2,
            candidates = partialAction().candidates,
        )
        val d = voiceDrafts(out, zone, today, false).single()
        assertEquals("1000 IU (half dose)", d.dose)
        assertEquals(2, d.spokenCount)
        assertEquals("500 IU (half dose)", d.selectSupplement("b").dose)
    }

    @Test
    fun kind_labels_are_the_twin_vocabulary() {
        assertEquals(
            listOf(
                "Supplement / medication", "Measurement", "Water", "Sleep", "Dose", "Mood & journal",
                "Symptom", "Food", "Exercise", "Not recognised",
            ),
            listOf("supplement", "measurement", "water", "sleep", "dose", "journal", "symptom", "food", "exercise", "unknown")
                .map(VoiceLabels::kindLabel),
        )
        assertFalse("unknown" in VoiceLabels.LOGGABLE_KINDS)
        assertEquals(9, VoiceLabels.LOGGABLE_KINDS.size)
    }

    @Test fun `recorded dose is included in supplement headline`() {
        assertEquals(
            "Log Vitamin D3 · 1000 IU (half dose) for Alex",
            VoiceLabels.headline(action("supplement").copy(supplement_name = "Vitamin D3", intake_dose = "1000 IU (half dose)")),
        )
    }

    @Test
    fun headlines_match_the_twin_vectors() {
        assertEquals("Log Vitamin D3 for Alex", VoiceLabels.headline(action("supplement").copy(supplement_name = "Vitamin D3")))
        assertEquals(
            "Log Blood pressure 120/80 mmHg for Alex",
            VoiceLabels.headline(action("measurement").copy(metric_type = "blood_pressure", value = 120.0, value2 = 80.0, unit = "mmHg")),
        )
        assertEquals(
            "Log Weight 82.5 kg for Alex",
            VoiceLabels.headline(action("measurement").copy(metric_type = "weight", value = 82.5, unit = "kg")),
        )
        assertEquals(
            "Log Ketones 1.2 mmol/L for Alex",
            VoiceLabels.headline(action("measurement").copy(metric_type = "other", custom_metric = "Ketones", value = 1.2, unit = "mmol/L")),
        )
        assertEquals("Log 250 ml of water for Alex", VoiceLabels.headline(action("water").copy(value = 250.0)))
        assertEquals("Log 7h 30m of sleep for Alex", VoiceLabels.headline(action("sleep").copy(duration_min = 450)))
        assertEquals("Log 8h of sleep for Alex", VoiceLabels.headline(action("sleep").copy(duration_min = 480)))
        assertEquals("Log 45m of sleep for Alex", VoiceLabels.headline(action("sleep").copy(duration_min = 45)))
        assertEquals(
            "Log 8 units Novorapid for Alex",
            VoiceLabels.headline(action("dose").copy(dose_name = "Novorapid", dose_amount = 8.0, dose_unit = "units")),
        )
        assertEquals("Log Paracetamol for Alex", VoiceLabels.headline(action("dose").copy(dose_name = "Paracetamol")))
        assertEquals("Log mood 4/5 for Alex", VoiceLabels.headline(action("journal").copy(mood = 4)))
        assertEquals("Add a journal note for Alex", VoiceLabels.headline(action("journal").copy(journal_text = "tired")))
        assertEquals("Log Migraine · 6/10 for Alex", VoiceLabels.headline(action("symptom").copy(symptom_kind = "migraine", severity = 6)))
        assertEquals("Log Headache for Alex", VoiceLabels.headline(action("symptom").copy(symptom_kind = "headache")))
        val two = listOf(VoiceFoodItem(name = "banana"), VoiceFoodItem(name = "toast"))
        assertEquals("Log Lunch: 2 items for Alex", VoiceLabels.headline(action("food").copy(meal = "lunch", food_items = two)))
        assertEquals(
            "Log Breakfast: 1 item for Alex",
            VoiceLabels.headline(action("food").copy(meal = "breakfast", food_items = two.take(1))),
        )
        val run = action("exercise").copy(activity_type = "running", distance_m = 5000.0, duration_min = 28)
        assertEquals("Log Running · 5 km · 28 min for Alex", VoiceLabels.headline(run))
        assertEquals("Log Running · 3.1 mi · 28 min for Alex", VoiceLabels.headline(run, imperial = true))
        assertEquals("Log Yoga · 30 min for Alex", VoiceLabels.headline(action("exercise").copy(activity_type = "yoga", duration_min = 30)))
        assertEquals(VoiceLabels.UNKNOWN_FALLBACK, VoiceLabels.headline(action("unknown")))
        assertEquals(
            "Sounds like you didn't take it — nothing logged.",
            VoiceLabels.headline(action("unknown").copy(summary = "Sounds like you didn't take it — nothing logged.")),
        )
    }

    @Test
    fun the_unknown_fallback_is_verbatim() {
        assertEquals(
            "I didn't catch a loggable action — try rephrasing, e.g. “I took my vitamin D”, " +
                "“weight is 82 kilos”, or “slept 7 hours”.",
            VoiceLabels.UNKNOWN_FALLBACK,
        )
        assertEquals(VoiceLabels.UNKNOWN_FALLBACK, VoiceLabels.unknownText("  "))
    }

    @Test
    fun low_confidence_note_below_point_six_only_on_loggable_rows() {
        assertTrue(VoiceLabels.lowConfidence("measurement", 0.59))
        assertFalse(VoiceLabels.lowConfidence("measurement", 0.6))
        assertFalse(VoiceLabels.lowConfidence("unknown", 0.1))
    }

    @Test
    fun the_confirm_button_says_save_anyway_only_after_the_prompt_was_acknowledged() {
        assertEquals("Confirm & log", VoiceLabels.confirmLabel(anyPrompt = false, acknowledged = true))
        assertEquals("Confirm & log", VoiceLabels.confirmLabel(anyPrompt = true, acknowledged = false))
        assertEquals("Save anyway", VoiceLabels.confirmLabel(anyPrompt = true, acknowledged = true))
    }

    @Test
    fun rows_come_from_actions_in_spoken_order_with_times_in_the_account_zone() {
        val out = VoiceIntentOut(
            kind = "supplement", confidence = 0.9, transcript = "t", member_id = "m1", member_name = "Alex", summary = "",
            actions = listOf(
                action("supplement").copy(supplement_id = "s1", supplement_name = "Vitamin D3", occurred_at = "2026-09-27T07:30:00+00:00"),
                action("measurement").copy(metric_type = "weight", value = 82.0, unit = "kg"),
            ),
        )
        val rows = voiceDrafts(out, zone, today, imperial = false)
        assertEquals(listOf("supplement", "measurement"), rows.map { it.kind })
        assertEquals("2026-09-27", rows[0].date)
        assertEquals("08:30", rows[0].time) // BST
        assertEquals("", rows[1].date) // blank = now
        assertTrue(rows[0].personLocked)
        assertFalse(rows[1].personLocked)
    }

    @Test
    fun a_sleep_row_defaults_to_last_night_and_ignores_the_time() {
        val r = voiceDraft(action("sleep").copy(duration_min = 450), 0, zone, today, false)
        assertEquals("2026-09-27", r.nightOf)
        assertEquals("7", r.hours)
        assertEquals("30", r.minutes)
        assertNull(r.occurredAtIso(zone, now))
    }

    @Test
    fun when_blank_is_now_a_date_alone_is_midday_and_bounds_are_checked_before_the_server() {
        val base = voiceDraft(action("measurement").copy(metric_type = "weight", value = 82.0, unit = "kg"), 0, zone, today, false)
        assertNull(base.occurredAtIso(zone, now))
        assertEquals("2026-09-26T11:00:00Z", base.copy(date = "2026-09-26").occurredAtIso(zone, now))
        assertEquals("2026-09-28T06:15:00Z", base.copy(time = "07:15").occurredAtIso(zone, now))
        assertNull(base.copy(date = "2026-09-28").occurredAtIso(zone, now)) // today, no time = now
        assertEquals(VoiceLabels.FUTURE_TIME, base.copy(time = "18:00").whenError(zone, now))
        assertEquals(VoiceLabels.TOO_FAR_BACK, base.copy(date = "2026-08-20").whenError(zone, now))
        assertNull(base.copy(date = "2026-08-30", time = "09:00").whenError(zone, now))
        val sleep = voiceDraft(action("sleep").copy(duration_min = 400), 1, zone, today, false)
        assertEquals(VoiceLabels.FUTURE_TIME, sleep.copy(nightOf = "2026-09-29").whenError(zone, now))
        assertEquals(VoiceLabels.TOO_FAR_BACK, sleep.copy(nightOf = "2026-08-01").whenError(zone, now))
    }

    @Test
    fun the_type_picker_keeps_person_and_time_and_blanks_the_rest() {
        val r = voiceDraft(
            action("supplement").copy(supplement_name = "Headache", occurred_at = "2026-09-28T09:00:00Z"),
            3, zone, today, false,
        ).copy(memberId = "m2", memberName = "Emma")
        val s = r.withKind("symptom", today)
        assertEquals(3, s.key)
        assertEquals("m2", s.memberId)
        assertEquals("10:00", s.time)
        assertEquals("", s.supplementName)
        assertEquals("", s.symptomKind)
        assertTrue(s.checked)
        assertFalse(VoiceLabels.lowConfidence(s.kind, s.confidence))
        val w = r.withKind("water", today)
        assertEquals("other", w.metricType)
        assertEquals("hydration", w.customMetric)
        assertEquals("ml", w.unit)
    }

    @Test
    fun validation_per_kind() {
        fun row(kind: String) = voiceDraft(action(kind), 0, zone, today, false)
        assertFalse(row("unknown").valid())
        assertTrue(row("supplement").copy(supplementName = "Quercetin").valid())
        // The unit must be one of the metric's own units where it has a list.
        val weight = row("measurement").copy(metricType = "weight", value = "82")
        assertTrue(weight.copy(unit = "kilos").valid())
        assertFalse(weight.copy(unit = "cups").valid())
        assertTrue(weight.copy(unit = "kg").valid())
        assertFalse(row("measurement").copy(metricType = "blood_pressure", value = "120", unit = "mmHg").valid())
        assertTrue(row("measurement").copy(metricType = "blood_pressure", value = "120", value2 = "80", unit = "mmHg").valid())
        assertFalse(row("measurement").copy(metricType = "other", value = "3").valid())
        assertTrue(row("measurement").copy(metricType = "other", customMetric = "Ketones", value = "3").valid())
        for ((amount, ok) in listOf("0" to false, "-1" to false, "0,5" to true, " " to true)) {
            assertEquals(amount, ok, row("dose").copy(doseName = "Ibuprofen", doseAmount = amount).valid())
        }
        assertEquals("Enter a positive amount.", row("dose").copy(doseAmount = "0").doseAmountProblem())
        assertTrue(row("journal").copy(mood = 3).valid())
        assertFalse(row("journal").valid())
        val found = VoiceFoodDraft("banana", "1", "", "105", mapOf("calories" to 105.0), 0.95)
        val missing = VoiceFoodDraft("zzz", "1", "", "", null, null)
        assertTrue(row("food").copy(foodItems = listOf(found)).valid())
        assertFalse(row("food").copy(foodItems = listOf(found, missing)).valid()) // blocks Confirm
        assertTrue(row("exercise").copy(distance = "5").valid())
    }

    @Test
    fun the_apply_body_carries_the_zone_the_time_and_only_known_nutrients() {
        val food = voiceDraft(action("food").copy(meal = "lunch"), 0, zone, today, false).copy(
            foodItems = listOf(VoiceFoodDraft("banana", "2", "", "210", mapOf("calories" to 105.0, "protein_g" to null), 0.9)),
            time = "12:30",
        )
        val body = food.toApplyRequest(zone, "Europe/London", now, false)
        assertEquals("food", body.kind)
        assertEquals("Europe/London", body.tz)
        assertEquals("2026-09-28T11:30:00Z", body.occurred_at)
        assertEquals("lunch", body.meal)
        val item = body.food_items!!.single()
        assertEquals(mapOf("calories" to 210.0), item.nutrients) // the null dropped, kcal edited
        assertEquals(2.0, item.quantity, 0.0)

        val run = voiceDraft(action("exercise").copy(activity_type = "running"), 0, zone, today, true).copy(distance = "3", exerciseMinutes = "30")
        val rb = run.toApplyRequest(zone, "Europe/London", now, true)
        assertEquals(4828.032, rb.distance_m!!, 1e-6)
        assertEquals(30, rb.duration_min)

        val supp = voiceDraft(action("supplement").copy(supplement_name = "Quercetin"), 0, zone, today, false)
        assertEquals("Quercetin", supp.toApplyRequest(zone, "UTC", now, false).supplement_name)
        val bound = supp.copy(supplementId = "s1")
        assertNull(bound.toApplyRequest(zone, "UTC", now, false).supplement_name)

        val water = voiceDraft(action("water").copy(value = 250.0), 0, zone, today, false)
        val wb = water.toApplyRequest(zone, "UTC", now, false)
        assertEquals("other", wb.metric_type)
        assertEquals("hydration", wb.custom_metric)
        assertEquals("ml", wb.unit)
    }

    @Test
    fun a_candidate_pick_names_the_supplement_in_the_headline() {
        val r = voiceDraft(
            action("supplement").copy(
                candidates = listOf(VoiceIntentCandidate("a", "Vitamin D3"), VoiceIntentCandidate("b", "Vitamin B12")),
            ),
            0, zone, today, false,
        )
        assertEquals("a", r.supplementId)
        assertEquals("Log Vitamin B12 for Alex", VoiceLabels.headline(r.copy(supplementId = "b").toAction(false)))
    }

    @Test
    fun measurement_rows_run_the_log_dialog_soft_confirms() {
        val bp = voiceDraft(action("measurement").copy(metric_type = "blood_pressure", value = 80.0, value2 = 120.0, unit = "mmHg"), 0, zone, today, false)
        assertEquals("Diastolic is higher than systolic — did you swap them?", bp.softPrompt(null, zone, now))
        val prev = MeasurementOut(
            id = "p", member_id = "m1", metric_type = "weight", value = 82.0, unit = "kg",
            measured_at = "2026-09-27T08:00:00Z", canonical_value=82.0,canonical_unit="kg",canonical_status="ready",canonical_version=1,
        )
        val w = voiceDraft(action("measurement").copy(metric_type = "weight", value = 181.0, unit = "kg"), 0, zone, today, false)
        assertEquals("That's a big change from your last reading. Did you mean 181 lb?", w.softPrompt(prev, zone, now))
        assertNull(w.copy(value = "82.4").softPrompt(prev, zone, now))
        assertNull(voiceDraft(action("water").copy(value = 250.0), 0, zone, today, false).softPrompt(prev, zone, now))
    }

    @Test
    fun undo_targets_every_created_row_but_never_a_journal_merge() {
        val results = listOf(
            VoiceApplyOut(kind = "food", summary = "Logged", resource = "nutrition", created_ids = listOf("f1", "f2")),
            VoiceApplyOut(kind = "journal", summary = "Added to your journal", resource = "journal"),
            VoiceApplyOut(kind = "supplement", summary = "Logged", resource = "supplements", created_ids = listOf("i1")),
        )
        assertEquals(
            listOf("nutrition" to "f1", "nutrition" to "f2", "supplements" to "i1"),
            voiceUndoTargets(results),
        )
        assertEquals("Logged 3 items", VoiceLabels.savedMessage(results, replay = false))
        assertEquals("Added to your journal", VoiceLabels.savedMessage(results.subList(1, 2), replay = false))
        assertEquals("Logged", VoiceLabels.savedMessage(results.take(1), replay = false))
        assertEquals("Already logged", VoiceLabels.savedMessage(emptyList(), replay = true))
    }

    @Test
    fun the_voice_help_article_says_nothing_saves_until_you_confirm() {
        val article = com.dossiermd.ui.help.HELP_ARTICLES.first { it.slug == "voice-logging" }
        val text = article.body.joinToString("\n") { b ->
            when (b) {
                is com.dossiermd.ui.help.Block.Para -> b.text
                is com.dossiermd.ui.help.Block.Bullets -> b.items.joinToString("\n")
                is com.dossiermd.ui.help.Block.Callout -> b.text
                else -> ""
            }
        }
        assertTrue(text.contains("Nothing is saved until you tap Confirm & log."))
        assertTrue(text.contains("needs a connection"))
        // the old claim that the audio "never leaves the phone" via a PREFERENCE is gone —
        // what the article says now is true because the recogniser itself is on-device.
        assertTrue(text.contains("speech is recognised on the device"))
    }

    @Test
    fun a_transport_failure_reads_as_offline() {
        assertTrue(isVoiceOffline(java.net.UnknownHostException("x")))
        assertFalse(isVoiceOffline(IllegalStateException("x")))
        assertEquals(
            "Voice logging needs a connection. You can still log from the quick-log buttons.",
            VoiceLabels.OFFLINE,
        )
    }
}
