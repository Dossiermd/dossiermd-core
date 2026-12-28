package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import org.junit.Assert.assertEquals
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
        assertTrue(pastGrowthCurves("1980-01-01", null, emptyList()))
        assertTrue(pastGrowthCurves("1980-01-01", null, listOf(weight("2026-05-01"))))
        // The weight curves stop at 5 and there is no height for a BMI, so no chart can plot this one.
        assertTrue(pastGrowthCurves("1980-01-01", null, listOf(weight("1998-01-01"))))
    }

    @Test
    fun childhoodReadingsAndPeopleUnderTwentyKeepTheCharts() {
        assertFalse(pastGrowthCurves("1980-01-01", null, listOf(weight("1982-01-01"))))
        assertFalse(pastGrowthCurves(java.time.LocalDate.now().minusYears(16).toString(), null, emptyList()))
        assertFalse("died as a child", pastGrowthCurves("1980-01-01", "1990-01-01", emptyList()))
    }

    @Test
    fun aChildhoodReadingWhoseUnitNeedsReviewKeepsTheChartsThatSaySo() {
        val unreadable = weight("1982-01-01").copy(unit = "stone?", canonical_value = null, canonical_unit = null, canonical_status = "review")
        assertFalse(pastGrowthCurves("1980-01-01", null, listOf(unreadable)))
    }

    @Test
    fun aBmiLoggedAsAnAdultDoesNotHideTheOnesFromChildhoodWeightsAndHeights() {
        val childhood = listOf(weight("1990-06-01"), weight("1990-06-01").copy(
            metric_type = "height", value = 138.0, unit = "cm", canonical_value = 138.0, canonical_unit = "cm"))
        val scale = weight("2026-05-01").copy(metric_type = "bmi", value = 24.0, unit = "kg/m²", canonical_value = 24.0, canonical_unit = "kg/m²")
        val readings = growthReadings("1980-01-01", childhood + scale + scale.copy(measured_at = "1981-01-01T09:00:00Z"))
        assertEquals(childhood, readings)
        assertFalse(pastGrowthCurves("1980-01-01", null, readings))
    }

    @Test
    fun anUnknownBirthDateKeepsTheCharts() {
        assertFalse(pastGrowthCurves(null, null, emptyList()))
    }
}
