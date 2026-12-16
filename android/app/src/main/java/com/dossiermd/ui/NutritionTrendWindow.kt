package com.dossiermd.ui

import java.time.LocalDate

/** Exact custom dates; preset counts remain unchanged. Twin: web pages/nutritionTrendWindow.ts. */
internal fun nutritionTrendWindow(range: TimeRangeSel, currentDay: String): Pair<String, String> {
    if (range.preset == "custom") {
        val start = runCatching { LocalDate.parse(range.start) }.getOrNull()
        val end = runCatching { LocalDate.parse(range.end) }.getOrNull()
        if (start != null && end != null) return minOf(start, end).toString() to maxOf(start, end).toString()
    }
    val end = LocalDate.parse(currentDay)
    val count = rangeDays(range) ?: 365L
    return end.minusDays(count - 1).toString() to currentDay
}
