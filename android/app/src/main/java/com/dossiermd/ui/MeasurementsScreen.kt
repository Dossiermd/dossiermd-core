package com.dossiermd.ui

import com.dossiermd.data.episodeHistory
import com.dossiermd.data.workoutSessionHistory
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.ui.platform.LocalDensity
import com.dossiermd.ui.design.LocalScreenBelow
import com.dossiermd.ui.design.ScreenBanner
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ValueUnit
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.SwipeAction
import com.dossiermd.ui.design.SwipeRow
import com.dossiermd.ui.design.isTwoPane
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.unit.sp
import com.dossiermd.ui.theme.tabular
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.wrapContentHeight
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.PushPin
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.PushPin
import androidx.compose.material.icons.outlined.StarBorder
import androidx.compose.material3.Icon
import androidx.compose.material3.IconToggleButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.key
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.RetainedDataBanner
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MetricRangeFavorite
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.MetricRangeUpsert
import com.dossiermd.data.ResolvedRangeOut
import com.dossiermd.data.Session
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint

/**
 * Dedicated Measurements screen (mirrors the web MeasurementsPage): pick a person +
 * metric, chart the series with its reference band (per-person override → built-in
 * default), edit that range inline, and review/delete recent readings. The chart, range
 * editor, and series helpers are shared with the person-screen Measurements card.
 */
@Composable
fun MeasurementsScreen(
    vm: MainViewModel,
    session: Session,
    preselectMemberId: String? = null,
    preselectMetric: String? = null,
    onOpenData: () -> Unit = {},
    currentDay: java.time.LocalDate = todayDate(),
    currentTimeMillis: Long = System.currentTimeMillis(),
    onOpenDevices: () -> Unit = {},
    /** Opens the route-hosted reading page for a SERIES key ("other:Ketones" travels whole).
     *  Required: there is one reading editor and it is a page, never a modal copy on this screen. */
    onLogReading: (memberId: String, seriesKey: String, initialUnit: String?) -> Unit,
    readClock: () -> Long = System::currentTimeMillis,
    preselectCustomUnit: String? = null,
    /** The same reading page in its day-sheet mode, with the chart's unit. */
    onEnterSeveral: (memberId: String, seriesKey: String, initialUnit: String?) -> Unit = { _, _, _ -> },
    /** Opens another in-app route (the file importer for this person and series). */
    onNavigate: (String) -> Unit = {},
) {
    key(vm.repo, session.me.id, session.activeFamilyId, preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId) {
        MeasurementsContent(vm, session, preselectMemberId, preselectMetric, onOpenData,
            currentDay, currentTimeMillis, onOpenDevices, onLogReading, readClock, preselectCustomUnit,
            onEnterSeveral, onNavigate)
    }
}

@Composable
private fun MeasurementsContent(
    vm: MainViewModel, session: Session, preselectMemberId: String?, preselectMetric: String?,
    onOpenData: () -> Unit, currentDay: java.time.LocalDate, currentTimeMillis: Long,
    onOpenDevices: () -> Unit, onLogReading: (memberId: String, seriesKey: String, initialUnit: String?) -> Unit,
    readClock: () -> Long, preselectCustomUnit: String?,
    onEnterSeveral: (memberId: String, seriesKey: String, initialUnit: String?) -> Unit,
    onNavigate: (String) -> Unit,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances

    val members = measurementSupplement(listOf(session.me.id, fid, "members"), 0) { repo.api.members(fid) }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: memberList.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Measurements", eyebrow = "Track · Measurements") {
            ListState(members, empty = "Add a person first.") { CenteredLoader() }
        }
        return
    }
    val memberName = memberList.firstOrNull { it.id == memberId }?.display_name ?: ""
    val activeMemberDto = memberList.firstOrNull { it.id == memberId }
    val memberSex = activeMemberDto?.sex
    val memberAge = memberAgeYears(
        activeMemberDto?.birth_date, activeMemberDto?.birth_year,
        activeMemberDto?.is_deceased == true, activeMemberDto?.deceased_on,
    )
    // A known child's BMI points to their Growth centiles instead of an adult category.
    val growthOpener: (() -> Unit)? = if (session.flag("growth")) { { onNavigate("growth/$memberId") } } else null

    var refresh by remember { mutableStateOf(0) }
    var editRangeOpen by remember(fid, memberId) { mutableStateOf(false) }
    val readingDeleteWrite = rememberFormWrite(listOf(fid, memberId, "delete-reading"))
    var deleteReading by remember(fid, memberId) { mutableStateOf<MeasurementOut?>(null) }
    var editReading by remember(fid, memberId) { mutableStateOf<MeasurementOut?>(null) }
    var showTrend by remember(fid, memberId) { mutableStateOf(false) }

    // Correcting a reading opens the one full-page editor in edit mode, in place of the hub, so
    // nothing reloads behind it and there is never a second presentation of this form.
    val correcting = editReading
    if (correcting != null) {
        EditMeasurementPage(
            repo, fid, correcting, memberName,
            onDone = { changed ->
                editReading = null
                if (changed) refresh++
            },
            // Same visible path the row's swipe action reaches — and the same gate:
            // only a user-entered reading can be deleted this way.
            onDelete = if (isUserEntered(correcting.source)) {
                { editReading = null; deleteReading = correcting }
            } else null,
        )
        return
    }

    // The selected window drives THREE separate fetches, because one fetch cannot honestly serve
    // all three needs (twin of the web MeasurementsPage split):
    //   • chart      — grain routed from the VISIBLE SPAN (raw ≤14d, hourly ≤90d, else daily)
    //   • recent     — the newest RAW readings (per-reading identity, provenance, delete)
    //   • analytics  — RAW rows, bounded, for anything that integrates BETWEEN readings
    // Saveable: logging a reading is a page of its own, and coming back from it must never snap the
    // window back to the default — nor forget a window the person picked.
    var windowSel by rememberSaveable(memberId, stateSaver = TimeRangeSelSaver) {
        mutableStateOf(TimeRangeSel(preset = "90d"))
    }
    // Auto-fit: until the person picks a window themselves this visit — the range
    // menu, a custom range, the empty window's "Show …" button — the window follows the ACTIVE
    // series: the narrowest preset from this screen's 90D default up that holds its newest reading.
    var windowPicked by rememberSaveable(memberId) { mutableStateOf(false) }
    val pickWindow: (TimeRangeSel) -> Unit = {
        windowSel = it
        windowPicked = true
    }
    if (!validMeasurementRange(windowSel)) {
        ScreenColumn("Measurements") {
            TimeRangeChips(value = windowSel, onChange = pickWindow)
            MutedText("Choose valid measurement dates.")
        }
        return
    }
    val zone = displayZone()
    val requestedWindow = remember(windowSel, zone.id, currentDay) {
        measurementFetchBounds(windowSel, zone, currentDay.atStartOfDay(zone).toInstant())
    }
    val winStart = requestedWindow.startDate.takeIf { requestedWindow.calendarDays != null }?.let(java.time.LocalDate::parse)
    val winEnd = java.time.LocalDate.parse(requestedWindow.endDate)
    val nowMs = remember(windowSel, refresh) { currentTimeMillis }
    val bucketWindow = clampMeasurementWindow(requestedWindow, BUCKET_MAX_DAYS.toInt())
    val wantGrain = grainForSpan((requestedWindow.calendarDays ?: (BUCKET_MAX_DAYS.toInt() + 1)).toLong())
    // UTC-keyed buckets for every whole UTC day/hour, exact edge slices for the partial ones
    // (ui/Rollup.kt bucketPlan): every zone gets the whole window at bucket resolution.
    val plan = bucketPlan(bucketWindow, wantGrain)
    // The coverage fallback's member read: a year at most, decimated like every member read.
    val rawWindow = clampMeasurementWindow(requestedWindow, RAW_ESCAPE_DAYS.toInt())
    val startIso = requestedWindow.start
    val endIso = requestedWindow.end
    val fetchStartIso = rawWindow.start
    var selectedMetric by rememberSaveable(fid, memberId) { mutableStateOf(preselectMetric) }
    val bucketStart = java.time.LocalDate.parse(plan.start)
    val bucketEnd = java.time.LocalDate.parse(plan.end)
    val query = MeasurementsQuery(session.me.id, fid, memberId, startIso, endIso, fetchStartIso,
        bucketStart, bucketEnd, wantGrain, selectedMetric, customRange = windowSel.preset == "custom", tz = requestedWindow.tz,
        bucketWindow = bucketWindow, edges = if (wantGrain == Grain.RAW) emptyList() else plan.edges)
    var hasOnlineSnapshot by remember(query) { mutableStateOf(false) }
    val primary = scopedRead(query, refresh, retainOnRefreshFailure=true, now=readClock) {
        readMeasurements(repo, query, allowCache=!hasOnlineSnapshot).also {
            if (it.cachedAt == null) hasOnlineSnapshot=true
        }
    }
    val snapshot = primary.data
    val cached = snapshot?.cachedAt != null
    val contextAvailable = snapshot != null && !cached && !primary.loading && primary.error == null
    val measurements = snapshot?.let { Result.success(it.readings) }
    val ranges = snapshot?.let { Result.success(it.ranges) }
    val annotations = measurementSupplement(listOf(query, "annotations"), refresh) {
        if (OfflineState.shortCircuit) emptyList() else repo.rawApi.measurementAnnotations(fid, memberId)
    }
    // --- regimen overlay ---------------------------------------------------------------
    // Off by default and the fetches are gated on it: /doses and /episodes decrypt their
    // whole window and write an audit row on every GET.
    var showRegimen by remember(memberId) { mutableStateOf(false) }
    val regimenSupps = measurementSupplement(listOf(query, showRegimen, "regimenSupps"), refresh) {
        if (!showRegimen || OfflineState.shortCircuit) emptyList() else repo.rawApi.supplements(fid, memberId, includeInactive = true)
    }
    val regimenIntakes = measurementSupplement(listOf(query, showRegimen, "regimenIntakes"), refresh) {
        if (!showRegimen || OfflineState.shortCircuit) {
            emptyList()
        } else {
            repo.rawApi.supplementIntakes(
                fid,
                memberId = memberId,
                start = winStart?.toString(),
                end = winEnd.toString(),
            )
        }
    }
    val regimenDoses = measurementSupplement(listOf(query, showRegimen, "regimenDoses"), refresh) {
        if (!showRegimen || OfflineState.shortCircuit) {
            emptyList()
        } else {
            repo.rawApi.doses(fid, memberId = memberId, start = fetchStartIso, end = endIso, limit = 5000)
        }
    }
    val regimenEpisodes = measurementSupplement(listOf(query, showRegimen, "regimenEpisodes"), refresh) {
        if (!showRegimen || OfflineState.shortCircuit) {
            emptyList()
        } else {
            repo.rawApi.episodeHistory(fid, memberId = memberId, start = fetchStartIso, end = endIso).completeOrThrow()
        }
    }
    // Read-safe: the chart shows its own read state.
    val readings = measurements?.getOrNull().orEmpty()
    // Read-safe: ranges arrive with the snapshot, which fails as a whole.
    val overrides = ranges?.getOrNull().orEmpty()

    // The metric picker offers every standard metric (so a range is settable before any
    // reading) plus any custom series the person already has.
    // seriesKeyOf (not a raw "other:" prefix) so a promoted legacy series lands on its
    // first-class key and doesn't show up as a duplicate custom entry in the picker.
    val customKeys = readings.filter { it.metric_type == "other" && !it.custom_metric.isNullOrBlank() }
        .map { seriesKeyOf(it) }
        .filter { it.startsWith("other:") }
        .distinct()
    val metricKeys = METRIC_LABELS.keys.toList() + customKeys
    val activeKey = snapshot?.metric ?: selectedMetric ?: "weight"

    val isOther = activeKey.startsWith("other:")
    val activeMetric = if (isOther) "other" else activeKey
    val activeCustom = if (isOther) activeKey.removePrefix("other:") else null
    // Read-safe: unit choices, joined with the readings already loaded.
    val customUnits = measurementCustomUnits(readings + snapshot?.promoted.orEmpty() + snapshot?.recent.orEmpty(),snapshot?.rollup?.getOrNull()?.days.orEmpty(),activeKey)
    var chosenCustomUnit by remember(memberId, activeKey, preselectCustomUnit) {
        mutableStateOf(if (activeKey == preselectMetric) preselectCustomUnit else null)
    }
    LaunchedEffect(memberId,activeKey,customUnits,snapshot != null) {
        if(snapshot != null && chosenCustomUnit !in customUnits) chosenCustomUnit=customUnits.firstOrNull()
    }
    // A known metric is SHOWN in the account's unit (one conversion, `measurementForDisplay`);
    // a custom series on its own selected scale. TWIN: web MeasurementsPage / iOS MeasurementsScreen.
    val computationUnit = if (isOther) chosenCustomUnit?.takeIf { it in customUnits } ?: customUnits.firstOrNull().orEmpty() else accountDisplayUnit(activeMetric, session.me) ?: metricDefinition(activeMetric)?.canonical_unit
    fun inSelectedScale(m: MeasurementOut) = seriesKeyOf(m) == activeKey && (m.metric_type != "other" || m.unit.orEmpty() == computationUnit)
    // ONE complete label summary for the exact selected window carries the
    // SERVER-RESOLVED band (personal → eligible condition → general); no local resolution.
    // TWIN: web MeasurementsPage `pageScope` ↔ iOS MeasurementsScreen.
    val policyScope = remember(memberId, activeMetric, activeCustom, computationUnit, requestedWindow) {
        summaryScope(memberId, activeMetric, activeCustom, computationUnit.takeIf { isOther }, requestedWindow)
    }
    // An offline copy asks too: the repository answers with the SAVED complete summary for exactly
    // this scope, or "Summary unavailable offline for this window" — never a band
    // resolved here. TWIN: iOS MeasurementsScreen reads the same policy offline.
    val policyReadable = snapshot != null && !primary.loading && primary.error == null
    val policy = rememberSummaryState(repo.takeIf { policyReadable }, fid, policyScope)

    // The FULL series key, so logging from a custom-series chart arrives pre-named and Save can
    // enable at all ("other" alone can never satisfy the editor's custom-name requirement).
    // …and the unit this chart shows: a custom series without one is unitless, a known
    // metric without one keeps the editor's remembered default.
    val entryUnit = computationUnit ?: if (isOther) "" else null
    val openReading = { onLogReading(memberId, activeKey, entryUnit) }
    val openDaySheet = { onEnterSeveral(memberId, activeKey, entryUnit) }
    val importRoute = if (fileImportEnabled(session)) measurementImportPath(memberId, activeKey) else null
    ConsumeQuickAdd("measurement") { resolve ->
        resolve(QuickAddResolution.ContinuesTo("person/$memberId/reading"))
        openReading()
    }

    // The all-time series probe: the newest readings of the ACTIVE series with no window,
    // so it supplies the newest reading (auto-fit, the empty-window line) and — when it comes back
    // short — the exact all-time total (the nudge). Keyed on the person + series ONLY: keyed on
    // the window, applying the fitted window would refetch it and re-fit. The series is the one a
    // read last LANDED on — while a window reloads, the active key is only a placeholder, and
    // probing (and auto-fitting) it would flick the window for a series nobody chose.
    var probeSeries by rememberSaveable(fid, memberId) { mutableStateOf<String?>(null) }
    val landedSeries = snapshot?.metric
    LaunchedEffect(landedSeries) { if (landedSeries != null) probeSeries = landedSeries }
    val probeKey = probeSeries?.let { memberId to it }
    val probe = probeKey?.let { key ->
        measurementSupplement(listOf(session.me.id, fid, key, query.tz, "probe"), refresh) {
            // `rawApi`, never the vault: a vault answer ignores `limit` and holds only 90 days, so
            // its "total" would be a guess. Offline there is no probe — no nudge, no auto-fit.
            if (OfflineState.shortCircuit) throw java.io.IOException("Measurements are offline")
            val (probeMetric, probeCustom) = metricKeyParts(key.second)
            val rows = repo.rawApi.measurements(
                fid, memberId, probeMetric, limit = SERIES_PROBE_LIMIT, customMetric = probeCustom, tz = query.tz,
            )
            val own = rows.filter { seriesKeyOf(it) == key.second }
            SeriesProbe(
                key = key,
                newest = own.maxByOrNull { measuredMillis(it.measured_at) },
                total = seriesProbeTotal(rows.size, own.size, live = true),
            )
        }
    }
    // Only ever act on THIS series' probe.
    val seriesProbe = probe?.getOrNull()?.takeIf { it.key == probeKey && it.key.second == activeKey }
    // TWIN: web MeasurementsPage / iOS MeasurementsScreen. A failed all-time probe cannot
    // establish an empty history; offline copies deliberately have no live probe.
    val historyError = if (cached) null else {
        snapshot?.historyEmpty?.exceptionOrNull()
            ?: probe?.exceptionOrNull()?.takeIf { probeKey?.second == activeKey }
    }
    val newest = seriesProbe?.newest
    var fittedFor by rememberSaveable(fid, memberId) { mutableStateOf<Pair<String, String>?>(null) }
    LaunchedEffect(seriesProbe, historyError, cached) {
        if (cached || historyError != null) return@LaunchedEffect
        val p = seriesProbe ?: return@LaunchedEffect
        if (windowPicked || fittedFor == p.key) return@LaunchedEffect
        fittedFor = p.key
        val fit = autoFitPreset(p.newest?.let { measuredMillis(it.measured_at) }, currentTimeMillis, floor = "90d")
        // Only on a real change: a new TimeRangeSel re-keys every windowed read.
        if (windowSel.preset != fit) windowSel = TimeRangeSel(preset = fit)
    }

    val cumulative = isCumulativeMetric(activeMetric, activeCustom)
    // CHART routing (ui/Rollup.kt): the grain follows the VISIBLE SPAN, so ≤14 days keeps
    // reading-level detail, 15–90 days reads exact hour buckets and a wider window exact day
    // buckets — an all-time view never decrypts raw rows.
    val dailyRollup = snapshot?.rollup
    // Read-safe: the chart shows its own read state.
    val seriesDays = dailyRollup?.getOrNull()?.days.orEmpty().filter { activeCustom == null || it.custom_metric == activeCustom }
    // Canonical buckets converted once into the display unit; a mixed-scale day (an older
    // server's single unitless row) belongs to no scale and sends the window to raw below.
    val buckets = seriesDays
        .filter { activeCustom == null || (!it.mixed_units && it.unit.orEmpty() == computationUnit) }
        .mapNotNull { if (isOther) it else measurementDailyForDisplay(it, computationUnit.orEmpty()) }
    val coverage = dailyRollup?.getOrNull()?.coverage
    val mixedUnits = seriesDays.any { it.mixed_units }
    // Never draw an aggregate the server says isn't there: a restored/imported/upgraded unit is
    // still building its rollups, and a bucket that mixed units (lb and kg) must not be
    // converted. Either way we fall back to RAW within the bounded member fetch and say so.
    // A raw window the server refused (422 `raw_window_too_large`) was read at its bucket grain
    // instead (MeasurementsRead.kt): the chart opens on those buckets. TWIN: web
    // useMeasurementSeries ↔ iOS MeasurementsScreen (ui/Rollup.kt `grainAfterRawRefusal`).
    val rawRefused = snapshot?.rawRefused == true
    val bucketGrain = snapshot?.rollupGrain ?: wantGrain
    val bucketsUsable = bucketGrain != Grain.RAW && canRenderBuckets(coverage) && !mixedUnits
    // A promoted window is every reading in it, raw — decided in the same read that counted its
    // buckets (MeasurementsRead.kt). Guarded on the bucket grain like the buckets themselves.
    val promotedRows = snapshot?.promoted?.takeIf { bucketGrain != Grain.RAW }
    val promoted = promotedRows != null
    val chartGrain = if (bucketsUsable && !promoted) bucketGrain else Grain.RAW
    // A raw chart's rows: the index, or — when the index was refused — the series' own raw window
    // (MeasurementsRead.kt `seriesRaw`). The index fallback alone is never charted.
    val chartRows = snapshot?.seriesRaw ?: readings
    // Reading level only when the raw window was actually read: a refused one has no readings.
    val rawGrain = wantGrain == Grain.RAW && !rawRefused
    val rollupPending = bucketGrain != Grain.RAW && dailyRollup == null
    val coverageNote: String? = when {
        cached -> null
        rawRefused && wantGrain == Grain.RAW && chartGrain != Grain.RAW -> rawRefusedNote(chartGrain)
        bucketGrain == Grain.RAW || rollupPending -> null
        dailyRollup?.isFailure == true ->
            "Couldn't load the summarised history — showing individual readings from the last year."
        coverage == null -> null
        !canRenderBuckets(coverage) -> if (coverage.rebuilding) {
            "Rebuilding history — showing individual readings from the last year until the " +
                "summary is ready."
        } else {
            "History summary isn't ready yet — showing individual readings from the last year."
        }
        mixedUnits -> "This window mixes units, so it isn't summarised — showing individual " +
            "readings from the last year."
        coverage.truncated -> "The oldest summaries were dropped — this chart doesn't reach the " +
            "very start of your history."
        else -> null
    }
    val series = when {
        promotedRows != null -> promotedRows.filter { inSelectedScale(it) }.mapNotNull { measurementForDisplay(it,computationUnit) }
        chartGrain != Grain.RAW -> buckets.mapNotNull { bucketToPoint(it, cumulative, bucketWindow) }
        else -> remember(chartRows, activeKey, computationUnit) { chartRows.filter { inSelectedScale(it) }.mapNotNull { measurementForDisplay(it,computationUnit) }.sortedByInstant() }
    }
    // TWIN: iOS MeasurementsScreen. Recent rows (including local captures) do not establish
    // why a different chart fetch is empty. Only its own rejected inputs need review.
    val chartHasExclusions = if (chartGrain == Grain.RAW) {
        (promotedRows ?: chartRows).any { inSelectedScale(it) && measurementForDisplay(it, computationUnit) == null }
    } else buckets.any { it.excluded_unconvertible > 0 || it.unavailable_reason != null }
    // The window those points were FETCHED over — the chart's opt-in sparse domain, never
    // the selected range. "All" has no start of its own (null → the first reading); a promoted
    // window starts where its buckets did; the raw paths at the member fetch's ≤366-day floor.
    val fetchedWindow = if (chartGrain != Grain.RAW || promoted) bucketWindow else rawWindow
    val chartDomain = ChartDomain(
        startMs = fetchedWindow.startInstant.toEpochMilli().takeIf { requestedWindow.calendarDays != null },
        endMs = fetchedWindow.endExclusiveInstant.toEpochMilli(),
    )
    // The points the chart HOLDS (a bucket is one point), for the moving-average gate — the same
    // count web's `sparseChart` and this chart's own trend caption use, so the average is never
    // drawn through 3–4 bucket means while the trend beside it is withheld.
    val sparseWindow = series.size < SPARSE_READINGS
    val chartBands = if (chartGrain == Grain.RAW) emptyList()
    else buckets.mapNotNull { bucketToBand(it, cumulative, bucketWindow) }
    // The buckets' TRUE extremes (min of mins, max of maxes) — the "daily range" figure, which
    // the mean line's own min/max would understate.
    val bucketExtent = if (chartGrain == Grain.RAW || buckets.isEmpty()) null
    else buckets.mapNotNull { it.min }.minOrNull()?.let { lo -> buckets.mapNotNull { it.max }.maxOrNull()?.let { hi -> lo to hi } }
    // The window's exact mean OF READINGS (Σ totals / Σ counts) — the mean of the bucket means
    // would count a 2-reading day the same as a 288-reading one.
    val bucketMean = if (chartGrain == Grain.RAW) null else bucketWeightedMean(buckets)

    // Recent readings + analytics are RAW call sites at every window (see ui/Rollup.kt). A custom
    // series is narrowed server-side (`custom_metric`, MeasurementsRead.kt), so its siblings under
    // `other` can't crowd it out of the newest 50.
    val recent = snapshot?.let { Result.success(it.recent) }
    val recentFeed = snapshot?.let { Result.success(it.feed) }
    // By instant, oldest first — `latestReading` (the hero's figure and tag) is the last of these.
    // Read-safe: the chart shows its own read state.
    val recentRows = recent?.getOrNull().orEmpty()
    val recentReadings = remember(recentRows, activeKey, computationUnit) {
        recentRows.filter { inSelectedScale(it) }.sortedByInstant()
    }
    // Bounded RAW window for the analytics panel — full resolution (no decimation), because a
    // distribution or a time-in-range computed over sampled/aggregated values is a lie. Glucose
    // gets the wider TIR window (its time-in-range integrates between readings).
    val analyticsDays = if (activeMetric == "blood_glucose") RAW_TIR_DAYS else RAW_ANALYTICS_DAYS
    val analyticsWindow = clampMeasurementWindow(requestedWindow, analyticsDays.toInt())
    val analyticsStart = java.time.LocalDate.parse(analyticsWindow.startDate)
    val analyticsStartIso = analyticsWindow.start
    // A promoted window's readings ARE the whole window at full resolution (never decimated), so
    // its statistics are read from them — no second read, and never narrowed to the last 30 days.
    // A refused raw-grain window is never re-asked raw here: its analytics window is that window.
    val analyticsRaw = measurementSupplement(listOf(query, activeKey, analyticsStartIso, contextAvailable, promoted, rawRefused, "analytics"), refresh) {
        if (!contextAvailable || promoted || (rawRefused && wantGrain == Grain.RAW)) emptyList()
        else measurementRequestBounds(start = analyticsStartIso, end = endIso, tz = query.tz).let { measurementBounds -> repo.rawApi.measurements(fid, memberId, activeMetric, start = measurementBounds.start, end = measurementBounds.end, customMetric=activeCustom, tz = measurementBounds.tz) }
    }
    // A CGM holds thousands of these in a fortnight: sort (each parsed once) only when the read lands.
    // Read-safe: the chart shows its own read state.
    val analyticsRows = analyticsRaw?.getOrNull().orEmpty()
    val analyticsOriginals = (promotedRows ?: analyticsRows).filter { inSelectedScale(it) }
    val rawAnalytics = remember(analyticsRows, activeKey, promotedRows, computationUnit) {
        analyticsOriginals.mapNotNull { measurementForDisplay(it,computationUnit) }.sortedByInstant()
    }
    val analyticsLanded = contextAvailable && analyticsRaw?.isSuccess == true
    // The TRUE reading count behind a raw-by-design (≤14-day) chart, whose member fetch sends
    // maxPoints = 1000: the analytics read above covers exactly that window at full
    // resolution, so its size IS the count — no summary round trip that decrypts the window again.
    // Never on the coverage fallback (the chart then holds a ≤366-day window the analytics don't
    // cover), never for a promoted window (never decimated), and never before that read has landed
    // for the window on screen. Web/iOS take the same count from `/measurements/summary`.
    val readingCount = chartReadingCount(
        rawAnalytics.size.takeIf { rawGrain },
        current = analyticsLanded,
        grain = chartGrain,
        promoted = promoted,
        cumulative = cumulative,
    )
    // Statistics always use a full-resolution bounded query, even when the plot used max_points.
    // Only a successfully empty raw query may use the gated, relabelled bucket statistics.
    val analyticsPoints = if(analyticsOriginals.isNotEmpty()) rawAnalytics else if(chartGrain == Grain.RAW) emptyList() else series
    val analyticsGrain = if (chartGrain == Grain.RAW || analyticsOriginals.isNotEmpty()) Grain.RAW else chartGrain
    // Only a window the clamp actually NARROWED gets the note — a 30D chart's analytics already
    // cover all of it — and never a promoted one, whose analytics are the whole window.
    val analyticsNarrowed = winStart == null || analyticsStart != winStart
    val analyticsNote = if (chartGrain != Grain.RAW && analyticsGrain == Grain.RAW && analyticsNarrowed) {
        "Analytics cover the last $analyticsDays days of readings — reading-level statistics " +
            "can't be derived from the summarised history the chart above uses."
    } else {
        null
    }
    // The panel decides its own tier; the screen computes the same one from the same inputs so a
    // HIDDEN panel takes its disclaimer with it. A bucketed panel is never tiered.
    val panelTier = if (analyticsGrain != Grain.RAW) {
        AnalyticsTier.FULL
    } else {
        analyticsTier(analyticsTierCount(analyzeSeries(analyticsPoints, cumulative), readingCount))
    }
    val unit = computationUnit
    val override = findRangeOverride(overrides, activeMetric, activeCustom)
    val resolved = effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range, activeMetric, unit)
    // The delivered suggestion (canonical, as received): never judged against, only offered in the editor.
    val suggestedRange = (policy as? SummaryState.Ready)?.summary?.suggested_range
    val eff = drawableBand(resolved)
    val personal = resolved?.label == "Personal target"
    // Read-safe: the notes button shows a count only from a landed read.
    val seriesAnnotations = (if (!contextAvailable) emptyList() else annotations?.getOrNull().orEmpty()).filter {
        it.metric_type == activeMetric &&
            (activeMetric != "other" || (it.custom_metric ?: "") == (activeCustom ?: ""))
    }
    // PRIVACY: is_self, NOT a family-unit owner check — the latter would show a teenager's
    // "Keep private" medication lane to the unit owner.
    val isSelfMember = memberList.firstOrNull { it.id == memberId }?.is_self == true
    val regimenLanes = if (!contextAvailable || !showRegimen || listOf(regimenSupps, regimenIntakes, regimenDoses, regimenEpisodes).any { it?.isSuccess != true }) {
        emptyList()
    } else {
        buildRegimenLanes(
            RegimenInput(
                // Read-safe: drawn only when all four reads landed.
                supplements = regimenSupps?.getOrNull().orEmpty(),
                intakes = regimenIntakes?.getOrNull().orEmpty(),
                doses = regimenDoses?.getOrNull().orEmpty(),
                episodes = regimenEpisodes?.getOrNull().orEmpty(),
            ),
            RegimenWindow(
                startMs = fetchedWindow.startInstant.toEpochMilli(),
                endMs = fetchedWindow.endExclusiveInstant.toEpochMilli() - 1,
            ),
            BuildOptions(includePrivate = isSelfMember, nowMs = currentTimeMillis),
        )
    }
    // Workouts: power the exercise-type breakdown card (last 90 days) and, for heart rate, shade
    // workout periods on the chart. Bounded to the last 90 days — was an unbounded all-time fetch
    // on every open. (HR shading beyond a 90-day window isn't drawn; acceptable for a vitals chart.)
    val workoutStart = currentDay.minusDays(90).toString()
    val workouts = measurementSupplement(listOf(query, "workouts"), refresh) {
        repo.api.workoutSessionHistory(fid, memberId, start = workoutStart, end = currentDay.toString()).completeOrThrow()
    }
    val activityRanges = if (!contextAvailable || activeMetric != "heart_rate") emptyList() else
        // Read-safe: shading on the chart; none is drawn without the read.
        workouts?.getOrNull().orEmpty().mapNotNull { w ->
            val s = w.started_at?.let { runCatching { java.time.OffsetDateTime.parse(it).toInstant().toEpochMilli() }.getOrNull() }
            val e = w.ended_at?.let { runCatching { java.time.OffsetDateTime.parse(it).toInstant().toEpochMilli() }.getOrNull() }
            if (s != null && e != null) s to e else null
        }

    val twoPane = isTwoPane()
    val noteMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, activeKey, "note"))
    var noteDate by noteMemory.state("date") { currentDay.toString() }
    var noteText by noteMemory.state("text") { "" }
    val noteWrite = rememberCreateFormWrite(repo, fid, listOf(memberId, activeKey, "note"), memory = noteMemory)
    var notesOpen by remember(memberId) { mutableStateOf(false) }
    val largeText = LocalDensity.current.fontScale > 1.3f
    val hubTabs = LocalScreenBelow.current
    val latestReading = recentReadings.lastOrNull()?.let { measurementForDisplay(it,computationUnit) }
    // Readings captured offline, for this person and this series: Recent holds this metric only.
    val pending = rememberPendingWrites(repo, fid, session.me.id)
    val queuedRows = queuedMeasurements(pending, fid, memberId)
        .filter { queuedSeriesKey(it.body) == activeKey }
        .sortedByDescending { it.capturedAtEpochMs }
    val label = if (isOther) activeCustom ?: "Custom" else metricLabel(activeMetric)
    // The headline counts readings, so it is given the RAW window or nothing: a window
    // charted from rollup buckets has no readings to count, and a bucket is never one. The bounded
    // analytics read is full resolution and spans the whole of a raw-grain (≤14-day) window — the
    // chart's own series may have been decimated by the server, so "the last 9 readings" of it
    // would not be the last nine taken. A promoted window is every reading in it, so it counts too.
    // Remembered: every recomposition would otherwise re-run it.
    val headlineReadings = if ((rawGrain || promoted) && analyticsLanded) {
        rawAnalytics
    } else {
        emptyList()
    }
    val headline = remember(headlineReadings, eff, personal, activeMetric, activeCustom) {
        measurementHeadline(activeMetric, activeCustom, headlineReadings, eff, personal)
    }
    // Any available edge is named ("Range ≤ 10"), not only a complete pair: a one-sided personal range
    // is still the person's range (twin: web MeasurementsPage `Your range {band}`). Blood pressure is
    // judged on both bands, so both are named: "Target 90–120/60–80".
    val isBp = activeMetric == "blood_pressure"
    val shownBand = bandText(eff.low, eff.high, if (isBp) eff.value2Low else null, if (isBp) eff.value2High else null)
        ?.let { band -> (if (isBp) "Target" else "Range") + " $band" + (if (isBp) "" else unit?.let { " $it" }.orEmpty()) }
    val customMark = if (personal) " · your range" else ""
    // The hero's line says the chart shades the band; the foot row has no chart beside it.
    val rangeText = shownBand?.let {
        it + (if (series.isNotEmpty() && !cumulative) " shaded" else "") + customMark
    } ?: "No reference range"
    val footRangeText = shownBand?.let { it + customMark } ?: "No reference range"
    // Pinning puts this metric first in Trends. It needs an editor and a live read: an offline copy
    // carries no ranges, so it cannot say whether the metric is pinned. The icon follows the server
    // after the refresh, never the tap — a refused write leaves it as it was and says so above —
    // so it waits out that reload too, rather than offering the pre-write state to tap again.
    val favoriteWrite = rememberFormWrite(listOf(repo, fid, memberId, activeKey, "favorite"))
    val pinned = isMetricFavorite(overrides, activeMetric, activeCustom)
    val pinToggle: (@Composable () -> Unit)? = if (!editable || snapshot == null || cached) null else ({
        IconToggleButton(
            checked = pinned,
            enabled = !favoriteWrite.busy && !primary.loading,
            onCheckedChange = { favorite ->
                val request = MetricRangeFavorite(member_id = memberId, metric_type = activeMetric,
                    custom_metric = activeCustom, favorite = favorite)
                favoriteWrite.run(FAVORITE_FAILED,
                    write = { repo.api.setMetricFavorite(fid, request) }, onSuccess = { refresh++ })
            },
            modifier = Modifier.size(Space.hitTarget),
        ) {
            Icon(
                if (pinned) Icons.Filled.PushPin else Icons.Outlined.PushPin,
                contentDescription = if (pinned) "Unpin from Track" else "Pin to Track",
                tint = if (pinned) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    })
    val refreshFailed = snapshot != null && primary.error != null
    // A single controller owns both forms: selection only changes activeKey and never a route.
    val detail: @Composable () -> Unit = {
    ScreenColumn(label,
        intro = if (twoPane) memberName else null,
        trailing = pinToggle,
        // A stale-data notice inside the scrolling body scrolls away with the readings — a user
        // who scrolls down sees possibly-stale data with no visible indication of it. The banner
        // sits in the fixed header instead, same as Sharing/ImportData/Integrations. A refused pin
        // is said there too: the toggle is in the header, wherever the body has been scrolled to.
        banner = if (refreshFailed || favoriteWrite.error != null) ({
            if (refreshFailed) RetainedDataBanner(
                titlePrefix = "Showing readings from",
                description = "The refresh failed. These are the last readings loaded for this person and window.",
                succeededAt = primary.succeededAt ?: currentTimeMillis,
                checking = primary.loading,
                onRetry = { refresh++ },
            )
            favoriteWrite.error?.let {
                ScreenBanner(background = toneTint(Tone.CLAY)) {
                    Text(
                        if (it == VIEW_ONLY_MESSAGE) it else FAVORITE_FAILED,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }) else null,
    ) {
        if (snapshot == null) {
            // The window stays changeable while its read loads and after it fails: a window that
            // could not be read must not trap the person in it, and the failure names which one.
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                RangeMenu(windowSel, onChange = pickWindow)
            }
            val error = primary.error
            // A window too large to read raw is an answer, not a failure to retry.
            val budget = readBudgetMessage(error)
            if (error == null) ListReadLoading("Loading measurements") else ListReadError(
                "Couldn't load measurements",
                budget ?: ("Your readings for this window (${rangeMenuLabel(windowSel)}) could not be loaded. " +
                    "Try again, or choose another window."),
                error, primary.attemptedAt, onRetry = if (budget != null) null else ({ refresh++ }))
            return@ScreenColumn
        }
        if (cached) SectionCard {
            Text("Offline copy · ${fmtDateTime(java.time.Instant.ofEpochMilli(snapshot.cachedAt!!).toString())}")
            MutedText("A limited sample of previously synced readings. A label shows only where a summary for this window was saved; full history and reading-level statistics need a connection.")
            TextButton(onClick={ refresh++ }, enabled=!primary.loading) { Text("Try to reconnect") }
        }
        if (historyError != null) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                RangeMenu(windowSel, onChange = pickWindow)
            }
            val budget = readBudgetMessage(historyError)
            ListReadError("Couldn't load measurements", budget ?: "Your measurement history could not be loaded. Try again.",
                historyError, null, onRetry = if (budget != null) null else ({ refresh++ }))
            return@ScreenColumn
        }
        if (rawRefused && chartGrain == Grain.RAW && !rollupPending) {
            // Refused raw AND no usable buckets to stand in: the refusal is the answer (the bounded
            // raw fallback would be refused too). Never an empty chart, never a retry loop.
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                RangeMenu(windowSel, onChange = pickWindow)
            }
            MutedText(readBudgetMessage(422, "raw_window_too_large").orEmpty())
            return@ScreenColumn
        }

        // The hero: the conclusion, the latest figure, and the real chart — with the
        // window on the card whose chart it changes rather than a row of chips in the header.
        SectionCard {
            if (isOther && customUnits.size > 1) ChipRow(customUnits.map { it to it.ifBlank { "Unitless" } },computationUnit.orEmpty()) { chosenCustomUnit = it }
            measurementExclusionNote(recentReadings)?.let { MutedText(it) }
            if (recentReadings.isNotEmpty() && latestReading == null) MutedText("Latest reading unavailable — Unit needs review — excluded from calculations")
            val status = latestReading?.let { latest ->
                // BP is a pair: the verdict reacts to the diastolic too;
                // judged on the reading's own canonical values against the delivered policy.
                sparkStatus(activeMetric, activeCustom, latest.unit, latest.value, latest.value2, recentReadings.lastOrNull(), policy)
            }
            ChartTitleRow(windowSel, onRangeChange = pickWindow) {
                Text(
                    headline ?: label,
                    // Serif, as the screen titles are: the headline is a sentence about the chart,
                    // set as one rather than as a label.
                    style = MaterialTheme.typography.titleMedium.copy(
                        fontFamily = MaterialTheme.typography.headlineMedium.fontFamily,
                        fontWeight = FontWeight.Normal,
                    ),
                )
            }
            latestReading?.let { latest ->
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    ValueUnit(
                        fmtReadingValue(latest.value) + (latest.value2?.let { "/${fmtReadingValue(it)}" } ?: ""),
                        latest.unit,
                        valueStyle = MaterialTheme.typography.titleLarge.copy(fontSize = 30.sp, lineHeight = 34.sp).tabular(),
                        modifier = Modifier.weight(1f),
                    )
                    if (!largeText && status != null && status.first.isNotBlank()) {
                        StatusTag(measurementHeroStatus(activeMetric, status.first), measurementStatusTone(status.second))
                    }
                }
                if (largeText && status != null && status.first.isNotBlank()) {
                    StatusTag(measurementHeroStatus(activeMetric, status.first), measurementStatusTone(status.second))
                }
            }
            // The nudge: while the series' exact all-time total is under five, say so
            // and offer to log the next one. Wholly write-gated — "log another" isn't something a
            // viewer can do — and never from vault data (offline there is no probe at all).
            val nudge = sparseNudge(seriesProbe?.total)?.takeIf { editable && !cached }
            // The newest reading PREDATES the chosen window, so the window is
            // provably empty: say where the reading is. Never inferred from an empty fetch — a
            // coverage-fallback clamp can empty it while readings sit inside the window.
            val newestMs = newest?.let { measuredMillis(it.measured_at) }
            val newestOutside = newestMs != null && requestedWindow.calendarDays != null && newestMs < requestedWindow.startInstant.toEpochMilli()
            if (series.isEmpty()) {
                // The fallback's reason, so an empty 1Y/All window says why it holds nothing.
                coverageNote?.let { MutedText(it) }
                if (chartHasExclusions) {
                    MutedText("Measurement chart unavailable — retained readings need review.")
                } else if (rollupPending) {
                    MutedText("Summarising this window…")
                } else if (!cached && newest != null && newestMs != null && newestOutside) {
                    MutedText(
                        "No ${seriesLabel(activeKey)} readings ${windowPhrase(windowSel)} · " +
                            "latest ${newest.display()} on ${fmtDay(newestMs)}",
                    )
                    val fit = autoFitPreset(newestMs, nowMs, floor = "90d")
                    if (fit != windowSel.preset) {
                        OutlinedButton(onClick = { pickWindow(TimeRangeSel(preset = fit)) }) { Text(showWindowLabel(fit)) }
                    }
                } else {
                    BlurredPreview(
                        title = if (cached) "No cached readings in this range" else "No readings in this range",
                        description = if (cached) "Connect to check your full history." else "Log a reading — or widen the window above — to start charting.",
                        sample = SampleKind.CHART,
                    )
                }
                // The total is about the series, not the window.
                nudge?.let { SparseNudge(it, seriesLabel(activeKey), onLog = openReading) }
            } else {
                MeasurementChart(
                    points = series,
                    range = windowSel,
                    refLow = if (cached) null else eff.low,
                    refHigh = if (cached) null else eff.high,
                    target = if (cached) null else eff.target,
                    refLabel = if (personal) "your range" else if (resolved?.label == "Condition-based target") "target range" else "typical range",
                    // Binding axis-label convention: a metric-aware label, not the chart's
                    // series-unit fallback — this is the screen's main chart now.
                    yLabel = measurementChartYLabel(label, unit),
                    annotationsAt = seriesAnnotations.map { annotationMillis(it.at) },
                    // A note dated after the newest reading still draws — up to the end of
                    // the window fetched, so a future-dated note never stretches the axis.
                    annotationsUntil = notesUntilMs(chartDomain.endMs, winEnd.toString()),
                    activityRanges = activityRanges,
                    cumulative = !cached && cumulative,
                    // Gated here too: a switch left ON for a dense metric would still draw the
                    // average over 3–4 readings once the switch is hidden.
                    trendLine = !cached && showTrend && !sparseWindow,
                    grain = chartGrain,
                    bands = chartBands,
                    regimenLanes = regimenLanes,
                    plotHeight = if (largeText) 220.dp else 160.dp,
                    showSummary = !cached,
                    // Raw points only: a bucket is not a reading, so a few buckets over a dense
                    // window aren't sparse.
                    domain = chartDomain.takeIf { chartGrain == Grain.RAW },
                    // Blood pressure's diastolic band: the person's override, else built-in.
                    ref2Low = eff.value2Low,
                    ref2High = eff.value2High,
                    readingCount = readingCount,
                    measurementWindow = fetchedWindow,
                )
                coverageNote?.let { MutedText(it) }
                nudge?.let { SparseNudge(it, seriesLabel(activeKey), onLog = openReading) }
            }
            if (!cached) MutedText(rangeText + (eff.target?.let { " · target ${fmtReadingValue(it)}" } ?: ""))
        }

        if (editable && snapshot.historyEmpty?.getOrNull() != true) {
            Button(onClick = openReading, modifier = Modifier.fillMaxWidth()) { Text(measurementLogLabel(label)) }
        }
        if (editable) MeasurementBackEntryLinks(openDaySheet, importRoute, onNavigate)

        // BMI + its body-shape alternatives, derived from latest readings — shown for the
        // body metrics (mirrors the web Measurements page BodyComposition block).
        if (!cached && activeMetric in setOf("weight", "height", "bmi", "waist", "hip")) {
            BodyCompositionCard(readings, memberSex, minorIfRead(activeMemberDto), growthOpener)
        }

        // Per-metric analytics below the chart: glucose gets its richer card, every other metric a
        // bespoke/generic stats panel. Both read the RAW window resolved above — never the chart's
        // buckets, whose means would quietly redefine every statistic.
        measurementExclusionNote((promotedRows ?: analyticsRows).filter { inSelectedScale(it) })?.let { MutedText(it) }
        val excludedBuckets = buckets.sumOf { it.excluded_unconvertible }
        if (excludedBuckets > 0) MutedText("$excludedBuckets excluded from calculations — Unit needs review.")
        if(analyticsOriginals.isNotEmpty() && rawAnalytics.isEmpty()) MutedText("Measurement summary unavailable — no eligible readings.")
        val bucketUnavailable = analyticsGrain != Grain.RAW && buckets.any { it.unavailable_reason != null || (it.count > 0 && bucketToPoint(it, cumulative) == null) }
        if (bucketUnavailable || (buckets.any { it.unavailable_reason != null } && series.isEmpty())) MutedText("Measurement summary unavailable.")
        if (!cached && series.isNotEmpty() && analyticsRaw == null) MutedText("Loading reading-level statistics…")
        if (!cached && series.isNotEmpty() && analyticsRaw?.isFailure == true) MutedText(readBudgetMessage(analyticsRaw.exceptionOrNull()) ?: "Reading-level statistics couldn't be loaded.")
        if (series.isNotEmpty() && (primary.loading || primary.error != null)) MutedText("Refresh readings to update additional statistics and context.")
        if (series.isNotEmpty() && contextAvailable && analyticsRaw?.isSuccess == true && !bucketUnavailable) {
            if (activeMetric == "blood_glucose") {
                // Pinned to RAW: time-weighted time-in-range integrates BETWEEN readings.
                if (analyticsGrain == Grain.RAW) {
                    GlucoseAnalyticsCard((promotedRows ?: analyticsRows).filter { inSelectedScale(it) }, accountGlucoseUnit(session.me), windowNote = analyticsNote)
                } else {
                    MutedText(
                        "Time in range, GMI and CV need individual readings — there are none in " +
                            "the last $analyticsDays days of this window.",
                    )
                }
            } else if (panelTier != AnalyticsTier.HIDDEN) {
                // One reading: no analytics column at all — no panel, no stray disclaimer.
                MetricAnalyticsPanel(
                    series = analyticsPoints,
                    metric = activeMetric,
                    customMetric = activeCustom,
                    unit = unit,
                    low = eff.low,
                    high = eff.high,
                    cumulative = cumulative,
                    sex = if (memberSex == "male" || memberSex == "female") memberSex else null,
                    ageYears = memberAge,
                    grain = analyticsGrain,
                    bucketExtent = bucketExtent,
                    bucketMean = bucketMean,
                    windowNote = analyticsNote,
                    // The diastolic band, so BP's range bar and diastolic histogram judge it too.
                    low2 = eff.value2Low,
                    high2 = eff.value2High,
                    // The chart's true count, so the panel and the chart's "n = 4032 (showing
                    // 1000)" state one number. Null off a raw chart.
                    readingCount = readingCount,
                    onOpenGrowth = growthOpener,
                    minor = minorIfRead(activeMemberDto),
                )
                MedicalDisclaimer(
                    "Categories and reference ranges (e.g. blood-pressure or BMI classifications) " +
                        "are general guidance, not a diagnosis. Talk to a healthcare professional " +
                        "about any reading.",
                )
            }
            val since = currentDay.minusDays(90).toString()
            when {
                workouts == null -> MutedText("Loading activity…")
                workouts.isFailure -> MutedText("Activity couldn't be loaded.")
                else -> ActivityBreakdownCard(workouts.getOrThrow().filter { it.performed_on >= since })
            }
        }

        // Timeline notes retain all editing/search behavior behind progressive disclosure.
        TextButton(onClick = { notesOpen = !notesOpen }, modifier = Modifier.fillMaxWidth()) {
            Text(if (notesOpen) "Hide chart notes" else if (contextAvailable && annotations?.isSuccess == true) "Chart notes (${seriesAnnotations.size})" else "Chart notes")
        }
        if (notesOpen && !contextAvailable) MutedText("Chart notes are unavailable until readings refresh successfully.")
        if (notesOpen && contextAvailable) SectionCard("Chart notes") {
            if (editable) {
                DateField("Date", noteDate, enabled = !noteWrite.editsLocked) { if (!noteWrite.editsLocked && it.isNotBlank()) noteDate = it }
                OutlinedTextField(
                    value = noteText,
                    enabled = !noteWrite.editsLocked,
                    onValueChange = { noteText = it },
                    label = { Text("Note (e.g. started insulin)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedButton(
                    enabled = noteText.isNotBlank() && !noteWrite.editsLocked,
                    onClick = {
                        val request = com.dossiermd.data.MeasurementAnnotationCreate(
                            member_id = memberId, metric_type = activeMetric,
                            custom_metric = if (activeMetric == "other") activeCustom else null,
                            at = "${noteDate}T12:00:00Z", note = noteText.trim())
                        noteWrite.runKeyed(repo, fid, memberId, "measurement-annotations", request,
                            write = { frozen -> repo.api.createAnnotation(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                            onSuccess = { noteText = ""; refresh++ })
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (noteWrite.busy) "Saving note…" else "Add note") }
                FormActionMessage(error = noteWrite.error, blockedReason = networkFormBlockReason(OfflineState.offline),
                    onRetry = if (noteWrite.canRetry) noteWrite::retry else null, retryEnabled = !noteWrite.busy, failureRevision = noteWrite.failureRevision,
                    onStartNewAfterReview = if (noteWrite.phase == WritePhase.PARKED) noteWrite::startNewAfterReview else null)
            }
            if (!contextAvailable) {
                MutedText("Chart notes are unavailable until readings refresh successfully.")
            } else if (annotations == null) {
                MutedText("Loading chart notes…")
            } else if (annotations.isFailure) {
                MutedText("Chart notes couldn't be loaded.")
            } else if (seriesAnnotations.isEmpty()) {
                MutedText("No notes on this chart yet.")
            } else {
                // Scale: search + incremental reveal so hundreds of notes stay readable/fast.
                var noteQuery by remember(activeKey) { mutableStateOf("") }
                var noteVisible by remember(activeKey) { mutableStateOf(25) }
                if (seriesAnnotations.size > 8) {
                    OutlinedTextField(
                        value = noteQuery,
                        onValueChange = { noteQuery = it; noteVisible = 25 },
                        label = { Text("Search notes") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                val matches = seriesAnnotations
                    .filter { noteQuery.isBlank() || it.note.contains(noteQuery, ignoreCase = true) }
                    .sortedByDescending { it.at }
                matches.take(noteVisible).forEach { a ->
                    val deletion = rememberFormWrite(listOf(repo, fid, memberId, a.id, "delete-note"))
                    var confirmDelete by remember(a.id) { mutableStateOf(false) }
                    RowItem(
                        title = a.note,
                        subtitle = fmtDate(a.at),
                        trailing = if (!editable) null else {
                            { RowDeleteButton("Delete note of ${fmtDate(a.at)}") { confirmDelete = true } }
                        },
                    )
                    if (confirmDelete) {
                        ConfirmDialog(
                            title = "Delete chart note?",
                            body = "This removes the note from the chart. This can't be undone.",
                            confirmLabel = "Delete",
                            destructive = true,
                            busy = deletion.busy,
                            error = deletion.error?.let { if (it == VIEW_ONLY_MESSAGE) it else "Could not delete chart note. Try again." },
                            onDismiss = { confirmDelete = false; deletion.clear() },
                            onConfirm = {
                                deletion.run("Could not delete chart note. Try again.",
                                    write = { repo.api.deleteAnnotation(fid, a.id) },
                                    onSuccess = { confirmDelete = false; refresh++ })
                            },
                        )
                    }
                }
                if (matches.size > noteVisible) {
                    TextButton(onClick = { noteVisible += 50 }, modifier = Modifier.fillMaxWidth()) {
                        Text("Show more (${matches.size - noteVisible} hidden)")
                    }
                } else if (matches.isEmpty()) {
                    MutedText("No notes match \"$noteQuery\".")
                }
            }
        }

        SectionLabel("Recent")
        SectionCard {
            // A reading captured offline is IN the record from the moment it is captured, so it
            // sits in this list with its own status word rather than vanishing until replay.
            // Rendered OUTSIDE ListState: the server list is empty in exactly the case that
            // matters most — a first capture made with no connection. The screen's title names
            // the metric, so a row carries only the figure.
            queuedRows.forEach { queued ->
                val body = queued.body
                RowItem(
                    title = fmtReadingValue(body.value) + (body.value2?.let { "/${fmtReadingValue(it)}" } ?: "") +
                        (body.unit?.let { " $it" } ?: ""),
                    subtitle = fmtDateTime(body.measured_at ?: java.time.Instant.ofEpochMilli(queued.capturedAtEpochMs).toString()),
                    trailing = { StatusTag(queued.statusLabel, queued.tone) },
                )
            }
            // This metric's own `recent` read, never the cross-metric feed.
            val displayedRecent = recent?.map { rows -> rows.filter { seriesKeyOf(it) == activeKey } }
            // Newest first by instant: the same readings as `recentReadings`, whose last is the hero's.
            val feed = recentReadings.asReversed()
            // Each row judged on its OWN canonical values against a covering server policy.
            val documents = rememberReadingDocuments(repo, session, feed.take(4))
            val rowPolicy = rememberReadingPolicies(repo, fid, feed.take(4))
            ListState(
                displayedRecent,
                empty = "No recent readings in this window.",
                emptyContent = if (queuedRows.isEmpty()) null else ({}),
            ) {
                feed.take(4).forEach { m ->
                    val checked = measurementForDisplay(m,computationUnit)
                    val rowStatus = checked?.let { sparkStatus(it.metric_type,it.custom_metric,it.unit,it.value,it.value2,m,rowPolicy(m)) }
                        ?: ("Unit needs review — excluded from calculations" to "neutral")
                    val statusLabel = measurementRowStatus(m.metric_type, rowStatus.first)
                    // Swipe left reveals Delete, and only on a reading this person entered —
                    // android/CLAUDE.md (UI conventions) withholds the gesture from device and imported rows.
                    // Tapping OPENS the reading (the chevron's promise); it never deletes it.
                    SwipeRow(
                        end = if (!editable || cached || !isUserEntered(m.source)) null else SwipeAction(
                            label = "Delete",
                            icon = Icons.Outlined.Delete,
                            tone = Tone.CLAY,
                        ) { deleteReading = m },
                    ) {
                        RowItem(
                            title = m.display(),
                            subtitle = recentReadingLine(m) +
                                if (largeText && statusLabel.isNotBlank()) " · $statusLabel" else "",
                            below = m.document_id?.let { id -> { ReadingDocumentLink(session, id, documents[id]) { onNavigate("document/$it") } } },
                            trailing = if (!largeText && statusLabel.isNotBlank()) ({ StatusTag(statusLabel, measurementStatusTone(rowStatus.second)) }) else null,
                            // Latch the series on screen first: an implicit pick would
                            // re-resolve to whichever series is newest once the edit lands.
                            onClick = if (editable && !cached) ({ selectedMetric = activeKey; editReading = m }) else null,
                        )
                    }
                }
                if (feed.size > 4) TextButton(onClick = onOpenData) { Text("View all readings") }
            }
        }

        SectionCard("Chart settings") {
            OutlinedButton(onClick = onOpenData, modifier = Modifier.fillMaxWidth()) { Text("Data table") }
            TextButton(onClick = { refresh++ }, enabled = !primary.loading) {
                Text(if (primary.loading) "Refreshing…" else "Refresh readings")
            }
            // Hidden while sparse: a 7-day average of 2–4 readings is the readings themselves.
            if (!cached && !cumulative && !sparseWindow) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("7-day moving average", modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                Switch(checked = showTrend, onCheckedChange = { showTrend = it })
            }
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("Show medications & supplements", modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                Switch(checked = showRegimen, enabled=!cached, onCheckedChange = { showRegimen = it })
            }
            if (showRegimen && !cached) {
                val overlayReads = listOf(regimenSupps, regimenIntakes, regimenDoses, regimenEpisodes)
                if (overlayReads.any { it == null }) MutedText("Loading medication context…")
                else if (overlayReads.any { it?.isFailure == true }) MutedText("Medication context couldn't be loaded.")
            }
        }

        if (editable && !cached) SectionCard {
            RowItem("Target range", footRangeText, onClick = { editRangeOpen = true }, showDivider = false)
            if (hasRangeSuggestion(suggestedRange)) ChooseRangeButton(seriesLabel(activeKey), onClick = { editRangeOpen = true })
        }
    }
    }
    if (snapshot?.historyEmpty?.getOrNull() == true && historyError == null && !primary.loading && primary.error == null) {
        MeasurementsEmptyState(editable, onAdd = openReading, onDevices = onOpenDevices,
            backEntry = { MeasurementBackEntryLinks(openDaySheet, importRoute, onNavigate) })
    } else ListDetailLayout(
        list = {
            if (twoPane) MeasurementMetricList(metricKeys, activeKey, memberName, recentFeed,
                onSelect = { selectedMetric = it }, below = hubTabs)
            else detail()
        },
        detail = detail,
    )

    if (editRangeOpen) {
        EditRangeDialog(
            repo = repo,
            familyId = fid,
            memberId = memberId,
            memberName = memberName,
            metric = activeMetric,
            customMetric = activeCustom,
            unit = unit,
            override = override,
            suggested = suggestedRange,
            summaryDelivered = policy is SummaryState.Ready,
            minor = mayBeMinor(activeMemberDto),
            onDismiss = { editRangeOpen = false },
            onSaved = { editRangeOpen = false; refresh++ },
        )
    }

    deleteReading?.let { m ->
        // A failed delete says so and keeps the confirmation open; the row never silently
        // reappears after a refresh.
        ConfirmDialog(
            title = "Delete reading?",
            body = deleteReadingPrompt(m),
            confirmLabel = "Delete",
            destructive = true,
            busy = readingDeleteWrite.busy,
            error = readingDeleteWrite.error,
            onDismiss = { if (!readingDeleteWrite.busy) { deleteReading = null; readingDeleteWrite.clear() } },
            onConfirm = {
                // A delete never silently changes which series is shown: latch the
                // series on screen — an implicit pick (the newest series) would otherwise
                // re-resolve to whichever series is newest once this reading is gone. Latched with
                // the refresh, so the two re-read once. Twin: iOS MeasurementsScreen, web
                // MeasurementsPage `del.onMutate`.
                val shown = activeKey
                readingDeleteWrite.run("Couldn't delete this reading.",
                    write = { repo.api.deleteMeasurement(fid, m.id) },
                    onSuccess = { selectedMetric = shown; deleteReading = null; refresh++ })
            },
        )
    }
}

/** The hero chip's word: the verdict ("Above your range" …) without its band suffix, for every
 *  metric — blood pressure no longer has its own "Elevated"/"In band" vocabulary. */
internal fun measurementHeroStatus(metricType: String, status: String): String = status.substringBefore(" ·")

internal fun measurementRowStatus(metricType: String, status: String): String = status.substringBefore(" ·")

internal fun measurementStatusTone(status: String): Tone = when (status) {
    "good" -> Tone.SAGE
    "warn", "bad" -> Tone.OCHRE
    else -> Tone.MUTED
}

/** A pin that did not save. TWIN: iOS UI/ActionWrites.swift `setFavorite`. */
internal const val FAVORITE_FAILED = "Could not update pinned metric. Try again."

/**
 * At-a-glance snapshot tiles: the 5 most recently-updated metric series, each with its
 * latest value + a sparkline. Tapping a tile calls [onPick]. Mirrors the web
 * MeasurementSparklines; shown on the person screen and atop the Measurements screen.
 */
@Composable
fun MeasurementSparklines(
    points: List<MeasurementOut>,
    onPick: (String) -> Unit,
    overrides: List<MetricRangeOut> = emptyList(),
    onToggleFavorite: ((metricType: String, custom: String?, favorite: Boolean) -> Unit)? = null,
    favoriteBusy: Boolean = false,
    // The signed-in account: tiles show checked values in its display unit (`measurementForAccount`).
    me: com.dossiermd.data.Me? = null,
    // Each tile's latest label is judged against the delivered server policy covering it.
    repo: com.dossiermd.data.DossierMDRepository? = null,
    familyId: String? = null,
    // The lines of a dense history ([PersonReadings.days]); null when [points] holds every reading.
    days: List<MeasurementDailyOut>? = null,
) {
    if (points.isEmpty()) return
    val latestOriginals = remember(points) {
        points.groupBy { measurementComputationKey(it) }.values.map { rows -> rows.maxBy { measuredMillis(it.measured_at) } }
    }
    // A bucketed day total comes from the policy read, so a changed history must read it again.
    val policyFor = rememberReadingPolicies(repo, familyId, latestOriginals, refresh = days?.let { points to it })
    val policies = latestOriginals.associate { it.id to policyFor(it) }
    val allTiles = remember(points, days, overrides, me, policies) {
        points.groupBy { measurementComputationKey(it) }
            .map { (key, rows) ->
                val sorted = rows.mapNotNull { measurementForAccount(it, me) }.sortedByInstant()
                val original = rows.maxBy { measuredMillis(it.measured_at) }
                val latest = measurementForAccount(original, me)
                val label = prettyMetric(original.metric_type,original.custom_metric) + if(original.metric_type == "other") " (${original.unit.orEmpty()})" else ""
                if (latest == null) return@map SparkTile(key,label,"—",emptyList(),original.measured_at,"Unit needs review — excluded from calculations","neutral",original.metric_type,original.custom_metric,rows.size)
                val policy = policies[original.id] ?: SummaryState.Unavailable()
                val line = lineDays(rows, days)?.let { bucketTileLine(it, original, accountDisplayUnit(original.metric_type, me)) }
                if (line != null) {
                    // A day bucket is a UTC day; the headline is the account's own, from the server.
                    val count = maxOf(line.count, rows.size)
                    if (isCumulativeMetric(latest.metric_type, latest.custom_metric)) {
                        val total = (policy as? SummaryState.Ready)?.summary?.daily_totals?.last
                            ?: return@map SparkTile(key, label, "—", line.values, latest.measured_at,
                                if ((policy as? SummaryState.Unavailable)?.pending == true) "" else DAY_TOTAL_UNAVAILABLE, "neutral", latest.metric_type, latest.custom_metric, count)
                        val (sl, st) = sparkStatus(latest.metric_type, latest.custom_metric, latest.unit, total, null, original, policy)
                        return@map SparkTile(key, label, fmtReadingValue(total) + latest.unit?.let { " $it" }.orEmpty(), line.values, latest.measured_at, sl, st, latest.metric_type, latest.custom_metric, count)
                    }
                    val (sl, st) = sparkStatus(latest.metric_type, latest.custom_metric, latest.unit, latest.value, latest.value2, original, policy)
                    return@map SparkTile(key, label, latest.display(), line.values, latest.measured_at, sl, st, latest.metric_type, latest.custom_metric, count)
                }
                // Cumulative metrics (steps/distance/calories) chart as DAILY TOTALS — the tile
                // must match, else it shows the last partial reading (~0) vs the chart's total.
                if (isCumulativeMetric(latest.metric_type, latest.custom_metric)) {
                    val zone = java.time.ZoneId.systemDefault()
                    val dayOf = { m: MeasurementOut ->
                        java.time.Instant.ofEpochMilli(measuredMillis(m.measured_at)).atZone(zone).toLocalDate().toString()
                    }
                    val byDay = LinkedHashMap<String, Double>()
                    countedInDayTotal(sorted, dayOf).forEach { m ->
                        val d = dayOf(m)
                        byDay[d] = (byDay[d] ?: 0.0) + m.value
                    }
                    val totals = byDay.values.toList()
                    val u = latest.unit?.let { " $it" } ?: ""
                    val (sl, st) = sparkStatus(latest.metric_type, latest.custom_metric, latest.unit, totals.lastOrNull() ?: 0.0, null, original, policies[original.id] ?: SummaryState.Unavailable())
                    SparkTile(key, label, "${fmtReadingValue(totals.lastOrNull() ?: 0.0)}$u", totals, latest.measured_at, sl, st, latest.metric_type, latest.custom_metric, rows.size)
                } else {
                    val vals = sorted.map { it.value }
                    val (sl, st) = sparkStatus(latest.metric_type, latest.custom_metric, latest.unit, latest.value, latest.value2, original, policies[original.id] ?: SummaryState.Unavailable())
                    SparkTile(key, label, latest.display(), vals, latest.measured_at, sl, st, latest.metric_type, latest.custom_metric, rows.size)
                }
            }
            .sortedByDescending { it.latestAt }
    }
    // Favourited series are pinned first (always shown); the rest fill the snapshot by recency.
    val series = remember(allTiles, overrides) {
        val favs = allTiles.filter { isMetricFavorite(overrides, it.metricType, it.customMetric) }
        val rest = allTiles.filterNot { isMetricFavorite(overrides, it.metricType, it.customMetric) }
        (favs + rest).take(maxOf(5, favs.size))
    }
    val border = MaterialTheme.colorScheme.outlineVariant
    val largeText = androidx.compose.ui.platform.LocalDensity.current.fontScale >= 1.6f
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        series.forEach { tile ->
            val fav = isMetricFavorite(overrides, tile.metricType, tile.customMetric)
            Column(
                Modifier
                    .width(if (largeText) 220.dp else 132.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .border(1.dp, border, RoundedCornerShape(10.dp))
                    .clickable { onPick(tile.key.substringBefore("\u001f")) }
                    .padding(10.dp),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        tile.label,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        // Two lines, always: "Resting heart rate" does not fit one, and tiles stay level.
                        minLines = 2,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    if (onToggleFavorite != null) {
                        androidx.compose.material3.IconButton(
                            enabled = !favoriteBusy,
                            onClick = { onToggleFavorite(tile.metricType, tile.customMetric, !fav) },
                        ) {
                        Icon(
                            if (fav) Icons.Filled.Star else Icons.Outlined.StarBorder,
                            contentDescription = if (fav) "Unpin ${tile.label} from sparklines"
                            else "Pin ${tile.label} to sparklines",
                            // A glyph, which is one of the two things a tone token may be.
                            tint = if (fav) {
                                toneColor(Tone.OCHRE)
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant
                            },
                            modifier = Modifier.size(18.dp),
                        )
                        }
                    }
                }
                Text(
                    tile.headline,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                )
                Spacer(Modifier.height(4.dp))
                val vals = tile.vals.takeLast(24)
                // The tone rides the sparkline stroke rather than the status text below it — a
                // fill, which is what the tone tokens are for. Every metric card in the drawings
                // carries its tone this way.
                val lineColor = toneColor(sparkTone(tile.statusTone))
                // Under two values there is no line to draw — say what the tile holds instead of
                // leaving an empty box. A band status below still shows.
                if (vals.size < 2) {
                    Text(
                        singleReadingTileLine(tile.count, tile.latestAt),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        modifier = Modifier.height(28.dp).wrapContentHeight(Alignment.CenterVertically),
                    )
                } else {
                    Canvas(Modifier.fillMaxWidth().height(28.dp)) {
                        val mn = vals.min()
                        val mx = vals.max()
                        val rng = (mx - mn).takeIf { it > 0.0 } ?: 1.0
                        // Vertical padding so small variation isn't stretched to full height
                        // (the editorial subtle sparkline, matching web MeasurementSparklines).
                        val pad = size.height * 0.22f
                        val path = Path()
                        vals.forEachIndexed { i, v ->
                            val x = (i.toFloat() / (vals.size - 1)) * size.width
                            val y = pad + (1f - ((v - mn) / rng).toFloat()) * (size.height - 2 * pad)
                            if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                        }
                        drawPath(path, color = lineColor.copy(alpha = 0.7f), style = Stroke(width = 2f))
                    }
                }
                if (tile.statusLabel.isNotBlank()) {
                    // The verdict is stated in words and drawn in a text colour, never in a tone:
                    // "Above target" is foreground because it changes what you do next, "Steady" is
                    // muted because it does not. The tone is already on the line above.
                    Text(
                        tile.statusLabel,
                        style = MaterialTheme.typography.labelSmall,
                        color = if (tile.statusTone == "neutral") {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        } else {
                            MaterialTheme.colorScheme.onSurface
                        },
                        maxLines = 1,
                        // One line, ellipsised: wrapping clipped a paired BP band ("High ·
                        // 90–120/60–80") to a bare "High ·" on a phone-width tile.
                        softWrap = false,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
    }
}

/** A sparkline's stroke tone, on the app-wide assignment: sage in range, ochre elevated, clay out
 *  of range, steel where direction is not meaningful for the metric. */
internal fun sparkTone(statusTone: String): Tone = when (statusTone) {
    "good" -> Tone.SAGE
    "warn" -> Tone.OCHRE
    "bad" -> Tone.CLAY
    "neutral" -> Tone.STEEL
    else -> Tone.MUTED
}

/** One snapshot tile (headline value + sparkline points), cumulative-aware. */
private data class SparkTile(
    val key: String,
    val label: String,
    val headline: String,
    val vals: List<Double>,
    val latestAt: String,
    val statusLabel: String,
    val statusTone: String, // "good" | "warn" | "neutral"
    val metricType: String,
    val customMetric: String?,
    // Readings behind the tile — not `vals.size`, which counts DAYS for a cumulative metric.
    val count: Int,
)

/**
 * The line a sparkline tile shows instead of an empty box when it has fewer than two values (spec
 * 3b/A9): "1 reading · <date>", or "Latest · <date>" when several readings fold into one value (a
 * cumulative day total). The date is the newest reading's SHORT date ([fmtShortDay] — "25 Aug", with
 * the year only when it isn't this year's), on the user's calendar and in their date order.
 * Twin: web MeasurementSparklines, iOS `singleReadingTileLine`.
 */
internal fun singleReadingTileLine(count: Int, latestAt: String, nowMs: Long = System.currentTimeMillis()): String {
    val day = fmtShortDay(measuredMillis(latestAt), nowMs)
    return if (count == 1) "1 reading · $day" else "Latest · $day"
}

/** The all-time probe's answer for ONE series, tagged with the (member, series) it was asked for. */
private data class SeriesProbe(
    val key: Pair<String, String>,
    val newest: MeasurementOut?,
    // The exact all-time count, or null when unknowable (a full page, or an offline answer).
    val total: Int?,
)

/** The count the Measurements screen hands its chart as the window's TRUE reading count:
 *  [n] (the size of the full-resolution analytics read over the chart's own window) only when it
 *  answered for the window on screen ([current]), and only for a raw, un-promoted, non-cumulative
 *  chart — a bucket is not a reading, a promoted window is every reading (never decimated), and a
 *  cumulative chart's points are day totals. Null keeps the payload count.
 *  Twin: iOS `chartReadingCount`, web MeasurementsPage `readingCount` (both count via the summary). */
internal fun chartReadingCount(n: Int?, current: Boolean, grain: Grain, promoted: Boolean, cumulative: Boolean): Int? =
    n?.takeIf { current && grain == Grain.RAW && !promoted && !cumulative }

/** The END of the window the chart's notes may reach: the later of the chart domain's end and
 *  the UTC end of the window's last date. A note added here is stamped `<date>T12:00:00Z` — after
 *  "now" for a note dated today in most zones — while "now" covers a note another client stamped at a
 *  real instant in a UTC-minus evening. Twin: iOS `notesUntilMs`, web MeasurementsPage `notesUntil`. */
internal fun notesUntilMs(domainEndMs: Long, winEnd: String): Long = maxOf(domainEndMs, dateEndMillis(winEnd))

/** A recent reading's line under its value: its date AND time in the account's zone and format, so
 *  two same-day readings can be told apart (it was the bare UTC date), then its source.
 *  A blank `source` is unknown and adds no label.
 *  Twin: iOS `recentReadingLine`. */
internal fun recentReadingLine(m: MeasurementOut): String =
    listOf(fmtInstant(measuredMillis(m.measured_at)), sourceLabel(m.source, m.source_label, m.source_app))
        .filter { it.isNotBlank() }.joinToString(" · ")

/** The documents [rows] were read from, each asked for once however many rows share it.
 *  Twin: iOS `ReadingDocumentRows`. */
@Composable
internal fun rememberReadingDocuments(
    repo: com.dossiermd.data.DossierMDRepository,
    session: Session,
    rows: List<MeasurementOut>,
): Map<String, Result<com.dossiermd.data.DocumentOut>> {
    val fid = session.activeFamilyId
    val read = HashMap<String, Result<com.dossiermd.data.DocumentOut>>()
    for (id in rows.mapNotNull { it.document_id }.distinct()) {
        key(fid, id) {
            val document by featureLoad(session, listOf("documents"), listOf(fid, id)) { repo.api.document(fid, id) }
            document?.let { read[id] = it }
        }
    }
    return read
}

/** Where a reading saved from document review came from, under its source line: "From <document>"
 *  opens the document. Without the name (still loading, or the read failed) it says "From a
 *  document"; a document deleted since the readings were loaded has no link. Twin: iOS
 *  `ReadingDocumentLink`, web components/ReadingDocument.tsx. */
@Composable
internal fun ReadingDocumentLink(
    session: Session,
    documentId: String,
    document: Result<com.dossiermd.data.DocumentOut>?,
    onOpen: (String) -> Unit,
) {
    if (!session.flag("documents")) return
    if ((document?.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404) return
    // Read-safe: only the name is missing; the link still opens the document.
    val name = document?.getOrNull()?.displayName
    TextButton(onClick = { onOpen(documentId) }, contentPadding = androidx.compose.foundation.layout.PaddingValues(0.dp)) {
        Text(if (name == null) "From a document" else "From $name")
    }
}

/** The delete confirmation's body — the same date and time as the row it came from.
 *  Twin: iOS `deleteReadingPrompt`. */
internal fun deleteReadingPrompt(m: MeasurementOut): String =
    "${m.display()} on ${fmtInstant(measuredMillis(m.measured_at))} will be removed."

/** The sparse nudge under the chart: "1 reading so far · …" + a button that opens the
 *  reading page pre-set to this series. The caller write-gates it. Twin: web/iOS nudge. */
@Composable
private fun SparseNudge(text: String, seriesLabel: String, onLog: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(top = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Column(Modifier.weight(1f)) { MutedText(text) }
        OutlinedButton(onClick = onLog) { Text("+ Log $seriesLabel") }
    }
}

/**
 * The status line under a sparkline / on a row: Low/Normal/High + the delivered band.
 *
 * A reading is judged on its OWN canonical values ([original]) against the SERVER-RESOLVED
 * policy of a summary covering it ([readingStatus]); a cumulative tile judges its day total
 * ([value], display unit) against the projected per-day band. Blood pressure reacts to both
 * values and names both bands ("90–120/60–80"). No policy → no status, and no sampled
 * Rising/Falling stand-in. Mirrors web MeasurementSparklines; twin: iOS `sparkStatus`.
 */
internal fun sparkStatus(
    metricType: String,
    customMetric: String?,
    unit: String?,
    value: Double,
    value2: Double?,
    original: MeasurementOut?,
    policy: SummaryState,
): Pair<String, String> {
    val resolved = effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range, metricType, unit)
    val verdict = if (isCumulativeMetric(metricType, customMetric)) resolved?.let { classifyRange(value, null, it, paired = false) }
    else original?.let { readingStatus(it, policy) }
    verdict ?: return "" to "neutral"
    val band = drawableBand(resolved)
    val bands = if (band.low != null && band.high != null) {
        if (metricType == "blood_pressure") fmtBand(band.low, band.high, band.value2Low, band.value2High)
        else fmtBand(band.low, band.high)
    } else null
    val word = rangeVerdictWord(verdict)
    return (if (bands != null) "$word · $bands" else word) to (if (verdict == "normal") "good" else "warn")
}

/**
 * The sentence above the metric screen's figure: the conclusion, not the metric's name.
 *
 * [readings] are every RAW reading of the series in the visible window, from a read that succeeded.
 * The caller passes none when that window is charted from rollup buckets — a bucket is not a
 * reading, and "on 6 of the last 9 readings" has to be literally true. Null means there is nothing
 * honest to say, and the hero shows the metric's name instead.
 *
 * - "Last" is by instant ([sortedByInstant]): readings carry mixed UTC offsets.
 * - The verdict names whichever of within, above or below is the MAJORITY, and says "Outside" when
 *   none is — "Within your range on 3 of the last 10" would read as a normal over seven that were not.
 *   It needs three readings, and names the band as the chart does: "your range" only for a
 *   delivered personal target ([personal]), otherwise "the typical range". The band is the
 *   server-resolved policy; without one there is no sentence — never a sampled trend.
 * - Nothing for a cumulative series (steps: its readings are partial tallies of a day, not the day
 *   totals it charts) or for readings in more than one unit (a band holds in one unit).
 * - Nothing for blood pressure yet: the status tag beside it judges systolic alone, so a band
 *   sentence could say "Within your range" over a diastolic of 95. It returns with the pair-aware
 *   BP verdict, which both will then share.
 */
internal fun measurementHeadline(
    metricType: String,
    customMetric: String?,
    readings: List<MeasurementOut>,
    range: DrawableBand,
    personal: Boolean,
): String? {
    if (metricType == "blood_pressure") return null
    if (readings.isEmpty() || isCumulativeMetric(metricType, customMetric)) return null
    if (readings.distinctBy { it.unit }.size > 1) return null
    val sorted = readings.sortedByInstant()
    val low = range.low
    val high = range.high
    if (low != null && high != null) {
        val recent = sorted.takeLast(10)
        val n = recent.size
        if (n < 3) return null
        val above = recent.count { it.value > high }
        val below = recent.count { it.value < low }
        val within = n - above - below
        val band = if (personal) "your range" else "the typical range"
        return when {
            within * 2 > n -> "Within $band on $within of the last $n readings"
            above * 2 > n -> "Above $band on $above of the last $n readings"
            below * 2 > n -> "Below $band on $below of the last $n readings"
            else -> "Outside $band on ${above + below} of the last $n readings"
        }
    }
    return null
}

/** Readings oldest first by the instant they were taken. The `measured_at` string sorts mixed UTC
 *  offsets wrongly, and each reading is parsed ONCE rather than on both sides of every comparison —
 *  a CGM holds thousands of readings in a fortnight. */
internal fun List<MeasurementOut>.sortedByInstant(): List<MeasurementOut> =
    map { it to (measurementInstant(it.measured_at) ?: java.time.Instant.MIN) }
        .sortedBy { it.second }
        .map { it.first }

/** The metric screen's primary action: "Log blood pressure" — but "Log BMI", "Log HRV (RMSSD)": a
 *  label that opens on an acronym keeps its capitals. */
internal fun measurementLogLabel(label: String): String =
    "Log " + if (label.getOrNull(1)?.isUpperCase() == true) label else label.replaceFirstChar { it.lowercase() }

/** The hero chart's Y-axis title: "Blood pressure (mmHg)" — metric-aware per the binding
 *  axis-label convention, rather than [MeasurementChart]'s series-unit fallback. An empty unit is no
 *  unit, so a unitless custom series reads "Mood", never "Mood ()" (as [seriesAxisTitle]). */
internal fun measurementChartYLabel(label: String, unit: String?): String =
    label + (unit?.takeIf { it.isNotEmpty() }?.let { " ($it)" }.orEmpty())

/** [TimeRangeSel] across a trip to the reading page and back. */
private val TimeRangeSelSaver = androidx.compose.runtime.saveable.listSaver<TimeRangeSel, String?>(
    save = { listOf(it.preset, it.start, it.end) },
    restore = { TimeRangeSel(it[0] ?: "90d", it[1], it[2]) },
)

/** A measurement's series identity — [seriesKey] over the reading's type and custom name, so a
 *  reading, a bucket and a Trends row can never disagree about which series they belong to.
 *  Twin: web `measurementSeriesKey` in lib/schedule.ts. */
fun seriesKeyOf(m: MeasurementOut): String = seriesKey(m.metric_type, m.custom_metric)

/** Parse an annotation's ISO `at` to epoch ms (for placing its chart marker). */
private fun annotationMillis(iso: String): Long = runCatching {
    java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli()
}.recoverCatching {
    java.time.Instant.parse(iso).toEpochMilli()
}.recoverCatching {
    java.time.LocalDate.parse(iso.substringBefore("T"))
        .atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toEpochMilli()
}.getOrDefault(0L)

/** A range-editor field's opening text: the person's override converted into the unit shown (so a
 *  band saved in mmol/L edits correctly while viewing mg/dL, and saves back in that unit), else —
 *  ONLY when the person has no personal bounds at all ([hasBounds] = [hasStoredRange]) — the
 *  [suggested] edge already in the shown unit (see [suggestedEdges]), else blank. A person who
 *  already has a bound keeps their blank sides blank: "Use suggested range" is the explicit way to
 *  fill them. A blank field saves as "no limit on that side".
 *  Twin: iOS `rangeFieldPrefill`, web EditRangeDialog `sync`. */
internal fun rangeFieldPrefill(
    overrideValue: Double?, overrideUnit: String?, unit: String?, suggested: Double?, metric: String, hasBounds: Boolean,
): String =
    if (overrideValue != null) metricValueOrNull(metric,overrideValue,overrideUnit,unit)?.let { formatDecimalInput(tidyNumber(it)) } ?: ""
    else if (hasBounds) ""
    else suggested?.let { formatDecimalInput(it) } ?: ""

/** The four editable edges a suggestion pre-fills, in the shown unit. */
internal data class SuggestedEdges(val low: Double?, val high: Double?, val low2: Double?, val high2: Double?)

/** The edges the editor pre-fills from: the delivered [suggested] range (canonical, as received),
 *  projected into the shown unit by [effectiveRange]. [metricNormalRange]/[metricNormalRange2] ONLY
 *  when no summary was delivered at all ([summaryDelivered] false: offline / older server), so the
 *  editor is never empty then. A delivered summary that carried no suggestion (temperature,
 *  resting heart rate, INR …) pre-fills NOTHING. Twin: web EditRangeDialog `sync`. */
internal fun suggestedEdges(
    suggested: ResolvedRangeOut?, metric: String, unit: String?, summaryDelivered: Boolean = false,
): SuggestedEdges {
    if (suggested != null) {
        val b = drawableBand(effectiveRange(suggested, metric, unit))
        return SuggestedEdges(b.low, b.high, b.value2Low, b.value2High)
    }
    if (summaryDelivered) return SuggestedEdges(null, null, null, null)
    val def = metricNormalRange(metric, unit)
    val def2 = metricNormalRange2(metric, unit)
    return SuggestedEdges(def?.first, def?.second, def2?.first, def2?.second)
}

/** The body the range editor PUTs. The PUT REPLACES the stored row, so a paired metric (blood
 *  pressure — [metricNormalRange2] non-null, the mobile form of web's `metricIsPaired`) carries its
 *  diastolic band: without it, saving any BP range here wiped a band set on another client
 *  (R-RANGE). An unpaired metric sends none; a blank field sends null. The editor refuses invalid
 *  non-blank drafts before constructing this body; [parseNumber] preserves comma decimals.
 *  Twin: iOS `rangeUpsert`, web EditRangeDialog `save`. */
internal fun rangeUpsert(
    memberId: String,
    metric: String,
    customMetric: String?,
    unit: String?,
    low: String,
    high: String,
    target: String,
    v2Low: String,
    v2High: String,
): MetricRangeUpsert {
    val paired = metricNormalRange2(metric, unit) != null
    return MetricRangeUpsert(
        member_id = memberId,
        metric_type = metric,
        custom_metric = if (metric == "other") customMetric else null,
        unit = unit,
        low = parseNumber(low),
        high = parseNumber(high),
        target = parseNumber(target),
        value2_low = if (paired) parseNumber(v2Low) else null,
        value2_high = if (paired) parseNumber(v2High) else null,
    )
}

/**
 * The one shared editor for a person's reference range on a metric — set/replace a
 * low/high band (+ optional target), take the suggested range, or remove their own. Ranges are the
 * person's own choice: a blank field is "no limit on that side", never a fallback. Used by the
 * Measurements screen and the person-screen Measurements card (one concept, one place).
 *
 * [suggested] is the summary's delivered `suggested_range`, canonical as received (the fields open
 * on it projected into the shown [unit] where the person has set nothing; "Use suggested range"
 * sends it unconverted). [summaryDelivered] is true once the policy summary arrived: only then is
 * the absence of a suggestion an answer (nothing is pre-filled); before that, the built-in band
 * fills an empty editor, except for someone who may be a [minor]: that band is an adult's.
 * Twin: web EditRangeDialog ↔ iOS EditRangeDialog.
 */
@Composable
fun EditRangeDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    memberName: String,
    metric: String,
    customMetric: String?,
    unit: String?,
    override: MetricRangeOut?,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    suggested: ResolvedRangeOut? = null,
    summaryDelivered: Boolean = false,
    minor: Boolean = false,
) {
    val builtInBand = !summaryDelivered && !minor
    val write = rememberFormWrite(listOf(repo, familyId, memberId, metric, customMetric, unit))
    // "Remove my range" asks first, and its failure is its own (not the save's) state.
    val removeWrite = rememberFormWrite(listOf(repo, familyId, memberId, metric, customMetric, unit, "remove"))
    var confirmRemove by remember { mutableStateOf(false) }
    // A paired metric (blood pressure) has a band per series — the built-in diastolic band is the
    // mobile "paired" signal (web `metricIsPaired`).
    val def2 = metricNormalRange2(metric, unit)
    val paired = def2 != null
    val edges = suggestedEdges(suggested, metric, unit, summaryDelivered = !builtInBand)
    val hasBounds = hasStoredRange(override)
    // Each field opens on the override (in the unit shown) — the diastolic pair too, so a band set
    // on another client opens as itself and saves back unchanged. Only a person with NO bounds at
    // all gets the empty fields pre-filled from the suggestion.
    var low by remember { mutableStateOf(rangeFieldPrefill(override?.low, override?.unit, unit, edges.low, metric, hasBounds)) }
    var high by remember { mutableStateOf(rangeFieldPrefill(override?.high, override?.unit, unit, edges.high, metric, hasBounds)) }
    var target by remember { mutableStateOf(rangeFieldPrefill(override?.target, override?.unit, unit, null, metric, hasBounds)) }
    var v2Low by remember { mutableStateOf(rangeFieldPrefill(override?.value2_low, override?.unit, unit, edges.low2, metric, hasBounds)) }
    var v2High by remember { mutableStateOf(rangeFieldPrefill(override?.value2_high, override?.unit, unit, edges.high2, metric, hasBounds)) }
    val saving = write.busy
    // Invalid drafts must not become cleared bounds in a replacing PUT. Twin: iOS/web EditRangeDialog.
    val bandError = rangeBandError(paired, low, high, v2Low, v2High, target)
    val sysInverted = bandError != null && bandError != DECIMAL_HINT && rangeBandError(false, low, high, "", "") != null
    val diaInverted = bandError != null && bandError != DECIMAL_HINT && !sysInverted

    val label = if (metric == "other") (customMetric ?: "Custom metric") else metricLabel(metric)
    val u = unit ?: ""
    val suggestedBand = suggestionBandText(effectiveRange(suggested, metric, unit))
    // The note names the band the editor offers: the delivered suggestion, or the built-in band the
    // empty editor falls back to when no summary arrived (and the person has nothing of their own).
    val fallbackNote = suggested == null && builtInBand && !hasBounds
    val noteBand = if (suggested != null) suggestedBand
    else if (fallbackNote) bandText(edges.low, edges.high, edges.low2, edges.high2) else null
    val noteSource = if (suggested != null) suggestionSource(suggested) else RangeCopy.SOURCE_GENERAL
    val suggestedUpsert = if (suggested != null && hasRangeSuggestion(suggested)) {
        suggestedRangeUpsert(memberId, metric, customMetric, override, suggested)
    } else null

    fun save() {
        if (saving || bandError != null) return
        // The PUT replaces the stored row, so a paired metric carries its diastolic band
        // — see [rangeUpsert].
        val request = rangeUpsert(memberId, metric, customMetric, unit, low, high, target, v2Low, v2High)
        write.run("Could not save reference range. Try again.",
            write = { repo.api.setMetricRange(familyId, request) }, onSuccess = onSaved)
    }

    // "Use suggested range": acts on the STORED row — fills what the person has not set, keeps what
    // they have (target included). Canonical-unit values go out as received.
    fun useSuggested() {
        val request = suggestedUpsert ?: return
        if (saving) return
        write.run("Could not save reference range. Try again.",
            write = { repo.api.setMetricRange(familyId, request) }, onSuccess = onSaved)
    }

    // "Remove my range" (after the confirmation): a favourite keeps its star (PUT every bound
    // null), anything else is deleted.
    fun removeRange() {
        if (removeWrite.busy) return
        val deleteId = override?.id.takeIf { removeRangeDeletesRow(override) }
        val cleared = clearedRangeUpsert(memberId, metric, customMetric, override)
        removeWrite.run(RangeCopy.REMOVE_FAILED,
            write = {
                if (deleteId != null) repo.api.deleteMetricRange(familyId, deleteId)
                else repo.api.setMetricRange(familyId, cleared)
            }, onSuccess = onSaved)
    }

    if (confirmRemove) {
        // A failed removal says so and keeps the confirmation open (as the reading delete does).
        ConfirmDialog(
            title = RangeCopy.REMOVE_CONFIRM_TITLE,
            body = RangeCopy.REMOVE_CONFIRM_BODY,
            confirmLabel = RangeCopy.REMOVE_RANGE,
            dismissLabel = RangeCopy.KEEP_RANGE,
            destructive = true,
            busy = removeWrite.busy,
            error = removeWrite.error?.let { if (it == VIEW_ONLY_MESSAGE) it else RangeCopy.REMOVE_FAILED },
            onDismiss = { if (!removeWrite.busy) { confirmRemove = false; removeWrite.clear() } },
            onConfirm = { removeRange() },
        )
    }

    FormDialog(
        onDismissRequest = { if (!saving) onDismiss() },
        confirmButton = {
            TextButton(enabled = !saving && bandError == null, onClick = { save() }) { Text(if (saving) "Saving…" else "Save") }
        },
        dismissButton = { TextButton(enabled = !saving, onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Reference range · $label") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                write.error?.let { Text(if (it == VIEW_ONLY_MESSAGE) it else "Could not save reference range. Your changes are still here. Try again.", color = MaterialTheme.colorScheme.error) }
                if (memberName.isNotBlank()) MutedText(memberName)
                if (noteBand != null) {
                    MutedText(RangeCopy.suggestionNote(noteBand, u, noteSource))
                }
                if (suggestedUpsert != null || hasStoredRange(override)) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (suggestedUpsert != null) {
                            TextButton(enabled = !saving, onClick = { useSuggested() }) { Text(RangeCopy.USE_SUGGESTED) }
                        }
                        if (hasStoredRange(override)) {
                            TextButton(enabled = !saving, onClick = { confirmRemove = true }) { Text(RangeCopy.REMOVE_RANGE) }
                        }
                    }
                }
                run {
                    val unitSuffix = if (u.isNotBlank()) " ($u)" else ""
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        DecimalField(value = low, label = "${if (paired) "Systolic low" else "Low"}$unitSuffix", enabled = !saving,
                            onChange = { raw, _ -> low = raw }, error = rangeFieldError(low), showHint = false,
                            fieldModifier = Modifier.semantics { if (sysInverted && bandError != null) error(bandError) },
                            modifier = Modifier.weight(1f))
                        DecimalField(value = high, label = "${if (paired) "Systolic high" else "High"}$unitSuffix", enabled = !saving,
                            onChange = { raw, _ -> high = raw }, error = rangeFieldError(high), showHint = false,
                            fieldModifier = Modifier.semantics { if (sysInverted && bandError != null) error(bandError) },
                            modifier = Modifier.weight(1f))
                    }
                    if (paired) {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            DecimalField(value = v2Low, label = "Diastolic low$unitSuffix", enabled = !saving,
                            onChange = { raw, _ -> v2Low = raw }, error = rangeFieldError(v2Low), showHint = false,
                            fieldModifier = Modifier.semantics { if (diaInverted && bandError != null) error(bandError) },
                            modifier = Modifier.weight(1f))
                            DecimalField(value = v2High, label = "Diastolic high$unitSuffix", enabled = !saving,
                            onChange = { raw, _ -> v2High = raw }, error = rangeFieldError(v2High), showHint = false,
                            fieldModifier = Modifier.semantics { if (diaInverted && bandError != null) error(bandError) },
                            modifier = Modifier.weight(1f))
                        }
                    }
                    DecimalGroupHint()
                    // Announced as it appears (web: role="alert").
                    bandError?.takeUnless { it == DECIMAL_HINT }?.let {
                        Text(
                            it,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                    }
                    DecimalField(value = target, label = "Target (optional)", enabled = !saving,
                            onChange = { raw, _ -> target = raw }, error = rangeFieldError(target), showHint = false,
                            modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
                    MutedText("Set a low/high band, a target line, or both. ${RangeCopy.FIELD_BLANK_NOTE}")
                }
            }
        },
    )
}

/** Beside the chart — the day sheet, and the file importer where it is usable (else why
 *  not). Writers only; the caller gates on edit rights. TWIN: web MeasurementsPage back-entry row
 *  ↔ iOS Screens/MeasurementsScreen.swift `MeasurementBackEntryLinks`. */
@Composable
internal fun MeasurementBackEntryLinks(onEnterSeveral: () -> Unit, importRoute: String?, onNavigate: (String) -> Unit) {
    Column(Modifier.fillMaxWidth()) {
        OutlinedButton(onClick = onEnterSeveral, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) { Text("Enter several readings") }
        if (importRoute != null) TextButton(onClick = { onNavigate(importRoute) }, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
            Text("Import readings from a file")
        } else MutedText(IMPORT_UNAVAILABLE)
    }
}
