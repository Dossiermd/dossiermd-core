package com.dossiermd

import com.dossiermd.widget.Span
import com.dossiermd.widget.goalRingSegments
import com.dossiermd.widget.litSegments
import com.dossiermd.widget.ringFraction
import com.dossiermd.widget.ringSweepDegrees
import com.dossiermd.widget.sparkBandRect
import com.dossiermd.widget.sparkPoints
import com.dossiermd.widget.sparkSpan
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The maths behind the widget charts.
 *
 * Glance has no Canvas, so every ring and sparkline is a bitmap the app rasterises itself — and
 * bitmap rendering is device-only and invisible to CI. Pulling the arithmetic out into
 * `widget/WidgetGeometry.kt` is what makes the charts checkable at all, so this file is the real
 * safety net for them: a band drawn off-screen or a ring that overshoots is a silent visual lie.
 */
class WidgetGeometryTest {

    // --- rings -------------------------------------------------------------------------

    @Test
    fun `ring fraction clamps and handles absent targets`() {
        assertEquals(0.5f, ringFraction(1000, 2000), 1e-4f)
        // Overshoot draws a FULL ring, never one and a bit — a 130 %-of-goal day must not wrap.
        assertEquals(1f, ringFraction(2600, 2000), 1e-4f)
        // No goal, no reading, or a nonsense zero target: an empty ring, not a crash or a NaN.
        assertEquals(0f, ringFraction(null, 2000), 1e-4f)
        assertEquals(0f, ringFraction(500, null), 1e-4f)
        assertEquals(0f, ringFraction(500, 0), 1e-4f)
        assertEquals(0f, ringFraction(-10, 2000), 1e-4f)
    }

    @Test
    fun `sweeps cover their arcs`() {
        assertEquals(0f, ringSweepDegrees(0f), 1e-4f)
        assertEquals(360f, ringSweepDegrees(1f), 1e-4f)
        assertEquals(180f, ringSweepDegrees(0.5f), 1e-4f)
    }

    @Test
    fun `goal ring segments tile a full turn from twelve o'clock`() {
        val segs = goalRingSegments(count = 4, gapDegrees = 10f)
        assertEquals(4, segs.size)
        assertEquals(-90f, segs.first().first, 1e-4f)
        // Each segment occupies its slice minus the gap.
        assertEquals(80f, segs.first().second, 1e-4f)
        // Starts advance by exactly one slice.
        assertEquals(0f, segs[1].first, 1e-4f)
        assertTrue(goalRingSegments(0).isEmpty())
    }

    @Test
    fun `lit segments round to the ends`() {
        assertEquals(0, litSegments(0f, 14))
        assertEquals(14, litSegments(1f, 14))
        assertEquals(7, litSegments(0.5f, 14))
        // Clamped, so an overshoot lights every segment rather than indexing past the end.
        assertEquals(14, litSegments(1.9f, 14))
    }


    // --- sparkline span ------------------------------------------------------------------

    @Test
    fun `span always contains the reference band`() {
        // Every reading sits well ABOVE the normal range. If the span ignored the band the chart
        // would look like an ordinary week — the whole point of drawing the band is that it shows.
        val values = listOf(160.0, 158.0, 162.0, 165.0)
        val span = sparkSpan(values, bandLow = 110.0, bandHigh = 130.0)
        assertTrue("band low must be visible", span.min <= 110.0)
        assertTrue("readings must be visible", span.max >= 165.0)
    }

    @Test
    fun `a flat series still draws`() {
        val span = sparkSpan(listOf(72.0, 72.0, 72.0))
        assertTrue("a zero-width window would divide by zero", span.range > 0.0)
    }

    @Test
    fun `an empty series yields a usable span`() {
        val span = sparkSpan(emptyList())
        assertTrue(span.range > 0.0)
    }

    // --- sparkline points ----------------------------------------------------------------

    @Test
    fun `points run left to right and invert the y axis`() {
        val span = Span(0.0, 100.0)
        val pts = sparkPoints(listOf(0.0, 50.0, 100.0), w = 100f, h = 50f, pad = 0f, span = span)
        assertEquals(3, pts.size)
        // Oldest at the left, newest at the right.
        assertEquals(0f, pts.first().x, 1e-3f)
        assertEquals(100f, pts.last().x, 1e-3f)
        // Screen y grows downward, so the LOWEST value sits at the BOTTOM.
        assertEquals(50f, pts.first().y, 1e-3f)
        assertEquals(0f, pts.last().y, 1e-3f)
        assertEquals(25f, pts[1].y, 1e-3f)
    }

    @Test
    fun `a single reading is centred rather than pinned to an edge`() {
        val pts = sparkPoints(listOf(42.0), w = 100f, h = 40f, pad = 0f, span = Span(0.0, 100.0))
        assertEquals(1, pts.size)
        assertEquals(50f, pts.first().x, 1e-3f)
    }

    @Test
    fun `no readings draws nothing`() {
        assertTrue(sparkPoints(emptyList(), 100f, 40f, 2f, Span(0.0, 1.0)).isEmpty())
    }

    // --- band rect -------------------------------------------------------------------------

    @Test
    fun `band rect is top-then-bottom in screen coordinates`() {
        val span = Span(0.0, 100.0)
        val rect = sparkBandRect(bandLow = 25.0, bandHigh = 75.0, h = 100f, pad = 0f, span = span)
        assertNotNull(rect)
        val (top, bottom) = rect!!
        // The HIGH value is nearer the top of the screen (smaller y).
        assertTrue("top ($top) must be above bottom ($bottom)", top < bottom)
        assertEquals(25f, top, 1e-3f)
        assertEquals(75f, bottom, 1e-3f)
    }

    @Test
    fun `no band means no rect`() {
        assertNull(sparkBandRect(null, null, 100f, 0f, Span(0.0, 100.0)))
        assertNull(sparkBandRect(50.0, null, 100f, 0f, Span(0.0, 100.0)))
    }
}
