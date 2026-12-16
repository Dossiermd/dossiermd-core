import Foundation

// Port of the platform-neutral half of android ui/VoiceCapture.kt — the n-best split and the
// recogniser biasing list (pinned by DossierMDTests/VoiceCardTests.swift, same vectors as android
// VoiceCaptureTest.kt). The Android-only recogniser selection (`recognizerPlan`) has no twin: iOS
// always REQUIRES on-device recognition (`requiresOnDeviceRecognition = true`) or refuses.

/// Our own end-of-utterance timer: stop this long after the last result. The SAME number as
/// android `SILENCE_STOP_MS` (1600 ms).
let SILENCE_STOP_SECONDS: TimeInterval = 1.6

/// The recogniser's n-best list → the parse text + its alternatives: blanks and repeats dropped
/// (ignoring case), the first kept as `text`, at most 5 alternatives (the server's cap — more is
/// a 422). nil when nothing was heard. Twin: android `splitHypotheses`.
func splitHypotheses(_ results: [String]) -> (String, [String])? {
    var seen = Set<String>()
    var all: [String] = []
    for r in results {
        let t = r.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { continue }
        if seen.insert(t.lowercased()).inserted { all.append(t) }
    }
    guard let first = all.first else { return nil }
    return (first, Array(all.dropFirst().prefix(5)))
}

/// Words the parser understands, fed to the recogniser as a bias. Twin: android `VOICE_BIAS_WORDS`.
let VOICE_BIAS_WORDS: [String] = [
    "blood pressure", "weight", "kilos", "pounds", "stone", "glucose", "blood sugar", "heart rate",
    "pulse", "temperature", "oxygen", "SpO2", "steps", "water", "glasses", "slept", "sleep",
    "mood", "headache", "migraine", "breakfast", "lunch", "dinner", "snack", "ran", "walked",
    "cycled", "minutes", "hours", "over", "took", "units", "insulin",
]

/// The biasing list (`SFSpeechRecognitionRequest.contextualStrings`): the person's regimen names
/// first, then `VOICE_BIAS_WORDS`; trimmed, de-duplicated ignoring case, capped at 100. Twin:
/// android `biasingStrings` (RecognizerIntent.EXTRA_BIASING_STRINGS).
func biasingStrings(_ regimenNames: [String]) -> [String] {
    var seen = Set<String>()
    var out: [String] = []
    for s in regimenNames + VOICE_BIAS_WORDS {
        let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { continue }
        if seen.insert(t.lowercased()).inserted { out.append(t) }
    }
    return Array(out.prefix(100))
}
