package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.platform.LocalDensity
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.theme.tabular
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.theme.waterFill
import com.dossiermd.ui.theme.waterTrack

/**
 * /nutrition/trends — every multi-day nutrition analysis: a metric-switchable trend chart,
 * window averages, a two-figure consistency read, and hydration history over the selected
 * window. NutritionScreen itself stays strictly single-day (see `ui/Nutrients.kt`
 * `dailyTotals`/`consistency`, which this screen consumes). Twin: web `pages/NutritionTrendsPage.tsx`.
 */
@Composable
fun NutritionTrendsScreen(
    vm: MainViewModel,
    session: com.dossiermd.data.Session,
    preselectMemberId: String? = null,
    currentDay: String = today(),
) {
    val repo = vm.repo
    val fid = session.activeFamilyId

    val members by load(fid) { repo.api.members(fid) }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: memberList.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Nutrition", eyebrow = "Track · Nutrition") {
            ListState(members, empty = "Add a person first.") { SectionLoading() }
        }
        return
    }

    val usage by load(fid) { repo.api.usage(fid) }
    val imperial = usage?.getOrNull()?.nutrition_units == "imperial"

    var range by remember { mutableStateOf(TimeRangeSel(preset = "7d")) }
    var metric by remember { mutableStateOf("calories") }
    var moreOpen by remember { mutableStateOf(false) }
    // Bumped by "Try again": re-keys the three person-scoped reads below.
    var refresh by remember { mutableStateOf(0) }

    // Resolve actual custom dates; presets retain their existing inclusive day counts.
    val (windowStart, day) = nutritionTrendWindow(range, currentDay)

    // The three person-scoped reads are keyed on the PERSON: `load` keeps a successful result on
    // screen while a re-keyed read is in flight, so switching person from the shell's chip showed the
    // previous person's calories, streak and hydration under the new name until the new read landed.
    // Only the reads are keyed — the chosen window and metric survive.
    // The two window reads are keyed on the window too, for the same reason: otherwise a slow read
    // of a new window scored it from the OLD window's rows ("Logged 0 of 30 days" before the 30-day
    // diary was read).
    val entries by key(fid, memberId, windowStart, day) {
        load(listOf(memberId, windowStart, day, refresh)) {
            // Trends are day totals: the whole window or a failed read, never a prefix.
            repo.foodHistory(fid, memberId, start = windowStart, end = day).requireFrom(windowStart)
        }
    }
    val goalRes by key(fid, memberId) { load(listOf(memberId, refresh)) { repo.api.nutritionGoal(fid, memberId) } }
    // NO max_points on this fetch: we need the exact per-day sum, and downsampling would
    // silently undercount a dense hydration history.
    val waterZone = displayZone()
    val waterWindow = measurementFetchBounds(TimeRangeSel("custom", windowStart.toString(), day.toString()), waterZone)
    val waterDays = dailyTotals(emptyList(), windowStart, day).associate { d ->
        d.day to measurementFetchBounds(TimeRangeSel("custom", d.day, d.day), waterZone)
    }
    val waterReadings by key(fid, memberId, windowStart, day) {
        load(listOf(listOf(memberId, windowStart, day, refresh), displayZone().id)) {
            waterWindow.let { measurementBounds -> repo.api.measurements(
                fid,
                memberId = memberId,
                metricType = "other",
                start = measurementBounds.start,
                end = measurementBounds.end, tz = measurementBounds.tz,
) }
        }
    }

    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    OnCaptureConfirmed(captureRead.writes, fid, setOf("measurement", "food_entry", "meal_preset_log")) { refresh++ }
    val waterProjection = remember(fid, session.me.id, memberId, windowStart, day) {
        com.dossiermd.data.offline.PendingProjection<MeasurementOut>()
    }
    val unconfirmedWater = dailyTotals(emptyList(), windowStart, day).any { d ->
        com.dossiermd.data.offline.projectHydration(emptyList(),
            captureRead.writes.filter { it.confirmedId == null }, fid, memberId, d.day, waterDays.getValue(d.day)).isNotEmpty()
    }
    val waterBaseline = waterProjection.baseline(waterReadings?.getOrNull(),
        !captureRead.ready || unconfirmedWater, waterReadings?.isFailure == true)
    val projectedWater = waterProjection.update(captureRead.writes, waterBaseline.orEmpty().map { it.id }.toSet())

    // A read in flight or failed is not an empty diary: until BOTH window reads have landed, the
    // summary below would typeset "Nothing logged yet" / "Logged 0 of N days" on a guess.
    val readFailure = entries?.exceptionOrNull() ?: waterReadings?.exceptionOrNull()
    val readsKnown = readFailure == null && entries != null && waterReadings != null
    val targets = effectiveTargets(goalRes?.getOrNull(), session.me.country)
    val days = remember(entries, windowStart, day) {
        // Read-safe: the summary and chart wait for both reads.
        dailyTotals(entries?.getOrNull()?.rows.orEmpty(), windowStart, day)
    }
    val chartPoints = remember(days, metric, memberId) { nutritionChartData(days, metric, memberId) }
    val hasChartData = days.any { it.logged }
    val isTrackedMetric = metric in TRACKED_NUTRIENT_KEYS
    val cons = remember(days, targets) { consistency(days, targets, "calories") }

    val loggedDays = days.filter { it.logged }
    fun windowAvg(key: String): Double? =
        if (loggedDays.isEmpty()) null else loggedDays.sumOf { it.nutrients[key] ?: 0.0 } / loggedDays.size
    val avgCalories = windowAvg("calories")
    val avgProtein = windowAvg("protein_g")
    val avgCarbs = windowAvg("carbs_g")
    val avgFat = windowAvg("fat_g")

    val hydration = (waterBaseline.orEmpty()).filter {
        it.metric_type == "other" && (it.custom_metric ?: "").trim().lowercase() == "hydration"
    }
    // Capture originals stay visible while awaiting sync, separately from checked saved totals.
    // TWIN: NutritionScreen WaterCard / iOS NutritionScreen WaterCard; web labels pending reads.
    val pendingHydration = days.flatMap { d ->
        com.dossiermd.data.offline.projectHydration(emptyList(), projectedWater, fid, memberId, d.day, waterDays.getValue(d.day))
    }
    val dailyMl = days.map { d ->
        d.day to hydrationDailyMl(com.dossiermd.data.offline.projectHydration(hydration, projectedWater, fid, memberId, d.day, waterDays.getValue(d.day))
            .filter { measurementContains(it.measured_at, waterDays.getValue(d.day)) })
    }
    val targetMl = goalRes?.getOrNull()?.water_target_ml?.toDouble() ?: 2000.0

    val largeText = LocalDensity.current.fontScale > 1.3f
    ScreenColumn("Nutrition", eyebrow = "Track · Nutrition") {
        // Metric-switchable trend chart — MeasurementChart carries the mandatory axis titles
        // + text alternative a hand-rolled chart would lack. The time range is the `RangeMenu`
        // pill in this card's first row, not a header control.
        SectionCard {
            ChartTitleRow(range, onRangeChange = { range = it }) {
                SectionLabel("${NUTRIENT_LABELS[metric] ?: metric} per day")
            }
            Box {
                ChipRow(
                    TREND_MACRO_KEYS.map { it to (NUTRIENT_LABELS[it] ?: it) } +
                        ("more" to if (isTrackedMetric) (NUTRIENT_LABELS[metric] ?: metric) else "More…"),
                    if (isTrackedMetric) "more" else metric,
                ) { if (it == "more") moreOpen = true else metric = it }
                DropdownMenu(expanded = moreOpen, onDismissRequest = { moreOpen = false }) {
                    TRACKED_NUTRIENT_KEYS.forEach { k ->
                        DropdownMenuItem(
                            text = { Text(NUTRIENT_LABELS[k] ?: k) },
                            onClick = { metric = k; moreOpen = false },
                        )
                    }
                }
            }
            // While the reads are pending or failed no chart is drawn — the state below the card
            // says why, once, and the pickers above keep working.
            if (readsKnown) {
                if (foodWaiting(captureRead.writes, fid, memberId, windowStart..day, entries?.getOrNull())) MutedText(FOOD_WAITING)
                if (goalRes?.isFailure == true) {
                    MutedText("Couldn't load your targets — showing the recommended defaults.")
                }
                if (hasChartData) {
                    MeasurementChart(
                        points = chartPoints,
                        trendCaption = true,
                        showControls = false,
                        cumulative = true,
                        cumulativeBars = false,
                        grain = Grain.DAY,
                        target = targets[metric],
                        yLabel = "${NUTRIENT_LABELS[metric] ?: metric} (${NUTRIENT_UNITS[metric] ?: ""})",
                        xLabel = "Date",
                        plotHeight = if (largeText) 200.dp else 112.dp,
                        // The generic vitals caption (range/trend-arrow + a separate "Latest"/
                        // "Target" line) is inherited from the shared chart and pushes the stat
                        // tiles below the fold at large text; a cumulative day-total series gets
                        // its own single line instead.
                        showSummary = false,
                        // One point per LOGGED calendar day: the chart's default adaptive
                        // gap rule scales its break threshold to the gaps actually present, so a
                        // single missing day among mostly-adjacent ones bridges as a straight line
                        // instead of breaking — a day-cadence series needs a fixed threshold. 1.5
                        // days: adjacent logged days (24h apart) never break; even one missing day
                        // (48h between its neighbours) always does.
                        breakGapMs = (1.5 * 24 * 60 * 60 * 1000).toLong(),
                    )
                    val periodLabel = "${days.size} day${if (days.size == 1) "" else "s"}"
                    val targetLine = targets[metric]?.let { t ->
                        val targetStr = if (metric == "calories") {
                            formatKcal(t)
                        } else {
                            val unit = NUTRIENT_UNITS[metric]
                            trim(t) + if (unit.isNullOrBlank()) "" else " $unit"
                        }
                        "Dashed line marks the $targetStr target · $periodLabel"
                    } ?: periodLabel
                    MutedText(targetLine)
                    // Read-safe: drawn only once both reads landed.
                    val estimateLine = estimatedShareLine(estimatedShare(entries?.getOrNull()?.rows.orEmpty().filter {
                        it.logged_on in windowStart..day
                    }))
                    if (estimateLine.isNotBlank()) MutedText(estimateLine)
                } else {
                    BlurredPreview(
                        title = "Nothing logged yet",
                        description = "Log food to see your trend over this window — it fills in like the preview behind this.",
                        sample = SampleKind.CHART,
                    )
                }
            }
        }

        if (pendingHydration.isNotEmpty()) {
            SectionCard("Water saved on this device") {
                pendingHydration.forEach { MutedText("${it.display()} pending on this device") }
            }
        }
        if (readFailure != null) {
            ListReadError(
                title = "Couldn't load your nutrition history",
                description = "Nothing you logged is lost — it just couldn't be read right now.",
                error = readFailure,
                attemptedAt = null,
                onRetry = { refresh++ },
            )
        } else if (!readsKnown) {
            ListReadLoading("Loading your nutrition history")
        } else {
            // Window averages — mean over LOGGED days only (a day with nothing logged is a gap in
            // the diary, not a zero-calorie day, and averaging over it would invent under-eating).
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(9.dp)) {
                Stat("Avg calories", avgCalories?.let { formatKcal(it) } ?: "—", Modifier.weight(1f))
                Stat("Avg protein", avgProtein?.let { formatMass(it, imperial) } ?: "—", Modifier.weight(1f))
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(9.dp)) {
                Stat("Avg carbs", avgCarbs?.let { formatMass(it, imperial) } ?: "—", Modifier.weight(1f))
                Stat("Avg fat", avgFat?.let { formatMass(it, imperial) } ?: "—", Modifier.weight(1f))
            }

            // Consistency — TWO figures, never collapsed into one ratio: a day you forgot to log
            // is not a day you blew your target, and hiding it would let one logged day read as a
            // perfect streak.
            SectionCard("Consistency") {
                Text(
                    // The target count waits for the goal read: scored against the DRI defaults it
                    // would be a guess about the person's targets that changes when the read lands.
                    "Logged ${cons.loggedDays} of ${cons.totalDays} days" +
                        if (goalRes != null) " · ${cons.withinTarget} within calorie target" else "",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium,
                )
            }

            // Hydration history over the selected window.
            if(hydration.isNotEmpty() && hydration.none { hydrationMl(it) != null }) SectionCard("Water") { MutedText("Water subtotal unavailable for ml — retained custom scales remain separate.") }
            val outsideScale=hydration.count { hydrationMl(it) == null }
            if(outsideScale > 0) MutedText("$outsideScale readings outside the saved ml subtotal — custom scales or metadata differ.")
            measurementExclusionNote(hydration)?.let { MutedText(it) }
            if (dailyMl.any { it.second != null }) {
                SectionCard("Water") {
                    WaterHistoryBars(dailyMl, targetMl, imperial, range.preset == "custom")
                }
            }
        }
    }
}

/** A stat tile — a bold number over a small label, in a paper card. Mirrors the per-screen
 *  `Stat`/`StatTile` helpers on Sleep/Exercise. */
@Composable
private fun Stat(label: String, value: String, modifier: Modifier = Modifier) {
    Box(modifier) {
        SectionCard {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(value, style = MaterialTheme.typography.titleLarge.tabular(), fontWeight = FontWeight.SemiBold)
                Text(label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/**
 * Water logged per day across the selected window, as a dashed-target bar strip with a text
 * alternative — generalises the day screen's old fixed-7-day bars to any window length. Beyond
 * a month of days the bars switch to a fixed width inside a horizontally-scrollable strip so a
 * 90D/1Y/All window doesn't shrink every bar to invisibility. Twin: web `WaterHistoryBars`.
 */
@Composable
internal fun WaterHistoryBars(dailyMl: List<Pair<String, Double?>>, targetMl: Double, imperial: Boolean, custom: Boolean) {
    val max = (listOf(targetMl) + dailyMl.mapNotNull { it.second }).maxOrNull()?.coerceAtLeast(1.0) ?: 1.0
    val logged = dailyMl.mapNotNull { it.second }.filter { it > 0 }
    val avg = if (logged.isNotEmpty()) logged.average() else null
    val n = dailyMl.size
    val compact = n > 31
    // Water is steel, everywhere — the same tone the glass and the day bar use, resolved from a
    // token rather than three sky-blues that stayed bright on a dark card.
    val water = waterFill()
    val fillColor = water.copy(alpha = 0.6f)
    val hitColor = water
    val track = waterTrack()
    val period = if (custom) "${fmtDate(dailyMl.first().first)} – ${fmtDate(dailyMl.last().first)}" else "Last $n day${if (n == 1) "" else "s"}"
    val desc = "Water logged · $period" +
        if (targetMl > 0) ", target ${formatWater(targetMl, imperial)}" else ""

    Column {
        if (custom) {
            MutedText(period)
            if (avg != null) MutedText("avg ${formatWaterSummary(avg, imperial)}")
        } else Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            MutedText(period)
            if (avg != null) MutedText("avg ${formatWaterSummary(avg, imperial)}")
        }
        Spacer(Modifier.height(6.dp))
        MutedText("Water volume (${waterUnit(imperial)}) · 0–${waterToDisplay(max, imperial)}")
        val trackModifier = Modifier
            .fillMaxWidth()
            .height(48.dp)
            .semantics { contentDescription = desc }
            .then(
                if (targetMl > 0) {
                    Modifier.drawWithContent {
                        drawContent()
                        val y = size.height * (1f - (targetMl / max).toFloat()).coerceIn(0f, 1f)
                        drawLine(
                            color = water.copy(alpha = 0.4f),
                            start = Offset(0f, y),
                            end = Offset(size.width, y),
                            strokeWidth = 2.dp.toPx(),
                            pathEffect = PathEffect.dashPathEffect(floatArrayOf(6.dp.toPx(), 6.dp.toPx())),
                        )
                    }
                } else {
                    Modifier
                },
            )
        if (compact) {
            Row(
                trackModifier.horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(3.dp),
                verticalAlignment = Alignment.Bottom,
            ) {
                dailyMl.forEach { (date, ml) ->
                    val hit = ml != null && targetMl > 0 && ml >= targetMl
                    Box(
                        Modifier.semantics { contentDescription = if(ml == null) "${fmtDate(date)}: subtotal unavailable for ml" else "${fmtDate(date)}: ${formatWater(ml, imperial)}" }.width(6.dp).fillMaxHeight().clip(RoundedCornerShape(2.dp)).background(track),
                        contentAlignment = Alignment.BottomCenter,
                    ) {
                        if(ml == null) MutedText("—") else Box(
                            Modifier.fillMaxWidth().fillMaxHeight((ml / max).toFloat().coerceIn(0f, 1f))
                                .background(if (hit) hitColor else fillColor, RoundedCornerShape(2.dp)),
                        )
                    }
                }
            }
        } else {
            Row(trackModifier, horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.Bottom) {
                dailyMl.forEach { (date, ml) ->
                    val hit = ml != null && targetMl > 0 && ml >= targetMl
                    Box(
                        Modifier.semantics { contentDescription = if(ml == null) "${fmtDate(date)}: subtotal unavailable for ml" else "${fmtDate(date)}: ${formatWater(ml, imperial)}" }.weight(1f).fillMaxHeight().clip(RoundedCornerShape(4.dp)).background(track),
                        contentAlignment = Alignment.BottomCenter,
                    ) {
                        if(ml == null) MutedText("—") else Box(
                            Modifier.fillMaxWidth().fillMaxHeight((ml / max).toFloat().coerceIn(0f, 1f))
                                .background(if (hit) hitColor else fillColor, RoundedCornerShape(4.dp)),
                        )
                    }
                }
            }
        }
        if (compact) {
            MutedText("${trendDateLabel(dailyMl.first().first)}–${trendDateLabel(dailyMl.last().first)} · scroll horizontally for all days")
        } else {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                MutedText(trendDateLabel(dailyMl.first().first))
                MutedText(trendDateLabel(dailyMl.last().first))
            }
        }
        MutedText(if (targetMl > 0) "Date · dashed line: ${formatWaterSummary(targetMl, imperial)} target" else "Date")
    }
}

private fun trendDateLabel(day: String): String = fmtShortDate(day)

/**
 * Adapt day totals into the synthetic `MeasurementOut` rows `MeasurementChart` renders, so the
 * trend chart inherits its axis labels, text alternative and offline rendering rather than
 * hand-rolling a second chart. Stamped at LOCAL noon (converted to an instant) rather than UTC
 * noon, so `PersonScreen`'s `atZone(ZoneId.systemDefault())` bucketing (used for cumulative
 * charts and the x-axis day labels) lands the point on the same calendar day it represents at
 * UTC+12 and beyond (NZ, Fiji, Kamchatka, …) — a UTC stamp resolves a day late there.
 * Unlogged days are OMITTED, not zero-filled: `DayTotal.logged` distinguishes "ate nothing we
 * know about" from "logged nothing at all", and the chart's own gap rule (a line breaks across
 * a stretch with no reading, same as the AGP/rollup charts) already turns a missing day into a
 * visible break rather than a literal 0-kcal dip.
 * Twin: web `nutritionChartData` in `lib/nutrition.ts`.
 */
internal fun nutritionChartData(days: List<DayTotal>, metric: String, memberId: String): List<MeasurementOut> =
    days.filter { it.logged }.map { d ->
        val instant = java.time.LocalDate.parse(d.day).atTime(12, 0)
            .atZone(java.time.ZoneId.systemDefault()).toInstant()
        MeasurementOut(
            id = "nutrition_${metric}_${d.day}",
            member_id = memberId,
            metric_type = "other",
            unit = NUTRIENT_UNITS[metric],
            measured_at = instant.toString(),
            value = d.nutrients[metric] ?: 0.0,
            custom_metric = "nutrition_$metric",
        )
    }
