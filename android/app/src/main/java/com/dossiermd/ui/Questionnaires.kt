package com.dossiermd.ui

import com.dossiermd.data.QuestionnaireBandOut
import com.dossiermd.data.QuestionnaireDefOut
import com.dossiermd.data.QuestionnaireItemFlagOut

// Shared client logic for clinical assessments (standardized questionnaires).
//
// TWIN: keep in lockstep with web `web/src/lib/questionnaires.ts`. The *scoring* is
// authoritative server-side (the server validates answers + computes the score on
// create — see app/services/questionnaire_catalog.py); this file holds only the
// presentation helpers both clients share: the severity → colour map and a *live
// preview* of the score/band as the user answers (purely cosmetic — the server's
// computed score is canonical and is what gets stored/displayed afterwards).

// A severity badge is now `StatusTag(label, severityTone(severity))` — a tone-tinted fill with
// foreground text. The six hard-coded (container, content) pairs it replaced were tone-on-tone at
// 12px, which is the pairing the redesign measured across the set and removed; on a screen where
// the band can read "Needs attention" beside a self-harm flag, it is the highest-stakes text in the
// app. Severity ranks a band by clinical concern (see Band.severity), NOT numeric direction — an
// ability scale (Katz/Lawton) maps full function to "none" and severe dependence to "high" — and
// `severityTone` in theme/ChartTokens.kt keeps that ramp.

/** One interpretive region shaded behind a score chart (MeasurementChart `scoreBands`).
 *  TWIN: web MeasurementChart's `scoreBands` prop. */
data class ScoreBand(val min: Double, val max: Double, val label: String, val severity: String?)

// The fill for a severity region behind a score chart is `severityBandFill(severity)` in
// theme/ChartTokens.kt — the same concern ramp as the badge, at a tint that stays behind the line,
// derived from the tone tokens so it follows the theme. TWIN: web `severityBandFill`, which should
// adopt the same derivation.

/** The band a score falls into (inclusive). Used for the live preview while answering;
 *  the stored interpretation comes from the server. */
fun bandForScore(def: QuestionnaireDefOut, score: Int): QuestionnaireBandOut? =
    def.bands.firstOrNull { score in it.min..it.max }

/** Live preview score = sum of the selected option values. */
fun previewScore(answers: Map<String, Int>): Int = answers.values.sum()

/** True once every question has an answer (so Save can enable). */
fun allAnswered(def: QuestionnaireDefOut, answers: Map<String, Int>): Boolean =
    def.questions.all { answers.containsKey(it.id) }

/** A short "who is this for" line built from the catalog's surfacing hints (sex / age
 *  band). Never a hard gate — purely a suggestion to surface the right instrument. */
fun audienceHint(def: QuestionnaireDefOut): String? {
    val parts = mutableListOf<String>()
    def.sex?.let { parts.add(if (it == "male") "Male" else "Female") }
    val lo = def.min_age
    val hi = def.max_age
    when {
        lo != null && hi != null -> parts.add("ages $lo–$hi")
        lo != null -> parts.add("ages $lo+")
        hi != null -> parts.add("up to age $hi")
    }
    return if (parts.isEmpty()) null else parts.joinToString(" · ")
}

// --- item-level risk flags -------------------------------------------------------------
//
// Some items matter on their own, whatever the total says: PHQ-9 item 9 and EPDS item 10
// (self-harm) are the standard examples. Bands alone could not express that, so answering
// PHQ-9 q9 "Nearly every day" and nothing else scored 3/27 and showed a green "Minimal
// depression" badge with no advice. The server computes and stores the fired flags; these
// are the LIVE-PREVIEW twins so the callout appears while answering, not only after saving.

/** Clinical concern, ascending. TWIN: backend `SEVERITY_RANK`, web `SEVERITY_RANK`. */
val SEVERITY_RANK: Map<String, Int> =
    mapOf("none" to 0, "low" to 1, "moderate" to 2, "high" to 3, "severe" to 4)

/** The instrument's item rules the given answers trip, in declaration order. An unanswered
 *  item never fires — no premature crisis callout halfway down a form. */
fun firedFlags(def: QuestionnaireDefOut, answers: Map<String, Int>): List<QuestionnaireItemFlagOut> =
    def.item_flags.filter { f -> (answers[f.question_id] ?: Int.MIN_VALUE) >= f.min_value }

/** `max(band, *flagSeverities)` over SEVERITY_RANK — a flag may only RAISE the badge, never
 *  lower it. Takes bare severities so it serves both the live preview (catalog item flags)
 *  and a stored result (assessment flags) without the DTO layer knowing about this one.
 *  TWIN: backend `severity_with_flags`, web `severityWithFlags`, iOS `severityWithFlags`. */
fun severityWithFlags(bandSeverity: String?, flagSeverities: List<String>): String? {
    var best = bandSeverity
    var bestRank = SEVERITY_RANK[bandSeverity] ?: -1
    for (s in flagSeverities) {
        val rank = SEVERITY_RANK[s] ?: -1
        if (rank > bestRank) {
            best = s
            bestRank = rank
        }
    }
    return best
}

/** A severe total brings up crisis lines only for these categories. TWIN: web and iOS. */
private val CRISIS_CATEGORIES = setOf("mental_health", "substance_use")

/** True when a fired flag asks for crisis resources, or the band is severe on a questionnaire
 *  they fit. An unknown category counts as fitting, so help is never withheld by mistake.
 *  TWIN: web `needsCrisisResources`, iOS `needsCrisisResources`. */
fun needsCrisisResources(anyCrisisFlag: Boolean, bandSeverity: String?, category: String?): Boolean =
    anyCrisisFlag || (bandSeverity == "severe" && (category == null || category in CRISIS_CATEGORIES))

/** The advice of the severe band a stored score falls into, or null for any other band.
 *  TWIN: web `severeAdvice`, iOS `severeAdvice`. */
fun severeAdvice(def: QuestionnaireDefOut?, score: Int): String? =
    def?.let { bandForScore(it, score) }?.takeIf { it.severity == "severe" }?.advice

// --- picker grouping -----------------------------------------------------------

/** Gate new takes without hiding definitions used for historical results.
 * TWIN: web/iOS `canStartQuestionnaire`. Missing fields in older catalogs remain available. */
fun canStartQuestionnaire(def: QuestionnaireDefOut): Boolean = def.available_for_new != false

/** Curated section order — common screens first, specialist ones after. Anything the
 *  catalog adds that is not listed sorts to the end. TWIN: web `CATEGORY_ORDER`. */
private val CATEGORY_ORDER =
    listOf(
        "mental_health",
        "substance_use",
        "risk",
        "respiratory",
        "digestive",
        "cognition",
        "function",
        "falls",
        "urology",
        "fitness",
    )

/** TWIN: web `CATEGORY_LABELS`. */
val CATEGORY_LABELS: Map<String, String> =
    mapOf(
        "mental_health" to "Mental health",
        "substance_use" to "Alcohol & drugs",
        "risk" to "Long-term risk",
        "respiratory" to "Breathing",
        "digestive" to "Gut & digestion",
        "cognition" to "Memory & thinking",
        "function" to "Daily living",
        "falls" to "Falls & balance",
        "urology" to "Urinary & prostate",
        "fitness" to "Training & recovery",
    )

fun categoryLabel(category: String): String =
    CATEGORY_LABELS[category]
        ?: category.replace('_', ' ').replaceFirstChar { it.uppercase() }

/** Group instruments by category in the curated order, preserving catalog order within a
 *  group. Sixteen instruments in one flat list is unusable. TWIN: web `groupByCategory`. */
fun groupByCategory(
    defs: List<QuestionnaireDefOut>
): List<Pair<String, List<QuestionnaireDefOut>>> =
    defs
        .groupBy { it.category }
        .toList()
        .sortedWith(
            compareBy(
                { CATEGORY_ORDER.indexOf(it.first).let { i -> if (i == -1) CATEGORY_ORDER.size else i } },
                { it.first },
            )
        )

/** Free-text filter over name, short name and description. Blank query = everything.
 *  TWIN: web `filterQuestionnaires`. */
fun filterQuestionnaires(
    defs: List<QuestionnaireDefOut>,
    query: String,
): List<QuestionnaireDefOut> {
    val q = query.trim().lowercase()
    if (q.isEmpty()) return defs
    return defs.filter { d ->
        listOf(d.name, d.short_name, d.description).any { it.lowercase().contains(q) }
    }
}
