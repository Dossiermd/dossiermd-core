package com.dossiermd.ui

import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.Button
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.ExpandMore
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space
import java.time.Instant
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit
import java.time.LocalDate
import java.time.OffsetDateTime

/**
 * Twin of `web/src/lib/timeRange.ts` + `web/src/components/TimeRangeChips.tsx` — the ONE
 * shared time-range model & selector for every chart/analytics window (7D / 14D / 30D /
 * 90D / 1Y / All + a custom date range), so the glucose card, sleep, nutrition, exercise,
 * and measurements screens all offer the SAME selector. Keep in lockstep with the web file.
 */
data class TimeRangeSel(
    val preset: String = "30d", // 7d | 14d | 30d | 90d | 1y | all | custom
    val start: String? = null, // YYYY-MM-DD, only when preset == "custom"
    val end: String? = null,
)

data class RangePreset(val key: String, val label: String, val days: Long?)

val TIME_RANGE_PRESETS = listOf(
    RangePreset("7d", "7D", 7),
    RangePreset("14d", "14D", 14),
    RangePreset("30d", "30D", 30),
    RangePreset("90d", "90D", 90),
    RangePreset("1y", "1Y", 365),
    RangePreset("all", "All", null),
)

val DEFAULT_RANGE = TimeRangeSel(preset = "30d")

/** Measurement-only half-open UTC window. TWIN: web timeRange.ts ↔ iOS UI/TimeRange.swift. */
data class MeasurementWindow(
    val start: String, val end: String, val tz: String,
    val startDate: String, val endDate: String,
    val calendarDays: Int?, val startInstant: Instant, val endExclusiveInstant: Instant,
) {
    fun contains(instant: Instant): Boolean = !instant.isBefore(startInstant) && instant.isBefore(endExclusiveInstant)
}

private fun measurementDates(start: LocalDate, end: LocalDate, zone: ZoneId, all: Boolean = false): MeasurementWindow {
    val first = start.atStartOfDay(zone).toInstant()
    val after = end.plusDays(1).atStartOfDay(zone).toInstant()
    return MeasurementWindow(first.toString(), after.toString(), zone.id, start.toString(), end.toString(),
        if (all) null else (ChronoUnit.DAYS.between(start, end) + 1).toInt(), first, after)
}

fun measurementFetchBounds(sel: TimeRangeSel, zone: ZoneId = displayZone(), now: Instant = Instant.now()): MeasurementWindow {
    val today = now.atZone(zone).toLocalDate()
    if (sel.preset == "custom") {
        val start = LocalDate.parse(requireNotNull(sel.start))
        val end = LocalDate.parse(requireNotNull(sel.end))
        return measurementDates(minOf(start, end), maxOf(start, end), zone)
    }
    val days = TIME_RANGE_PRESETS.find { it.key == sel.preset }?.days
    return measurementDates(if (days == null) LocalDate.of(1900, 1, 1) else today.minusDays(days - 1), today, zone, days == null)
}

/** Editable custom dates may be incomplete. TWIN: iOS editableMeasurementWindow. */
fun validMeasurementRange(sel: TimeRangeSel): Boolean = sel.preset != "custom" || listOf(sel.start, sel.end).all { value ->
    value != null && Regex("\\d{4}-\\d{2}-\\d{2}").matches(value) && runCatching { LocalDate.parse(value) }.isSuccess
}

fun editableMeasurementWindow(sel: TimeRangeSel, zone: ZoneId = displayZone(), now: Instant = Instant.now()): MeasurementWindow? =
    if (validMeasurementRange(sel)) measurementFetchBounds(sel, zone, now) else null

data class MeasurementRequestBounds(val start: String?, val end: String?, val tz: String)

fun measurementRequestBounds(start: String? = null, end: String? = null, tz: String? = null): MeasurementRequestBounds {
    val zone = if (tz.isNullOrBlank()) displayZone() else ZoneId.of(tz)
    fun resolve(value: String?, isEnd: Boolean): String? {
        if (value == null) return null
        if (Regex("\\d{4}-\\d{2}-\\d{2}").matches(value)) {
            val date = LocalDate.parse(value)
            return (if (isEnd) date.plusDays(1) else date).atStartOfDay(zone).toInstant().toString()
        }
        OffsetDateTime.parse(value) // Refuse newly authored naive timestamps; preserve exact offsets/precision.
        return value
    }
    return MeasurementRequestBounds(resolve(start, false), resolve(end, true), zone.id)
}

/** Instant membership, independent of the reading's stored offset. TWIN: iOS measurementContains. */
fun measurementContains(value: String, win: MeasurementWindow): Boolean =
    runCatching { win.contains(OffsetDateTime.parse(value).toInstant()) }.getOrDefault(false)

fun clampMeasurementWindow(win: MeasurementWindow, maxDays: Int): MeasurementWindow {
    val floor = LocalDate.parse(win.endDate).minusDays(maxDays.toLong() - 1)
    return if (LocalDate.parse(win.startDate) >= floor) win
        else measurementDates(floor, LocalDate.parse(win.endDate), ZoneId.of(win.tz))
}

fun measurementBucketBounds(win: MeasurementWindow): Pair<String, String>? {
    val start = win.startInstant.atOffset(ZoneOffset.UTC)
    val end = win.endExclusiveInstant.atOffset(ZoneOffset.UTC)
    if (start.toLocalTime() != java.time.LocalTime.MIDNIGHT || end.toLocalTime() != java.time.LocalTime.MIDNIGHT) return null
    return Pair(start.toLocalDate().toString(), end.toLocalDate().minusDays(1).toString())
}

/** Resolve a selection to `[start, end]` dates; `start == null` means all-time. */
fun rangeBounds(sel: TimeRangeSel, today: LocalDate = todayDate()): Pair<LocalDate?, LocalDate> {
    if (sel.preset == "custom" && sel.start != null && sel.end != null) {
        val s = runCatching { LocalDate.parse(sel.start) }.getOrNull()
        val e = runCatching { LocalDate.parse(sel.end) }.getOrNull()
        if (s != null && e != null) return if (s <= e) Pair(s, e) else Pair(e, s)
    }
    val days = TIME_RANGE_PRESETS.find { it.key == sel.preset }?.days
    return if (days != null) Pair(today.minusDays(days), today) else Pair(null, today)
}

/** Is a calendar date within the selected range? */
fun inRange(date: LocalDate, sel: TimeRangeSel, today: LocalDate = todayDate()): Boolean {
    val (start, end) = rangeBounds(sel, today)
    return (start == null || !date.isBefore(start)) && !date.isAfter(end)
}

/** Is an ISO timestamp (or date) within the selected range? Lenient on parse failure. */
fun inRangeInstant(measuredAt: String, sel: TimeRangeSel): Boolean {
    val d = runCatching { OffsetDateTime.parse(measuredAt).toLocalDate() }
        .getOrElse {
            runCatching { LocalDate.parse(measuredAt.take(10)) }.getOrElse { return true }
        }
    return inRange(d, sel)
}

/** The presets a screen may auto-fit to, narrowest first. 7D is deliberately absent: auto-fit
 *  only ever WIDENS a screen's default, it never narrows what a person is shown. */
val AUTO_FIT_PRESETS = listOf("14d", "30d", "90d", "1y", "all")

/**
 * The narrowest preset at or above [floor] whose window contains the series' newest reading — the
 * window a screen opens on, so it never opens on "No readings in this range" over a history that
 * exists (one mood reading 32 days old opened a window onto nothing). `latestMs` null (no reading
 * known) keeps the floor.
 *
 * The boundary is deliberately one day INSIDE the preset (`days - 1`): the fetch floor is a
 * calendar date the server reads in its own zone, so a reading exactly N days old can land on
 * either side of it — auto-fit must never pick a window whose fetch then misses the reading. Epoch
 * arithmetic only, no time zones, so the twins can't disagree about a boundary.
 *
 * [floor] is the screen's own default window: web opens at 14D, Android and iOS at 90D (and pass
 * "90d"). TWIN: web `lib/timeRange.ts` autoFitPreset, iOS `UI/TimeRange.swift` autoFitPreset.
 */
fun autoFitPreset(latestMs: Long?, now: Long = System.currentTimeMillis(), floor: String = "14d"): String {
    val from = AUTO_FIT_PRESETS.indexOf(floor).coerceAtLeast(0)
    if (latestMs == null) return AUTO_FIT_PRESETS[from]
    for (key in AUTO_FIT_PRESETS.drop(from)) {
        val days = TIME_RANGE_PRESETS.find { it.key == key }?.days ?: return key // "all" holds it
        if (latestMs >= now - (days - 1) * 86_400_000L) return key
    }
    return "all"
}

/** "in the last 30 days" / "in the last year" / "in this date range" — how an empty-window line
 *  names the window it looked in. TWIN: web/iOS `windowPhrase`. */
fun windowPhrase(sel: TimeRangeSel): String {
    if (sel.preset == "custom") return "in this date range"
    if (sel.preset == "1y") return "in the last year"
    val days = TIME_RANGE_PRESETS.find { it.key == sel.preset }?.days
    return if (days == null) "on record" else "in the last $days days"
}

/**
 * Does the series' newest reading PREDATE the chosen window's start? Only then is
 * the window provably empty, so only then may an empty chart say "No X readings in this window ·
 * latest … on …". A newest reading AFTER a custom range's end proves nothing: older readings can
 * still sit inside that range, hidden only by the ≤366-day fetch clamp or a coverage fallback. "All"
 * has no start, so nothing predates it. The floor is UTC midnight — where the naive
 * "…T00:00:00" fetch bound starts. TWIN: iOS `UI/TimeRange.swift` newestPredatesWindow; web
 * MeasurementsPage computes the same test inline (`emptyWindow`).
 */
fun newestPredatesWindow(newestMs: Long?, sel: TimeRangeSel, today: LocalDate = todayDate()): Boolean {
    val start = rangeBounds(sel, today).first ?: return false
    return newestMs != null && newestMs < dateStartMillis(start.toString())
}

/** The button that jumps an empty window to one holding readings: "Show 90 days", "Show 1 year",
 *  "Show all". TWIN: web/iOS `showWindowLabel`. */
fun showWindowLabel(preset: String): String {
    if (preset == "1y") return "Show 1 year"
    if (preset == "all") return "Show all"
    val days = TIME_RANGE_PRESETS.find { it.key == preset }?.days
    return if (days == null) "Show all" else "Show $days days"
}

/** Number of days the range covers (for "last N days" fetches); null for all/custom. */
fun rangeDays(sel: TimeRangeSel): Long? {
    if (sel.preset == "custom") return null
    return TIME_RANGE_PRESETS.find { it.key == sel.preset }?.days
}

/**
 * For day-anchored trend charts (nutrition/exercise) that need a bar count: presets → their
 * days; 1Y/All → 365; Custom → its span (capped at 366).
 */
fun trendDaysFor(sel: TimeRangeSel): Int {
    rangeDays(sel)?.let { return it.toInt() }
    if (sel.preset == "custom" && sel.start != null && sel.end != null) {
        val (s, e) = rangeBounds(sel)
        if (s != null) {
            val span = java.time.temporal.ChronoUnit.DAYS.between(s, e).toInt() + 1
            return span.coerceIn(1, 366)
        }
    }
    return 365 // "all"
}

/** The one shared selector: preset chips (7D/14D/30D/90D/1Y/All) + a "Custom" chip. Picking
 *  "Custom" morphs the row **in place** into from/to date fields (with a close button to
 *  return to the presets), animated. Twin of web `TimeRangeChips.tsx`. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun TimeRangeChips(value: TimeRangeSel, onChange: (TimeRangeSel) -> Unit) =
    TimeRangeChips(value = value, compact = false, onChange = onChange)

/** Compact header presentation; the existing selector and date-editing contract are unchanged. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun TimeRangeChips(value: TimeRangeSel, compact: Boolean, onChange: (TimeRangeSel) -> Unit) {
    val isCustom = value.preset == "custom"
    // Remember the last non-custom preset so the close button restores it.
    var lastPreset by remember { mutableStateOf(if (isCustom) "30d" else value.preset) }
    LaunchedEffect(value.preset) { if (value.preset != "custom") lastPreset = value.preset }

    AnimatedContent(
        targetState = isCustom,
        transitionSpec = { (fadeIn() + slideInHorizontally { it / 4 }) togetherWith fadeOut() },
        label = "range-swap",
    ) { custom ->
        if (custom) {
            // Custom range — occupies the space the presets did, with a close button.
            val largeText = androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.3f
            val todayStr = todayDate().toString()
            if (largeText) {
                Column(
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    DateField(
                        label = "From",
                        value = value.start ?: "",
                        maxDate = value.end ?: todayStr,
                        onChange = { onChange(value.copy(preset = "custom", start = it)) },
                    )
                    DateField(
                        label = "To",
                        value = value.end ?: "",
                        maxDate = todayStr,
                        onChange = { onChange(value.copy(preset = "custom", end = it)) },
                    )
                    TextButton(onClick = { onChange(TimeRangeSel(preset = lastPreset)) }) {
                        Text("Exit custom range")
                    }
                }
            } else {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(Modifier.weight(1f)) {
                        DateField(
                            label = "From",
                            value = value.start ?: "",
                            maxDate = value.end ?: todayStr,
                            onChange = { onChange(value.copy(preset = "custom", start = it)) },
                        )
                    }
                    Column(Modifier.weight(1f)) {
                        DateField(
                            label = "To",
                            value = value.end ?: "",
                            maxDate = todayStr,
                            onChange = { onChange(value.copy(preset = "custom", end = it)) },
                        )
                    }
                    IconButton(onClick = { onChange(TimeRangeSel(preset = lastPreset)) }) {
                        Icon(Icons.Default.Close, contentDescription = "Exit custom range")
                    }
                }
            }
        } else if (compact) {
            com.dossiermd.ui.design.HubSubTabs(
                tabs = TIME_RANGE_PRESETS.map { com.dossiermd.ui.design.SubTab(it.label, it.key) } +
                    com.dossiermd.ui.design.SubTab("Custom", "custom"),
                selected = value.preset,
                onSelect = { tab ->
                    if (tab.route == "custom") {
                        val today = todayDate()
                        onChange(TimeRangeSel("custom", value.start ?: today.minusDays(14).toString(), value.end ?: today.toString()))
                    } else onChange(TimeRangeSel(preset = tab.route))
                },
            )
        } else {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                TIME_RANGE_PRESETS.forEach { p ->
                    FilterChip(
                        selected = value.preset == p.key,
                        onClick = { onChange(TimeRangeSel(preset = p.key)) },
                        label = { Text(p.label) },
                    )
                }
                FilterChip(
                    selected = false,
                    onClick = {
                        val today = todayDate()
                        onChange(
                            TimeRangeSel(
                                preset = "custom",
                                start = value.start ?: today.minusDays(14).toString(),
                                end = value.end ?: today.toString(),
                            ),
                        )
                    },
                    label = { Text("Custom") },
                )
            }
        }
    }
}

/** The words a [RangeMenu] pill shows — "90 days", never "90D". */
internal fun rangeMenuLabel(sel: TimeRangeSel): String = when (sel.preset) {
    "7d" -> "7 days"
    "14d" -> "14 days"
    "30d" -> "30 days"
    "90d" -> "90 days"
    "1y" -> "1 year"
    "all" -> "All time"
    "custom" -> rangeBounds(sel).let { (start, end) ->
        if (start == null) "Custom" else "${fmtShortDate(start.toString())} – ${fmtShortDate(end.toString())}"
    }
    else -> sel.preset
}

/** One choice as a pill that names it and opens a menu to change it. */
@Composable
private fun MenuPill(
    label: String,
    description: String,
    modifier: Modifier = Modifier,
    items: @Composable (close: () -> Unit) -> Unit,
) {
    var open by remember { mutableStateOf(false) }
    Box(modifier) {
        Surface(
            onClick = { open = true },
            shape = PillShape,
            color = MaterialTheme.colorScheme.surfaceVariant,
            modifier = Modifier
                .defaultMinSize(minHeight = Space.hitTarget)
                .semantics { contentDescription = "$description, $label. Change" },
        ) {
            Row(
                Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(label, style = MaterialTheme.typography.labelLarge, modifier = Modifier.weight(1f, fill = false))
                Icon(Icons.Outlined.ExpandMore, contentDescription = null, modifier = Modifier.size(16.dp))
            }
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) { items { open = false } }
    }
}

/** A [RangeMenu]-style pill over a list of `value to label` choices. */
@Composable
internal fun ChoiceMenu(name: String, options: List<Pair<String, String>>, selected: String, onSelect: (String) -> Unit) {
    MenuPill(options.firstOrNull { it.first == selected }?.second ?: name, name) { close ->
        options.forEach { (value, label) ->
            DropdownMenuItem(
                text = { Text(label) },
                onClick = { close(); onSelect(value) },
                trailingIcon = {
                    if (value == selected) Icon(Icons.Outlined.Check, contentDescription = "Selected")
                },
            )
        }
    }
}

/**
 * The time range as a pill INSIDE the card whose chart it changes (a control sits on the
 * thing it controls). It replaces the header row of 7D/14D/30D/90D/1Y/All/Custom chips on tracker screens.
 * Same model as [TimeRangeChips]; different presentation. Custom opens a titled dialog of From/To fields.
 */
@Composable
fun RangeMenu(
    value: TimeRangeSel,
    onChange: (TimeRangeSel) -> Unit,
    modifier: Modifier = Modifier,
    presets: List<RangePreset> = TIME_RANGE_PRESETS,
) {
    var customOpen by remember { mutableStateOf(false) }
    MenuPill(rangeMenuLabel(value), "Time range", modifier) { close ->
        presets.forEach { preset ->
            val sel = TimeRangeSel(preset.key)
            DropdownMenuItem(
                text = { Text(rangeMenuLabel(sel)) },
                onClick = { close(); onChange(sel) },
                trailingIcon = {
                    if (value.preset == preset.key) Icon(Icons.Outlined.Check, contentDescription = "Selected")
                },
            )
        }
        DropdownMenuItem(
            text = { Text("Custom…") },
            onClick = { close(); customOpen = true },
            trailingIcon = {
                if (value.preset == "custom") Icon(Icons.Outlined.Check, contentDescription = "Selected")
            },
        )
    }
    if (customOpen) {
        val today = todayDate()
        var start by remember { mutableStateOf(value.start ?: today.minusDays(14).toString()) }
        var end by remember { mutableStateOf(value.end ?: today.toString()) }
        FormSheet(
            asksToDiscard = false,
            onDismissRequest = { customOpen = false },
            title = { Text("Custom range") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    DateField(label = "From", value = start, onChange = { start = it })
                    DateField(label = "To", value = end, onChange = { end = it })
                }
            },
            confirmButton = {
                Button(
                    onClick = { customOpen = false; onChange(TimeRangeSel("custom", start, end)) },
                    enabled = start.isNotBlank() && end.isNotBlank(),
                ) { Text("Apply") }
            },
            dismissButton = { TextButton(onClick = { customOpen = false }) { Text("Cancel") } },
        )
    }
}

/**
 * A chart card's own first row: a title slot beside the [RangeMenu] window
 * pill, stacking onto its own line above 1.3× type so neither crowds the other. One shared
 * composable for every tracker chart card that pairs a title with the range picker —
 * Measurements, Sleep, Nutrition Trends and Exercise's volume trend — instead of four copies of
 * the same Row + largeText branch (root CLAUDE.md: one concept, one component). [title] carries
 * its own typography (a headline sentence on Measurements/Sleep, a plain [SectionLabel] on
 * Nutrition Trends/Exercise) — this composable only lays it out; behaviour and copy per caller
 * are unchanged.
 */
@Composable
fun ChartTitleRow(
    range: TimeRangeSel,
    onRangeChange: (TimeRangeSel) -> Unit,
    modifier: Modifier = Modifier,
    title: @Composable () -> Unit,
) {
    val largeText = androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.3f
    Row(
        modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Box(Modifier.weight(1f)) { title() }
        if (!largeText) RangeMenu(range, onChange = onRangeChange)
    }
    if (largeText) RangeMenu(range, onChange = onRangeChange)
}
