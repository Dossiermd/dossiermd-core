package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.ExpandMore
import androidx.compose.material.icons.outlined.Restaurant
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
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
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.waterFill

/**
 * /nutrition/trends — every multi-day nutrition analysis over one period: a row per nutrient (its
 * target, a small bar per day and its average) that opens its chart, a two-figure consistency
 * read, and water per day. NutritionScreen itself stays strictly single-day (see `ui/Nutrients.kt`
 * `dailyTotals`/`consistency`, which this screen consumes). Twin: web `pages/NutritionTrendsPage.tsx`.
 */
@Composable
fun NutritionTrendsScreen(
    vm: MainViewModel,
    session: com.dossiermd.data.Session,
    preselectMemberId: String? = null,
    currentDay: String = today(),
    onLogFood: () -> Unit = {},
) {
    val repo = vm.repo
    val fid = session.activeFamilyId

    val members by load(fid) { repo.api.members(fid) }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: memberList.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Nutrition") {
            ListState(members, empty = "Add a person first.") { SectionLoading() }
        }
        return
    }

    val usage by load(fid) { repo.api.usage(fid) }
    val imperial = usage?.getOrNull()?.nutrition_units == "imperial"

    var range by remember { mutableStateOf(TimeRangeSel(preset = "7d")) }
    // The nutrient whose chart is open, if any, and the one picked from "Other nutrients", which
    // then has a row of its own.
    var open by remember { mutableStateOf<String?>("calories") }
    var picked by remember { mutableStateOf<String?>(null) }
    var pickerOpen by remember { mutableStateOf(false) }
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
    val cons = remember(days, targets) { consistency(days, targets, "calories") }
    val loggedDays = days.filter { it.logged }
    // Mean over LOGGED days only: a day with nothing logged is a gap in the diary, not a
    // zero-calorie day, and averaging over it would invent under-eating.
    fun average(key: String): Double = loggedDays.sumOf { it.nutrients[key] ?: 0.0 } / loggedDays.size
    // No logged food names it: an average of zero would claim none was eaten.
    fun unlisted(key: String) = key in TRACKED_NUTRIENT_KEYS && loggedDays.none { (it.nutrients[key] ?: 0.0) > 0 }
    // Withheld until the goal read settles: scored against the DRI defaults it would be a guess
    // about the person's targets that changes when the read lands.
    fun targetFor(key: String): Double? = targets[key]?.takeIf { goalRes != null && it > 0 }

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
    val targetMl = (goalRes?.getOrNull()?.water_target_ml?.toDouble() ?: 2000.0).takeIf { goalRes != null && it > 0 }

    ScreenColumn("Nutrition") {
        // One period for the whole page, so it sits above the cards rather than in one of them.
        ChartTitleRow(range, onRangeChange = { range = it }) {
            Box(Modifier.heightIn(min = Space.hitTarget), contentAlignment = Alignment.CenterStart) {
                MutedText(trendPeriodLabel(windowStart, day, days.size, range.preset == "custom"))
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
            val waiting = foodWaiting(captureRead.writes, fid, memberId, windowStart..day, entries?.getOrNull())
            if (loggedDays.isEmpty()) {
                FirstRunCard(
                    title = noFoodTitle(days.size, range.preset == "custom"),
                    description = NO_FOOD_TRENDS,
                    icon = Icons.Outlined.Restaurant,
                    action = if (!canEdit(session)) null else {
                        { Button(onClick = onLogFood) { Text("Log food") } }
                    },
                )
                if (waiting) MutedText(FOOD_WAITING)
            } else {
                SectionCard {
                    val keys = TREND_MACRO_KEYS + listOfNotNull(picked)
                    keys.forEach { key ->
                        // A newly picked nutrient opens its own chart, not the last one's zoom.
                        key(key) {
                            val target = targetFor(key)
                            NutrientTrendRow(
                                label = NUTRIENT_LABELS[key] ?: key,
                                target = target?.let { trendTargetLabel(key, it, imperial) },
                                average = if (unlisted(key)) null else nutrientAmount(key, average(key), imperial),
                                days = days.map { d -> if (d.logged) d.nutrients[key] ?: 0.0 else null },
                                onTarget = { trendOnTarget(key, it, target) },
                                open = open == key,
                                onToggle = { open = if (open == key) null else key },
                            ) {
                                if (unlisted(key)) {
                                    MutedText(UNLISTED_NUTRIENT)
                                } else {
                                    val unit = nutrientDisplayUnit(key, imperial)
                                    DayBarsChart(
                                        points = nutritionChartData(days, key, memberId, imperial),
                                        target = target?.let { nutrientToDisplay(key, it, imperial) },
                                        yLabel = "${NUTRIENT_LABELS[key] ?: key} ($unit)",
                                        bars = DayBars(MaterialTheme.colorScheme.primary) { shown ->
                                            trendOnTarget(key, shown, target?.let { nutrientToDisplay(key, it, imperial) })
                                        },
                                        start = windowStart, end = day,
                                        met = "Within target", missed = "Outside",
                                        targetText = target?.let { trendTargetLabel(key, it, imperial) },
                                    )
                                    if (key == "calories") {
                                        // Read-safe: drawn only once both reads landed.
                                        val estimateLine = estimatedShareLine(estimatedShare(entries?.getOrNull()?.rows.orEmpty().filter {
                                            it.logged_on in windowStart..day
                                        }))
                                        if (estimateLine.isNotBlank()) MutedText(estimateLine)
                                    }
                                }
                            }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        }
                    }
                    Row(
                        Modifier.fillMaxWidth().clickable(role = Role.Button) { pickerOpen = true }.heightIn(min = Space.hitTarget),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text("Other nutrients", Modifier.weight(1f), style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                        MutedText("Fiber, iron…")
                        Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    if (waiting) MutedText(FOOD_WAITING)
                    if (goalRes?.isFailure == true) {
                        MutedText("Couldn't load your targets — showing the recommended defaults.")
                    }
                }

                // TWO figures, never collapsed into one ratio: a day you forgot to log is not a day
                // you blew your target, and hiding it would let one logged day read as a perfect streak.
                SectionCard {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        CountStat(cons.loggedDays, cons.totalDays, "days logged", Modifier.weight(1f))
                        if (goalRes != null) CountStat(cons.withinTarget, cons.loggedDays, "within calorie target", Modifier.weight(1f))
                    }
                }
            }
            if (pickerOpen) {
                SearchPickerSheet(
                    title = "Other nutrients",
                    sections = listOf(PickerSection(null, TRACKED_NUTRIENT_KEYS.map { it to (NUTRIENT_LABELS[it] ?: it) })),
                    value = picked.orEmpty(),
                    keywords = emptyMap(),
                    hints = TRACKED_NUTRIENT_KEYS.associateWith { key ->
                        if (unlisted(key)) "Not listed" else "${nutrientAmount(key, average(key), imperial)} average"
                    },
                    onPick = { picked = it; open = it; pickerOpen = false },
                    onDismiss = { pickerOpen = false },
                )
            }

            // Hydration history over the selected window.
            if(hydration.isNotEmpty() && hydration.none { hydrationMl(it) != null }) SectionCard("Water") { MutedText("Water subtotal unavailable for ml — retained custom scales remain separate.") }
            val outsideScale=hydration.count { hydrationMl(it) == null }
            if(outsideScale > 0) MutedText("$outsideScale readings outside the saved ml subtotal — custom scales or metadata differ.")
            measurementExclusionNote(hydration)?.let { MutedText(it) }
            val loggedMl = dailyMl.mapNotNull { it.second }.filter { it > 0 }
            if (loggedMl.isNotEmpty()) {
                SectionCard("Water per day", action = { MutedText("${formatWaterSummary(loggedMl.average(), imperial)} on average") }) {
                    WaterDayBars(dailyMl, targetMl, imperial)
                }
            }
        }
    }
}

/** "27 Dec – 2 Jan", with years once the window is long enough for a day and month to repeat. A
 *  custom range is already named on its pill, so it gives its length. TWIN: web, iOS. */
internal fun trendPeriodLabel(start: String, end: String, days: Int, custom: Boolean): String = when {
    custom -> if (days == 1) "1 day" else "$days days"
    days > 300 -> "${fmtDate(start)} – ${fmtDate(end)}"
    else -> "${fmtShortDate(start)} – ${fmtShortDate(end)}"
}

/** TWIN: web, iOS. */
internal fun noFoodTitle(days: Int, custom: Boolean): String =
    if (custom) "No food logged in this period" else "No food logged in these $days days"

/** TWIN: web, iOS. */
internal const val NO_FOOD_TRENDS =
    "Daily calories, protein, carbs and fat appear here once food is logged. For older entries, choose a longer period above."

/** TWIN: web, iOS. */
internal const val UNLISTED_NUTRIENT = "None of the food logged in this period lists this nutrient."

/** "Target 100 g", or "Limit 2,300 mg" for a nutrient to stay under. TWIN: web, iOS. */
internal fun trendTargetLabel(key: String, target: Double, imperial: Boolean): String =
    "${if (key in LIMIT_KEYS) "Limit" else "Target"} ${nutrientAmount(key, target, imperial)}"

/** One day's amount against its target, in whatever unit both are in. No target: nothing to miss. */
private fun trendOnTarget(key: String, value: Double, target: Double?): Boolean =
    target == null || dayWithinTarget(mapOf(key to value), mapOf(key to target), key)

/** One nutrient: its target, a small bar per day, its average, and its chart when open. */
@Composable
private fun NutrientTrendRow(
    label: String,
    target: String?,
    average: String?,
    days: List<Double?>,
    onTarget: (Double) -> Boolean,
    open: Boolean,
    onToggle: () -> Unit,
    chart: @Composable () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            Modifier.fillMaxWidth()
                .clickable(role = Role.Button, onClickLabel = if (open) "hide the chart" else "show the chart", onClick = onToggle)
                .semantics { stateDescription = if (open) "Expanded" else "Collapsed" }
                .heightIn(min = Space.hitTarget),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text(label, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                if (target != null) MutedText(target)
            }
            if (!open && average != null && LocalDensity.current.fontScale <= 1.3f) MiniDayBars(days, onTarget)
            Column(horizontalAlignment = Alignment.End) {
                Text(average ?: "Not listed", style = MaterialTheme.typography.titleMedium.tabular(), fontWeight = FontWeight.SemiBold)
                if (average != null) MutedText("average")
            }
            Icon(
                Icons.Outlined.ExpandMore,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.rotate(if (open) 180f else 0f),
            )
        }
        if (open) chart()
    }
}

/** A row's own small bars. Decorative: the average beside them and the chart behind the row say it. */
@Composable
private fun MiniDayBars(days: List<Double?>, onTarget: (Double) -> Boolean) {
    val color = MaterialTheme.colorScheme.primary
    val max = days.mapNotNull { it }.maxOrNull()?.takeIf { it > 0 } ?: return
    Canvas(Modifier.size(width = 76.dp, height = 26.dp)) {
        val slot = size.width / days.size
        val w = (slot * 0.7f).coerceAtMost(8.dp.toPx())
        days.forEachIndexed { i, v ->
            if (v == null) return@forEachIndexed
            val h = (v / max).toFloat() * size.height
            drawRoundRect(
                color = if (onTarget(v)) color else color.copy(alpha = MISSED_DAY_ALPHA),
                topLeft = Offset(slot * i + (slot - w) / 2, size.height - h),
                size = Size(w, h),
                cornerRadius = CornerRadius(w / 4),
            )
        }
    }
}

@Composable
private fun CountStat(count: Int, of: Int, label: String, modifier: Modifier) {
    Column(modifier.semantics(mergeDescendants = true) {}) {
        Text("$count of $of", style = MaterialTheme.typography.titleLarge.tabular(), fontWeight = FontWeight.SemiBold)
        MutedText(label)
    }
}

/** The page's one chart: a bar per day against a dashed target, with its key. */
@Composable
private fun DayBarsChart(
    points: List<MeasurementOut>,
    target: Double?,
    yLabel: String,
    bars: DayBars,
    start: String,
    end: String,
    met: String,
    missed: String,
    targetText: String?,
) {
    MeasurementChart(
        points = points,
        showControls = false,
        range = TimeRangeSel("custom", start, end),
        cumulative = true,
        grain = Grain.DAY,
        target = target,
        yLabel = yLabel,
        plotHeight = if (LocalDensity.current.fontScale > 1.3f) 220.dp else 168.dp,
        showSummary = false,
        dayBars = bars,
    )
    if (targetText != null) {
        ColourKey(
            listOf(bars.color to met, bars.color.copy(alpha = MISSED_DAY_ALPHA) to missed),
            dashed = toneColor(Tone.OCHRE) to targetText,
        )
    }
}

/** Water logged per day. A day with none, or none in the ml scale, is a gap. Twin: web `WaterDayBars`, iOS. */
@Composable
internal fun WaterDayBars(dailyMl: List<Pair<String, Double?>>, targetMl: Double?, imperial: Boolean) {
    fun shown(ml: Double) = if (imperial) ml / ML_PER_FLOZ else ml
    val target = targetMl?.let(::shown)
    DayBarsChart(
        points = dailyMl.mapNotNull { (date, ml) ->
            ml?.takeIf { it > 0 }?.let {
                MeasurementOut(
                    id = "water_$date", member_id = "", metric_type = "other", unit = waterUnit(imperial),
                    measured_at = civilNoonIso(date), value = shown(it), custom_metric = "hydration",
                )
            }
        },
        target = target,
        yLabel = "Water (${waterUnit(imperial)})",
        // Water is steel, everywhere: the same tone the glass and the day bar use.
        bars = DayBars(waterFill()) { target == null || it >= target },
        start = dailyMl.first().first, end = dailyMl.last().first,
        met = "Target reached", missed = "Below target",
        targetText = targetMl?.let { "Target ${formatWaterSummary(it, imperial)}" },
    )
}

/**
 * Adapt day totals into the synthetic `MeasurementOut` rows `MeasurementChart` renders, so the
 * trend chart inherits its axis labels, text alternative and offline rendering rather than
 * hand-rolling a second chart. Stamped at [civilNoonIso], as every chart point that stands for a
 * whole day is.
 * Unlogged days are OMITTED, not zero-filled: `DayTotal.logged` distinguishes "ate nothing we
 * know about" from "logged nothing at all", so a missing day is a gap between bars rather than a
 * literal 0-kcal day. Protein, carbs and fat are in the family's food units.
 * Twin: web `nutritionChartData` in `lib/nutrition.ts`.
 */
internal fun nutritionChartData(days: List<DayTotal>, metric: String, memberId: String, imperial: Boolean = false): List<MeasurementOut> =
    days.filter { it.logged }.map { d ->
        MeasurementOut(
            id = "nutrition_${metric}_${d.day}",
            member_id = memberId,
            metric_type = "other",
            unit = nutrientDisplayUnit(metric, imperial),
            measured_at = civilNoonIso(d.day),
            value = nutrientToDisplay(metric, d.nutrients[metric] ?: 0.0, imperial),
            custom_metric = "nutrition_$metric",
        )
    }
