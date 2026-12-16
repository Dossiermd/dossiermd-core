package com.dossiermd.ui

import java.util.Locale

// Voice CAPTURE decisions, kept pure so the JVM tests (VoiceCaptureTest) pin them without a device.
// Binding privacy rule: speech
// is recognised STRICTLY ON-DEVICE — `SpeechRecognizer.createOnDeviceSpeechRecognizer` (API 31+) or
// nothing. The network-capable `createSpeechRecognizer` is never used, on any API level.

/** What the mic can do on this phone. */
enum class RecognizerPlan {
    /** An on-device recogniser is there and (as far as we can tell) has its language. */
    ON_DEVICE,

    /** On-device recognition exists but this language's pack isn't installed; it can be
     *  downloaded (API 33+ `triggerModelDownload`). */
    NEEDS_LANGUAGE_PACK,

    /** The pack download is under way. */
    DOWNLOADING,

    /** No private recogniser: API < 31, no on-device support, or the language can't be had
     *  on-device. Type instead. */
    UNAVAILABLE,
}

/** The on-device language-pack state from `checkRecognitionSupport` (API 33+). [UNKNOWN] = not
 *  checked (API 31–32, or the check hasn't answered / failed). */
enum class PackState { INSTALLED, PENDING, DOWNLOADABLE, UNSUPPORTED, UNKNOWN }

/** The ONE decision on whether (and how) the mic works. */
fun recognizerPlan(sdkInt: Int, onDeviceAvailable: Boolean, packState: PackState): RecognizerPlan = when {
    sdkInt < 31 || !onDeviceAvailable -> RecognizerPlan.UNAVAILABLE
    // API 31–32 has no support check: try, and let the error mapping explain a failure.
    sdkInt < 33 -> RecognizerPlan.ON_DEVICE
    else -> when (packState) {
        PackState.INSTALLED, PackState.UNKNOWN -> RecognizerPlan.ON_DEVICE
        PackState.PENDING -> RecognizerPlan.DOWNLOADING
        PackState.DOWNLOADABLE -> RecognizerPlan.NEEDS_LANGUAGE_PACK
        PackState.UNSUPPORTED -> RecognizerPlan.UNAVAILABLE
    }
}

/** A language tag matches a pack when it is the same tag, or the same language ("en-GB" is served
 *  by an "en-US" pack only as a last resort — the exact tag is preferred). */
private fun matches(tag: String, packs: List<String>): Boolean {
    val lang = tag.substringBefore('-').lowercase(Locale.ROOT)
    return packs.any { it.equals(tag, ignoreCase = true) } ||
        packs.any { it.substringBefore('-').lowercase(Locale.ROOT) == lang }
}

/** `RecognitionSupport` (API 33+) → the pack state for [languageTag]. */
fun packStateFor(
    languageTag: String,
    installed: List<String>,
    pending: List<String>,
    supported: List<String>,
): PackState = when {
    matches(languageTag, installed) -> PackState.INSTALLED
    matches(languageTag, pending) -> PackState.PENDING
    matches(languageTag, supported) -> PackState.DOWNLOADABLE
    else -> PackState.UNSUPPORTED
}

/** Our own end-of-utterance timer: stop this long after the last partial result, in addition to
 *  the recogniser's endpointing (which cuts off "blood pressure… 120 over 80" on some phones).
 *  The SAME number as iOS `SpeechCapture` (1.6 s). */
const val SILENCE_STOP_MS = 1_600L

/** What we ask the recogniser to wait for before it decides the utterance is complete. */
const val RECOGNIZER_SILENCE_MS = 2_000L

/** How many hypotheses to ask for (the first plus the server's cap of 5 alternatives). */
const val MAX_HYPOTHESES = 5

/** The recogniser's n-best list → the parse text + its alternatives: blanks and repeats dropped,
 *  the first kept as `text`, at most 5 alternatives (the server's cap — more is a 422). Null when
 *  nothing was heard. Twin: iOS `splitHypotheses`. */
fun splitHypotheses(results: List<String>): Pair<String, List<String>>? {
    val seen = LinkedHashMap<String, String>()
    for (r in results) {
        val t = r.trim()
        if (t.isNotEmpty()) seen.putIfAbsent(t.lowercase(Locale.ROOT), t)
    }
    val all = seen.values.toList()
    if (all.isEmpty()) return null
    return all.first() to all.drop(1).take(5)
}

/** Words the parser understands, fed to the recogniser as a bias so it prefers "glucose" over
 *  "blue coats". Twin: iOS `VOICE_BIAS_WORDS`. */
val VOICE_BIAS_WORDS = listOf(
    "blood pressure", "weight", "kilos", "pounds", "stone", "glucose", "blood sugar", "heart rate",
    "pulse", "temperature", "oxygen", "SpO2", "steps", "water", "glasses", "slept", "sleep",
    "mood", "headache", "migraine", "breakfast", "lunch", "dinner", "snack", "ran", "walked",
    "cycled", "minutes", "hours", "over", "took", "units", "insulin",
)

/** The biasing list: the person's regimen names first (the words recognisers most often mishear),
 *  then [VOICE_BIAS_WORDS]; trimmed, de-duplicated ignoring case, capped at 100. Twin: iOS
 *  `biasingStrings` (SFSpeechRecognitionRequest.contextualStrings). */
fun biasingStrings(regimenNames: List<String>): List<String> {
    val seen = LinkedHashMap<String, String>()
    for (s in regimenNames + VOICE_BIAS_WORDS) {
        val t = s.trim()
        if (t.isNotEmpty()) seen.putIfAbsent(t.lowercase(Locale.ROOT), t)
    }
    return seen.values.take(100)
}

// SpeechRecognizer error codes (android.speech.SpeechRecognizer constants — copied as plain ints so
// this stays pure and so a code newer than the device's API still maps).
internal const val ERR_NETWORK_TIMEOUT = 1
internal const val ERR_NETWORK = 2
internal const val ERR_AUDIO = 3
internal const val ERR_SERVER = 4
internal const val ERR_CLIENT = 5
internal const val ERR_SPEECH_TIMEOUT = 6
internal const val ERR_NO_MATCH = 7
internal const val ERR_RECOGNIZER_BUSY = 8
internal const val ERR_INSUFFICIENT_PERMISSIONS = 9
internal const val ERR_TOO_MANY_REQUESTS = 10
internal const val ERR_SERVER_DISCONNECTED = 11
internal const val ERR_LANGUAGE_NOT_SUPPORTED = 12
internal const val ERR_LANGUAGE_UNAVAILABLE = 13

/** How a recogniser error is shown. [canRetry] = offer "Try again"; [offerPackDownload] = offer
 *  the one-time offline pack download (API 33+ only). */
data class SpeechErrorInfo(
    val message: String,
    val canRetry: Boolean = true,
    val offerPackDownload: Boolean = false,
)

/** A transient hiccup we retry once by ourselves before saying anything. */
fun shouldAutoRetry(code: Int, attempt: Int): Boolean =
    attempt == 0 && (code == ERR_RECOGNIZER_BUSY || code == ERR_SERVER_DISCONNECTED)

/** SpeechRecognizer error code → what the user sees. */
fun speechErrorMessage(code: Int, sdkInt: Int): SpeechErrorInfo = when (code) {
    ERR_NO_MATCH -> SpeechErrorInfo("Didn't catch that — try again or type it.")
    ERR_SPEECH_TIMEOUT -> SpeechErrorInfo("Didn't hear anything — try again or type it.")
    ERR_INSUFFICIENT_PERMISSIONS ->
        SpeechErrorInfo("Microphone access denied — type your log instead.", canRetry = false)
    ERR_TOO_MANY_REQUESTS -> SpeechErrorInfo("Speech recognition is busy — wait a moment, then try again.")
    ERR_RECOGNIZER_BUSY, ERR_SERVER_DISCONNECTED ->
        SpeechErrorInfo("Speech recognition was interrupted — try again.")
    ERR_LANGUAGE_NOT_SUPPORTED -> SpeechErrorInfo(
        "Offline speech on this phone doesn't support your language — type your log instead.",
        canRetry = false,
    )
    ERR_LANGUAGE_UNAVAILABLE -> SpeechErrorInfo(
        if (sdkInt >= 33) {
            "The offline speech pack for your language isn't installed yet."
        } else {
            "The offline speech pack for your language isn't installed — type your log instead."
        },
        canRetry = sdkInt >= 33,
        offerPackDownload = sdkInt >= 33,
    )
    ERR_AUDIO -> SpeechErrorInfo("Couldn't use the microphone — try again or type it.")
    ERR_CLIENT -> SpeechErrorInfo("Couldn't start listening — try again or type it.")
    ERR_NETWORK, ERR_NETWORK_TIMEOUT, ERR_SERVER ->
        SpeechErrorInfo("Offline speech isn't ready right now — try again or type it.")
    else -> SpeechErrorInfo("Couldn't hear that — try again or type your log instead.")
}
