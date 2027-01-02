package com.dossiermd.ui

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.TextAutoSize
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Contrast
import androidx.compose.material.icons.outlined.Remove
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.IntakeHistoryRead
import com.dossiermd.ui.design.ModalBottomSheet
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.SheetHeader
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import java.time.LocalDate

// The dose history. TWIN: web lib/doseHistory.ts + components/DoseHistory.tsx ↔ iOS UI/DoseHistory.swift.

internal val DOSE_HISTORY_RANGES = listOf("5w" to "5 weeks", "90d" to "90 days", "1y" to "1 year", "all" to "All time")

/** The first day a range shows: five whole Monday-first weeks ending with this one, or the shared
 *  preset's start. Null for "all". */
internal fun doseHistoryStart(range: String, today: LocalDate): LocalDate? =
    if (range == "5w") today.minusDays(today.dayOfWeek.value - 1L + 28) else rangeBounds(TimeRangeSel(range), today).first

/** How one day reads. [OFF] is never counted: nothing due, before the start, or today unfinished. */
internal enum class DoseDayLook(val label: String) {
    ALL("All taken"), SOME("Some taken"), MISSED("Missed"), OFF("Not counted"), UNKNOWN("Not loaded")
}

/** [level] is [intakeLevelOf]'s; a counted day short of its target with no dose at all is a miss. */
internal fun doseDayLook(level: Int, taken: Int): DoseDayLook = when {
    level < 0 -> DoseDayLook.UNKNOWN
    level == 2 -> DoseDayLook.ALL
    level == 1 -> if (taken > 0) DoseDayLook.SOME else DoseDayLook.MISSED
    else -> DoseDayLook.OFF
}

/**
 * The month name over each week column that starts a month, by column: the week holding its first
 * visible day. A name less than three columns before the next is dropped, because the two would
 * print over each other.
 */
internal fun gridMonthLabels(weeks: List<List<LocalDate>>, start: LocalDate, end: LocalDate): Map<Int, String> {
    val starts = mutableListOf<Pair<Int, Int>>()
    weeks.forEachIndexed { i, week ->
        val month = week.lastOrNull { it in start..end }?.monthValue ?: return@forEachIndexed
        if (starts.lastOrNull()?.second != month) starts += i to month
    }
    return starts.filterIndexed { n, (column, _) -> n == starts.lastIndex || starts[n + 1].first - column >= 3 }
        .associate { (column, month) -> column to fmtMonthName(month) }
}

/** The sheet's leading figure and the line under it, over [days] (oldest first). */
internal fun doseHistorySummary(days: List<Pair<String, DoseDayLook>>, asNeeded: Boolean, skipped: Int, today: String): Pair<String, String?> {
    val counted = days.filter { it.second == DoseDayLook.ALL || it.second == DoseDayLook.SOME || it.second == DoseDayLook.MISSED }
    val all = counted.count { it.second == DoseDayLook.ALL }
    val extra = if (skipped > 0) "$skipped ${if (skipped == 1) "dose" else "doses"} skipped" else null
    val first = counted.firstOrNull()?.first ?: return (if (asNeeded) "No doses in this period" else "No days to count in this period") to extra
    val since = if (LocalDate.parse(first).plusMonths(11) > LocalDate.parse(today)) fmtShortDate(first) else fmtDate(first)
    val figure = if (asNeeded) "$all ${if (all == 1) "day" else "days"}" else "$all of ${counted.size} ${if (counted.size == 1) "day" else "days"}"
    return figure to listOfNotNull("${if (asNeeded) "with a dose" else "all doses taken"}, since $since", extra).joinToString(" · ")
}

/** "1 of 2 doses taken", or the count beside why nothing was expected. [today] anchors a schedule with
 *  no start, as it does for the grid. */
internal fun doseDaySummary(supplement: SupplementOut, entries: List<SupplementIntakeOut>, date: String, outside: Boolean, today: String): String {
    val schedule = scheduleOf(supplement, today)
    val due = doseTarget(supplement, schedule, date) ?: 0
    val taken = entries.count { it.isTaken }
    if (outside || due == 0 || taken > due) return takenLabel(entries) + " · " + if (outside) "outside active period" else doseTargetLabel(supplement, schedule, date)
    return "$taken of $due ${if (due == 1) "dose" else "doses"} taken${skippedSuffix(entries.size - taken)}"
}

/** Whether [date] is outside the regimen. [effStart] is [effectiveStart], which reads every dose: work it out once, not per day. */
internal fun outsideRegimen(supplement: SupplementOut, effStart: String, date: String): Boolean =
    date < effStart || supplement.ended_on?.let { date > it } == true

/** The first day that counts; with no start date, the day of the first dose taken. */
internal fun effectiveStart(supplement: SupplementOut, intakes: List<SupplementIntakeOut>, fallback: String): String =
    supplement.started_on ?: intakes.filter { it.isTaken }.minOfOrNull { it.taken_on } ?: fallback

/** What a day cell says to a screen reader, for any day: the dose list is read once for the whole grid. */
private fun doseDayDescriber(supplement: SupplementOut, intakes: List<SupplementIntakeOut>, today: String, personName: String): (String, DoseDayLook) -> String {
    val byDay = intakes.groupBy { it.taken_on }
    val effStart = effectiveStart(supplement, intakes, today)
    val schedule = scheduleOf(supplement, today)
    return { iso, look ->
        val entries = byDay[iso].orEmpty()
        val status = if (look == DoseDayLook.UNKNOWN) "Dose history unavailable" else takenLabel(entries) + " · " +
            if (outsideRegimen(supplement, effStart, iso)) "outside active period" else doseTargetLabel(supplement, schedule, iso)
        listOf("${fmtDate(iso)} — $status", personName, supplement.name, entries.joinToString(", ") { intakeHistoryLabel(it) })
            .filter { it.isNotEmpty() }.joinToString(" · ")
    }
}

private class LookStyle(val fill: Color, val ink: Color, val line: Color, val icon: ImageVector?)

@Composable
private fun DoseDayLook.style(): LookStyle {
    val surface = MaterialTheme.colorScheme.surface
    val sage = toneColor(Tone.SAGE)
    val ochre = toneColor(Tone.OCHRE)
    val line = MaterialTheme.colorScheme.outlineVariant
    return when (this) {
        DoseDayLook.ALL -> LookStyle(sage, surface, sage, Icons.Outlined.Check)
        DoseDayLook.SOME -> LookStyle(toneTint(Tone.OCHRE), MaterialTheme.colorScheme.onSurface, ochre, Icons.Outlined.Contrast)
        DoseDayLook.MISSED -> LookStyle(ochre, surface, ochre, Icons.Outlined.Remove)
        DoseDayLook.OFF -> LookStyle(Color.Transparent, MaterialTheme.colorScheme.onSurfaceVariant, line, null)
        DoseDayLook.UNKNOWN -> LookStyle(MaterialTheme.colorScheme.surfaceVariant, MaterialTheme.colorScheme.onSurfaceVariant, MaterialTheme.colorScheme.surfaceVariant, null)
    }
}

/** The colour key: each swatch with its icon and its words. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun DoseHistoryKey(asNeeded: Boolean, off: Boolean, unknown: Boolean) {
    val looks = listOfNotNull(
        DoseDayLook.ALL, DoseDayLook.SOME.takeUnless { asNeeded }, DoseDayLook.MISSED.takeUnless { asNeeded },
        DoseDayLook.OFF.takeIf { off }, DoseDayLook.UNKNOWN.takeIf { unknown },
    )
    FlowRow(horizontalArrangement = Arrangement.spacedBy(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        looks.forEach { look ->
            val style = look.style()
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Box(Modifier.size(18.dp).clip(RoundedCornerShape(5.dp)).background(style.fill).border(1.dp, style.line, RoundedCornerShape(5.dp)),
                    contentAlignment = Alignment.Center) {
                    style.icon?.let { Icon(it, contentDescription = null, tint = if (look == DoseDayLook.SOME) style.line else style.ink, modifier = Modifier.size(12.dp)) }
                }
                Text(if (asNeeded && look == DoseDayLook.ALL) "Dose taken" else look.label, style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

/** Five Monday-first weeks of days to tap, this week last. */
@Composable
private fun DoseCalendar(
    supplement: SupplementOut, intakes: List<SupplementIntakeOut>, start: LocalDate, today: LocalDate,
    selected: String, lookOf: (String) -> DoseDayLook, personName: String, focus: DateGridFocus, onSelect: (String) -> Unit,
) {
    val largeText = LocalDensity.current.fontScale > 1.3f
    val describe = remember(supplement, intakes, today, personName) { doseDayDescriber(supplement, intakes, today.toString(), personName) }
    Column(Modifier.semantics { collectionInfo = CollectionInfo(5, 7) }, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(Modifier.clearAndSetSemantics {}, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            (1..7).forEach { MutedCentred(fmtWeekdayName(it).let { name -> if (largeText) name.take(1) else name }, Modifier.weight(1f)) }
        }
        for (week in 0 until 5) Row(Modifier.height(IntrinsicSize.Max), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            for (column in 0 until 7) {
                val date = start.plusDays(week * 7L + column)
                val iso = date.toString()
                // The month is named where it changes. Large type has room for the number only; the card below names the day.
                val label = if (!largeText && (date == start || date.dayOfMonth == 1)) fmtShortDate(iso) else date.dayOfMonth.toString()
                if (date > today) {
                    Box(Modifier.weight(1f).heightIn(min = 46.dp).clearAndSetSemantics {}, contentAlignment = Alignment.Center) { FittedLabel(label, MaterialTheme.colorScheme.onSurfaceVariant) }
                } else key(iso) {
                    val look = lookOf(iso)
                    val style = look.style()
                    val isSelected = iso == selected
                    Column(
                        Modifier.weight(1f).fillMaxHeight().heightIn(min = 46.dp)
                            .dateGridTarget(focus, iso, start.toString(), today.toString(), "month", 1)
                            .then(if (isSelected || focus.focused == iso) Modifier.border(2.dp, MaterialTheme.colorScheme.onSurface, ControlShape) else Modifier)
                            .padding(if (isSelected || focus.focused == iso) 4.dp else 0.dp)
                            .clip(RoundedCornerShape(if (isSelected) 9.dp else 12.dp))
                            .background(style.fill)
                            .then(if (look == DoseDayLook.SOME) Modifier.border(1.dp, style.line, RoundedCornerShape(if (isSelected) 9.dp else 12.dp)) else Modifier)
                            .clickable { focus.active = iso; onSelect(iso) }
                            .clearAndSetSemantics {
                                contentDescription = describe(iso, look)
                                this.selected = isSelected
                                role = Role.Button
                                collectionItemInfo = CollectionItemInfo(week, 1, column, 1)
                                onClick { focus.active = iso; onSelect(iso); true }
                            },
                        verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        FittedLabel(label, style.ink)
                        style.icon?.let { Icon(it, contentDescription = null, tint = if (look == DoseDayLook.SOME) style.line else style.ink, modifier = Modifier.size(14.dp)) }
                    }
                }
            }
        }
        DateGridAnnouncement(focus.announcement)
    }
}

/** A day's name, shrunk to its cell: a cut-off "Aug 10" would read as another date. */
@Composable
private fun FittedLabel(text: String, color: Color) = Text(
    text, color = color, style = MaterialTheme.typography.labelMedium, maxLines = 1, softWrap = false, overflow = TextOverflow.Visible,
    autoSize = TextAutoSize.StepBased(minFontSize = 7.sp, maxFontSize = MaterialTheme.typography.labelMedium.fontSize, stepSize = 0.5.sp),
)

@Composable
private fun MutedCentred(text: String, modifier: Modifier = Modifier) = Text(
    text, modifier, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
    textAlign = TextAlign.Center, maxLines = 1, softWrap = false,
)

/** Fades the left edge while there are older weeks beyond it. */
private fun Modifier.fadeOlder(scroll: ScrollState): Modifier =
    graphicsLayer { compositingStrategy = CompositingStrategy.Offscreen }.drawWithContent {
        drawContent()
        if (scroll.value > 0) drawRect(Brush.horizontalGradient(listOf(Color.Transparent, Color.Black), endX = 32.dp.toPx()), blendMode = BlendMode.DstIn)
    }

/** One small square a day, a column a week, from [windowStart] to [today]; opens on the newest week.
 *  [onDayTap] null = read-only (the hub tile). */
@Composable
internal fun IntakeHeatmap(
    supplement: SupplementOut,
    intakes: List<SupplementIntakeOut>,
    windowStart: LocalDate,
    today: LocalDate,
    onDayTap: ((String) -> Unit)? = null,
    dayKnown: (String) -> Boolean = { true },
    statusToday: LocalDate = today,
    personName: String = "",
    focusState: DateGridFocus? = null,
    selected: String? = null,
) {
    val start = minOf(windowStart, today)
    val localFocus = rememberDateGridFocus(start.toString(), today.toString(), statusToday.toString())
    val focus = focusState ?: localFocus
    val levelOf = remember(supplement, intakes, statusToday, dayKnown) { intakeLevelOf(supplement, intakes, statusToday.toString(), dayKnown) }
    val describe = remember(supplement, intakes, statusToday, personName) { doseDayDescriber(supplement, intakes, statusToday.toString(), personName) }
    val takenOn = remember(intakes) { intakes.filter { it.isTaken }.groupingBy { it.taken_on }.eachCount() }
    val weeks = remember(start, today) {
        generateSequence(start.minusDays(start.dayOfWeek.value - 1L)) { it.plusDays(7) }.takeWhile { it <= today }
            .map { monday -> (0L until 7L).map { monday.plusDays(it) } }.toList()
    }
    val months = gridMonthLabels(weeks, start, today)
    // Opens on the newest week: a start position past the end settles on the end.
    val scroll = remember(start, today) { ScrollState(Int.MAX_VALUE) }
    val shape = RoundedCornerShape(3.dp)
    Box {
        Column(Modifier.fadeOlder(scroll).horizontalScroll(scroll), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Row(Modifier.clearAndSetSemantics {}, horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                weeks.indices.forEach { i ->
                    Box(Modifier.width(13.dp)) {
                        // The last two columns have no room to their right.
                        Text(months[i].orEmpty(),
                            Modifier.wrapContentWidth(if (i >= weeks.size - 2) Alignment.End else Alignment.Start, unbounded = true),
                            style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, softWrap = false, maxLines = 1)
                    }
                }
            }
            Column(Modifier.semantics { collectionInfo = CollectionInfo(7, weeks.size) }, verticalArrangement = Arrangement.spacedBy(3.dp)) {
                for (row in 0 until 7) Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                    weeks.forEachIndexed { column, week ->
                        val date = week[row]
                        if (date < start || date > today) Spacer(Modifier.size(13.dp)) else key(date) {
                            val iso = date.toString()
                            val look = doseDayLook(levelOf(iso), takenOn[iso] ?: 0)
                            val style = look.style()
                            val description = describe(iso, look)
                            val ring = iso == selected || focus.focused == iso
                            Box(Modifier.size(13.dp)
                                .dateGridTarget(focus, iso, start.toString(), today.toString(), "heatmap", 1)
                                .clip(shape).background(style.fill)
                                .border(if (ring) 2.dp else 1.dp, if (ring) MaterialTheme.colorScheme.onSurface else style.line, shape)
                                .clickable(enabled = onDayTap != null) { focus.active = iso; onDayTap?.invoke(iso) }
                                .semantics {
                                    contentDescription = description
                                    this.selected = iso == selected
                                    collectionItemInfo = CollectionItemInfo(row, 1, column, 1)
                                })
                        }
                    }
                }
            }
        }
        DateGridAnnouncement(focus.announcement)
    }
}

/** What was recorded on the selected day. Looking writes nothing; removing an entry asks first. */
@Composable
internal fun DoseDayCard(
    date: String, today: String, personName: String, supplement: SupplementOut,
    history: Result<List<SupplementIntakeOut>>?, editable: Boolean, busy: Boolean, error: String?,
    onRemove: (String) -> Unit, onPrevious: (() -> Unit)? = null, onNext: (() -> Unit)? = null, steps: Boolean = false,
) {
    var removalId by remember(date, supplement.id, personName) { mutableStateOf<String?>(null) }
    // Read-safe: the card says "Loading" or "unavailable" below before it counts anything.
    val all = history?.getOrNull().orEmpty()
    val rows = all.filter { it.taken_on == date }.sortedBy { it.taken_at ?: "" }
    fun description(entry: SupplementIntakeOut): String = regimenRemovalDescription(
        regimenInspectionTime(entry.taken_at), personName, supplement.name, date, entry.dose,
        rows.indexOf(entry) + 1, rows.size, rows.count { regimenInspectionTime(it.taken_at) == regimenInspectionTime(entry.taken_at) } > 1,
        skipped = !entry.isTaken,
    )
    Column(
        Modifier.fillMaxWidth().testTag("dose-day-card").border(1.dp, MaterialTheme.colorScheme.outlineVariant, CardShape).padding(horizontal = 16.dp, vertical = 12.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Column(Modifier.weight(1f).semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite }) {
                Text((if (date == today) "Today, " else "") + fmtDayHeading(date, includeYear = date.take(4) != today.take(4)), style = MaterialTheme.typography.titleSmall)
                MutedText(when {
                    history == null -> "Loading dose history…"
                    history.isFailure -> "Dose history is unavailable for this day."
                    else -> doseDaySummary(supplement, rows, date, outsideRegimen(supplement, effectiveStart(supplement, all, today), date), today)
                })
            }
            if (steps) {
                OutlinedIconButton(onClick = { onPrevious?.invoke() }, enabled = onPrevious != null, shape = ControlShape, modifier = Modifier.size(44.dp)) {
                    Icon(Icons.AutoMirrored.Outlined.KeyboardArrowLeft, contentDescription = "Day before")
                }
                OutlinedIconButton(onClick = { onNext?.invoke() }, enabled = onNext != null, shape = ControlShape, modifier = Modifier.size(44.dp)) {
                    Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = "Day after")
                }
            }
        }
        rows.forEachIndexed { i, entry ->
            HorizontalDivider(Modifier.padding(top = if (i == 0) 12.dp else 0.dp), color = MaterialTheme.colorScheme.outlineVariant)
            Row(Modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(listOfNotNull("Skipped".takeIf { !entry.isTaken }, regimenInspectionTime(entry.taken_at), entry.dose?.takeIf { it.isNotBlank() }).joinToString(" · "),
                    Modifier.weight(1f), style = MaterialTheme.typography.bodyLarge)
                if (editable) com.dossiermd.ui.design.TextButton(enabled = !busy, onClick = { removalId = entry.id },
                    modifier = Modifier.heightIn(min = 44.dp).semantics { contentDescription = description(entry) }) { Text("Remove") }
            }
        }
    }
    rows.find { it.id == removalId }?.takeIf { editable || busy }?.let { entry ->
        com.dossiermd.ui.design.ConfirmDialog(title = "Remove this entry?", body = description(entry), confirmLabel = "Remove this entry", dismissLabel = "Go back",
            destructive = true, busy = busy, error = error,
            onDismiss = { removalId = null }, onConfirm = { if (editable && !busy) onRemove(entry.id) })
    }
}

/** One item's recorded doses: the last five weeks as a calendar, or a longer range as small squares,
 *  and what was recorded on the selected day. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun DoseHistorySheet(
    repo: DossierMDRepository,
    familyId: String,
    editable: Boolean,
    supplement: SupplementOut,
    personName: String,
    today: LocalDate = todayDate(),
    onAuthorizationError: (Throwable) -> Boolean,
    onDismiss: () -> Unit,
    onChanged: () -> Unit,
) {
    var refresh by remember { mutableStateOf(0) }
    val todayStr = today.toString()
    var picked by remember(familyId, supplement.id, personName) { mutableStateOf(todayStr) }
    val removal = rememberFormWrite(listOf(repo, familyId, supplement.id, personName))
    var live by remember { mutableStateOf(true) }
    DisposableEffect(Unit) { onDispose { live = false } }
    var range by remember { mutableStateOf("5w") }
    val rangeStart = doseHistoryStart(range, today)
    // With no start date the first dose ever taken is the start, so every range reads back to it.
    val requestStart = supplement.started_on?.let { minOf(rangeStart?.toString() ?: it, todayStr) } ?: "1900-01-01"
    val historyRead = loadRetained<IntakeHistoryRead>(listOf(familyId, supplement.id, requestStart, todayStr), refresh) {
        regimenOwnedRequest(onAuthorizationError) { repo.supplementIntakesCovered(familyId, supplement.id, requestStart, todayStr) }
    }
    val intakes = historyRead.result
    val known = intakes?.isSuccess == true && historyRead.refreshError == null
    val coverage = intakes?.getOrNull()?.coverage
    // Read-safe: the history shows its own read state.
    val list = intakes?.getOrNull()?.rows.orEmpty()
    val first = effectiveStart(supplement, list, todayStr)
    val windowStart = minOf(rangeStart ?: LocalDate.parse(first), today)
    val selectedDate = picked.takeIf { it in windowStart.toString()..todayStr } ?: todayStr
    val focus = rememberDateGridFocus(windowStart.toString(), todayStr, todayStr)
    val dayKnown: (String) -> Boolean = { day -> known && coverage?.contains(day) != false }
    val levelOf = intakeLevelOf(supplement, list, todayStr, dayKnown)
    val takenOn = list.filter { it.isTaken }.groupingBy { it.taken_on }.eachCount()
    val lookOf: (String) -> DoseDayLook = { doseDayLook(levelOf(it), takenOn[it] ?: 0) }
    val days = generateSequence(windowStart) { it.plusDays(1) }.takeWhile { it <= today }.map { it.toString() to lookOf(it.toString()) }.toList()
    val asNeeded = scheduleOf(supplement, todayStr).pattern == "as_needed"
    val select: (String) -> Unit = { picked = it; focus.active = it }

    // Only a confirmed entry id reaches this connected-only writer; selection never queues.
    fun removeEntry(id: String) {
        if (!editable || OfflineState.offline || !known) return
        removal.run("Could not remove this entry. Try again.", write = {
            regimenOwnedRequest(onAuthorizationError) { repo.api.deleteSupplementIntake(familyId, id) }
        }, onSuccess = {
            if (live) { refresh++; onChanged() }
        })
    }

    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(
            Modifier.fillMaxWidth().testTag("regimen-history-${supplement.id}").verticalScroll(rememberScrollState())
                .navigationBarsPadding().padding(start = Space.gutter, end = Space.gutter, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                SheetHeader(supplement.name, listOf("Dose history", personName).filter { it.isNotBlank() }.joinToString(" · "), Modifier.weight(1f))
                ChoiceMenu("Time range", DOSE_HISTORY_RANGES, range) { range = it }
            }
            when {
                intakes == null -> MutedText("Loading dose history…")
                !known -> SectionReadError("Dose history is unavailable. Try again.", onRetry = { refresh++ })
                else -> {
                    val skipped = list.count { !it.isTaken && it.taken_on >= windowStart.toString() }
                    val (figure, caption) = doseHistorySummary(days, asNeeded, skipped, todayStr)
                    Column(Modifier.semantics(mergeDescendants = true) {}) {
                        Text(figure, style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Medium)
                        caption?.let { MutedText(it) }
                    }
                }
            }
            if (range == "5w") DoseCalendar(supplement, list, windowStart, today, selectedDate, lookOf, personName, focus, select)
            else IntakeHeatmap(supplement, list, windowStart, today, onDayTap = select, dayKnown = dayKnown,
                personName = personName, focusState = focus, selected = selectedDate)
            val unknown = known && days.any { it.second == DoseDayLook.UNKNOWN }
            DoseHistoryKey(asNeeded, off = range != "5w", unknown = unknown)
            if (unknown) coverage?.let { MutedText("This phone holds doses from ${fmtDate(it.start)} to ${fmtDate(it.end)}. Other days are not counted.") }
            val day = LocalDate.parse(selectedDate)
            DoseDayCard(
                selectedDate, todayStr, personName, supplement,
                when {
                    intakes == null -> null
                    !dayKnown(selectedDate) -> Result.failure(IllegalStateException("Dose history unavailable"))
                    else -> Result.success(list)
                },
                editable && !OfflineState.offline, removal.busy, removal.error, ::removeEntry, steps = range != "5w",
                onPrevious = if (day > windowStart) ({ select(day.minusDays(1).toString()) }) else null,
                onNext = if (day < today) ({ select(day.plusDays(1).toString()) }) else null,
            )
            if (range != "5w" && known) EarlierDoseDays(days, list, todayStr)
        }
    }
}

/** "Mon 7 Sep", with the year once it is another one. */
private fun weekdayAndDate(day: String, today: String): String =
    fmtWeekdayName(LocalDate.parse(day).dayOfWeek.value) + " " + if (day.take(4) == today.take(4)) fmtShortDate(day) else fmtDate(day)

/** The fortnight before today, newest first, with each day's times and recorded amounts. */
@Composable
private fun EarlierDoseDays(days: List<Pair<String, DoseDayLook>>, intakes: List<SupplementIntakeOut>, today: String) {
    val byDay = intakes.groupBy { it.taken_on }
    val earlier = days.asReversed().filter { (day, look) -> day != today && (byDay.containsKey(day) || look == DoseDayLook.MISSED) }.take(14)
    if (earlier.isEmpty()) return
    Column {
        SectionLabel("Earlier days", Modifier.padding(bottom = 6.dp))
        earlier.map { (day, _) -> weekdayAndDate(day, today) to (byDay[day]?.let(::intakeHistoryDetail) ?: "Missed") }.forEach { (heading, doses) ->
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Row(Modifier.fillMaxWidth().padding(vertical = 10.dp).semantics(mergeDescendants = true) {}, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(heading, style = MaterialTheme.typography.bodyMedium)
                Text(doses, Modifier.weight(1f), textAlign = TextAlign.End,
                    style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}
