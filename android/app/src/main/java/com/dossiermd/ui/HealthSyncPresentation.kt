package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import java.time.Instant

/** A local completed-operation receipt, never inferred from the cumulative source total. */
internal data class HealthSyncPresentation(
    val account: String, val family: String, val member: String,
    val count: Int, val incremental: Boolean, val completedAt: Instant, val nights: Int = 0,
    val moreToSend: Boolean = false, val unread: Set<String> = emptySet(),
) {
    fun matches(session: Session): Boolean = account == session.me.id && family == session.activeFamilyId && member == session.selfMemberId
}

@Composable
internal fun HealthSyncHero(
    status: String, connected: Boolean, receipt: HealthSyncPresentation?,
    total: Int?, lastSynced: String?, loading: Boolean,
    // The two facts below are each correctly computed on their own (connection state; per-type
    // 7-day staleness in the grid) but read as contradictory shown apart, with nothing tying
    // them — a combined verdict here answers "is this actually working" at a glance.
    freshness: String? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(Modifier.fillMaxWidth().heightIn(min = 124.dp).testTag("health-sync-hero"),
        shape = MaterialTheme.shapes.large,
        color = toneTint(if (connected) Tone.SAGE else Tone.OCHRE),
        contentColor = MaterialTheme.colorScheme.onSurface) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(status.uppercase() + (freshness?.let { " · $it" } ?: ""), style = MaterialTheme.typography.labelMedium)
            if (receipt != null) {
                val nightsOnly = receipt.count == 0 && receipt.nights > 0
                Text((if (nightsOnly) receipt.nights else receipt.count).toString(), style = MaterialTheme.typography.headlineLarge)
                Text(if (nightsOnly) "Sleep sessions filed in last sync" else "Readings filed in last sync", style = MaterialTheme.typography.bodySmall)
                Text("${if (receipt.moreToSend) "Older data still to come" else if (receipt.incremental) "Incremental" else "Full import"} · ${if (receipt.moreToSend) "synced" else "completed"} ${fmtDateTime(receipt.completedAt.toString())}", style = MaterialTheme.typography.bodySmall)
            } else if (total != null) {
                Text(total.toString(), style = MaterialTheme.typography.headlineLarge)
                Text("Total readings encrypted and filed", style = MaterialTheme.typography.bodySmall)
                lastSynced?.let { Text("Last synced ${fmtDateTime(it)}", style = MaterialTheme.typography.bodySmall) }
            } else Text(if (loading) "Loading sync history…" else "Sync count unavailable", style = MaterialTheme.typography.bodySmall)
            content()
        }
    }
}

/**
 * How a Health Connect sync reports itself: what the SERVER accepted, and — only when they differ
 * — how many rows the device offered.
 *
 * `/measurements/batch` validates per row and SKIPS, returning 200, so a partial import used to
 * read as a complete one: the receipt counted rows read off the phone and the watermark then moved
 * past the skipped ones. Naming both figures is what tells a user a re-run is worth it.
 *
 * Sleep sessions and workouts upload one at a time and can fail on their own, so the figure also
 * names any that did not upload — "Synced 42 readings" over an import that lost a month of nights
 * is the same lie. A parenthesis, so it reads inside every sentence the figure is placed in. New
 * nights are named beside the readings, or alone when a sync brought no reading: a night is stored
 * only as a sleep entry, never as a reading.
 * Rows a connected cloud account supplies, rows the server already holds and rows that wait for the
 * family's keys are excluded from [submitted] by the sync and named in their own clauses, so none
 * of them reads as a partial import.
 */
internal fun healthSyncFigure(result: com.dossiermd.data.HealthSyncResult): String {
    val readings = if (result.submitted > result.count) {
        // Pluralise on the figure the noun actually follows: "1 of 9 readings", not "…reading".
        "${result.count} of ${result.submitted} ${if (result.submitted == 1) "reading" else "readings"}"
    } else {
        "${result.count} ${if (result.count == 1) "reading" else "readings"}"
    }
    val nights = result.sleepImported.takeIf { it > 0 }
        ?.let { "$it ${if (it == 1) "sleep session" else "sleep sessions"}" }
    val synced = when {
        nights == null -> readings
        result.count == 0 && result.submitted <= 0 -> nights
        else -> "$readings and $nights"
    }
    val missing = listOfNotNull(
        result.sleepFailed.takeIf { it > 0 }?.let { "$it ${if (it == 1) "sleep session" else "sleep sessions"}" },
        result.workoutsFailed.takeIf { it > 0 }?.let { "$it ${if (it == 1) "workout" else "workouts"}" },
    )
    // Twin: iOS App/MainViewModel.swift healthSyncFigure — same clauses, same order, same "; ".
    val clauses = listOfNotNull(
        missing.takeIf { it.isNotEmpty() }?.let { "${it.joinToString(" and ")} did not upload" },
        result.skippedCloud.takeIf { it > 0 }?.let { "$it skipped — a cloud connection supplies them" },
        result.skippedStored.takeIf { it > 0 }?.let { "$it already in your record, left as they are" },
        result.heldForKeys.takeIf { it > 0 }?.let { "$it waiting until your encryption keys are unlocked" },
    )
    return if (clauses.isEmpty()) synced else "$synced (${clauses.joinToString("; ")})"
}

/** Names what DossierMD refused, with its reason, or is empty. It would be refused again, so no sync waits for it. */
internal fun healthRefusedNote(result: com.dossiermd.data.HealthSyncResult): String {
    if (result.refused.isEmpty()) return ""
    val named = result.refused.take(3).joinToString("; ") { "${it.what} on ${fmtDate(it.day)}: ${it.reason.trimEnd('.')}" }
    val more = (result.refused.size - 3).takeIf { it > 0 }?.let { "; and $it more" }.orEmpty()
    return " Not accepted: $named$more."
}

/** Names the types Health Connect failed to hand over, or is empty. The sync keeps its place, so the next one reads them again. */
internal fun healthUnreadNote(result: com.dossiermd.data.HealthSyncResult): String =
    if (result.unread.isEmpty()) "" else " Health Connect couldn't hand over ${healthTypeNames(result.unread)} this time. The next sync tries again."

/** Type labels as a sentence names them: "Heart rate, Sleep and Weight". */
internal fun healthTypeNames(labels: Collection<String>): String {
    val names = healthCoverageDisplayOrder(labels.map { it to true }).map { (label, _) ->
        // Inside a sentence: "heart rate", but "SpO₂" and "BMR" as they are.
        healthCoverageDisplayLabel(label).let { if (it.take(3).drop(1).any(Char::isUpperCase)) it else it.replaceFirstChar(Char::lowercase) }
    }
    return if (names.size < 2) names.joinToString() else "${names.dropLast(1).joinToString(", ")} and ${names.last()}"
}

/** True when [message] only repeats the figure that the hero shows large. */
internal fun healthMessageRepeats(receipt: HealthSyncPresentation, message: String): Boolean {
    val figure = healthSyncFigure(com.dossiermd.data.HealthSyncResult(
        count = receipt.count, incremental = receipt.incremental, sleepImported = if (receipt.count == 0) receipt.nights else 0,
    ))
    return message == "Synced $figure." || message == "Synced $figure from Health Connect."
}

/** Says that the import has not come to its end, or is empty. */
internal fun healthMoreNote(result: com.dossiermd.data.HealthSyncResult): String =
    if (result.moreToSend) " Older data is still to come with the next sync." else ""

/** What a "Re-import" says. No later sync finishes one that missed something. Twin: iOS `healthReimportMessage`. */
internal fun healthReimportMessage(result: com.dossiermd.data.HealthSyncResult): String =
    "Re-imported ${healthSyncFigure(result)}." + (if (result.complete) "" else " Re-import again to get the rest.") + healthRefusedNote(result)

/**
 * True when a sync has something for [healthSyncFigure] to report: readings the server took, readings
 * it skipped, readings that wait for the family's keys, a new sleep session, or a sleep session or
 * workout that did not upload. Readings already in the record are no news: every sync reads a few days
 * again. The receipts used to key on
 * [com.dossiermd.data.HealthSyncResult.count] alone, so a sync that stored nothing but lost a night
 * said "Up to date", or on a first sync that no app had written to Health Connect, and the automatic
 * sync said nothing at all.
 */
internal fun healthSyncHasFigure(result: com.dossiermd.data.HealthSyncResult): Boolean =
    result.count > 0 || result.submitted > result.count ||
        result.sleepImported + result.sleepFailed + result.workoutsFailed + result.skippedCloud +
        result.heldForKeys > 0

/**
 * What a sync with no figure says, or null when it found no data at all. Rows already in the record
 * are not called up to date: without keys the server cannot see that a value changed, so it leaves
 * them as they are. Twin: iOS `healthSyncNothingNew`.
 */
internal fun healthSyncNothingNew(result: com.dossiermd.data.HealthSyncResult): String? = when {
    result.skippedStored == 1 -> "No new readings. 1 was already in your record and was left as it is."
    result.skippedStored > 1 ->
        "No new readings. ${result.skippedStored} were already in your record and were left as they are."
    result.unread.isNotEmpty() -> "No new readings."
    result.incremental || result.sleepFound -> "Up to date — no new readings since your last sync."
    else -> null
}
