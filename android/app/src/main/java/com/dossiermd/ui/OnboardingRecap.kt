package com.dossiermd.ui

// TWIN: web/src/lib/onboardingRecap.ts ↔ iOS UI/OnboardingRecap.swift — change all three together.
//
// The wizard's closing recap: what was saved during THIS run (never pre-existing records), grouped
// by kind. Pure — the composable that draws it is `OnboardingRecap` in OnboardingScreens.kt.

/** One thing saved during the wizard. [id] is blank when the write returned none (a queued
 *  offline write); [route] is the in-app route its Open button goes to. */
data class RecapItem(val kind: String, val id: String, val label: String, val route: String)

/** Keeps the run's saved items when the phone is turned. */
internal val RecapItemsSaver = androidx.compose.runtime.saveable.listSaver<androidx.compose.runtime.snapshots.SnapshotStateList<RecapItem>, String>(
    save = { items -> items.flatMap { listOf(it.kind, it.id, it.label, it.route) } },
    restore = { saved -> androidx.compose.runtime.mutableStateListOf<RecapItem>().apply { saved.chunked(4).forEach { add(RecapItem(it[0], it[1], it[2], it[3])) } } },
)

data class RecapGroup(val kind: String, val title: String, val items: List<RecapItem>)

/** Display order of the groups; a kind not listed here follows, in first-saved order. */
val RECAP_KIND_ORDER: List<String> = listOf(
    "member", "record", "measurement", "document",
    "medication", "lab", "relative", "invite", "device", "target",
)

val RECAP_KIND_TITLES: Map<String, String> = mapOf(
    "member" to "People",
    "record" to "Health records",
    "measurement" to "Measurements",
    "document" to "Documents",
    "medication" to "Medications",
    "lab" to "Lab results",
    "relative" to "Relatives",
    "invite" to "Invitations",
    "device" to "Connected devices",
    "target" to "Targets",
)

const val RECAP_NOTHING_SAVED = "Nothing was saved this time. You can add anything later from the menu."

/** Group [items] by kind in [RECAP_KIND_ORDER]. An item with an id already seen for its kind is
 *  dropped (a retried save must not list twice); a blank id is never collapsed. */
fun recapGroups(items: List<RecapItem>): List<RecapGroup> {
    val seen = mutableSetOf<Pair<String, String>>()
    val unique = items.filter { it.id.isBlank() || seen.add(it.kind to it.id) }
    val kinds = unique.map { it.kind }.distinct()
    val ordered = RECAP_KIND_ORDER.filter { it in kinds } + kinds.filter { it !in RECAP_KIND_ORDER }
    return ordered.map { kind ->
        RecapGroup(kind, RECAP_KIND_TITLES[kind] ?: kind.replaceFirstChar { it.uppercase() }, unique.filter { it.kind == kind })
    }
}
