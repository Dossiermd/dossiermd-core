package com.dossiermd.ui

import com.dossiermd.data.newbornLogHistory
import com.dossiermd.data.pregnancyHistory
import com.dossiermd.data.episodeHistory
import com.dossiermd.data.workoutSessionHistory
import com.dossiermd.data.AssessmentOut
import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.CyclePreferenceOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.Me
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.NewbornLogOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.data.Session
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.TreatmentCycleOut
import com.dossiermd.data.WorkoutGoalOut
import com.dossiermd.data.WorkoutSessionOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.severityTone
import java.time.Instant
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Semaphore

/** One measurement series as a Trends library row. */
internal data class TrendMetricRow(
    val key: String,
    val metricType: String,
    val customMetric: String?,
    val label: String,
    val value: String,
    val unit: String?,
    val latestDay: String,
    val points: List<Double>,
    val band: Pair<Double?, Double?>?,
    val tag: String?,
    val tagTone: Tone,
    val sparkTone: Tone,
    val statusText: String,
    val pinned: Boolean,
)

/** The clinical order the two-pane metric list already uses (MeasurementMetricList.kt). */
internal val TREND_METRIC_PRIORITY =
    listOf("blood_pressure", "weight", "blood_glucose", "heart_rate", "temperature", "oxygen_saturation")

private const val SPARK_POINTS = 30

internal fun metricKeyParts(key: String): Pair<String, String?> =
    if (key.startsWith("other:")) "other" to key.removePrefix("other:") else key to null

/** A series' identity from its metric type and custom name — the same rule as [seriesKeyOf] for readings:
 *  a legacy `other:<name>` series that was promoted belongs to the first-class metric. */
internal fun seriesKey(metricType: String, customMetric: String?): String =
    if (metricType != "other" || customMetric.isNullOrBlank()) metricType
    else promotedMetricFor(customMetric) ?: "other:$customMetric"

/** A bucket's series identity ([seriesKey]). */
internal fun seriesKeyOfBucket(b: MeasurementDailyOut): String = seriesKey(b.metric_type, b.custom_metric)

internal fun localDayOf(iso: String, zone: ZoneId): LocalDate =
    runCatching { OffsetDateTime.parse(iso).atZoneSameInstant(zone).toLocalDate() }
        .getOrElse { LocalDate.parse(iso.take(10)) }

internal fun latestDayLabel(day: String, today: LocalDate): String = when (day) {
    today.toString() -> "Today"
    today.minusDays(1).toString() -> "Yesterday"
    else -> fmtShortDate(day)
}

/** 84.6 · 142 · 8,210 — whole numbers grouped, fractions to one place. */
internal fun fmtFigure(v: Double): String =
    if (v % 1.0 == 0.0) java.text.NumberFormat.getIntegerInstance().format(v.toLong())
    else String.format(java.util.Locale.getDefault(), "%.1f", v)

private fun trendRow(
    key: String,
    value: Double?,
    value2: Double?,
    unit: String?,
    day: String,
    points: List<Double>,
    ranges: List<MetricRangeOut>?,
    today: LocalDate,
    excluded: Int = 0,
    // The series' complete label summary over the library window; its server-resolved
    // band judges the latest figure (BP: both values). No policy → no verdict, no sampled trend.
    policy: SummaryState = SummaryState.Unavailable(),
): TrendMetricRow {
    val (type, custom) = metricKeyParts(key)
    val resolved = effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range, type, unit)
    val eff = drawableBand(resolved)
    val judged = if (value == null || resolved == null) null
    else classifyRange(value, if (isCumulativeMetric(type, custom)) null else value2, resolved, paired = type == "blood_pressure")
    val bandText = if (eff.low != null && eff.high != null) {
        if (type == "blood_pressure") fmtBand(eff.low, eff.high, eff.value2Low, eff.value2High) else fmtBand(eff.low, eff.high)
    } else null
    val status = when (judged) {
        null -> "" to "muted"
        else -> "${rangeVerdictWord(judged)}${bandText?.let { " · $it" }.orEmpty()}" to
            (if (judged == "normal") "good" else "warn")
    }
    val verdict = judged != null
    val latest = "Latest ${latestDayLabel(day, today).replaceFirstChar { it.lowercase() }}"
    return TrendMetricRow(
        key = key,
        metricType = type,
        customMetric = custom,
        label = seriesLabel(key) + if (custom != null) " (${unit?.takeIf { it.isNotBlank() } ?: "no unit"})" else "",
        value = value?.let { fmtFigure(it) + (value2?.let { second -> "/${fmtFigure(second)}" } ?: "") } ?: "Unavailable",
        unit = unit,
        latestDay = day,
        points = if (value == null) emptyList() else points.takeLast(SPARK_POINTS),
        band = if (value != null && (eff.low != null || eff.high != null)) eff.low to eff.high else null,
        tag = if (verdict) measurementRowStatus(type, status.first) else null,
        tagTone = measurementStatusTone(status.second),
        sparkTone = sparkTone(status.second),
        statusText = (if (value == null) "Summary unavailable"
            else if (verdict || status.first.isBlank()) latest.replaceFirstChar { it.uppercase() }
            else "${status.first} · $latest") +
            (if (excluded > 0) " · $excluded excluded from calculations" else ""),
        pinned = isMetricFavorite(ranges, type, custom),
    )
}

/** Rows show the signed-in account's display unit: canonical buckets converted once
 * ([measurementDailyForDisplay]), readings via [measurementForAccount]. The band and verdict
 * resolve in that same unit ([trendRow] → [sparkStatus]). */
internal fun trendMetricRowsFromBuckets(
    days: List<MeasurementDailyOut>,
    ranges: List<MetricRangeOut>?,
    today: LocalDate,
    me: Me? = null,
    // The UTC days the window holds only a part of; none for an account in UTC. With any, a bucket is
    // not one of the account's days, so only the summary knows the latest day's total.
    partialDays: Set<String> = emptySet(),
    policyFor: (metric: String, custom: String?, unit: String?) -> SummaryState = { _, _, _ -> SummaryState.Unavailable() },
): List<TrendMetricRow> = days.filter { it.grain == "day" }.mapNotNull { d ->
    accountDisplayUnit(d.metric_type, me).let { unit -> if (unit == null) d else measurementDailyForDisplay(d, unit) }
}.groupBy {
    val key = seriesKeyOfBucket(it)
    key to if (key.startsWith("other:")) it.unit.orEmpty() else null
}.map { (identity, buckets) ->
    val key = identity.first
    val sorted = buckets.sortedBy { it.day }
    val last = sorted.last()
    val (type, custom) = metricKeyParts(key)
    val cumulative = isCumulativeMetric(type, custom)
    val policy = policyFor(type, custom, if (type == "other") buckets.first().unit else null)
    // The newest reading, both halves of it, and its own account day come from the summary; a bucket
    // has neither. Without one the newest bucket stands in where it can.
    val summary = rowSummary(policy, last.unit)
    val latest = summary?.latest
    val fromBucket = measurementBucketLatestAvailable(last) && (partialDays.isEmpty() || !cumulative)
    trendRow(
        key = key,
        value = when {
            cumulative -> summary?.daily_totals?.last ?: last.total.takeIf { fromBucket }
            latest != null -> latest.value
            // A pair without its second half is not a blood pressure.
            type == "blood_pressure" && last.value2_last == null -> null
            else -> last.last.takeIf { fromBucket }
        }?.takeIf { it.isFinite() && summary?.latest_observation_excluded != true },
        value2 = if (cumulative) null else if (latest != null) latest.value2 else last.value2_last,
        unit = last.unit,
        day = latest?.let { localDayOf(it.measured_at, displayZone()).toString() } ?: minOf(last.day, today.toString()),
        // A part of a day's total would draw as a drop.
        points = sorted.mapNotNull { if (!cumulative) it.mean else if (it.day in partialDays) null else it.total },
        ranges = ranges,
        today = today,
        excluded = sorted.sumOf { it.excluded_unconvertible },
        policy = policy,
    )
}

/** The delivered summary in the row's [unit], or null when there is none or it holds nothing. */
private fun rowSummary(policy: SummaryState, unit: String?): SeriesSummaryOut? =
    (policy as? SummaryState.Ready)?.summary?.takeIf { it.n > 0 }?.let { if (unit == null) it else summaryForDisplay(it, unit) }

internal fun trendMetricRowsFromReadings(
    readings: List<MeasurementOut>, ranges: List<MetricRangeOut>?, today: LocalDate, zone: ZoneId = displayZone(), me: Me? = null,
    policyFor: (metric: String, custom: String?, unit: String?) -> SummaryState = { _, _, _ -> SummaryState.Unavailable() },
): List<TrendMetricRow> = readings.groupBy { measurementComputationKey(it) }.map { (_, rows) ->
    val original=rows.maxBy { measurementInstant(it.measured_at) ?: Instant.MIN }
    val newest=measurementForAccount(original,me)
    val key=seriesKeyOf(original)
    val sorted=rows.mapNotNull { measurementForAccount(it,me) }.sortedBy { measurementInstant(it.measured_at) ?: Instant.MIN }
    val cumulative=isCumulativeMetric(original.metric_type,original.custom_metric)
    val daily=sorted.groupBy { localDayOf(it.measured_at,zone) }.mapValues { (_,v) -> countedInDayTotal(v) { "" }.sumOf { it.value } }.toSortedMap()
    val day=localDayOf(original.measured_at,zone)
    val policy=policyFor(original.metric_type,original.custom_metric,if (original.metric_type == "other") original.unit else null)
    // These rows may be thinned, so a day's total is the summary's whenever it has one.
    trendRow(key,if (newest == null) null else if(cumulative) rowSummary(policy,newest.unit)?.daily_totals?.last ?: daily[day] else newest.value,
        if(cumulative) null else newest?.value2,newest?.unit ?: original.unit,day.toString(),
        if(cumulative) daily.values.toList() else sorted.map { it.value },ranges,today,excluded=rows.size-sorted.size,
        policy=policy)
}

internal fun orderTrendMetricRows(rows: List<TrendMetricRow>): List<TrendMetricRow> = rows.sortedWith(
    compareBy<TrendMetricRow> { row -> TREND_METRIC_PRIORITY.indexOf(row.key).let { if (it < 0) TREND_METRIC_PRIORITY.size else it } }
        .thenByDescending { it.latestDay },
)

/**
 * Every series the person has, in ONE read: the day buckets for all metrics (no metric filter), which the
 * server answers from the rollup table without decrypting a reading. When the rollup cannot be drawn at all
 * (not built yet, or rebuilding) the vault-backed raw read of every metric answers instead — never
 * "no measurements" on a family whose rollup is still being built. When only SOME series mix units, only
 * those fall back to a raw read filtered by their own metric type; the rest keep their bucket rows (M6 —
 * a family-wide raw re-decrypt for one mislabelled reading was the single most expensive Trends visit).
 */
internal suspend fun loadTrendMetricRows(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    today: LocalDate,
    // The signed-in account: every row shows its display unit.
    me: Me? = null,
): List<TrendMetricRow> = coroutineScope {
    val window = measurementFetchBounds(TimeRangeSel("custom", today.minusDays(89).toString(), today.toString()))
    val start = window.start
    // Whole UTC days from the cache, and the window's part of the first and last ones read exactly
    // (ui/Rollup.kt bucketPlan), so every time zone gets the same rows. TWIN: MeasurementsRead.kt.
    val plan = bucketPlan(window, Grain.DAY)
    val ranges = async {
        boundedRead(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS) { repo.api.metricRanges(familyId, memberId) }.getOrNull()
    }
    // ONE member-wide label summary for the library window carries every series' policy.
    val summaries = async {
        boundedRead(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS) { repo.memberMeasurementSummaries(familyId, memberId, window) }.getOrNull()
    }
    // Bounded to leave room for the raw-readings fallback below, which — via `repo.api` —
    // carries its own VAULT_ATTEMPT_DEADLINE_MS vault attempt inside OfflineFallbackApi; the two
    // legs must fit inside the caller's outer READ_DEADLINE_MS or the vault never gets to answer.
    val buckets = boundedRead(OfflinePolicy.READ_DEADLINE_MS - OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS) {
        coroutineScope {
            val edges = plan.edges.map { edge -> async {
                repo.rawApi.measurementsSummary(familyId, memberId, start = Instant.ofEpochMilli(edge.startMs).toString(),
                    end = Instant.ofEpochMilli(edge.endMs).toString(), tz = window.tz).map { edgeBucket(it, edge, Grain.DAY) }
            } }
            val daily = repo.measurementsDaily(familyId, memberId, metricType = null, grain = "day", start = plan.start, end = plan.end)
            daily.copy(days = windowBuckets(daily.days, window, edges.awaitAll().flatten()))
        }
    }.getOrNull()
    val delivered = summaries.await()
    val policyFor = { metric: String, custom: String?, unit: String? ->
        val scope = summaryScope(memberId, metric, custom, unit, window)
        summaryForScope(selectScopeSummary(delivered, scope), scope)
    }
    val rows = if (buckets != null && canRenderBuckets(buckets.coverage)) {
        // A series mixing units (e.g. lb and kg) cannot be unit-converted from its bucket means,
        // so it alone falls back to a raw read filtered by ITS metric type — never every metric,
        // or one mislabelled lb weight would force a raw re-decrypt of a CGM's whole history on
        // every Trends visit.
        val mixedTypes = buckets.days.filter { it.mixed_units }.map { it.metric_type }.toSet()
        val bucketRows = trendMetricRowsFromBuckets(buckets.days.filterNot { it.metric_type in mixedTypes }, ranges.await(), today, me, partialDays = plan.edges.map { it.day }.toSet(), policyFor = policyFor)
        val fallbackRows = mixedTypes.flatMap { type ->
            trendMetricRowsFromReadings(
                measurementRequestBounds(start = start, end = window.end, tz = window.tz).let { measurementBounds -> repo.api.measurements(familyId, memberId, metricType = type, start = measurementBounds.start, end = measurementBounds.end, limit = null, offset = null, maxPoints = 1000, tz = measurementBounds.tz) },
                ranges.await(),
                today,
                me = me,
                policyFor = policyFor,
            )
        }
        bucketRows + fallbackRows
    } else {
        trendMetricRowsFromReadings(
            measurementRequestBounds(start = start, end = window.end, tz = window.tz).let { measurementBounds -> repo.api.measurements(familyId, memberId, metricType = null, start = measurementBounds.start, end = measurementBounds.end, limit = null, offset = null, maxPoints = 1000, tz = measurementBounds.tz) },
            ranges.await(),
            today,
            me = me,
            policyFor = policyFor,
        )
    }
    orderTrendMetricRows(rows)
}

/** A tracker's one line in the library. [hasData] false = a SUCCESSFUL read found nothing. */
internal data class TrackerSummary(
    val status: String,
    val value: String? = null,
    val unit: String? = null,
    val points: List<Double> = emptyList(),
    val tag: Pair<String, Tone>? = null,
    val hasData: Boolean,
)

/** Core trackers always have a row while switched on; the others appear once a read finds data. */
internal enum class TrendTracker(val dest: Dest, val group: TrendsGroup, val core: Boolean, val flags: List<String>) {
    SLEEP(Dest.Sleep, TrendsGroup.BODY, true, listOf("sleep")),
    EXERCISE(Dest.ExerciseHub, TrendsGroup.BODY, true, listOf("exercise")),
    NUTRITION(Dest.NutritionHub, TrendsGroup.BODY, true, listOf("nutrition")),
    GROWTH(Dest.Growth, TrendsGroup.BODY, false, listOf("growth")),
    JOURNAL(Dest.Journal, TrendsGroup.MIND, true, listOf("journal")),
    ASSESSMENTS(Dest.Assessments, TrendsGroup.MIND, false, listOf("assessments")),
    EPISODES(Dest.Episodes, TrendsGroup.MIND, false, listOf("episodes")),
    REGIMEN(Dest.MedsHub, TrendsGroup.CARE, true, listOf("medications", "supplements")),
    TREATMENTS(Dest.Treatments, TrendsGroup.CARE, false, listOf("treatments")),
    CYCLE(Dest.Cycle, TrendsGroup.LIFE_STAGES, false, listOf("cycle")),
    PREGNANCY(Dest.Pregnancy, TrendsGroup.LIFE_STAGES, false, listOf("pregnancy")),
    NEWBORN(Dest.Newborn, TrendsGroup.LIFE_STAGES, false, listOf("newborn")),
    // Like CYCLE, a row only once a successful read finds a day (its count, never what happened).
    INTIMACY(Dest.Intimacy, TrendsGroup.LIFE_STAGES, false, listOf("intimacy_log")),
    ALL_ENTRIES(Dest.AllEntries, TrendsGroup.HISTORY, true, emptyList()),
    ;

    fun enabled(flagOn: (String) -> Boolean): Boolean =
        if (this == ALL_ENTRIES) dest.visible(flagOn) else flags.any(flagOn)
}

private const val NOTHING_YET = "Nothing logged yet"

/** The Intimacy row says only how many days are logged this year, never what they were. */
internal fun intimacySummary(logs: List<CycleLogOut>): TrackerSummary {
    val days = intimacyHistory(logs).count { it.unreadable == null }
    return if (days == 0) TrackerSummary(NOTHING_YET, hasData = false)
    else TrackerSummary("${plural(days, "day")} logged in the last year", hasData = true)
}
internal fun plural(n: Int, one: String, many: String = "${one}s") = "$n ${if (n == 1) one else many}"

internal fun sleepSummary(entries: List<SleepEntryOut>, today: LocalDate): TrackerSummary {
    val recent = entries.filter { it.night_of >= today.minusDays(13).toString() && it.night_of <= today.toString() }
        .sortedBy { it.night_of }
    if (recent.isEmpty()) return TrackerSummary(NOTHING_YET, hasData = false)
    val durations = recent.mapNotNull { it.duration_min }
    val last = recent.last()
    return TrackerSummary(
        status = "Avg ${fmtDuration(durations.takeIf { it.isNotEmpty() }?.average())} · ${plural(distinctNights(recent), "night")}",
        value = fmtDuration(last.duration_min),
        unit = if (last.night_of == today.toString()) "last night" else fmtShortDate(last.night_of),
        points = durations,
        hasData = true,
    )
}

internal fun exerciseSummary(sessions: List<WorkoutSessionOut>, goal: WorkoutGoalOut?, today: LocalDate): TrackerSummary {
    if (sessions.isEmpty()) return TrackerSummary(NOTHING_YET, hasData = false)
    val weekStart = startOfWeekW(today.toString())
    val thisWeek = sessions.filter { it.performed_on >= weekStart && it.performed_on <= today.toString() }
    val weekly = (7 downTo 0).map { back ->
        val start = LocalDate.parse(weekStart).minusWeeks(back.toLong())
        sessions.filter { it.performed_on >= start.toString() && it.performed_on < start.plusDays(7).toString() }
            .sumOf { sessionMinutes(it) }.toDouble()
    }
    val target = goal?.weekly_sessions_target
    return TrackerSummary(
        status = if (target != null) "${thisWeek.size} of $target sessions this week" else "${plural(thisWeek.size, "session")} this week",
        value = Math.round(thisWeek.sumOf { sessionMinutes(it) }).toString(),
        unit = "min this week",
        points = weekly,
        hasData = true,
    )
}

internal fun nutritionSummary(entries: List<FoodEntryOut>, today: LocalDate): TrackerSummary {
    val window = entries.filter { it.logged_on >= today.minusDays(29).toString() && it.logged_on <= today.toString() }
    if (window.isEmpty()) return TrackerSummary(NOTHING_YET, hasData = false)
    val byDay = window.groupBy { it.logged_on }.toSortedMap().mapValues { (_, rows) -> rows.sumOf { it.nutrients.calories } }
    return TrackerSummary(
        status = "Avg ${fmtFigure(Math.round(byDay.values.average()).toDouble())} kcal · 30 days",
        value = fmtFigure(Math.round(byDay[today.toString()] ?: 0.0).toDouble()),
        unit = "kcal today",
        points = byDay.values.toList(),
        hasData = true,
    )
}

internal fun journalSummary(entries: List<JournalEntryOut>, today: LocalDate): TrackerSummary {
    val window = entries.filter { it.entry_date >= today.minusDays(29).toString() && it.entry_date <= today.toString() }
    if (window.isEmpty()) return TrackerSummary(NOTHING_YET, hasData = false)
    val moods = window.sortedBy { it.entry_date }.mapNotNull { it.mood }
    val todays = window.firstOrNull { it.entry_date == today.toString() }?.mood
    return TrackerSummary(
        status = listOfNotNull(
            moods.takeIf { it.isNotEmpty() }?.let { "Mood avg ${String.format(java.util.Locale.getDefault(), "%.1f", it.average())}" },
            plural(window.size, "entry", "entries"),
        ).joinToString(" · "),
        value = todays?.let { m -> MOODS.firstOrNull { it.value == m }?.label },
        unit = todays?.let { "today" },
        points = moods.map { it.toDouble() },
        hasData = true,
    )
}

internal fun assessmentsSummary(rows: List<AssessmentOut>, names: Map<String, String>): TrackerSummary {
    val latest = rows.maxByOrNull { it.taken_on } ?: return TrackerSummary("No questionnaires taken", hasData = false)
    val name = names[latest.questionnaire_key] ?: latest.questionnaire_key.uppercase()
    val band = latest.severity ?: latest.band_severity
    return TrackerSummary(
        status = "$name · ${fmtShortDate(latest.taken_on)}",
        value = latest.score.toString(),
        unit = "of ${latest.max_score}",
        points = rows.filter { it.questionnaire_key == latest.questionnaire_key }.sortedBy { it.taken_on }.map { it.score.toDouble() },
        tag = latest.interpretation?.takeIf { it.isNotBlank() }?.let { word ->
            word to severityTone(band)
        },
        hasData = true,
    )
}

internal fun episodesSummary(rows: List<EpisodeOut>, today: LocalDate, zone: ZoneId = displayZone()): TrackerSummary {
    if (rows.isEmpty()) return TrackerSummary("No episodes logged", hasData = false)
    val month = java.time.YearMonth.from(today)
    val thisMonth = rows.count { java.time.YearMonth.from(localDayOf(it.started_at, zone)) == month }
    val ongoing = rows.count { it.ended_at == null }
    // By parsed instant, not the raw string — mixed UTC offsets sort wrong.
    val latest = rows.maxBy { measurementInstant(it.started_at) ?: Instant.MIN }
    val months = (5 downTo 0).map { back -> rows.count { java.time.YearMonth.from(localDayOf(it.started_at, zone)) == month.minusMonths(back.toLong()) }.toDouble() }
    return TrackerSummary(
        status = "${latest.kind.replace('_', ' ').replaceFirstChar { it.uppercase() }} · $thisMonth this month",
        value = thisMonth.toString(),
        unit = "this month",
        points = months,
        tag = if (ongoing > 0) "$ongoing ongoing" to Tone.OCHRE else null,
        hasData = true,
    )
}

internal fun regimenSummary(regimens: List<SupplementOut>, now: Instant = Instant.now()): TrackerSummary {
    val active = regimens.filter { it.active && !it.course_complete }
    if (active.isEmpty()) return TrackerSummary("Nothing active", hasData = false)
    // Weighted by the doses each schedule expected over the same 30 days (scoredDoses —
    // the expected-dose weight RegimenAdherenceCard combines regimens with, each capped at 100%
    // first) — so this row can't disagree with the Supplements page's own figure over an
    // unweighted mean of adherence_30d. An as-needed item expects nothing, so it never contributes
    // to (or is mistaken for missing) the history; "as needed" is the schedule's word.
    val weighted = active.mapNotNull { r ->
        // The regimen's own day, the one the server's doses_today and adherence_30d use.
        val today = LocalDate.parse(scheduleDayOf(r, todayDate().toString(), now))
        val expected = scoredDoses(r, mapOf(today.toString() to r.doses_today), today.minusDays(29), today, today)
            ?.expected?.takeIf { it > 0 }?.toDouble()
            ?: return@mapNotNull null
        val fraction = r.adherence_30d ?: return@mapNotNull null
        (fraction.coerceAtMost(1.0) * expected) to expected
    }
    val expected = weighted.sumOf { it.second }
    val allAsNeeded = active.all { takenAsNeeded(it) }
    val historyLabel = when {
        allAsNeeded -> "As needed"
        // An aggregate has no schedule-specific prediction: the neutral word.
        expected <= 0.0 -> ADHERENCE_BUILDING
        else -> "30 days"
    }
    return TrackerSummary(
        status = "${active.size} active · $historyLabel",
        value = if (expected > 0.0) "${Math.round(weighted.sumOf { it.first } / expected * 100)}%" else null,
        unit = if (expected > 0.0) "taken" else null,
        hasData = true,
    )
}

internal fun treatmentsSummary(cycles: List<TreatmentCycleOut>, today: LocalDate): TrackerSummary {
    val current = cycles.filter { it.status !in TREATMENT_FINISHED_STATUSES }.maxByOrNull { it.started_on }
        ?: return TrackerSummary("No treatment in progress", hasData = cycles.isNotEmpty())
    val status = cycleStatus(current.started_on, current.cycle_length_days, current.cycles_planned, today.toString())
    val next = nextInfusion(current.started_on, current.cycle_length_days, current.cycles_planned, today.toString())
    return TrackerSummary(
        status = "${current.regimen} · ${status.label}",
        value = next?.let { relativeDay(it.on, today.toString()).replaceFirstChar { c -> c.uppercase() } },
        unit = next?.let { "next treatment" },
        hasData = true,
    )
}

internal fun cycleSummary(logs: List<CycleLogOut>, pregnancies: List<PregnancyOut>, pref: CyclePreferenceOut?, today: LocalDate): TrackerSummary {
    if (logs.isEmpty()) return TrackerSummary("No days logged", hasData = false)
    // cycleOptionsFor (CycleScreen.kt) is the one place pregnant/postpartum/suppressesOvulation
    // are derived — a copy here that dropped postpartum/suppressesOvulation could tell someone on
    // ovulation-suppressing contraception, or newly postpartum, that they're in a "Fertile window".
    val stats = analyzeCycles(logs, today.toString(), cycleOptionsFor(pregnancies, pref))
    return TrackerSummary(
        status = listOfNotNull(stats.currentCycleDay?.let { "Day $it" }, PHASE_LABEL[stats.phase],
            stats.daysUntilNextPeriod?.let { estimateLabel(it, EstimateKind.PERIOD) }).joinToString(" · "),
        hasData = true,
    )
}

internal fun pregnancySummary(pregnancies: List<PregnancyOut>, today: LocalDate): TrackerSummary {
    val active = pregnancies.firstOrNull { it.active == true } ?: return TrackerSummary("No active pregnancy", hasData = false)
    val age = gestationalAge(active, today.toString()) ?: return TrackerSummary("Pregnancy in progress", hasData = true)
    return TrackerSummary(
        status = listOfNotNull("Week ${age.weeks} · trimester ${age.trimester}",
            age.daysUntilDue?.let { estimateLabel(it, EstimateKind.DUE_DATE) }).joinToString(" · "),
        hasData = true,
    )
}

internal fun newbornSummary(logs: List<NewbornLogOut>, nowMs: Long, today: LocalDate, zone: ZoneId = displayZone()): TrackerSummary {
    if (logs.isEmpty()) return TrackerSummary("Nothing logged yet", hasData = false)
    val todays = logs.filter { localDayOf(it.started_at, zone) == today }
    val feedGap = minutesSinceLastFeed(logs, nowMs)
    return TrackerSummary(
        status = feedGap?.let { "Last feed ${feedGapLabel(it)}" } ?: "No feeds logged",
        value = newbornDaySummary(todays).feeds.toString(),
        unit = "feeds today",
        hasData = true,
    )
}

/** Growth percentiles apply to a child: a member with a birth date under 20. The one
 *  place that age check is made — [loadTrackerSummary] calls it too, to skip reading a year of
 *  weights for an adult in the first place. */
internal fun growthEligible(member: MemberDto?, today: LocalDate): Boolean {
    val born = member?.birth_date?.let { runCatching { LocalDate.parse(it) }.getOrNull() } ?: return false
    return java.time.Period.between(born, today).years < 20
}

internal fun growthSummary(member: MemberDto?, weights: List<MeasurementOut>, today: LocalDate): TrackerSummary {
    if (!growthEligible(member, today) || weights.isEmpty()) {
        return TrackerSummary("Percentile charts", hasData = false)
    }
    // By parsed instant, not the raw string — mixed UTC offsets sort wrong.
    val newest = latestMeasurementForComputation(weights) ?: return TrackerSummary("Percentile charts", value="—", hasData=true)
    return TrackerSummary("Percentile charts", value = fmtFigure(newest.value), unit = newest.unit, hasData = true)
}

/** Core rows always render; others only after a read — on data, or on FAILURE (absence is never inferred
 *  from a failed read). Pending conditional rows wait off-screen rather than flash in and out. */
internal fun trackerVisible(tracker: TrendTracker, summary: Result<TrackerSummary>?): Boolean = when {
    tracker.core -> true
    summary == null -> false
    summary.isFailure -> true
    else -> summary.getOrThrow().hasData
}

internal fun trackerRoute(tracker: TrendTracker, memberId: String, flagOn: (String) -> Boolean): String = when (tracker) {
    TrendTracker.REGIMEN -> if (flagOn("medications")) "medications/$memberId" else "supplements/$memberId"
    TrendTracker.EXERCISE -> "exercise/$memberId"
    TrendTracker.NUTRITION -> "nutrition/$memberId"
    TrendTracker.NEWBORN -> "newborn"
    TrendTracker.TREATMENTS -> "treatments"
    TrendTracker.ALL_ENTRIES -> Dest.AllEntries.route
    else -> "${tracker.dest.route}/$memberId"
}

/** At most three summary reads in flight — the MoreLiveSummaries shape, for the same reason. Shared by Trends'
 *  tracker rows and Today's day-so-far reads, so the two tabs together never exceed it. */
internal val trendSummaryPermits = Semaphore(MAX_CONCURRENT_SUMMARIES)

internal suspend fun loadTrackerSummary(
    tracker: TrendTracker,
    repo: DossierMDRepository,
    session: Session,
    memberId: String,
    member: MemberDto?,
    today: LocalDate,
    nowMs: Long,
): TrackerSummary {
    val fid = session.activeFamilyId
    val start14 = today.minusDays(13).toString()
    val end = today.toString()
    return when (tracker) {
        TrendTracker.SLEEP -> sleepSummary(repo.api.sleepEntries(fid, memberId, start14, end, null), today)
        TrendTracker.EXERCISE -> coroutineScope {
            val goal = async { boundedRead { repo.api.workoutGoal(fid, memberId) }.getOrNull() }
            exerciseSummary(repo.api.workoutSessionHistory(fid, memberId, today.minusWeeks(8).toString(), end).completeOrThrow(), goal.await(), today)
        }
        TrendTracker.NUTRITION -> {
            val start = today.minusDays(29).toString()
            val read = repo.foodHistory(fid, memberId, start, end).requireFrom(start)
            val summary = nutritionSummary(read.rows, today)
            val captures = readQueueOrKeep(repo.offlineQueue(), emptyList(), emptyList()) { it.projectionSnapshot() }
            if (!foodWaiting(captures, fid, memberId, start..end, read)) summary
            else summary.copy(status = if (summary.hasData) "${summary.status} · food waiting to sync" else FOOD_WAITING)
        }
        TrendTracker.JOURNAL ->
            if (!canReadJournal(member, session.me.id, canEdit(session))) TrackerSummary("Private to its owner", hasData = false)
            else journalSummary(repo.api.journalEntries(fid, memberId, today.minusDays(29).toString(), end), today)
        TrendTracker.ASSESSMENTS -> coroutineScope {
            val names = async {
                // A label lookup only: on a failed catalog read `assessmentsSummary` falls back to
                // the raw key (`questionnaire_key.uppercase()`), never to a false "no questionnaires"
                // claim — so degrading the LABEL on failure, not the fact, is correct here.
                val catalog = boundedRead { repo.api.questionnaireCatalog(fid).questionnaires.associate { it.key to it.short_name } }
                if (catalog.isSuccess) catalog.getOrThrow() else emptyMap()
            }
            assessmentsSummary(repo.api.assessments(fid, memberId, null, null, null, 20), names.await())
        }
        TrendTracker.EPISODES -> episodesSummary(
            // Bounded to the six months the sparkline draws. A summary over a window that could not
            // be read to its end fails as "Summary unavailable", never counts a prefix.
            repo.api.episodeHistory(fid, memberId, start = today.withDayOfMonth(1).minusMonths(5).toString(), end = null).completeOrThrow(),
            today,
        )
        TrendTracker.REGIMEN -> regimenSummary(
            repo.api.supplements(fid, memberId, includeInactive = false, kind = null).filter {
                (it.kind == "medication" && session.flag("medications")) || (it.kind != "medication" && session.flag("supplements"))
            },
        )
        TrendTracker.TREATMENTS -> treatmentsSummary(repo.api.treatmentCycles(fid, memberId), today)
        TrendTracker.CYCLE -> coroutineScope {
            // Unlike ASSESSMENTS' label lookup above, both of these feed cycleOptionsFor's
            // pregnant/postpartum/suppressesOvulation flags — defaulting a FAILED read to "not
            // pregnant"/"no suppression" is exactly the false "Fertile window" claim its own KDoc
            // warns about, so a failed read here must fail the whole summary (trackerRow already
            // renders that as "Summary unavailable"), never degrade to an empty/null default.
            // Switched off by the OPERATOR, /pregnancies refuses and there is no pregnancy data to know:
            // a known "no pregnancy", or the row could never be anything but "Summary unavailable".
            // Hidden only by this person (hidden_features), their pregnancy still exists, so it is read.
            val pregnancies = async {
                if (!session.operatorFlag("pregnancy")) emptyList()
                else boundedRead { repo.api.pregnancyHistory(fid, memberId).completeOrThrow() }.getOrThrow()
            }
            val pref = async { boundedRead { repo.api.cyclePreference(fid, memberId) }.getOrThrow() }
            cycleSummary(repo.api.cycleLogs(fid, memberId, today.minusDays(365).toString(), null), pregnancies.await(), pref.await(), today)
        }
        TrendTracker.PREGNANCY -> pregnancySummary(repo.api.pregnancyHistory(fid, memberId).completeOrThrow(), today)
        // Newest first: the collected window always holds today and the last feed.
        TrendTracker.NEWBORN -> newbornSummary(repo.api.newbornLogHistory(fid, memberId).items, nowMs, today)
        // Skip the read entirely for an adult — growthSummary would discard it anyway, but
        // not before decrypting a year of weight readings on every Trends visit.
        TrendTracker.GROWTH -> growthSummary(
            member,
            if (growthEligible(member, today)) {
                measurementRequestBounds(start = today.minusYears(1).toString(), end = null, tz = null).let { measurementBounds -> repo.api.measurements(fid, memberId, metricType = "weight", start = measurementBounds.start, end = measurementBounds.end, limit = null, offset = null, maxPoints = 200, tz = measurementBounds.tz) }
            } else {
                emptyList()
            },
            today,
        )
        TrendTracker.INTIMACY -> intimacySummary(
            repo.api.cycleLogs(fid, memberId, today.minusDays(365).toString(), null, intimacyOnly = true),
        )
        TrendTracker.ALL_ENTRIES -> TrackerSummary("Every reading, dose and note", hasData = true)
    }
}
