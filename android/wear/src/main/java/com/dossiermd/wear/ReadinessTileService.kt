package com.dossiermd.wear

import android.content.Context
import androidx.concurrent.futures.CallbackToFutureAdapter
import androidx.wear.protolayout.ColorBuilders
import androidx.wear.protolayout.DeviceParametersBuilders.DeviceParameters
import androidx.wear.protolayout.LayoutElementBuilders
import androidx.wear.protolayout.LayoutElementBuilders.LayoutElement
import androidx.wear.protolayout.ResourceBuilders
import androidx.wear.protolayout.TimelineBuilders
import androidx.wear.protolayout.material.CircularProgressIndicator
import androidx.wear.protolayout.material.Colors
import androidx.wear.protolayout.material.Text
import androidx.wear.protolayout.material.Typography
import androidx.wear.protolayout.material.layouts.EdgeContentLayout
import androidx.wear.tiles.RequestBuilders
import androidx.wear.tiles.TileBuilders
import androidx.wear.tiles.TileService
import com.google.common.util.concurrent.ListenableFuture

/**
 * One tile: today's readiness as a ring, with the dose tally and the next clock time underneath.
 *
 * This is the surface the phone widgets can't match — Glance's CircularProgressIndicator is
 * indeterminate-only, so the phone settles for a bar, while protolayout draws the real arc.
 *
 * Same privacy rules as the complications, for the same reason: a tile is one swipe from an
 * always-on watch face. Only the score, the tally and a clock time appear; the reading value is
 * deliberately NOT on the tile even when the user opted in — a tile is a bigger, more readable
 * target than a complication, and the reading has a complication of its own for people who want it.
 */
class ReadinessTileService : TileService() {

    override fun onTileRequest(
        requestParams: RequestBuilders.TileRequest,
    ): ListenableFuture<TileBuilders.Tile> = immediate(
        TileBuilders.Tile.Builder()
            .setResourcesVersion(RESOURCES_VERSION)
            // Push-driven: GlanceListenerService requests an update when the phone sends data, so
            // the tile never wakes itself up on a timer. What must change with no push — a figure
            // reaching its deadline — rides the timeline instead.
            .setFreshnessIntervalMillis(0)
            .setTileTimeline(
                tileTimeline(readWearSnapshot(this), System.currentTimeMillis()) {
                    tileLayout(this, requestParams.deviceConfiguration, it)
                },
            )
            .build(),
    )

    override fun onTileResourcesRequest(
        requestParams: RequestBuilders.ResourcesRequest,
    ): ListenableFuture<ResourceBuilders.Resources> = immediate(
        // No images — the layout is text plus a drawn arc.
        ResourceBuilders.Resources.Builder().setVersion(RESOURCES_VERSION).build(),
    )

    private companion object {
        const val RESOURCES_VERSION = "1"

        /** The tile is built synchronously off SharedPreferences; there is nothing to await.
         *
         *  Uses `CallbackToFutureAdapter` rather than `ResolvableFuture`: the latter is
         *  `@RestrictTo(LIBRARY_GROUP_PREFIX)` androidx-internal and lint rejects it from app
         *  code. Guava's `Futures.immediateFuture` isn't an option either — only the
         *  `listenablefuture` *stub* is on the tiles classpath, not real Guava. */
        fun <T : Any> immediate(value: T): ListenableFuture<T> =
            CallbackToFutureAdapter.getFuture { completer ->
                completer.set(value)
                "immediate"
            }
    }
}

/**
 * The tile's timeline: [snap] as it may be shown now, then as it may be shown from each of its
 * figures' deadlines on (the complications' `freshAt`, applied here).
 *
 * The tile is push-only, and a phone that has lost the network pushes nothing, so as a single entry
 * it kept yesterday's readiness and dose tally up as today's — while the complications on the same
 * face, which carry their deadlines, had already emptied. Each entry is valid up to the next
 * deadline; the last carries no validity, which makes it the host's default once every dated entry
 * has passed. A snapshot with nothing left to expire is that default alone, as the tile always was.
 */
private fun tileTimeline(
    snap: WearSnapshot,
    nowMs: Long,
    layout: (WearSnapshot) -> LayoutElement,
): TimelineBuilders.Timeline {
    var shown = snap.freshAt(nowMs)
    val deadlines = listOfNotNull(shown.readinessUntil, shown.dosesUntil, shown.nextUntil).distinct().sorted()
    val timeline = TimelineBuilders.Timeline.Builder()
    var from: Long? = null
    for (until in deadlines) {
        val validity = TimelineBuilders.TimeInterval.Builder().setEndMillis(until)
        from?.let { validity.setStartMillis(it) }
        timeline.addTimelineEntry(
            TimelineBuilders.TimelineEntry.Builder()
                .setLayout(LayoutElementBuilders.Layout.fromLayoutElement(layout(shown)))
                .setValidity(validity.build())
                .build(),
        )
        shown = snap.freshAt(until)
        from = until
    }
    timeline.addTimelineEntry(
        TimelineBuilders.TimelineEntry.Builder()
            .setLayout(LayoutElementBuilders.Layout.fromLayoutElement(layout(shown)))
            .build(),
    )
    return timeline.build()
}

private fun tileLayout(
    context: Context,
    device: DeviceParameters,
    snap: WearSnapshot,
): LayoutElement {
    val score = snap.readinessScore
    val band = snap.readinessBand
    val description = when {
        score == null -> "Readiness not available yet"
        band != null -> "Readiness $score out of 100, $band"
        else -> "Readiness $score out of 100"
    }

    val builder = EdgeContentLayout.Builder(device)
        .setResponsiveContentInsetEnabled(true)
        .setEdgeContent(
            CircularProgressIndicator.Builder()
                .setProgress((score ?: 0).coerceIn(0, 100) / 100f)
                // protolayout renders to a bitmap, so the arc is invisible to TalkBack without this.
                .setContentDescription(description)
                .build(),
        )
        .setPrimaryLabelTextContent(
            Text.Builder(context, "Readiness")
                .setTypography(Typography.TYPOGRAPHY_CAPTION1)
                .setColor(ON_SURFACE)
                .build(),
        )
        .setContent(
            // An em dash, not "0": no data is not a bad score.
            Text.Builder(context, score?.toString() ?: "—")
                .setTypography(Typography.TYPOGRAPHY_DISPLAY1)
                .setColor(ON_SURFACE)
                .build(),
        )

    secondaryLine(snap)?.let {
        builder.setSecondaryLabelTextContent(
            Text.Builder(context, it)
                .setTypography(Typography.TYPOGRAPHY_CAPTION2)
                .setColor(ON_SURFACE)
                .build(),
        )
    }
    return builder.build()
}

/**
 * Every text on the tile must set this explicitly.
 *
 * Tile hosts render on black, and `protolayout.material.Text` defaults to `Colors.DEFAULT.onPrimary`
 * — 0xFF303133, near-black — so an unset colour makes the score invisible on the very surface the
 * tile exists to show it on. `onSurface` (white) is the correct pairing for text over a dark
 * surface, and matches the PRIMARY-coloured progress arc beside it.
 */
private val ON_SURFACE = ColorBuilders.argb(Colors.DEFAULT.onSurface)

/** "2/5 doses · 09:00" — whichever halves exist, or null when neither does. */
private fun secondaryLine(snap: WearSnapshot): String? {
    val doses = snap.dosesTarget
        ?.takeIf { it > 0 }
        ?.let { "${snap.dosesTaken ?: 0}/$it doses" }
    return listOfNotNull(doses, snap.nextReminderTime).joinToString(" · ").ifBlank { null }
}
