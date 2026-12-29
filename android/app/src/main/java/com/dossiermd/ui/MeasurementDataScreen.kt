package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.SwipeAction
import com.dossiermd.ui.design.SwipeRow
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.theme.Tone
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.ui.design.TextButton

/**
 * Raw-measurements data screen: pick a person + metric, then edit or delete any reading.
 * The companion to the chart view (MeasurementsScreen). Mirrors the web Measurement-data table.
 */
@Composable
fun MeasurementDataScreen(
    vm: MainViewModel,
    session: Session,
    onBack: () -> Unit = {},
    onOpenDocument: (String) -> Unit = {},
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    var refresh by remember { mutableStateOf(0) }
    val deleteWrite = rememberFormWrite(listOf(repo, fid, "delete-reading"))
    // Driven by the top-bar person switcher (ActivePerson) instead of an in-body picker.
    val memberId = ActivePerson.memberId ?: session.selfMemberId ?: ""
    val members by load(fid) { repo.api.members(fid) }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    val mid = memberId.ifBlank { session.selfMemberId ?: memberList.firstOrNull()?.id ?: "" }
    val memberName = memberList.firstOrNull { it.id == mid }?.display_name
    var metricFilter by remember(mid) { mutableStateOf("") }
    var visible by remember(mid) { mutableStateOf(50) }
    var editing by remember(mid) { mutableStateOf<MeasurementOut?>(null) }
    var deleting by remember(mid) { mutableStateOf<MeasurementOut?>(null) }
    // The table stays viewable for read-only viewers; editing/deleting needs write access.
    val editable = canEdit(session)
    val largeText = LocalDensity.current.fontScale > 1.3f

    // Correcting a row opens the same full-page editor as logging one, in edit mode.
    val correcting = editing
    if (correcting != null) {
        EditMeasurementPage(
            repo = repo,
            familyId = fid,
            reading = correcting,
            memberName = memberName,
            onDelete = if (editable) ({ editing = null; deleting = correcting }) else null,
        ) { changed ->
            editing = null
            if (changed) refresh++
        }
        return
    }

    // All-time raw table, paginated SERVER-SIDE (most-recent-first) via `limit` grown by the
    // "Show more" button — the server otherwise defaults to the last 90 days. A far-past `start`
    // gets the full history; `limit` caps the rows fetched so a dense (CGM) history stays bounded.
    // Metric chips come from a downsampled all-series pull: maxPoints returns points from EVERY
    // series (even a dense CGM), so every metric is selectable — not just whatever the paged raw
    // rows loaded (a CGM user's first pages are all blood glucose, hiding other metrics).
    val seriesReadings by load(listOf(listOf(mid, refresh, "series"), displayZone().id)) {
        if (mid.isBlank()) emptyList() else repo.api.measurements(fid, memberId = mid, maxPoints = 100)
    }
    val metrics = remember(seriesReadings) {
        // Read-safe: the table shows its own read state.
        (seriesReadings?.getOrNull().orEmpty()).map { seriesKeyOf(it) }
            .distinct().sortedBy { seriesLabel(it).lowercase() }
    }
    // The selected chip's readings as the server stores them, so the raw pagination filters
    // SERVER-SIDE and isn't swamped by a dense CGM or sibling custom series. One chip can stand for
    // two spellings: Health Connect's resting heart rate is stored as a custom series.
    val stored = remember(metricFilter, seriesReadings) {
        if (metricFilter.isBlank()) listOf(null to null)
        else {
            // From the key, so readings older than the chips' window count too; the sample only adds
            // another casing of a name.
            // Read-safe: the table shows its own read state.
            val seen = seriesReadings?.getOrNull().orEmpty().filter { seriesKeyOf(it) == metricFilter }
                .map { it.metric_type to it.custom_metric }
            val known = if (metricFilter.startsWith("other:")) listOf("other" to metricFilter.removePrefix("other:"))
                else listOf(metricFilter to null) + PROMOTED_CUSTOM_METRICS.filterValues { it == metricFilter }.keys.map { "other" to it }
            (known + seen).distinct()
        }
    }
    val readings by load(listOf(listOf(mid, refresh, visible, stored, "data"), displayZone().id)) {
        if (mid.isBlank()) {
            ObservedRead(emptyList(), ReadObservation())
        } else withReadObservation {
            val bounds = measurementRequestBounds(start = measurementFetchBounds(TimeRangeSel("all")).start, end = null, tz = null)
            stored.flatMap { (type, custom) ->
                repo.api.measurements(
                    fid,
                    memberId = mid,
                    metricType = type,
                    customMetric = custom,
                    start = bounds.start,
                    limit = visible,
                    maxPoints = null,
                    tz = bounds.tz,
                )
            }.sortedByDescending { measuredMillis(it.measured_at) }.take(visible)
        }
    }
    // Read-safe: the table shows its own read state.
    val all = readings?.getOrNull()?.value.orEmpty()
    // Read-safe: only a landed read can come from the saved copy.
    val onlyRecent = readings?.getOrNull()?.observation?.failure != null
    val rows = all
        .filter { metricFilter.isBlank() || seriesKeyOf(it) == metricFilter }

    // The page is a drill-down, not a tracker: it carries its own back chevron and does NOT
    // inherit the Track sub-tab row, which arrived with no pill selected above a table.
    ScreenColumn("Measurement data", eyebrow = "Track · Measurements", onBack = onBack, below = {}) {
        if (metrics.isNotEmpty()) {
            MutedText("Metric")
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = metricFilter.isBlank(), onClick = { metricFilter = ""; visible = 50 }, label = { Text("All") })
                metrics.forEach { m ->
                    FilterChip(
                        selected = metricFilter == m,
                        onClick = { metricFilter = m; visible = 50 },
                        label = { Text(seriesLabel(m)) },
                    )
                }
            }
        }
        if (readings?.isFailure == true || seriesReadings?.isFailure == true) {
            ListReadError(
                "Couldn't load measurements", "Your readings could not be loaded. Try again.",
                readings?.exceptionOrNull() ?: seriesReadings!!.exceptionOrNull()!!,
                attemptedAt = null, onRetry = { refresh++ },
            )
        } else if (readings == null || seriesReadings == null) {
            ListReadLoading("Loading measurements")
        } else SectionCard("${rows.size} ${if (onlyRecent) "saved " else ""}reading${if (rows.size == 1) "" else "s"}") {
            // Each row judged on its OWN canonical values against the delivered server
            // policy of a summary covering its series' visible span (web table Status column).
            val documents = rememberReadingDocuments(repo, session, rows)
            val rowPolicy = rememberReadingPolicies(repo, fid, rows)
            if (onlyRecent) MutedText(ONLY_RECENT_READINGS)
            if (rows.isEmpty()) {
                if (!onlyRecent) MutedText("No readings.")
            } else {
                rows.forEach { m ->
                    val status = measurementForComputation(m)?.let {
                        readingStatus(m, rowPolicy(m))?.let { verdict ->
                            measurementRowStatus(m.metric_type, rangeVerdictWord(verdict))
                        }
                    }
                    val readingDesc = "${prettyMetric(m.metric_type, m.custom_metric)} ${m.storedDisplay()} on ${fmtInstant(measuredMillis(m.measured_at))}"
                    // Swipe left reveals delete — but only on a reading the person entered.
                    // android/CLAUDE.md (UI conventions) withholds the gesture from imported and device-sourced
                    // rows; the explicit Delete button below is unchanged, so a wrong device
                    // reading is still removable, just not with one flick.
                    SwipeRow(
                        end = if (!editable || !isUserEntered(m.source)) null else SwipeAction(
                            label = "Delete",
                            icon = Icons.Outlined.Delete,
                            tone = Tone.CLAY,
                        ) { deleting = m },
                    ) {
                    RowItem(
                        title = m.storedDisplay(),
                        subtitle = recentReadingLine(m) +
                            (status?.let { " · $it" } ?: "") +
                            (m.notes?.let { " · $it" } ?: "") +
                            (if (measurementForComputation(m) == null) " · Unit needs review — excluded from calculations" else ""),
                        below = m.document_id?.let { id -> { ReadingDocumentLink(session, id, documents[id], onOpenDocument) } },
                        trailing = if (!editable) null else {
                            {
                                val actions: @Composable () -> Unit = {
                                    TextButton(
                                        onClick = { editing = m },
                                        modifier = Modifier.semantics { contentDescription = "Edit $readingDesc" },
                                    ) { Text("Edit") }
                                    TextButton(
                                        onClick = { deleting = m },
                                        modifier = Modifier.semantics { contentDescription = "Delete $readingDesc" },
                                    ) { Text("Delete") }
                                }
                                if (largeText) Column { actions() } else Row { actions() }
                            }
                        },
                    )
                    }
                }
                // A full page back means the server likely has older rows — fetch the next page.
                if (all.size >= visible) {
                    TextButton(onClick = { visible += 50 }, modifier = Modifier.fillMaxWidth()) {
                        Text("Show more")
                    }
                }
            }
        }
    }

    deleting?.let { m ->
        // A failed delete says so and keeps the confirmation open; the row never silently
        // reappears after a refresh.
        ConfirmDialog(
            title = "Delete reading?",
            body = "${m.storedDisplay()} · ${fmtInstant(measuredMillis(m.measured_at))}",
            confirmLabel = "Delete",
            destructive = true,
            busy = deleteWrite.busy,
            error = deleteWrite.error,
            onDismiss = { if (!deleteWrite.busy) { deleting = null; deleteWrite.clear() } },
            onConfirm = {
                deleteWrite.run(
                    "Couldn't delete this reading.",
                    write = { repo.api.deleteMeasurement(fid, m.id) },
                    onSuccess = { deleting = null; refresh++ },
                )
            },
        )
    }
}
