package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.background
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.input.key.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.time.LocalDate

/** TWIN: iOS UI/CalendarMonth.swift DateGridDayNumber. Fit the numeral to the cell,
 *  shrinking only as far as needed, with an unscaled 11 dp floor. */
@Composable
internal fun DateGridDayNumber(dayOfMonth: Int, isToday: Boolean, color: Color) {
    BoxWithConstraints(Modifier.fillMaxWidth()) {
        val measurer = rememberTextMeasurer()
        val density = LocalDensity.current
        val weight = if (isToday) FontWeight.SemiBold else FontWeight.Normal
        val preferred = MaterialTheme.typography.labelSmall.copy(fontWeight = weight)
        // Reserve enough width for ANY day, so 1 and 31 use the same size in a narrow cell.
        val (style, badgeWidth) = remember(measurer, preferred, density, constraints.maxWidth) {
            val available = Constraints(maxWidth = constraints.maxWidth)
            fun measureNumbers(style: TextStyle) = (1..31).map {
                measurer.measure(it.toString(), style.copy(fontWeight = FontWeight.SemiBold),
                    softWrap = false, maxLines = 1, constraints = available)
            }
            val floor = with(density) { 11.dp.toSp().value }.coerceAtMost(preferred.fontSize.value)
            var fitted = preferred
            var layouts = measureNumbers(fitted)
            while (layouts.any { it.hasVisualOverflow } && fitted.fontSize.value > floor) {
                val size = (fitted.fontSize.value - 0.5f).coerceAtLeast(floor)
                val scale = size / preferred.fontSize.value
                fitted = preferred.copy(fontSize = size.sp,
                    lineHeight = preferred.lineHeight * scale, letterSpacing = preferred.letterSpacing * scale)
                layouts = measureNumbers(fitted)
            }
            val width = layouts.maxOf { it.size.width }
                .coerceAtLeast(with(density) { 20.dp.roundToPx() }).coerceAtMost(available.maxWidth)
            fitted to with(density) { width.toDp() }
        }
        Box(
            Modifier.width(badgeWidth).defaultMinSize(minHeight = 20.dp)
                .background(if (isToday) MaterialTheme.colorScheme.primary else Color.Transparent, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            // Use the same width for layout and semantics; the String Text path otherwise
            // reconstructs a wider paragraph for GetTextLayoutResult than the drawn numeral.
            Text(dayOfMonth.toString(), modifier = Modifier.fillMaxWidth(), textAlign = TextAlign.Center,
                style = style, color = color, maxLines = 1, softWrap = false)
        }
    }
}

/** Overlay an existing heading/legend: nonzero bounds keep TalkBack access, no text is drawn.
 *  TWIN: web MonthGrid's sr-only status ↔ iOS CalendarMonth/Cycle/IntakeHeatmap announcement posts. */
@Composable
internal fun DateGridAnnouncement(announcement: String) {
    Box(Modifier.size(1.dp).semantics {
        liveRegion = LiveRegionMode.Polite
        contentDescription = announcement
    })
}

// Civil-date keyboard twin: web/src/lib/dateGrid.ts ↔ iOS UI/DateGrid.swift.
internal fun dateGridFallback(date: String, start: String, end: String): String = date.coerceIn(start, end)
internal fun dateGridMove(date: String, key: String, layout: String, visibleStart: String, visibleEnd: String, weekStartsOn: Int): String {
    val day = LocalDate.parse(date)
    if (key == "PageUp" || key == "PageDown") {
        val next = day.plusMonths(if (key == "PageUp") -1 else 1).toString()
        return if (layout == "month") next else dateGridFallback(next, visibleStart, visibleEnd)
    }
    val weekday = (day.dayOfWeek.value % 7 - weekStartsOn + 7) % 7
    val delta = when (key) {
        "ArrowLeft" -> if (layout == "month") -1 else -7
        "ArrowRight" -> if (layout == "month") 1 else 7
        "ArrowUp" -> if (layout == "month") -7 else -1
        "ArrowDown" -> if (layout == "month") 7 else 1
        "Home" -> -weekday
        "End" -> 6 - weekday
        else -> 0
    }
    return dateGridFallback(day.plusDays(delta.toLong()).toString(), visibleStart, visibleEnd)
}

/** Keyboard focus is roving; every clickable date retains its TalkBack semantics. */
internal class DateGridFocus(initial: String) {
    var active by mutableStateOf(initial)
    var focused by mutableStateOf<String?>(null)
    var returnPending by mutableStateOf(false)
    var announcement by mutableStateOf("")
    val requesters = mutableMapOf<String, FocusRequester>()
    fun restore() { returnPending = true }
}

@Composable
internal fun rememberDateGridFocus(start: String, end: String, today: String): DateGridFocus {
    val state = remember { DateGridFocus(dateGridFallback(today, start, end)) }
    var previousRange by remember { mutableStateOf(start to end) }
    val active = dateGridFallback(state.active, start, end)
    LaunchedEffect(start, end, active, state.returnPending) {
        if (previousRange != (start to end)) {
            if (state.focused != null && active != state.active) state.returnPending = true
            previousRange = start to end
            state.announcement = "Visible dates: ${fmtDate(start)} to ${fmtDate(end)}. Active date: ${fmtDate(active)}."
        }
        state.active = active
        if (state.returnPending) {
            // Let canFocus and a newly paged month reach the focus tree first.
            withFrameNanos { }
            state.requesters[active]?.requestFocus()
            state.returnPending = false
        }
    }
    return state
}

@Composable
internal fun Modifier.dateGridTarget(state: DateGridFocus, date: String, start: String, end: String, layout: String,
    weekStartsOn: Int, onPage: (String) -> Unit = {}): Modifier {
    val requester = remember(date) { FocusRequester() }
    DisposableEffect(state, date) {
        state.requesters[date] = requester
        onDispose {
            // A paged grid can mount the same date at another position before this one leaves.
            if (state.requesters[date] === requester) state.requesters.remove(date)
        }
    }
    return this.testTag("date-$date").focusRequester(requester)
        .focusProperties { canFocus = date == dateGridFallback(state.active, start, end) }
        .onFocusChanged {
            if (it.isFocused) {
                // A retiring cell must not replace the requested destination during paging.
                if (!state.returnPending) state.active = date
                state.focused = date
            } else if (state.focused == date) state.focused = null
        }
        .onPreviewKeyEvent { event ->
            val key = when (event.key) {
                Key.DirectionLeft -> "ArrowLeft"; Key.DirectionRight -> "ArrowRight"
                Key.DirectionUp -> "ArrowUp"; Key.DirectionDown -> "ArrowDown"
                Key.MoveHome -> "Home"; Key.MoveEnd -> "End"
                Key.PageUp -> "PageUp"; Key.PageDown -> "PageDown"
                else -> null
            }
            if (event.type != KeyEventType.KeyDown || key == null) false else {
                val next = dateGridMove(date, key, layout, start, end, weekStartsOn)
                state.active = next
                if (layout == "month" && key.startsWith("Page")) onPage(next)
                state.restore()
                true
            }
        }
}
