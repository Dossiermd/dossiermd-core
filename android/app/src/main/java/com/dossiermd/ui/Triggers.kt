// TWIN: web/src/lib/triggers.ts
//
// Presentation helpers for the trigger / pattern-finder panel. The engine (odds ratios, FDR,
// tiers) is authoritative server-side — this file holds only presentation (tier tone/label/copy).
// Keep in lockstep with the web twin.
package com.dossiermd.ui

import com.dossiermd.data.TriggerFindingOut
import com.dossiermd.ui.theme.Tone

/** Tier → plain-language label. Neutral/informational, never alarmist. */
val TIER_LABEL: Map<String, String> = mapOf(
    "strong" to "Strong pattern",
    "possible" to "Possible pattern",
    "none" to "No pattern",
    "insufficient" to "Not enough data",
)

/**
 * The tone of a tier chip: ochre for a strong pattern, steel for a possible one, muted otherwise.
 *
 * Ochre means "worth a look", which is what a strong association is — it is explicitly not a
 * severity, and the copy alongside says "associated with" rather than "causes". Steel is
 * categorical and carries no weight at all. Was three hard-coded Tailwind hexes.
 */
fun tierTone(tier: String): Tone = when (tier) {
    "strong" -> Tone.OCHRE
    "possible" -> Tone.STEEL
    else -> Tone.MUTED
}

/** "associated with" phrasing for a finding — never "causes". */
fun associationPhrase(f: TriggerFindingOut): String {
    val or = f.odds_ratio ?: return "Not enough data yet"
    val dir = if (or >= 1) "more" else "less"
    val times = if (or >= 1) or else 1 / or
    return "Attacks were ${"%.1f".format(times)}× $dir likely after ${f.label.lowercase()}"
}

/** Names the metrics left out of an analysis for having too many readings; null for none.
 *  TWIN: web lib/triggers.ts ↔ iOS UI/Triggers.swift `tooManyReadings`. */
fun tooManyReadings(metrics: List<String>?): String? {
    val names = metrics.orEmpty().map(::seriesLabel)
    if (names.isEmpty()) return null
    val list = if (names.size == 1) names[0] else "${names.dropLast(1).joinToString(", ")} and ${names.last()}"
    return "$list had too many readings to include in this analysis."
}

/** Findings worth showing prominently (a real or suggestive association). */
fun isNotable(tier: String): Boolean = tier == "strong" || tier == "possible"
