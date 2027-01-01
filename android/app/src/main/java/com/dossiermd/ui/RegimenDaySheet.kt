package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton

// TWIN: web components/RegimenDaySheet.tsx ↔ iOS UI/RegimenDaySheet.swift.
// Empty future windows have no picker. TWIN: iOS regimenHistoryDates; web IntakeHistory.
internal fun regimenHistoryDates(start: String, today: String): ClosedRange<String>? =
    if (start <= today) start..today else null

internal fun regimenInspectionTime(at: String?): String = at?.let { runCatching { fmtTime(java.time.Instant.parse(it).atZone(displayZone()).toLocalTime()) }.getOrNull() } ?: "Time not recorded"
/** One logged dose in the history: its time, plus the recorded dose when it differed.
 *  TWIN: iOS intakeHistoryLabel; web SupplementsPage IntakeHistory tooltip. */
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

/** Selection has no write callback; only the separate confirmation emits a concrete id. */
@Composable
internal fun RegimenDaySheet(
    date: String, personName: String, supplement: SupplementOut,
    history: Result<List<SupplementIntakeOut>>?, editable: Boolean,
    busy: Boolean, error: String?, onDismiss: () -> Unit, onRemove: (String) -> Unit, onRetry: (() -> Unit)? = null,
) {
    var removalId by remember(date, supplement.id, personName) { mutableStateOf<String?>(null) }
    val rows = history?.getOrNull()?.filter { it.taken_on == date }.orEmpty()
    val expected = doseTargetLabel(supplement, scheduleOf(supplement, date), date)
    val first = supplement.started_on ?: history?.getOrNull()?.filter { it.isTaken }?.minOfOrNull { it.taken_on } ?: date
    val outside = date < first || supplement.ended_on?.let { date > it } == true
    fun description(entry: SupplementIntakeOut): String = regimenRemovalDescription(
        regimenInspectionTime(entry.taken_at), personName, supplement.name, date, entry.dose,
        rows.indexOf(entry) + 1, rows.size, rows.count { regimenInspectionTime(it.taken_at) == regimenInspectionTime(entry.taken_at) } > 1,
        skipped = !entry.isTaken,
    )
    FormDialog(
        onDismissRequest = onDismiss,
        modifier = Modifier.testTag("regimen-day-sheet"),
        title = { Text("Dose history") },
        confirmButton = { TextButton(modifier = Modifier.heightIn(min = 44.dp), onClick = onDismiss) { Text("Go back") } },
        text = { Column(Modifier.heightIn(max = 460.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("$personName · ${supplement.name} · ${fmtDayHeading(date, includeYear = true)}")
            when {
                history == null -> Text("Loading dose history…")
                history.isFailure -> {
                    Text("Dose history is unavailable. Try again.")
                    onRetry?.let { TextButton(onClick = it, modifier = Modifier.heightIn(min = 44.dp)) { Text("Try again") } }
                }
                else -> {
                    Text(takenLabel(rows) + " · " + if (outside) "outside active period" else expected)
                    rows.forEach { entry ->
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(regimenInspectionTime(entry.taken_at).let { if (entry.isTaken) it else "Skipped · $it" })
                            entry.dose?.let { Text(it) }
                            if (editable) OutlinedButton(
                                enabled = !busy, onClick = { removalId = entry.id },
                                modifier = Modifier.heightIn(min = 44.dp).semantics { contentDescription = description(entry) },
                            ) { Text("Remove this entry") }
                        }
                    }
                }
            }
        } },
    )
    rows.find { it.id == removalId }?.takeIf { editable || busy }?.let { entry ->
        ConfirmDialog(title = "Remove this entry?", body = description(entry), confirmLabel = "Remove this entry", dismissLabel = "Go back",
            destructive = true, busy = busy, error = error,
            onDismiss = { removalId = null }, onConfirm = { if (editable && !busy) onRemove(entry.id) })
    }
}
