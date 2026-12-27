package com.dossiermd.wear

import android.content.ComponentName
import android.content.Context
import android.os.Build
import androidx.annotation.RequiresApi
import androidx.wear.tiles.TileService
import androidx.wear.watchface.complications.data.ComplicationData
import androidx.wear.watchface.complications.data.ComplicationText
import androidx.wear.watchface.complications.data.ComplicationType
import androidx.wear.watchface.complications.data.GoalProgressComplicationData
import androidx.wear.watchface.complications.data.LongTextComplicationData
import androidx.wear.watchface.complications.data.NoDataComplicationData
import androidx.wear.watchface.complications.data.PlainComplicationText
import androidx.wear.watchface.complications.data.RangedValueComplicationData
import androidx.wear.watchface.complications.data.ShortTextComplicationData
import androidx.wear.watchface.complications.data.TimeRange
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceService
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceUpdateRequester
import androidx.wear.watchface.complications.datasource.ComplicationRequest
import java.time.Instant

/**
 * The watch-face complications, over ONE base class — they differ only in which field of the
 * pushed snapshot they render, so the request plumbing exists once.
 *
 * None of them fetches anything: each reads the locally-stored payload the phone last pushed. A
 * complication with no data returns [NoDataComplicationData] rather than a stale value or a
 * placeholder dash, because a wrong number on a wrist is worse than an empty slot.
 *
 * **Stale counts as no data.** The phone dates every figure (`until` in the payload), and a figure
 * past its deadline — or undated — is dropped before rendering ([freshAt]). Because complications
 * are only re-read when the phone pushes, and a phone that has lost the network does not push, each
 * figure also carries its deadline as the data's valid time range ([validUntil]): the watch face
 * stops drawing it there with nothing further arriving.
 *
 * Every complication carries a spoken `contentDescription` — the visible text is 5-7 characters
 * of shorthand ("2/5"), which is meaningless to a screen reader on its own.
 *
 * Slots map to the design's catalogue: SHORT_TEXT (a labelled figure), LONG_TEXT (the next item
 * with its title), RANGED_VALUE (readiness, doses), GOAL_PROGRESS (hydration against target).
 * Two of the design's seven are deliberately absent — SMALL_IMAGE needs the caregiver "tracked
 * person" model the widget snapshot doesn't carry, and SPARKLINE is not a Wear complication type
 * at all (a series would have to be rasterised into PHOTO_IMAGE). Both are tracked as
 * an issue rather than faked.
 */
abstract class SnapshotComplicationService : ComplicationDataSourceService() {

    final override fun onComplicationRequest(
        request: ComplicationRequest,
        listener: ComplicationRequestListener,
    ) {
        val data = runCatching {
            complication(readWearSnapshot(this).freshAt(System.currentTimeMillis()), request.complicationType)
        }.getOrDefault(NoDataComplicationData())
        listener.onComplicationData(data)
    }

    final override fun getPreviewData(type: ComplicationType): ComplicationData =
        complication(PREVIEW, type)

    /** Render [snap] as [type], or [NoDataComplicationData] when there is nothing to say. */
    protected abstract fun complication(snap: WearSnapshot, type: ComplicationType): ComplicationData

    protected fun text(value: String): ComplicationText =
        PlainComplicationText.Builder(value).build()

    /**
     * A figure's deadline as its valid time range, so the watch face stops drawing it at [until]
     * even if nothing is ever pushed again. TimeRange's end is INCLUSIVE and [until] is the first
     * stale instant, hence the millisecond. Null — the picker preview — never expires.
     */
    protected fun validUntil(until: Long?): TimeRange =
        until?.let { TimeRange.before(Instant.ofEpochMilli(it - 1)) } ?: TimeRange.ALWAYS

    protected fun shortText(value: String, description: String, until: Long?): ComplicationData =
        ShortTextComplicationData.Builder(text(value), text(description))
            .setValidTimeRange(validUntil(until))
            .build()

    /** SHORT_TEXT with a title line — "GLUCOSE" over "6.1", the design's labelled-figure slot. */
    protected fun labelled(
        value: String,
        label: String,
        description: String,
        until: Long?,
    ): ComplicationData =
        ShortTextComplicationData.Builder(text(value), text(description))
            .setTitle(text(label))
            .setValidTimeRange(validUntil(until))
            .build()

    private companion object {
        /** Shown in the complication picker, so it must look plausible without being anyone's data. */
        val PREVIEW = WearSnapshot(
            readinessScore = 72,
            readinessBand = "good",
            dosesTaken = 2,
            dosesTarget = 3,
            nextReminderTime = "18:30",
            nextTitle = "Cardiology review",
            latestReading = "68 bpm",
            metricLabel = "Heart rate",
            waterLoggedMl = 1200,
            waterTargetMl = 2000,
            waterDisplay = "1200 ml",
        )
    }
}

/** Today's readiness score as a 0-100 arc. A wellness score names no condition. */
class ReadinessComplicationService : SnapshotComplicationService() {
    override fun complication(snap: WearSnapshot, type: ComplicationType): ComplicationData {
        val score = snap.readinessScore ?: return NoDataComplicationData()
        val band = snap.readinessBand?.let { ", $it" } ?: ""
        val description = "Readiness $score out of 100$band"
        return when (type) {
            ComplicationType.RANGED_VALUE -> RangedValueComplicationData.Builder(
                score.coerceIn(0, 100).toFloat(),
                0f,
                100f,
                text(description),
            ).setText(text(score.toString())).setValidTimeRange(validUntil(snap.readinessUntil)).build()
            ComplicationType.SHORT_TEXT -> shortText(score.toString(), description, snap.readinessUntil)
            else -> NoDataComplicationData()
        }
    }
}

/** Doses taken vs targeted today. A tally, never what the doses are. */
class DosesComplicationService : SnapshotComplicationService() {
    override fun complication(snap: WearSnapshot, type: ComplicationType): ComplicationData {
        val taken = snap.dosesTaken ?: return NoDataComplicationData()
        // A ranged value needs min < max, and "0 of 0" is not a goal anyone has.
        val target = snap.dosesTarget?.takeIf { it > 0 } ?: return NoDataComplicationData()
        val description = "$taken of $target doses taken today"
        return when (type) {
            ComplicationType.RANGED_VALUE -> RangedValueComplicationData.Builder(
                taken.coerceIn(0, target).toFloat(),
                0f,
                target.toFloat(),
                text(description),
            ).setText(text("$taken/$target")).setValidTimeRange(validUntil(snap.dosesUntil)).build()
            ComplicationType.SHORT_TEXT -> shortText("$taken/$target", description, snap.dosesUntil)
            else -> NoDataComplicationData()
        }
    }
}

/**
 * The next thing due today. SHORT_TEXT gives the clock time; LONG_TEXT gives the time AND what it
 * is for, per the design's LONG_TEXT slot. The phone omits the field once nothing is left today,
 * so an empty slot honestly means "nothing else today".
 */
class NextReminderComplicationService : SnapshotComplicationService() {
    override fun complication(snap: WearSnapshot, type: ComplicationType): ComplicationData {
        val at = snap.nextReminderTime ?: return NoDataComplicationData()
        val title = snap.nextTitle
        val description = if (title != null) "Next at $at, $title" else "Next due at $at"
        return when (type) {
            ComplicationType.SHORT_TEXT ->
                if (title != null) {
                    labelled(at, title, description, snap.nextUntil)
                } else {
                    shortText(at, description, snap.nextUntil)
                }
            ComplicationType.LONG_TEXT -> LongTextComplicationData.Builder(
                text(title ?: "Next due"),
                text(description),
            ).setTitle(text(at)).setValidTimeRange(validUntil(snap.nextUntil)).build()
            else -> NoDataComplicationData()
        }
    }
}

/**
 * The most recent reading, with the metric it belongs to.
 *
 * This is labelled health data on an always-on display, and — since the 2026-07-30 decision — it
 * is sent unconditionally rather than behind a switch. See `app/…/widget/WearSync.kt` for the
 * reasoning; there is no gate to check here, because the phone no longer applies one.
 */
class LatestReadingComplicationService : SnapshotComplicationService() {
    override fun complication(snap: WearSnapshot, type: ComplicationType): ComplicationData {
        val reading = snap.latestReading ?: return NoDataComplicationData()
        val label = snap.metricLabel
        val description = if (label != null) "$label $reading" else "Latest reading $reading"
        return when (type) {
            ComplicationType.SHORT_TEXT ->
                if (label != null) {
                    labelled(reading, label, description, snap.latestReadingUntil)
                } else {
                    shortText(reading, description, snap.latestReadingUntil)
                }
            ComplicationType.LONG_TEXT -> LongTextComplicationData.Builder(
                text(reading),
                text(description),
            ).setTitle(text(label ?: "Latest")).setValidTimeRange(validUntil(snap.latestReadingUntil)).build()
            else -> NoDataComplicationData()
        }
    }
}

/**
 * Hydration against today's target — the design's GOAL_PROGRESS slot.
 *
 * GOAL_PROGRESS exists precisely for "counted progress that may overshoot", which is what a
 * hydration target is; a RANGED_VALUE would clamp at 100 % and hide that someone drank 2.5 L. With
 * no target set the phone still sends the logged volume, and we fall back to SHORT_TEXT — the
 * app's rule that the 2 L reference is a gauge, never a goal, holds on the wrist too.
 *
 * **GOAL_PROGRESS is a Wear OS 4 (API 33) type and this module is minSdk 26**, so the branch is
 * version-guarded. A Wear 2/3 watch never requests it — its system has never heard of the type —
 * but the guard is what keeps `lintDebug` green and the Wear 2 fleet safe if one ever did.
 */
class WaterComplicationService : SnapshotComplicationService() {
    override fun complication(snap: WearSnapshot, type: ComplicationType): ComplicationData {
        val logged = snap.waterLoggedMl ?: return NoDataComplicationData()
        val display = snap.waterDisplay ?: "$logged ml"
        val target = snap.waterTargetMl?.takeIf { it > 0 }
        val description = if (display == "—") "Water not synced today" else if (target != null) "Hydration $display of $target ml today" else "Hydration $display today"
        // The GOAL_PROGRESS *constant itself* is API 33, so even naming it in a `when` branch
        // trips lint on this minSdk-26 module — the check has to live behind the version gate.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU && isGoalProgress(type)) {
            return target?.let { goalProgress(logged, it, display, description, snap.waterUntil) }
                ?: NoDataComplicationData()
        }
        return when (type) {
            ComplicationType.RANGED_VALUE -> {
                if (target == null) return NoDataComplicationData()
                RangedValueComplicationData.Builder(
                    logged.coerceIn(0, target).toFloat(),
                    0f,
                    target.toFloat(),
                    text(description),
                ).setText(text(display.substringBefore(" ")))
                    .setValidTimeRange(validUntil(snap.waterUntil))
                    .build()
            }
            ComplicationType.SHORT_TEXT ->
                labelled(display.substringBefore(" "), "Water", description, snap.waterUntil)
            else -> NoDataComplicationData()
        }
    }

    @RequiresApi(Build.VERSION_CODES.TIRAMISU)
    private fun isGoalProgress(type: ComplicationType): Boolean =
        type == ComplicationType.GOAL_PROGRESS

    /** Isolated so the API-33 annotation covers exactly the Wear-4-only call and nothing else. */
    @RequiresApi(Build.VERSION_CODES.TIRAMISU)
    private fun goalProgress(
        logged: Int,
        target: Int,
        display: String,
        description: String,
        until: Long?,
    ): ComplicationData =
        GoalProgressComplicationData.Builder(
            logged.coerceAtLeast(0).toFloat(),
            target.toFloat(),
            text(description),
        ).setText(text(display.substringBefore(" "))).setValidTimeRange(validUntil(until)).build()
}

/**
 * Every complication the duress wipe has to reach.
 *
 * `internal` rather than private so a test can assert it matches the set declared in the manifest:
 * a complication missing from here still renders, but never gets told to re-read, so it would keep
 * showing pre-wipe data after the phone emptied the payload.
 */
internal val COMPLICATION_SERVICES = listOf(
    ReadinessComplicationService::class.java,
    DosesComplicationService::class.java,
    NextReminderComplicationService::class.java,
    LatestReadingComplicationService::class.java,
    WaterComplicationService::class.java,
)

/**
 * Ask every surface to re-read the stored payload. Called after a push lands (and after a wipe),
 * which is the only reason any of them ever updates — they declare no update period, so the watch
 * never polls us.
 */
fun refreshWearSurfaces(context: Context) {
    COMPLICATION_SERVICES.forEach { service ->
        runCatching {
            ComplicationDataSourceUpdateRequester
                .create(context, ComponentName(context, service))
                .requestUpdateAll()
        }
    }
    runCatching { TileService.getUpdater(context).requestUpdate(ReadinessTileService::class.java) }
}
