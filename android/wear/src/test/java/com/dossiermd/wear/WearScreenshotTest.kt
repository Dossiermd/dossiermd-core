package com.dossiermd.wear

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import androidx.wear.watchface.complications.data.ComplicationData
import androidx.wear.watchface.complications.data.ComplicationType
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceService
import androidx.wear.watchface.complications.rendering.ComplicationDrawable
import com.github.takahirom.roborazzi.RoborazziOptions
import com.github.takahirom.roborazzi.RobolectricDeviceQualifiers
import com.github.takahirom.roborazzi.captureRoboImage
import java.time.Instant
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * What the wrist actually looks like.
 *
 * Everything else in this module asserts the DATA — that the score is 72, that an empty payload
 * yields no-data. None of it would catch a tile whose ring draws at zero radius, a score clipped
 * off the edge of a round screen, or a complication whose title overlaps its value. Those are the
 * failures a glanceable surface actually suffers, and they are invisible to any assertion that
 * isn't an image.
 *
 * Goldens are checked in under `src/test/snapshots` and re-recorded with
 * `./gradlew :wear:recordRoborazziDebug`; CI runs `:wear:verifyRoborazziDebug`. A plain
 * `testDebugUnitTest` makes every capture below a no-op by design, so these still have to pass
 * as ordinary tests — which is why each one also asserts the render is not a uniform block of
 * colour. A blank golden that merely matches a previously-blank golden proves nothing.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], qualifiers = RobolectricDeviceQualifiers.WearOSLargeRound)
class WearScreenshotTest {

    private val context = RuntimeEnvironment.getApplication()

    /** The same payload the behavioural tests assert on, so the goldens can't depict other data. */
    private val fullPayload = FULL_PAYLOAD

    private companion object {
        /** Anti-aliasing and font hinting differ enough between machines to need a tolerance. */
        val OPTIONS = RoborazziOptions(
            compareOptions = RoborazziOptions.CompareOptions(changeThreshold = 0.01f),
        )

        /** A watch face is dark; a complication drawn on transparency is unreadable in a diff. */
        const val BACKDROP = Color.BLACK
    }

    // --- harness ---

    private fun bitmapOf(width: Int, height: Int, draw: (Canvas) -> Unit): Bitmap {
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        canvas.drawColor(BACKDROP)
        draw(canvas)
        return bitmap
    }

    /**
     * Fails a golden that is a single flat colour. Without this, a renderer that silently drew
     * nothing would record an empty golden and then match it forever.
     */
    private fun assertDrewSomething(bitmap: Bitmap, what: String) {
        val pixels = IntArray(bitmap.width * bitmap.height)
        bitmap.getPixels(pixels, 0, bitmap.width, 0, 0, bitmap.width, bitmap.height)
        assertTrue(
            "$what drew nothing — the image is one uniform colour",
            pixels.any { it != pixels[0] },
        )
    }

    /** Renders a complication the way a watch face does, at the size that slot gets. */
    private fun drawComplication(data: ComplicationData, width: Int, height: Int): Bitmap {
        val drawable = ComplicationDrawable(context)
        drawable.setComplicationData(data, /* loadDrawablesAsync = */ false)
        // Fixed instant: a complication may render relative times, and "2 minutes ago" would make
        // the golden depend on when it was recorded.
        drawable.currentTime = Instant.parse("2026-07-30T12:00:00Z")
        drawable.setBounds(0, 0, width, height)
        return bitmapOf(width, height) { drawable.draw(it) }
    }

    private inline fun <reified T : ComplicationDataSourceService> complication(
        type: ComplicationType,
        width: Int = 128,
        height: Int = 128,
    ): Bitmap {
        val service: T = buildComplicationService()
        val data = requestComplication(context, service, type, fullPayload)
        return drawComplication(data, width, height)
    }

    private fun captureTile(payload: String?): Bitmap {
        val view = renderTile(context, payload)
        return bitmapOf(TILE_SCREEN_PX, TILE_SCREEN_PX) { view.draw(it) }
    }

    // --- the tile ---

    @Test
    fun `tile with a full snapshot`() {
        val bitmap = captureTile(fullPayload)
        assertDrewSomething(bitmap, "the tile")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }

    @Test
    fun `tile after a duress wipe`() {
        // The empty state is a rendering case in its own right: the ring has to collapse to zero
        // without leaving an artefact, and the em dash has to sit where the score did.
        val bitmap = captureTile("""{"v":2}""")
        assertDrewSomething(bitmap, "the emptied tile")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }

    // --- complications ---

    @Test
    fun `readiness as a ranged value`() {
        val bitmap = complication<ReadinessComplicationService>(ComplicationType.RANGED_VALUE)
        assertDrewSomething(bitmap, "readiness")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }

    @Test
    fun `doses as a ranged value`() {
        val bitmap = complication<DosesComplicationService>(ComplicationType.RANGED_VALUE)
        assertDrewSomething(bitmap, "doses")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }

    @Test
    fun `next reminder as short text`() {
        val bitmap = complication<NextReminderComplicationService>(ComplicationType.SHORT_TEXT)
        assertDrewSomething(bitmap, "next reminder")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }

    @Test
    fun `next reminder as long text`() {
        // Wider and shorter: LONG_TEXT is the slot that carries the appointment title, and it is
        // the one most likely to clip or ellipsize badly.
        val bitmap = complication<NextReminderComplicationService>(
            ComplicationType.LONG_TEXT,
            width = 256,
            height = 64,
        )
        assertDrewSomething(bitmap, "next reminder long text")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }

    @Test
    fun `latest reading as short text`() {
        val bitmap = complication<LatestReadingComplicationService>(ComplicationType.SHORT_TEXT)
        assertDrewSomething(bitmap, "latest reading")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }

    @Test
    fun `hydration as goal progress`() {
        val bitmap = complication<WaterComplicationService>(ComplicationType.GOAL_PROGRESS)
        assertDrewSomething(bitmap, "hydration")
        bitmap.captureRoboImage(roborazziOptions = OPTIONS)
    }
}
