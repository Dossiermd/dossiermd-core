package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.labPanelHistory
import com.dossiermd.data.analyteTrendHistory
import com.dossiermd.data.sortTrendPoints
import java.math.BigDecimal
import java.math.RoundingMode
import java.text.NumberFormat
import java.util.Locale

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.saveable.rememberSaveable
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RetainedDataBanner
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.StatusTag
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.AnalyteCatalogEntry
import com.dossiermd.data.LabCatalog
import com.dossiermd.data.ExtractedLabResult
import com.dossiermd.data.LabPanelCreate
import com.dossiermd.data.LabPanelOut
import com.dossiermd.data.LabPanelUpdate
import com.google.gson.GsonBuilder
import com.google.gson.JsonNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import com.dossiermd.data.LabResultIn
import com.dossiermd.data.LabResultOut
import com.dossiermd.data.LabTrendPoint
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

private suspend fun <T> labsOwnedRequest(
    onError: ((Throwable) -> Boolean)?,
    request: suspend () -> T,
): T = try {
    request()
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    onError?.invoke(error)
    throw error
}

private val LocalLabsAuthorizationError =
    compositionLocalOf<((Throwable) -> Boolean)?> { null }

/**
 * Dedicated Lab results screen (mirrors the web LabsPage): the active person's panels —
 * chosen with the header's person-switcher chip, like every person-scoped screen — with
 * panel-type / abnormal-only filters, the per-analyte trend explorer and "Add lab panel"
 * (the trend endpoint is per-person). The panel row,
 * trend section and add dialog here are the canonical lab components, shared with the
 * person screen's Lab results section.
 */
@Composable
fun LabsScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
) {
    key(repo, session.me.id, session.activeFamilyId, canEdit(session), preselectMemberId) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationRetry by remember { mutableStateOf(0) }
    val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
        val rejected = OfflinePolicy.isSessionRejected(error)
        if (rejected) authorizationFailure = error to System.currentTimeMillis()
        rejected
    }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn("Lab results", eyebrow = "Records") {
            ListReadError(
                "Could not load lab results",
                "Access to these lab results was rejected. Retry before showing protected health data again.",
                rejection.first,
                rejection.second,
            ) {
                authorizationFailure = null
                authorizationRetry++
            }
        }
    } else key(authorizationRetry) {
    CompositionLocalProvider(LocalLabsAuthorizationError provides rejectIfUnauthorized) {
    val understand = rememberRecordExplanation(repo, session)
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    val membersState = featureScopedRead(session, listOf("labs"),
        identity = listOf(repo, session.me.id, fid, "labs-members"),
        refresh = MembersRefresh.version,
    ) { labsOwnedRequest(rejectIfUnauthorized) { repo.api.members(fid) } }
    val catalogState = featureScopedRead(session, listOf("labs"),
        identity = listOf(repo, session.me.id, fid, "lab-catalog"),
        refresh = null,
    ) { labsOwnedRequest(rejectIfUnauthorized) { repo.api.labCatalog(fid) } }
    val memberList = membersState.data.orEmpty()

    // The person comes from the header's switcher (ActivePerson), as on every person-scoped
    // screen; a deep-link arg wins. Twin: web LabsPage's `useMemberRoute`.
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: memberList.firstOrNull()?.id
    if (memberId == null) {
        ScreenColumn("Lab results", eyebrow = "Records") {
            when {
                membersState.error != null -> ListReadError(
                    "Could not load lab results",
                    "Lab results cannot be shown until the people in this household can be read.",
                    membersState.error,
                    membersState.attemptedAt,
                ) { MembersRefresh.bump() }
                membersState.data == null -> ListReadLoading("Loading people")
                else -> MutedText("Add a person first.")
            }
        }
    } else key(repo, session.me.id, fid, memberId, editable) {
    var panelType by remember { mutableStateOf("") }
    var abnormalOnly by remember { mutableStateOf(false) }
    var refresh by remember { mutableStateOf(0) }
    val panelsState = featureScopedRead(session, listOf("labs"),
        identity = listOf(repo, session.me.id, fid, memberId, "lab-panels"),
        refresh = refresh,
        retainOnRefreshFailure = true,
    ) { labsOwnedRequest(rejectIfUnauthorized) { repo.api.labPanelHistory(fid, memberId) } }
    // Every page read so far, plus "Load more".
    val panelHistory = rememberHistoryContinuation(panelsState.data, { it.id }) { cursor ->
        labsOwnedRequest(rejectIfUnauthorized) { repo.api.labPanelHistory(fid, memberId, cursor = cursor) }
    }
    val scope = rememberCoroutineScope()
    var addOpen by remember { mutableStateOf(false) }
    ConsumeQuickAdd("lab") { resolve ->
        if (editable) { addOpen = true; resolve(QuickAddResolution.Opened) } else resolve(QuickAddResolution.Declined)
    }
    var editPanel by remember { mutableStateOf<LabPanelOut?>(null) }
    var confirmDelete by remember { mutableStateOf<LabPanelOut?>(null) }
    var selectedPanelId by rememberSaveable(repo, session.me.id, fid, memberId, editable, authorizationRetry) {
        mutableStateOf<String?>(null)
    }
    var mutationBusy by remember { mutableStateOf(false) }
    var mutationError by remember { mutableStateOf<String?>(null) }
    var deletedPanelIds by remember { mutableStateOf(emptySet<String>()) }
    val twoPane = isTwoPane()

    // Once deletion is confirmed by the server, its row must not flash back during refetch.
    val panels = panelHistory.items?.filterNot { it.id in deletedPanelIds }

    val cat = catalogState.data
    fun panelTypeLabel(key: String): String =
        cat?.panels?.firstOrNull { it.key == key }?.label
            ?: key.replace('_', ' ').replaceFirstChar { it.uppercase() }

    val selectedPanel = panels?.find { it.id == selectedPanelId }
    val list: @Composable () -> Unit = { ScreenColumn(
        "Lab results",
        eyebrow = "Records",
        onRefresh = { refresh++ },
        refreshing = panelsState.loading && panelsState.data != null,
    ) {
        if (editable) {
            Button(onClick = { mutationError = null; addOpen = true }, modifier = Modifier.fillMaxWidth()) {
                Text("Add lab panel")
            }
        }

        when {
            panelsState.data == null && panelsState.loading -> ListReadLoading("Loading lab results")
            panelsState.data == null && panelsState.error != null -> ListReadError(
                "Could not load lab results",
                "The server did not answer. Nothing has been lost — this screen only reads, so your record is untouched.",
                panelsState.error,
                panelsState.attemptedAt,
            ) { refresh++ }
            panels != null -> {
                if (panelsState.error != null && panelsState.succeededAt != null) {
                    RetainedDataBanner(
                        "Showing results from",
                        "The refresh failed, so this may be out of date.",
                        panelsState.succeededAt,
                    ) { refresh++ }
                }
                ListState(
                    Result.success(panels),
                    empty = "No test results yet for this person.",
                ) { list ->
            val observed = list.map { it.panel_type }.distinct()
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
                itemVerticalAlignment = Alignment.CenterVertically,
            ) {
                if (observed.size > 1) {
                    ChoiceMenu("Panel type", listOf("" to "All panel types") + observed.map { it to panelTypeLabel(it) }, panelType) {
                        panelType = it
                        selectedPanelId = null
                    }
                }
                FilterChip(
                    selected = abnormalOnly,
                    onClick = {
                        abnormalOnly = !abnormalOnly
                        selectedPanelId = null
                    },
                    label = { Text("Abnormal only") },
                )
            }

            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                val shown = list
                    .filter { panelType.isBlank() || it.panel_type == panelType }
                    .filter { p -> !abnormalOnly || p.results.any { isAbnormalFlag(it.flag) } }
                    .sortedByDescending { it.collected_on }
                if (shown.isEmpty()) {
                    MutedText("No panels match these filters.")
                } else {
                    RecordListBody(listOf(RecordSection("Panels", shown.map { p ->
                        RecordRow(p.panel_name, listOfNotNull(fmtDate(p.collected_on), p.lab_name).joinToString(" · "), RowTrail.Chevron,
                            onClick = { selectedPanelId = p.id },
                            selected = if (twoPane) selectedPanelId == p.id else null)
                    })))
                }
                HistoryContinuation(panelHistory)
                // Per-analyte trend across the selected person's panels.
                if (list.any { it.results.isNotEmpty() }) SectionCard {
                    LabTrendSection(
                        repo = repo,
                        familyId = fid,
                        memberId = memberId,
                        panels = list,
                        catalog = cat,
                        refresh = refresh,
                        onAuthorizationError = rejectIfUnauthorized,
                        session = session,
                    )
                }
                MedicalDisclaimer(LAB_DISCLAIMER)
            }
        }
            }
        }
    } }

    val detail: @Composable () -> Unit = {
        if (selectedPanel == null) {
            CentredState { Text("Select a lab panel", style = MaterialTheme.typography.headlineSmall) }
        } else {
            // The redesigned list row only opens this detail, so the "Understand this record"
            // entry point (the LabPanelRow action) rides the detail header's `below`
            // slot, after whatever the shell already put there.
            val shellBelow = com.dossiermd.ui.design.LocalScreenBelow.current
            val onUnderstand = understand?.let {
                { it(com.dossiermd.data.SourceRef(selectedPanel.id, com.dossiermd.data.SourceKind.lab_panel)) }
            }
            val below: (@Composable androidx.compose.foundation.layout.ColumnScope.() -> Unit)? =
                if (onUnderstand == null) shellBelow else ({ shellBelow?.invoke(this); UnderstandRecordAction(onUnderstand) })
            CompositionLocalProvider(com.dossiermd.ui.design.LocalScreenBelow provides below) {
                LabPanelDetail(
                    repo, fid, selectedPanel, panels.orEmpty(), cat,
                    memberList.find { it.id == selectedPanel.member_id }?.display_name,
                    onBack = { selectedPanelId = null },
                    onDelete = if (editable) ({ mutationError = null; confirmDelete = selectedPanel }) else null,
                    onEdit = if (editable) ({ mutationError = null; editPanel = selectedPanel }) else null,
                    embedded = twoPane,
                    session = session,
                )
            }
        }
    }
    when {
        twoPane -> ListDetailLayout(list = list, detail = detail)
        selectedPanel != null -> detail()
        else -> list()
    }

    run {
        PersistedLabPanelDialog(repo, fid, memberId, cat,
            visible = addOpen,
            onDismiss = { addOpen = false },
            onFailure = { rejectIfUnauthorized(it) },
            onSaved = { addOpen = false; refresh++ },
            session = session,
        )
    }

    // The editor hydrates once, so wait for the catalogue before opening it.
    editPanel?.takeIf { cat != null }?.let { p ->
        PersistedLabPanelDialog(repo, fid, p.member_id, cat, panel = p,
            onDismiss = { editPanel = null },
            onFailure = { rejectIfUnauthorized(it) },
            onSaved = { editPanel = null; refresh++ },
            session = session,
        )
    }

    confirmDelete?.let { p ->
        ConfirmDialog(
            title = "Delete “${p.panel_name}”?",
            body = "This removes the panel and all its results. This can't be undone.",
            confirmLabel = "Delete",
            destructive = true,
            busy = mutationBusy,
            error = mutationError,
            onDismiss = { if (!mutationBusy) { confirmDelete = null; mutationError = null } },
            onConfirm = {
                if (!mutationBusy) scope.launch {
                    mutationBusy = true
                    mutationError = null
                    try {
                        repo.api.deleteLabPanel(fid, p.id)
                        deletedPanelIds = deletedPanelIds + p.id
                        confirmDelete = null
                        selectedPanelId = null
                        refresh++
                    } catch (cancelled: CancellationException) { throw cancelled }
                    catch (error: Exception) {
                        if (!rejectIfUnauthorized(error)) mutationError = "Could not delete this panel. Try again."
                    }
                    finally { mutationBusy = false }
                }
            },
        )
    }
    }
    }
    }
    }
}

// --- shared lab components (canonical home; also used by the person screen) ----

/** Abnormal = anything the server flagged other than normal/indeterminate (web `isAbnormal` twin). */
fun isAbnormalFlag(flag: String): Boolean = flag != "normal" && flag != "indeterminate"

@Composable
fun LabPanelRow(
    panel: LabPanelOut,
    catalog: LabCatalog? = null,
    memberName: String? = null,
    onEdit: (() -> Unit)? = null,
    onDelete: (() -> Unit)? = null,
    onUnderstand: (() -> Unit)? = null,
) {
    val labelOf = analyteLabeler(catalog)
    val abnormal = panel.results.count { isAbnormalFlag(it.flag) }
    val largeText = LocalDensity.current.fontScale >= 1.5f
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text(panel.panel_name, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                if (panel.fasting) MutedText("Fasting")
            }
            if (onEdit != null) {
                IconButton(onClick = onEdit) {
                    Icon(Icons.Outlined.Edit, contentDescription = "Edit panel")
                }
            }
            if (onDelete != null) {
                IconButton(onClick = onDelete) {
                    Icon(Icons.Outlined.Delete, contentDescription = "Remove panel")
                }
            }
        }
        MutedText(
            listOfNotNull(
                memberName,
                panel.collected_on,
                panel.lab_name,
                if (abnormal > 0) "$abnormal abnormal" else null,
            ).joinToString(" · "),
        )
        panel.results.forEach { res ->
            // Render what the SERVER resolved. The clients do not re-derive a stored flag:
            // the server holds the user-override channel (the report's own flag), so a
            // second definition here could only ever disagree with it.
            val valueText = labValueText(res)
            val flagTone = labFlagTone(res.flag)
            if (largeText) {
                Column(
                    Modifier.fillMaxWidth().padding(top = 6.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    Text(labelOf(res.analyte), style = MaterialTheme.typography.bodyMedium)
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            valueText,
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = if (res.flag == "normal") FontWeight.Normal else FontWeight.SemiBold,
                        )
                        if (flagTone != null) {
                            StatusTag(flagLabel(res.flag), flagTone)
                        }
                    }
                }
            } else {
                Row(
                    Modifier.fillMaxWidth().padding(top = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        labelOf(res.analyte),
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        valueText,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = if (res.flag == "normal") FontWeight.Normal else FontWeight.SemiBold,
                    )
                    if (flagTone != null) {
                        StatusTag(flagLabel(res.flag), flagTone)
                    }
                }
            }
        }
        UnderstandRecordAction(onUnderstand)
        panel.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

/** A custom analyte has no catalog entry, so its key IS its label — but a raw slug
 *  (`hep_c_ab`) must never reach the screen or an accessible name. TWIN: web
 *  `humanizeAnalyte` in `web/src/lib/labs.ts`. */
fun humanizeAnalyte(key: String): String =
    key.replace('_', ' ').replaceFirstChar { it.uppercase() }

/** Map an analyte key to its friendly catalog label (else humanise the key). */
private fun analyteLabeler(catalog: LabCatalog?): (String) -> String {
    val byKey = catalog?.analytes?.associateBy({ it.key }, { it.label }) ?: emptyMap()
    return { key -> byKey[key] ?: humanizeAnalyte(key) }
}

private fun labValueText(res: LabResultOut): String {
    val v = labResultNumber(res)
    val unit = res.unit?.let { " $it" } ?: ""
    return "$v$unit"
}

/** The tag's tone, or null for a result that needs no tag. TWIN: iOS LabsScreen.swift `labFlagTone`. */
private fun labFlagTone(flag: String): Tone? = when (flag) {
    "critical", "critical_low", "critical_high" -> Tone.CLAY
    "high", "low", "abnormal" -> Tone.OCHRE
    else -> null
}

// -- Unit conversion (trend charts) ---------------------------------------------------------
//
// TWIN: Python app/services/lab_units.py ↔ web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt
// ↔ iOS Screens/LabsScreen.swift (normaliser / table / canonicalUnit / convertLabValue).
// The factors are clinically critical — keep them byte-identical, never re-derive them.
//
// A trend must never plot two units on one axis: HbA1c recorded as 6.2 % then 42 mmol/mol drew
// a steeply RISING line on an axis labelled "%", when 42 mmol/mol IS 6.0 % — an improvement
// rendered as a sixfold deterioration. Only conversions that actually occur between real lab
// report conventions are listed; an unknown unit is NEVER coerced (the point is excluded and
// the exclusion is stated).

/** One analyte's canonical unit + the converters INTO it, keyed by the other unit. */
private class LabUnitTable(val canonical: String, val from: Map<String, (Double) -> Double>)

/** `divisor` converts the non-canonical unit INTO the canonical one by division. */
private fun mgdl(divisor: Double): (Double) -> Double = { v -> v / divisor }

/** IFCC (mmol/mol) -> DCCT/NGSP (%). */
private val ifccToPercent: (Double) -> Double = { v -> v / 10.929 + 2.15 }

private val LAB_UNIT_CONVERSIONS: Map<String, LabUnitTable> = mapOf(
    "hba1c" to LabUnitTable("%", mapOf("mmol/mol" to ifccToPercent)),
    // Lipids: mg/dL -> mmol/L
    "total_cholesterol" to LabUnitTable("mmol/L", mapOf("mg/dl" to mgdl(38.67))),
    "ldl" to LabUnitTable("mmol/L", mapOf("mg/dl" to mgdl(38.67))),
    "hdl" to LabUnitTable("mmol/L", mapOf("mg/dl" to mgdl(38.67))),
    "triglycerides" to LabUnitTable("mmol/L", mapOf("mg/dl" to mgdl(88.57))),
    "glucose_fasting" to LabUnitTable("mmol/L", mapOf("mg/dl" to mgdl(18.016))),
    "glucose_random" to LabUnitTable("mmol/L", mapOf("mg/dl" to mgdl(18.016))),
    "creatinine" to LabUnitTable("µmol/L", mapOf("mg/dl" to mgdl(1 / 88.4))),
    "bilirubin" to LabUnitTable("µmol/L", mapOf("mg/dl" to mgdl(1 / 17.1))),
    "calcium" to LabUnitTable("mmol/L", mapOf("mg/dl" to mgdl(4.0))),
    "hemoglobin" to LabUnitTable("g/L", mapOf("g/dl" to mgdl(0.1))),
)

/** Lookup only: Unicode whitespace and recognised micro prefixes, never dimensions or U/L. */
fun normaliseLabUnit(unit: String?): String = (unit ?: "").lowercase(Locale.ROOT)
    .filterNot { it.isWhitespace() || Character.isSpaceChar(it) || it == '\u0085' || it == '\ufeff' }
    .replace('μ', 'µ')
    .replace(Regex("(^|/)u(?=(?:mol|g|iu|l)(?:$|[/·^]))"), "$1µ")

/** The unit an analyte's trend should be plotted in — the catalog's canonical unit when we
 *  know how to convert into it, else whichever unit the series already agrees on. */
fun canonicalUnit(analyte: String, units: List<String?>): String? {
    LAB_UNIT_CONVERSIONS[analyte]?.let { return it.canonical }
    val present = units.map { normaliseLabUnit(it) }.filter { it.isNotEmpty() }.distinct()
    return if (present.size == 1) units.firstOrNull { normaliseLabUnit(it) == present[0] } else null
}

data class LabTrendSeries(
    val unit: String?,
    val newest: LabTrendPoint?,
    val points: List<Pair<LabTrendPoint, Double>>,
    val converted: Int,
    val excluded: Int,
)

/** TWIN: web/src/lib/labs.ts ↔ iOS Screens/LabsScreen.swift.
 *  Order by date, plain-text panel ID, then input analyte position (sort a copy).
 *  Without a conversion table the newest numeric unit wins;
 *  even a unitless axis must exclude points carrying another unit. */
fun labTrendSeries(analyte: String, series: List<LabTrendPoint>): LabTrendSeries {
    val numeric = series.withIndex().filter { it.value.value != null }
        .sortedWith(compareBy({ it.value.collected_on }, { it.value.panel_id }, { it.index }))
        .map { it.value }
    val newest = numeric.lastOrNull()
    val newestUnit = newest?.unit
    val unit = canonicalUnit(analyte, emptyList()) ?: newestUnit?.takeIf { normaliseLabUnit(it).isNotEmpty() }
    val points = mutableListOf<Pair<LabTrendPoint, Double>>()
    var converted = 0
    var excluded = 0
    for (point in numeric) {
        val value = if (normaliseLabUnit(unit).isEmpty() && normaliseLabUnit(point.unit).isNotEmpty()) null
            else convertLabValue(analyte, point.value!!, point.unit, unit)
        if (value == null) { excluded++; continue }
        if (value != point.value) converted++
        points.add(point to value)
    }
    return LabTrendSeries(unit, newest, points, converted, excluded)
}

/** Convert one value into `target`. `null` = we don't know how, so the caller must EXCLUDE the
 *  point rather than plot a number in the wrong unit. */
fun convertLabValue(analyte: String, value: Double, from: String?, target: String?): Double? {
    val f = normaliseLabUnit(from)
    val t = normaliseLabUnit(target)
    if (t.isEmpty() || f == t) return value
    if (f.isEmpty()) return null // unit-less point in a united series — can't vouch for it
    val table = LAB_UNIT_CONVERSIONS[analyte] ?: return null
    if (normaliseLabUnit(table.canonical) != t) return null
    return table.from.entries.firstOrNull { normaliseLabUnit(it.key) == f }?.value?.invoke(value)
}

// TWIN: Python app/services/lab_units.py (conversion only) ↔ web/src/lib/labs.ts
// ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift. The backend never rounds.
/** Presentation only; unknown analytes/units retain precision after clearing binary noise. */
fun formatLabValue(
    analyte: String,
    value: Double?,
    unit: String?,
    locale: String = Locale.getDefault().toLanguageTag(),
): String {
    if (value == null || !value.isFinite()) return "—"
    val token = normaliseLabUnit(unit)
    val table = LAB_UNIT_CONVERSIONS[analyte]
    val recognised = table != null && (normaliseLabUnit(table.canonical) == token ||
        table.from.keys.any { normaliseLabUnit(it) == token })
    val fixed = recognised && analyte == "hba1c"
    val decimals = if (fixed) { if (token == "%") 1 else 0 } else if (recognised) 2 else 10
    val rounded = BigDecimal.valueOf(value).setScale(decimals, RoundingMode.HALF_UP).stripTrailingZeros()
    val numberLocale = try {
        Locale.Builder().setLanguageTag(locale).build()
    } catch (_: java.util.IllformedLocaleException) {
        Locale.UK
    }
    return NumberFormat.getNumberInstance(numberLocale).apply {
        isGroupingUsed = false
        minimumFractionDigits = if (fixed) decimals else 0
        maximumFractionDigits = decimals
        roundingMode = RoundingMode.HALF_UP
    }.format(if (rounded.signum() == 0) BigDecimal.ZERO else rounded)
}

/** A catalogue range stated in [unit], as (low, high), or null when it cannot be stated there: the
 *  unit is blank, or neither side converts. Each side converts only the way [convertLabValue]
 *  does; a side that doesn't is null. The review seed feeds it to [seedRange], and a row whose
 *  range is still suggested re-derives it through this on every unit change (`LabRow.withUnit`).
 *  TWIN: web/src/lib/labs.ts ↔ iOS Screens/LabsScreen.swift `suggestedRangeIn`; vectors
 *  `suggested_range_in` in tests/fixtures/lab_reference_ranges_v1.json. */
fun suggestedRangeIn(
    analyte: String,
    catalogLow: Double?,
    catalogHigh: Double?,
    catalogUnit: String?,
    unit: String?,
): Pair<Double?, Double?>? {
    if (normaliseLabUnit(unit).isEmpty()) return null
    val low = catalogLow?.let { convertLabValue(analyte, it, catalogUnit, unit) }
    val high = catalogHigh?.let { convertLabValue(analyte, it, catalogUnit, unit) }
    return if (low == null && high == null) null else low to high
}

/** States what the chart did to the numbers, or null when it did nothing. Silent conversion is
 *  how the mixed-unit bug hid for so long, so both the conversion AND any excluded point are
 *  said out loud. TWIN: Python app/services/lab_units.py (conversion only) ↔ web/src/lib/labs.ts
 *  ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift (client note copy). */
fun unitNote(converted: Int, excluded: Int, unit: String?): String? {
    if (converted == 0 && excluded == 0) return null
    val parts = buildList {
        if (converted > 0) {
            add("$converted result${if (converted == 1) "" else "s"} converted to ${unit ?: ""}")
        }
        if (excluded > 0) {
            val verb = if (excluded == 1) "is" else "are"
            add("$excluded result${if (excluded == 1) "" else "s"} in another unit $verb not shown")
        }
    }
    return parts.joinToString(" · ") + "."
}

// ── Each result with its own range on the trend ──────────────────────────────────────────────
//
// A trend used to
// shade the NEWEST result's range across every result, so one lab's range judged another lab's
// results. Now a shared band is drawn only when every plotted result carries the same range;
// otherwise each result is drawn with its own.
// TWIN: web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift
// (`LabPointRange`, `labTrendPointRanges`, `labTrendRanges` and the copy below); vectors
// `trend_ranges` and strings `copy` in tests/fixtures/lab_reference_ranges_v1.json.

const val RANGES_DIFFER_NOTE =
    "These results have different reference ranges, so each one is shown with its own."
/** Appended to the chart's text alternative whenever a per-result range is drawn, and shown as
 *  the visible caption when per-result ranges do not differ (no other note explains them). */
const val PER_POINT_RANGES_SPOKEN = "Each result is shown with its own reference range."
const val REFERENCE_BAND_LABEL = "reference range"
/** A shared band built from our suggestion is never captioned as the report's range. */
const val SUGGESTED_BAND_LABEL = "suggested range"
const val SOME_SUGGESTED_NOTE = "These include suggested ranges, which were not printed on a report."

/** One plotted result's range in the axis unit. `suggested` = the result's `ref_source` is
 *  `"suggested"`; a missing source (an older result) is not. */
data class LabPointRange(val low: Double?, val high: Double?, val suggested: Boolean)

/** What a trend draws: one `band` when every plotted result shares one two-sided range, else
 *  `perPoint` (each result's own bounds, or null for a result without a range, in plot order).
 *  `differ` = two plotted results disagree; `suggested` = a result with a range is suggested. */
data class LabTrendRanges(
    val band: Pair<Double, Double>?,
    val perPoint: List<Pair<Double?, Double?>?>?,
    val differ: Boolean,
    val suggested: Boolean,
)

/** Each PLOTTED point's own range, converted into the plot unit exactly like its value. A bound
 *  that cannot be converted — or one carrying a unit on a unitless axis — is null, so it draws
 *  nothing rather than a range in the wrong unit. */
fun labTrendPointRanges(analyte: String, plot: LabTrendSeries): List<LabPointRange> {
    val axisless = normaliseLabUnit(plot.unit).isEmpty()
    return plot.points.map { (point, _) ->
        fun bound(v: Double?): Double? =
            if (v == null || (axisless && normaliseLabUnit(point.unit).isNotEmpty())) null
            else convertLabValue(analyte, v, point.unit, plot.unit)
        LabPointRange(bound(point.ref_low), bound(point.ref_high), point.ref_source == "suggested")
    }
}

/** Conversion noise is not a different range. */
private fun sameBound(a: Double?, b: Double?): Boolean {
    if (a == null || b == null) return a == null && b == null
    return kotlin.math.abs(a - b) <= 1e-9 * maxOf(1.0, kotlin.math.abs(a), kotlin.math.abs(b))
}

private fun LabPointRange.hasBound() = low != null || high != null

/** A range's identity is (low, high, suggested): a suggested range is never "the same" as a
 *  printed or typed one, even with the same numbers. A point without a range has no source. */
private fun sameRange(a: LabPointRange, b: LabPointRange): Boolean =
    sameBound(a.low, b.low) && sameBound(a.high, b.high) &&
        (a.hasBound() && a.suggested) == (b.hasBound() && b.suggested)

fun labTrendRanges(ranges: List<LabPointRange>): LabTrendRanges {
    if (ranges.none { it.hasBound() }) return LabTrendRanges(null, null, differ = false, suggested = false)
    val suggested = ranges.any { it.hasBound() && it.suggested }
    val first = ranges.first()
    val differ = ranges.any { !sameRange(it, first) }
    if (!differ && first.low != null && first.high != null) {
        return LabTrendRanges(first.low to first.high, null, differ, suggested)
    }
    return LabTrendRanges(null, ranges.map { r -> if (r.hasBound()) r.low to r.high else null }, differ, suggested)
}

/** One analyte trend as the shared chart receives it: the plotted points (value over time, keyed
 *  by the RESULT id — one panel can hold the analyte twice on one date, so the panel id cannot
 *  tell two results apart), what the trend draws, and each point's own range keyed by that SAME
 *  id (empty when one band is drawn). TWIN: iOS `labTrendChart`, web `LabTrendBox`. */
internal data class LabTrendChart(
    val points: List<MeasurementOut>,
    val ranges: LabTrendRanges,
    val pointRanges: Map<String, LabPointRange>,
)

internal fun labTrendChart(analyte: String, memberId: String, plot: LabTrendSeries): LabTrendChart {
    val points = plot.points.map { (p, v) ->
        MeasurementOut(
            id = p.id,
            member_id = memberId,
            metric_type = analyte,
            unit = plot.unit,
            measured_at = civilNoonIso(p.collected_on),
            value = v,
        )
    }
    val pointRanges = labTrendPointRanges(analyte, plot)
    val ranges = labTrendRanges(pointRanges)
    return LabTrendChart(
        points,
        ranges,
        if (ranges.perPoint == null) emptyMap() else points.zip(pointRanges).associate { (m, r) -> m.id to r },
    )
}

/** Per-analyte trend across panels: an analyte picker (the analytes actually present
 *  in this person's panels) + a line chart, reusing the shared MeasurementChart. */
@Composable
fun LabTrendSection(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    panels: List<LabPanelOut>,
    catalog: LabCatalog?,
    // When set (condition hub), restrict the analyte chips to this condition's relevant ones.
    restrictTo: List<String>? = null,
    // The parent screen's reload counter — folded into the trend fetch so adding/deleting a
    // panel (which bumps it) re-runs the analyte trend, not just the panel list + chips.
    refresh: Int = 0,
    onAuthorizationError: ((Throwable) -> Boolean)? = LocalLabsAuthorizationError.current,
    session: Session,
) {
    val labelOf = analyteLabeler(catalog)
    val present = remember(panels, restrictTo) {
        panels.flatMap { p -> p.results.map { it.analyte } }.distinct()
            .let { keys -> if (restrictTo == null) keys else keys.filter { it in restrictTo } }
    }
    if (present.isEmpty()) return
    var selected by remember(present) { mutableStateOf(present.first()) }
    val active = if (present.contains(selected)) selected else present.first()
    // Lab tests are often months apart, so the trend starts on every result. TWIN: web, iOS.
    var range by remember { mutableStateOf(TimeRangeSel("all")) }
    var retry by remember(memberId, active) { mutableStateOf(0) }
    val trendWindow by featureLoad(session, listOf("labs"), Triple(familyId, memberId to active, "$refresh-$retry")) {
        labsOwnedRequest(onAuthorizationError) { repo.api.analyteTrendHistory(familyId, memberId, active) }
    }
    // Older results load on request; the merged points are re-sorted oldest → newest.
    val trendHistory = rememberHistoryContinuation(trendWindow?.getOrNull(), { it.id }) { cursor ->
        labsOwnedRequest(onAuthorizationError) { repo.api.analyteTrendHistory(familyId, memberId, active, cursor = cursor) }
    }
    val trend = trendWindow?.map { sortTrendPoints(trendHistory.items ?: it.items) }

    Column(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        MutedText("Trend")
        // Adapt the analyte's points into the shape MeasurementChart renders (value over time).
        // A series may span units — a lab switching HbA1c from % (DCCT) to mmol/mol (IFCC) is the
        // common real case — so normalise into ONE canonical unit, name it on the axis, and
        // EXCLUDE (never coerce) a point we can't convert, saying so underneath.
        // Read-safe: the trend card shows its own read state.
        val series = trend?.getOrNull().orEmpty()
            .filter { it.value != null }
        val plot = labTrendSeries(active, series)
        val plotUnit = plot.unit
        // Each plotted result's OWN range, converted alongside its value (a range left in the
        // source unit is worse than none). One shared range is a band; otherwise each result is
        // drawn with its own, so one report's range never judges another report's result.
        // Ranges are keyed by the same result id the chart point carries.
        val chart = labTrendChart(active, memberId, plot)
        val points = chart.points
        val ranges = chart.ranges
        val chartShown = trend?.isSuccess == true && points.size >= 2
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            ChoiceMenu("Result", present.map { it to labelOf(it) }, active) { selected = it }
            if (chartShown) RangeMenu(range, onChange = { range = it })
        }
        if (trend == null) {
            MutedText("Loading trend…")
        } else if (trend?.isFailure == true) {
            MutedText("Could not load this trend.")
            TextButton(onClick = { retry++ }) { Text("Try again") }
        } else if (points.size < 2) {
            MutedText("Add another ${labelOf(active)} result to see a trend.")
        } else {
            MeasurementChart(
                points,
                range = range,
                trendCaption = true,
                formatValue = { formatLabValue(active, it, plotUnit) },
                refLow = ranges.band?.first,
                refHigh = ranges.band?.second,
                refLabel = if (ranges.suggested) SUGGESTED_BAND_LABEL else REFERENCE_BAND_LABEL,
                pointRanges = chart.pointRanges,
                dateOnly = true,
                yLabel = if (plotUnit != null) "${labelOf(active)} ($plotUnit)" else labelOf(active),
            )
        }
        unitNote(plot.converted, plot.excluded, plotUnit)?.let { MutedText(it) }
        // Whiskers always carry a caption: why they differ, or (one shared one-sided range) simply
        // what they are. TWIN: web LabTrendBox / iOS LabTrendSection.
        if (chartShown && ranges.perPoint != null) {
            MutedText(if (ranges.differ) RANGES_DIFFER_NOTE else PER_POINT_RANGES_SPOKEN)
            if (ranges.suggested) MutedText(SOME_SUGGESTED_NOTE)
        }
        HistoryContinuation(trendHistory)
    }
}

// --- add lab panel (write) -------------------------------------------------

/** One editable analyte row in the add-panel form. */
private data class LabRow(
    val key: String,
    val label: String,
    /** A "text" row is a qualitative result — Positive/Negative/REACTIVE — which has no number
     *  and is compared to an expected TEXT rather than a numeric range. */
    val kind: String = "number",
    /** The numeric value as typed, or (for a text row) the text result itself. */
    val value: String = "",
    val unit: String = "",
    val refLow: String = "",
    val refHigh: String = "",
    val refText: String = "",
    /** Carried purely so editing round-trips it: there is no notes input on a row, and a save
     *  replaces the panel's results wholesale, so a field not held here is deleted. */
    val notes: String = "",
    val loinc: String? = null,
    val custom: Boolean = false,
    /** For a CUSTOM row loaded from an existing panel: the analyte key it came in with. The row
     *  displays a humanised version of that key, and humanise->slug is not the identity for every
     *  key the API accepts (`a__b` shows as "A  b" and would re-slug to `a_b`), so re-deriving the
     *  key on save could rename the analyte — forking its trend — without the user touching it. */
    val originalAnalyte: String = "",
    /** Where the range came from ("report" | "user" | "suggested"), or null — never inferred for an
     *  old result. Any edit to a range field makes it "user". TWIN: web AddLabPanelDialog row state. */
    val refSource: String? = null,
    /** The "Flag on the report" choice; null = Not marked. Sent as `flag`. */
    val reportFlag: String? = null,
    /** A review row only: the report prints a range or flag the parser couldn't read. */
    val rangeUnread: Boolean = false,
) {
    /** A number row has a range when either bound parses; a text row when it has an expected text. */
    fun hasRange(parse: (String) -> Double?): Boolean =
        if (kind == "text") refText.isNotBlank() else parse(refLow) != null || parse(refHigh) != null

    /** A typed range is the person's own; an edit that changes nothing keeps the source. */
    fun withRange(low: String = refLow, high: String = refHigh, text: String = refText): LabRow =
        if (low == refLow && high == refHigh && text == refText) this
        else copy(refLow = low, refHigh = high, refText = text, refSource = "user", rangeUnread = false)

    /** A suggestion holds only in a unit it can be stated in: while the range is still ours, a unit
     *  edit re-derives it from the row's catalogue entry ([suggestedRangeIn]); in a unit it can't be
     *  stated in, its bounds are blanked but the row stays suggested — it is sent as no range (the
     *  source goes out only with a range, [hasRange]), and returning to a unit it can be stated in
     *  restores it. A printed or typed range is the person's and stays as entered.
     *  TWIN: web AddLabPanelDialog `withUnit` ↔ iOS LabRow.withUnit. */
    fun withUnit(unit: String, known: AnalyteCatalogEntry?): LabRow {
        if (refSource != "suggested" || kind == "text") return copy(unit = unit)
        val range = known?.let { suggestedRangeIn(key, it.ref_low, it.ref_high, it.unit, unit) }
        return copy(
            unit = unit,
            refLow = range?.first?.let { formatDecimalInput(it) } ?: "",
            refHigh = range?.second?.let { formatDecimalInput(it) } ?: "",
        )
    }
}

internal fun slugAnalyte(s: String): String =
    s.trim().lowercase().replace(Regex("[^a-z0-9]+"), "_").trim('_')

// -- Flag derivation ------------------------------------------------------------------------
//
// TWIN: `web/src/lib/labs.ts` (autoFlag / computeQualitativeFlag / rowFlag) ↔ iOS
// `Screens/LabsScreen.swift` and `app/services/lab.py`. Keep the token set and the ordering
// byte-identical. Shared vectors: tests/fixtures/lab_reference_ranges_v1.json (`row_flag`).
//
// These exist ONLY for the live preview while the user types, before anything is saved. A
// STORED flag is never re-derived on a client: the server resolves it on read (it holds the
// user-override channel — the report's own flag) and every surface renders that.

/** Tokens a qualitative reference uses to mean "nothing found". */
private val QUALITATIVE_NEGATIVE = setOf(
    "negative", "non reactive", "nonreactive", "not reactive", "not detected",
    "none detected", "no growth", "absent", "nil", "none", "normal",
)

private fun normQualitative(s: String): String =
    s.lowercase().replace(Regex("[^a-z0-9]+"), " ").trim()

/** After normalisation "<0.5" reads "0 5" -- a numeric pair belongs in value/ref_low/ref_high. */
private val NUMERIC_RE = Regex("^\\d+( \\d+)*$")

/** Flag a text result against a text reference. A REACTIVE serology against "Non-reactive" has
 *  no numeric value at all, so it must never fall through to `normal`; anything not safely
 *  decidable is `indeterminate`. */
fun computeQualitativeFlag(valueText: String?, refText: String?): String {
    if (valueText.isNullOrBlank() || refText.isNullOrBlank()) return "indeterminate"
    val v = normQualitative(valueText)
    val r = normQualitative(refText)
    if (v.isEmpty() || r.isEmpty()) return "indeterminate"
    if (NUMERIC_RE.matches(v) || NUMERIC_RE.matches(r)) return "indeterminate"
    if (v == r) return "normal"
    if (r in QUALITATIVE_NEGATIVE) return if (v in QUALITATIVE_NEGATIVE) "normal" else "abnormal"
    return "indeterminate"
}

/** The flag a result carries when the report gave none: the value against THIS result's own range
 *  (No catalogue thresholds, so it never says critical). No range, no verdict. */
fun autoFlag(
    value: Double?,
    refLow: Double?,
    refHigh: Double?,
    valueText: String? = null,
    refText: String? = null,
): String {
    if (value == null) return computeQualitativeFlag(valueText, refText)
    return when {
        refLow == null && refHigh == null -> "indeterminate"
        refLow != null && value < refLow -> "low"
        refHigh != null && value > refHigh -> "high"
        else -> "normal"
    }
}

/** The flag a row shows: the report's own when recorded, else the range comparison. */
fun rowFlag(
    reportFlag: String?,
    value: Double?,
    refLow: Double?,
    refHigh: Double?,
    valueText: String?,
    refText: String?,
): String = reportFlag ?: autoFlag(value, refLow, refHigh, valueText, refText)

// -- Reference-range sources and the report's own flag ------------
//
// TWIN: web/src/lib/labs.ts ↔ iOS Screens/LabsScreen.swift. Strings are byte-identical to the
// `copy` block of tests/fixtures/lab_reference_ranges_v1.json.

const val SUGGESTED_SUFFIX = " (suggested)"
const val REPORT_FLAG_LABEL = "Flag on the report"
const val REPORT_FLAG_NOT_MARKED = "Not marked"
/** Under an empty collection date: a report's date we don't know is never filled with today. */
const val COLLECTION_DATE_NEEDED = "Add the date these results were collected."

const val LAB_DIALOG_INTRO =
    "Pick a panel to pre-fill analytes and units with suggested reference ranges. Change each range to match the report."
/** The one lab disclaimer, under every list of lab results (Labs, the person page, panel detail). */
const val LAB_DISCLAIMER =
    "Flags compare each value with the reference range recorded for that result, or repeat the flag the report gives. " +
        "They are not a diagnosis, and your clinician's reading takes precedence."

/** The report-flag choices after a leading "Not marked" (= null), labelled by [flagLabel]. */
val REPORT_FLAG_OPTIONS: List<String> = listOf("low", "high", "critical_low", "critical_high", "abnormal")

/** On a review row whose range or flag the parser couldn't read, until the person edits either. */
const val RANGE_UNREAD_NOTE = "We couldn't read this line in full. Check the value, unit, range and flag against the report."

/** " (suggested)" after a suggested range; a report's, a typed or an unknown source shows nothing. */
fun refSourceSuffix(source: String?): String = if (source == "suggested") SUGGESTED_SUFFIX else ""

/** A review seed's source: a printed bound makes it the report's; a catalogue fallback that filled
 *  a bound is suggested; nothing filled has no source. */
fun seedRefSource(printedLow: Double?, printedHigh: Double?, filledLow: Double?, filledHigh: Double?): String? = when {
    printedLow != null || printedHigh != null -> "report"
    filledLow != null || filledHigh != null -> "suggested"
    else -> null
}

/** A reviewed result's range and its source. */
data class SeedRange(val low: Double?, val high: Double?, val source: String?)

/** A parsed report's printed bounds win WHOLE: if either side was printed the other stays empty
 *  (an ALT printed "< 41" must not borrow the catalogue's 7 and save as 7–41 "from the report").
 *  Only when nothing was printed does the catalogue range — already converted into the report's
 *  unit by the caller — fill both sides, as a suggestion. */
fun seedRange(printedLow: Double?, printedHigh: Double?, catalogLow: Double?, catalogHigh: Double?): SeedRange =
    if (printedLow != null || printedHigh != null) SeedRange(printedLow, printedHigh, "report")
    else SeedRange(catalogLow, catalogHigh, seedRefSource(null, null, catalogLow, catalogHigh))

/** A derived flag as the preview chip shows it (web FLAG_LABEL). */
internal fun flagLabel(flag: String): String = when (flag) {
    "indeterminate" -> "—"
    "critical_low" -> "Critical low"
    "critical_high" -> "Critical high"
    else -> flag.replaceFirstChar { it.uppercase() }
}

/**
 * Record a lab panel — pick a template (pre-fills analyte rows with units + reference
 * ranges), edit/add/remove rows, set fasting/lab/notes. Mirrors the web AddLabPanelDialog;
 * abnormal values preview live. Only rows with a value are sent.
 */
/** Prefill from a lab-report OCR extraction (ParseDocumentScreen) — the dialog opens seeded
 *  with these analytes + the source document link, for review-then-save. TWIN: web LabPanelSeed. */
data class LabPanelSeed(
    val panelType: String,
    val panelName: String?,
    val collectedOn: String?,
    val documentId: String?,
    val results: List<ExtractedLabResult>,
)

// Twins: web AddLabPanelDialog edit body ↔ iOS LabPanelUpdate's clear-set encoder.
// Write the tree as raw JSON: Retrofit's default Gson converter also omits JsonNull members.
internal fun LabPanelUpdate.toBody(clear: Set<String> = emptySet()): RequestBody {
    val body = AppGson.toJsonTree(this).asJsonObject
    for (key in clear) if (!body.has(key)) body.add(key, JsonNull.INSTANCE)
    return GsonBuilder().serializeNulls().create().toJson(body)
        .toRequestBody("application/json; charset=utf-8".toMediaType())
}

@Composable
internal fun AddLabPanelDialog(
    memberId: String,
    catalog: LabCatalog?,
    onDismiss: () -> Unit,
    onSave: (LabPanelCreate) -> Unit,
    seed: LabPanelSeed? = null,
    saving: Boolean = false,
    error: String? = null,
    availabilitySession: com.dossiermd.data.Session? = null,
    /** When set, the dialog EDITS this panel instead of creating one: prefilled from it and
     *  saved through `onUpdate` (PATCH). TWIN: the web dialog's `panel` prop. */
    panel: LabPanelOut? = null,
    onUpdate: ((LabPanelUpdate, Set<String>) -> Unit)? = null,
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
) {
    val analyteMap = remember(catalog) { catalog?.analytes?.associateBy { it.key } ?: emptyMap() }
    val panelTemplates = catalog?.panels.orEmpty()

    fun rowsFor(panelKey: String): List<LabRow> {
        val tmpl = panelTemplates.firstOrNull { it.key == panelKey }
        val keys = tmpl?.analytes.orEmpty()
        if (keys.isEmpty()) return listOf(LabRow(key = "", label = "", custom = true))
        return keys.map { k ->
            val a = analyteMap[k]
            LabRow(
                key = k,
                label = a?.label ?: k,
                unit = a?.unit ?: "",
                refLow = a?.ref_low?.let { formatDecimalInput(it) } ?: "",
                refHigh = a?.ref_high?.let { formatDecimalInput(it) } ?: "",
                loinc = a?.loinc,
                custom = false,
                // The template's range is our suggestion until the person changes it.
                refSource = seedRefSource(null, null, a?.ref_low, a?.ref_high),
            )
        }
    }

    val firstPanel = panelTemplates.firstOrNull { it.key == "lipid" } ?: panelTemplates.firstOrNull()
    var panelType by rememberField(memory, "panelType") { panel?.panel_type ?: seed?.panelType ?: firstPanel?.key ?: "custom" }
    var panelName by rememberField(memory, "panelName") {
        panel?.panel_name
            ?: seed?.panelName
            ?: panelTemplates.firstOrNull { it.key == seed?.panelType }?.label
            ?: firstPanel?.label ?: "Test panel"
    }
    var collectedOn by rememberField(memory, "collectedOn") {
        // A report whose date nobody knows is asked for, never dated today.
        panel?.collected_on ?: if (seed != null) seed.collectedOn.orEmpty() else today()
    }
    var fasting by rememberField(memory, "fasting") { panel?.fasting ?: false }
    // A new panel's "Keep private" shows the unit's "Private by default"; a shown "on" is
    // sent, and an "off" nobody chose is left out so the server applies that same setting.
    // TWIN: web AddLabPanelDialog / iOS AddLabPanelDialog (`privacyTouched`).
    val privacySeed = panel?.exclude_from_processing ?: availabilitySession?.usage?.default_private ?: false
    var keepPrivate by rememberField(memory, "keepPrivate") { privacySeed }
    var privacyTouched by rememberField(memory, "privacyTouched") { false }
    var labName by rememberField(memory, "labName") { panel?.lab_name.orEmpty() }
    var notes by rememberField(memory, "notes") { panel?.notes.orEmpty() }
    val rows by rememberField(memory, "rows") { mutableStateListOf<LabRow>() }
    // Seed once the catalog arrives (rows depend on the templates) — from the edited panel, else
    // from the OCR seed if present. Keyed on the form memory too: a saved create erases its memory and
    // the reopened form starts from a new, empty row list - which must be seeded like a first open
    // (TWIN: iOS resetCreateFields -> seedRows, web AddLabPanelDialog.reset).
    var discards by remember { mutableIntStateOf(0) }
    LaunchedEffect(catalog, memory, discards) {
        if (rows.isNotEmpty()) return@LaunchedEffect
        when {
            // Editing: capture EVERY field of every result, including value_text/ref_text/notes.
            // A save replaces the panel's results wholesale, so a field not read in here is
            // deleted on save — that is exactly how web destroyed qualitative results.
            panel != null -> rows.addAll(
                panel.results.map { r ->
                    val a = analyteMap[r.analyte]
                    val isText = r.value == null && r.value_text != null
                    LabRow(
                        key = if (a != null) r.analyte else "",
                        label = a?.label ?: humanizeAnalyte(r.analyte),
                        kind = if (isText) "text" else "number",
                        value = if (isText) r.value_text.orEmpty() else r.value?.let { formatDecimalInput(it) } ?: "",
                        unit = r.unit.orEmpty(),
                        refLow = r.ref_low?.let { formatDecimalInput(it) } ?: "",
                        refHigh = r.ref_high?.let { formatDecimalInput(it) } ?: "",
                        refText = r.ref_text.orEmpty(),
                        notes = r.notes.orEmpty(),
                        loinc = a?.loinc,
                        custom = a == null,
                        originalAnalyte = r.analyte,
                        // What was recorded comes back as it was: an edit replaces the results.
                        refSource = r.ref_source,
                        reportFlag = r.report_flag?.takeIf { it in REPORT_FLAG_OPTIONS },
                    )
                },
            )
            seed != null && seed.results.isNotEmpty() -> rows.addAll(
                seed.results.map { r ->
                    val a = analyteMap[r.analyte]
                    // Printed bounds win whole; the catalogue (converted) fills only an unprinted range.
                    val reported = r.unit ?: a?.unit
                    // A report range we couldn't read stays blank: ours could call the value normal against it.
                    val suggested = a?.takeUnless { r.range_unread }?.let { suggestedRangeIn(r.analyte, it.ref_low, it.ref_high, it.unit, reported) }
                    val range = seedRange(r.ref_low, r.ref_high, suggested?.first, suggested?.second)
                    // A result printed only as a limit ("< 0.5") stays text, with its printed range
                    // and no suggested one. TWIN: web AddLabPanelDialog ↔ iOS seedRows.
                    if (r.value_text != null) LabRow(
                        key = if (a != null) r.analyte else "",
                        label = a?.label ?: r.analyte_label.ifBlank { r.analyte },
                        kind = "text",
                        value = listOfNotNull(r.value_text, r.unit?.ifBlank { null }).joinToString(" "),
                        refText = r.ref_text.orEmpty(),
                        loinc = a?.loinc,
                        custom = a == null,
                        refSource = "report".takeIf { r.ref_text != null },
                        reportFlag = r.report_flag?.takeIf { it in REPORT_FLAG_OPTIONS },
                        rangeUnread = r.range_unread,
                    ) else LabRow(
                        key = if (a != null) r.analyte else "",
                        label = a?.label ?: r.analyte_label.ifBlank { r.analyte },
                        value = r.value?.let { formatDecimalInput(it) } ?: "",
                        unit = (r.unit ?: a?.unit).orEmpty(),
                        refLow = range.low?.let { formatDecimalInput(it) } ?: "",
                        refHigh = range.high?.let { formatDecimalInput(it) } ?: "",
                        loinc = a?.loinc,
                        custom = a == null,
                        refSource = range.source,
                        reportFlag = r.report_flag?.takeIf { it in REPORT_FLAG_OPTIONS },
                        rangeUnread = r.range_unread,
                    )
                },
            )
            catalog != null -> rows.addAll(rowsFor(panelType))
            else -> rows.add(LabRow(key = "", label = "", custom = true))
        }
    }

    fun onPanelChange(key: String) {
        panelType = key
        panelName = panelTemplates.firstOrNull { it.key == key }?.label ?: panelName
        rows.clear()
        rows.addAll(rowsFor(key))
    }

    // The analyte a row saves as. A custom row keeps the key it ARRIVED with unless its name was
    // actually edited, so re-saving an untouched panel can never rename the analyte (which would
    // fork its trend into a second series).
    fun analyteOf(r: LabRow): String {
        if (!r.custom) return r.key
        val renamed = r.label != humanizeAnalyte(r.originalAnalyte)
        return if (r.originalAnalyte.isNotBlank() && !renamed) r.originalAnalyte else slugAnalyte(r.label)
    }
    // Sendable = has a value (a number, or any text for a qualitative row) and resolves to a real
    // analyte key. A custom name that slugs to nothing used to be sent as the literal analyte
    // "custom", which bucketed unrelated rows from every panel into one trend series.
    fun labNumber(raw: String): Double? = parseNumber(raw)?.takeIf { it.isFinite() }
    fun sendable(r: LabRow): Boolean {
        val hasValue = if (r.kind == "text") r.value.isNotBlank() else labNumber(r.value) != null
        return hasValue && analyteOf(r).isNotBlank()
    }

    val editing = panel != null && onUpdate != null
    // TWIN: web AddLabPanelDialog.valid / iOS AddLabPanelDialog.valid.
    val valid = collectedOn.isNotBlank() && rows.any { sendable(it) } && rows.none { r ->
        r.kind == "number" && listOf(r.value, r.refLow, r.refHigh).any { it.isNotBlank() && labNumber(it) == null }
    }

    val locked = createWrite?.editsLocked ?: saving
    val close = leaveGuard(createWrite, busy = saving, onDismiss = onDismiss)
    if (visible) FormSheet(
        write = createWrite, page = true, busy = saving, onDiscard = { memory?.resetFields(); discards++ },
        onDismissRequest = close,
        confirmButton = {
            Button(
                enabled = valid && !locked && availabilitySession?.featureFlagsError != true,
                onClick = {
                    if (!valid || locked || availabilitySession?.featureFlagsError == true) return@Button
                    val results = rows.filter { sendable(it) }.map { r ->
                        val rowNotes = r.notes.trim().ifBlank { null }
                        // Always send what the row holds (an edit replaces results): the report's
                        // flag, and the range's source only while the row has a range.
                        val refSource = r.refSource.takeIf { r.hasRange(::labNumber) }
                        if (r.kind == "text") {
                            LabResultIn(
                                analyte = analyteOf(r),
                                value_text = r.value.trim(),
                                ref_text = r.refText.trim().ifBlank { null },
                                flag = r.reportFlag,
                                notes = rowNotes,
                                ref_source = refSource,
                            )
                        } else {
                            LabResultIn(
                                analyte = analyteOf(r),
                                value = labNumber(r.value),
                                unit = r.unit.trim().ifBlank { null },
                                ref_low = labNumber(r.refLow),
                                ref_high = labNumber(r.refHigh),
                                flag = r.reportFlag,
                                notes = rowNotes,
                                ref_source = refSource,
                            )
                        }
                    }
                    if (editing) {
                        onUpdate!!(
                            LabPanelUpdate(
                                panel_type = panelType,
                                panel_name = panelName.trim().ifBlank { "Test panel" },
                                collected_on = collectedOn,
                                fasting = fasting,
                                lab_name = labName.trim().ifBlank { null },
                                notes = notes.trim().ifBlank { null },
                                exclude_from_processing = keepPrivate,
                                results = results,
                            ),
                            setOf("lab_name", "notes"),
                        )
                    } else {
                        onSave(
                            LabPanelCreate(
                                member_id = memberId,
                                panel_type = panelType,
                                panel_name = panelName.trim().ifBlank { "Test panel" },
                                collected_on = collectedOn,
                                fasting = fasting,
                                document_id = seed?.documentId,
                                lab_name = labName.trim().ifBlank { null },
                                notes = notes.trim().ifBlank { null },
                                exclude_from_processing = keepPrivate.takeIf { it || privacyTouched },
                                results = results,
                            ),
                        )
                    }
                },
            ) { Text(if (editing) "Save changes" else "Save results") }
        },
        dismissButton = { TextButton(enabled = !saving, onClick = close) { Text("Cancel") } },
        title = { Text(if (editing) "Edit test results" else "Record test results") },
        text = { Column {
            availabilitySession?.let { FeatureAvailabilityNotice(it) }
            FormActionMessage(error = error, blockedReason = if (createWrite != null) networkFormBlockReason(OfflineState.offline) else null,
                onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } }, retryEnabled = !saving,
                failureRevision = createWrite?.failureRevision ?: 0,
                onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MutedText(LAB_DIALOG_INTRO)
                if (panelTemplates.isNotEmpty()) {
                    MutedText("Panel")
                    ChipRow(panelTemplates.map { it.key to it.label }, panelType, enabled = !locked) { onPanelChange(it) }
                }
                OutlinedTextField(
                    enabled = !locked,
                    value = panelName,
                    onValueChange = { panelName = it },
                    label = { Text("Panel name") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                DateField("Collected on", collectedOn, enabled = !locked) { collectedOn = it }
                if (collectedOn.isBlank()) MutedText(COLLECTION_DATE_NEEDED)

                val changed = com.dossiermd.ui.design.LocalFormChanged.current
                rows.forEachIndexed { i, r ->
                    LabRowEditor(
                        enabled = !locked,
                        row = r,
                        catalogEntry = r.key.takeIf { it.isNotEmpty() }?.let { analyteMap[it] },
                        onChange = { rows[i] = it },
                        onRemove = { changed(); rows.removeAt(i) },
                    )
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    TextButton(enabled = !locked, onClick = { changed(); rows.add(LabRow(key = "", label = "", custom = true)) }) {
                        Text("Add analyte")
                    }
                    // Qualitative results (Positive/Negative/REACTIVE) have no number and no
                    // numeric range. Without this they could only be created through the API —
                    // and the panel editor would delete any that already existed.
                    TextButton(
                        enabled = !locked, onClick = { changed(); rows.add(LabRow(key = "", label = "", kind = "text", custom = true)) },
                    ) { Text("Add text result") }
                }

                ToggleRow("Fasting sample", fasting, enabled = !locked) { fasting = it }
                // Tier-2 lever. A private panel is excluded from physician reports and share
                // links, /api/v1, the caregiver overview and the assistant, while staying
                // fully visible here. TWIN: the web dialog's "Keep private" switch.
                ToggleRow("Keep private", keepPrivate, enabled = !locked) { keepPrivate = it; privacyTouched = true }
                MutedText(
                    "Hidden from physician reports, share links, the assistant and the " +
                        "caregiver overview. Still visible to you here.",
                )
                OutlinedTextField(
                    enabled = !locked,
                    value = labName,
                    onValueChange = { labName = it },
                    label = { Text("Lab / provider (optional)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    enabled = !locked,
                    value = notes,
                    onValueChange = { notes = it },
                    label = { Text("Notes (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        } },
    )
}

/** A single analyte row: name (read-only for catalog rows, editable for custom),
 *  value, unit, reference low/high, the report's own flag, a live flag preview, and a remove
 *  action. */
@Composable
private fun LabRowEditor(
    row: LabRow,
    onChange: (LabRow) -> Unit,
    onRemove: () -> Unit,
    enabled: Boolean = true,
    /** The row's catalogue entry, which a still-suggested range is re-stated from on a unit edit. */
    catalogEntry: AnalyteCatalogEntry? = null,
) {
    // The chip previews the report's flag when one is chosen, else the range comparison
    // (TWIN: web previewFlag/rowFlag).
    val flag = flagLabel(if (row.kind == "text") {
        rowFlag(row.reportFlag, null, null, null, row.value, row.refText)
    } else {
        rowFlag(row.reportFlag, parseNumber(row.value), parseNumber(row.refLow), parseNumber(row.refHigh), null, null)
    })
    Column(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (row.custom) {
                OutlinedTextField(
                    enabled = enabled,
                    value = row.label,
                    onValueChange = { onChange(row.copy(label = it)) },
                    label = { Text("Analyte name") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                )
            } else {
                Column(Modifier.weight(1f)) {
                    Text(row.label, style = MaterialTheme.typography.bodyMedium)
                    row.loinc?.takeIf { it.isNotBlank() }?.let {
                        Text(
                            "LOINC $it",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            // "Abnormal" is the qualitative row's whole point (a REACTIVE serology) — it must
            // not preview in the same neutral tint as "—".
            val flagTint = if (flag in setOf("Low", "High", "Abnormal", "Critical low", "Critical high")) {
                MaterialTheme.colorScheme.error
            } else {
                MaterialTheme.colorScheme.onSurfaceVariant
            }
            Text(flag, style = MaterialTheme.typography.labelMedium, color = flagTint)
            TextButton(enabled = enabled, onClick = onRemove) { Text("✕") }
        }
        if (row.kind == "text") {
            // A qualitative result is text against an expected text ("REACTIVE" vs
            // "Non-reactive") — no unit, no numeric range to show.
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    enabled = enabled,
                    value = row.value,
                    onValueChange = { onChange(row.copy(value = it)) },
                    label = { Text("Result") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                )
                OutlinedTextField(
                    enabled = enabled,
                    value = row.refText,
                    onValueChange = { onChange(row.withRange(text = it)) },
                    label = { Text("Expected") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                )
            }
        } else {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                DecimalField(
                    enabled = enabled,
                    value = row.value, label = "Value",
                    onChange = { raw, _ -> onChange(row.copy(value = raw)) },
                    showHint = false,
                    fieldModifier = Modifier.semantics { stateDescription = DECIMAL_HINT },
                    error = if (row.value.isNotBlank() && parseNumber(row.value) == null) "Enter a number using a dot or comma." else null,
                    modifier = Modifier.weight(1f),
                )
                OutlinedTextField(
                    enabled = enabled,
                    value = row.unit,
                    onValueChange = { onChange(row.withUnit(it, catalogEntry)) },
                    label = { Text("Unit") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                )
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                DecimalField(
                    enabled = enabled,
                    value = row.refLow, label = "Ref. low",
                    onChange = { raw, _ -> onChange(row.withRange(low = raw)) },
                    showHint = false,
                    fieldModifier = Modifier.semantics { stateDescription = DECIMAL_HINT },
                    error = if (row.refLow.isNotBlank() && parseNumber(row.refLow) == null) "Enter a number using a dot or comma." else null,
                    modifier = Modifier.weight(1f),
                )
                DecimalField(
                    enabled = enabled,
                    value = row.refHigh, label = "Ref. high",
                    onChange = { raw, _ -> onChange(row.withRange(high = raw)) },
                    showHint = false,
                    fieldModifier = Modifier.semantics { stateDescription = DECIMAL_HINT },
                    error = if (row.refHigh.isNotBlank() && parseNumber(row.refHigh) == null) "Enter a number using a dot or comma." else null,
                    modifier = Modifier.weight(1f),
                )
            }
            // One visible hint per numeric row; each field carries its association and own error.
            // Twins: web AddLabPanelDialog.tsx ↔ iOS Screens/LabsScreen.swift.
            Text(DECIMAL_HINT, style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.clearAndSetSemantics {})
        }
        if (row.rangeUnread) {
            Text(RANGE_UNREAD_NOTE, style = MaterialTheme.typography.bodySmall)
        }
        ReportFlagChoice(row.label, row.reportFlag, enabled) { onChange(row.copy(reportFlag = it, rangeUnread = false)) }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}

/** "Flag on the report": Not marked, then the report's possible flags. Its accessible name carries
 *  the analyte ("Potassium: Flag on the report") so each row's control is told apart; the choice is
 *  the button's text. TWIN: web AddLabPanelDialog's select ↔ iOS LabRowEditor's Picker. */
@Composable
private fun ReportFlagChoice(analyte: String, selected: String?, enabled: Boolean, onPick: (String?) -> Unit) {
    var open by remember { mutableStateOf(false) }
    val shown = selected?.let(::flagLabel) ?: REPORT_FLAG_NOT_MARKED
    // TWIN: web `${r.label || "Analyte"}: Flag on the report` ↔ iOS reportFlagAccessibilityLabel.
    val name = "${analyte.ifEmpty { "Analyte" }}: $REPORT_FLAG_LABEL"
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            REPORT_FLAG_LABEL,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f).clearAndSetSemantics {},
        )
        androidx.compose.foundation.layout.Box {
            OutlinedButton(
                onClick = { open = true },
                enabled = enabled,
                // TalkBack reads a content description instead of the text, so the choice is the state.
                modifier = Modifier.semantics { contentDescription = name; stateDescription = shown },
            ) { Text(shown) }
            com.dossiermd.ui.design.DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                (listOf<String?>(null) + REPORT_FLAG_OPTIONS).forEach { option ->
                    androidx.compose.material3.DropdownMenuItem(
                        text = { Text(option?.let(::flagLabel) ?: REPORT_FLAG_NOT_MARKED) },
                        onClick = { open = false; onPick(option) },
                    )
                }
            }
        }
    }
}
