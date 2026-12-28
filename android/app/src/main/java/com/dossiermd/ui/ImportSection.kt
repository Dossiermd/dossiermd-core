package com.dossiermd.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.ImportIssue
import com.dossiermd.data.ImportRunOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.TokenStore
import com.dossiermd.data.isMetered
import com.dossiermd.data.shouldConfirmLargeTransfer
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.theme.Tone

/**
 * The file-import format registry — the SEVEN parsers the backend actually ships
 * (`app/services/health_import.py` `IMPORTERS`), in the BACKEND's registry order - the same
 * seven keys the web page carries in `FORMATS` (`web/src/pages/ImportDataPage.tsx`, which
 * deliberately orders them for discoverability, Apple Health first). iOS
 * (`ios/DossierMD/Screens/ImportSection.swift`) carries the same seven, in this same order.
 *
 * `internal`, not `private`: the parity test (`TwinLogicTest`) reads it, because this list
 * has silently drifted to 4-of-7 twice and nothing caught it.
 *
 * Detection is SERVER-side (`detect_format`) — clients carry label + filter only, never a
 * sniffing heuristic. That does NOT mean a client can't disagree with the parser: this
 * screen's format chip defaults to "csv" and always sends an explicit `format`, and the
 * server's `chosen = format or guess.format` lets an explicit value always win over
 * `detect_format`'s own guess — so a mis-chipped upload is parsed as whatever the chip says,
 * not what the server would have guessed (tracked as an issue).
 */
internal val IMPORT_FORMATS = listOf(
    "csv" to "Generic CSV",
    "apple_health" to "Apple Health",
    "google_fit" to "Google Fit (Takeout)",
    "libreview" to "FreeStyle Libre (LibreView)",
    "dexcom" to "Dexcom (Clarity)",
    "fitbit" to "Fitbit (Takeout)",
    "garmin" to "Garmin Connect",
)

/**
 * Per-format document-picker filter — the twin of the web `<input accept="…">` values.
 * `OpenDocument` (not `GetContent`) is used because only it accepts a LIST of MIME types.
 *
 * `application/octet-stream` is included on every entry deliberately: many cloud document
 * providers (Drive, OneDrive) report an unknown/unmapped file that way, and a filter that
 * excluded it would present the user with an empty picker for a file they can see in the
 * same app. It narrows the list without dead-ending it.
 */
internal val IMPORT_MIME_TYPES: Map<String, Array<String>> = mapOf(
    "csv" to arrayOf("text/csv", "text/comma-separated-values", "text/plain", "application/octet-stream"),
    "apple_health" to arrayOf("application/zip", "text/xml", "application/xml", "application/octet-stream"),
    "google_fit" to arrayOf("text/csv", "text/comma-separated-values", "application/zip", "application/octet-stream"),
    "libreview" to arrayOf("text/csv", "text/comma-separated-values", "text/plain", "application/octet-stream"),
    "dexcom" to arrayOf("text/csv", "text/comma-separated-values", "text/plain", "application/octet-stream"),
    "fitbit" to arrayOf("application/zip", "application/json", "application/octet-stream"),
    "garmin" to arrayOf("text/csv", "text/comma-separated-values", "application/zip", "application/octet-stream"),
)

/**
 * Precedence for whose record a file import targets: an explicit in-card override wins, then
 * the header switcher's active person, then the signed-in user's own person as the fallback.
 * Pure and Android-framework-free (no Context, no Compose types) so the precedence chain can be
 * pinned directly (`ImportFormatsTest`) with no Robolectric harness — see `ScreenTimeTest.kt`'s
 * docstring for why this repo pulls Android-adjacent logic out into plain top-level functions.
 * Callers must invoke this on every recomposition rather than caching the result (see below).
 */
internal fun resolveImportMemberId(override: String?, active: String?, self: String?): String? =
    override ?: active ?: self

/**
 * In-app import of a health-export file into a chosen person's record — server-side parsing,
 * same seven parsers as the web Import data page, and a dry run the user reviews before
 * anything is written.
 *
 * The presentation is owner-scoped: [MainViewModel.importUiState] only returns the message and
 * the staged run belonging to the CURRENT account/family/person, so switching identity never
 * leaves someone else's figures on screen waiting to be committed.
 */
@Composable
fun ImportFromFileCard(
    vm: MainViewModel,
    session: Session,
    onOpenDocuments: (() -> Unit)? = null,
    onAuthorizationError: (Throwable) -> Unit = {},
    /** The roster, when the host already holds it — the Import page does, and two identical
     *  member reads on one screen is one more than the screen needs. Pass it even while it is
     *  still loading (empty, not null): null means "fetch your own", which is what the standalone
     *  mounts (Health, Settings) rely on. */
    cachedMembers: List<MemberDto>? = null,
    /** False where the screen's header already carries the person-switcher chip (Import data):
     *  a second picker in the card could send the file to someone other than the person the
     *  header — and the history beneath it — names. The Health mount has no chip and keeps it. */
    choosePerson: Boolean = true,
    /** Why this host cannot take a file right now (an unconfirmed linked person); null = ready. */
    uploadBlockedReason: String? = null,
) {
    val fid = session.activeFamilyId
    val allowed = fileImportEnabled(session) && session.selfMemberId != null && uploadBlockedReason == null
    val owner = listOf(
        vm.repo,
        session.me.id,
        fid,
        session.selfMemberId,
        canEdit(session),
        session.flag("integration_file_import"),
    )
    var format by remember(owner) { mutableStateOf("csv") }
    // Import for the person the header switcher is on - not always "me" - until the user
    // picks someone else below. DERIVED on every composition, never captured once: ActivePerson
    // is a Compose-observable object (AppRoot.kt), so switching person in the header retargets
    // the import. Twin shape: iOS `ImportFromFileCard` derives `person` inside `body` the same way
    // (with no override: its only mount sits under the top-bar switcher, like [choosePerson] =
    // false here); parity here is binding, and a stale captured id imports into the wrong person
    // silently.
    var memberOverride by remember(owner) { mutableStateOf<String?>(null) }
    val memberId = resolveImportMemberId(memberOverride, ActivePerson.memberId, session.selfMemberId)
    // Keyed on the cached list itself, so a host that hands one over re-publishes as it loads
    // and never triggers a second members request of our own.
    val members by load(Triple(fid, MembersRefresh.version, cachedMembers)) {
        cachedMembers ?: vm.repo.api.members(fid)
    }

    val importState = vm.importUiState(session)
    SideEffect { vm.reconcileImportOwner(session) }

    val context = LocalContext.current
    // "Sync only on Wi-Fi" (Data & background settings) — a multi-MB export on mobile data asks
    // first, exactly as every other upload path does. Threshold: LARGE_TRANSFER_BYTES (5 MiB).
    var wifiOnly by remember { mutableStateOf(false) }
    var mobileConfirm by remember { mutableStateOf<PendingTransfer?>(null) }
    LaunchedEffect(Unit) { wifiOnly = TokenStore(context).bgWifiOnly() }

    fun confirmedUpload(size: Long?, go: () -> Unit) {
        if (shouldConfirmLargeTransfer(size, wifiOnly, isMetered(context))) {
            mobileConfirm = PendingTransfer(size, "upload", go)
        } else {
            go()
        }
    }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument(), afterUnlock { uri ->
        val mid = memberId
        if (uri != null && mid != null && allowed && !importState.importing) {
            val size = pickedSizeBytes(context, listOf(uri))
            confirmedUpload(size) { vm.previewImport(session, mid, format, uri, onAuthorizationError) }
        }
    })

    val descriptions = mapOf(
        "csv" to "Readings in the supported CSV columns",
        "apple_health" to "Import readings from export.xml",
        "google_fit" to "Readings from Google Takeout",
        "libreview" to "Glucose readings from your Libre export",
        "dexcom" to "Glucose readings from Clarity",
        "fitbit" to "Readings from a Fitbit Takeout archive",
        "garmin" to "Readings exported from Garmin Connect",
    )
    val rows = IMPORT_FORMATS.map { (key, label) ->
        RecordRow(
            label,
            descriptions[key],
            RowTrail.Chevron,
            if (allowed && !importState.importing && memberId != null) ({
                format = key
                picker.launch(IMPORT_MIME_TYPES.getValue(key))
            }) else null,
        )
    } + if (onOpenDocuments != null && canEdit(session)) listOf(
        RecordRow("Lab report PDF", "Upload a document, then review its results", RowTrail.Chevron, onOpenDocuments),
    ) else emptyList()

    if (allowed) {
        // emptyContent = {} - an empty member list must render NOTHING here. ListState's
        // Collection branch (Screens.kt) otherwise draws a centred EmptyState icon with a
        // BLANK title, which is also an unlabelled screen-reader target.
        if (choosePerson) ListState<List<MemberDto>>(members, empty = "", emptyContent = {}) { list ->
            if (list.size > 1) {
                Text("Whose readings?", style = MaterialTheme.typography.bodyMedium)
                ChipRow(
                    options = list.map { it.id to it.display_name },
                    selected = memberId ?: "",
                    onSelect = { memberOverride = it },
                )
            }
        }
        RecordListBody(listOf(RecordSection("From a file", rows)))
    } else {
        MutedText(
            if (uploadBlockedReason != null && fileImportEnabled(session)) uploadBlockedReason
            else if (!canEdit(session)) "$VIEW_ONLY_MESSAGE — importing is off."
            else if (session.selfMemberId == null) "Link your login to a person before importing readings."
            else "File import isn't enabled.",
        )
    }
    if (importState.importing) Text("Reading the file…")
    importState.message?.let { MutedText(it) }

    importState.preview?.let { preview ->
        ImportPreviewDialog(
            preview = preview,
            // Without the roster the dialog says "the person you chose" and offers no change.
            members = (members.readFact() as? ReadFact.Known)?.value.orEmpty(),
            onChangePerson = { id ->
                if (id != preview.member_id) confirmedUpload(importState.fileBytes) { vm.changeImportPerson(session, id, onAuthorizationError) }
            },
            reading = importState.importing,
            error = importState.message,
            committing = importState.committing,
            onCommit = {
                vm.commitImport(session, preview.run_id, onAuthorizationError) { ImportsRefresh.bump() }
            },
            onDismiss = { vm.clearImportPreview() },
        )
    }

    mobileConfirm?.let { p ->
        MobileDataConfirmDialog(
            sizeBytes = p.sizeBytes,
            verb = p.verb,
            onConfirm = {
                mobileConfirm = null
                p.run()
            },
            onDismiss = { mobileConfirm = null },
        )
    }
}

/**
 * THE predicate for "may this person import a file here?" — the operator's
 * `integration_file_import` flag AND edit rights. Every file-import surface calls this one
 * function; the flag used to be checked on only one of three mounts.
 */
fun fileImportEnabled(session: Session): Boolean =
    canEdit(session) && session.flag("integration_file_import")

/** Bumped on the realtime `import-runs` event (and after a local commit) so an open import
 *  history reloads. Mirrors [ExportsRefresh]; twin: iOS `ImportsRefresh` in
 *  App/AppSignals.swift. */
object ImportsRefresh {
    var version by mutableStateOf(0)

    fun bump() {
        version++
    }
}

/**
 * The staged dry run, reviewed before anything is written: the headline, the four-figure row
 * (New / Already there / Unreadable / In file — every addend from the server), the date span,
 * per-metric rows with value ranges AND units so a lb/kg mis-parse is visible before commit,
 * the warnings, an expandable list of row errors, and a primary button carrying the real count.
 *
 * The dedup line renders EVEN WHEN nothing was duplicated.
 */
@Composable
fun ImportPreviewDialog(
    preview: ImportPreviewOut,
    committing: Boolean,
    onCommit: () -> Unit,
    onDismiss: () -> Unit,
    members: List<MemberDto> = emptyList(),
    /** Reads the same file again for the person picked. */
    onChangePerson: (String) -> Unit = {},
    reading: Boolean = false,
    error: String? = null,
) {
    var showErrors by remember { mutableStateOf(false) }
    var choosing by remember(preview.run_id) { mutableStateOf(false) }
    // A person whose records live in another family is never an import target here.
    val people = members.filter { it.linked_unit_name == null }
    val issues = importPreviewIssues(preview)
    val rowIssues = issues.filter { it.row != null && preview.skipped > 0 }
    val fileIssues = issues.filter { it.row == null || preview.skipped == 0 }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(importPreviewHeadline(preview)) },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FormActionMessage(error, null)
                Text(importPersonLine(members.find { it.id == preview.member_id }?.display_name),
                    style = MaterialTheme.typography.titleMedium)
                if (people.size > 1) {
                    if (choosing) {
                        ChipRow(people.map { it.id to it.display_name }, preview.member_id, enabled = !reading && !committing, onSelect = onChangePerson)
                        MutedText(if (reading) "Reading the file…" else IMPORT_CHANGE_PERSON_HINT)
                    } else {
                        TextButton(enabled = !committing, onClick = { choosing = true }) { Text("Change person") }
                    }
                }
                MutedText(preview.filename)
                ImportFigures(preview)
                MutedText(importDedupLine(preview.duplicates))
                if (preview.span_start != null && preview.span_end != null) {
                    MutedText("Covers ${fmtDate(preview.span_start)} – ${fmtDate(preview.span_end)}")
                }
                preview.series.forEach { s ->
                    // Twins: web ImportPreviewCard.tsx ↔ iOS ImportDataScreen.swift.
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(s.label, style = MaterialTheme.typography.titleSmall)
                        MutedText("${importCount(s.count)} reading(s)")
                        importSeriesText(s).split(" · ").forEach { Text(it) }
                        importSeriesStatus(s)?.let { status ->
                            StatusTag(
                                when (status) {
                                    "high" -> "High"
                                    "low" -> "Low"
                                    else -> "Within reference range"
                                },
                                if (status == "normal") Tone.SAGE else Tone.OCHRE,
                                maxLines = Int.MAX_VALUE,
                            )
                        }
                    }
                }
                preview.normalised_units.forEach { (from, to) ->
                    MutedText("Units tidied: $from → $to")
                }
                importPreviewWarnings(preview).forEach { MutedText(it) }
                if (preview.rejected.isNotEmpty()) {
                    Text(
                        "Refused as implausible",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    preview.rejected.forEach { r ->
                        MutedText(
                            listOfNotNull(
                                r.metric,
                                r.value?.toString(),
                                r.unit,
                                r.measured_at?.let { fmtDate(it) },
                                r.reason,
                            ).joinToString(" · "),
                        )
                    }
                }
                fileIssues.forEach { issue ->
                    Text("File problem", style = MaterialTheme.typography.titleSmall)
                    ImportIssueDetails(issue)
                }
                if (rowIssues.isNotEmpty()) {
                    TextButton(onClick = { showErrors = !showErrors }) {
                        Text(if (showErrors) "Hide row problems" else importErrorsLabel(preview))
                    }
                    if (showErrors) {
                        rowIssues.forEach { ImportIssueDetails(it) }
                        importErrorsTruncatedNote(preview)?.let { MutedText(it) }
                    }
                    MutedText(
                        // This dialog only ever renders the STAGED preview, never a committed
                        // result (twin: web ImportPreviewCard.tsx, which tenses this "did"/"do"
                        // on `committed` — here it is always "do" land, never "did").
                        "Fix these in the file and import it again — the readings that do land " +
                            "won't be duplicated.",
                    )
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !committing && !reading && preview.staged > 0, onClick = onCommit) {
                Text(if (committing) "Importing…" else importCommitLabel(preview))
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** Twins: iOS ImportDataScreen.swift ImportFigures; web ImportPreviewCard's word-wrapping grid. */
@Composable
private fun ImportFigures(preview: ImportPreviewOut) {
    val figures = importFigureRow(preview)
    val measurer = rememberTextMeasurer()
    val labelStyle = MaterialTheme.typography.bodyMedium // MutedText's exact typography.
    val valueStyle = MaterialTheme.typography.titleMedium
    fun width(text: String, style: TextStyle) =
        measurer.measure(AnnotatedString(text), style = style, softWrap = false).size.width
    fun wordWidth(label: String) = label.split(' ').maxOf { width(it, labelStyle) }
    BoxWithConstraints(Modifier.fillMaxWidth()) {
        val density = LocalDensity.current
        // Captured here: inside `with(density)` below, the scope's `constraints` is not reachable implicitly.
        val maxWidthPx = constraints.maxWidth
        val gap = with(density) { 8.dp.roundToPx() }
        // Measure indivisible words, not whole labels: "Already there" may wrap at its space.
        val minCellWidth = figures.maxOf { (label, value) ->
            maxOf(wordWidth(label), width(value, valueStyle))
        }
        val columns = listOf(4, 2).firstOrNull {
            (constraints.maxWidth - gap * (it - 1)) / it >= minCellWidth
        } ?: 1
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            figures.chunked(columns).forEach { row ->
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = if (columns == 1) Alignment.CenterVertically else Alignment.Top,
                ) {
                    row.forEach { (label, value) ->
                        if (columns == 1) {
                            // Allow whole-word wrapping to leave room for the count as well.
                            val labelMaxWidth = with(density) {
                                maxOf(wordWidth(label), maxWidthPx - gap - width(value, valueStyle)).toDp()
                            }
                            Text(value, Modifier.weight(1f), style = valueStyle)
                            Box(Modifier.widthIn(max = labelMaxWidth)) { MutedText(label) }
                        } else {
                            Column(Modifier.weight(1f), horizontalAlignment = Alignment.CenterHorizontally) {
                                Text(value, style = valueStyle)
                                MutedText(label)
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ImportIssueDetails(issue: ImportIssue) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        issue.column?.let { Text(it, style = MaterialTheme.typography.titleSmall) }
        MutedText(issue.message)
        MutedText(importIssueAction(issue.code))
    }
}

/** "Recent imports" — the persisted history. Never shows `pending` staging rows (the server
 *  filters them); `View all` widens the server-side limit rather than opening a second screen. */
@Composable
fun ImportHistoryCard(vm: MainViewModel, session: Session, memberId: String?) {
    val fid = session.activeFamilyId
    var showAll by remember { mutableStateOf(false) }
    val runs by load(listOf(fid, memberId, showAll, ImportsRefresh.version)) {
        vm.repo.listImportRuns(fid, memberId, limit = if (showAll) 100 else 20)
    }
    SectionCard(
        "Recent imports",
        action = {
            TextButton(onClick = { showAll = !showAll }) {
                Text(if (showAll) "Show fewer" else "View all")
            }
        },
    ) {
        ListState(runs, empty = "No imports yet.") { list ->
            val shown = if (showAll) list.runs else list.runs.take(3)
            if (shown.isEmpty()) {
                MutedText("No imports yet.")
            }
            shown.forEach { r: ImportRunOut ->
                RowItem(
                    title = r.filename,
                    subtitle = "${importRunSummary(r)} · ${fmtDate(r.created_at)}",
                )
            }
            MutedText(
                "Files up to ${list.limits.max_upload_mb} MB · up to " +
                    "${importCount(list.limits.max_import_rows)} readings written per import.",
            )
        }
    }
}
