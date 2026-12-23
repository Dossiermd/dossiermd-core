package com.dossiermd.ui

import com.dossiermd.data.*
import org.junit.Assert.*
import org.junit.Test

class PersonVitalStoriesTest {
    private fun reading(type: String, value: Double, unit: String = "mmHg") =
        canonicalReadingFixture(MeasurementOut(type, "person", type, unit, "2026-02-16T08:00:00Z", value))

    @Test fun `person cards omit cumulative and project mixed-unit decimated data`() {
        val cards = personVitalStories(listOf(reading("steps", 500.0, "steps"), reading("weight", 72.0, "kg"), reading("weight", 158.0, "lb")), emptyList(), emptyList())
        assertEquals(1,cards.size)
        assertEquals(2,cards.single().points.size)
    }

    @Test fun `a dense series draws its day buckets and keeps its newest reading as the figure`() {
        val days = listOf("2026-02-15" to 118.0, "2026-02-16" to 122.0).map { (day, mean) ->
            MeasurementDailyOut("person", "heart_rate", day = day, grain = "day", hour = -1, count = 200, n_total = 201, excluded_unconvertible = 1,
                mean = mean, min = mean, max = mean, total = mean * 200, unit = "bpm")
        }
        val story = personVitalStories(listOf(reading("heart_rate", 142.0, "bpm")), emptyList(), emptyList(), days = days).single()
        assertEquals("142", story.value)
        assertEquals(listOf(118.0, 122.0), story.points)
        assertTrue(story.note, story.note.contains("2 "))
        // Nothing could be read for the line: the figure stays and no line is invented.
        assertEquals(emptyList<Double>(), personVitalStories(listOf(reading("heart_rate", 142.0, "bpm")), emptyList(), emptyList(), days = emptyList()).single().points)
    }

    @Test fun `an aliased HbA1c formats its range with the analyte its value uses`() {
        // Review r3: the value used the result's analyte while the range used "hba1c", so a
        // hemoglobin_a1c result read 6.24% against a rounded 4.1-6.2.
        val panels = listOf(LabPanelOut("panel", "person", panel_type = "hba1c", panel_name = "HbA1c", collected_on = "2026-02-15",
            results = listOf(LabResultOut("result", "hemoglobin_a1c", value = 6.24, unit = "%", ref_low = 4.05, ref_high = 6.15, flag = "high"))))
        val story = personVitalStories(emptyList(), panels, emptyList()).single { it.lab }
        assertEquals("hemoglobin_a1c", story.analyte)
        assertEquals(formatLabValue("hemoglobin_a1c", 6.24, "%", "en-GB"), labResultNumber(panels[0].results[0], "en-GB"))
        assertEquals(formatLabValue("hemoglobin_a1c", 4.05, "%", "en-GB"), storyRangeValue(story, 4.05, "en-GB"))
        assertEquals(formatLabValue("hemoglobin_a1c", 6.15, "%", "en-GB"), storyRangeValue(story, 6.15, "en-GB"))
    }

    @Test fun `lab flag and personal reference band remain authoritative`() {
        val panels = listOf(LabPanelOut("panel", "person", panel_type = "hba1c", panel_name = "HbA1c", collected_on = "2026-02-15",
            results = listOf(LabResultOut("result", "hba1c", value = 6.8, unit = "%", ref_low = 4.0, ref_high = 7.0, flag = "normal"))))
        // The delivered personal target (systolic only) — the server resolved it.
        val own = testDelivered("mmHg", 110.0, 135.0, label = "Personal target")
        val cards = personVitalStories(listOf(reading("blood_pressure", 142.0).copy(value2 = 88.0,canonical_value2 = 88.0)), panels, emptyList()) { testPolicyFor(own, it) }
        assertEquals("142/88", cards[0].value)
        assertEquals("Above your range", cards[0].status)
        assertEquals(110.0 to 135.0, cards[0].range)
        assertEquals("HbA1c", cards[1].label)
        assertEquals("Normal", cards[1].status)
        assertTrue(cards[1].lab)
    }
    @Test fun `the HbA1c sparkline shades a band only when every result shares one range`() {
        // The newest report's range used to be shaded across older results
        // from other labs. Now one band only when `labTrendRanges` returns one.
        fun panel(id: String, date: String, value: Double, low: Double?, high: Double?, source: String? = null) =
            LabPanelOut(id, "person", panel_type = "hba1c", panel_name = "HbA1c", collected_on = date,
                results = listOf(LabResultOut("r-$id", "hba1c", value = value, unit = "%", ref_low = low, ref_high = high, flag = "normal", ref_source = source)))
        val differ = personVitalStories(emptyList(), listOf(panel("a", "2026-01-15", 5.9, 4.0, 6.0), panel("b", "2026-02-15", 6.1, 4.0, 5.6)), emptyList()).single { it.lab }
        assertNull(differ.sparkBand)
        // The card's own range text still names the newest result's range.
        assertEquals(4.0 to 5.6, differ.range)
        val shared = personVitalStories(emptyList(), listOf(panel("a", "2026-01-15", 5.9, 4.0, 5.6), panel("b", "2026-02-15", 6.1, 4.0, 5.6)), emptyList()).single { it.lab }
        assertEquals(4.0 to 5.6, shared.sparkBand)
        // A suggested range is never the same range as the report's, even with the same numbers.
        val mixed = personVitalStories(emptyList(), listOf(panel("a", "2026-01-15", 5.9, 4.0, 5.6, "suggested"), panel("b", "2026-02-15", 6.1, 4.0, 5.6, "report")), emptyList()).single { it.lab }
        assertNull(mixed.sparkBand)
        // A one-sided range is no band; a result with no range at all is none either.
        assertNull(personVitalStories(emptyList(), listOf(panel("a", "2026-01-15", 5.9, null, 5.6), panel("b", "2026-02-15", 6.1, null, 5.6)), emptyList()).single { it.lab }.sparkBand)
        assertNull(personVitalStories(emptyList(), listOf(panel("a", "2026-01-15", 5.9, null, null)), emptyList()).single { it.lab }.sparkBand)
    }

    @Test fun `the HbA1c card says when the newest result's range is a suggestion`() {
        // Wherever a result's range is shown, a suggested one says so — the
        // card's range is the NEWEST result's own, so it carries that result's own source.
        fun panels(newestSource: String?) = listOf(
            LabPanelOut("a", "person", panel_type = "hba1c", panel_name = "HbA1c", collected_on = "2026-01-15",
                results = listOf(LabResultOut("r-a", "hba1c", value = 5.9, unit = "%", ref_low = 4.0, ref_high = 6.0, flag = "normal", ref_source = "suggested"))),
            LabPanelOut("b", "person", panel_type = "hba1c", panel_name = "HbA1c", collected_on = "2026-02-15",
                results = listOf(LabResultOut("r-b", "hba1c", value = 6.1, unit = "%", ref_low = 4.0, ref_high = 5.6, flag = "high", ref_source = newestSource))),
        )
        fun card(newestSource: String?) = personVitalStories(emptyList(), panels(newestSource), emptyList()).single { it.lab }
        assertEquals("range 4.0–5.6 (suggested)", storyRangeText(card("suggested"), "en-GB"))
        // An older result's suggestion is not the newest result's source.
        assertEquals("range 4.0–5.6", storyRangeText(card("report"), "en-GB"))
        assertEquals("range 4.0–5.6", storyRangeText(card("user"), "en-GB"))
        assertEquals("range 4.0–5.6", storyRangeText(card(null), "en-GB"))
        // No range, no text — and so no suffix either.
        val bare = personVitalStories(emptyList(), listOf(LabPanelOut("c", "person", panel_type = "hba1c", panel_name = "HbA1c",
            collected_on = "2026-02-15", results = listOf(LabResultOut("r-c", "hba1c", value = 6.1, unit = "%", ref_source = "suggested")))), emptyList()).single { it.lab }
        assertNull(storyRangeText(bare, "en-GB"))
        // A measurement's band never carries a lab source.
        val bp = personVitalStories(listOf(reading("blood_pressure", 110.0).copy(value2 = 70.0, canonical_value2 = 70.0)), emptyList(), emptyList()) {
            testPolicyFor(testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0), it)
        }.single()
        assertEquals("systolic range 90–120", storyRangeText(bp, "en-GB"))
    }

    @Test fun `a measurement sparkline keeps its delivered band`() {
        val general = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        val card = personVitalStories(listOf(reading("blood_pressure", 110.0).copy(value2 = 70.0, canonical_value2 = 70.0)), emptyList(), emptyList()) { testPolicyFor(general, it) }.single()
        assertEquals(90.0 to 120.0, card.sparkBand)
    }

    @Test fun `a paired blood pressure is judged on both values`() {
        // 110/95 is not "Normal" — its diastolic is above its band.
        val general = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        val cards = personVitalStories(listOf(reading("blood_pressure", 110.0).copy(value2 = 95.0,canonical_value2 = 95.0)), emptyList(), emptyList()) { testPolicyFor(general, it) }
        assertEquals("110/95", cards.single().value)
        assertEquals("Above your range", cards.single().status)
        val inBand = personVitalStories(listOf(reading("blood_pressure", 110.0).copy(value2 = 70.0,canonical_value2 = 70.0)), emptyList(), emptyList()) { testPolicyFor(general, it) }
        assertEquals("Within your range", inBand.single().status)
    }

    @Test fun `an unavailable policy suppresses measurement status without suppressing lab evidence`() {
        val panels = listOf(LabPanelOut("panel", "person", panel_type = "hba1c", panel_name = "HbA1c", collected_on = "2026-02-15",
            results = listOf(LabResultOut("result", "hba1c", value = 6.8, unit = "%", ref_low = 4.0, ref_high = 7.0, flag = "normal"))))
        val readings = listOf(reading("blood_pressure", 142.0).copy(value2 = 88.0,canonical_value2 = 88.0))
        val cards = personVitalStories(readings, panels, null)
        val bp = cards.first { !it.lab }
        assertEquals("142/88", bp.value)
        assertEquals(listOf(142.0), bp.points)
        assertEquals(null to null, bp.range)
        assertEquals("", bp.status)
        assertEquals(com.dossiermd.ui.theme.Tone.MUTED, bp.tone)
        val lab = cards.first { it.lab }
        assertEquals(4.0 to 7.0, lab.range)
        assertEquals("Normal", lab.status)
        // Only a delivered policy authorises a status — never a local default.
        val general = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        assertEquals("Above your range", personVitalStories(readings, emptyList(), emptyList()) { testPolicyFor(general, it) }.single().status)
    }

}
