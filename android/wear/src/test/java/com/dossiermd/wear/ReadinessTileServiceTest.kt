package com.dossiermd.wear

import android.content.Context
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import androidx.wear.protolayout.DeviceParametersBuilders
import androidx.wear.protolayout.DeviceParametersBuilders.DeviceParameters
import androidx.wear.protolayout.ResourceBuilders
import androidx.wear.protolayout.StateBuilders
import androidx.wear.tiles.RequestBuilders
import androidx.wear.tiles.TileBuilders
import androidx.wear.tiles.renderer.TileRenderer
import androidx.wear.tiles.testing.TestTileClient
import java.util.concurrent.Executor
import java.util.concurrent.TimeUnit
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/**
 * The tile, built and then actually inflated into Views.
 *
 * Asserting the returned `Tile` object alone would prove very little — a protolayout that renders
 * to nothing still builds cleanly. So this drives the service through its binder (the same route
 * the tile host uses), inflates the layout with the real renderer, and reads the text back out of
 * the resulting view tree. That is what makes "the empty state says — and not 0" a checkable
 * claim rather than a comment.
 *
 * The push-only contract is pinned here too: a freshness interval other than 0 would have the
 * watch waking to re-read SharedPreferences that only ever change when the phone pushes. What the
 * tile needs to expire on its own clock rides its timeline instead.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36])
class ReadinessTileServiceTest {

    private val context: Context get() = RuntimeEnvironment.getApplication()

    /** Every figure dated to [FAR_FUTURE]: the watch shows no figure that arrives undated. */
    private val fullPayload = dated(
        """
        {"v":3,
         "readiness":{"score":72,"band":"good"},
         "doses":{"taken":2,"target":5},
         "nextReminderTime":"09:00"}
        """.trimIndent(),
    )

    // --- the tile object ---

    @Test
    fun `the tile never asks to be refreshed on a timer`() {
        val tile = buildTile(context, fullPayload)

        assertEquals("1", tile.resourcesVersion)
        // 0 = push-only. GlanceListenerService requests an update when the phone sends data;
        // anything else here is the watch polling a store only the phone can change.
        assertEquals(0L, tile.freshnessIntervalMillis)
    }

    @Test
    fun `a dated tile leaves its figures at their deadline with no push`() {
        // Push-only means nothing re-reads the store when a day ends on a phone that has lost the
        // network, so the tile carries its own expiry: the figures until their deadline, then the
        // emptied tile. It used to be ONE entry, so yesterday's readiness and "3/3 doses" stood on
        // the tile as today's until the next push — while the doses complication on the same watch
        // face had already emptied itself at midnight.
        val entries = buildTile(context, fullPayload).tileTimeline!!.timelineEntries
        assertEquals(2, entries.size)
        assertEquals(FAR_FUTURE, entries[0].validity!!.endMillis)
        assertNull("past its last deadline the tile falls back to its default entry", entries[1].validity)

        val after = renderedTexts(context, fullPayload, entry = 1)
        assertTrue("expected an em dash after the deadline, got $after", after.contains("—"))
        assertFalse("no score may outlive its deadline, got $after", after.contains("72"))
        assertFalse("nor the dose tally, got $after", after.any { it.contains("doses") })
    }

    @Test
    fun `a figure already past its deadline never reaches the tile`() {
        // The phone pushed at 22:00 and then lost the network; the wearer swipes to the tile at 07:30.
        val stale = dated(fullPayload, until = 1_000L)
        val texts = renderedTexts(context, stale)

        assertFalse("yesterday's readiness must not read as today's, got $texts", texts.contains("72"))
        assertTrue("expected an em dash, got $texts", texts.contains("—"))
        assertFalse("nor yesterday's dose tally, got $texts", texts.any { it.contains("doses") })
        // With nothing left to expire the tile is one open-ended entry, as an empty one always was.
        assertEquals(1, buildTile(context, stale).tileTimeline!!.timelineEntries.size)
    }

    @Test
    fun `the resources version matches the tile that references it`() {
        // A mismatch makes the host discard the tile's resources and render a blank card.
        val client = tileClient()
        val tile = client.awaiting { requestTile(tileRequest()) }
        val resources = client.awaiting {
            requestTileResourcesAsync(RequestBuilders.ResourcesRequest.Builder().build())
        }

        assertEquals(tile.resourcesVersion, resources.version)
    }

    @Test
    fun `a tile is still answered when a collection runs while its request is pending`() {
        // The request hops through its executor several times. One hop runs on the main looper
        // after requestTile has returned and before the service is asked: a helper that has let go
        // of its client by then loses the service here, and the request is never answered.
        val collecting = Executor { System.gc(); it.run() }

        assertEquals("1", buildTile(context, fullPayload, collecting).resourcesVersion)
    }

    // --- what it renders ---

    @Test
    fun `a full snapshot renders the score, its label and the secondary line`() {
        val texts = renderedTexts(context, fullPayload)

        assertTrue("expected the score in $texts", texts.contains("72"))
        assertTrue("expected the label in $texts", texts.contains("Readiness"))
        assertTrue("expected the dose tally and next time in $texts", texts.contains("2/5 doses · 09:00"))
    }

    @Test
    fun `an emptied tile shows an em dash, never a zero`() {
        val texts = renderedTexts(context, """{"v":2}""")

        // No data is not a bad score. A duressed or freshly-installed watch showing "0" would read
        // as the worst possible readiness rather than as an absence.
        assertTrue("expected an em dash in $texts", texts.contains("—"))
        assertFalse("a zero score must never be rendered, got $texts", texts.contains("0"))
        assertTrue("the label should survive an empty payload, got $texts", texts.contains("Readiness"))
    }

    @Test
    fun `an emptied tile drops the secondary line entirely`() {
        val texts = renderedTexts(context, """{"v":2}""")

        // With neither a dose target nor a next time there is nothing to say, so the line is
        // omitted rather than rendered as an empty or placeholder row.
        assertFalse("no secondary line expected, got $texts", texts.any { it.contains("doses") })
    }

    @Test
    fun `a dose tally alone is enough for the secondary line`() {
        val texts = renderedTexts(context, dated("""{"v":3,"doses":{"taken":1,"target":3}}"""))
        assertTrue("expected a doses-only line in $texts", texts.contains("1/3 doses"))
    }

    @Test
    fun `a next time alone is enough for the secondary line`() {
        val texts = renderedTexts(context, dated("""{"v":3,"nextReminderTime":"18:30"}"""))
        assertTrue("expected a time-only line in $texts", texts.contains("18:30"))
    }
}

// --- shared tile harness (also used by WearScreenshotTest — one definition, not two) ---

/** A large round watch: 227dp at xhdpi, i.e. the 454px canvas the goldens are captured at. */
internal fun wearDeviceParameters(): DeviceParameters =
    DeviceParameters.Builder()
        .setScreenWidthDp(TILE_SCREEN_DP)
        .setScreenHeightDp(TILE_SCREEN_DP)
        .setScreenDensity(TILE_DENSITY)
        .setScreenShape(DeviceParametersBuilders.SCREEN_SHAPE_ROUND)
        .build()

internal const val TILE_SCREEN_DP = 227
internal const val TILE_DENSITY = 2f

/** 227dp x density 2 — the pixel size the tile is measured and captured at. */
internal const val TILE_SCREEN_PX = 454

internal fun tileRequest(): RequestBuilders.TileRequest =
    RequestBuilders.TileRequest.Builder()
        .setDeviceConfiguration(wearDeviceParameters())
        .build()

/** Runs inline: Robolectric tests are single-threaded and the tile is built off SharedPreferences. */
private val directExecutor = Executor { it.run() }

// A RAW instance, deliberately: TestTileClient runs the Robolectric ServiceController itself, and
// handing it an already-attached service fails with "Base context already set".
internal fun tileClient(executor: Executor = directExecutor): TestTileClient<ReadinessTileService> =
    TestTileClient(ReadinessTileService(), executor)

/**
 * Resolve a future that is already complete, draining the main looper first — the binder hop and
 * the renderer both post their completion there. A request made of a tile client goes through
 * [awaiting] instead, which also keeps the client alive for the wait.
 */
internal fun <T> com.google.common.util.concurrent.ListenableFuture<T>.await(): T {
    // Not one idle() then a blocking get(): when the completion is posted to the main looper from
    // another thread AFTER the idle, nothing would drain it and the get timed out on a loaded
    // runner (ReadinessTileServiceTest, hosted run 125171061595). Keep draining until it lands.
    val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30)
    while (true) {
        shadowOf(android.os.Looper.getMainLooper()).idle()
        if (isDone) return get()
        check(System.nanoTime() < deadline) { "future still pending after 30 s" }
        Thread.sleep(10)
    }
}

/**
 * Make a request of this client and wait for the answer, keeping the client reachable until it
 * lands.
 *
 * The client is the only strong holder of the service, through its ServiceController. The tiles
 * library's binder holds the service weakly, and drops a request without answering once the
 * service has been collected. A chained `tileClient().requestTile(…).await()` leaves the client
 * unreachable from the moment requestTile returns, so a collection during the wait ended in the
 * library's own 30 s timeout — seen on the first, cold test of this class.
 */
internal fun <T> TestTileClient<ReadinessTileService>.awaiting(
    request: TestTileClient<ReadinessTileService>.() -> com.google.common.util.concurrent.ListenableFuture<T>,
): T = try {
    request().await()
} finally {
    java.lang.ref.Reference.reachabilityFence(this)
}

internal fun buildTile(
    context: Context,
    payload: String?,
    executor: Executor = directExecutor,
): TileBuilders.Tile {
    writeWearPayload(context, payload)
    return tileClient(executor).awaiting { requestTile(tileRequest()) }
}

/**
 * Inflate a built tile into a parent sized like the watch. The renderer attaches the inflated view
 * to the parent itself, so the PARENT is what callers measure, lay out and capture.
 */
internal fun inflateTile(context: Context, tile: TileBuilders.Tile, entry: Int = 0): FrameLayout {
    val parent = FrameLayout(context)
    val renderer = TileRenderer(
        context,
        directExecutor,
        // Non-deprecated ctor; the state consumer is for tile interactions we do not use.
        { _: StateBuilders.State -> },
    )
    renderer.inflateAsync(
        tile.tileTimeline!!.timelineEntries[entry].layout!!,
        ResourceBuilders.Resources.Builder().setVersion(tile.resourcesVersion).build(),
        parent,
    ).await()
    return parent
}

/** Build + inflate + lay out at watch size, ready to assert on or capture. [entry] picks the
 *  timeline entry — the first is the one showing now. */
internal fun renderTile(context: Context, payload: String?, entry: Int = 0): FrameLayout {
    val parent = inflateTile(context, buildTile(context, payload), entry)
    val spec = View.MeasureSpec.makeMeasureSpec(TILE_SCREEN_PX, View.MeasureSpec.EXACTLY)
    parent.measure(spec, spec)
    parent.layout(0, 0, TILE_SCREEN_PX, TILE_SCREEN_PX)
    return parent
}

internal fun renderedTexts(context: Context, payload: String?, entry: Int = 0): List<String> =
    collectTexts(renderTile(context, payload, entry))

private fun collectTexts(view: View): List<String> = buildList {
    if (view is TextView) view.text?.toString()?.takeIf { it.isNotBlank() }?.let { add(it) }
    if (view is ViewGroup) {
        for (i in 0 until view.childCount) addAll(collectTexts(view.getChildAt(i)))
    }
}
