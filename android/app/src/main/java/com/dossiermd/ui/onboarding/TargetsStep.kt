package com.dossiermd.ui.onboarding

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.MetricRangeUpsert
import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.data.NutritionGoalUpdate
import com.dossiermd.data.WeightGoalOut
import com.dossiermd.data.WeightGoalUpdate
import com.dossiermd.data.WorkoutGoalOut
import com.dossiermd.data.WorkoutGoalUpdate
import com.dossiermd.ui.DecimalField
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.RecapItem
import com.dossiermd.ui.UnitSystemPrefs
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.friendlyWriteError
import com.dossiermd.ui.parseNumber
import com.dossiermd.ui.today
import com.google.gson.JsonObject
import kotlinx.coroutines.CancellationException
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody.Companion.toRequestBody
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

// TWIN: web/src/components/onboarding/TargetsStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.
//
// Optional daily/weekly targets for the signed-in person's own profile. Blank fields send nothing;
// the filled ones save as independent requests, so one refusal never undoes the others. Every
// write is an idempotent PUT/PATCH, so Save can simply be pressed again for the fields that failed.

/** [flag]: the page the target belongs to, when that page can be switched off. */
enum class TargetField(val key: String, val flag: String? = null) {
    CALORIES("calories", "nutrition"), WEIGHT("weight"), WORKOUTS("workouts", "exercise"), STEPS("steps"), SLEEP("sleep", "sleep")
}

const val CHILD_WEIGHT_NOTE = "Weight goals aren't offered for children, so this one was skipped."
const val TARGETS_INTRO = "Fill in only the ones you want. Leave the rest blank."

/** A parsed field: [value] null = blank (send nothing) or invalid, in which case [problem] says why. */
data class TargetCheck(val value: Double?, val problem: String? = null)

private fun whole(raw: String, min: Int, max: Int, problem: String): TargetCheck {
    val t = raw.trim()
    if (t.isEmpty()) return TargetCheck(null)
    val n = if (t.all { it in '0'..'9' }) t.toLongOrNull() else null
    return if (n != null && n >= min && n <= max) TargetCheck(n.toDouble()) else TargetCheck(null, problem)
}

private fun decimal(raw: String, ok: (Double) -> Boolean, problem: String): TargetCheck {
    if (raw.isBlank()) return TargetCheck(null)
    val n = parseNumber(raw)
    return if (n != null && ok(n)) TargetCheck(n) else TargetCheck(null, problem)
}

/** Validate one field exactly as the web step does. Sleep is in HOURS, valid 4 to 14. */
fun checkTarget(field: TargetField, raw: String): TargetCheck = when (field) {
    TargetField.CALORIES -> whole(raw, 1, 20000, "Enter a whole number of calories, up to 20000.")
    TargetField.WEIGHT -> decimal(raw, { it > 0 && it <= 1100 }, "Enter a weight above zero.")
    TargetField.WORKOUTS -> whole(raw, 1, 21, "Enter a whole number from 1 to 21.")
    TargetField.STEPS -> whole(raw, 1, 100000, "Enter a whole number of steps, up to 100000.")
    TargetField.SLEEP -> decimal(raw, { it >= 4 && it <= 14 }, "Enter a number between 4 and 14 hours.")
}

/** Weights follow the account's units. */
fun targetWeightUnit(system: String?): String = if (system == "imperial") "lb" else "kg"

/** The PUT replaces the whole goal, so start from the current one and change only the calories. */
fun nutritionGoalWithCalories(g: NutritionGoalOut, kcal: Int) = NutritionGoalUpdate(
    calorie_target = kcal, protein_g = g.protein_g, carbs_g = g.carbs_g, fat_g = g.fat_g,
    water_target_ml = g.water_target_ml, dri_preset = g.dri_preset, nutrient_targets = g.nutrient_targets,
)

/** Same for the workout goal: only the weekly session count changes. */
fun workoutGoalWithSessions(g: WorkoutGoalOut, sessions: Int) = WorkoutGoalUpdate(
    weekly_sessions_target = sessions, weekly_active_minutes_target = g.weekly_active_minutes_target,
    weekly_sets_target = g.weekly_sets_target, weekly_distance_m_target = g.weekly_distance_m_target,
    max_hr_override = g.max_hr_override, resting_hr = g.resting_hr,
)

/** The PUT replaces the whole goal: keep an existing goal's start and date (as the weight-goal card does). */
fun weightGoalBody(value: Double, unit: String, today: String, existing: WeightGoalOut? = null) = WeightGoalUpdate(
    target_value = value, unit = unit, start_value = existing?.start_value, start_date = existing?.start_date ?: today,
    target_date = existing?.target_date, active = true,
)

/** The metric-range PUT replaces the whole row, so keep a band the person already set (in the same
 *  unit) and change only the target: a Replay must not erase a range they own. TWIN: web
 *  `TargetsStep.tsx` `setTarget` <-> iOS `TargetsStep.swift` `targetOnlyRange`. */
fun targetOnlyRange(memberId: String, metric: String, unit: String, value: Double, existing: List<MetricRangeOut>): MetricRangeUpsert {
    val cur = existing.firstOrNull { it.member_id == memberId && it.metric_type == metric && it.custom_metric.isNullOrEmpty() }
    val keep = cur != null && (cur.unit ?: unit) == unit
    return MetricRangeUpsert(
        member_id = memberId, metric_type = metric, unit = unit, target = value,
        low = if (keep) cur?.low else null, high = if (keep) cur?.high else null,
        value2_low = if (keep) cur?.value2_low else null, value2_high = if (keep) cur?.value2_high else null,
    )
}

/** One target concept: the weight chart's reference line is the metric range's target. */
fun weightChartTarget(memberId: String, value: Double, unit: String, existing: List<MetricRangeOut> = emptyList()) =
    targetOnlyRange(memberId, "weight", unit, value, existing)

fun stepsTarget(memberId: String, value: Double, existing: List<MetricRangeOut> = emptyList()) =
    targetOnlyRange(memberId, "steps", "steps", value, existing)

fun sleepTargetMinutes(hours: Double): Int = (hours * 60).roundToInt()

/** The member PATCH carrying ONLY the sleep target. The shared member DTO also holds fields with
 *  non-null defaults (is_deceased, …) that a partial update must never send. */
fun sleepTargetJson(hours: Double): String =
    JsonObject().also { it.addProperty("sleep_target_min", sleepTargetMinutes(hours)) }.toString()

private fun shown(v: Double): String = if (v == Math.rint(v)) v.toLong().toString() else v.toString()

fun targetRecap(field: TargetField, value: Double, unit: String, memberId: String): RecapItem = when (field) {
    TargetField.CALORIES -> RecapItem("target", field.key, "Daily calories: ${value.toLong()} kcal", "nutrition")
    TargetField.WEIGHT -> RecapItem("target", field.key, "Weight goal: ${shown(value)} $unit", "measurements/$memberId")
    TargetField.WORKOUTS -> RecapItem("target", field.key, "Workouts per week: ${value.toLong()}", "exercise")
    TargetField.STEPS -> RecapItem("target", field.key, "Daily steps: ${value.toLong()}", "measurements/$memberId")
    TargetField.SLEEP -> RecapItem("target", field.key, "Sleep target: ${shown(value)} hours", "sleep")
}

/** Is this failure the server saying a weight goal is not offered (422, under-adults)? */
private fun isChildWeightRefusal(e: Throwable) = e is retrofit2.HttpException && e.code() == 422

@Composable
internal fun TargetsStep(scope: FollowUpScope) {
    val repo = scope.vm.repo
    val coroutines = rememberCoroutineScope()
    val weightUnit = targetWeightUnit(UnitSystemPrefs.system)
    val raw = remember { mutableStateMapOf<TargetField, String>() }
    // Fields already saved (or deliberately skipped) are locked; the rest can be edited and retried.
    val settled = remember { mutableStateMapOf<TargetField, Boolean>() }
    val errors = remember { mutableStateMapOf<TargetField, String>() }
    val notes = remember { mutableStateMapOf<TargetField, String>() }
    var pending by remember { mutableStateOf(false) }

    val fields = TargetField.entries
    val checks = fields.associateWith { checkTarget(it, raw[it].orEmpty()) }
    val open = fields.filter { settled[it] != true && raw[it].orEmpty().isNotBlank() }
    val hasProblem = open.any { checks.getValue(it).problem != null }
    SideEffect { scope.markDirty(open.isNotEmpty()) }

    suspend fun write(field: TargetField, value: Double) {
        val fid = scope.familyId
        val me = scope.selfId
        when (field) {
            TargetField.CALORIES -> {
                val g = repo.api.nutritionGoal(fid, me)
                repo.api.setNutritionGoal(fid, me, nutritionGoalWithCalories(g, value.toInt()))
            }
            TargetField.WEIGHT -> {
                repo.api.setWeightGoal(fid, me, weightGoalBody(value, weightUnit, today(), repo.api.weightGoal(fid, me)))
                repo.api.setMetricRange(fid, weightChartTarget(me, value, weightUnit, repo.api.metricRanges(fid, me)))
            }
            TargetField.WORKOUTS -> {
                val g = repo.api.workoutGoal(fid, me)
                repo.api.setWorkoutGoal(fid, me, workoutGoalWithSessions(g, value.toInt()))
            }
            TargetField.STEPS -> repo.api.setMetricRange(fid, stepsTarget(me, value, repo.api.metricRanges(fid, me)))
            TargetField.SLEEP -> repo.api.updateMemberProfile(
                fid, me,
                sleepTargetJson(value).toRequestBody("application/json; charset=utf-8".toMediaTypeOrNull()),
            )
        }
    }

    fun save() {
        if (pending || hasProblem || open.isEmpty()) return
        pending = true
        errors.clear()
        val toSave = open.toList()
        coroutines.launch {
            for (field in toSave) {
                val value = checks.getValue(field).value ?: continue
                try {
                    write(field, value)
                    settled[field] = true
                    scope.addRecap(targetRecap(field, value, weightUnit, scope.selfId))
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (field == TargetField.WEIGHT && isChildWeightRefusal(e)) {
                        settled[field] = true
                        notes[field] = CHILD_WEIGHT_NOTE
                    } else {
                        errors[field] = friendlyWriteError(e, "Couldn't save this one. Try again.")
                    }
                }
            }
            pending = false
            if (errors.isEmpty()) scope.onDone()
        }
    }

    // A page switched off meanwhile never takes away a field that was already used.
    fun shows(field: TargetField) = field.flag == null || scope.session.flag(field.flag) || raw[field].orEmpty().isNotEmpty()
    fun locked(field: TargetField) = pending || settled[field] == true
    @Composable
    fun status(field: TargetField) {
        if (settled[field] == true && notes[field] == null) MutedText("Saved.")
        notes[field]?.let { MutedText(it) }
        WriteError(errors[field])
    }
    @Composable
    fun wholeField(field: TargetField, label: String) {
        DossierTextField(raw[field].orEmpty(), label, { raw[field] = it }, enabled = !locked(field), keyboardType = KeyboardType.Number)
        checks.getValue(field).problem?.let { WriteError(it) }
        status(field)
    }
    @Composable
    fun decimalField(field: TargetField, label: String) {
        DecimalField(raw[field].orEmpty(), label, { text, _ -> raw[field] = text }, enabled = !locked(field), error = checks.getValue(field).problem)
        status(field)
    }

    MutedText(TARGETS_INTRO)
    if (shows(TargetField.CALORIES)) wholeField(TargetField.CALORIES, "Daily calories (kcal)")
    decimalField(TargetField.WEIGHT, "Body weight goal ($weightUnit)")
    if (shows(TargetField.WORKOUTS)) wholeField(TargetField.WORKOUTS, "Workouts per week")
    wholeField(TargetField.STEPS, "Daily steps")
    if (shows(TargetField.SLEEP)) decimalField(TargetField.SLEEP, "Sleep target (hours a night)")
    Button(
        onClick = ::save,
        enabled = !pending && !hasProblem && open.isNotEmpty(),
        modifier = Modifier.fillMaxWidth(),
    ) { Text("Save") }
}
