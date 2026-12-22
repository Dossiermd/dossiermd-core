package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Notifications
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import com.dossiermd.ui.theme.calendarOutsideColor
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.EventOut
import com.dossiermd.data.MemberDto
import java.time.LocalDate
import java.time.YearMonth

// The recurring "do this" nudge types are `REMINDER_EVENT_TYPES` (Screens.kt — the canonical
// list shared with the Reminders page and the backend's SELF_LOG_REMINDER_TYPES). They're the
// ones that pile up on every day: hidden in the past when the unit's "hide past reminders"
// setting is on, collapsed into one summary chip in the future (see routineChipLabel), and
// dropped entirely by the Reminders toggle. Mirrors the web CalendarWidget.

// How many event lines a day cell shows before overflowing into "+N more".
private const val CELL_ROWS = 3

/**
 * The one-line summary a day's routine nudges collapse into. A 16-supplement stack repeating
 * daily would otherwise fill every future cell with "Take …" rows and bury the one appointment
 * behind "+15 more" — the calendar's job is to show what's *unusual* about a day, so the routine
 * part gets one chip and real events (appointments, tests, classes, vaccinations) always render
 * individually. Twin of the web `routineChipLabel` in CalendarWidget.tsx.
 */
private fun routineChipLabel(events: List<EventOut>): String {
    val noun = if (events.all { it.event_type == "supplement" }) "dose" else "reminder"
    return "${events.size} $noun${if (events.size == 1) "" else "s"}"
}

/**
 * The dates a (possibly recurring) event falls on within [start, end] inclusive — so
 * a daily reminder shows on every day of a month view, a weekly one on each chosen
 * weekday, etc. A one-off yields just its own date if in range. Occurrences run
 * forward from `scheduled_for`, honouring specific weekdays (`recurrence_weekdays`,
 * Mon=0..Sun=6 CSV, weekly only), `recurrence_until`, and `recurrence_count`. Capped
 * to avoid runaway loops. Twin: web/src/lib/schedule.ts ↔ iOS UI/CalendarMonth.swift.
 * Mirrors app/services/schedule.py add_interval/next_occurrence_date: clamp from
 * the PREVIOUS occurrence, include the current date, and count it as remaining.
 */
fun occurrencesInRange(event: EventOut, start: LocalDate, end: LocalDate): List<LocalDate> {
    val anchor = runCatching { LocalDate.parse(event.scheduled_for) }.getOrNull() ?: return emptyList()
    val out = mutableListOf<LocalDate>()
    val interval = event.recurrence_interval ?: 0
    val unit = event.recurrence_unit

    if (interval <= 0 || unit == null) {
        if (!anchor.isBefore(start) && !anchor.isAfter(end)) out += anchor
        return out
    }

    val until = event.recurrence_until?.let { runCatching { LocalDate.parse(it) }.getOrNull() }
    val maxCount = event.recurrence_count ?: Int.MAX_VALUE
    val hardCap = 750 // safety bound on iterations

    val weekdays = if (unit == "week") (event.recurrence_weekdays ?: "").split(",")
        .mapNotNull { it.trim().toIntOrNull() }.filter { it in 0..6 }.distinct().sorted()
    else emptyList()
    val iterationCap = if (weekdays.isNotEmpty()) hardCap * 7 else hardCap
    val weekdayEnd = anchor.plusDays(hardCap * 7L) // preserve the weekday scan's horizon

    var cursor = anchor
    var k = 0
    while (k < iterationCap && !cursor.isAfter(end) && k < maxCount) {
        if (weekdays.isNotEmpty() && !cursor.isBefore(weekdayEnd)) break
        if (k > 0 && until != null && cursor.isAfter(until)) break
        if (!cursor.isBefore(start) && !cursor.isAfter(end)) out += cursor
        cursor = when (unit) {
            "day" -> cursor.plusDays(interval.toLong())
            "week" -> {
                val dow = cursor.dayOfWeek.value - 1 // Mon=0
                val later = weekdays.firstOrNull { it > dow }
                when {
                    later != null -> cursor.plusDays((later - dow).toLong())
                    weekdays.isNotEmpty() -> cursor.minusDays(dow.toLong())
                        .plusWeeks(interval.toLong()).plusDays(weekdays.first().toLong())
                    else -> cursor.plusWeeks(interval.toLong())
                }
            }
            "month" -> cursor.plusMonths(interval.toLong())
            "year" -> cursor.plusYears(interval.toLong())
            else -> break
        }
        k++
    }
    return out
}

/** Dates (inclusive) whose events are read for a month grid. */
internal data class CalendarGridWindow(val start: LocalDate, val end: LocalDate)

/** The Monday on which [month]'s 42-cell grid starts. */
private fun gridStart(month: YearMonth): LocalDate =
    month.atDay(1).let { it.minusDays((it.dayOfWeek.value - 1).toLong()) }

/**
 * The window to read for [month]'s grid, or null when the default event read already holds it:
 * the server answers that one from 366 days before its UTC today, with every coming event. Two
 * days are given up because the account's day and the UTC day can differ by one. Web always reads
 * its visible window (`gridWindow` in components/CalendarWidget.tsx), which shows the same months.
 * Twin: iOS UI/CalendarMonth.swift.
 */
internal fun calendarGridWindow(month: YearMonth, today: LocalDate): CalendarGridWindow? {
    val first = gridStart(month)
    if (!first.isBefore(today.minusDays(364))) return null
    return CalendarGridWindow(first, first.plusDays(41))
}

/**
 * Month calendar grid mirroring the web `CalendarWidget`: 7-col Monday-start weeks,
 * prev/next/today nav, per-day event summaries coloured per member (seeded on the avatar
 * hue), and one target per date opening that day's full list. Choosing an event there
 * fires [onEventClick] — the caller routes that into the shared `EventDetailDialog`,
 * so the grid never duplicates the event-mutation wiring. Recurring events expand
 * across the visible month via [occurrencesInRange]; past occurrences of recurring
 * reminders are hidden when [hidePast] is on, and a day's remaining routine nudges
 * collapse into ONE static summary chip ("8 doses").
 */
@Composable
@OptIn(ExperimentalLayoutApi::class)
fun MonthGrid(
    events: List<EventOut>,
    members: List<MemberDto>,
    hidePast: Boolean,
    today: LocalDate,
    onEventClick: (EventOut) -> Unit,
    selectedEventId: String? = null,
    selectionEnabled: Boolean = false,
    onDayOpen: () -> Unit = {},
    onWindowChange: () -> Unit = {},
    onFilterChange: () -> Unit = {},
    // Hoisted by a caller that reads the visible month's events.
    month: MutableState<YearMonth> = remember { mutableStateOf(YearMonth.from(today)) },
    // Why this month's events are not known yet; said in place of a day's count.
    readMessage: String? = null,
) {
    var cursor by month
    var dayList by remember { mutableStateOf<LocalDate?>(null) }
    // The Reminders toggle hides every recurring "do this" nudge (measurement/supplement/sleep).
    var showReminders by remember { mutableStateOf(true) }

    // 42-cell (6-week) Monday-start grid covering the visible month.
    val cells = remember(cursor) { gridStart(cursor).let { first -> (0 until 42).map { first.plusDays(it.toLong()) } } }
    val rangeStart = cells.first()
    val rangeEnd = cells.last()
    val focus = rememberDateGridFocus(rangeStart.toString(), rangeEnd.toString(), today.toString())
    fun dayCount(rows: List<EventOut>) = readMessage ?: "${rows.size} event${if (rows.size == 1) "" else "s"}"
    fun closeDay() { dayList = null; focus.restore() }

    fun nameOf(id: String): String = members.firstOrNull { it.id == id }?.display_name ?: "Someone"

    // Expand every (possibly recurring) event into the days it falls on within the grid.
    val display = LocalRegimenEventDisplay.current
    val byDay: Map<LocalDate, List<EventOut>> = remember(events, cells, hidePast, today, showReminders) {
        val map = HashMap<LocalDate, MutableList<EventOut>>()
        for (e in events) {
            if (!showReminders && e.event_type in REMINDER_EVENT_TYPES) continue
            // Only the *active* (scheduled) occurrence expands across future days. Resolved
            // occurrences are history — show each once on its own date, or they'd duplicate.
            var occ = if (e.status == "scheduled") {
                occurrencesInRange(e, rangeStart, rangeEnd)
            } else {
                runCatching { LocalDate.parse(e.scheduled_for) }.getOrNull()
                    ?.takeIf { !it.isBefore(rangeStart) && !it.isAfter(rangeEnd) }
                    ?.let { listOf(it) } ?: emptyList()
            }
            // Hide past reminder occurrences when the setting is on — keeps the calendar
            // forward-looking and stops daily nudges painting every elapsed day.
            if (hidePast && e.event_type in REMINDER_EVENT_TYPES) {
                occ = occ.filter { !it.isBefore(today) }
            }
            for (d in occ) map.getOrPut(d) { mutableListOf() }.add(e)
        }
        map
    }

    Column(Modifier.fillMaxWidth()) {
        RegimenDisplayFeedback(byDay.values.any { rows -> rows.any { it.supplement_id != null } })
        // TWIN: iOS MonthGrid / web MonthGrid — controls yield a row before squeezing words.
        FlowRow(
            Modifier.fillMaxWidth().padding(bottom = 8.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Box(Modifier.align(Alignment.CenterVertically)) {
                Text(
                    fmtCalendarHeading(cursor.atDay(1).toString()),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                DateGridAnnouncement(focus.announcement)
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconButton(
                    onClick = {
                        onFilterChange()
                        showReminders = !showReminders
                    },
                ) {
                    Icon(
                        Icons.Outlined.Notifications,
                        contentDescription = if (showReminders) "Hide reminders" else "Show reminders",
                        tint = if (showReminders) {
                            MaterialTheme.colorScheme.primary
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                    )
                }
                TextButton(onClick = {
                    onWindowChange()
                    cursor = YearMonth.from(today)
                }) { Text("Today") }
                IconButton(onClick = {
                    onWindowChange()
                    cursor = cursor.minusMonths(1)
                }) {
                    Icon(Icons.AutoMirrored.Outlined.KeyboardArrowLeft, contentDescription = "Previous month")
                }
                IconButton(onClick = {
                    onWindowChange()
                    cursor = cursor.plusMonths(1)
                }) {
                    Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = "Next month")
                }
            }
        }

        // Measure at the current font scale and pane width; full names remain accessible.
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val textMeasurer = rememberTextMeasurer()
            val style = MaterialTheme.typography.labelSmall.copy(fontWeight = FontWeight.Medium)
            val weekdays = (1..7).map { fmtWeekdayName(it, false) }
            val abbreviatedWidth = weekdays.maxOf { textMeasurer.measure(it.take(3), style).size.width }
            val narrow = abbreviatedWidth > constraints.maxWidth / 7
            Row(Modifier.fillMaxWidth()) {
                weekdays.forEach { weekdayName ->
                    Text(
                        if (narrow) weekdayName.take(1) else weekdayName.take(3),
                        modifier = Modifier.weight(1f).semantics { contentDescription = weekdayName },
                        style = style,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        softWrap = false,
                    )
                }
            }
        }

        // Six weeks of seven day cells; TalkBack keeps every date in the collection.
        Column(Modifier.semantics { collectionInfo = CollectionInfo(6, 7) }) {
            for (week in 0 until 6) {
                Row(Modifier.fillMaxWidth()) {
                    for (dow in 0 until 7) {
                        val d = cells[week * 7 + dow]
                        key(d) {
                            DayCell(
                                date = d,
                                inMonth = d.month == cursor.month,
                                isToday = d == today,
                                dayEvents = byDay[d].orEmpty(),
                                today = today,
                                accentFor = { e -> memberAccentColor(nameOf(e.member_id)) },
                                selectedEventId = selectedEventId,
                                selectionEnabled = selectionEnabled,
                                onMore = {
                                    focus.active = d.toString()
                                    onDayOpen()
                                    dayList = d
                                },
                                description = "${fmtDate(d.toString())} — ${dayCount(byDay[d].orEmpty())}" +
                                    byDay[d].orEmpty().joinToString(separator = "", transform = { "; ${nameOf(it.member_id)}: ${display(it).title}" }),
                                modifier = Modifier.weight(1f)
                                    .dateGridTarget(focus, d.toString(), rangeStart.toString(), rangeEnd.toString(), "month", 1) { next ->
                                        onWindowChange(); cursor = YearMonth.from(LocalDate.parse(next))
                                    }
                                    .semantics { collectionItemInfo = CollectionItemInfo(week, 1, dow, 1) }
                                    .then(if (focus.focused == d.toString()) Modifier.border(2.dp, MaterialTheme.colorScheme.onSurface) else Modifier),
                            )
                        }
                    }
                }
            }
        }
    }
    // Every date opens the same inspection agenda, including dates with no events.
    dayList?.let { date ->
        // Read from the current events: a day opened while its month loads fills in.
        val dayEvents = dayListOrder(byDay[date].orEmpty())
        AlertDialog(
            onDismissRequest = ::closeDay,
            confirmButton = { TextButton(onClick = ::closeDay) { Text("Go back") } },
            title = { Text(fmtDayHeading(date.toString(), includeYear = true)) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text(
                        dayCount(dayEvents),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    dayEvents.forEach { e ->
                        RowItem(
                            title = LocalRegimenEventDisplay.current(e).title,
                            subtitle = listOfNotNull(
                                if (LocalRegimenEventDisplay.current(e).keptPrivate) "Kept private" else null,
                                nameOf(e.member_id),
                                e.event_type.replaceFirstChar { it.uppercase() },
                                e.scheduled_time?.takeIf { it.isNotEmpty() }?.let { fmtTime(it) },
                            ).joinToString(" · "),
                            onClick = { dayList = null; onEventClick(e) },
                            leading = { Dot(memberAccentColor(nameOf(e.member_id))) },
                        )
                    }
                }
            },
        )
    }
}

/** A day's list in its cell's order: real events, then the collapsed routine nudges. */
private fun dayListOrder(events: List<EventOut>): List<EventOut> =
    events.filter { it.event_type !in REMINDER_EVENT_TYPES } + events.filter { it.event_type in REMINDER_EVENT_TYPES }

@Composable
private fun DayCell(
    date: LocalDate,
    inMonth: Boolean,
    isToday: Boolean,
    dayEvents: List<EventOut>,
    today: LocalDate,
    accentFor: (EventOut) -> Color,
    description: String,
    selectedEventId: String? = null,
    selectionEnabled: Boolean = false,
    onMore: () -> Unit,
    modifier: Modifier = Modifier,
) {
    // Real events (appointments, tests, classes, vaccinations) render individually; the day's
    // routine dose/log nudges collapse into one chip below them, which takes one of the cell's
    // lines so the cell never grows.
    val routine = dayEvents.filter { it.event_type in REMINDER_EVENT_TYPES }
    val real = dayEvents.filter { it.event_type !in REMINDER_EVENT_TYPES }
    val shown = real.take(if (routine.isNotEmpty()) CELL_ROWS - 1 else CELL_ROWS)
    val extra = real.size - shown.size
    BoxWithConstraints(
        modifier
            .heightIn(min = 84.dp)
            .border(0.5.dp, MaterialTheme.colorScheme.outlineVariant)
            .background(if (inMonth) Color.Transparent else calendarOutsideColor)
            .clickable(role = Role.Button) { onMore() }
            .semantics { contentDescription = description }
            .padding(2.dp),
    ) {
        // Summaries yield to dots before date numerals shrink. Full details stay in the day sheet.
        val compact = maxWidth < with(LocalDensity.current) { 32.sp.toDp() }
        Column {
            DateGridDayNumber(date.dayOfMonth, isToday, when {
                isToday -> MaterialTheme.colorScheme.onPrimary
                inMonth -> MaterialTheme.colorScheme.onSurface
                else -> MaterialTheme.colorScheme.onSurfaceVariant
            })
            shown.forEach { e ->
                // Overdue is per-occurrence (this cell's date), so future repeats of an
                // overdue series don't all render red.
                val over = e.status == "scheduled" && date.isBefore(today)
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(3.dp))
                        .background(
                            if (selectionEnabled && e.id == selectedEventId) {
                                MaterialTheme.colorScheme.secondaryContainer
                            } else {
                                Color.Transparent
                            },
                        )
                        .padding(horizontal = 2.dp, vertical = 1.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Dot(accentFor(e), size = 6.dp)
                    if (!compact) Text(
                        LocalRegimenEventDisplay.current(e).title,
                        style = MaterialTheme.typography.labelSmall,
                        fontSize = 10.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        color = when {
                            e.status == "completed" -> MaterialTheme.colorScheme.onSurfaceVariant
                            over -> MaterialTheme.colorScheme.error
                            else -> MaterialTheme.colorScheme.onSurface
                        },
                    )
                }
            }
            if (extra > 0) {
                BoxWithConstraints(Modifier.fillMaxWidth().padding(horizontal = 2.dp)) {
                    val label = "+$extra more"
                    val style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.sp, fontWeight = FontWeight.Medium)
                    val measurer = rememberTextMeasurer()
                    val width = measurer.measure(label, style).size.width
                    val shortWidth = measurer.measure("+$extra", style).size.width
                    if (shortWidth > constraints.maxWidth) {
                        Box(Modifier.semantics { contentDescription = label }) { Dot(MaterialTheme.colorScheme.primary, size = 6.dp) }
                    } else Text(
                        if (!compact && width <= constraints.maxWidth) label else "+$extra",
                        style = style,
                        maxLines = 1,
                        softWrap = false,
                        color = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.semantics { contentDescription = label },
                    )
                }
            }
            if (routine.isNotEmpty()) {
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(3.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant)
                        .padding(horizontal = 2.dp, vertical = 1.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Icon(
                        Icons.Outlined.Notifications,
                        contentDescription = null, // the label beside it says it
                        modifier = Modifier.size(10.dp),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (!compact) Text(
                        routineChipLabel(routine),
                        style = MaterialTheme.typography.labelSmall,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
private fun Dot(color: Color, size: androidx.compose.ui.unit.Dp = 8.dp) {
    Box(Modifier.size(size).clip(CircleShape).background(color))
}
