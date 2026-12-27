package com.dossiermd.ui

import com.dossiermd.data.EventOut
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.NewbornLogOut
import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.TreatmentCycleOut
import com.dossiermd.data.WorkoutSessionOut
import com.dossiermd.ui.theme.Tone
import java.time.LocalDate
import java.time.ZoneId

// Today's pure figures. Each of the day-so-far tiles returns
// null when the tracker has no data in the last 14 days — the tile is then absent, which is only ever
// decided from a SUCCESSFUL read. The life-stage cards and the treatment-day row are gated on
// record state instead (an active pregnancy/cycle, a logged feed), not a 14-day window.

internal enum class DayTileKind { SLEEP, STEPS, WATER, FOOD, GLUCOSE, EXERCISE }

internal data class DayTile(
    val kind: DayTileKind, val label: String, val value: String, val unit: String?, val note: String,
    val progress: Float?, val progressTone: Tone, val dotTone: Tone?, val route: String,
)

private fun inLast14(day: String, today: LocalDate) = day >= today.minusDays(13).toString() && day <= today.toString()

internal fun sleepTile(entries: List<SleepEntryOut>, today: LocalDate, memberId: String, targetMin: Double = SLEEP_TARGET_MIN): DayTile? {
    if (entries.none { inLast14(it.night_of, today) }) return null
    val last = entries.firstOrNull { it.night_of == today.toString() }
    val asleep = last?.let(::eligibleAsleepMinutes)
    val note = when {
        last == null -> "No night logged yet"
        asleep == null -> if (inBedMinutes(last) != null) "Time in bed — asleep time not recorded" else "Asleep time not recorded"
        else -> {
            val diff = Math.round(targetMin - asleep).toInt()
            when {
                kotlin.math.abs(diff) < 10 -> "On target"
                diff > 0 -> "$diff min under your target"
                else -> "${-diff} min over your target"
            }
        }
    }
    val tone = if (asleep != null && targetMin - asleep >= 10) Tone.OCHRE else Tone.SAGE
    val value = if (asleep != null) fmtDuration(asleep) else last?.let(::sleepDurationText) ?: "—"
    return DayTile(DayTileKind.SLEEP, "Sleep · last night", value, null, note, null, Tone.TEAL,
        if (asleep != null) tone else null, "sleep/$memberId")
}

/**
 * The steps tile's figures come only from complete summaries — today's figure from
 * the exact TODAY scope's `daily_totals.total` (a dash with none: a phone sends it from noon), the usual
 * figure from the current fourteen-account-day scope's `daily_totals.mean` per LOGGED day. The
 * readings only decide whether the tile shows and name exclusions; never a sampled mean.
 */
internal fun stepsTile(
    readings: List<MeasurementOut>, today: LocalDate, zone: ZoneId, memberId: String,
    windowSummary: SummaryState = SummaryState.Unavailable(),
    todaySummary: SummaryState = SummaryState.Unavailable(),
): DayTile? {
    val byDay = readings.filter { it.metric_type == "steps" }.mapNotNull { measurementForComputation(it) }.groupBy { localDayOf(it.measured_at, zone) }
        .filterKeys { inLast14(it.toString(), today) }.mapValues { (_, v) -> v.sumOf { it.value } }
    val originals=readings.filter { it.metric_type == "steps" && inLast14(localDayOf(it.measured_at,zone).toString(),today) }
    if (originals.isEmpty()) return null
    if (byDay.isEmpty() || (originals.any { localDayOf(it.measured_at,zone) == today } && byDay[today] == null)) return DayTile(DayTileKind.STEPS,"Steps","—","steps",measurementExclusionNote(originals) ?: "Steps unavailable",null,Tone.TEAL,null,"measurements/$memberId?metric=steps")
    val todays = (todaySummary as? SummaryState.Ready)?.summary?.daily_totals?.total
    val usual = (windowSummary as? SummaryState.Ready)?.summary?.daily_totals?.mean
    val note = if (usual != null) "Usually ${fmtFigure(Math.round(usual).toDouble())} a day · per logged day" else SUMMARY_UNAVAILABLE
    return DayTile(DayTileKind.STEPS, "Steps", todays?.let(::fmtFigure) ?: "—", "steps", note,
        null, Tone.TEAL, null, "measurements/${android.net.Uri.encode(memberId)}?metric=${android.net.Uri.encode("steps")}")
}

internal fun waterTile(readings: List<MeasurementOut>, goal: NutritionGoalOut?, today: LocalDate, zone: ZoneId, memberId: String): DayTile? {
    val water = readings.filter { it.metric_type == "other" && it.custom_metric == "hydration" }
        .filter { inLast14(localDayOf(it.measured_at, zone).toString(), today) }
    if (water.isEmpty()) return null
    val todayWater=water.filter { localDayOf(it.measured_at,zone) == today }
    val dayMl=hydrationDailyMl(todayWater)
    if (todayWater.isNotEmpty() && dayMl == null) return DayTile(DayTileKind.WATER,"Water","—","ml","Water subtotal unavailable for ml",null,Tone.STEEL,null,"nutrition/$memberId")
    val litres = (dayMl ?: 0.0) / 1000.0
    val target = goal?.water_target_ml?.takeIf { it > 0 }?.div(1000.0)
    // The phone's own total (no writer named) for today comes from noon: until then it is not zero.
    val awaited = todayWater.isEmpty() && water.all { it.source == "health_app" && it.source_app == null }
    return DayTile(
        DayTileKind.WATER, "Water", if (awaited) "—" else String.format(java.util.Locale.getDefault(), "%.1f", litres),
        target?.let { "of ${String.format(java.util.Locale.getDefault(), "%.1f", it)} L" } ?: "L",
        "${water.count { localDayOf(it.measured_at, zone) == today }} logged today",
        target?.let { (litres / it).toFloat().coerceIn(0f, 1f) }, Tone.STEEL, null, "nutrition/$memberId",
    )
}

internal fun foodTile(entries: List<FoodEntryOut>, goal: NutritionGoalOut?, today: LocalDate, memberId: String): DayTile? {
    if (entries.none { inLast14(it.logged_on, today) }) return null
    val todays = entries.filter { it.logged_on == today.toString() }
    val kcal = todays.sumOf { it.nutrients.calories }
    val target = goal?.calorie_target
    return DayTile(
        DayTileKind.FOOD, "Food", fmtFigure(kcal), target?.let { "of $it" }, "${todays.size} meals",
        target?.takeIf { it > 0 }?.let { (kcal / it).toFloat().coerceIn(0f, 1f) },
        Tone.SAGE, null, "nutrition/$memberId",
    )
}

internal fun glucoseTile(
    value: Double?, unit: String?, measuredAt: String?, today: LocalDate, zone: ZoneId, memberId: String,
): DayTile? {
    if (value == null || measuredAt == null) return null
    val zoned = measurementInstant(measuredAt)?.atZone(zone) ?: return null
    val day = zoned.toLocalDate()
    if (!inLast14(day.toString(), today)) return null
    // Freshness is the point of the glucose tile — a clock time today, else the date it was from.
    val note = if (day == today) "at ${fmtTime(zoned.toLocalTime())}" else fmtShortDate(day.toString())
    return DayTile(DayTileKind.GLUCOSE, "Glucose", fmtFigure(value), unit, note, null, Tone.CLAY, null,
        "measurements/${android.net.Uri.encode(memberId)}?metric=${android.net.Uri.encode("blood_glucose")}")
}

internal fun exerciseTile(sessions: List<WorkoutSessionOut>, today: LocalDate, memberId: String): DayTile? {
    if (sessions.none { inLast14(it.performed_on, today) }) return null
    val todayMin = sessions.filter { it.performed_on == today.toString() }.sumOf { sessionMinutes(it) }
    val weekStart = startOfWeekW(today.toString())
    val weekEnd = LocalDate.parse(weekStart).plusDays(6).toString()
    val thisWeek = sessions.count { it.performed_on in weekStart..weekEnd }
    return DayTile(DayTileKind.EXERCISE, "Exercise", "${Math.round(todayMin)} min", null, "$thisWeek this week",
        null, Tone.PLUM, null, "exercise/$memberId")
}

/** This person's next [limit] scheduled events on or after [today]. TWIN of the Home upcoming-events read. */
internal fun comingUp(events: List<EventOut>, memberId: String, today: LocalDate, limit: Int = 3): List<EventOut> =
    events.filter { it.status == "scheduled" && it.member_id == memberId && it.scheduled_for >= today.toString() }
        .sortedWith(compareBy({ it.scheduled_for }, { it.scheduled_time.orEmpty() }))
        .take(limit)

/** "Treatment day · C3D1" for the one active cycle whose next infusion falls on [today], else null
 *  (a non-tickable Due-now row). Uses [nextInfusion] — the server-mirroring math — never a
 *  simple date match, so a skipped/rescheduled cycle still lines up with the reminder that fires. */
internal fun treatmentDayLabel(cycles: List<TreatmentCycleOut>, today: LocalDate): String? {
    val todayIso = today.toString()
    val cycle = cycles.firstOrNull {
        it.status == "active" && nextInfusion(it.started_on, it.cycle_length_days, it.cycles_planned, todayIso)?.on == todayIso
    } ?: return null
    val status = cycleStatus(cycle.started_on, cycle.cycle_length_days, cycle.cycles_planned, todayIso)
    return "Treatment day · ${status.label}"
}

internal data class PregnancyCard(val title: String, val body: String)

internal fun pregnancyCard(pregnancies: List<PregnancyOut>, today: LocalDate): PregnancyCard? {
    val active = pregnancies.firstOrNull { it.active == true } ?: return null
    val age = gestationalAge(active, today.toString()) ?: return null
    return PregnancyCard(
        "Week ${age.weeks} · trimester ${age.trimester}",
        age.daysUntilDue?.let { estimateLabel(it, EstimateKind.DUE_DATE) } ?: "",
    )
}

internal data class NewbornCard(val title: String, val body: String)

internal fun newbornCard(logs: List<NewbornLogOut>, nowMs: Long, today: LocalDate, zone: ZoneId): NewbornCard? {
    if (logs.isEmpty()) return null
    val gapMin = minutesSinceLastFeed(logs, nowMs) ?: return null
    val summary = newbornDaySummary(logs.filter { localDayOf(it.started_at, zone) == today })
    return NewbornCard("Last feed ${feedGapLabel(gapMin)}", "${summary.feeds} feeds · ${summary.diapers} nappies today")
}
