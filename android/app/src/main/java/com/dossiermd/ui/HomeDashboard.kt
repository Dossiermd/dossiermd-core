package com.dossiermd.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.SizeTransform
import androidx.compose.animation.core.keyframes
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.*
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.*
import java.time.LocalDate
import java.util.Locale

internal data class HomeMetric(val label: String, val value: String, val unit: String, val points: List<Double>, val tone: Tone, val note: String? = null, val band: Pair<Double?, Double?>? = null, val buckets: List<MeasurementDailyOut> = emptyList(), val metricKey: String? = null)
internal data class HomeMetrics(val bloodPressure: HomeMetric, val metrics: List<HomeMetric>, val signal: HomeBloodPressureSignal? = null)
internal data class HomeTransitionIdentity(
    val repository: DossierMDRepository,
    val accountId: String,
    val familyId: String,
    val selectedMemberId: String?,
)

/** Home's loading transition is scoped to the identity whose data may be rendered. */
@Composable
internal fun <T> HomeResultTransition(
    state: Result<T>?,
    identity: HomeTransitionIdentity,
    modifier: Modifier = Modifier,
    loading: @Composable (semanticsCurrent: Boolean) -> Unit,
    content: @Composable (Result<T>) -> Unit,
) {
    androidx.compose.runtime.key(identity) {
        AnimatedContent(
            targetState = state == null,
            modifier = modifier,
            transitionSpec = {
                if (initialState && !targetState) {
                    (fadeIn(tween(Motion.SKELETON_MS)) togetherWith
                        fadeOut(tween(Motion.SKELETON_MS))).using(
                        SizeTransform(
                            clip = true,
                            sizeAnimationSpec = { initialSize, targetSize ->
                                keyframes {
                                    durationMillis = Motion.SKELETON_MS
                                    initialSize at 0
                                    initialSize at Motion.SKELETON_MS - 1
                                    targetSize at Motion.SKELETON_MS
                                }
                            },
                        ),
                    )
                } else {
                    EnterTransition.None togetherWith ExitTransition.None
                }
            },
            label = "Home skeleton to content",
        ) { loadingTarget ->
            if (loadingTarget) loading(state == null) else state?.let { content(it) }
        }
    }
}

internal data class HomeBloodPressureSignal(
    val headline: String, val evidence: String, val value: String, val points: List<Double>, val elevated: Boolean,
    /** The latest reading is at or past 180/120: the one fixed-limit urgency path, kept beside the range wording. */
    val urgent: Boolean = false,
)

/** The urgency words, byte-identical with web `signals.ts`. Not a range verdict: a prompt to get help. */
internal const val HOME_BP_URGENT_HEADLINE = "Very high reading (180/120 or above). If you feel unwell, get medical help."

/** The urgent prompt only speaks about a recent reading. */
internal const val HOME_BP_URGENT_MAX_AGE_MS = 48L * 60 * 60 * 1000

/** The range verdict is about the LATEST reading (web's is about the window mean, so its words differ). */
internal const val HOME_BP_ABOVE_HEADLINE = "Latest blood pressure reading is above your range"
internal const val HOME_BP_BELOW_HEADLINE = "Latest blood pressure reading is below your range"
internal const val HOME_BP_WITHIN_HEADLINE = "Latest blood pressure reading is within your range"

/**
 * BP detector twin: web/src/lib/signals.ts measurementSignals, using full raw readings only.
 * Ranges are the person's own choice, so the signal speaks in range terms and only when the person
 * has a COMPLETE paired personal range ([personal]: systolic and diastolic low and high, from the
 * summary's `resolved_range`, which carries personal components only): "within / above / below your
 * range" — never "normal" and never a hypertension stage. The one fixed-limit path is urgency: a
 * latest reading of 180/120 or above says to get medical help if unwell, whether or not a range is
 * set. No range and no urgent reading means no signal. This intentionally makes no claim about the
 * other domains in the web signal sweep.
 */
internal fun homeBloodPressureSignal(
    readings: List<MeasurementOut>,
    personal: DrawableBand? = null,
    nowMs: Long = System.currentTimeMillis(),
): HomeBloodPressureSignal? {
    val originals = readings.filter { it.metric_type == "blood_pressure" }
    val latest = latestMeasurementForComputation(originals) ?: return null
    val series = originals.mapNotNull { measurementForComputation(it) }
    val dia = latest.value2 ?: return null
    val sys = latest.value
    fun number(n: Double) = if (n == n.toLong().toDouble()) n.toLong().toString() else n.toString()
    val value = "${number(sys)}/${number(dia)}"
    val points = series.sortedBy { measuredMillis(it.measured_at) }.map { it.value }
    // Urgency first: one reading is enough, with or without a range. A reading older than 48 hours
    // is history, not a prompt to act on (twin: web signals.ts urgent trigger).
    val ageMs = nowMs - measuredMillis(latest.measured_at)
    if ((sys >= 180 || dia >= 120) && ageMs <= HOME_BP_URGENT_MAX_AGE_MS) {
        return HomeBloodPressureSignal(
            HOME_BP_URGENT_HEADLINE, "latest $value · ${fmtDate(latest.measured_at)}", value, points,
            elevated = true, urgent = true,
        )
    }
    if (series.size < 3) return null
    val range = personal?.takeIf { it.low != null && it.high != null && it.value2Low != null && it.value2High != null }
        ?: return null
    val above = sys > range.high!! || dia > range.value2High!!
    val below = sys < range.low!! || dia < range.value2Low!!
    val headline = when {
        above -> HOME_BP_ABOVE_HEADLINE
        below -> HOME_BP_BELOW_HEADLINE
        else -> HOME_BP_WITHIN_HEADLINE
    }
    return HomeBloodPressureSignal(
        headline,
        "${series.size} readings · latest $value" + if(originals.size > series.size) " · ${originals.size-series.size} excluded from calculations" else "", value,
        points, above || below, false,
    )
}

/**
 * The two things offline Today says on its own account: what is still waiting to send, and when the
 * copy below it was saved. Everything else on the screen is read from the vault — this used to end in a
 * "Nothing new to show" card over a 90-day snapshot.
 */
@Composable
internal fun OfflineHomeContent(
    queued: PendingFeedProjection,
    members: List<MemberDto>,
) {
    val entries = queued.entries
    if (entries.isNotEmpty() || queued.undisplayed > 0) {
        SectionCard("Waiting to send", tone = Tone.OCHRE) {
            entries.take(3).forEachIndexed { index, entry ->
                if (index > 0) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                val source = if (feedSource(entry.source) == "Spoken") "Voice" else feedSource(entry.source)
                val recordedAt = if ('T' in entry.date) {
                    runCatching { fmtTime(feedInstant(entry.date).atZone(displayZone()).toLocalTime()) }.getOrNull()
                } else null
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    StatusTag(source, if (source == "Voice") Tone.TEAL else Tone.MUTED)
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(entry.title, style = MaterialTheme.typography.titleSmall)
                        Text(
                            listOfNotNull(
                                members.find { it.id == entry.memberId }?.display_name?.substringBefore(" "),
                                source.lowercase(Locale.ENGLISH) + (recordedAt?.let { " at $it" } ?: ""),
                            ).joinToString(" · "),
                            style = MaterialTheme.typography.bodySmall,
                            // Text on a tinted fill is --foreground, never --muted-foreground:
                            // muted is calibrated against the page background and loses its
                            // contrast on the ochre.
                            color = onTintText,
                        )
                    }
                    // "Queued" waits to send; "Needs review" was refused on replay — a word, not only a tint.
                    if (entry.needsReview) StatusTag(queuedStatusLabel(entry), queuedTone(entry))
                    else Text(queuedStatusLabel(entry), style = MaterialTheme.typography.labelMedium)
                }
            }
            if (entries.size > 3) {
                Text("${entries.size - 3} more entries are waiting to send.",
                    style = MaterialTheme.typography.bodySmall, color = onTintText)
            }
            if (queued.undisplayed > 0) {
                Text("${queued.undisplayed} saved entries cannot be previewed, but remain queued for syncing.",
                    style = MaterialTheme.typography.bodySmall, color = onTintText)
            }
        }
    }
    // The date of the copy everything below this line is read from. The shell banner says the same
    // thing, but it gives the count to the queue when writes are waiting — and the reader of a
    // dashboard is owed the snapshot's age next to the numbers, not only at the top of the app.
    MutedText(
        OfflineState.snapshotAt?.let { "Showing your saved copy from ${fmtInstant(it)}." }
            ?: "Showing the copy saved on this device.",
    )
}

/** Foreground on a tinted fill (`SectionCard(tone = …)`, the offline strip). */
private val onTintText: androidx.compose.ui.graphics.Color
    @Composable get() = MaterialTheme.colorScheme.onSurface.copy(alpha = .8f)

@Composable
private fun HomeSkeletonLine(fraction: Float = 1f, height: androidx.compose.ui.unit.Dp = 10.dp) {
    Box(Modifier.fillMaxWidth(fraction).height(height).clip(RoundedCornerShape(6.dp)).background(MaterialTheme.colorScheme.surfaceVariant))
}

private const val HOME_LOADING_RAIL_ITEM_TAG = "home-loading-rail-item"
private const val HOME_LOADING_FOLDABLE_PERSON_TAG = "home-loading-foldable-person"
private const val HOME_FOLDABLE_PERSON_SLOT_TAG = "home-foldable-person-slot"

@Composable
internal fun HomePeopleSkeleton(semanticsCurrent: Boolean = true) {
    val labelWidths = listOf(.70f, .80f, .72f, .62f, .58f)
    Row(
        Modifier.fillMaxWidth().clearAndSetSemantics {
            if (semanticsCurrent) contentDescription = "Loading household profiles"
        },
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        repeat(5) { index ->
            Column(
                Modifier.weight(1f).padding(vertical = 6.dp).testTag(HOME_LOADING_RAIL_ITEM_TAG),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Box(Modifier.size(34.dp).clip(RoundedCornerShape(50)).background(MaterialTheme.colorScheme.surfaceVariant))
                HomeSkeletonLine(labelWidths[index], 9.dp)
            }
        }
    }
}

@Composable
internal fun HomeFoldablePersonSkeleton(semanticsCurrent: Boolean) {
    Box(
        Modifier.fillMaxWidth().height(48.dp).testTag(HOME_LOADING_FOLDABLE_PERSON_TAG),
    ) {
        Box(
            Modifier.width(132.dp).fillMaxHeight().clip(PillShape)
                .background(MaterialTheme.colorScheme.surfaceVariant)
                .clearAndSetSemantics {
                    if (semanticsCurrent) contentDescription = "Loading household profiles"
                },
        )
    }
}
@Composable
internal fun HomeFoldablePersonSlot(content: @Composable () -> Unit) {
    Box(
        Modifier.testTag(HOME_FOLDABLE_PERSON_SLOT_TAG).height(48.dp),
        contentAlignment = Alignment.CenterStart,
    ) {
        content()
    }
}

@Composable
internal fun HomeBloodPressureCard(
    data: HomeMetrics,
    name: String,
    onOpen: () -> Unit,
    attribution: String? = null,
) {
            Card(Modifier.fillMaxWidth().clickable(onClick = onOpen), shape = CardShape,
                border = if (LocalHighContrast.current) BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant) else null,
                colors = CardDefaults.cardColors(containerColor = toneTint(data.bloodPressure.tone))) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                    val alertLabel = if (data.signal?.elevated == true) "WORTH A LOOK" else "BLOOD PRESSURE"
                    val cardAttribution = attribution
                        ?: name + (data.signal?.let { " · ${it.points.size} readings" } ?: "")
                    if (LocalDensity.current.fontScale >= 1.6f) {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(alertLabel, style = MaterialTheme.typography.labelSmall)
                            Text(cardAttribution, style = MaterialTheme.typography.labelMedium)
                        }
                    } else {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text(alertLabel, style = MaterialTheme.typography.labelSmall)
                            Text(cardAttribution, style = MaterialTheme.typography.labelMedium)
                        }
                    }
                    Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Column { Text(data.bloodPressure.value, fontSize = 32.sp, fontWeight = FontWeight.SemiBold)
                            Text(data.bloodPressure.unit + (data.bloodPressure.band?.let { (lo, hi) ->
                                " · target ${lo?.let { Math.round(it) } ?: "—"}–${hi?.let { Math.round(it) } ?: "—"}"
                            } ?: ""), style = MaterialTheme.typography.bodySmall) }
                        HomeSparkline(data.bloodPressure.points, data.bloodPressure.tone, Modifier.weight(1f), data.bloodPressure.band)
                    }
                    Text(data.bloodPressure.note.orEmpty(), style = MaterialTheme.typography.bodySmall)

                }
            }
}

/** Decorative trend; values stay live accessible text in the card. */
@Composable
internal fun HomeSparkline(values: List<Double>, tone: Tone, modifier: Modifier = Modifier, band: Pair<Double?, Double?>? = null, buckets: List<MeasurementDailyOut> = emptyList()) {
    val color = toneColor(tone)
    Canvas(modifier.fillMaxWidth().height(32.dp)) {
        if (values.size < 2) return@Canvas
        val low = minOf(values.min(), band?.first ?: values.min(), buckets.filter { it.metric_type != "steps" }.mapNotNull { it.min }.minOrNull() ?: values.min())
        val high = maxOf(values.max(), band?.second ?: values.max(), buckets.filter { it.metric_type != "steps" }.mapNotNull { it.max }.maxOrNull() ?: values.max())
        val span = (high - low).coerceAtLeast(1.0)
        if (band != null) {
            val top = size.height * (1 - ((band.second ?: high) - low) / span).toFloat()
            val bottom = size.height * (1 - ((band.first ?: low) - low) / span).toFloat()
            drawRect(color.copy(alpha = 0.12f), Offset(0f, top), Size(size.width, (bottom - top).coerceAtLeast(0f)))
        }
        fun y(value: Double) = (size.height - 4.dp.toPx()) * (1 - (value - low) / span).toFloat() + 2.dp.toPx()
        values.zipWithNext().forEachIndexed { index, (a, b) ->
            if (buckets.isNotEmpty()) {
                val left = buckets[index]; val right = buckets[index + 1]
                if (LocalDate.parse(left.day).plusDays(1).toString() != right.day) return@forEachIndexed
                if (left.metric_type != "steps") {
                    val leftMin = left.min ?: return@forEachIndexed
                    val leftMax = left.max ?: return@forEachIndexed
                    val rightMin = right.min ?: return@forEachIndexed
                    val rightMax = right.max ?: return@forEachIndexed
                    val x1 = index.toFloat() / (values.size - 1) * size.width
                    val x2 = (index + 1f) / (values.size - 1) * size.width
                    drawPath(Path().apply {
                        moveTo(x1, y(leftMin)); lineTo(x1, y(leftMax)); lineTo(x2, y(rightMax)); lineTo(x2, y(rightMin)); close()
                    }, color.copy(alpha = 0.12f))
                }
            }
            val x1 = index.toFloat() / (values.size - 1) * size.width
            val x2 = (index + 1f) / (values.size - 1) * size.width
            drawPath(Path().apply {
                moveTo(x1, size.height); lineTo(x1, y(a)); lineTo(x2, y(b)); lineTo(x2, size.height); close()
            }, color.copy(alpha = 0.07f))
            drawLine(color, Offset(index.toFloat() / (values.size - 1) * size.width, (size.height - 4.dp.toPx()) * (1 - (a - low) / span).toFloat() + 2.dp.toPx()),
                Offset((index + 1f) / (values.size - 1) * size.width, (size.height - 4.dp.toPx()) * (1 - (b - low) / span).toFloat() + 2.dp.toPx()), strokeWidth = 2.dp.toPx())
        }
        drawCircle(color, radius = 3.dp.toPx(), center = Offset(size.width, y(values.last())), style = androidx.compose.ui.graphics.drawscope.Stroke(1.dp.toPx()))
    }
}
