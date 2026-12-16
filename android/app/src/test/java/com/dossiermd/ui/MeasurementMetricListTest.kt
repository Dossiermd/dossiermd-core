package com.dossiermd.ui
import com.dossiermd.data.MeasurementOut
import org.junit.Assert.*
import org.junit.Test
class MeasurementMetricListTest {
    @Test fun previewsKeepSeriesIdentityAndUseTimestampNotArrivalOrder() {
        val older=MeasurementOut("old","m","weight","kg","2026-09-08T08:00:00Z",70.0)
        val newer=older.copy(id="new",measured_at="2026-09-08T10:00:00+01:00",value=71.0)
        val custom=older.copy(id="custom",metric_type="other",custom_metric="Ketones",value=0.6)
        val previews=measurementListPreviews(listOf(newer,custom,older))
        assertEquals(2,previews.size);assertEquals("new",previews["weight"]?.id)
        assertEquals("custom",previews[seriesKeyOf(custom)]?.id)
        assertNull(previews["blood_pressure"])
    }
}
