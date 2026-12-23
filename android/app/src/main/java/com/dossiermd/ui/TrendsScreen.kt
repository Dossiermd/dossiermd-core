package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import java.time.LocalDate
import kotlinx.coroutines.sync.withPermit

/** One library row, for a metric and for a tracker alike. The sparkline is decorative:
 *  the row's text already carries the figure, so TalkBack skips it. */
@Composable
internal fun TrendRow(
    label: String,
    icon: ImageVector,
    iconTone: Tone,
    statusText: String?,
    tag: Pair<String, Tone>?,
    value: String?,
    unit: String?,
    points: List<Double>,
    sparkTone: Tone,
    band: Pair<Double?, Double?>?,
    onClick: () -> Unit,
) {
    val largeText = LocalDensity.current.fontScale > 1.3f
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 56.dp)
            .clickable(onClickLabel = "Open $label", onClick = onClick)
            .padding(horizontal = 14.dp, vertical = Space.cardPaddingV),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(
            Modifier.size(34.dp).clip(ControlShape).background(toneTint(iconTone)),
            contentAlignment = Alignment.Center,
        ) { Icon(icon, contentDescription = null, modifier = Modifier.size(18.dp)) }
        Column(Modifier.weight(1f)) {
            Text(label, style = MaterialTheme.typography.titleSmall, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (tag != null || statusText != null) {
                Column(
                    Modifier.padding(top = Space.titleToSubtitle),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    tag?.let { StatusTag(it.first, it.second) }
                    statusText?.let {
                        Text(
                            it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
        if (!largeText && points.size >= 2) {
            Box(Modifier.width(58.dp).clearAndSetSemantics {}) { HomeSparkline(points, sparkTone, band = band) }
        }
        if (value != null) {
            Column(horizontalAlignment = Alignment.End) {
                Text(value, style = MaterialTheme.typography.titleSmall, maxLines = 1)
                unit?.let { Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1) }
            }
        } else {
            Icon(
                Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(18.dp),
            )
        }
    }
}

/** The quiet, un-carded row the library ends with. */
@Composable
internal fun QuietRow(title: String, subtitle: String, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(onClick = onClick).padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(
            Modifier.size(34.dp).clip(ControlShape).background(MaterialTheme.colorScheme.surfaceVariant),
            contentAlignment = Alignment.Center,
        ) { Icon(Icons.Outlined.Add, contentDescription = null, modifier = Modifier.size(18.dp)) }
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.titleSmall)
            Text(subtitle, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = null, modifier = Modifier.size(18.dp))
    }
}

/** A group card's own read-state line (still loading, or the retry), inset like the rows beneath it:
 *  [IndexGroupCard] has no padding of its own, so a bare line sat on the card's edge and its first
 *  letter was clipped by the rounded corner. */
@Composable
private fun GroupCardNote(content: @Composable ColumnScope.() -> Unit) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = Space.cardPaddingV), content = content)
}

@Composable
private fun RowsWithDividers(rows: List<@Composable () -> Unit>) {
    rows.forEachIndexed { i, row ->
        row()
        if (i < rows.lastIndex) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}

internal fun trackerIconTone(t: TrendTracker): Tone = when (t.group) {
    TrendsGroup.MIND, TrendsGroup.LIFE_STAGES -> Tone.PLUM
    TrendsGroup.CARE -> Tone.TEAL
    TrendsGroup.HISTORY -> Tone.MUTED
    else -> if (t == TrendTracker.SLEEP) Tone.PLUM else Tone.STEEL
}

/** The Trends tab: a per-person library of every metric series and tracker. */
@Composable
internal fun TrendsScreen(
    repo: DossierMDRepository,
    session: Session,
    memberId: String?,
    member: MemberDto?,
    solo: Boolean,
    today: LocalDate,
    nowMillis: () -> Long,
    onOpen: (String) -> Unit,
    onOpenCatalog: () -> Unit,
    onManageFeatures: () -> Unit,
    snapshot: TrendsReadSnapshot = remember(repo, session.me.id, session.activeFamilyId, memberId, displayZone().id) { TrendsReadSnapshot() },
) = key(repo, session.activeFamilyId, memberId) {
    val fid = session.activeFamilyId
    val flagOn: (String) -> Boolean = session::flag
    var retry by remember { mutableStateOf(0) }
    val firstName = member?.display_name?.substringBefore(" ")
    ScreenColumn(
        title = "Track",
        intro = if (solo) "Everything you track" else "Everything tracked for ${firstName ?: "this person"}",
    ) {
        if (memberId == null) {
            MutedText("Loading people…")
            return@ScreenColumn
        }
        // Keyed on the account's display units too, so a Settings change re-reads the rows in the new unit.
        val currentMetrics by load(listOf(fid, memberId, today, retry, displayZone().id, session.me.unit_system, session.me.country, session.me.temperature_unit)) { loadTrendMetricRows(repo, fid, memberId, today, session.me) }
        val metrics = snapshot.metrics(currentMetrics)
        val trackers = TrendTracker.entries.filter { it.enabled(flagOn) }
        var foodRefresh by remember { mutableStateOf(0) }
        OnCaptureConfirmed(rememberPendingCaptures(repo, fid, session.me.id).writes, fid, setOf("food_entry", "meal_preset_log")) { foodRefresh++ }
        val currentSummaries = trackers.associateWith { tracker ->
            key(tracker) {
                val current = load(listOf(fid, memberId, tracker, today, retry, displayZone().id, if (tracker == TrendTracker.NUTRITION) foodRefresh else 0)) {
                    trendSummaryPermits.withPermit { loadTrackerSummary(tracker, repo, session, memberId, member, today, nowMillis()) }
                }.value
                SideEffect { snapshot.tracker(tracker, current)?.let { snapshot.trackers[tracker] = it } }
                current
            }
        }
        val summaries = currentSummaries.mapValues { (tracker, current) -> snapshot.tracker(tracker, current) }
        SideEffect { metrics?.let { snapshot.metrics = it } }
        // ReadFact so a pending/failed read renders the loading/error text below instead of
        // silently standing in for "no metrics" (ReadHonestyRatchetTest).
        val metricsFact = metrics.readFact()
        val rows = if (metricsFact is ReadFact.Known) metricsFact.value else emptyList()
        val metricRow: @Composable (TrendMetricRow) -> Unit = { m ->
            TrendRow(
                m.label, Icons.Outlined.MonitorHeart, Tone.TEAL, m.statusText, m.tag?.let { it to m.tagTone },
                m.value, m.unit, m.points, m.sparkTone, m.band,
            ) {
                val unit = if (m.metricType == "other") "&unit=${android.net.Uri.encode(m.unit.orEmpty())}" else ""
                onOpen("measurements/${android.net.Uri.encode(memberId)}?metric=${android.net.Uri.encode(m.key)}$unit")
            }
        }
        val trackerRow: @Composable (TrendTracker) -> Unit = { t ->
            val s = summaries[t]
            val summary = s?.getOrNull()
            TrendRow(
                label = navItemLabel(t.dest, flagOn, solo), icon = t.dest.icon, iconTone = trackerIconTone(t),
                statusText = when {
                    s == null -> "Loading…"
                    s.isFailure -> "Summary unavailable"
                    currentSummaries[t]?.isFailure == true -> "${summary!!.status} · Previous summary; couldn’t refresh"
                    else -> summary!!.status
                },
                tag = summary?.tag, value = summary?.value, unit = summary?.unit,
                points = summary?.points.orEmpty(), sparkTone = Tone.TEAL, band = null,
            ) { onOpen(trackerRoute(t, memberId, flagOn)) }
        }
        fun trackersIn(group: TrendsGroup) = trackers.filter { it.group == group && trackerVisible(it, summaries[it]) }

        val pinned = rows.filter { it.pinned }
        if (pinned.isNotEmpty()) {
            IndexGroupCard(TrendsGroup.PINNED.title) { RowsWithDividers(pinned.map { m -> @Composable { metricRow(m) } }) }
        }

        val bodyMetrics = rows.filterNot { it.pinned }
        // Counted only from a landed read: while loading or after a failure `rows` is empty, and "18 more" would
        // be a figure nobody read.
        val allMetricsStatus = if (metricsFact is ReadFact.Known) {
            "${METRIC_LABELS.keys.count { key -> rows.none { it.key == key } }} more you can track"
        } else "Browse every metric"
        IndexGroupCard(TrendsGroup.BODY.title) {
            if (currentMetrics?.isFailure == true && metrics?.isSuccess == true) {
                GroupCardNote { SectionReadError("Couldn’t refresh measurements; showing previous readings.", onRetry = { retry++ }) }
            }
            when (metricsFact) {
                ReadFact.Pending -> GroupCardNote { MutedText("Loading measurements…") }
                is ReadFact.Unavailable -> GroupCardNote {
                    SectionReadError("Measurements couldn't be loaded.", onRetry = { retry++ })
                }
                is ReadFact.Known -> Unit
            }
            RowsWithDividers(
                bodyMetrics.map { m -> @Composable { metricRow(m) } } +
                    listOf(
                        @Composable {
                            TrendRow(
                                "All metrics", Icons.Outlined.MonitorHeart, Tone.MUTED, allMetricsStatus, null,
                                null, null, emptyList(), Tone.MUTED, null, onOpenCatalog,
                            )
                        },
                    ) +
                    trackersIn(TrendsGroup.BODY).map { t -> @Composable { trackerRow(t) } },
            )
        }
        listOf(TrendsGroup.MIND, TrendsGroup.CARE, TrendsGroup.LIFE_STAGES, TrendsGroup.HISTORY).forEach { group ->
            val inGroup = trackersIn(group)
            if (inGroup.isNotEmpty()) IndexGroupCard(group.title) { RowsWithDividers(inGroup.map { t -> @Composable { trackerRow(t) } }) }
        }
        // Named only for trackers this person's unit actually has switched on — an operator- or
        // person-disabled tracker (e.g. Newborn on a unit with no baby) must not be advertised here.
        val startTrackerNames = listOf(TrendTracker.CYCLE, TrendTracker.PREGNANCY, TrendTracker.TREATMENTS, TrendTracker.NEWBORN)
            .filter { it.enabled(flagOn) }.map { it.dest.label.lowercase() }
        val startSubtitle = if (startTrackerNames.isEmpty()) "Browse everything you can track"
            else startTrackerNames.joinToString(", ").replaceFirstChar { it.uppercase() } + " and more"
        QuietRow("Start tracking something new", startSubtitle, onOpenCatalog)
        val off = TrendTracker.entries.count { !it.enabled(flagOn) }
        if (off > 0) {
            QuietRow("${plural(off, "tracker")} ${if (off == 1) "is" else "are"} switched off", "Manage features", onManageFeatures)
        }
    }
}

/** "Everything you can track" — the metrics and trackers with no library row yet. */
@Composable
internal fun TrendsCatalogScreen(
    repo: DossierMDRepository,
    session: Session,
    memberId: String?,
    today: LocalDate,
    onOpen: (String) -> Unit,
    onManageFeatures: () -> Unit,
    member: MemberDto? = null,
    nowMillis: () -> Long = System::currentTimeMillis,
) = key(repo, session.activeFamilyId, memberId) {
    val fid = session.activeFamilyId
    ScreenColumn(title = "Everything you can track", intro = "Start one by opening it") {
        if (memberId == null) {
            MutedText("Loading people…")
            return@ScreenColumn
        }
        val metrics by load(listOf(fid, memberId, today, displayZone().id, session.me.unit_system, session.me.country, session.me.temperature_unit)) { loadTrendMetricRows(repo, fid, memberId, today, session.me) }
        val metricsFact = metrics.readFact()
        // Pending/failed: fall back to the FULL catalog rather than claiming "you've started all of
        // these" — the list below is a browse list, not a claim, but the caveat above it must say
        // the check didn't happen (ReadHonestyRatchetTest).
        val withData = (metricsFact as? ReadFact.Known)?.value?.map { it.key }?.toSet() ?: emptySet()
        val keys = METRIC_LABELS.keys.filterNot { it in withData }
        IndexGroupCard("Metrics") {
            when (metricsFact) {
                ReadFact.Pending -> GroupCardNote { MutedText("Checking which metrics already have data…") }
                is ReadFact.Unavailable -> GroupCardNote { MutedText("Couldn't check which metrics already have readings.") }
                is ReadFact.Known -> Unit
            }
            RowsWithDividers(
                keys.map { key ->
                    @Composable {
                        TrendRow(metricLabel(key), Icons.Outlined.MonitorHeart, Tone.TEAL, null, null, null, null, emptyList(), Tone.TEAL, null) {
                            onOpen("measurements/${android.net.Uri.encode(memberId)}?metric=${android.net.Uri.encode(key)}")
                        }
                    }
                },
            )
        }
        // "Not in the library" — a conditional tracker already rendering a row on
        // Trends (successfully with data, or failed — trackerVisible is true either way) has no
        // business as a "start tracking" candidate too; checking only the flag listed every
        // enabled one regardless.
        val enabledConditional = TrendTracker.entries.filter { !it.core && it.enabled(session::flag) }
        val catalogSummaries = enabledConditional.associateWith { tracker ->
            key(tracker) {
                load(listOf(fid, memberId, tracker, today, displayZone().id)) {
                    trendSummaryPermits.withPermit { loadTrackerSummary(tracker, repo, session, memberId, member, today, nowMillis()) }
                }.value
            }
        }
        val conditional = enabledConditional.filterNot { trackerVisible(it, catalogSummaries[it]) }
        if (conditional.isNotEmpty()) {
            IndexGroupCard("Trackers") {
                RowsWithDividers(
                    conditional.map { t ->
                        @Composable {
                            TrendRow(t.dest.label, t.dest.icon, trackerIconTone(t), null, null, null, null, emptyList(), Tone.TEAL, null) {
                                onOpen(trackerRoute(t, memberId, session::flag))
                            }
                        }
                    },
                )
            }
        }
        QuietRow("Manage features", "Switch trackers on or off", onManageFeatures)
    }
}
