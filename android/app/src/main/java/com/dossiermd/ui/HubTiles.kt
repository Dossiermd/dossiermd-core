package com.dossiermd.ui

import com.dossiermd.data.episodeHistory
import androidx.compose.runtime.key
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.CompareData
import com.dossiermd.data.HubTile
import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.SeriesData
import com.dossiermd.data.StatData
import com.dossiermd.data.TileResult
import kotlin.math.abs

/**
 * DIY hubs — the canonical tile chrome and the kind → renderer dispatch. ONE frame for
 * every tile (title, "Own window" badge, status line, edit menu) and ONE dispatcher; renderers are
 * the new charts (HubCharts.kt), the bodies in HubPanels.kt and the existing shared components.
 * TWINS: web `components/hubs/HubTileFrame.tsx` + `HubTile.tsx`, iOS `UI/HubTiles.swift`.
 */

/** Title + badge + status line + (edit mode) Edit / Move up / Move down / Size / Remove. Panels that
 *  draw their own titled card ([hubTileOwnsCard]) are not wrapped in a second one. */
@Composable
fun HubTileFrame(
    title: String,
    tile: HubTile,
    message: String?,
    editing: Boolean,
    canMoveUp: Boolean,
    canMoveDown: Boolean,
    onEdit: () -> Unit,
    onMoveUp: () -> Unit,
    onMoveDown: () -> Unit,
    onResize: (String, String) -> Unit,
    onRemove: () -> Unit,
    content: @Composable () -> Unit,
) {
    val ownWindow = tile.window != null
    val actions: (@Composable () -> Unit)? = if (editing || ownWindow) {
        {
            HubTileActions(
                title, ownWindow, editing, tile.width ?: "half", tile.height ?: "short",
                canMoveUp, canMoveDown, onEdit, onMoveUp, onMoveDown, onResize, onRemove,
            )
        }
    } else {
        null
    }
    if (hubTileOwnsCard(tile.kind) && message == null) {
        Column(Modifier.fillMaxWidth().heightIn(min = if (tile.height == "tall") 240.dp else 0.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (!tile.title.isNullOrBlank()) SectionLabel(title)
            if (actions != null) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End,
                    verticalAlignment = Alignment.CenterVertically,
                ) { actions() }
            }
            content()
        }
    } else {
        SectionCard(title = title, action = actions) {
            Column(
                Modifier.fillMaxWidth().heightIn(min = if (tile.height == "tall") 240.dp else 0.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (message != null) MutedText(message) else content()
            }
        }
    }
}

@Composable
private fun HubTileActions(
    title: String,
    ownWindow: Boolean,
    editing: Boolean,
    width: String,
    height: String,
    canMoveUp: Boolean,
    canMoveDown: Boolean,
    onEdit: () -> Unit,
    onMoveUp: () -> Unit,
    onMoveDown: () -> Unit,
    onResize: (String, String) -> Unit,
    onRemove: () -> Unit,
) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        if (ownWindow) {
            StatusTag(HubCopy.OWN_WINDOW, Tone.MUTED)

        }
        if (editing) {
            var open by remember { mutableStateOf(false) }
            var sizeOpen by remember { mutableStateOf(false) }
            Box {
                IconButton(onClick = { open = true }) {
                    Icon(Icons.Outlined.MoreVert, contentDescription = "Tile options: $title")
                }
                DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                    DropdownMenuItem(text = { Text(HubCopy.EDIT_TILE) }, onClick = { open = false; onEdit() })
                    DropdownMenuItem(text = { Text(HubCopy.MOVE_UP) }, enabled = canMoveUp, onClick = { open = false; onMoveUp() })
                    DropdownMenuItem(text = { Text(HubCopy.MOVE_DOWN) }, enabled = canMoveDown, onClick = { open = false; onMoveDown() })
                    DropdownMenuItem(text = { Text(HubCopy.SIZE) }, onClick = { open = false; sizeOpen = true })
                    DropdownMenuItem(
                        text = { Text(HubCopy.REMOVE_TILE, color = MaterialTheme.colorScheme.error) },
                        onClick = { open = false; onRemove() },
                    )
                }
                // Width and height are chosen separately; the other dimension is kept. The current
                // choice carries a check (with a text alternative).
                DropdownMenu(expanded = sizeOpen, onDismissRequest = { sizeOpen = false }) {
                    HUB_WIDTH_OPTIONS.forEach { (w, label) ->
                        DropdownMenuItem(
                            text = { Text(label) },
                            trailingIcon = if (w == width) ({ Icon(Icons.Outlined.Check, contentDescription = "Current") }) else null,
                            onClick = { sizeOpen = false; onResize(w, height) },
                        )
                    }
                    HorizontalDivider()
                    HUB_HEIGHT_OPTIONS.forEach { (h, label) ->
                        DropdownMenuItem(
                            text = { Text(label) },
                            trailingIcon = if (h == height) ({ Icon(Icons.Outlined.Check, contentDescription = "Current") }) else null,
                            onClick = { sizeOpen = false; onResize(width, h) },
                        )
                    }
                }
            }
        }
    }
}

/** Render [value] when present; a spinner while the hub-data read is still running; the
 *  unavailable copy when the result came back without the field (never an empty tile). */
@Composable
private fun <T> Loaded(result: TileResult?, value: T?, content: @Composable (T) -> Unit) {
    when {
        value != null -> content(value)
        result == null -> CircularProgressIndicator(Modifier.size(20.dp))
        else -> MutedText(tileStatusMessage("unavailable", null, null) ?: "")
    }
}

/** The spec's `HubTile` dispatcher: kind → renderer. */
@Composable
fun HubTileView(tile: HubTile, result: TileResult?, title: String, ctx: HubTileContext) {
    val description = result?.let { tileDescription(tile.kind, title, it, tile.ref) } ?: title
    when (tile.kind) {
        "stat" -> Loaded(result, result?.stat) {
            StatTile(it, description, seriesRef = tile.ref)
            // A nutrition stat is recorded food only; its mean is never a daily verdict.
            if (tile.ref?.domain == "nutrition") {
                FoodNutrientReference(ctx.memberId + ":" + tile.id, it.nutrient_interpretation)
            }
        }
        "chart" -> Loaded(result, result?.series) { SeriesChartTile(it, result!!.window, ctx.memberId, description = description, annotations = tile.annotations != false, regimenContext = ctx.takeIf { tile.regimen == true }) }
        "overlay" -> Loaded(result, result?.series) {
            OverlayChart(it, result!!.window, description, tz = ctx.tz ?: displayZone().id)
            it.series.filter { s -> s.ref.domain == "nutrition" }.forEach { s ->
                FoodNutrientReference(ctx.memberId + ":" + tile.id + ":" + s.ref.key, s.nutrient_interpretation)
            }
        }
        "correlation" -> Loaded(result, result?.correlation) { ScatterChart(it, description) }
        "compare" -> Loaded(result, result?.compare) { CompareBars(it, description, tz = ctx.tz ?: displayZone().id) }
        "adherence" -> Loaded(result, result?.supplements) {
            HubAdherenceBody(it, result!!.intakes.orEmpty(), result.window, ctx.tz ?: displayZone().id)
        }
        "sleep" -> Loaded(result, result?.sleep_entries) { SleepSummaryTiles(it) }
        "mood" -> Loaded(result, result?.mood_points) { HubMoodBody(it) }
        "appointments" -> Loaded(result, result?.events) { HubAppointmentsBody(it) }
        "note" -> Text(tile.text.orEmpty(), style = MaterialTheme.typography.bodyMedium)
        // The resolver's dated, unit-normalised lab series (conversions/exclusions said below it).
        "lab_trend" -> Loaded(result, result?.series) {
            SeriesChartTile(it, result!!.window, ctx.memberId, description = description)
            TextButton(onClick = { ctx.nav.onOpenLabs(ctx.memberId) }) { Text("Open lab results") }
        }
        "glucose" -> HubGlucosePanel(ctx)
        "insulin" -> DosesSection(ctx.repo, ctx.familyId, ctx.memberId, canEdit(ctx.session), ctx.memberName)
        "carbs" -> CarbsPanel(ctx.repo, ctx.familyId, ctx.memberId)
        "triggers" -> TriggersPanel(
            ctx.repo, ctx.session, ctx.familyId, ctx.memberId,
            memberName = ctx.memberName, packKey = tile.pack.orEmpty(), recordId = ctx.recordId, openCheckin = ctx.openCheckin,
        )
        "stand_test" -> StandTestPanel(ctx.repo, ctx.session, ctx.familyId, ctx.memberId, memberName = ctx.memberName)
        "episodes" -> HubEpisodesBody(ctx, tile.kinds.orEmpty())
        "assessment" -> HubAssessmentsBody(ctx, tile.questionnaire_key.orEmpty())
        "documents" -> HubDocumentsBody(ctx)
        "screening" -> HubScreeningBody(ctx, tile.keys.orEmpty())
        "medications" -> HubMedicationsBody(ctx, tile.supplement_ids.orEmpty())
        else -> MutedText("This tile needs a newer version of the app.")
    }
}

/** Number tile: value, delta vs the previous period (or why it's withheld), in-range status, the
 *  statistic and its n. */
@Composable
fun StatTile(stat: StatData, description: String, modifier: Modifier = Modifier, seriesRef: com.dossiermd.data.SeriesRef? = null) {
    Column(
        modifier.fillMaxWidth().semantics(mergeDescendants = true) { contentDescription = description },
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(statValueText(stat, seriesRef), style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.SemiBold)
        statDeltaText(stat, seriesRef)?.let { MutedText(it) }
        stat.in_range?.let { r ->
            StatusTag(inRangeLabel(r), if (r == "normal") Tone.SAGE else Tone.OCHRE)

        }
        MutedText("${STAT_LABELS[stat.stat] ?: stat.stat} · n = ${stat.n}")
    }
}

internal fun compareWindowLabel(column: String, w: ResolvedWindow, tz: String): String {
    val (start, end) = hubWindowDates(w, tz)
    return "$column · ${fmtShortDate(start.toString())}–${fmtShortDate(end.toString())}"
}

/** Compare tile: per series, the Before and After windows as two labelled bars (HubCopy column
 *  names), each with its n, and the change (withheld below SPARSE_READINGS per side); one line per
 *  omitted series. The numbers are visible text; the bars are decorative. */
@Composable
fun CompareBars(data: CompareData, description: String, modifier: Modifier = Modifier, tz: String = displayZone().id) {
    val a = compareWindowLabel(HubCopy.BEFORE, data.window_a, tz)
    val b = compareWindowLabel(HubCopy.AFTER, data.window_b, tz)
    Column(
        modifier.fillMaxWidth().semantics { contentDescription = description },
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        data.rows.forEach { row ->
            val maxV = listOfNotNull(row.a, row.b).maxOfOrNull { abs(it) }?.takeIf { it > 0 } ?: 1.0
            Column(
                Modifier.semantics(mergeDescendants = true) { contentDescription = compareRowDescription(row, data.stat) },
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text(row.label, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Medium)
                CompareBar(a, row.a, maxV, compareCellText(row.a, row.unit, data.stat, row.a_n, row.ref), MaterialTheme.colorScheme.outline)
                CompareBar(b, row.b, maxV, compareCellText(row.b, row.unit, data.stat, row.b_n, row.ref), MaterialTheme.colorScheme.primary)
            }
            MutedText(compareDeltaText(row, data.stat))
        }
        data.omitted.forEach { MutedText(omittedLine(it)) }
        // The value axis's title (every chart titles its axes).
        MutedText(compareAxisTitle(data.stat))
    }
}

@Composable
private fun CompareBar(label: String, value: Double?, maxV: Double, text: String, color: Color) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(text, style = MaterialTheme.typography.labelMedium)
        }
        Box(
            Modifier.fillMaxWidth().height(10.dp).clip(RoundedCornerShape(5.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant),
        ) {
            if (value != null) {
                Box(
                    Modifier.fillMaxWidth((abs(value) / maxV).toFloat().coerceIn(0.02f, 1f)).height(10.dp)
                        .clip(RoundedCornerShape(5.dp)).background(color),
                )
            }
        }
    }
}

/** Chart tile: the server's series through the shared MeasurementChart — grain, exact bucket bands,
 *  the fetched window as its domain, and the TRUE reading count. */
@Composable
fun SeriesChartTile(data: SeriesData, window: ResolvedWindow, memberId: String, description: String = "", annotations: Boolean = true, regimenContext: HubTileContext? = null) {
    val s = data.series.firstOrNull()
    if (s == null) {
        MutedText(tileStatusMessage("empty", null, null) ?: "")
        data.omitted.forEach { MutedText(omittedLine(it)) }
        return
    }
    val startMs = hubInstantMs(window.start)
    val endMs = hubInstantMs(window.end)
    val regimenState = regimenContext?.let { ctx ->
        key(ctx.familyId, ctx.memberId, window, ctx.tz, HubsRefresh.data) {
            load(listOf(ctx.familyId, ctx.memberId, window, ctx.tz, HubsRefresh.data, "hub-regimen")) {
                if (OfflineState.offline) throw java.io.IOException("Medication history needs a connection.")
                val (start, end) = hubWindowDates(window, ctx.tz ?: displayZone().id)
                RegimenInput(
                    supplements = ctx.repo.api.supplements(ctx.familyId, ctx.memberId, includeInactive = true),
                    intakes = ctx.repo.api.supplementIntakes(ctx.familyId, memberId = ctx.memberId, start = start.toString(), end = end.toString()),
                    doses = ctx.repo.api.doses(ctx.familyId, ctx.memberId, start = window.start, end = window.end),
                    episodes = ctx.repo.api.episodeHistory(ctx.familyId, ctx.memberId, start = window.start, end = window.end).completeOrThrow(),
                )
            }.value
        }
    }
    val lanes = regimenState?.getOrNull()?.let { input ->
        buildRegimenLanes(input, RegimenWindow(startMs, endMs), BuildOptions(
            includePrivate = regimenContext?.memberIsSelf == true, nowMs = System.currentTimeMillis(),
        ))
    }.orEmpty()
    Column(Modifier.semantics { contentDescription = description }) {
    MeasurementChart(
        points = seriesPayloadPoints(s, memberId),
        showControls = false,
        showSummary = false,
        range = TimeRangeSel(preset = "all"),
        refLow = data.band?.low,
        refHigh = data.band?.high,
        target = data.band?.target,
        annotationsAt = if (annotations) data.markers.filter { it.kind == "annotation" }.map { hubInstantMs(it.at) } else emptyList(),
        annotationsUntil = endMs,
        cumulative = s.cumulative,
        yLabel = axisTitle(s.label, s.unit),
        formatValue = if (s.ref.domain == "lab") { { v -> formatLabValue(s.ref.key, v, s.unit) } } else null,
        grain = grainOf(s.grain),
        bands = seriesPayloadBands(s),
        domain = ChartDomain(startMs, endMs),
        ref2Low = data.band?.low2,
        ref2High = data.band?.high2,
        readingCount = s.total_count,
        regimenLanes = lanes,
        dateOnly = s.ref.domain == "lab",
    )
    }
    if (regimenContext != null && regimenState?.isFailure == true) MutedText("Medication history couldn't be loaded.")
    unitNote(0, s.excluded, s.unit)?.let { MutedText(it) }
    data.omitted.forEach { MutedText(omittedLine(it)) }
}
