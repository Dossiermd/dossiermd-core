package com.dossiermd.ui

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/**
 * A raw window the server refuses (422 `raw_window_too_large`, more than 100,000
 * candidate readings) is charted from buckets instead. TWIN vectors: web `rollup.test.ts`
 * "raw-window refusal" ↔ iOS `TwinLogicTests.swift` ↔ `tests/test_hub_grain.py`.
 */
class RawRefusalTwinTest {
    private fun answer(code: Int, body: String) = HttpException(
        Response.error<Any>(code, body.toResponseBody("application/json".toMediaType())),
    )

    @Test fun recognisesOnlyTheExact422RawWindowRefusal() {
        assertTrue(isRawWindowRefusal(answer(422, """{"detail":{"code":"raw_window_too_large","message":"Choose a shorter date range or use hourly or daily views to show this data.","max_readings":100000}}""")))
        assertFalse(isRawWindowRefusal(answer(422, """{"detail":{"code":"measurement_summary_too_large"}}""")))
        assertFalse(isRawWindowRefusal(answer(503, """{"detail":{"code":"raw_window_too_large"}}""")))
        assertFalse(isRawWindowRefusal(answer(422, """{"detail":[{"type":"missing"}]}""")))
        assertFalse(isRawWindowRefusal(java.io.IOException("offline")))
        assertFalse(isRawWindowRefusal(null))
    }

    @Test fun fallsBackToHourBucketsWithinHourMaxDaysElseDay() {
        assertEquals(Grain.HOUR, grainAfterRawRefusal(1))
        assertEquals(Grain.HOUR, grainAfterRawRefusal(RAW_MAX_DAYS))
        assertEquals(Grain.HOUR, grainAfterRawRefusal(HOUR_MAX_DAYS))
        assertEquals(Grain.DAY, grainAfterRawRefusal(HOUR_MAX_DAYS + 1))
    }

    // Only the ACTIVE series' own raw read decides a refusal; the all-metric index's refusal only
    // means that series must be read on its own when a raw chart needs it.
    @Test fun aRefusedIndexNeedsTheSeriesOwnRawReadOnlyWhereRawIsCharted() {
        assertTrue(needsSeriesRawRead(indexRefused = true, grain = Grain.RAW, bucketsUsable = false))
        assertTrue(needsSeriesRawRead(indexRefused = true, grain = Grain.HOUR, bucketsUsable = false))
        assertFalse(needsSeriesRawRead(indexRefused = true, grain = Grain.HOUR, bucketsUsable = true))
        assertFalse(needsSeriesRawRead(indexRefused = false, grain = Grain.RAW, bucketsUsable = false))
    }

    @Test fun theNoteIsByteIdentical() {
        assertEquals("raw-too-large", RAW_REFUSED_REASON)
        assertEquals("Too many readings to chart individually — showing hourly summaries.", rawRefusedNote(Grain.HOUR))
        assertEquals("Too many readings to chart individually — showing daily summaries.", rawRefusedNote(Grain.DAY))
    }
}
