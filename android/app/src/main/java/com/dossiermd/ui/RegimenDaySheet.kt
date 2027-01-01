package com.dossiermd.ui

import com.dossiermd.data.SupplementIntakeOut

// TWIN: web components/RegimenDaySheet.tsx ↔ iOS UI/RegimenDaySheet.swift.
internal fun regimenInspectionTime(at: String?): String = at?.let { runCatching { fmtTime(java.time.Instant.parse(it).atZone(displayZone()).toLocalTime()) }.getOrNull() } ?: "Time not recorded"
/** One logged dose in the history: its time, plus the recorded dose when it differed.
 *  TWIN: iOS intakeHistoryLabel; web DoseHistory day cells. */
internal fun intakeHistoryLabel(entry: SupplementIntakeOut): String =
    doseChipLabel(regimenInspectionTime(entry.taken_at).replaceFirstChar { it.lowercase() }, entry.dose, !entry.isTaken)
/** A day's count in the history: "1 taken · 1 skipped". */
internal fun takenLabel(entries: List<SupplementIntakeOut>): String =
    entries.count { it.isTaken }.let { taken -> "$taken taken${skippedSuffix(entries.size - taken)}" }
/** A day's line in the recent-doses list: every dose, or only the count when none has a time or
 *  a recorded dose. TWIN: iOS intakeHistoryDetail. */
internal fun intakeHistoryDetail(entries: List<SupplementIntakeOut>): String =
    if (entries.all { it.isTaken && it.taken_at == null && it.dose.isNullOrBlank() }) "${entries.size} dose${if (entries.size == 1) "" else "s"}"
    else entries.sortedBy { it.taken_at ?: "" }.joinToString(", ") { intakeHistoryLabel(it) }
internal fun regimenRemovalDescription(time: String, person: String, item: String, date: String, amount: String?, position: Int, count: Int, duplicate: Boolean, skipped: Boolean = false): String =
    (if (time == "Time not recorded") "Remove the ${if (skipped) "skipped " else ""}dose with time not recorded" else "Remove the ${if (skipped) "skipped " else ""}$time dose") +
        " · $person · $item · ${fmtDate(date)}" +
        (if (duplicate) " · ${amount ?: "Amount not recorded"} · entry $position of $count" else "")
