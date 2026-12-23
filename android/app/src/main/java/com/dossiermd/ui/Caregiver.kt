package com.dossiermd.ui

import com.dossiermd.data.CaregiverMemberRow
import com.dossiermd.data.UsageOut
import kotlin.math.roundToInt

// Twin: web/src/lib/caregiver.ts ↔ iOS UI/Caregiver.swift. Keep status/copy/capacity identical.
// The server counts; these helpers only present what it sent.
fun caregiverStatus(m: CaregiverMemberRow): String = when {
    m.critical_labs_recent > 0 || m.overdue_reminders > 0 || m.supplements_behind > 0 -> "attention"
    m.abnormal_labs_recent > 0 -> "review"
    m.supplements_tracked > 0 && (
        m.supplements_assessed == null || m.supplements_unassessed == null || m.supplements_unassessed > 0
    ) -> "coverage"
    m.labs_recent > 0 || m.appointments_tracked > 0 || m.supplements_tracked > 0 -> "clear"
    else -> "untracked"
}

fun caregiverStatusLabel(status: String): String = when (status) {
    "attention" -> "Needs attention"
    "review" -> "Results to review"
    "coverage" -> "Assessment incomplete"
    "clear" -> "No flagged issues"
    else -> "Not enough logged"
}

const val caregiverPercentCaption = "Lowest assessed item"

const val caregiverUntrackedTitle = "No tracking data yet"
const val caregiverUntrackedNote = "No appointments, recent lab results or scheduled regimen on record yet."
const val caregiverSoloNote = "Caregiver overview brings together the people you help care for."

// Nobody but the signed-in person in the overview. Decided from the overview alone: the family's
// plan and seats say who could be added, never who is there.
fun caregiverIsSolo(rows: List<CaregiverMemberRow>): Boolean = rows.all { it.is_self }

// The newest lab result and attended appointment, from dates already formatted for the reader.
// Null when there is neither: the server never says whether a private one exists.
fun caregiverLastRecorded(lab: String?, appointment: String?): String? =
    listOfNotNull(lab?.let { "Last lab result $it" }, appointment?.let { "Last appointment $it" })
        .joinToString(" · ").ifEmpty { null }

fun caregiverCoverageLine(m: CaregiverMemberRow): String {
    val tracked = m.supplements_tracked
    val items = if (tracked == 1) "item" else "items"
    if (tracked == 0) return "No scheduled regimen to assess"
    if (m.supplements_assessed == null || m.supplements_unassessed == null) {
        return "$tracked $items tracked; assessment coverage unavailable"
    }
    if (m.supplements_assessed == 0) return "$tracked $items tracked; none assessed yet"
    val coverage = if (m.supplements_unassessed > 0) "${m.supplements_unassessed} not yet assessed" else "all assessed"
    return "${m.supplements_behind} of $tracked $items behind; $coverage"
}

fun caregiverWindowLabel(days: Int): String = "Over the last $days ${if (days == 1) "day" else "days"}"

fun caregiverAdherenceValue(value: Double?): String = if (value == null) "—" else "${(value * 100).roundToInt()}%"

// Create capacity only; visibility and the action's demo/offline write gates stay with callers.
fun caregiverCanAddPerson(usage: UsageOut?, canEdit: Boolean): Boolean =
    usage != null && canEdit && (usage.member_seats == null || usage.members_used < usage.member_seats)

// The function screens the overview lists: whichever questionnaires the server's catalog
// returns in these categories, in catalog order, labelled by their short name. Never a
// fixed list of keys — an edition without an instrument simply has no row for it.
val CAREGIVER_SCREEN_CATEGORIES = listOf("cognition", "function", "falls")

fun caregiverScreens(catalog: List<com.dossiermd.data.QuestionnaireDefOut>): List<Pair<String, String>> =
    catalog.filter { it.category in CAREGIVER_SCREEN_CATEGORIES }.map { it.key to it.short_name }
