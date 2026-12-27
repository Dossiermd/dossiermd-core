package com.dossiermd.wear

import androidx.wear.watchface.complications.data.ComplicationData
import androidx.wear.watchface.complications.data.ComplicationText
import androidx.wear.watchface.complications.data.ComplicationType
import androidx.wear.watchface.complications.data.GoalProgressComplicationData
import androidx.wear.watchface.complications.data.LongTextComplicationData
import androidx.wear.watchface.complications.data.NoDataComplicationData
import androidx.wear.watchface.complications.data.RangedValueComplicationData
import androidx.wear.watchface.complications.data.ShortTextComplicationData
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceService
import androidx.wear.watchface.complications.datasource.ComplicationRequest
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * What each complication actually hands the watch face, driven through the real request path.
 *
 * Two invariants matter more than the rest and are asserted exhaustively rather than by example:
 *
 *  - **A duressed or empty payload empties every slot.** `clearWidgets` pushes `{"v":2}`; if any
 *    service answered that with a stale or placeholder value, health data would survive a wipe on
 *    the one surface the user cannot see themselves turning off.
 *  - **GOAL_PROGRESS degrades on pre-Wear-4 watches.** The type is API 33 and this module is
 *    minSdk 26, so the branch is version-guarded; that guard is unreachable by compilation and is
 *    the sort of thing that only fails on the oldest hardware we ship to.
 *
 * The type list each service is swept over is READ FROM THE MANIFEST rather than duplicated here,
 * so declaring a new supported type automatically extends the sweeps to cover it.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36])
class ComplicationsTest {

    private val context = RuntimeEnvironment.getApplication()

    /** Shared with the goldens, so a screenshot can never depict different data from these tests. */
    private val fullPayload = FULL_PAYLOAD

    // --- harness ---

    private fun ask(
        service: ComplicationDataSourceService,
        type: ComplicationType,
        payload: String?,
    ): ComplicationData = requestComplication(context, service, type, payload)

    private inline fun <reified T : ComplicationDataSourceService> build(): T = buildComplicationService()

    private fun ComplicationText?.str(): String? =
        this?.getTextAt(context.resources, Instant.EPOCH)?.toString()

    private fun assertNoData(data: ComplicationData, what: String) =
        assertTrue("$what should be no-data, got $data", data is NoDataComplicationData)

    // --- readiness ---

    @Test
    fun `readiness renders as a 0-100 arc`() {
        val data = ask(build<ReadinessComplicationService>(), ComplicationType.RANGED_VALUE, fullPayload)
                as RangedValueComplicationData

        assertEquals(72f, data.value, 0f)
        assertEquals(0f, data.min, 0f)
        assertEquals(100f, data.max, 0f)
        assertEquals("72", data.text.str())
        // The visible text is two digits; a screen reader needs the band to make sense of it.
        assertEquals("Readiness 72 out of 100, good", data.contentDescription.str())
    }

    @Test
    fun `readiness renders as short text`() {
        val data = ask(build<ReadinessComplicationService>(), ComplicationType.SHORT_TEXT, fullPayload)
                as ShortTextComplicationData

        assertEquals("72", data.text.str())
        assertEquals("Readiness 72 out of 100, good", data.contentDescription.str())
    }

    @Test
    fun `readiness with no score shows nothing rather than zero`() {
        // The phone omits the whole `readiness` object when it has no score — a score of 0 and an
        // absent score are different things, and 0 would read as a catastrophic night.
        val noReadiness = dated("""{"v":2,"doses":{"taken":1,"target":2}}""")
        assertNoData(
            ask(build<ReadinessComplicationService>(), ComplicationType.RANGED_VALUE, noReadiness),
            "readiness without a score",
        )
    }

    @Test
    fun `readiness refuses a type it does not advertise`() {
        assertNoData(
            ask(build<ReadinessComplicationService>(), ComplicationType.LONG_TEXT, fullPayload),
            "readiness as LONG_TEXT",
        )
    }

    // --- doses ---

    @Test
    fun `doses render as a tally against today's target`() {
        val data = ask(build<DosesComplicationService>(), ComplicationType.RANGED_VALUE, fullPayload)
                as RangedValueComplicationData

        assertEquals(2f, data.value, 0f)
        assertEquals(5f, data.max, 0f)
        assertEquals("2/5", data.text.str())
        assertEquals("2 of 5 doses taken today", data.contentDescription.str())
    }

    @Test
    fun `an over-target dose count clamps the arc but not the tally`() {
        val over = dated("""{"v":2,"doses":{"taken":7,"target":5}}""")
        val data = ask(build<DosesComplicationService>(), ComplicationType.RANGED_VALUE, over)
                as RangedValueComplicationData

        // The arc cannot exceed its max without the renderer misbehaving, but the TEXT must still
        // tell the truth — someone who took 7 of 5 needs to see that, not a silent 5.
        assertEquals(5f, data.value, 0f)
        assertEquals("7/5", data.text.str())
    }

    @Test
    fun `doses render as short text`() {
        val data = ask(build<DosesComplicationService>(), ComplicationType.SHORT_TEXT, fullPayload)
                as ShortTextComplicationData
        assertEquals("2/5", data.text.str())
    }

    @Test
    fun `a zero or absent dose target is not a goal`() {
        listOf(
            "zero target" to dated("""{"v":2,"doses":{"taken":0,"target":0}}"""),
            "no doses at all" to dated("""{"v":2,"readiness":{"score":50,"band":"low"}}"""),
        ).forEach { (what, payload) ->
            assertNoData(
                ask(build<DosesComplicationService>(), ComplicationType.RANGED_VALUE, payload),
                what,
            )
        }
    }

    // --- next reminder ---

    @Test
    fun `the next item is labelled with what it is`() {
        val data = ask(build<NextReminderComplicationService>(), ComplicationType.SHORT_TEXT, fullPayload)
                as ShortTextComplicationData

        assertEquals("09:00", data.text.str())
        assertEquals("Cardiology review", data.title.str())
        assertEquals("Next at 09:00, Cardiology review", data.contentDescription.str())
    }

    @Test
    fun `without a title the next item is just a clock time`() {
        val noTitle = dated("""{"v":2,"nextReminderTime":"09:00"}""")
        val data = ask(build<NextReminderComplicationService>(), ComplicationType.SHORT_TEXT, noTitle)
                as ShortTextComplicationData

        assertEquals("09:00", data.text.str())
        assertNull("no title line when the phone sent none", data.title.str())
        assertEquals("Next due at 09:00", data.contentDescription.str())
    }

    @Test
    fun `long text leads with the title and puts the time in the title line`() {
        val data = ask(build<NextReminderComplicationService>(), ComplicationType.LONG_TEXT, fullPayload)
                as LongTextComplicationData

        // LONG_TEXT is the roomy slot, so the roles invert: the thing itself is the body.
        assertEquals("Cardiology review", data.text.str())
        assertEquals("09:00", data.title.str())
    }

    @Test
    fun `long text falls back to a generic body when there is no title`() {
        val noTitle = dated("""{"v":2,"nextReminderTime":"09:00"}""")
        val data = ask(build<NextReminderComplicationService>(), ComplicationType.LONG_TEXT, noTitle)
                as LongTextComplicationData

        assertEquals("Next due", data.text.str())
        assertEquals("09:00", data.title.str())
    }

    @Test
    fun `nothing left today shows an empty slot`() {
        // The phone drops the field once the day is done, and an empty slot honestly means
        // "nothing else today" — better than a stale time from this morning.
        assertNoData(
            ask(build<NextReminderComplicationService>(), ComplicationType.SHORT_TEXT, dated("""{"v":2}""")),
            "no next reminder",
        )
    }

    // --- latest reading ---

    @Test
    fun `a reading is labelled with the metric it belongs to`() {
        val data = ask(build<LatestReadingComplicationService>(), ComplicationType.SHORT_TEXT, fullPayload)
                as ShortTextComplicationData

        assertEquals("6.1 mmol/L", data.text.str())
        assertEquals("Blood glucose", data.title.str())
        assertEquals("Blood glucose 6.1 mmol/L", data.contentDescription.str())
    }

    @Test
    fun `a reading without a metric label still renders`() {
        val noLabel = dated("""{"v":2,"latestReading":"6.1 mmol/L"}""")
        val data = ask(build<LatestReadingComplicationService>(), ComplicationType.SHORT_TEXT, noLabel)
                as ShortTextComplicationData

        assertEquals("6.1 mmol/L", data.text.str())
        assertNull(data.title.str())
        assertEquals("Latest reading 6.1 mmol/L", data.contentDescription.str())
    }

    @Test
    fun `long text pairs the reading with its metric`() {
        val data = ask(build<LatestReadingComplicationService>(), ComplicationType.LONG_TEXT, fullPayload)
                as LongTextComplicationData

        assertEquals("6.1 mmol/L", data.text.str())
        assertEquals("Blood glucose", data.title.str())
    }

    @Test
    fun `no reading shows an empty slot`() {
        assertNoData(
            ask(build<LatestReadingComplicationService>(), ComplicationType.SHORT_TEXT, dated("""{"v":2}""")),
            "no latest reading",
        )
    }

    // --- water ---

    @Test
    fun `hydration overshoot is shown, not clamped away`() {
        val over = dated("""{"v":2,"water":{"loggedMl":2500,"targetMl":2000,"display":"2500 ml"}}""")
        val data = ask(build<WaterComplicationService>(), ComplicationType.GOAL_PROGRESS, over)
                as GoalProgressComplicationData

        // This is the entire reason hydration uses GOAL_PROGRESS instead of RANGED_VALUE: drinking
        // 2.5 L against a 2 L target is worth seeing, and a ranged value would render it as "done".
        assertEquals(2500f, data.value, 0f)
        assertEquals(2000f, data.targetValue, 0f)
        assertEquals("2500", data.text.str())
    }

    @Test
    fun `hydration renders against its target`() {
        val data = ask(build<WaterComplicationService>(), ComplicationType.GOAL_PROGRESS, fullPayload)
                as GoalProgressComplicationData

        assertEquals(1200f, data.value, 0f)
        assertEquals(2000f, data.targetValue, 0f)
        assertEquals("Hydration 1200 ml of 2000 ml today", data.contentDescription.str())
    }

    @Test
    fun `water the phone has not sent yet is spoken in words, not as the target`() {
        val awaited = dated("""{"v":2,"water":{"loggedMl":0,"targetMl":2000,"display":"—"}}""")
        val data = ask(build<WaterComplicationService>(), ComplicationType.GOAL_PROGRESS, awaited)
                as GoalProgressComplicationData

        assertEquals("Water not synced today", data.contentDescription.str())
    }

    @Test
    fun `hydration with no target is a gauge, not a goal`() {
        // The app's rule that the 2 L reference is a gauge and never a goal holds on the wrist:
        // with no target there is no progress to draw.
        val noTarget = dated("""{"v":2,"water":{"loggedMl":1200,"display":"1200 ml"}}""")
        assertNoData(
            ask(build<WaterComplicationService>(), ComplicationType.GOAL_PROGRESS, noTarget),
            "hydration goal without a target",
        )
        assertNoData(
            ask(build<WaterComplicationService>(), ComplicationType.RANGED_VALUE, noTarget),
            "hydration range without a target",
        )
    }

    @Test
    fun `hydration as a ranged value clamps to the target`() {
        val over = dated("""{"v":2,"water":{"loggedMl":2500,"targetMl":2000,"display":"2500 ml"}}""")
        val data = ask(build<WaterComplicationService>(), ComplicationType.RANGED_VALUE, over)
                as RangedValueComplicationData

        assertEquals(2000f, data.value, 0f)
        assertEquals(2000f, data.max, 0f)
        assertEquals("2500", data.text.str())
    }

    @Test
    fun `hydration short text is labelled and unit-free`() {
        val data = ask(build<WaterComplicationService>(), ComplicationType.SHORT_TEXT, fullPayload)
                as ShortTextComplicationData

        // The unit is dropped from the figure because a SHORT_TEXT slot is ~7 characters; the
        // title carries the meaning instead.
        assertEquals("1200", data.text.str())
        assertEquals("Water", data.title.str())
    }

    @Test
    @Config(sdk = [32])
    fun `a pre-Wear-4 watch gets no goal progress`() {
        // GOAL_PROGRESS is API 33. A Wear 2/3 system should never request it, but if one did, the
        // version guard is all that stands between it and a NoSuchMethodError on the user's wrist.
        assertNoData(
            ask(build<WaterComplicationService>(), ComplicationType.GOAL_PROGRESS, fullPayload),
            "goal progress on API 32",
        )
    }

    @Test
    @Config(sdk = [32])
    fun `a pre-Wear-4 watch still gets hydration as a ranged value`() {
        val data = ask(build<WaterComplicationService>(), ComplicationType.RANGED_VALUE, fullPayload)
                as RangedValueComplicationData

        // Degrading must not mean disappearing — this is the fallback the manifest's legacy-first
        // SUPPORTED_TYPES ordering exists to reach.
        assertEquals(1200f, data.value, 0f)
        assertEquals(2000f, data.max, 0f)
    }

    // --- the duress invariant ---

    @Test
    fun `an emptied payload empties every slot of every complication`() {
        // Exhaustive on BOTH axes, and both derived from the merged manifest: every service that
        // declares the complication-update action, crossed with every type that service
        // advertises. A sixth complication is swept the moment it is declared — a hand-written
        // list here would have quietly left the newest slot showing pre-wipe data.
        val services = manifestComplicationInstances(context)
        assertEquals(EXPECTED_COMPLICATION_COUNT, services.size)

        var slotsChecked = 0
        listOf("duress wipe" to DURESS_PAYLOAD, "cleared store" to null).forEach { (what, payload) ->
            services.forEach { service ->
                declaredTypesOf(context, service.javaClass).forEach { type ->
                    assertNoData(ask(service, type, payload), "$what: ${service.javaClass.simpleName}/$type")
                    slotsChecked++
                }
            }
        }
        // 11 declared (service, type) pairs x 2 empty payloads. Pinned so a derivation that
        // silently returned nothing cannot pass as a green sweep over zero slots.
        assertEquals("the duress sweep covered no slots", 22, slotsChecked)
    }

    // --- freshness ---

    @Test
    fun aStalePayloadYieldsNoDataRatherThanANumber() {
        // The phone stops pushing when it loses the network, so the last payload stays on the
        // wrist. A glucose from hours ago — or yesterday's dose tally, still saying "today" — is
        // the wrong number on a wrist that this module's own contract says an empty slot beats.
        // Every figure arrives with the instant it stops being true; past it, and with no deadline
        // at all (a phone built before deadlines existed), every slot empties. Same exhaustive
        // sweep as the duress test, so a sixth complication is covered the moment it is declared.
        val services = manifestComplicationInstances(context)
        assertEquals(EXPECTED_COMPLICATION_COUNT, services.size)

        var slotsChecked = 0
        listOf(
            "every deadline passed" to dated(FULL_PAYLOAD, until = 1L),
            "no deadlines at all" to undated(FULL_PAYLOAD),
        ).forEach { (what, payload) ->
            services.forEach { service ->
                declaredTypesOf(context, service.javaClass).forEach { type ->
                    assertNoData(ask(service, type, payload), "$what: ${service.javaClass.simpleName}/$type")
                    slotsChecked++
                }
            }
        }
        assertEquals("the freshness sweep covered no slots", 22, slotsChecked)
    }

    @Test
    fun aFreshFigureLeavesTheWatchFaceAtItsOwnDeadline() {
        // A complication is only re-read when the phone pushes, and a phone that is offline does
        // not push. So the check at request time is not enough on its own: each figure also carries
        // its deadline as the data's valid time range, and the watch face stops drawing it there
        // with nothing further arriving. Distinct deadlines per figure, so a complication stamped
        // with ANOTHER figure's deadline fails here.
        val deadlines = DEADLINE_KEYS.withIndex().associate { (i, key) -> key to FAR_FUTURE + 1_000L * (i + 1) }
        val payload = org.json.JSONObject(FULL_PAYLOAD)
            .put("until", org.json.JSONObject(deadlines))
            .toString()
        val slotOf: Map<Class<*>, String> = mapOf(
            ReadinessComplicationService::class.java to "readiness",
            DosesComplicationService::class.java to "doses",
            NextReminderComplicationService::class.java to "next",
            LatestReadingComplicationService::class.java to "latestReading",
            WaterComplicationService::class.java to "water",
        )

        manifestComplicationInstances(context).forEach { service ->
            val slot = slotOf.getValue(service.javaClass)
            declaredTypesOf(context, service.javaClass).forEach { type ->
                val data = ask(service, type, payload)
                assertEquals(
                    "${service.javaClass.simpleName}/$type must stop drawing at its $slot deadline",
                    // TimeRange's end is INCLUSIVE, and the deadline is the first stale instant.
                    Instant.ofEpochMilli(deadlines.getValue(slot) - 1),
                    data.validTimeRange.endDateTimeMillis,
                )
            }
        }
    }

    // --- picker previews ---

    @Test
    fun `every advertised type has a preview for the complication picker`() {
        // A type advertised in the manifest but previewing as no-data shows the user an empty box
        // in the picker, which reads as broken.
        val services = manifestComplicationInstances(context)
        assertEquals(EXPECTED_COMPLICATION_COUNT, services.size)

        services.forEach { service ->
            declaredTypesOf(context, service.javaClass).forEach { type ->
                val preview = service.getPreviewData(type)
                assertTrue(
                    "${service.javaClass.simpleName}/$type preview should not be no-data",
                    preview !is NoDataComplicationData,
                )
            }
        }
    }

    @Test
    fun `the preview is plausible sample data and nobody's real data`() {
        // Hard-coded rather than read from the service: PREVIEW is a private companion, and these
        // numbers are what a user sees before they have any data at all.
        val readiness = build<ReadinessComplicationService>()
            .getPreviewData(ComplicationType.SHORT_TEXT) as ShortTextComplicationData
        assertEquals("72", readiness.text.str())

        val doses = build<DosesComplicationService>()
            .getPreviewData(ComplicationType.SHORT_TEXT) as ShortTextComplicationData
        assertEquals("2/3", doses.text.str())

        val next = build<NextReminderComplicationService>()
            .getPreviewData(ComplicationType.SHORT_TEXT) as ShortTextComplicationData
        assertEquals("18:30", next.text.str())
        assertEquals("Cardiology review", next.title.str())

        val reading = build<LatestReadingComplicationService>()
            .getPreviewData(ComplicationType.SHORT_TEXT) as ShortTextComplicationData
        assertEquals("68 bpm", reading.text.str())
        assertEquals("Heart rate", reading.title.str())

        val water = build<WaterComplicationService>()
            .getPreviewData(ComplicationType.GOAL_PROGRESS) as GoalProgressComplicationData
        assertEquals(1200f, water.value, 0f)
        assertEquals(2000f, water.targetValue, 0f)
    }
}

// --- shared complication harness (also used by WearScreenshotTest — one definition, not two) ---

internal inline fun <reified T : ComplicationDataSourceService> buildComplicationService(): T =
    Robolectric.buildService(T::class.java).create().get()

/**
 * The real entry point a watch face calls, including the listener hand-off — so a golden and a
 * behavioural assertion are always looking at data that came out of the same production path.
 */
internal fun requestComplication(
    context: android.content.Context,
    service: ComplicationDataSourceService,
    type: ComplicationType,
    payload: String?,
): ComplicationData {
    writeWearPayload(context, payload)
    var captured: ComplicationData? = null
    // Not a fun interface (it carries a default onComplicationDataTimeline), so no SAM conversion
    // is available here.
    service.onComplicationRequest(
        ComplicationRequest(1, type, false),
        object : ComplicationDataSourceService.ComplicationRequestListener {
            override fun onComplicationData(complicationData: ComplicationData?) {
                captured = complicationData
            }
        },
    )
    return requireNotNull(captured) { "${service.javaClass.simpleName} never answered the listener" }
}
