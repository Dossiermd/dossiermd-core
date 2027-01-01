package com.dossiermd.ui

import com.dossiermd.ui.design.Button
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MetricRangeUpsert
import com.dossiermd.data.SocialHistoryOut
import com.dossiermd.data.SocialHistoryUpdate
import com.dossiermd.data.WeightGoalOut
import com.dossiermd.data.WeightGoalUpdate
import com.dossiermd.data.orNull
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlinx.coroutines.launch
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionReadError

// Twin of web/src/components/SocialHistoryCard.tsx. The "social history" every clinician asks
// about: smoking (with a smoke-free streak), typical alcohol, and PRIVATE substance-use notes
// that NEVER leave through reports/shares (the backend enforces it; the card says so).

private val SMOKING_LABELS =
    mapOf("never" to "Never smoked", "former" to "Former smoker", "current" to "Current smoker")

private fun smokingLabel(s: String): String =
    SMOKING_LABELS[s] ?: s.replaceFirstChar { it.uppercase() }

/** Days since a former smoker's quit date — the streak that keeps quitting sticky. */
private fun smokeFreeDays(h: SocialHistoryOut): Int? {
    if (h.smoking_status != "former" || h.smoking_quit_date.isNullOrBlank()) return null
    return runCatching {
            val quit = java.time.LocalDate.parse(h.smoking_quit_date)
            java.time.temporal.ChronoUnit.DAYS.between(quit, todayDate()).toInt()
        }
        .getOrNull()
        ?.takeIf { it >= 0 }
}

private fun numStr(d: Double?): String {
    if (d == null) return ""
    return if (d == d.toLong().toDouble()) d.toLong().toString() else d.toString()
}

private fun isEmptySocial(h: SocialHistoryOut): Boolean =
    h.smoking_status.isNullOrBlank() &&
        h.alcohol_units_per_week == null &&
        h.alcohol_notes.isNullOrBlank() &&
        h.drug_use_notes.isNullOrBlank()

@Composable
fun SocialHistorySection(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    editable: Boolean,
) {
    var refresh by remember { mutableStateOf(0) }
    val state by load(Pair(memberId, refresh)) { repo.api.socialHistory(familyId, memberId) }
    val h = state?.getOrNull()
    var editOpen by remember { mutableStateOf(false) }

    SectionCard(
        "Social history",
        action = {
            if (editable && h != null) {
                IconButton(onClick = { editOpen = true }) {
                    Icon(Icons.Outlined.Edit, contentDescription = "Edit social history")
                }
            }
        },
    ) {
        when {
            state == null -> MutedText("Loading…")
            h == null -> MutedText("Couldn't load social history.")
            isEmptySocial(h) ->
                MutedText(
                    "Smoking status, typical alcohol intake, and private substance-use notes — " +
                        "the \"social history\" every clinician asks about."
                )
            else ->
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    h.smoking_status?.takeIf { it.isNotBlank() }?.let { st ->
                        val bits = buildList {
                            add(smokingLabel(st))
                            h.cigarettes_per_day?.let { add("${numStr(it)}/day") }
                            h.smoking_years?.let { add("${numStr(it)} yrs") }
                            smokeFreeDays(h)?.let { add("$it days smoke-free") }
                        }
                        Text(bits.joinToString(" · "), fontWeight = FontWeight.Medium)
                    }
                    h.alcohol_units_per_week?.let {
                        val note = h.alcohol_notes?.takeIf { n -> n.isNotBlank() }?.let { n -> " · $n" } ?: ""
                        Text("Alcohol: ${numStr(it)} units/week$note")
                    }
                    h.drug_use_notes?.takeIf { it.isNotBlank() }?.let {
                        Text(it)
                        MutedText("Private — never included in reports or shares.")
                    }
                }
        }
    }

    if (editOpen && h != null) {
        EditSocialHistoryDialog(
            repo,
            familyId,
            memberId,
            h,
            onDismiss = { editOpen = false },
            onSaved = {
                editOpen = false
                refresh++
            },
        )
    }
}

@Composable
private fun EditSocialHistoryDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    current: SocialHistoryOut,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
) {
    val write = rememberFormWrite("social-history/$memberId")
    var status by remember { mutableStateOf(current.smoking_status ?: "") }
    var quitDate by remember { mutableStateOf(current.smoking_quit_date ?: "") }
    var cigs by remember { mutableStateOf(current.cigarettes_per_day?.let { formatDecimalInput(it) } ?: "") }
    var years by remember { mutableStateOf(current.smoking_years?.let { formatDecimalInput(it) } ?: "") }
    var units by remember { mutableStateOf(current.alcohol_units_per_week?.let { formatDecimalInput(it) } ?: "") }
    var alcoholNotes by remember { mutableStateOf(current.alcohol_notes ?: "") }
    var drugNotes by remember { mutableStateOf(current.drug_use_notes ?: "") }

    // This dialog used to `runCatching` the write and then call onSaved() unconditionally, with
    // no error state at all: a 500 closed it, the section re-read the OLD values, and everything
    // typed — including the private substance-use note, the one field nobody wants to re-key —
    // was gone with nothing on screen saying so. Every other record editor (Allergies, Genetics,
    // CareTeam, MedicalHistory) already keeps its input on failure; this file was missed.
    val invalid = listOf(cigs, years, units).any { it.isNotBlank() && parseNumber(it) == null }
    fun save() {
        if (invalid) return
        val body =
            SocialHistoryUpdate(
                smoking_status = status.ifBlank { null },
                smoking_quit_date = if (status == "former") quitDate.ifBlank { null } else null,
                cigarettes_per_day = parseNumber(cigs),
                smoking_years = parseNumber(years),
                alcohol_units_per_week = parseNumber(units),
                alcohol_notes = alcoholNotes.ifBlank { null },
                drug_use_notes = drugNotes.ifBlank { null },
            )
        write.run(
            "Could not save social history.",
            write = { repo.api.setSocialHistory(familyId, memberId, body) },
            onSuccess = onSaved,
        )
    }

    FormSheet(
        page = true, busy = write.busy,
        onDismissRequest = onDismiss,
        confirmButton = {
            Button(enabled = !write.busy && !invalid, onClick = { save() }) {
                Text(if (write.busy) "Saving…" else "Save")
            }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Social history") },
        text = {
            Column(
                Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                write.error?.let {
                    WriteError(it)
                }
                Text("Smoking", fontWeight = FontWeight.Medium)
                ChipRow(
                    options =
                        listOf(
                            "" to "Not recorded",
                            "never" to "Never",
                            "former" to "Former",
                            "current" to "Current",
                        ),
                    selected = status,
                    onSelect = { status = it },
                )
                if (status == "former") {
                    DateField("Quit date", quitDate) { quitDate = it }
                }
                if (status == "current" || status == "former") {
                    DecimalField(value = cigs, label = "Cigarettes / day", onChange = { raw, _ -> cigs = raw },
                        error = if (cigs.isNotBlank() && parseNumber(cigs) == null) "Enter a number." else null,
                        modifier = Modifier.fillMaxWidth())
                    DecimalField(value = years, label = "Years smoked", onChange = { raw, _ -> years = raw },
                        error = if (years.isNotBlank() && parseNumber(years) == null) "Enter a number." else null,
                        modifier = Modifier.fillMaxWidth())
                }
                DecimalField(value = units, label = "Alcohol (units / week)", onChange = { raw, _ -> units = raw },
                    error = if (units.isNotBlank() && parseNumber(units) == null) "Enter a number." else null,
                    modifier = Modifier.fillMaxWidth())
                OutlinedTextField(
                    value = alcoholNotes,
                    onValueChange = { alcoholNotes = it },
                    label = { Text("Alcohol notes (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                )
                OutlinedTextField(
                    value = drugNotes,
                    onValueChange = { drugNotes = it },
                    label = { Text("Substance use (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                )
                MutedText("Substance-use notes are encrypted and NEVER included in reports or shares.")
            }
        },
    )
}

// --- Weight goal (twin of web/src/components/WeightGoalCard.tsx) ---------------------
// Adults only (the caller age-gates; the server enforces). NHS/CDC guidance: a sustainable
// pace is ~0.5–1 kg/week — the card flags a faster pace, never suggests one. ≈7700 kcal ≈ 1 kg.

private fun toKg(value: Double, unit: String?): Double =
    when (unit?.lowercase()) {
        "lb", "lbs" -> value * 0.45359237
        "st" -> value * 6.35029318
        else -> value
    }

private fun f1(d: Double): String = (kotlin.math.round(d * 10.0) / 10.0).toString()

@Composable
fun WeightGoalSection(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    editable: Boolean,
    isDeceased: Boolean = false,
) {
    var refresh by remember { mutableStateOf(0) }
    val scope = rememberCoroutineScope()
    val goalState by load(Pair(memberId, refresh)) { repo.api.weightGoal(familyId, memberId).orNull() }
    val goal = goalState?.getOrNull()
    // Nobody sets a goal for someone who has died; one they had stays readable. TWIN: iOS, web.
    if (isDeceased && goal == null && goalState?.isFailure != true) return
    // Latest weight ever (far-past start so an older-than-90-day weigh-in still anchors progress).
    val latestState by load(listOf(memberId, displayZone().id)) {
        measurementRequestBounds(start = measurementFetchBounds(TimeRangeSel("all")).start, end = null, tz = null).let { measurementBounds -> repo.api
            .measurements(
                familyId,
                memberId = memberId,
                metricType = "weight",
                start = measurementBounds.start,
                limit = 1, tz = measurementBounds.tz,
) }
            .firstOrNull()
    }
    val latest = latestState?.getOrNull()
    val latestKg = latest?.let { measurementForDisplay(it,"kg") }?.value
    var editOpen by remember { mutableStateOf(false) }

    SectionCard(
        "Weight goal",
        action = {
            if (editable && goal != null) {
                IconButton(
                    onClick = {
                        scope.launch {
                            runCatching { repo.api.deleteWeightGoal(familyId, memberId) }
                            refresh++
                        }
                    }
                ) {
                    Icon(Icons.Outlined.Delete, contentDescription = "Remove weight goal")
                }
            }
        },
    ) {
        latest?.let { measurementExclusionNote(listOf(it)) }?.let { MutedText(it) }
        if (goalState?.isFailure == true) {
            SectionReadError("Couldn't load the weight goal.", onRetry = { refresh++ })
        } else if (goal == null) {
            MutedText("Set a target weight — progress, a sustainable pace, and a daily calorie hint.")
            if (editable) {
                TextButton(onClick = { editOpen = true }, enabled = latestKg != null) {
                    Text("Set a goal")
                }
            }
        } else {
            WeightGoalProgress(goal, latestKg)
            if (editable) {
                TextButton(onClick = { editOpen = true }) { Text("Edit goal") }
            }
        }
    }

    if (editOpen) {
        EditWeightGoalDialog(
            repo,
            familyId,
            memberId,
            goal,
            latest,
            onDismiss = { editOpen = false },
            onSaved = {
                editOpen = false
                refresh++
            },
        )
    }
}

@Composable
private fun WeightGoalProgress(goal: WeightGoalOut, latestKg: Double?) {
    val targetKg = toKg(goal.target_value, goal.unit)
    val startKg = goal.start_value // stored in kg on save
    val gaining = startKg != null && targetKg > startKg
    val total = startKg?.let { abs(targetKg - it) }
    val done =
        if (startKg != null && latestKg != null) {
            if (gaining) latestKg - startKg else startKg - latestKg
        } else {
            null
        }
    val pct = if (total != null && total > 0 && done != null) (done / total).coerceIn(0.0, 1.0) else null
    val remaining = latestKg?.let { abs(targetKg - it) }

    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        val toGo =
            remaining?.let {
                if (it > 0.1) " (${f1(it)} kg to go)" else " — goal reached 🎉"
            } ?: ""
        Text(
            "${latestKg?.let { f1(it) } ?: "—"} kg → ${f1(targetKg)} kg$toGo",
            fontWeight = FontWeight.Medium,
        )
        pct?.let { LinearProgressIndicator(progress = { it.toFloat() }, modifier = Modifier.fillMaxWidth()) }
        startKg?.let {
            val started =
                "Started at ${f1(it)} kg" +
                    (goal.start_date?.let { d -> " on ${fmtDate(d)}" } ?: "") +
                    (pct?.let { p -> " · ${(p * 100).roundToInt()}% there" } ?: "")
            Text(
                started,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (goal.target_date != null && remaining != null && remaining > 0.1) {
            val days =
                runCatching {
                        java.time.temporal.ChronoUnit.DAYS
                            .between(todayDate(), java.time.LocalDate.parse(goal.target_date))
                            .toInt()
                    }
                    .getOrNull()
            if (days != null && days > 0) {
                val perWeek = remaining / days * 7
                val warn = perWeek > 1.0
                val kcalPerDay = (remaining * 7700 / days).roundToInt()
                Text(
                    "${f1(perWeek)} kg/week to hit ${fmtDate(goal.target_date)} · ≈$kcalPerDay kcal/day " +
                        "${if (gaining) "above" else "below"} maintenance" +
                        (if (warn) " — faster than the sustainable 0.5–1 kg/week." else ""),
                    style = MaterialTheme.typography.bodySmall,
                    color =
                        if (warn) MaterialTheme.colorScheme.error
                        else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            } else if (days != null) {
                Text(
                    "Target date ${fmtDate(goal.target_date)} has passed — adjust the goal?",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun EditWeightGoalDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    existing: WeightGoalOut?,
    latest: MeasurementOut?,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
) {
    val write = rememberFormWrite("weight-goal/$memberId")
    var target by remember { mutableStateOf(existing?.let { formatDecimalInput(it.target_value) } ?: "") }
    var unit by remember { mutableStateOf(existing?.unit ?: "kg") }
    var targetDate by remember { mutableStateOf(existing?.target_date ?: "") }

    fun save() {
        val tgt = parseNumber(target) ?: return
        if (tgt <= 0) return
        // Keep the start on edits (progress doesn't reset when the target moves). Stored in kg.
        val startKg = existing?.start_value ?: latest?.let { measurementForDisplay(it,"kg") }?.value
        val body =
            WeightGoalUpdate(
                target_value = tgt,
                unit = unit,
                start_value = startKg,
                start_date = existing?.start_date ?: today(),
                target_date = targetDate.ifBlank { null },
                active = true,
            )
        // The two writes report SEPARATELY. They used to share one runCatching whose result was
        // discarded, so a goal that saved while the chart target failed looked identical both to
        // total success and to total failure. Naming which half landed is the difference between
        // "retry everything" and "retry the bit that didn't".
        write.run(
            "Could not save the weight goal.",
            write = {
                // Read first: saving a range replaces all of it, so an unread low or high would be erased.
                val mine = repo.api.metricRanges(familyId, memberId).firstOrNull { it.metric_type == "weight" }
                val range = weightTargetRange(memberId, mine, tgt, unit)
                    ?: throw LocalWriteRefusal("This person's weight range has a unit the goal can't use. Set the range again, then save the goal.")
                repo.api.setWeightGoal(familyId, memberId, body)
                try {
                    // One target concept: the weight chart's reference line is MetricRange.target.
                    repo.api.setMetricRange(familyId, range)
                } catch (failure: Exception) {
                    if (failure is kotlinx.coroutines.CancellationException) throw failure
                    throw IllegalStateException(
                        "Goal saved, but the chart target wasn't set. Save again to retry it.",
                        failure,
                    )
                }
            },
            onSuccess = onSaved,
        )
    }

    FormSheet(
        write = write,
        onDismissRequest = onDismiss,
        confirmButton = {
            Button(
                enabled = !write.busy && (parseNumber(target) ?: 0.0) > 0,
                onClick = { save() },
            ) {
                Text("Save")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Weight goal") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                write.error?.let {
                    WriteError(it)
                }
                DecimalField(value = target, label = "Target weight", onChange = { raw, _ -> target = raw },
                    error = if (target.isNotBlank() && parseNumber(target) == null) "Enter a number." else null,
                    modifier = Modifier.fillMaxWidth())
                ChipRow(
                    options = listOf("kg" to "kg", "lb" to "lb"),
                    selected = unit,
                    onSelect = { unit = it },
                )
                DateField("Target date (optional)", targetDate) { targetDate = it }
                MutedText("A sustainable pace is about 0.5–1 kg/week — the date only shows the pace needed.")
            }
        },
    )
}
