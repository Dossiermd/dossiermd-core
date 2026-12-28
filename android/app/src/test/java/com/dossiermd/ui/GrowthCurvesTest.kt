package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** An adult got four empty growth charts. TWIN: iOS GrowthCurvesTests.swift. */
class GrowthCurvesTest {
    private fun weight(on: String) = MeasurementOut(
        id = on, member_id = "m1", metric_type = "weight", measured_at = "${on}T09:00:00Z", value = 10.0, unit = "kg",
        canonical_value = 10.0, canonical_unit = "kg", canonical_status = "ready", canonical_version = 1,
    )

    @Test
    fun anAdultWithOnlyAdultReadingsIsPastTheCurves() {
        assertTrue(pastGrowthCurves("1980-01-01", 46, emptyList()))
        assertTrue(pastGrowthCurves("1980-01-01", 46, listOf(weight("2026-05-01"))))
    }

    @Test
    fun childhoodReadingsAndPeopleUnderTwentyKeepTheCharts() {
        assertFalse(pastGrowthCurves("1980-01-01", 46, listOf(weight("1982-01-01"))))
        assertFalse(pastGrowthCurves("2010-01-01", 16, emptyList()))
    }

    @Test
    fun aChildhoodReadingWhoseUnitNeedsReviewKeepsTheChartsThatSaySo() {
        val unreadable = weight("1982-01-01").copy(unit = "stone?", canonical_value = null, canonical_unit = null, canonical_status = "review")
        assertFalse(pastGrowthCurves("1980-01-01", 46, listOf(unreadable)))
    }

    @Test
    fun anUnknownAgeKeepsTheCharts() {
        assertFalse(pastGrowthCurves("1980-01-01", null, emptyList()))
        assertFalse(pastGrowthCurves(null, 46, emptyList()))
    }
}
