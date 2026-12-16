package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.runtime.collectAsState
import kotlinx.coroutines.ensureActive
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.FormDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HubDataRequest
import com.dossiermd.data.HubSeriesOut
import com.dossiermd.data.HubTemplateOut
import com.dossiermd.data.HubTile
import com.dossiermd.data.HubWindow
import com.dossiermd.data.OverlaySeries
import com.dossiermd.data.SeriesRef

/**
 * DIY hubs — the Add/Edit tile sheet: pick a kind (grouped by
 * TILE_KIND_GROUPS, offered per feature flag) → configure (series picker from `hub-series`, with
 * impossible combinations greyed) → live preview through `hub-data` with the draft tile → add.
 * TWIN: web `components/hubs/HubEditor.tsx`, iOS `UI/HubEditor.swift`.
 */

/** Which tile the sheet is open for: null tile = adding a new one. */
data class HubTileSheetState(val tile: HubTile?)

private const val ALL_ACTIVE = "__all_active__"

private val TILE_KIND_HINTS: Map<String, String> = mapOf(
    "stat" to "One figure — latest, average, lowest, highest, count or % in range",
    "chart" to "One measurement over time",
    "adherence" to "Doses taken on schedule, day by day",
    "lab_trend" to "One lab test over time",
    "sleep" to "Your nights at a glance",
    "mood" to "Average mood and what goes with better or harder days",
    "appointments" to "What's coming up",
    "note" to "Your own words",
    "overlay" to "Up to four series on one time axis",
    "correlation" to "Do two series tend to move together?",
    "compare" to "The same figure across two periods",
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HubTileSheet(
    ctx: HubTileContext,
    initial: HubTile?,
    existingIds: Set<String>,
    onDismiss: () -> Unit,
    onSave: (HubTile) -> Unit,
) {
    var tile by remember { mutableStateOf(initial) }
    if (!hubCanBuild(canEdit(ctx.session), ctx.session.flag("hub_builder"), "resolved")) return
    var seriesRetry by remember { mutableIntStateOf(0) }
    val selectedAvailable = tile?.let { tileKindAvailable(it.kind, hubFlags(ctx.session)) } ?: false
    val needsSeries = tile?.kind in setOf("stat", "chart", "lab_trend", "overlay", "correlation", "compare")
    val series by load(listOf(ctx.familyId, ctx.memberId, tile?.kind, "hub-series", seriesRetry)) {
        if (!selectedAvailable || !needsSeries) return@load emptyList()
        ctx.repo.api.hubSeries(ctx.familyId, ctx.memberId)
    }
    val labelOf: (SeriesRef) -> String? = { ref -> series?.getOrNull()?.firstOrNull { sameRef(it.ref, ref) }?.label }
    ModalBottomSheet(onDismissRequest = onDismiss) {
        Column(
            Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            val t = tile
            if (t == null) {
                Text(HubCopy.ADD_TILE, style = MaterialTheme.typography.titleLarge)
                // hubFlags: `hub_builder` fails CLOSED, so analysis kinds need an explicit ON.
                val flags = hubFlags(ctx.session)
                TILE_KIND_GROUPS.forEach { (group, kinds) ->
                    val offered = kinds.filter { tileKindAvailable(it, flags) }
                    if (offered.isNotEmpty()) {
                        SectionLabel(group)
                        offered.forEach { k ->
                            RowItem(
                                title = tileKindLabel(k),
                                subtitle = TILE_KIND_HINTS[k].orEmpty(),
                                onClick = if (OfflineState.offline) null else ({
                                    if (!OfflineState.offline) tile = defaultTile(k, newTileId(k, existingIds))
                                }),
                            )
                        }
                    }
                }
            } else if (selectedAvailable) {
                Text(tileKindLabel(t.kind), style = MaterialTheme.typography.titleLarge)
                when {
                    needsSeries && series == null -> MutedText(HubCopy.LOADING_CHOICES)
                    needsSeries && series?.isFailure == true -> {
                        MutedText(HubCopy.CHOICES_READ_ERROR)
                        TextButton(onClick = { seriesRetry++ }) { Text("Try again") }
                    }
                    else -> TileConfigForm(t, series, labelOf, ctx) { if (!OfflineState.offline) tile = it }
                }
                val problem = tileConfigProblem(t)
                if (problem != null) MutedText(problem) else if (!needsSeries || series?.isSuccess == true) TilePreview(t, ctx)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                    TextButton(onClick = onDismiss) { Text(HubCopy.CANCEL) }
                    Button(enabled = problem == null && (!needsSeries || series?.isSuccess == true) && !OfflineState.offline, onClick = {
                        if (!OfflineState.offline) onSave(finalizeTile(t, labelOf))
                    }) {
                        Text(if (initial == null) HubCopy.ADD_TILE else HubCopy.DONE)
                    }
                }
            }
            if (OfflineState.offline) MutedText(HubCopy.OFFLINE)
        }
    }
}

/** Live preview: the resolver run over just this draft tile, rendered by the real tile frame. */
@Composable
private fun TilePreview(t: HubTile, ctx: HubTileContext) {
    SectionLabel("Preview")
    // TWIN: Swift TilePreview; a sibling denial withdraws even local note/live previews.
    val scope = listOf(ctx.session.me.id, ctx.familyId, ctx.memberId)
    val access = ctx.repo.hubAccessStates()?.collectAsState()?.value?.get(scope)
    var dataEpoch by remember(scope) { mutableStateOf(access?.epoch) }
    val denied = access?.denied != null || dataEpoch != access?.epoch
    if (t.kind in SELF_FETCHING_KINDS || t.kind == "note") {
        if (denied) MutedText("You don't have access to this.") else HubTileView(t, null, defaultTileTitle(t, null), ctx.copy(
            session = ctx.session.copy(role = "viewer"), openCheckin = false,
            window = rangeSelOf(t.window ?: hubWindowOf(ctx.window)),
        ))
        return
    }
    val preview by key(ctx.familyId, ctx.memberId, t, ctx.window) { load(listOf(ctx.familyId, ctx.memberId, t, ctx.window, "hub-preview")) {
        val read = ctx.repo.readHubData(
            ctx.familyId,
            ctx.memberId,
            HubDataRequest(tiles = listOf(t), window = hubWindowOf(ctx.window), tz = ctx.tz),
        )
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        dataEpoch = read.second
        read.first
    }
    }
    val result = preview?.getOrNull()?.tiles?.firstOrNull()
    val title = defaultTileTitle(t, result)
    val message = tileFrameMessage(t.kind, result, preview?.isFailure == true, dataLoading = preview == null)
    if (denied) MutedText("You don't have access to this.")
    else if (message != null) MutedText(message) else HubTileView(t, result, title, ctx)
}

@Composable
private fun TileConfigForm(
    t: HubTile,
    series: Result<List<HubSeriesOut>>?,
    labelOf: (SeriesRef) -> String?,
    ctx: HubTileContext,
    onChange: (HubTile) -> Unit,
) {
    OutlinedTextField(
        value = t.title.orEmpty(),
        enabled = !OfflineState.offline,
        onValueChange = { onChange(t.copy(title = it.take(120).ifBlank { null })) },
        label = { Text("Title (optional)") },
        singleLine = true,
        modifier = Modifier.fillMaxWidth(),
    )
    SectionLabel(HubCopy.SIZE)
    ChipRow(HUB_WIDTH_OPTIONS, t.width ?: "half", enabled = !OfflineState.offline, wrap = true) { onChange(t.copy(width = it)) }
    ChipRow(HUB_HEIGHT_OPTIONS, t.height ?: "short", enabled = !OfflineState.offline, wrap = true) { onChange(t.copy(height = it)) }
    when (t.kind) {
        "stat" -> {
            SeriesPicker("Series", series, t.ref, { seriesAllowed("stat", t.stat, it) }) { onChange(t.copy(ref = it)) }
            SectionLabel("Show")
            ChipRow(STAT_OPTIONS, t.stat ?: "latest", enabled = !OfflineState.offline, wrap = true) { stat ->
                onChange(t.copy(stat = stat, ref = t.ref?.takeIf { stat != "in_range_pct" || it.domain == "measurement" }))
            }
            ToggleRow("Compare with the previous period", t.compare == "previous_period", enabled = !OfflineState.offline) {
                onChange(t.copy(compare = if (it) "previous_period" else "none"))
            }
        }
        "chart" -> {
            SeriesPicker("Measurement", series, t.ref, { seriesAllowed("chart", null, it) }) { onChange(t.copy(ref = it)) }
            ToggleRow("Show medication changes", t.regimen == true, enabled = !OfflineState.offline) { onChange(t.copy(regimen = it)) }
            ToggleRow("Show chart notes", t.annotations != false, enabled = !OfflineState.offline) { onChange(t.copy(annotations = it)) }
        }
        "lab_trend" -> SeriesPicker(
            "Lab test",
            series,
            t.analyte?.let { SeriesRef(domain = "lab", key = it) },
            { seriesAllowed("lab_trend", null, it) },
        ) { onChange(t.copy(analyte = it.key)) }
        "appointments" -> ChipRow(
            listOf("7" to "Next 7 days", "30" to "Next 30 days", "90" to "Next 90 days"),
            (t.days_ahead ?: 30).toString(),
            enabled = !OfflineState.offline,
            wrap = true,
        ) { onChange(t.copy(days_ahead = it.toInt())) }
        "note" -> OutlinedTextField(
            value = t.text.orEmpty(),
            enabled = !OfflineState.offline,
            onValueChange = { onChange(t.copy(text = it.take(2000))) },
            label = { Text("Note") },
            supportingText = { Text("${t.text.orEmpty().length}/2000") },
            minLines = 3,
            modifier = Modifier.fillMaxWidth(),
        )
        "overlay" -> {
            val chosen = t.series.orEmpty()
            SeriesMultiPicker("Series (up to 4)", series, chosen.map { it.ref }, 4) { refs ->
                onChange(t.copy(series = refs.map { r -> chosen.firstOrNull { sameRef(it.ref, r) } ?: OverlaySeries(r) }))
            }
            chosen.forEachIndexed { i, o ->
                MutedText(labelOf(o.ref) ?: o.ref.key)
                ChipRow(listOf("left" to "Left axis", "right" to "Right axis"), o.axis, enabled = !OfflineState.offline, wrap = true) { ax ->
                    onChange(t.copy(series = chosen.mapIndexed { j, x -> if (j == i) x.copy(axis = ax) else x }))
                }
            }
            SectionLabel("Markers")
            MultiChipRow(OVERLAY_MARKER_OPTIONS, t.markers.orEmpty().toSet(), enabled = !OfflineState.offline, wrap = true) { m ->
                onChange(t.copy(markers = toggledIn(t.markers.orEmpty(), m)))
            }
        }
        "correlation" -> {
            SeriesPicker("First series", series, t.x, { true }) { onChange(t.copy(x = it)) }
            SeriesPicker("Second series", series, t.y, { s -> t.x == null || !sameRef(s.ref, t.x) }) { onChange(t.copy(y = it)) }
            ChipRow(LAG_OPTIONS, (t.lag_days ?: 0).toString(), enabled = !OfflineState.offline, wrap = true) { onChange(t.copy(lag_days = it.toInt())) }
        }
        "compare" -> CompareConfig(t, series, ctx, onChange)
        "adherence" -> SupplementChoice(ctx, null, t.supplement_ids.orEmpty()) { onChange(t.copy(supplement_ids = it)) }
        "medications" -> SupplementChoice(ctx, "medication", t.supplement_ids.orEmpty()) { onChange(t.copy(supplement_ids = it)) }
        "triggers" -> PackChoice(ctx, t.pack) { onChange(t.copy(pack = it)) }
        "episodes" -> MultiChipRow(EPISODE_KINDS, t.kinds.orEmpty().toSet(), enabled = !OfflineState.offline, wrap = true) { k ->
            onChange(t.copy(kinds = toggledIn(t.kinds.orEmpty(), k)))
        }
        "assessment" -> QuestionnaireChoice(ctx, t.questionnaire_key) { onChange(t.copy(questionnaire_key = it)) }
        "screening" -> MultiChipRow(SCREENINGS.map { it.key to it.label }, t.keys.orEmpty().toSet(), enabled = !OfflineState.offline, wrap = true) { k ->
            onChange(t.copy(keys = toggledIn(t.keys.orEmpty(), k)))
        }
        else -> MutedText(HubCopy.PANEL_SETTINGS)
    }
    ToggleRow("Give this tile its own window", t.window != null, enabled = !OfflineState.offline) { on ->
        onChange(t.copy(window = if (on) HubWindow(preset = "30d") else null))
    }
    t.window?.let { w ->
        // TimeRangeChips has no disabled state; retain the selected window as read-only copy.
        if (OfflineState.offline) MutedText(rangeMenuLabel(rangeSelOf(w)))
        else TimeRangeChips(rangeSelOf(w)) { onChange(t.copy(window = hubWindowOf(it))) }
    }
}

@Composable
private fun SeriesPicker(
    label: String,
    series: Result<List<HubSeriesOut>>?,
    selected: SeriesRef?,
    allowed: (HubSeriesOut) -> Boolean,
    onPick: (SeriesRef) -> Unit,
) {
    SectionLabel(label)
    ListState(series, empty = "", emptyContent = { MutedText(HubCopy.NO_SELECTABLE_ITEMS) }) { list ->
        if (list.none(allowed)) MutedText(HubCopy.NO_SELECTABLE_ITEMS)
        Column {
            list.forEach { s ->
                val ok = allowed(s) && !OfflineState.offline
                val on = selected != null && sameRef(s.ref, selected)
                Row(
                    Modifier.fillMaxWidth().clickable(enabled = ok) { onPick(s.ref) }.padding(vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RadioButton(selected = on, onClick = if (ok) ({ onPick(s.ref) }) else null, enabled = ok)
                    Column(Modifier.weight(1f)) {
                        Text(
                            s.label,
                            style = MaterialTheme.typography.bodyLarge,
                            color = if (ok) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurface.copy(alpha = 0.38f),
                        )
                        MutedText(seriesMeta(s))
                    }
                }
            }
        }
    }
}

@Composable
private fun SeriesMultiPicker(
    label: String,
    series: Result<List<HubSeriesOut>>?,
    chosen: List<SeriesRef>,
    max: Int,
    allowed: (HubSeriesOut) -> Boolean = { true },
    onChange: (List<SeriesRef>) -> Unit,
) {
    SectionLabel(label)
    ListState(series, empty = "", emptyContent = { MutedText(HubCopy.NO_SELECTABLE_ITEMS) }) { list ->
        if (list.none(allowed)) MutedText(HubCopy.NO_SELECTABLE_ITEMS)
        Column {
            list.forEach { s ->
                val on = chosen.any { sameRef(it, s.ref) }
                val ok = !OfflineState.offline && (on || (allowed(s) && chosen.size < max))
                fun toggle() = onChange(if (on) chosen.filterNot { sameRef(it, s.ref) } else chosen + s.ref)
                Row(
                    Modifier.fillMaxWidth().clickable(enabled = ok) { toggle() }.padding(vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Checkbox(checked = on, enabled = ok, onCheckedChange = { toggle() })
                    Column(Modifier.weight(1f)) {
                        Text(s.label, style = MaterialTheme.typography.bodyLarge,
                            color = if (ok) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurface.copy(alpha = 0.38f))
                        MutedText(seriesMeta(s))
                    }
                }
            }
        }
    }
}

@Composable
private fun CompareConfig(
    t: HubTile,
    series: Result<List<HubSeriesOut>>?,
    ctx: HubTileContext,
    onChange: (HubTile) -> Unit,
) {
    SeriesMultiPicker("Series (up to 4)", series, t.refs.orEmpty(), 4, { seriesAllowed("compare", t.stat, it) }) { onChange(t.copy(refs = it)) }
    SectionLabel("Figure")
    ChipRow(COMPARE_STAT_OPTIONS, t.stat ?: "mean", enabled = !OfflineState.offline, wrap = true) { stat ->
        onChange(t.copy(stat = stat, refs = t.refs?.filter { stat != "in_range_pct" || it.domain == "measurement" }))
    }
    SectionLabel("Compare")
    ChipRow(COMPARE_MODE_OPTIONS, t.mode ?: "previous_period", enabled = !OfflineState.offline, wrap = true) { onChange(withCompareMode(t, it)) }
    when (t.mode) {
        "custom" -> {
            DateRangeFields(HubCopy.BEFORE, t.a) { onChange(t.copy(a = it)) }
            DateRangeFields(HubCopy.AFTER, t.b) { onChange(t.copy(b = it)) }
        }
        "regimen_change" -> {
            val supps by load(listOf(ctx.familyId, ctx.memberId, "hub-compare-supps")) {
                ctx.repo.api.supplements(ctx.familyId, ctx.memberId, includeInactive = true)
            }
            SectionLabel("Medication or supplement")
            ListState(supps, empty = HubCopy.NO_SELECTABLE_ITEMS) { list ->
                ChipRow(list.map { it.id to it.name }, t.supplement_id.orEmpty(), enabled = !OfflineState.offline, wrap = true) { onChange(t.copy(supplement_id = it)) }
            }
            ChipRow(listOf("start" to "When it started", "stop" to "When it stopped"), t.edge ?: "start", enabled = !OfflineState.offline, wrap = true) {
                onChange(t.copy(edge = it))
            }
            ChipRow(listOf("14" to "14 days each side", "30" to "30 days each side", "90" to "90 days each side"), (t.days ?: 30).toString(), enabled = !OfflineState.offline, wrap = true) {
                onChange(t.copy(days = it.toInt()))
            }
        }
    }
}

@Composable
private fun DateRangeFields(label: String, w: HubWindow?, onChange: (HubWindow) -> Unit) {
    MutedText(label)
    // Dispose an already-open DateField dialog on an offline transition; its dates live in the tile.
    key(OfflineState.offline) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Column(Modifier.weight(1f)) {
                DateField("From", w?.start.orEmpty(), enabled = !OfflineState.offline) { onChange(HubWindow(start = it, end = w?.end ?: it)) }
            }
            Column(Modifier.weight(1f)) {
                DateField("To", w?.end.orEmpty(), enabled = !OfflineState.offline) { onChange(HubWindow(start = w?.start ?: it, end = it)) }
            }
        }
    }
}

@Composable
private fun SupplementChoice(ctx: HubTileContext, kind: String?, selected: List<String>, onChange: (List<String>) -> Unit) {
    val supps by load(listOf(ctx.familyId, ctx.memberId, kind, "hub-supps")) {
        ctx.repo.api.supplements(ctx.familyId, ctx.memberId, kind = kind)
    }
    ListState(supps, empty = HubCopy.NO_SELECTABLE_ITEMS) { list ->
        MultiChipRow(
            listOf(ALL_ACTIVE to "All active") + list.map { it.id to it.name },
            if (selected.isEmpty()) setOf(ALL_ACTIVE) else selected.toSet(),
            enabled = !OfflineState.offline,
            wrap = true,
        ) { id -> onChange(if (id == ALL_ACTIVE) emptyList() else toggledIn(selected, id)) }
    }
}

@Composable
private fun PackChoice(ctx: HubTileContext, selected: String?, onPick: (String) -> Unit) {
    val catalog by load(ctx.familyId to "pack-catalog") { ctx.repo.api.conditionPackCatalog(ctx.familyId) }
    SectionLabel("Condition pack")
    ListState(catalog?.map { it.packs }, empty = HubCopy.NO_SELECTABLE_ITEMS) { packs ->
        ChipRow(packs.map { it.key to it.label }, selected.orEmpty(), enabled = !OfflineState.offline, wrap = true, onSelect = onPick)
    }
}

@Composable
private fun QuestionnaireChoice(ctx: HubTileContext, selected: String?, onPick: (String) -> Unit) {
    val catalog by load(ctx.familyId to "questionnaire-catalog") { ctx.repo.api.questionnaireCatalog(ctx.familyId) }
    SectionLabel("Questionnaire")
    ListState(catalog?.map { it.questionnaires }, empty = HubCopy.NO_SELECTABLE_ITEMS) { list ->
        ChipRow(list.map { it.key to it.short_name }, selected.orEmpty(), enabled = !OfflineState.offline, wrap = true, onSelect = onPick)
    }
}

/** "Start from a template": the server's catalog (templates live server-side). */
@Composable
fun HubTemplateDialog(
    repo: DossierMDRepository,
    familyId: String,
    onDismiss: () -> Unit,
    onPick: (HubTemplateOut) -> Unit,
) {
    var templateRetry by remember { mutableIntStateOf(0) }
    val templates by load(listOf(familyId, "hub-templates", templateRetry)) { repo.api.hubTemplates(familyId) }
    FormDialog(
        onDismissRequest = onDismiss,
        confirmButton = { TextButton(onClick = onDismiss) { Text(HubCopy.CANCEL) } },
        title = { Text(HubCopy.START_FROM_TEMPLATE) },
        text = {
            Column(Modifier.heightIn(max = 460.dp).verticalScroll(rememberScrollState())) {
                ListState(templates, empty = HubCopy.NO_TEMPLATES,
                    loadingContent = { MutedText(HubCopy.LOADING_TEMPLATES) },
                    errorContent = { MutedText(HubCopy.TEMPLATES_READ_ERROR); TextButton(onClick = { templateRetry++ }) { Text("Try again") } },
                ) { list ->
                    list.forEach { t -> RowItem(title = t.label, subtitle = tileCountLabel(t.tiles.size),
                        onClick = if (OfflineState.offline) null else ({ if (!OfflineState.offline) onPick(t) })) }
                }
                if (OfflineState.offline) MutedText(HubCopy.OFFLINE)
            }
        },
    )
}
