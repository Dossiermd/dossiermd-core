package com.dossiermd.ui

import com.dossiermd.data.workoutSessionHistory
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import java.time.LocalDate
import java.time.ZoneOffset
import kotlinx.coroutines.withTimeoutOrNull

/** Exact analytics bypass the bounded/decimated generic vault. Paged to the collector budget. */
internal suspend fun loadExerciseHistory(
    repo: DossierMDRepository, family: String, member: String, today: LocalDate, cursor: String? = null,
): com.dossiermd.data.CollectedHistory<WorkoutSessionOut> =
    if (OfflineState.shortCircuit) throw java.io.IOException("Exact workout history is unavailable offline") else
    withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
        // Every page up to the collector's budget; the caller says when it stopped short.
        repo.rawApi.workoutSessionHistory(family, member, start = "1900-01-01", end = today.toString(), cursor = cursor)
            .let { w -> w.copy(items = w.items.filter { it.member_id == member && it.performed_on <= today.toString() }) }
    } ?: throw java.io.IOException("Workout history timed out")

internal suspend fun loadExerciseHeartRates(repo: DossierMDRepository, family: String, member: String, today: LocalDate): List<MeasurementOut> =
    if (OfflineState.shortCircuit) throw java.io.IOException("Exact heart-rate history is unavailable offline") else
    withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
        measurementFetchBounds(TimeRangeSel("custom", today.minusDays(89).toString(), today.toString())).let { measurementBounds -> repo.rawApi.measurements(family, member, metricType = "heart_rate",
            start = measurementBounds.start,
            end = measurementBounds.end, tz = measurementBounds.tz) }
            .filter { it.member_id == member && it.metric_type == "heart_rate" }
    } ?: throw java.io.IOException("Heart-rate history timed out")

internal data class ExerciseRecordRow(val name: String, val date: String, val weightKg: Double, val reps: Int)

/** Select the actual winning set, so record date, weight and reps cannot come from different sets. */
internal fun exerciseRecordRows(sessions: List<WorkoutSessionOut>): List<ExerciseRecordRow> =
    sessions.flatMap { session -> session.exercises.flatMap { exercise ->
        exercise.sets.filter { it.completed && it.set_type != "warmup" && (it.weight ?: 0.0) > 0 && (it.reps ?: 0) > 0 }
            .map { ExerciseRecordRow(exercise.name, session.performed_on, it.weight!!, it.reps!!) }
    } }.groupBy { it.name }.map { (_, rows) ->
        rows.maxWith(compareBy<ExerciseRecordRow> { it.weightKg }.thenBy { it.reps }.thenBy { it.date })
    }.sortedByDescending { it.date }

/** Calendar-week totals within the stated 90-day window, including genuine zero-workout weeks. */
internal fun exerciseWeeklyTotals(sessions: List<WorkoutSessionOut>, today: LocalDate, distance: Boolean): List<Double> {
    val start = today.minusDays(89)
    val valid = sessions.filter { it.performed_on >= start.toString() && it.performed_on <= today.toString() }
    val values = valid.groupBy { startOfWeekW(it.performed_on) }.mapValues { (_, rows) ->
        rows.sumOf { if(distance) sessionDistanceM(it) else sessionVolume(it) }
    }
    val first = LocalDate.parse(startOfWeekW(start.toString()))
    return generateSequence(first) { it.plusWeeks(1) }.takeWhile { it <= today }.map { values[it.toString()] ?: 0.0 }.toList()
}

@Composable
internal fun ExerciseTrendStrip(sessions: List<WorkoutSessionOut>, today: LocalDate, distance: Boolean) {
    val values = exerciseWeeklyTotals(sessions, today, distance)
    SectionCard(if(distance) "Distance · last 90 days" else "Training volume · 90 days") {
        HomeSparkline(values, if(distance) Tone.STEEL else Tone.TEAL)
        MutedText(if(distance) "Distance per week · ${if(UnitSystemPrefs.system == "imperial") "miles" else "km"}"
            else "Total tonnage per week · ${weightUnitW(UnitSystemPrefs.system)}")
        val total = values.sum()
        Text(if(distance) formatDistanceW(total) else formatVolumeW(total, UnitSystemPrefs.system),
            style = MaterialTheme.typography.titleMedium)
        MutedText("${fmtDate(today.minusDays(89).toString())} – ${fmtDate(today.toString())} · partial weeks at the edges")
    }
}

@Composable
internal fun ExerciseRecordsCard(sessions: List<WorkoutSessionOut>, onDetails: () -> Unit) {
    val rows = exerciseRecordRows(sessions).take(3)
    SectionCard("Personal records") {
        if(rows.isEmpty()) MutedText("No completed weighted sets yet.")
        rows.forEach { row ->
            RowItem(row.name, "${fmtDate(row.date)} · ${row.reps} reps",
                trailing = { Text("${trim(kgToDisplayWeight(row.weightKg, UnitSystemPrefs.system))} ${weightUnitW(UnitSystemPrefs.system)}",
                    style = MaterialTheme.typography.titleMedium) }, onClick = onDetails)
        }
        TextButton(onClick = onDetails) { Text("Progression & all records") }
    }
}

@Composable
internal fun ExerciseRecentRows(sessions: List<WorkoutSessionOut>, classes: Boolean = false, onOpen: (WorkoutSessionOut) -> Unit) {
    SectionCard(if(classes) "Classes" else "Recent workouts") {
        if(sessions.isEmpty()) MutedText(if(classes) "No classes logged yet." else "No workouts logged yet.")
        sessions.sortedByDescending { it.performed_on }.take(6).forEach { row ->
            RowItem(if(classes) row.class_name ?: row.title ?: activityLabelW(row.activity_type) else row.title ?: activityLabelW(row.activity_type),
                // "50 min" / "1 h 20" — the sleep twin's fmtDuration renders "0h 50m" here.
                listOfNotNull(formatSessionDurationW(sessionMinutes(row)), if(classes) row.studio else row.notes?.takeIf { it.isNotBlank() },
                    sessionDistanceM(row).takeIf { it > 0 }?.let(::formatDistanceW)).joinToString(" · "),
                trailing = { Text(fmtDate(row.performed_on), style = MaterialTheme.typography.labelSmall) },
                onClick = { onOpen(row) })
        }
    }
}

@Composable
internal fun ExerciseWearableSummary(sessions: List<WorkoutSessionOut>) {
    val synced = sessions.filter { it.source in setOf("device", "health_app", "health_connect", "wearable") }
    SectionCard("From your wearables") {
        if(synced.isEmpty()) MutedText("No device-sourced workout sessions recorded in this period.")
        else {
            Text("${synced.size} recorded session${if(synced.size == 1) "" else "s"}", style = MaterialTheme.typography.titleMedium)
            MutedText("Latest workout · ${fmtDate(synced.maxOf { it.performed_on })}")
        }
        // Measurement capture time is not a synchronization timestamp; app identity is not in WorkoutSessionOut.
    }
}

@Composable
internal fun ExerciseDateTile(date: String) {
    val day = runCatching { LocalDate.parse(feedDay(date)) }.getOrNull()
    Surface(shape = com.dossiermd.ui.theme.CardShape, color = MaterialTheme.colorScheme.secondaryContainer) {
        Column(Modifier.padding(Space.cardGap), horizontalAlignment = Alignment.CenterHorizontally) {
            Text(day?.dayOfWeek?.name?.take(3) ?: "—", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
            Text(day?.dayOfMonth?.toString() ?: "—", style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.onSurface)
        }
    }
}
