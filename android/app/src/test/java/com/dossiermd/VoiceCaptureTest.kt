package com.dossiermd

import com.dossiermd.ui.PackState
import com.dossiermd.ui.RecognizerPlan
import com.dossiermd.ui.SILENCE_STOP_MS
import com.dossiermd.ui.VOICE_BIAS_WORDS
import com.dossiermd.ui.biasingStrings
import com.dossiermd.ui.packStateFor
import com.dossiermd.ui.recognizerPlan
import com.dossiermd.ui.shouldAutoRetry
import com.dossiermd.ui.speechErrorMessage
import com.dossiermd.ui.splitHypotheses
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Pins the voice capture decisions (ui/VoiceCapture.kt). The privacy rule is the first
 * test: no plan ever leads to a network recogniser — below API 31, or without on-device support,
 * the mic is simply unavailable. `splitHypotheses`/`biasingStrings` are twins of iOS
 * `VoiceCardTests.swift` (same vectors).
 */
class VoiceCaptureTest {
    @Test
    fun no_private_recogniser_means_no_mic() {
        for (sdk in 26..30) {
            for (pack in PackState.entries) {
                assertEquals(RecognizerPlan.UNAVAILABLE, recognizerPlan(sdk, true, pack))
            }
        }
        assertEquals(RecognizerPlan.UNAVAILABLE, recognizerPlan(34, false, PackState.INSTALLED))
        assertEquals(RecognizerPlan.UNAVAILABLE, recognizerPlan(34, true, PackState.UNSUPPORTED))
    }

    @Test
    fun api_31_and_32_try_on_device_and_33_plus_follow_the_pack() {
        assertEquals(RecognizerPlan.ON_DEVICE, recognizerPlan(31, true, PackState.UNKNOWN))
        assertEquals(RecognizerPlan.ON_DEVICE, recognizerPlan(32, true, PackState.UNKNOWN))
        assertEquals(RecognizerPlan.ON_DEVICE, recognizerPlan(33, true, PackState.INSTALLED))
        assertEquals(RecognizerPlan.ON_DEVICE, recognizerPlan(33, true, PackState.UNKNOWN))
        assertEquals(RecognizerPlan.NEEDS_LANGUAGE_PACK, recognizerPlan(33, true, PackState.DOWNLOADABLE))
        assertEquals(RecognizerPlan.DOWNLOADING, recognizerPlan(35, true, PackState.PENDING))
    }

    @Test
    fun the_pack_state_prefers_the_exact_tag_then_the_language() {
        assertEquals(PackState.INSTALLED, packStateFor("en-GB", listOf("en-GB"), emptyList(), listOf("en-GB")))
        assertEquals(PackState.INSTALLED, packStateFor("en-AU", listOf("en-US"), emptyList(), emptyList()))
        assertEquals(PackState.PENDING, packStateFor("de-DE", listOf("en-US"), listOf("de-DE"), listOf("de-DE")))
        assertEquals(PackState.DOWNLOADABLE, packStateFor("fr-FR", listOf("en-US"), emptyList(), listOf("fr-FR")))
        assertEquals(PackState.UNSUPPORTED, packStateFor("cy-GB", listOf("en-US"), emptyList(), listOf("fr-FR")))
    }

    @Test
    fun hypotheses_split_into_text_and_at_most_five_alternatives() {
        assertNull(splitHypotheses(listOf(" ", "")))
        assertEquals(
            "took my vitamin d" to listOf("took my vitamin b", "took my vitamin e"),
            splitHypotheses(listOf(" took my vitamin d ", "took my vitamin b", "Took my vitamin D", "", "took my vitamin e")),
        )
        val many = (1..8).map { "h$it" }
        assertEquals("h1" to listOf("h2", "h3", "h4", "h5", "h6"), splitHypotheses(many))
    }

    @Test
    fun biasing_puts_regimen_names_first_deduplicated_and_capped() {
        val b = biasingStrings(listOf(" Metformin ", "Vitamin D3", "metformin", "", "Weight"))
        assertEquals(listOf("Metformin", "Vitamin D3", "Weight"), b.take(3))
        assertEquals(1, b.count { it.equals("weight", ignoreCase = true) })
        assertEquals(VOICE_BIAS_WORDS.size + 2, b.size)
        assertEquals(100, biasingStrings((1..150).map { "item $it" }).size)
    }

    @Test
    fun errors_map_to_specific_copy_and_transient_ones_retry_once() {
        assertTrue(shouldAutoRetry(8, 0))
        assertTrue(shouldAutoRetry(11, 0))
        assertFalse(shouldAutoRetry(8, 1))
        assertFalse(shouldAutoRetry(7, 0))
        assertEquals("Didn't catch that — try again or type it.", speechErrorMessage(7, 34).message)
        assertEquals("Didn't hear anything — try again or type it.", speechErrorMessage(6, 34).message)
        assertEquals("Speech recognition is busy — wait a moment, then try again.", speechErrorMessage(10, 34).message)
        assertFalse(speechErrorMessage(9, 34).canRetry)
        assertFalse(speechErrorMessage(12, 34).canRetry)
        assertTrue(speechErrorMessage(13, 33).offerPackDownload)
        assertFalse(speechErrorMessage(13, 32).offerPackDownload)
        assertTrue(speechErrorMessage(3, 34).canRetry)
    }

    @Test
    fun the_silence_timer_matches_ios() {
        assertEquals(1_600L, SILENCE_STOP_MS)
    }
}
