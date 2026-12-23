import QuickLook
import SwiftUI

// Port of android ui/ParseDocumentScreen.kt — supervised review of extracted readings.
// Pick an uploaded document → the extraction auto-runs on arrival → each candidate is
// shown with its context line and can be edited (metric/value/unit/datetime), approved
// (Import) or excluded (Skip) or dismissed → nothing is saved until the user confirms
// the batch import. Also the lab-report path: extract analytes → seed the shared
// AddLabPanelDialog.

struct ParseDocumentScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let currentSession: () -> Session?
    var preselectDocumentId: String? = nil

    @State private var selectedDocId: String?
    @State private var docs: LoadState<[DocumentOut]> = .loading
    @State private var docsRetry = 0

    var body: some View {
        let fid = session.activeFamilyId
        // The extraction preview is read-only (the backend allows it for viewers); only the
        // final save/import of readings is a write.
        let editable = canEdit(session)

        ScreenColumn("Extract from document") {
            if session.flagResolution != .resolved {
                MutedText("Checking page availability…")
            } else if !session.flag("lab_extraction") {
                // Extraction is plan-tiered: the backend extract endpoints 404 when the
                // flag is off. Web guards the /documents/extract route the same way.
                MutedText("Automatic suggestions aren't available here. You can add lab results by hand.")
            } else {
                MutedText("Pick an uploaded document; we read it and suggest measurements you can save.")
            }

            SectionCard("Documents") {
                ListState(state: docs, empty: "No documents uploaded yet.", onRetry: { docsRetry += 1 }) { (list: [DocumentOut]) in
                    ForEach(list) { doc in
                        let found = session.flag("lab_extraction") && doc.extracted_count > 0 ? " · \(doc.extracted_count) reading(s) found" : ""
                        let subtitle = doc.document_type + " · " + fmtDate(doc.document_date) + found
                        RowItem(
                            title: doc.displayName,
                            subtitle: subtitle,
                            onClick: {
                                selectedDocId = doc.id
                            }
                        )
                    }
                }
            }

            if let docId = selectedDocId ?? preselectDocumentId {
                SelectedDocumentExtraction(repo: repo, session: session, currentSession: currentSession,
                    documentId: docId, editable: editable)
                    // Metadata belongs to this exact session and selection, independently of the list.
                    .id("\(session.featureReadKey(["documents", "lab_extraction", "labs"]))|\(docId)")
            }
        }
        .loadTask(id: "\(fid)|\(docsRetry)", session: session, flags: ["documents"], currentSession: currentSession, into: $docs) { try await repo.api.documents(fid) }
    }
}

// The review owns transient derived content only; originals, saved panels and captures stay separate.
// Twins: Android ParseDocumentScreen ↔ web ParseDocumentPage refusal/request lifecycle.
struct DocumentProcessingReview {
    var extract: DocumentExtract?
    var rows: [ExtractRow] = []
    var labResults: DocumentLabExtract?
    var labSeed: LabPanelSeed?
    var showText = false
    var focusContext = ""
    private(set) var denial: String?
    private(set) var requestID = UUID()
    private(set) var labExtracting = false
    private var active = true

    func accepts(_ request: UUID) -> Bool { active && denial == nil && request == requestID }
    mutating func begin() -> UUID { active = true; requestID = UUID(); labExtracting = false; return requestID }
    mutating func invalidate() { active = false; requestID = UUID(); labExtracting = false }
    mutating func beginLabExtraction() -> UUID? {
        guard accepts(requestID), !labExtracting else { return nil }
        labExtracting = true
        return requestID
    }
    mutating func finishLabExtraction(_ request: UUID) {
        // A retired response must not clear a newer request's busy state.
        if request == requestID { labExtracting = false }
    }
    mutating func refuse(_ error: Error, request: UUID) -> String? {
        guard accepts(request), let message = privateProcessingMessage(error) else { return nil }
        denial = message
        labExtracting = false
        extract = nil; rows = []; labResults = nil; labSeed = nil
        showText = false; focusContext = ""
        return message
    }
}

// TWIN: Android ParseDocumentScreen.selected / web ParseDocumentPage. The capped picker
// cannot establish selected-document availability. A benign metadata refresh keeps the
// review subtree mounted; ExtractSection retires member/privacy/scan changes itself.
private struct SelectedDocumentExtraction: View {
    let repo: DossierMDRepository
    let session: Session
    let currentSession: () -> Session?
    let documentId: String
    let editable: Bool
    @State private var selected: LoadState<DocumentOut> = .loading
    @State private var refresh = 0

    var body: some View {
        Group {
            if selected.isLoading {
                CenteredLoader().frame(height: 60)
            } else if let doc = selected.value, doc.id == documentId {
                // No suggestions load for these two, but a parsed/skipped document can still
                // be marked reviewed (web ParseDocumentPage renders its review section the same way).
                if doc.exclude_from_processing {
                    MutedText("This document is kept private and isn't read automatically.")
                    if session.flag("lab_extraction") {
                        MetadataDocumentReview(repo: repo, session: session, currentSession: currentSession, doc: doc, editable: editable)
                    }
                } else if scanGateFor(doc) != .OPEN {
                    MutedText(scanGateHint(scanGateFor(doc), fileAvailable: doc.file_available) ?? SCAN_PENDING_HINT)
                    if session.flag("lab_extraction") {
                        MetadataDocumentReview(repo: repo, session: session, currentSession: currentSession, doc: doc, editable: editable)
                    }
                } else if session.flag("lab_extraction") {
                    ExtractSection(repo: repo, session: session, currentSession: currentSession,
                        documentId: documentId, documentLabel: doc.displayName, doc: doc, editable: editable)
                } else if editable, session.flag("labs") {
                    DocumentLabPanelButton(repo: repo, fid: session.activeFamilyId, doc: doc,
                        session: session, currentSession: currentSession)
                }
            } else {
                MutedText("This document couldn't be loaded. Try again.")
                Button("Try again") {
                    guard session.permitsCurrentRead(["documents"], currentSession: currentSession) else { return }
                    refresh += 1
                }.buttonStyle(.bordered)
            }
        }
        .loadTask(id: "\(documentId)|\(refresh)", session: session, flags: ["documents"], currentSession: currentSession, into: $selected) {
            try await repo.api.document(session.activeFamilyId, documentId)
        }
    }
}

struct ExtractSection: View {
    let repo: DossierMDRepository
    let session: Session
    let currentSession: () -> Session?
    private var fid: String { session.activeFamilyId }
    let documentId: String
    let documentLabel: String
    var doc: DocumentOut? = nil
    var editable: Bool = true

    @State private var mounted = true
    @State private var lifetime = UUID()
    @State private var jobs: [Task<Void, Never>] = []
    @State private var processing = DocumentProcessingReview()
    @State private var running = true
    @State private var error: String?
    // No stored text — an answer, never retried or prepared automatically.
    @State private var notReady = false
    @State private var preparation = DocumentPreparationAction()
    private var preparationScope: String { preparationKey(LocalPHI.generation, fid, documentId) }

    // ONE retained keyed attempt for the reviewed batch: each row keeps its own key and frozen
    // bytes, a row already confirmed is never resent, and Retry resends the rest unchanged.
    // TWIN: Android ParseDocumentScreen.kt importWrite / ReadingImportBatch.
    @State private var importSubmit = CreateSubmit()
    @State private var rowKeys: [UUID: String] = [:]
    @StateObject private var importProgress = ReadingImportProgress()
    @State private var resultMessage: String?

    // Editable, dismissable review rows derived from the candidates.
    @StateObject private var captures = PendingCaptures()
    @State private var reviewKeys: [UUID: String] = [:]

    // Review is never marked automatically. Each load (the first, "Refresh suggestions",
    // "Retry extraction") re-reads the document LIVE (rawApi: never the offline vault) BEFORE the
    // suggestions and pins its version; a suggestion stamped with another version retires the
    // pin. Saves never touch it. The write goes over rawApi too: never queued, never retried.
    // A denied extraction keeps the review (the server marks any parsed/skipped document); a
    // refresh then re-reads only the document. State and write: `DocumentReviewModel`.
    // TWIN: Android ParseDocumentScreen ExtractSection / web ParseDocumentPage review pin.
    @StateObject private var review = DocumentReviewModel()

    // Shared full-text panel state: "Find in document" on a row opens it + highlights
    // that reading's context.

    // Lab-report path: extract analytes → seed the shared lab-panel dialog.
    @State private var labReview = DocumentLabReview(documentId: "")
    @State private var panelReadError: String?
    @State private var refresh = 0
    @State private var editSavedPanel: LabPanelOut?
    @State private var labReadError: String?
    @State private var labDialogTicket = UUID()
    @State private var labVisible = false
    @State private var labMemberId = ""
    @State private var labCatalog: LoadState<LabCatalog> = .loading

    // The original opens in the same actionless renderer as the document library.
    @State private var originalOpen = false

    var body: some View {
        let ticket = lifetime
        let documentCaptures = captures.current(repo).writes.filter { $0.familyId == fid && $0.kind == "measurement" && $0.sourceDocumentId == documentId }
        let refusedReadings = documentCaptures.filter { $0.failureStatus != nil }
        SectionCard("Extract: \(documentLabel)") {
            ForEach(documentCaptures.filter { $0.failureStatus == nil }, id: \.idempotencyKey) { write in
                if let text = CaptureReceipt(key: write.idempotencyKey, outcome: .CAPTURED).text(documentCaptures) { MutedText(text) }
            }
            ForEach(refusedReadings, id: \.idempotencyKey) { refused in
                RefusedCaptureReceipt(repo: repo, write: refused, title: "Reading refused", noun: "reading",
                    reviewLabel: "Review reading", onReview: {
                        guard admitted(ticket, write: true) else { return }
                        guard !reviewKeys.values.contains(refused.idempotencyKey),
                              let body = try? JSONDecoder().decode(MeasurementCreate.self, from: Data(refused.bodyJson.utf8)) else { return }
                        let row = ExtractRow(metricType: body.metric_type, value: formatDecimalInput(body.value), value2: body.value2,
                            unit: body.unit ?? "", label: prettyMetric(body.metric_type, body.custom_metric), context: "Saved from this document", measuredAt: body.measured_at)
                        processing.rows.append(row); reviewKeys[row.id] = refused.idempotencyKey; resultMessage = nil
                    })
            }
            if let doc {
                Button {
                    guard admitted(ticket) else { return }
                    originalOpen = true
                } label: {
                    Text("View original document")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(scanGateFor(doc) == .CHECKING || scanGateFor(doc) == .REMOVED)
            }
            if editable && session.flag("labs") && labReview.canCreate && panelReadError == nil {
                Button {
                    extractLabs(ticket)
                } label: {
                    Text(processing.labExtracting ? "Extracting…" : "Extract lab results")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(processing.labExtracting || processing.denial != nil)
            }
            if processing.denial == nil, editable, session.flag("labs"), labReview.canCreate, panelReadError == nil, let doc, !doc.exclude_from_processing {
                DocumentLabPanelButton(repo: repo, fid: fid, doc: doc, session: session, currentSession: currentSession) { saved in
                    guard admitted(ticket, labs: true, write: true) else { return }
                    // A save never changes review; it says whether the review is still open.
                    resultMessage = panelSavedMessage(reviewedAt: (review.doc ?? doc)?.extraction_reviewed_at)
                    labReview.saved(saved)
                }
            }
            if session.flag("labs") {
                DocumentLabPanelList(review: labReview, editable: editable && processing.denial == nil, catalog: labCatalog.value) { panel in
                    guard admitted(ticket, labs: true) else { return }
                    editSavedPanel = panel
                }
            }
            if let panelReadError {
                Text(panelReadError).foregroundStyle(Color.brandDestructive)
                // Re-reads only the panel list, never the extraction.
                Button("Try again") { Task { await readLinkedPanels(ticket) } }.buttonStyle(.bordered)
            }
            if processing.denial == nil, editable, session.flag("labs"), labReview.canAddAnother, let doc, !doc.exclude_from_processing {
                DocumentLabPanelButton(repo: repo, fid: fid, doc: doc, session: session, currentSession: currentSession, label: ADD_ANOTHER_LAB_PANEL) { saved in
                    guard admitted(ticket, labs: true, write: true) else { return }
                    resultMessage = panelSavedMessage(reviewedAt: (review.doc ?? doc)?.extraction_reviewed_at)
                    labReview.saved(saved)
                }
            }
            if let labReadError { Text(labReadError).foregroundStyle(Color.brandDestructive) }
            if session.flag("labs"), labReview.canCreate, panelReadError == nil, let labs = processing.labResults, !labs.candidates.isEmpty {
                ForEach(Array(labs.candidates.enumerated()), id: \.offset) { _, c in
                    MutedText("\(c.analyte_label): \(c.value_text ?? formatLabValue(c.analyte, c.value, c.unit)) \(c.unit ?? "")")
                }
                if editable {
                    Button("Review \(labs.candidates.count) lab result\(labs.candidates.count == 1 ? "" : "s")") {
                        guard admitted(ticket, labs: true, write: true) else { return }
                        labMemberId = labs.member_id
                        labVisible = true
                        processing.labSeed = LabPanelSeed(panelType: labs.panel_type_guess, panelName: nil,
                            collectedOn: labs.collected_on, documentId: documentId, results: labs.candidates)
                    }.buttonStyle(.bordered)
                }
            }
            if running {
                CenteredLoader()
                    .frame(height: 60)
            } else if notReady, processing.denial == nil {
                let prepState = preparation.state(preparationScope)
                let pending = doc?.parse_status == "pending"
                Text(preparationMessage(prepState, documentPending: pending))
                    .font(.subheadline)
                if editable, prepState != .queued, !pending {
                    Button(PREPARE_DOCUMENT) {
                        let key = preparationScope
                        Task {
                            _ = try? await preparation.prepare(key, currentKey: { preparationScope }) {
                                _ = try await repo.api.reparseDocument(fid, documentId)
                            }
                        }
                    }
                    .buttonStyle(.bordered)
                    .disabled(prepState == .submitting)
                }
            } else if let error = processing.denial ?? error {
                Text(error)
                    .font(.subheadline)
                    .foregroundStyle(Color.brandDestructive)
                // A failed or mismatched read can be asked again (twin: Android ParseDocumentScreen's
                // error branch); a processing denial cannot.
                if processing.denial == nil { Button("Retry extraction") { guard admitted(ticket) else { return }; refresh += 1 }.buttonStyle(.bordered) }
            } else if processing.extract == nil || processing.rows.isEmpty {
                MutedText(refusedReadings.isEmpty ?
                    (!labReview.linked.isEmpty ? "Lab results are saved in the linked panel above." : processing.labResults?.candidates.isEmpty == false ? "Lab results are ready to review above." : labReadError != nil ? "You can read the original document and add lab results by hand." : "No results recognised. You can read the original document and add lab results by hand.") : "Review the refused reading above.")
            } else if let result = processing.extract {
                MutedText(
                    editable
                        ? "Check each reading in its context, edit anything that's off, then save. Nothing is saved until you do."
                        : "Preview of the readings detected in this document."
                )
                ForEach($processing.rows) { $row in
                    CandidateRow(
                        row: $row,
                        repo: repo,
                        familyId: fid,
                        memberId: doc?.member_id,
                        onDismiss: { guard admitted(ticket) else { return }; processing.rows.removeAll { $0.id == row.id } },
                        onFind: {
                            guard admitted(ticket) else { return }
                            processing.focusContext = row.context
                            processing.showText = true
                        }
                    )
                    .disabled(importSubmit.editsLocked)
                }
                FormActionMessage(error: importSubmit.error,
                    onRetry: importSubmit.canRetry ? { if let snapshot = importSubmit.snapshot { sendImport(snapshot) } } : nil,
                    retryEnabled: !importSubmit.saving, failureRevision: importSubmit.failureRevision,
                    onStartNewAfterReview: importSubmit.phase == .PARKED ? { importSubmit.startNewAfterReview(); importProgress.reset() } : nil)

                let approved = processing.rows.filter { $0.include }.count
                // Importing readings is a write — viewers can preview but not save.
                if !editable {
                    MutedText("\(VIEW_ONLY_MESSAGE) — you can review these readings but not import them.")
                } else {
                    Button {
                        importReadings(result, ticket)
                    } label: {
                        Text(importSubmit.saving ? "Saving…" : "Import \(approved) reading(s)")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(importSubmit.editsLocked || approved == 0 || processing.rows.contains { $0.include && parseNumber($0.value) == nil })
                }

                if refusedReadings.isEmpty, let resultMessage {
                    MutedText(resultMessage)
                }

                // Expand the full document text for context when editing a reading.
                let preview = result.text_preview.trimmingCharacters(in: .whitespacesAndNewlines)
                if !preview.isEmpty {
                    Button(processing.showText ? "Hide document text" : "Show full document text") {
                        guard admitted(ticket) else { return }
                        processing.showText.toggle()
                    }
                    .font(.subheadline)
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandPrimary)
                    if processing.showText {
                        let annotated: AttributedString? = {
                            guard !processing.focusContext.isEmpty else { return nil }
                            var attr = AttributedString(preview)
                            guard let range = attr.range(of: processing.focusContext) else { return nil }
                            attr[range].backgroundColor = Color.brandAccent
                            return attr
                        }()
                        if let annotated {
                            Text(annotated)
                                .font(.footnote)
                        } else {
                            MutedText(preview)
                        }
                    }
                }
            }
            // The lab path's message ("No recognisable lab results…" / the panel-saved line)
            // must surface even when the document produced no measurement rows (the branch
            // above only renders `resultMessage` alongside rows).
            if refusedReadings.isEmpty, (running || error != nil || processing.rows.isEmpty), let resultMessage {
                MutedText(resultMessage)
            }
            // The one review action, outside every suggestion branch, so it survives an
            // import, a preview error, a denied extraction and zero suggestions once metadata is
            // parsed/skipped.
            if let shown = review.doc ?? doc, isReviewable(shown.parse_status) {
                DocumentReviewSection(document: shown, pin: review.pin, editable: editable && session.canEdit,
                    settling: running || processing.labExtracting || review.reading, busy: review.busy,
                    message: review.message,
                    onRefresh: { guard admitted(ticket), !running, !review.reading else { return }; refresh += 1 },
                    onMark: { sendReview($0, ticket) },
                    onReopen: { sendReview(reopenReviewBody(), ticket) })
            }
        }
        .onAppear { mounted = true }
        .onDisappear {
            processing.invalidate()
            mounted = false; lifetime = UUID(); jobs.forEach { $0.cancel() }; jobs = []
            processing.rows = []; processing.extract = nil; processing.labResults = nil; processing.labSeed = nil; labVisible = false; labDialogTicket = UUID(); processing.showText = false
            processing.focusContext = ""; originalOpen = false; resultMessage = nil; editSavedPanel = nil
            running = false; review.reset()
        }
        .onChange(of: "\(session.featureReadKey(["documents", "lab_extraction", "labs"]))|\(fid)|\(documentId)|\(doc?.member_id ?? "")|\(doc?.exclude_from_processing.description ?? "unknown")|\(doc?.scan_status ?? "")") { _, _ in
            processing.invalidate()
            lifetime = UUID(); labDialogTicket = UUID(); jobs.forEach { $0.cancel() }; jobs = []
            processing.rows = []; processing.extract = nil; processing.labResults = nil; processing.labSeed = nil; labVisible = false; processing.showText = false
            processing.focusContext = ""; originalOpen = false; resultMessage = nil; editSavedPanel = nil
            running = false; review.reset()
        }
        .observeCaptures(repo, captures, "\(fid)|\(documentId)")
        .task(id: "\(lifetime)|\(session.featureReadKey(["documents", "lab_extraction", "labs"]))|\(documentId)|\(doc?.exclude_from_processing.description ?? "unknown")|\(doc?.scan_status ?? "")|\(refresh)") {
            // After a denial "Refresh suggestions" re-reads only the document: no preview is retried.
            guard processing.denial == nil else {
                guard admitted(ticket) else { return }
                await repinReview(ticket)
                return
            }
            let request = processing.begin()
            running = true
            defer { if !Task.isCancelled && ticket == lifetime { running = false } }
            error = nil
            notReady = false
            processing.extract = nil
            resultMessage = nil
            processing.rows = []
            processing.labResults = nil
            labReadError = nil
            panelReadError = nil
            if labReview.documentId != documentId { labReview = DocumentLabReview(documentId: documentId) }
            guard admitted(ticket) else { running = false; return }
            if doc?.exclude_from_processing == true {
                error = "This document is kept private and isn't read automatically."
                running = false
                return
            }
            // Only a document the server could mark (parsed/skipped) opens a review. A failed read
            // leaves the version unknown, which never sends.
            await repinReview(ticket)
            guard !Task.isCancelled, admitted(ticket), processing.denial == nil else { return }
            if session.flag("labs") {
                await readLinkedPanels(ticket)
                guard !Task.isCancelled else { return }
            }
            do {
                guard admitted(ticket), processing.accepts(request) else { return }
                let result = try await previewRead(ticket) { try await repo.api.extractDocument(fid, documentId, dateFormat: DateFormatPrefs.dateStyle) }
                guard admitted(ticket), processing.accepts(request) else { return }
                guard result.member_id == doc?.member_id else {
                    error = "This document's person changed. Try again."; return
                }
                processing.extract = result
                review.observe(result.extraction_review_version)
                processing.rows = byNeedsAttention(result.candidates.map(ExtractRow.init(candidate:)))
                if session.flag("labs") {
                    do {
                        guard processing.accepts(request), admitted(ticket, labs: true) else { return }
                        let labs = try await previewRead(ticket, labs: true) { try await repo.api.labExtractDocument(fid, documentId, dateFormat: DateFormatPrefs.dateStyle) }
                        guard processing.accepts(request), admitted(ticket, labs: true), labs.member_id == doc?.member_id else { return }
                        processing.labResults = labs
                        review.observe(labs.extraction_review_version)
                    } catch is CancellationError { return }
                    catch {
                        guard processing.accepts(request), admitted(ticket, labs: true) else { return }
                        if let denial = processing.refuse(error, request: request) {
                            self.error = denial; reviewKeys = [:]; labReadError = nil; resultMessage = nil; labDialogTicket = UUID()
                        } else { labReadError = readFailureMessage(error, "Couldn't check lab results. Try again.") }
                    }
                }
            } catch is CancellationError {
                return
            } catch {
                // The mapped scan sentence on an exact 409/410, never the raw `file_scan_pending`
                // detail; anything else the plain sentence (twin: Android ExtractSection).
                guard processing.accepts(request), admitted(ticket) else { return }
                let denial = processing.refuse(error, request: request)
                if denial == nil, isExtractionNotReady(error) {
                    notReady = true
                    running = false
                    return
                }
                self.error = denial ?? readFailureMessage(error, "Could not read this document.")
                if processing.denial != nil { reviewKeys = [:]; labReadError = nil; resultMessage = nil; labDialogTicket = UUID() }
            }
            running = false
        }
        .loadTask(id: fid, session: session, flags: ["documents", "labs", "lab_extraction"], currentSession: currentSession, into: $labCatalog) {
            guard admitted(ticket, labs: true) else { throw CancellationError() }
            return try await repo.api.labCatalog(fid)
        }
        .sheet(isPresented: $originalOpen) {
            if let doc {
                NavigationStack {
                    ScrollView { DocumentPreviewCard(repo: repo, familyId: fid, doc: doc,
                                                     allowDicom: session.flag("imaging_viewer")) }
                        .navigationTitle(doc.displayName)
                        .toolbar { Button("Close") { originalOpen = false } }
                }
            }
        }
        .background {
            if session.flag("labs"), let s = processing.labSeed {
                let panelTicket = labDialogTicket
                AddLabPanelDialog(repo: repo, familyId: fid, isPresented: $labVisible,
                    memberId: labMemberId,
                    catalog: labCatalog.value,
                    onDismiss: { labVisible = false },
                    onSave: { create, createKey in
                        // The dialog owns the busy guard and says why a save failed; a throw keeps
                        // the extracted rows open for a retry under the same key.
                        guard panelTicket == labDialogTicket, processing.labSeed != nil, admitted(ticket, labs: true, write: true) else { throw CancellationError() }
                        let saved = try await repo.api.createLabPanel(fid, idempotencyKey: createKey, bodyJson: formWriteBody(create))
                        try formWriteCheckCurrent(repo)
                        guard panelTicket == labDialogTicket, processing.labSeed != nil, admitted(ticket, labs: true, write: true) else { throw CancellationError() }
                        labReview.saved(saved)
                        resultMessage = panelSavedMessage(reviewedAt: (review.doc ?? doc)?.extraction_reviewed_at)
                        labVisible = false; processing.labSeed = nil
                        labDialogTicket = UUID()
                    },
                    seed: s
                )
                .id(panelTicket)
            }
        }
        .sheet(item: $editSavedPanel) { panel in
            AddLabPanelDialog(memberId: panel.member_id, catalog: labCatalog.value,
                onDismiss: { editSavedPanel = nil }, onSave: { _, _ in }, panel: panel,
                onUpdate: { update in
                    guard editSavedPanel?.id == panel.id, admitted(ticket, labs: true, write: true) else { throw CancellationError() }
                    try session.assertCurrentWrite(["documents", "labs", "lab_extraction"], currentSession: currentSession)
                    let saved = try await repo.api.updateLabPanel(fid, panel.id, update)
                    guard editSavedPanel?.id == panel.id, admitted(ticket, labs: true, write: true) else { throw CancellationError() }
                    labReview.saved(saved)
                    editSavedPanel = nil
                })
        }
    }

    @MainActor private func previewRead<T>(_ ticket: UUID, labs: Bool = false,
        _ operation: @escaping @MainActor () async throws -> T) async throws -> T {
        guard processing.denial == nil, admitted(ticket, labs: labs) else { throw CancellationError() }
        guard let value = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
            try await MainActor.run {
                guard processing.denial == nil, admitted(ticket, labs: labs) else { throw CancellationError() }
            }
            return try await operation()
        }) else { throw URLError(.timedOut) }
        guard processing.denial == nil, admitted(ticket, labs: labs) else { throw CancellationError() }
        return value
    }

    /// The family's WHOLE panel history (never one person's); an incomplete read is a failure,
    /// which offers no create. Also the panel-only "Try again": it never re-reads the extraction.
    @MainActor private func readLinkedPanels(_ ticket: UUID) async {
        guard admitted(ticket, labs: true) else { return }
        panelReadError = nil
        do {
            let api = repo.api, family = fid
            guard let panels = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
                try await api.labPanelHistory(family).completeOrThrow()
            }) else { throw URLError(.timedOut) }
            guard admitted(ticket, labs: true) else { return }
            labReview.panels = panels
        } catch is CancellationError { return }
        catch { guard admitted(ticket, labs: true) else { return }; panelReadError = SAVED_PANELS_READ_FAILED }
    }

    private func admitted(_ ticket: UUID, labs: Bool = false, write: Bool = false) -> Bool {
        guard mounted, ticket == lifetime, session.featureFlagsLive,
              session.permitsCurrentRead(["documents", "lab_extraction"] + (labs ? ["labs"] : []), currentSession: currentSession),
              let doc, doc.id == documentId, !doc.exclude_from_processing, scanGateFor(doc) == .OPEN,
              !write || (editable && session.canEdit && processing.denial == nil) else { return false }
        return true
    }

    /// Start a new pinned review from a LIVE document read (rawApi: never the offline vault).
    @MainActor private func repinReview(_ ticket: UUID) async {
        let api = repo.rawApi, family = fid, id = documentId
        await review.repin(documentId: id, parseStatus: (review.doc ?? doc)?.parse_status,
            read: { try await api.document(family, id) }, accept: { admitted(ticket) })
    }

    /// "Mark review complete" / "Reopen review": one bounded PATCH over rawApi (never the offline
    /// queue), never retried — `DocumentReviewModel.send`. A denied extraction does not block it.
    private func sendReview(_ body: DocumentUpdate, _ ticket: UUID) {
        guard admitted(ticket), editable, session.canEdit,
              (try? session.assertCurrentWrite(["documents", "lab_extraction"], currentSession: currentSession)) != nil else { return }
        let api = repo.rawApi, family = fid, id = documentId
        if let job = review.send(body, write: { try await api.updateDocument(family, id, body) },
                                 owns: { ticket == lifetime }, accept: { admitted(ticket) }) {
            jobs.append(job)
        }
    }

    private func extractLabs(_ ticket: UUID) {
        guard admitted(ticket, labs: true, write: true) else { return }
        guard let request = processing.beginLabExtraction() else { return }
        resultMessage = nil
        jobs.append(Task {
            defer { processing.finishLabExtraction(request) }
            do {
                guard processing.accepts(request), admitted(ticket, labs: true, write: true) else { return }
                let r = try await previewRead(ticket, labs: true) { try await repo.api.labExtractDocument(fid, documentId, dateFormat: DateFormatPrefs.dateStyle) }
                guard processing.accepts(request), admitted(ticket, labs: true, write: true), r.member_id == doc?.member_id else { return }
                processing.labResults = r
                labReadError = nil
                review.observe(r.extraction_review_version)
                if r.candidates.isEmpty {
                    resultMessage = "No results recognised. You can add lab results by hand."
                } else {
                    labMemberId = r.member_id
                    labVisible = true
                    processing.labSeed = LabPanelSeed(
                        panelType: r.panel_type_guess,
                        panelName: nil,
                        collectedOn: r.collected_on,
                        documentId: documentId,
                        results: r.candidates
                    )
                }
            } catch is CancellationError { return }
            catch {
                guard processing.accepts(request), admitted(ticket, labs: true, write: true) else { return }
                if let denial = processing.refuse(error, request: request) {
                    self.error = denial; reviewKeys = [:]; labReadError = nil; resultMessage = nil; running = false; labDialogTicket = UUID()
                } else { resultMessage = readFailureMessage(error, "Could not extract lab results.") }
            }
        })
    }

    private func importReadings(_ result: DocumentExtract, _ ticket: UUID) {
        guard admitted(ticket, write: true), !importSubmit.editsLocked else { return }
        // Snapshot approved values at confirmation; later edits cannot alter an in-flight batch.
        let selected = processing.rows.filter { $0.include }.map { ($0, parseNumber($0.value)) }
        guard selected.allSatisfy({ $0.1 != nil }) else { resultMessage = DECIMAL_HINT; return }
        if importSubmit.snapshot == nil { importProgress.reset() }
        resultMessage = nil
        do {
            var keys = rowKeys
            let batch = ReadingImportBatch(rows: try selected.map { row, value in
                let key = keys[row.id] ?? UUID().uuidString
                keys[row.id] = key
                let body = MeasurementCreate(member_id: result.member_id, metric_type: row.metricType,
                    value: value!, value2: row.value2, unit: row.unit.isEmpty ? nil : row.unit,
                    measured_at: (row.measuredAt?.isEmpty ?? true) ? nil : row.measuredAt,
                    source: "lab_import", document_id: documentId, overwrite: true)
                return ReadingImportRow(key: key, rowId: row.id.uuidString,
                    bodyJson: String(decoding: try JSONEncoder().encode(body), as: UTF8.self), reviewedKey: reviewKeys[row.id])
            })
            rowKeys = keys
            sendImport(try formWriteSnapshot(batch, owner: formWriteOwner(repo, fid, result.member_id, "measurements"), submit: importSubmit))
        } catch { importSubmit.end(formWriteFailureMessage(error, "Couldn't save these readings.")) }
    }

    /// The ONE sender for Import and its Retry (a closure, so both resend this exact frozen batch).
    /// The offline-capable wrapper, like every other measurement write in the app: a batch reviewed
    /// on a train is captured, not refused row by row. `confirmOffline` is off because one toast per
    /// row would be a stack of them — the receipt below says how many were held. Each row carries its
    /// OWN key and frozen bytes; a reviewed refusal is replaced by that row's new intent. Every row
    /// re-checks this section's admission (document, flags, write role) before it is sent.
    private var sendImport: (WriteSnapshot) -> Void { { proposal in
        let ticket = lifetime
        guard admitted(ticket, write: true), formWriteCurrent(proposal, repo: repo),
              let frozen = importSubmit.begin(snapshot: proposal) else { return }
        let documentCaptures = captures.current(repo).writes
        let progress = importProgress
        let sourceDocument = documentId
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                for row in try snapshot.decoded(ReadingImportBatch.self).rows {
                    if await MainActor.run(body: { progress.confirmed.contains(row.key) }) { continue }
                    try await MainActor.run {
                        guard admitted(ticket, write: true) else { throw CancellationError() }
                        try session.assertCurrentWrite(["documents", "lab_extraction"], currentSession: currentSession)
                    }
                    let previous = documentCaptures.first { $0.idempotencyKey == row.reviewedKey && $0.failureStatus != nil }
                    let body = try JSONDecoder().decode(MeasurementCreate.self, from: Data(row.bodyJson.utf8))
                    let outcome = try await CaptureIdentity.$idempotencyKey.withValue(row.key) {
                        try await CaptureIdentity.$frozenBodyJson.withValue(row.bodyJson) {
                            try await CaptureIdentity.$sourceDocumentId.withValue(sourceDocument) {
                                try await replaceReviewed(repo, previous) {
                                    try await repo.logMeasurement(snapshot.owner.familyId, body, frozenBodyJson: row.bodyJson,
                                        confirmOffline: false, idempotencyKey: row.key)
                                }
                            }
                        }
                    }
                    await MainActor.run { progress.record(row.key, synced: outcome == .SYNCED) }
                }
                let held = await MainActor.run { progress.queued > 0 }
                return held ? .CAPTURED : .SYNCED
            }
            guard importSubmit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            importSubmit.end(outcome: result.outcome, error: result.error)
            guard result.outcome != nil, admitted(ticket, write: true), let batch = try? frozen.decoded(ReadingImportBatch.self) else { return }
            let saved = progress.saved, queued = progress.queued
            let submitted = Set(batch.rows.map(\.rowId))
            for row in processing.rows where submitted.contains(row.id.uuidString) {
                reviewKeys.removeValue(forKey: row.id); rowKeys.removeValue(forKey: row.id)
            }
            processing.rows.removeAll { submitted.contains($0.id.uuidString) }
            progress.reset()
            // A save reports its own result only: review is never marked automatically.
            var message = "Saved \(saved) reading\(saved == 1 ? "" : "s")."
            if queued > 0 { message += " \(queued) more \(queued == 1 ? "is" : "are") saved on this device and will send when you're back online." }
            guard admitted(ticket, write: true) else { return }
            resultMessage = message
        }
    } }
}

/// One reviewed reading in an import attempt: its own key and frozen request bytes.
/// TWIN: Android ParseDocumentScreen.kt ReadingImportRow.
struct ReadingImportRow: Codable, Equatable {
    let key: String
    let rowId: String
    let bodyJson: String
    let reviewedKey: String?
}

/// The frozen batch one Import confirmation sends. TWIN: Android ReadingImportBatch.
struct ReadingImportBatch: Codable, Equatable {
    let rows: [ReadingImportRow]
}

/// The confirmed rows of one reviewed import attempt, kept across its Retry so a row that already
/// landed is never resent. TWIN: Android ParseDocumentScreen.kt confirmedRows / importTally.
@MainActor final class ReadingImportProgress: ObservableObject {
    private(set) var confirmed: Set<String> = []
    private(set) var saved = 0
    private(set) var queued = 0
    func record(_ key: String, synced: Bool) {
        guard confirmed.insert(key).inserted else { return }
        if synced { saved += 1 } else { queued += 1 }
    }
    func reset() { confirmed = []; saved = 0; queued = 0 }
}

/// A reviewed reading's instant: an aware ISO stamp as is, a naive one in the account zone.
func documentInstant(_ iso: String?) -> String? {
    guard let iso, !iso.isEmpty else { return nil }
    if isoMillis(iso) != nil { return iso }
    // A naive "yyyy-MM-ddTHH:mm[:ss]" wall time, read in the Gregorian calendar and account zone
    // (the `isoAtLocal` pattern), so no locale or device calendar can shift it.
    // A reviewed date alone still names the account day: its midday, never today (web RangeFlag).
    let wall = iso.contains("T") ? iso : "\(iso)T12:00"
    let halves = wall.split(separator: "T", omittingEmptySubsequences: false)
    guard halves.count == 2 else { return nil }
    let d = halves[0].split(separator: "-", omittingEmptySubsequences: false).map { Int($0) }
    let t = halves[1].split(separator: ":", omittingEmptySubsequences: false).map { Int($0) }
    guard d.count == 3, (2...3).contains(t.count), !d.contains(nil), !t.contains(nil) else { return nil }
    var comps = DateComponents()
    comps.year = d[0]; comps.month = d[1]; comps.day = d[2]
    comps.hour = t[0]; comps.minute = t[1]; comps.second = t.count == 3 ? t[2] : 0
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = displayZone()
    guard comps.isValidDate(in: cal), let date = cal.date(from: comps) else { return nil }
    return ISO8601DateFormatter().string(from: date)
}

/// One editable, dismissable review row (the OCR/parse value made correctable).
struct ExtractRow: Identifiable {
    let id = UUID()
    let metricType: String
    var value: String
    let value2: Double?
    var unit: String
    let label: String
    let context: String
    // ISO datetime — each reading keeps its own (a doc can log many at different times).
    var measuredAt: String?
    let detected: Bool
    // Aggregate qualifier ('mean'/'min'/'max'/…): a summary statistic, not a point-in-time
    // reading — badged + excluded by default in the review UI (twin of the web reviewer).
    let qualifier: String?
    // Two-reader provenance — twin of the web reviewer's ReviewRow.source/.conflict.
    let source: String
    let conflict: String?
    var include: Bool

    init(
        metricType: String,
        value: String,
        value2: Double?,
        unit: String,
        label: String,
        context: String,
        measuredAt: String? = nil,
        qualifier: String? = nil,
        source: String = "regex",
        conflict: String? = nil,
        include: Bool = true
    ) {
        self.metricType = metricType
        self.value = value
        self.value2 = value2
        self.unit = unit
        self.label = label
        self.context = context
        self.measuredAt = measuredAt
        self.detected = measuredAt != nil
        self.qualifier = qualifier
        self.source = source
        self.conflict = conflict
        self.include = include
    }

    init(candidate c: ExtractedMeasurement) {
        self.init(
            metricType: c.metric_type,
            value: formatDecimalInput(c.value),
            value2: c.value2,
            unit: c.unit ?? "",
            label: c.label,
            context: c.context,
            measuredAt: c.measured_at,
            qualifier: c.qualifier,
            source: c.source ?? "regex",
            conflict: c.conflict,
            // A summary statistic isn't a point reading — default it to Skip. A reading only the
            // AI second reader saw is likewise unconfirmed: it must be opted IN, never out of.
            include: c.qualifier == nil && c.source != "llm"
        )
    }
}

/// Disagreements first, then unconfirmed second-reader guesses, then the rest, each group in
/// document order. Twin: web `byNeedsAttention` ↔ Android ParseDocumentScreen's `ordered`.
func byNeedsAttention(_ rows: [ExtractRow]) -> [ExtractRow] {
    func rank(_ r: ExtractRow) -> Int { r.conflict != nil ? 0 : r.source == "llm" ? 1 : 2 }
    return (0...2).flatMap { group in rows.filter { rank($0) == group } }
}

private struct CandidateRow: View {
    @Binding var row: ExtractRow
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String?
    let onDismiss: () -> Void
    var onFind: () -> Void = {}

    private var captureDraft: CaptureDraft? {
        guard let memberId, let value = parseNumber(row.value), value.isFinite else { return nil }
        let unit = row.unit.trimmingCharacters(in: .whitespacesAndNewlines)
        return CaptureDraft(memberId: memberId, metric: row.metricType, customMetric: nil, unit: unit.isEmpty ? nil : unit,
                            measuredAt: documentInstant(row.measuredAt) ?? ISO8601DateFormatter().string(from: Date()),
                            value: value, value2: row.value2)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(prettyMetric(row.metricType, nil) + (row.qualifier.map { " · \($0)" } ?? ""))
                .font(.body)
                .fontWeight(.medium)
            if let q = row.qualifier, !q.isEmpty {
                MutedText("Summary statistic (not a point reading) — excluded by default.")
            }
            if let conflict = row.conflict, !conflict.isEmpty {
                MutedText("Readers disagree — \(conflict)")
            }
            if row.source == "llm" {
                MutedText("AI second reader only — not confirmed by the parser.")
            } else if row.source == "both" {
                MutedText("Both readers agree.")
            }
            if !row.context.isEmpty {
                // The line the value was read from — so the reviewer can verify it in context.
                MutedText("…\(row.context)…")
                Button("Find in document", action: onFind)
                    .font(.caption)
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandPrimary)
            }
            HStack(spacing: 8) {
                DecimalField(row.value2 != nil ? "Value (sys/dia)" : "Value", text: $row.value,
                    error: row.include && parseNumber(row.value) == nil ? DECIMAL_HINT : nil) { _, _ in }
                    .frame(width: 140)
                Field("Unit", text: $row.unit)
                    .frame(width: 110)
            }
            .padding(.top, 4)
            // Each reading keeps its own date (detected from the document where possible).
            DateField(
                row.detected ? "When (from document)" : "When",
                value: String((row.measuredAt ?? "").prefix(10))
            ) { picked in
                if !picked.isEmpty {
                    let existing = row.measuredAt ?? ""
                    var timePart = existing.count > 11 ? String(existing.dropFirst(11)) : ""
                    if timePart.isEmpty { timePart = "12:00:00" }
                    row.measuredAt = "\(picked)T\(timePart)"
                }
            }
            if let at = row.measuredAt, at.count > 11 {
                MutedText("Time: \(String(at.dropFirst(11)))")
            }
            // The candidate's own values against the delivered server policy of the person
            // it imports to, its series and its proposed date (CaptureRangeContext — web RangeFlag).
            // Informational only: Import never waits for it.
            CaptureRangeContext(repo: repo, familyId: familyId, draft: captureDraft)
            HStack(spacing: 8) {
                // An explicit two-way choice, not a label-shows-state toggle (a button reading
                // "Approved" looked like "click to approve" but actually un-approved). Twin of
                // the web review page's Import/Skip control; verbs match the import CTA.
                Chip(label: "Import", selected: row.include) { row.include = true }
                Chip(label: "Skip", selected: !row.include) { row.include = false }
                Button("Dismiss", action: onDismiss)
                    .font(.subheadline)
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandPrimary)
            }
        }
        .padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private func formatNumber(_ value: Double) -> String {
    value == value.rounded() && abs(value) < 1e15
        ? String(Int64(value))
        : String(value)
}
