package com.dossiermd.ui

import com.dossiermd.data.labPanelHistory
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.ui.text.withStyle
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.foundation.layout.Column
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DocumentExtract
import com.dossiermd.data.DocumentLabExtract
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DocumentUpdate
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.LabPanelOut
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.SwipeAction
import com.dossiermd.ui.design.SwipeRow
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone

@Composable
fun ParseDocumentScreen(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    initialDocumentId: String? = null,
    onBack: (() -> Unit)? = null,
) {
    androidx.compose.runtime.key(session.me.id, session.sessionEpoch, session.activeFamilyId, initialDocumentId, listOf("documents", "lab_extraction", "labs").map(session::flag), session.me.hidden_features.toSet(), session.role, session.featureFlagsLive) {
        ScopedParseDocumentScreen(repo, session, initialDocumentId, onBack)
    }
}

@Composable
private fun ScopedParseDocumentScreen(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    initialDocumentId: String?,
    onBack: (() -> Unit)?,
) {
    val retryAvailability = LocalFeatureAvailabilityRetry.current
    val fid = session.activeFamilyId
    // Extraction is gateable (plan-tiered on hosted; the backend arms 404 when off). The
    // "extract" route isn't a nav Dest, so it isn't filtered in AppRoot — guard direct
    // navigation here instead (entry-point affordances are gated at their call sites).
    // The extraction preview is read-only (the backend allows it for viewers); only the
    // final save/import of readings is a write.
    val editable = canEdit(session)
    var selectedDocId by remember(fid, initialDocumentId) { mutableStateOf(initialDocumentId) }
    var refresh by remember { mutableIntStateOf(0) }
    val docs by androidx.compose.runtime.key(fid) { featureLoad(session, listOf("documents"), refresh, identity = fid) { repo.api.documents(fid) } }
    // TWIN: web ParseDocumentPage / iOS SelectedDocumentExtraction: selection metadata
    // is independent of the bounded document picker list.
    val selected by androidx.compose.runtime.key(fid, selectedDocId) { featureLoad(session, listOf("documents"), selectedDocId to refresh, identity = selectedDocId) { selectedDocId?.let { repo.api.document(fid, it) } } }

    val docId = selectedDocId
    val doc = selected?.getOrNull()?.takeIf { it.id == docId }
    val leave: () -> Unit = { if (initialDocumentId != null && onBack != null) onBack() else selectedDocId = null }
    if (session.flagResolution != com.dossiermd.data.FlagResolution.RESOLVED) {
        FeatureAvailability(session, onRetry = { retryAvailability?.invoke() })
        return
    }
    if (!session.flag("documents")) return
    if (session.flag("lab_extraction") && !session.featureFlagsLive) {
        OfflineReadUnavailableRoute("extract", onRetry = { retryAvailability?.invoke() })
        return
    }
    if (!session.flag("lab_extraction")) {
        ScreenColumn("Review document", onBack = onBack) {
            MutedText("Automatic suggestions aren't available here. You can add lab results by hand.")
            if (doc != null && !doc.exclude_from_processing && scanGateFor(doc) == ScanGate.OPEN && editable && session.flag("labs")) {
                DocumentLabPanelButton(repo, session, doc) { refresh++ }
            } else if (docId == null) {
                docs?.getOrNull().orEmpty().forEach { d ->
                    RowItem(
                        title = d.displayName,
                        subtitle = d.document_type.replace('_', ' ') + " · " + fmtDate(d.document_date),
                        onClick = { selectedDocId = d.id },
                    )
                }
            } else if (docId != null && selected == null) {
                CenteredLoader()
            } else if (docId != null && doc == null) {
                MutedText("This document couldn't be loaded. Try again.")
                TextButton(onClick = { refresh++ }) { Text("Try again") }
            } else if (doc?.exclude_from_processing == true) {
                MutedText("This document is excluded from processing.")
            } else if (doc != null) {
                scanGateHint(scanGateFor(doc), doc.file_available)?.let { MutedText(it) }
            }
        }
        return
    }
    if (docId != null && doc != null && !doc.exclude_from_processing && scanGateFor(doc) == ScanGate.OPEN) {
        // TWIN: web ParseDocumentPage / iOS ExtractSection retire a reassigned person's review.
        androidx.compose.runtime.key(fid, docId, doc.member_id) { ExtractSection(repo, session, fid, docId, doc.displayName, doc, editable, leave) }
    } else ScreenColumn("Review document", onBack = onBack) {
        when {
            docId != null && selected == null -> CenteredLoader()
            docId != null && doc == null -> {
                val missing = (selected?.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404
                MutedText(if (missing) "This document couldn't be found." else "This document couldn't be loaded. Try again.")
                if (!missing) TextButton(onClick = { refresh++ }) { Text("Try again") }
            }
            // No suggestions load here, but a parsed/skipped document can still be marked
            // reviewed (web ParseDocumentPage renders its review section the same way).
            docId != null && doc != null && doc.exclude_from_processing -> {
                MutedText("This document is excluded from processing.")
                androidx.compose.runtime.key(fid, doc.id) { MetadataDocumentReview(repo, session, fid, doc, editable) }
            }
            doc != null && scanGateFor(doc) != ScanGate.OPEN -> {
                scanGateHint(scanGateFor(doc), doc.file_available)?.let { MutedText(it) }
                androidx.compose.runtime.key(fid, doc.id) { MetadataDocumentReview(repo, session, fid, doc, editable) }
            }
            else -> SectionCard(title = "Choose a document") {
                if (docs?.isFailure == true) TextButton(onClick = { refresh++ }) { Text("Try again") }
                ListState(docs, empty = "No documents uploaded yet.") { list: List<DocumentOut> ->
                    list.forEach { entry -> RowItem(title = entry.displayName,
                        titleMaxLines = documentFilenameMaxLines(androidx.compose.ui.platform.LocalDensity.current.fontScale),
                        subtitle = if (entry.exclude_from_processing) "Excluded from processing" else entry.document_type.replace('_', ' ') + " · " + fmtDate(entry.document_date),
                        onClick = if (entry.exclude_from_processing) null else ({ selectedDocId = entry.id })) }
                }
            }
        }
    }
}

@Composable
private fun ExtractSection(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    fid: String,
    documentId: String,
    documentLabel: String,
    doc: DocumentOut? = null,
    editable: Boolean = true,
    onLeave: () -> Unit = {},
) {
    val owner = rememberFeatureReadOwner(session, listOf("documents", "lab_extraction"), documentId, live = true)
    val labsOwner = rememberFeatureReadOwner(session, listOf("documents", "labs", "lab_extraction"), documentId, live = true)
    val scope = rememberCoroutineScope()
    // This keyed section owns one document. Disposal/denial retires all its pending results.
    var active by remember(documentId) { mutableStateOf(true) }
    var processingDenied by remember(documentId) { mutableStateOf(false) }
    DisposableEffect(documentId) { onDispose { active = false } }

    var running by remember(documentId) { mutableStateOf(true) }
    var error by remember(documentId) { mutableStateOf<String?>(null) }
    var extract by remember(documentId) { mutableStateOf<DocumentExtract?>(null) }
    // No stored text — an answer, never retried or prepared automatically.
    var notReady by remember(documentId) { mutableStateOf(false) }
    val preparation = remember { DocumentPreparationAction() }
    fun preparationScope() = preparationKey(LocalPhi.generation, fid, documentId)

    // The import is ONE retained keyed attempt over the reviewed rows; each row is its own create
    // with its own key and frozen body. A lost answer locks the rows and Retry resends only the
    // rows not yet acknowledged, under their original keys. TWIN: web ParseDocumentPage import.
    val importWrite = rememberCreateFormWrite(repo, fid, "parse-import/$documentId")
    val saving = importWrite.busy
    val importLocked = importWrite.editsLocked
    val rowKeys = remember(documentId) { mutableMapOf<Any, String>() }
    val confirmedRows = remember(documentId) { mutableSetOf<String>() }
    val importTally = remember(documentId) { IntArray(2) } // [synced, held on this device]
    var resultMessage by remember(documentId) { mutableStateOf<String?>(null) }
    var originalOpen by remember(fid, documentId) { mutableStateOf(false) }
    if (originalOpen && doc != null) {
        DocumentOpenDialog(repo, fid, doc, onDismiss = { originalOpen = false })
    }

    // Editable, dismissable review rows derived from the candidates.
    val rows = remember(documentId) { mutableStateListOf<ExtractRow>() }
    val reviewKeys = remember(documentId) { mutableStateMapOf<ExtractRow, String>() }
    val captures = rememberPendingCaptures(repo, fid, repo.offlineScope()?.first.orEmpty()).writes
    val documentCaptures = captures.filter { it.familyId == fid && it.kind == "measurement" && it.sourceDocumentId == documentId }
    val refusedReadings = documentCaptures.filter { it.failureStatus != null }

    // Review is never marked automatically. Each load (the first, "Refresh suggestions",
    // "Retry extraction") re-reads the document LIVE (rawApi: never the offline vault) BEFORE the
    // suggestions and pins its version; a suggestion stamped with another version retires the
    // pin. Saves never touch it. The write goes over rawApi too: never queued, never retried.
    // A denied extraction keeps the review (the server marks any parsed/skipped document); a
    // refresh then re-reads only the document. State and write: [DocumentReviewState].
    // TWIN: web ParseDocumentPage review pin / iOS ParseDocumentScreen ExtractSection.
    val review = remember(documentId) { DocumentReviewState(repo, fid, documentId) }
    fun observeReview(version: Int?) = review.observe(version)
    fun sendReview(body: DocumentUpdate) {
        if (editable) review.send(scope, owner, body) { active }
    }

    // Lab-report path: extract analytes → seed the shared lab-panel dialog.
    var labReview by remember(documentId) { mutableStateOf(DocumentLabReview(documentId)) }
    var panelReadError by remember(documentId) { mutableStateOf<String?>(null) }
    var showSavedPanel by remember(documentId) { mutableStateOf(false) }
    var editSavedPanel by remember(documentId) { mutableStateOf<LabPanelOut?>(null) }
    var labExtracting by remember(documentId) { mutableStateOf(false) }
    var labResults by remember(documentId) { mutableStateOf<DocumentLabExtract?>(null) }
    var labReadError by remember(documentId) { mutableStateOf<String?>(null) }
    var labVisible by remember(documentId) { mutableStateOf(false) }
    var labSeed by remember(documentId) { mutableStateOf<LabPanelSeed?>(null) }
    var labMemberId by remember(documentId) { mutableStateOf("") }
    var showText by remember(documentId) { mutableStateOf(false) }
    var focusContext by remember(documentId) { mutableStateOf("") }
    fun refuseProcessing(failure: Throwable): Boolean {
        val message = privateProcessingMessage(failure) ?: return false
        processingDenied = true
        error = message
        extract = null
        rows.clear()
        reviewKeys.clear()
        labResults = null
        labSeed = null
        labReadError = null
        showText = false
        focusContext = ""
        resultMessage = null
        running = false
        labExtracting = false
        return true
    }
    var extractionRefresh by remember(documentId) { mutableIntStateOf(0) }
    val labCatalog by featureLoad(session, listOf("labs"), fid) { repo.api.labCatalog(fid) }

    LaunchedEffect(documentId, extractionRefresh) {
        // After a denial "Refresh suggestions" re-reads only the document: no preview is retried.
        if (processingDenied) {
            review.repin(owner, (review.doc ?: doc)?.parse_status) { active }
            return@LaunchedEffect
        }
        running = true
        error = null
        notReady = false
        extract = null
        resultMessage = null
        labResults = null
        labReadError = null
        panelReadError = null
        rows.clear()
        owner.assertCurrent()
        // Only a document the server could mark (parsed/skipped) opens a review.
        review.repin(owner, (review.doc ?: doc)?.parse_status) { active }
        if (!active || processingDenied) return@LaunchedEffect
        if (labsOwner.allowed) {
            val panels = runCatching { labsOwner.read { repo.api.labPanelHistory(fid, doc?.member_id).items } }
            labsOwner.assertCurrent()
            panels.onSuccess { labReview = labReview.copy(panels = it) }
                .onFailure { panelReadError = "Couldn't check saved lab panels. Try again." }
        }
        currentCoroutineContext().ensureActive()
        if (!active || processingDenied) return@LaunchedEffect
        val outcome = runCatching { owner.read { repo.api.extractDocument(fid, documentId, DateFormatPrefs.dateStyle) } }
        owner.assertCurrent()
        currentCoroutineContext().ensureActive()
        if (!active || processingDenied) return@LaunchedEffect
        outcome
            .onSuccess { result ->
                extract = result
                observeReview(result.extraction_review_version)
                result.candidates.forEach { c ->
                    rows.add(
                        ExtractRow(
                            metricType = c.metric_type,
                            value = formatDecimalInput(c.value),
                            value2 = c.value2,
                            unit = c.unit.orEmpty(),
                            label = c.label,
                            context = c.context,
                            measuredAt = c.measured_at,
                            qualifier = c.qualifier,
                            source = c.source,
                            conflict = c.conflict,
                            confidence = c.confidence,
                            // A summary statistic isn't a point reading — default it to Skip.
                            // A reading only the AI second reader saw is likewise unconfirmed
                            // by the deterministic parser: it must be opted IN, never out of.
                            include = c.qualifier == null && c.source != "llm",
                        ),
                    )
                }
                // Disagreements first, then unconfirmed second-reader guesses, then the rest —
                // spend the reviewer's attention where the parse is least certain. Twin of the
                // web reviewer's byNeedsAttention ordering; keep the two in step.
                val ordered = rows.sortedBy { r ->
                    if (r.conflict != null) 0 else if (r.source == "llm") 1 else 2
                }
                rows.clear()
                rows.addAll(ordered)
            }
            .onFailure {
                when {
                    refuseProcessing(it) -> Unit
                    isExtractionNotReady(it) -> notReady = true
                    else -> error = readFailureMessage(it, "Could not read this document.")
                }
            }
        if (outcome.isSuccess && labsOwner.allowed) {
            val labOutcome = runCatching { labsOwner.read { repo.api.labExtractDocument(fid, documentId, DateFormatPrefs.dateStyle) } }
            labsOwner.assertCurrent()
            currentCoroutineContext().ensureActive()
            if (!active || processingDenied) return@LaunchedEffect
            labOutcome
                .onSuccess { labResults = it; observeReview(it.extraction_review_version) }
                .onFailure { if (!refuseProcessing(it)) labReadError = readFailureMessage(it, "Couldn't check lab results. Try again.") }
        }
        running = false
    }

    var menuOpen by remember(documentId) { mutableStateOf(false) }
    val approved = rows.count { it.include }
    fun saveReadings() {
        if (!owner.allowed) return
        val result = extract ?: return
        if (importLocked || !editable || processingDenied) return
        // Snapshot approved values at confirmation; later edits cannot alter an in-flight batch.
        val selectedRows = rows.filter { it.include }.map { Triple(it, parseNumber(it.value), parseNumber(it.value2)) }
        if (selectedRows.any { it.second == null || (it.first.value2.isNotBlank() && it.third == null) }) { resultMessage = DECIMAL_HINT; return }
        if (importWrite.snapshot == null) { confirmedRows.clear(); importTally.fill(0) }
        val batch = ReadingImportBatch(selectedRows.map { (row, value, value2) ->
            ReadingImportRow(rowKeys.getOrPut(row) { newCreateKey() }, MeasurementCreate(
                member_id = result.member_id, metric_type = row.metricType, value = value!!,
                value2 = value2, unit = row.unit.ifBlank { null }, measured_at = row.measuredAt?.ifBlank { null },
                source = "lab_import", overwrite = true,
            ), reviewKeys[row])
        })
        val submitted = selectedRows.map { it.first }
        resultMessage = null
        importWrite.runKeyed(importWrite.snapshotFor(repo, fid, result.member_id, "measurements", batch),
            write = { frozen ->
                for (row in frozen.decoded<ReadingImportBatch>().rows) {
                    if (row.key in confirmedRows) continue
                    // The offline-capable wrapper, like every other measurement write in the app: a
                    // batch reviewed on a train is captured, not refused row by row. `confirmOffline`
                    // is off because one toast per row would be a stack of them — the receipt below
                    // says how many were held. Each row carries its OWN key and frozen bytes.
                    val previous = documentCaptures.firstOrNull { it.idempotencyKey == row.reviewedKey && it.failureStatus != null }
                    val rowJson = com.google.gson.Gson().toJson(row.body)
                    // Owner/availability loss ends the attempt as UNKNOWN with Retry (rows already
                    // confirmed are skipped); never a cancellation, which would leave it SUBMITTING.
                    owner.assertWritable()
                    val outcome = kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(row.key,
                        sourceDocumentId = documentId, capturedAtEpochMs = frozen.capturedAtEpochMs,
                        ownerGeneration = frozen.owner.epoch, frozenBodyJson = rowJson, userId = frozen.owner.userId,
                        familyId = frozen.owner.familyId, endpoint = frozen.owner.endpoint)) {
                        replaceReviewed(repo, previous) {
                            repo.logMeasurement(frozen.owner.familyId, row.body, confirmOffline = false,
                                frozenBodyJson = rowJson, idempotencyKey = row.key)
                        }
                    }
                    confirmedRows += row.key
                    importTally[if (outcome == com.dossiermd.data.QuickLogOutcome.SYNCED) 0 else 1]++
                }
                owner.assertWritable()
                if (importTally[1] > 0) com.dossiermd.data.QuickLogOutcome.CAPTURED else com.dossiermd.data.QuickLogOutcome.SYNCED
            },
            onSuccess = {
                val saved = importTally[0]
                val queued = importTally[1]
                submitted.forEach { row -> reviewKeys.remove(row); rowKeys.remove(row); rows.remove(row) }
                confirmedRows.clear()
                // A save reports its own result only: review is never marked automatically.
                resultMessage = listOfNotNull(
                    "Saved $saved reading${if (saved == 1) "" else "s"}.",
                    if (queued > 0) {
                        "$queued more ${if (queued == 1) "is" else "are"} saved on this device and will " +
                            "send when you're back online."
                    } else {
                        null
                    },
                ).joinToString(" ")
            })
    }
    // The document's own title, not its raw filename — "Discharge summary", not
    // "Discharge summary.pdf". A true page count needs a backend field (DocumentOut has none);
    // recorded as a follow-up rather than inferring one client-side.
    // No Back while the extraction saves — including the shell's, which a null onBack would otherwise
    // fall back to.
    CompositionLocalProvider(LocalScreenBack provides if (saving) null else LocalScreenBack.current) {
        ScreenColumn("What we read off it", onBack = if (saving) null else onLeave,
            intro = documentDisplayTitle(documentLabel),
            // "View original document" is a secondary, occasional action — moved off the body
            // (where it pushed the review cards below the fold) into an overflow menu, the same
            // pattern as LabPanelDetail's trailing options menu. "Extract lab results" stays
            // OUT of that menu: for a document that IS a lab report it may be the primary reason the
            // user opened this screen, and it is the only entry point to it anywhere in the app —
            // folding it into an icon-only "⋮" risked nobody ever finding it.
            trailing = if (doc != null) ({
                Box {
                    IconButton(onClick = { menuOpen = true }) {
                        Icon(Icons.Outlined.MoreVert, contentDescription = "Document actions")
                    }
                    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                        DropdownMenuItem(
                            text = { Text("View original document") },
                            enabled = scanGateFor(doc) == ScanGate.OPEN || scanGateFor(doc) == ScanGate.LOCAL,
                            onClick = {
                                menuOpen = false
                                originalOpen = true
                            },
                        )
                    }
                }
            }) else null,
            footer = {
                // Locked while the import is on the wire or unresolved (its frozen readings stay for Retry); a definite refusal unlocks it.
                OutlinedButton(onClick = onLeave, enabled = !importLocked) { Text("Discard") }
                if (editable) Button(onClick = ::saveReadings, enabled = !importLocked && approved > 0 && rows.none { it.include && (parseNumber(it.value) == null || (it.value2.isNotBlank() && parseNumber(it.value2) == null)) },
                    modifier = Modifier.weight(1f)) { Text(if (saving) "Saving…" else "Import $approved ${if (approved == 1) "reading" else "readings"}") }
            },
        ) {
            FormActionMessage(importWrite.error, onRetry = importWrite.retryAction,
                failureRevision = importWrite.failureRevision, onStartNewAfterReview = importWrite.startNewAction)
            documentCaptures.filter { it.failureStatus == null }.forEach { write ->
                MutedText(CaptureReceipt(write.idempotencyKey, com.dossiermd.data.QuickLogOutcome.CAPTURED).text(documentCaptures).orEmpty())
            }
            refusedReadings.forEach { refused ->
                val body = com.google.gson.Gson().fromJson(refused.bodyJson, MeasurementCreate::class.java)
                RefusedCaptureReceipt(repo, refused, "Reading refused: ${prettyMetric(body.metric_type, body.custom_metric)}", "reading",
                    reviewLabel = "Review reading", onReview = {
                        if (!importLocked && !processingDenied && refused.idempotencyKey !in reviewKeys.values) {
                            val row = ExtractRow(body.metric_type, formatDecimalInput(body.value), body.value2, body.unit.orEmpty(),
                                prettyMetric(body.metric_type, body.custom_metric), "Saved from this document", body.measured_at)
                            rows.add(row); reviewKeys[row] = refused.idempotencyKey
                        }
                        resultMessage = null
                    })
            }
            if (editable && labsOwner.allowed && labReview.canCreate && panelReadError == null) {
                // A visible, labelled affordance, not folded into the overflow menu (a review
                // fix-up): for a document that IS a lab report this may be the primary
                // reason the user opened this screen, and there is no other entry point to it
                // anywhere in the app. The label itself carries the in-progress state, so
                // "Extracting…" is actually seen rather than sitting inside a menu already closed.
                TextButton(
                    enabled = !labExtracting && !processingDenied,
                    onClick = {
                        if (!labsOwner.allowed) return@TextButton
                        labExtracting = true
                        resultMessage = null
                        scope.launch {
                            val res = runCatching {
                                labsOwner.read { repo.api.labExtractDocument(fid, documentId, DateFormatPrefs.dateStyle) }
                            }
                            labsOwner.assertCurrent()
                            currentCoroutineContext().ensureActive()
                            if (!active || processingDenied) return@launch
                            labExtracting = false
                            res.onSuccess { r ->
                                labResults = r
                                labReadError = null
                                observeReview(r.extraction_review_version)
                                if (r.candidates.isEmpty()) {
                                    resultMessage = "No results recognised. You can add lab results by hand."
                                } else {
                                    labMemberId = r.member_id
                                    labVisible = true
                                    labSeed = LabPanelSeed(
                                        panelType = r.panel_type_guess,
                                        panelName = null,
                                        collectedOn = r.collected_on,
                                        documentId = documentId,
                                        results = r.candidates,
                                    )
                                }
                            }.onFailure { if (!refuseProcessing(it)) resultMessage = readFailureMessage(it, "Could not extract lab results.") }
                        }
                    },
                ) {
                    Text(if (labExtracting) "Extracting…" else "Extract lab results")
                }
            }
            if (!processingDenied && editable && labsOwner.allowed && doc != null && labReview.canCreate && panelReadError == null) DocumentLabPanelButton(repo, session, doc) {
                // A save never changes review; it says whether the review is still open.
                resultMessage = panelSavedMessage((review.doc ?: doc)?.extraction_reviewed_at)
                labReview = labReview.saved(it)
            }
            labReview.savedPanel?.let { panel ->
                MutedText("Saved as a lab panel")
                TextButton(onClick = { showSavedPanel = !showSavedPanel }) { Text("Open saved panel") }
                if (showSavedPanel) LabPanelRow(panel, catalog = labCatalog?.getOrNull(),
                    onEdit = if (editable) ({ editSavedPanel = panel }) else null)
            }
            panelReadError?.let {
                Text(it, color = MaterialTheme.colorScheme.error)
                if (!processingDenied) TextButton(onClick = { extractionRefresh++ }) { Text("Retry extraction") }
            }
            labReadError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            labResults?.takeIf { labReview.canCreate && panelReadError == null && it.candidates.isNotEmpty() }?.let { result ->
                result.candidates.forEach { c -> MutedText("${c.analyte_label}: ${formatLabValue(c.analyte, c.value, c.unit)} ${c.unit.orEmpty()}") }
                if (editable) TextButton(onClick = {
                    if (labsOwner.allowed) {
                        labMemberId = result.member_id
                        labVisible = true
                        labSeed = LabPanelSeed(result.panel_type_guess, null, result.collected_on, documentId, result.candidates)
                    }
                }) { Text("Review ${result.candidates.size} lab result${if (result.candidates.size == 1) "" else "s"}") }
            }
            when {
                running -> CenteredLoader()
                notReady && !processingDenied -> {
                    val prepState = preparation.state(preparationScope())
                    val pending = doc?.parse_status == "pending"
                    Text(preparationMessage(prepState, pending))
                    if (editable && prepState != PreparationState.QUEUED && !pending) {
                        OutlinedButton(
                            enabled = prepState != PreparationState.SUBMITTING,
                            onClick = {
                                val key = preparationScope()
                                scope.launch {
                                    preparation.prepare(key, ::preparationScope) {
                                        repo.api.reparseDocument(fid, documentId)
                                    }
                                }
                            },
                        ) { Text(PREPARE_DOCUMENT) }
                    }
                }
                error != null -> {
                    Text(text = error ?: "", color = MaterialTheme.colorScheme.error)
                    if (!processingDenied) TextButton(onClick = { extractionRefresh++ }) { Text("Retry extraction") }
                }
                else -> {
                    val result = extract
                    if (result == null || rows.isEmpty()) {
                        MutedText(if (refusedReadings.isNotEmpty()) "Review the refused reading above." else resultMessage ?:
                            if (labReview.savedPanel != null) "Lab results are saved in the linked panel above."
                            else if (labResults?.candidates?.isNotEmpty() == true) "Lab results are ready to review above."
                            else if (labReadError != null) "You can read the original document and add lab results by hand."
                            else "No results recognised. You can read the original document and add lab results by hand.")
                    } else {
                        MutedText(
                            if (editable) "Check each reading in its context, edit anything that's off, then save. Nothing is saved until you do."
                            else "Preview of the readings detected in this document.",
                        )
                        Spacer(Modifier.height(8.dp))
                        // Shared full-text panel state: "Find in document" on a row opens it +
                        // highlights that reading's context.
                        rows.forEach { row ->
                            CandidateRow(
                                row = row,
                                repo = repo,
                                familyId = fid,
                                memberId = extract?.member_id,
                                onDismiss = { if (!importLocked) rows.remove(row) },
                                onFind = { focusContext = row.context; showText = true },
                                enabled = !importLocked,
                            )
                        }

                        Spacer(Modifier.height(8.dp))
                        if (!editable) MutedText("$VIEW_ONLY_MESSAGE — you can review these readings but not import them.")

                        resultMessage?.takeIf { refusedReadings.isEmpty() }?.let {
                            Spacer(Modifier.height(8.dp))
                            MutedText(it)
                        }

                        // Expand the full document text for context when editing a reading.
                        val preview = result.text_preview.trim()
                        if (preview.isNotEmpty()) {
                            Spacer(Modifier.height(8.dp))
                            TextButton(onClick = { showText = !showText }) {
                                Text(if (showText) "Hide document text" else "Show full document text")
                            }
                            if (showText) {
                                val idx = if (focusContext.isNotBlank()) preview.indexOf(focusContext) else -1
                                if (idx >= 0) {
                                    val hl = androidx.compose.material3.MaterialTheme.colorScheme.tertiaryContainer
                                    val annotated = androidx.compose.ui.text.buildAnnotatedString {
                                        append(preview.substring(0, idx))
                                        withStyle(
                                            androidx.compose.ui.text.SpanStyle(background = hl),
                                        ) { append(preview.substring(idx, idx + focusContext.length)) }
                                        append(preview.substring(idx + focusContext.length))
                                    }
                                    Text(annotated, style = androidx.compose.material3.MaterialTheme.typography.bodySmall)
                                } else {
                                    MutedText(preview)
                                }
                            }
                        }
                    }
                }
            }
            // The one review action, outside every suggestion branch, so it survives an
            // import, a preview error, a denied extraction and zero suggestions once metadata is
            // parsed/skipped.
            (review.doc ?: doc)?.takeIf { isReviewable(it.parse_status) }?.let { shown ->
                Spacer(Modifier.height(8.dp))
                DocumentReviewSection(
                    document = shown,
                    pin = review.pin,
                    editable = editable,
                    settling = running || labExtracting || review.reading,
                    busy = review.busy,
                    message = review.message,
                    onRefresh = { if (!running && !review.reading) extractionRefresh++ },
                    onMark = { sendReview(it) },
                    onReopen = { sendReview(reopenReviewBody()) },
                )
            }
        }
    }

    labSeed?.takeIf { labsOwner.allowed }?.let { s ->
        PersistedLabPanelDialog(repo, fid, labMemberId, labCatalog?.getOrNull(), seed = s, visible = labVisible,
            onDismiss = { labVisible = false },
            onSaved = { labsOwner.assertCurrent(); labReview = labReview.saved(it); resultMessage = panelSavedMessage((review.doc ?: doc)?.extraction_reviewed_at); labVisible = false; labSeed = null },
            session = session,
        )
    }
    editSavedPanel?.takeIf { labsOwner.allowed }?.let { panel ->
        PersistedLabPanelDialog(repo, fid, panel.member_id, labCatalog?.getOrNull(), panel = panel,
            onDismiss = { editSavedPanel = null },
            onSaved = { labsOwner.assertCurrent(); labReview = labReview.saved(it); editSavedPanel = null },
            session = session,
        )
    }
}

// Twin: iOS ParseDocumentScreen.swift. A confirmed save stays saved while a re-read catches up.
data class DocumentLabReview(val documentId: String, val panels: List<LabPanelOut>? = null, val confirmed: LabPanelOut? = null) {
    val savedPanel: LabPanelOut? get() = confirmed ?: panels?.firstOrNull { it.document_id == documentId }
    val canCreate: Boolean get() = panels != null && savedPanel == null
    fun saved(panel: LabPanelOut): DocumentLabReview = copy(confirmed = panel)
}

/** One editable, dismissable review row (the OCR/parse value made correctable). */
/** One reviewed reading frozen into the import attempt: its own key, its body, and the refused
 *  capture it replaces after review (if any). */
internal data class ReadingImportRow(val key: String, val body: MeasurementCreate, val reviewedKey: String? = null)
internal data class ReadingImportBatch(val rows: List<ReadingImportRow>)

private class ExtractRow(
    val metricType: String,
    value: String,
    value2: Double?,
    unit: String,
    val label: String,
    val context: String,
    measuredAt: String? = null,
    // Aggregate qualifier ('mean'/'min'/'max'/…): a summary statistic, not a point-in-time
    // reading — badged + excluded by default in the review UI (twin of the web reviewer).
    val qualifier: String? = null,
    // Two-reader provenance — twin of the web reviewer's ReviewRow.source/.conflict.
    val source: String = "regex",
    val conflict: String? = null,
    val confidence: Double = 1.0,
    include: Boolean = true,
) {
    val paired = metricType == "blood_pressure" || value2 != null
    var value2 by mutableStateOf(value2?.let { formatDecimalInput(it) }.orEmpty())
    var value by mutableStateOf(value)
    var unit by mutableStateOf(unit)
    // ISO datetime — each reading keeps its own (a doc can log many at different times).
    var measuredAt by mutableStateOf(measuredAt)
    val detected: Boolean = measuredAt != null
    var include by mutableStateOf(include)
}

/** A reviewed reading's instant: an aware ISO stamp as is, a naive one in the account zone. */
internal fun documentInstant(iso: String?): String? {
    val value = iso?.ifBlank { null } ?: return null
    summaryInstant(value)?.let { return it.toString() }
    // A reviewed date alone still names the account day: its midday, never today (web RangeFlag).
    val wall = if ('T' in value) value else "${value}T12:00"
    return runCatching { java.time.LocalDateTime.parse(wall).atZone(displayZone()).toInstant().toString() }.getOrNull()
}

/** Certain/Likely/Check this — the tone-coded read on how much a candidate needs a look,
 *  replacing muted prose. Boundaries match the web reviewer's confidence bands. */
private fun confidenceLabel(confidence: Double): String = when {
    confidence >= 0.9 -> "Certain"
    confidence >= 0.7 -> "Likely"
    else -> "Check this"
}

private fun confidenceTone(confidence: Double): Tone = when {
    confidence >= 0.9 -> Tone.SAGE
    confidence >= 0.7 -> Tone.MUTED
    else -> Tone.OCHRE
}

@Composable
private fun CandidateRow(
    row: ExtractRow,
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    memberId: String?,
    onDismiss: () -> Unit,
    onFind: () -> Unit = {},
    enabled: Boolean = true,
) {
    // Swipe-to-dismiss instead of a bare text button, the same gesture Documents already
    // uses for its own rows; the card still always springs back (nothing is removed by accident).
    SwipeRow(
        end = SwipeAction(label = "Dismiss", icon = Icons.Outlined.Close, tone = Tone.CLAY, onTrigger = onDismiss),
        modifier = Modifier.fillMaxWidth(),
    ) {
        SectionCard(
            title = row.label.ifBlank { prettyMetric(row.metricType, null) },
            // A low-confidence card also tints its own background, not just the tag.
            tone = if (row.confidence < 0.7) Tone.OCHRE else null,
            action = { StatusTag(confidenceLabel(row.confidence), confidenceTone(row.confidence)) },
        ) {
            Text(
                prettyMetric(row.metricType, null) + (row.qualifier?.let { " · $it" } ?: ""),
                fontWeight = FontWeight.Medium,
            )
            if (!row.qualifier.isNullOrBlank()) {
                MutedText("Summary statistic (not a point reading) — excluded by default.")
            }
            if (!row.conflict.isNullOrBlank()) {
                MutedText("Readers disagree — ${row.conflict}")
            }
            when (row.source) {
                "llm" -> MutedText("AI second reader only — not confirmed by the parser.")
                "both" -> MutedText("Both readers agree.")
            }
            if (row.context.isNotBlank()) {
                // The line the value was read from — so the reviewer can verify it in context.
                MutedText("…${row.context}…")
                TextButton(onClick = onFind, contentPadding = androidx.compose.foundation.layout.PaddingValues(0.dp)) {
                    Text("Find in document", style = androidx.compose.material3.MaterialTheme.typography.labelMedium)
                }
            }
            Row(
                modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                DecimalField(
                    value = row.value,
                    onChange = { raw, _ -> row.value = raw },
                    label = if (row.paired) "Systolic" else "Value",
                    error = if (row.include && parseNumber(row.value) == null) DECIMAL_HINT else null,
                    modifier = Modifier.weight(1f),
                    enabled = enabled,
                )
                if (row.paired) DecimalField(value = row.value2, label = "Diastolic",
                    onChange = { raw, _ -> row.value2 = raw }, modifier = Modifier.weight(1f),
                    error = if (row.include && row.value2.isNotBlank() && parseNumber(row.value2) == null) DECIMAL_HINT else null,
                    enabled = enabled)
                OutlinedTextField(
                    enabled = enabled,
                    value = row.unit,
                    onValueChange = { row.unit = it },
                    label = { Text("Unit") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                )
            }
            // Each reading keeps its own date (detected from the document where possible).
            DateField(if (row.detected) "When (from document)" else "When", row.measuredAt?.take(10) ?: "", enabled = enabled) { picked ->
                if (picked.isNotBlank()) {
                    val timePart = row.measuredAt?.drop(11)?.ifBlank { "12:00:00" } ?: "12:00:00"
                    row.measuredAt = "${picked}T$timePart"
                }
            }
            row.measuredAt?.drop(11)?.takeIf { it.isNotBlank() }?.let { MutedText("Time: $it") }
            // The candidate's own values against the delivered server policy of the person
            // it imports to, its series and its proposed date (CaptureRangeContext — web RangeFlag).
            // Informational only: Import never waits for it.
            val entered = parseNumber(row.value)?.takeIf { it.isFinite() }
            CaptureRangeContext(repo, familyId, if (entered == null || memberId == null) null else CaptureDraft(
                memberId, row.metricType, null, row.unit.ifBlank { null },
                documentInstant(row.measuredAt) ?: java.time.Instant.now().toString(),
                entered, if (row.paired) parseNumber(row.value2)?.takeIf { it.isFinite() } else null,
            ))
            // One selection toggle instead of the Import/Skip chip pair — the footer
            // button already restates the approved count, so the pair was redundant chrome.
            Row(
                modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("Import this reading", modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                Switch(checked = row.include, enabled = enabled, onCheckedChange = { row.include = it })
            }
        }
    }
}

