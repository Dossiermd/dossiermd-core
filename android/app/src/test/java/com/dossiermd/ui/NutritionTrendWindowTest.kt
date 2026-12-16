package com.dossiermd.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class NutritionTrendWindowTest {
    @Test fun historicalDatesRemainHistoricalAndInclusive() {
        assertEquals("2026-08-20" to "2026-08-24",
            nutritionTrendWindow(TimeRangeSel("custom", "2026-08-20", "2026-08-24"), "2026-09-08"))
    }
    @Test fun reversedDatesAndSingleDayArePreserved() {
        assertEquals("2026-08-20" to "2026-08-24",
            nutritionTrendWindow(TimeRangeSel("custom", "2026-08-24", "2026-08-20"), "2026-09-08"))
        assertEquals("2024-02-29" to "2024-02-29",
            nutritionTrendWindow(TimeRangeSel("custom", "2024-02-29", "2024-02-29"), "2026-09-08"))
    }
    @Test fun explicitLongRangeIsNotSilentlyTruncated() {
        assertEquals("2024-01-01" to "2026-01-01",
            nutritionTrendWindow(TimeRangeSel("custom", "2024-01-01", "2026-01-01"), "2026-09-08"))
    }
    @Test fun presetCountsAndAllWindowRemainUnchanged() {
        assertEquals("2026-08-24" to "2026-08-30", nutritionTrendWindow(TimeRangeSel("7d"), "2026-08-30"))
        assertEquals("2026-08-17" to "2026-08-30", nutritionTrendWindow(TimeRangeSel("14d"), "2026-08-30"))
        assertEquals("2025-08-31" to "2026-08-30", nutritionTrendWindow(TimeRangeSel("all"), "2026-08-30"))
        assertEquals(nutritionTrendWindow(TimeRangeSel("all"), "2026-08-30"),
            nutritionTrendWindow(TimeRangeSel("custom", "invalid", null), "2026-08-30"))
    }
}
