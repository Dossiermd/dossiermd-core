package com.dossiermd.ui

import com.dossiermd.data.AssessmentOut
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.severityTone
import org.junit.Assert.assertEquals
import org.junit.Test

class TrendSeverityRegressionTest {
    private fun summary(severity: String?, band: String? = severity) = assessmentsSummary(
        listOf(AssessmentOut("a", "m", "phq15", "2026-10-08", 23, 30,
            "High somatic symptom burden", severity, band, answers = emptyMap(), created_at = "2026-10-08")), emptyMap(),
    )

    @Test fun highSummaryUsesCanonicalConcernTone() = assertEquals(Tone.CLAY, summary("high").tag?.second)
    @Test fun unknownSummaryRemainsNeutral() = assertEquals(Tone.MUTED, summary("future_band").tag?.second)
    @Test fun raisedSeverityNeverReturnsToTheLowerBandTone() = assertEquals(Tone.CLAY, summary("high", "none").tag?.second)
    // Android's aliases `critical`/`moderately_severe` (CLAY) and `mild` (OCHRE) currently
    // diverge from the iOS/web questionnaire presenters, which show them neutral. Tracked as an issue.
    @Test fun canonicalToneRecognizesExistingSevereVocabulary() {
        listOf("severe", "high", "critical", "moderately_severe").forEach { assertEquals(it, Tone.CLAY, severityTone(it)) }
        listOf("moderate", "low", "mild").forEach { assertEquals(it, Tone.OCHRE, severityTone(it)) }
        assertEquals(Tone.SAGE, severityTone("none"))
        assertEquals(Tone.MUTED, severityTone(null))
    }

}
