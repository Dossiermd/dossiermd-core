import SwiftUI

// Port of android ui/Questionnaires.kt — keep in lockstep (see ios/PORTING.md).
//
// Shared client logic for clinical assessments (standardized questionnaires).
//
// TWIN: keep in lockstep with web `web/src/lib/questionnaires.ts`. The *scoring* is
// authoritative server-side (the server validates answers + computes the score on
// create — see app/services/questionnaire_catalog.py); this file holds only the
// presentation helpers both clients share: the severity → colour map and a *live
// preview* of the score/band as the user answers (purely cosmetic — the server's
// computed score is canonical and is what gets stored/displayed afterwards).

/// (container, content) colours for a severity badge. Severity ranks a band by
/// clinical concern (see Band.severity), NOT numeric direction — an ability scale
/// (Katz/Lawton) maps full function to "none" and severe dependence to "high", so
/// colour is always "more concern = warmer". Mirrors severityBadgeClass on web.
func severityColors(_ severity: String?) -> (Color, Color) {
    switch severity {
    case "severe": return (composeColor(0xFFFEE2E2), composeColor(0xFF991B1B))
    case "high": return (composeColor(0xFFFFEDD5), composeColor(0xFF9A3412))
    case "moderate": return (composeColor(0xFFFEF3C7), composeColor(0xFF92400E))
    case "low": return (composeColor(0xFFFEF9C3), composeColor(0xFF854D0E))
    case "none": return (composeColor(0xFFD1FAE5), composeColor(0xFF065F46))
    default: return (composeColor(0xFFE5E7EB), composeColor(0xFF374151))
    }
}

/// The band a score falls into (inclusive). Used for the live preview while answering;
/// the stored interpretation comes from the server.
func bandForScore(_ def: QuestionnaireDefOut, _ score: Int) -> QuestionnaireBandOut? {
    def.bands.first { score >= $0.min && score <= $0.max }
}

/// Live preview score = sum of the selected option values.
func previewScore(_ answers: [String: Int]) -> Int { answers.values.reduce(0, +) }

/// True once every question has an answer (so Save can enable).
func allAnswered(_ def: QuestionnaireDefOut, _ answers: [String: Int]) -> Bool {
    def.questions.allSatisfy { answers[$0.id] != nil }
}

/// A short "who is this for" line built from the catalog's surfacing hints (sex / age
/// band). Never a hard gate — purely a suggestion to surface the right instrument.
func audienceHint(_ def: QuestionnaireDefOut) -> String? {
    var parts: [String] = []
    if let sex = def.sex { parts.append(sex == "male" ? "Male" : "Female") }
    let lo = def.min_age
    let hi = def.max_age
    if let lo, let hi {
        parts.append("ages \(lo)–\(hi)")
    } else if let lo {
        parts.append("ages \(lo)+")
    } else if let hi {
        parts.append("up to age \(hi)")
    }
    return parts.isEmpty ? nil : parts.joined(separator: " · ")
}

// --- item-level risk flags -------------------------
//
// Some items matter on their own, whatever the total says: PHQ-9 item 9 and EPDS item 10
// (self-harm) are the standard examples. Bands alone could not express that, so answering
// PHQ-9 q9 "Nearly every day" and nothing else scored 3/27 and showed a green "Minimal
// depression" badge with no advice. The server computes and stores the fired flags; these
// are the LIVE-PREVIEW twins so the callout appears while answering, not only after saving.

/// Clinical concern, ascending. TWIN: backend `SEVERITY_RANK`, web/Android `SEVERITY_RANK`.
let SEVERITY_RANK: [String: Int] = [
    "none": 0, "low": 1, "moderate": 2, "high": 3, "severe": 4,
]

/// The instrument's item rules the given answers trip, in declaration order. An unanswered
/// item never fires — no premature crisis callout halfway down a form.
func firedFlags(_ def: QuestionnaireDefOut, _ answers: [String: Int]) -> [QuestionnaireItemFlagOut] {
    def.item_flags.filter { flag in
        guard let value = answers[flag.question_id] else { return false }
        return value >= flag.min_value
    }
}

/// `max(band, *flagSeverities)` over SEVERITY_RANK — a flag may only RAISE the badge, never
/// lower it. Takes bare severities so it serves both the live preview (catalog item flags)
/// and a stored result (assessment flags).
/// TWIN: backend `severity_with_flags`, web `severityWithFlags`, Android `severityWithFlags`.
func severityWithFlags(_ bandSeverity: String?, _ flagSeverities: [String]) -> String? {
    var best = bandSeverity
    var bestRank = bandSeverity.flatMap { SEVERITY_RANK[$0] } ?? -1
    for severity in flagSeverities {
        let rank = SEVERITY_RANK[severity] ?? -1
        if rank > bestRank {
            best = severity
            bestRank = rank
        }
    }
    return best
}

/// A severe total brings up crisis lines only for these categories. TWIN: web and Android.
private let CRISIS_CATEGORIES: Set<String> = ["mental_health", "substance_use"]

/// True when a fired flag asks for crisis resources, or the band is severe on a questionnaire
/// they fit. An unknown category counts as fitting, so help is never withheld by mistake.
/// TWIN: web `needsCrisisResources`, Android `needsCrisisResources`.
func needsCrisisResources(anyCrisisFlag: Bool, bandSeverity: String?, category: String?) -> Bool {
    if anyCrisisFlag { return true }
    return bandSeverity == "severe" && (category.map { CRISIS_CATEGORIES.contains($0) } ?? true)
}

/// The advice of the severe band a stored score falls into, or nil for any other band.
/// TWIN: web `severeAdvice`, Android `severeAdvice`.
func severeAdvice(_ def: QuestionnaireDefOut?, _ score: Int) -> String? {
    guard let def, let band = bandForScore(def, score), band.severity == "severe" else { return nil }
    return band.advice
}

// --- picker grouping ------------------------------------------------------------

/// Gate new takes without hiding definitions used for historical results.
/// TWIN: web/Android `canStartQuestionnaire`. Older catalogs omit the field.
func canStartQuestionnaire(_ def: QuestionnaireDefOut) -> Bool { def.available_for_new != false }

/// Curated section order — common screens first, specialist ones after. Anything the catalog
/// adds that is not listed sorts to the end. TWIN: web/Android `CATEGORY_ORDER`.
private let CATEGORY_ORDER = [
    "mental_health", "substance_use", "risk", "respiratory",
    "digestive", "cognition", "function", "falls", "urology", "fitness",
]

/// TWIN: web/Android `CATEGORY_LABELS`.
let CATEGORY_LABELS: [String: String] = [
    "mental_health": "Mental health",
    "substance_use": "Alcohol & drugs",
    "risk": "Long-term risk",
    "respiratory": "Breathing",
    "digestive": "Gut & digestion",
    "cognition": "Memory & thinking",
    "function": "Daily living",
    "falls": "Falls & balance",
    "urology": "Urinary & prostate",
    "fitness": "Training & recovery",
]

func categoryLabel(_ category: String) -> String {
    if let known = CATEGORY_LABELS[category] { return known }
    let spaced = category.replacingOccurrences(of: "_", with: " ")
    return spaced.prefix(1).uppercased() + spaced.dropFirst()
}

/// Group instruments by category in the curated order, preserving catalog order within a
/// group. Sixteen instruments in one flat list is unusable. TWIN: web `groupByCategory`.
func groupByCategory(_ defs: [QuestionnaireDefOut]) -> [(String, [QuestionnaireDefOut])] {
    var order: [String] = []
    var byCategory: [String: [QuestionnaireDefOut]] = [:]
    for def in defs {
        if byCategory[def.category] == nil { order.append(def.category) }
        byCategory[def.category, default: []].append(def)
    }
    let rank = { (c: String) -> Int in
        CATEGORY_ORDER.firstIndex(of: c) ?? CATEGORY_ORDER.count
    }
    return order
        .sorted { a, b in rank(a) != rank(b) ? rank(a) < rank(b) : a < b }
        .map { ($0, byCategory[$0] ?? []) }
}

/// Free-text filter over name, short name and description. Blank query = everything.
/// TWIN: web `filterQuestionnaires`, Android `filterQuestionnaires`.
func filterQuestionnaires(_ defs: [QuestionnaireDefOut], _ query: String) -> [QuestionnaireDefOut] {
    let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    if q.isEmpty { return defs }
    return defs.filter { def in
        [def.name, def.short_name, def.description].contains { $0.lowercased().contains(q) }
    }
}

/// Compose `Color(0xAARRGGBB)` literal parity.
private func composeColor(_ argb: UInt32) -> Color {
    Color(
        .sRGB,
        red: Double((argb >> 16) & 0xFF) / 255.0,
        green: Double((argb >> 8) & 0xFF) / 255.0,
        blue: Double(argb & 0xFF) / 255.0,
        opacity: Double((argb >> 24) & 0xFF) / 255.0
    )
}
