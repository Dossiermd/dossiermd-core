import CoreGraphics
import SwiftUI

/// TWIN: Android ui/Documents.kt. Inbox staging changes never refresh the library.
@MainActor final class DocumentsRefresh: ObservableObject {
    static let shared = DocumentsRefresh()
    @Published private(set) var version = 0
    func bump() { version += 1 }
}

// Port of android ui/Documents.kt (part 1: the screens — DocumentsScreen /
// CollectionDetailScreen / DocumentDetailScreen + DocFeedItem + DOCUMENT_TYPE_FILTERS).
// The shared row/dialog components (DocumentRow, ShareLinkDialog, LinkRecordDialog,
// CollectionRow, openDocument, documentTypeIcon) live in Screens/DocumentRows.swift.
//
// Documents — Tier-0 metadata list with on-demand decrypted download. Tapping a row
// fetches the bytes through the authenticated content endpoint (decrypted server-side
// via the crypto boundary), caches them, and hands the file to the system viewer
// (Quick Look — the ACTION_VIEW substitution) — EXCEPT DICOM, which renders in-app
// (DicomViewer for a single slice, DicomSeriesViewer for a collection; see DicomDecoder),
// and CDA, which renders as narrative (CdaViewer). Unsupported transfer syntaxes fall
// back to download.
//
// Mirrors the web DocumentsPage: filter by person/type/year/folder-tag + a newest/oldest
// sort, upload a single document (with password retry) or a whole folder/scan as a
// collection, and link a document to a condition/record.

/// One row in the interleaved documents feed — a collection or a loose document. A
/// date-sortable document-feed row shared with PersonScreen's per-person Documents feed
/// (one model, not duplicated).
enum DocFeedItem {
    case Col(CollectionOut)
    case Doc(DocumentOut)
}

/// Feed entry with a stable ForEach identity ("col:<id>" / "doc:<id>" — the Kotlin
/// LazyColumn key) and the date it sorts by.
private struct FeedEntry: Identifiable {
    let id: String
    let date: String?
    let item: DocFeedItem
}

// Document types for the filter chips (no "All types" entry — added by the caller).
// Shared with PersonScreen's per-person Documents filter (one label list, not duplicated).
let DOCUMENT_TYPE_FILTERS: [(String, String)] = [
    "letter", "lab_report", "imaging", "sleep_study", "discharge_summary",
    "prescription", "vaccination_record", "insurance", "email", "other",
].map { ($0, prettyDocumentType($0)) }

/// "lab_report" → "Lab report" (the Kotlin `replace('_', ' ').replaceFirstChar` inline).
func prettyDocumentType(_ type: String) -> String {
    let s = type.replacingOccurrences(of: "_", with: " ")
    guard let first = s.first else { return s }
    return String(first).uppercased() + String(s.dropFirst())
}

struct DocumentsScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    let preselectMemberId: String?
    let onOpenCollection: (String) -> Void
    var onOpenExtract: () -> Void
    var onOpenDocument: (String) -> Void
    var onOpenInbox: () -> Void

    @State private var uploadOpen = false
    @State private var collectionUploadOpen = false
    // The upload sheet is a quick-add destination: it claims the shell's Add launch, and its own
    // "Upload document" button is its launcher otherwise (focus return).
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var uploadAnchor = FocusAnchor()
    @StateObject private var uploadSheet = FocusPresentation()

    // Filters mirror the web page (member_id / document_type / year / sort).
    @State private var memberId: String
    @State private var type = ""
    @State private var year = ""
    // Encodes both the dimension (document's own date vs upload date) and direction.
    @State private var sortKey = "document_date:newest"
    // Multi-select of condition record ids; empty = all. Filters by linked_record_ids.
    @State private var conditionIds: Set<String> = []
    @State private var recordsRetry = 0
    @State private var tagFilter = "" // "" = all folders/tags

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var records: LoadState<RecordsRead> = .loading
    @State private var collections: LoadState<[CollectionOut]> = .loading
    @State private var docs: LoadState<[DocumentOut]> = .loading
    @State private var inboxCounts: LoadState<InboxCountsOut> = .loading
    @ObservedObject private var inboxRefresh = InboxRefresh.shared
    @ObservedObject private var documentsRefresh = DocumentsRefresh.shared

    init(
        vm: MainViewModel,
        session: Session,
        preselectMemberId: String? = nil,
        onOpenCollection: @escaping (String) -> Void,
        onOpenExtract: @escaping () -> Void = {},
        onOpenDocument: @escaping (String) -> Void = { _ in },
        onOpenInbox: @escaping () -> Void = {}
    ) {
        self.vm = vm
        self.session = session
        self.preselectMemberId = preselectMemberId
        self.onOpenCollection = onOpenCollection
        self.onOpenExtract = onOpenExtract
        self.onOpenDocument = onOpenDocument
        self.onOpenInbox = onOpenInbox
        _memberId = State(initialValue: preselectMemberId ?? "")
    }

    var body: some View {
        let fid = session.activeFamilyId
        let upload = vm.uploadUiState(session)
        let inboxKey = "\(session.me.id)|\(fid)|\(session.role)|\(session.flag("email_in"))|\(inboxRefresh.version)"
        let documentsKey = "\(session.me.id)|\(fid)|\(session.role)|\(documentsRefresh.version)"
        let editable = canEdit(session) // read-only viewers get no write affordances
        let sortBy = String(sortKey.split(separator: ":").first ?? "document_date")
        let sortDir = String(sortKey.split(separator: ":").last ?? "newest")
        let names = Dictionary(
            uniqueKeysWithValues: (members.value ?? []).map { ($0.id, $0.display_name) }
        )
        let recordList = records.value?.rows ?? []

        // Years available across loaded docs (for the year filter), newest first.
        let years = Array(
            Set((docs.value ?? []).compactMap { d -> String? in
                guard let y = d.document_date?.prefix(4), y.count == 4 else { return nil }
                return String(y)
            })
        ).sorted(by: >)

        // A single top-level lazy column so decades of documents render only the visible rows.
        LazyScreenColumn("Documents") {
            // Twin: Android Documents Inbox banner. A failed count is never an empty Inbox.
            if editable && session.flag("email_in") {
                switch inboxCounts {
                case .loading: ProgressView().controlSize(.small)
                case .failed:
                    SectionReadError("your Inbox") { InboxRefresh.shared.bump() }
                case .loaded(let counts):
                    let waiting = inboxAttentionCount(counts)
                    if let line = homeInboxLine(waiting) {
                        SectionCard {
                            RowItem(title: line, subtitle: "Inbox", onClick: onOpenInbox, leading: {
                                Image(systemName: "tray")
                                    .foregroundStyle(Color.brandPrimary)
                                    .accessibilityHidden(true)
                            })
                        }
                    }
                }
            }
            if editable {
                Button {
                    focusHost?.open(uploadSheet, from: uploadAnchor.target, route: focusRoute)
                    uploadOpen = true
                } label: {
                    Text(upload.uploading ? "Uploading…" : "Upload document")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                .focusReturnTarget(uploadAnchor)
                Button {
                    collectionUploadOpen = true
                } label: {
                    Text("Upload collection / study")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            // The extraction *review* is a read-only preview (backend allows it for viewers);
            // only the final import on the Extract screen is gated on canEdit. The whole
            // entry point is gated by the plan-tiered lab_extraction flag (the backend
            // extract endpoints 404 when it's off) — web gates the Extract button + route.
            if session.flag("lab_extraction") {
                Button {
                    onOpenExtract()
                } label: {
                    Text("Extract measurements from a document")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            if let msg = upload.message {
                MutedText(msg)
            }

            SectionCard("Filter") {
                MutedText("Person")
                ChipRow(
                    options: [("", "All people")] + personOptions(members.value ?? []),
                    selected: memberId
                ) { memberId = $0 }
                SearchablePickerField(label: "Type", value: type, options: [("", "All types")] + DOCUMENT_TYPE_FILTERS, onPick: { type = $0 })
                if !years.isEmpty {
                    MutedText("Year")
                    ChipRow(options: [("", "All years")] + years.map { ($0, $0) }, selected: year) { year = $0 }
                }
                MutedText("Sort")
                ChipRow(
                    options: [
                        ("document_date:newest", "Doc date · newest"),
                        ("document_date:oldest", "Doc date · oldest"),
                        ("uploaded:newest", "Uploaded · newest"),
                        ("uploaded:oldest", "Uploaded · oldest"),
                    ],
                    selected: sortKey
                ) { sortKey = $0 }
                // Folder tags across the loaded documents (mirrors the web Folders view). A
                // selected tag shows only its loose documents (collections carry no tags).
                let allTags = Array(Set((docs.value ?? []).flatMap { $0.tags })).sorted()
                if !allTags.isEmpty {
                    MutedText("Folder")
                    ChipRow(options: [("", "All folders")] + allTags.map { ($0, $0) }, selected: tagFilter) {
                        tagFilter = $0
                    }
                }
                // Filter by one or more conditions (handy for isolating a condition's
                // paperwork before sharing). Mirrors the web Documents condition chips.
                // Twin: web DocumentsPage — person-scoped options, ID identity, intersected selection.
                let conditions = conditionOptions(recordList, names: names)
                let effective = keptConditionSelection(conditionIds, records: records, conditions)
                if records.error != nil {
                    MutedText("Could not load condition filters. Try again.")
                    Button("Try again") { OfflineState.shared.retry(); recordsRetry += 1 }
                }
                if !conditions.isEmpty || !effective.isEmpty {
                    MutedText("Conditions")
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            Chip(label: "All", selected: effective.isEmpty) { conditionIds = [] }
                            ForEach(conditions, id: \.id) { c in
                                Chip(label: c.label, selected: effective.contains(c.id)) {
                                    var next = effective
                                    if next.contains(c.id) { next.remove(c.id) } else { next.insert(c.id) }
                                    conditionIds = next
                                }
                            }
                        }
                    }
                }
            }

            // Collections and loose documents in one date-sorted list (collections no longer
            // pinned to the top). Undated items sort last regardless of direction.
            switch docs {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("your documents") { documentsRefresh.bump() }
            case .loaded(let list):
                if list.isEmpty && (collections.value ?? []).isEmpty && !filtersActive {
                    BlurredPreview(
                        title: "No documents yet",
                        description: "Upload a letter, lab result or report — everything is encrypted before it's stored. Files appear like the preview behind this.",
                        sample: .LIST
                    )
                } else {
                    // A selected folder tag hides collections (they carry no tags) and keeps
                    // only loose documents in that folder.
                    let cols: [CollectionOut] = tagFilter.isEmpty
                        ? (collections.value ?? []).filter { matchesCondition($0.linked_record_ids) }
                        : []
                    let shownDocs = list
                        .filter { matchesCondition($0.linked_record_ids) }
                        .filter { tagFilter.isEmpty || $0.tags.contains(tagFilter) }
                    let feed: [FeedEntry] = cols.map {
                        FeedEntry(
                            id: "col:\($0.id)",
                            date: sortBy == "uploaded" ? $0.created_at : $0.collection_date,
                            item: .Col($0)
                        )
                    } + shownDocs.map {
                        FeedEntry(
                            id: "doc:\($0.id)",
                            date: sortBy == "uploaded" ? $0.created_at : $0.document_date,
                            item: .Doc($0)
                        )
                    }
                    let dated = feed
                        .filter { !($0.date ?? "").isEmpty }
                        .sorted { ($0.date ?? "") < ($1.date ?? "") }
                    let undated = feed.filter { ($0.date ?? "").isEmpty }
                    let ordered = (sortDir == "oldest" ? dated : dated.reversed()) + undated
                    if ordered.isEmpty {
                        EmptyState(icon: "doc.text", title: "No documents match these filters",
                                   description: "Clear your filters to see the rest of your library.")
                        Button {
                            memberId = ""; type = ""; year = ""; conditionIds = []; tagFilter = ""
                        } label: {
                            Text("Clear filters").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    } else {
                        if !cols.isEmpty && editable {
                            MutedText("Long-press a scan to share it with a temporary link.")
                        }
                        ForEach(ordered) { entry in
                            switch entry.item {
                            case .Col(let c):
                                CollectionRow(
                                    repo: vm.repo,
                                    familyId: fid,
                                    collection: c,
                                    who: names[c.member_id],
                                    editable: editable,
                                    onOpen: onOpenCollection
                                )
                            case .Doc(let d):
                                DocumentRow(
                                    repo: vm.repo,
                                    familyId: fid,
                                    doc: d,
                                    explanationSession: session,
                                    who: names[d.member_id],
                                    records: recordList,
                                    editable: editable,
                                    labExtractionEnabled: session.flag("lab_extraction"),
                                    imagingViewerEnabled: session.flag("imaging_viewer"),
                                    onOpenDetails: { onOpenDocument(d.id) }
                                )
                            }
                        }
                    }
                }
            }
        }
        .consumeQuickAdd("document") { focusHost?.open(uploadSheet, from: nil, route: focusRoute); uploadOpen = true }
        .onChange(of: preselectMemberId) { _, memberId in
            self.memberId = memberId ?? ""
        }
        // One person's picked conditions never filter another's documents.
        .onChange(of: "\(fid)|\(memberId)") { _, _ in conditionIds = [] }
        .loadTask(id: fid, into: $members) { try await vm.repo.api.members(fid) }
        .loadTask(id: inboxKey, session: session, flags: ["email_in"], into: $inboxCounts) {
            if editable && session.flag("email_in") { return try await vm.repo.api.inboxCounts(fid) }
            return InboxCountsOut()
        }
        // Scoped to the addressed person, so chips never offer another person's conditions.
        .loadTask(id: "\(fid)|\(memberId)|\(upload.message ?? "")|\(recordsRetry)", session: session, flags: [], into: $records) {
            try await readRecordsOrSaved(vm.repo.api, fid, memberId: memberId.isEmpty ? nil : memberId)
        }
        // Re-load after an upload finishes (its message changes) or a filter changes.
        .loadTask(id: "\(documentsKey)|\(upload.message ?? "")|\(memberId)", session: session, flags: ["documents"], into: $collections) {
            try await vm.repo.api.collections(fid, memberId: memberId.isEmpty ? nil : memberId)
        }
        .loadTask(id: docsLoadKey, session: session, flags: ["documents"], into: $docs) { try await fetchDocs() }
        // Background malware scan: re-read while any listed file is still being checked, and drop
        // the uploader's local copy of whatever the server now reports as settled.
        .onChange(of: docs.value ?? [], initial: true) { _, listed in evictScanned(listed) }
        .scanPolling(session.flag("documents") && (docs.value ?? []).contains { $0.scan_status == "pending" && $0.file_available }, scope: docsLoadKey) {
            await scanRefresh($docs, session: session, flags: ["documents"], currentSession: currentSession) { try await fetchDocs() }
        }
        .sheet(isPresented: $uploadOpen, onDismiss: { focusHost?.dismissed(uploadSheet) }) {
            UploadDocumentDialog(
                members: members.value ?? [],
                defaultMemberId: session.defaultPersonId,
                owner: vm.uploadWriteOwner(session, endpoint: "documents"),
                onDismiss: { uploadOpen = false },
                // One frozen attempt: the sheet's snapshot carries the bytes, fields and key.
                onUpload: { sending in
                    await vm.uploadDocument(session: session, frozen: sending, idempotencyKey: sending.key)
                }
            )
            .focusPresented(uploadSheet)
        }
        .sheet(isPresented: $collectionUploadOpen) {
            UploadCollectionDialog(
                members: members.value ?? [],
                defaultMemberId: session.defaultPersonId,
                owner: vm.uploadWriteOwner(session, endpoint: "collections"),
                onDismiss: { collectionUploadOpen = false },
                onUpload: { sending in
                    await vm.uploadCollection(session: session, frozen: sending, idempotencyKey: sending.key)
                }
            )
        }
    }

    private func conditionOptions(_ records: [RecordOut], names: [String: String]) -> [ConditionOption] {
        documentConditionOptions(records, memberNames: names, memberId: memberId.isEmpty ? nil : memberId)
    }

    private var filtersActive: Bool {
        ![memberId, type, year, tagFilter].allSatisfy(\.isEmpty) || !conditionIds.isEmpty
    }

    /// The stored selection only filters while the current person's options still offer it.
    private func matchesCondition(_ linked: [String]) -> Bool {
        let names = Dictionary((members.value ?? []).map { ($0.id, $0.display_name) }, uniquingKeysWith: { first, _ in first })
        let effective = keptConditionSelection(conditionIds, records: records, conditionOptions(records.value?.rows ?? [], names: names))
        return effective.isEmpty || linked.contains { effective.contains($0) }
    }

    /// The documents read's key: re-load after an upload finishes (its message changes) or a
    /// filter changes. Also the scan poll's scope, so a filter change restarts the poll on the new
    /// read instead of writing the old filters' answer.
    @MainActor private var docsLoadKey: String {
        "\(session.featureReadKey)|\(documentsRefresh.version)"
            + "|\(vm.uploadUiState(session).message ?? "")|\(memberId)|\(type)|\(year)|\(sortKey)"
    }

    @MainActor private func fetchDocs() async throws -> [DocumentOut] {
        try session.assertCurrentRead(["documents"], currentSession: currentSession)
        return try await vm.repo.api.documents(
            session.activeFamilyId,
            memberId: memberId.isEmpty ? nil : memberId,
            documentType: type.isEmpty ? nil : type,
            year: year.isEmpty ? nil : Int(year),
            ungrouped: true,
            sort: String(sortKey.split(separator: ":").last ?? "newest"),
            sortBy: String(sortKey.split(separator: ":").first ?? "document_date")
        )
    }
}

// MARK: - Collection detail

/// One scan study (e.g. a DICOM series) opens to its slices. A collection of DICOM
/// images gets a scrollable in-app series viewer (mirrors the web DicomSeriesViewer);
/// individual rows still open each file in the in-app viewer or the system viewer.
struct CollectionDetailScreen: View {
    let repo: DossierMDRepository
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    let collectionId: String
    let onBack: () -> Void
    /// A linked record opens its canonical read detail ("record/<id>").
    var onOpenLinkedRecord: ((RecordOut) -> Void)? = nil

    @State private var detail: LoadState<CollectionDetailOut> = .loading
    @State private var detailRetry = 0
    @State private var ownerRecords: LoadState<RecordsRead> = .loading
    @State private var linkOpen = false
    @State private var ownerRetry = 0
    @State private var collectionMembers: LoadState<[MemberDto]> = .loading
    @State private var seriesOpen = false
    // Per-slice download fallback from the series viewer (unsupported transfer syntax) —
    // Quick Look is the iOS "system viewer" the Android intent path maps to.
    @State private var previewFile: DecryptedFile?
    @State private var toast: String?

    var body: some View {
        let fid = session.activeFamilyId
        let c = detail.value
        // The in-app imaging viewer is gateable (plan-tiered on hosted); downloads
        // always work regardless. TWIN: web CollectionPage `canView`.
        let canView = session.flag("imaging_viewer")
        // The DICOM image slices in this collection (drop DICOMDIR/readme/etc. sidecars).
        let dicomSlices = (c?.documents ?? [])
            .filter { $0.isDicom() && DicomDecoder.isViewableSlice($0.filename) }
        // The collection has no scan status of its own: it is "checking" while any slice is pending.
        let scanStatus = collectionScanStatus(c?.documents ?? [])
        let checking = !isFileServable(scanStatus)

        ScreenColumn(c?.name ?? "Collection") {
            if canView && dicomSlices.count >= 2 {
                Button {
                    seriesOpen = true
                } label: {
                    Text("View image series (\(dicomSlices.count) slices)")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                .disabled(checking)
                .scanGated(checking ? .CHECKING : .OPEN)
                if checking { MutedText(SCAN_PENDING_HINT) }
            }
            if !canView && !dicomSlices.isEmpty {
                MutedText(
                    "The in-app imaging viewer isn't included in your plan — download the " +
                    "series to view it."
                )
            }
            if let c {
                LinkedRecordsCard(
                    linkedIds: c.linked_record_ids,
                    memberId: c.member_id,
                    memberName: (collectionMembers.value ?? []).first { $0.id == c.member_id }?.display_name,
                    records: ownerRecords.map(\.rows),
                    onRetry: { ownerRetry += 1 },
                    onOpen: onOpenLinkedRecord,
                    hasAction: canEdit(session) && ownerRecords.value != nil
                ) {
                    if canEdit(session) && ownerRecords.value != nil {
                        Button("Link a record") { linkOpen = true }
                    }
                }
            }
            SectionCard {
                ListState(state: detail, empty: "Couldn't load.", onRetry: { detailRetry += 1 }) { detailC in
                    if detailC.documents.isEmpty {
                        MutedText("No files in this collection.")
                    } else {
                        ForEach(detailC.documents) { d in
                            DocumentRow(
                                repo: repo,
                                familyId: fid,
                                doc: d,
                                explanationSession: session,
                                editable: canEdit(session),
                                labExtractionEnabled: session.flag("lab_extraction"),
                                imagingViewerEnabled: canView
                            )
                        }
                    }
                }
            }
        }
        .loadTask(id: "\(collectionId)|\(detailRetry)", session: session, flags: ["documents"], into: $detail) { try await repo.api.collection(fid, collectionId) }
        // The owner's records: read once per person (and on Try again) — a link change only
        // re-reads the collection, in place, so the rows and an open dialog keep their list.
        .loadTask(id: "\(fid)|\(c?.member_id ?? "")|\(ownerRetry)", session: session, flags: [], into: $ownerRecords) {
            guard let owner = c?.member_id else { return RecordsRead(rows: [], complete: true, observation: ReadObservation()) }
            return try await readRecordsOrSaved(repo.api, fid, memberId: owner)
        }
        .loadTask(id: fid, into: $collectionMembers) { try await repo.api.members(fid) }
        .sheet(isPresented: $linkOpen) {
            if let c, canEdit(session) {
                LinkRecordDialog(
                    repo: repo,
                    familyId: fid,
                    collection: c,
                    records: ownerRecords.value?.rows ?? [],
                    recordsComplete: ownerRecords.value?.complete != false,
                    onDismiss: { linkOpen = false },
                    onChanged: {
                        // Re-read in place (scanRefresh keeps the loaded value until the answer lands).
                        Task {
                            await scanRefresh($detail, session: session, flags: ["documents"], currentSession: currentSession) {
                                try await repo.api.collection(fid, collectionId)
                            }
                        }
                    }
                )
            }
        }
        // Background malware scan: drop settled local copies, and re-read while a slice is pending.
        .onChange(of: c?.documents ?? [], initial: true) { _, slices in evictScanned(slices) }
        .scanPolling(session.flag("documents") && scanStatus == "pending", scope: "\(session.featureReadKey)|\(collectionId)") {
            await scanRefresh($detail, session: session, flags: ["documents"], currentSession: currentSession) { try await repo.api.collection(fid, collectionId) }
        }
        .fullScreenCover(isPresented: Binding(get: { seriesOpen && !checking }, set: { seriesOpen = $0 })) {
            DicomSeriesViewer(
                repo: repo,
                familyId: fid,
                name: c?.name ?? "Series",
                slices: dicomSlices,
                onDismiss: { seriesOpen = false },
                onDownload: { d in
                    Task {
                        do {
                            let file = try await openDocument(repo: repo, familyId: fid, doc: d)
                            // The viewer closed while it loaded: nothing would show the file, so let it go.
                            guard seriesOpen else { return }
                            previewFile = file
                            toast = "Downloaded \(d.displayName)"
                        } catch {
                            // Silence read as "nothing happened"; say the download failed.
                            toast = readFailureMessage(error, "Couldn't download \(d.displayName).")
                        }
                    }
                }
            )
            // Presented from inside the cover so the series viewer stays open behind it.
            .decryptedQuickLookPreview($previewFile)
            .toast(message: $toast)
        }
        .onChange(of: seriesOpen) { _, open in if !open { previewFile = nil } }
    }
}

// MARK: - Document detail

/// Dedicated detail page for one loose document — inline preview, metadata, linked
/// conditions, and the full action row (open / share / link / delete). Reached from global
/// search. Mirrors the web DocumentPage; collections use [CollectionDetailScreen].
struct DocumentDetailScreen: View {
    let repo: DossierMDRepository
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    let documentId: String
    let onBack: () -> Void
    /// A linked record opens its canonical read detail ("record/<id>").
    var onOpenLinkedRecord: ((RecordOut) -> Void)? = nil

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var renameOpen = false
    @State private var doc: LoadState<DocumentOut> = .loading
    @State private var records: LoadState<RecordsRead> = .loading
    @State private var recordsRetry = 0
    @State private var members: LoadState<[MemberDto]> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let d = doc.value
        ScreenColumn(d?.displayName ?? "Document") {
            switch doc {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                MutedText("This document couldn't be found.")
            case .loaded(let d):
                let names = Dictionary(
                    uniqueKeysWithValues: (members.value ?? []).map { ($0.id, $0.display_name) }
                )
                // Background malware scan: share/download wait for the check (the stated reason
                // shows beside them); open works on the uploader's own copy; a removed file offers
                // none of them.
                let gate = scanGateFor(d)
                // Inline preview — images / PDF / text / DICOM render in place; anything else
                // offers a share/download. (The web DocumentViewer parity surface.) Inline
                // DICOM rendering honours the plan-tiered imaging_viewer flag (web `allowDicom`).
                DocumentPreviewCard(
                    repo: repo,
                    familyId: fid,
                    doc: d,
                    allowDicom: session.flag("imaging_viewer")
                )
                LinkedRecordsCard(
                    linkedIds: d.linked_record_ids,
                    memberId: d.member_id,
                    memberName: names[d.member_id],
                    records: records.map(\.rows),
                    onRetry: { recordsRetry += 1 },
                    onOpen: onOpenLinkedRecord
                )
                SectionCard("Details") {
                    if scanStatusLabel(d.scan_status, fileAvailable: d.file_available) != nil {
                        ScanStatusTag(status: d.scan_status, fileAvailable: d.file_available)
                    }
                    if let hint = scanGateHint(gate, fileAvailable: d.file_available) {
                        MutedText(hint)
                    }
                    MutedText(
                        [
                            prettyDocumentType(d.document_type),
                            fmtDate(d.document_date).isEmpty ? nil : fmtDate(d.document_date),
                            formatBytes(Int64(d.size_bytes)),
                            names[d.member_id],
                        ]
                        .compactMap { $0 }
                        .joined(separator: " · ")
                    )
                    // What was read; a stated review is the review section's below.
                    if gate == .OPEN, d.extraction_reviewed_at == nil, let note = extractionNote(d) {
                        MutedText(note)
                    }
                    // Editable document date (the letter/collection date) — correct or set the
                    // auto-derived value; helpful when backfilling on onboarding.
                    if canEdit(session) {
                        Button("Rename") { renameOpen = true }
                        DateField("Document date", value: d.document_date ?? "") { newDate in
                            actions.run("date|\(d.id)", "Couldn’t save the document date. Please try again.") {
                                _ = try await repo.api.updateDocument(
                                    fid,
                                    d.id,
                                    DocumentUpdate(document_date: newDate.isEmpty ? nil : newDate)
                                )
                            } onDone: { refresh += 1 }
                        }
                        .disabled(actions.busy("date|\(d.id)"))
                    }
                }
                // The linked panels and the one review section: independent of automatic
                // extraction, and neither sends an extraction request.
                DocumentLinkedPanels(repo: repo, session: session, currentSession: currentSession, doc: d)
                    .id("\(fid)|\(d.id)")
                if isReviewable(d.parse_status) {
                    MetadataDocumentReview(repo: repo, session: session, currentSession: currentSession, doc: d, editable: canEdit(session))
                        .id("\(fid)|\(d.id)")
                }
                if gate != .REMOVED {
                    SectionCard("Open & actions") {
                        let editable = canEdit(session)
                        DocumentDownloadButton(repo: repo, familyId: fid, doc: d, gate: gate)
                            .id("\(session.me.id)|\(fid)|\(d.id)")
                        MutedText(
                            editable
                                ? "Tap to open; long-press for share / link / delete."
                                : "Tap to open."
                        )
                        DocumentRow(
                            repo: repo,
                            familyId: fid,
                            doc: d,
                            explanationSession: session,
                            who: names[d.member_id],
                            records: records.value?.rows ?? [],
                            recordsComplete: records.value?.complete != false,
                            editable: editable,
                            labExtractionEnabled: session.flag("lab_extraction"),
                            imagingViewerEnabled: session.flag("imaging_viewer"),
                            onChanged: { refresh += 1 }
                        )
                    }
                }
            }
        }
        .actionWriteErrors(actions)
        .sheet(isPresented: $renameOpen) {
            if let d, canEdit(session) {
                RenameDocumentDialog(repo: repo, familyId: fid, doc: d,
                    onDismiss: { renameOpen = false }, onChanged: { refresh += 1 })
            }
        }
        .loadTask(id: "\(documentId)|\(refresh)", session: session, flags: ["documents"], into: $doc) { try await repo.api.document(fid, documentId) }
        // Background malware scan: drop a settled local copy, and re-read while the file is pending.
        .onChange(of: doc.value, initial: true) { _, d in if let d { evictScanned([d]) } }
        .scanPolling(session.flag("documents") && d?.scan_status == "pending" && d?.file_available != false, scope: "\(session.featureReadKey)|\(documentId)") {
            await scanRefresh($doc, session: session, flags: ["documents"], currentSession: currentSession) { try await repo.api.document(fid, documentId) }
        }
        .loadTask(id: "\(fid)|\(recordsRetry)", session: session, flags: [], into: $records) { try await readRecordsOrSaved(repo.api, fid) }
        .loadTask(id: fid, into: $members) { try await repo.api.members(fid) }
    }
}

// MARK: - Inline preview (detail page)

/// What the detail page can render inline; anything else falls back to share/download.
private enum PreviewState {
    case loading
    case pages(PreviewPages)
    case text(String)
    case unsupported(DecryptedFile?)
    case failed
}

/// A document drawn as pictures, inline and full screen: one image, or the pages of a PDF.
struct PreviewPages {
    enum Source {
        /// `original` is the file a sharper copy is decoded from; nil when `UIImage` is already all of it.
        case image(UIImage, original: Data?)
        case pdf(Data)
    }

    let id = UUID()
    let source: Source

    /// One page, off the main actor. `detail` is nil when there is nothing sharper to draw.
    func render(page: Int, detail: Bool = false) async -> RenderedDocumentPage? {
        let source = self.source
        return await Task.detached(priority: .userInitiated) {
            switch source {
            case .image(let image, let original):
                if !detail { return RenderedDocumentPage(image: image) }
                return original.flatMap { boundedPreviewImage($0, detail: true) }.map { RenderedDocumentPage(image: $0) }
            case .pdf(let bytes):
                return boundedPdfPage(bytes, page: page, detail: detail)
            }
        }.value
    }
}

struct DocumentPreviewCard: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    // False when the imaging_viewer flag is off (plan-tiered) — DICOM falls back to the
    // share/download prompt instead of rendering inline. TWIN: web DocumentPreview `allowDicom`.
    var allowDicom: Bool = true
    // Inbox parts use the same renderer and bounded read; ordinary documents keep their loader.
    // Twin: web DocumentPreview.load, Android's shared attachment preview path.
    var load: (@Sendable () async throws -> Data)? = nil
    // An Inbox attachment: served only under the Inbox's own drop/scan policy, so approved without
    // being a stored document. Its placeholder `doc` has NO scan verdict and must not be given one.
    // Twin: Android DocumentOpenDialog `inboundApproved`.
    var inboundApproved: Bool = false
    // The owner has hidden this card while it checks access: the full-screen page, which stands
    // outside the card, closes too, and comes back once access is confirmed.
    var concealed: Bool = false

    @State private var state: PreviewState = .loading
    // "Retry preview" re-keys the read.
    @State private var retry = 0
    @State private var page = 1
    @State private var fullScreen = false

    var body: some View {
        // Background malware scan: no preview request until the file has been checked (it would
        // 409), except the uploader's own copy; a removed file has nothing to preview.
        let gate = inboundApproved ? ScanGate.OPEN : scanGateFor(doc)
        if load == nil && (gate == .CHECKING || gate == .REMOVED) {
            SectionCard("Preview") { MutedText(scanGateHint(gate, fileAvailable: doc.file_available) ?? "") }
        } else {
            preview(gate)
        }
    }

    // MainActor like `body`, so the `.task` below keeps running on the main actor.
    @MainActor private func preview(_ gate: ScanGate) -> some View {
        SectionCard("Preview") {
            switch state {
            case .loading:
                ProgressView()
                    .controlSize(.small)
                    .frame(maxWidth: .infinity)
            case .pages(let pages):
                DocumentPagesPreview(name: doc.displayName, pages: pages, page: $page) { fullScreen = true }
            case .text(let text):
                ScrollView {
                    Text(text)
                        .font(.footnote)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 420)
            case .unsupported(let file):
                MutedText(UNSUPPORTED_PREVIEW_COPY)
                if let url = file?.url, gate == .OPEN {
                    ShareButton(item: url) {
                        Label("Save or share original", systemImage: "square.and.arrow.up")
                    }
                }
            case .failed:
                MutedText("Couldn't load a preview — retry or open the file below.")
                Button("Retry preview") { retryRead { retry += 1 } }
            }
        }
        // The gate is in the key: a file that settles (LOCAL → OPEN) re-reads from the server.
        .task(id: "\(ObjectIdentifier(repo))|\(repo.tokens.formEpoch())|\(familyId)|\(doc.id)|\(allowDicom)|\(retry)|\(gate)") {
            state = .loading
            // Bounded at the document budget (a trickle used to hold the spinner until
            // URLSession's 10-minute cap). nil = the view left or another document replaced this
            // one — keep whatever the replacement shows (URLError(.cancelled) used to write
            // `.failed` over the next document's `.loading`). Twin: Android DocumentPreview
            // `boundedDocumentRead` + "Try now".
            let owner = repo.tokens.formEpoch()
            let generation = LocalPHI.documentsGeneration
            let read: @Sendable () async throws -> Data = load ?? { [repo, familyId, doc] in
                if doc.scan_status == "pending", let local = PendingUploads.shared.get(doc.id) { return local.bytes }
                return try await repo.api.documentContent(familyId, doc.id)
            }
            guard let step = await loadDocumentPreview(
                read: read,
                decode: { $0 }
            ) else { return }
            guard repo.tokens.formEpoch() == owner else { return }
            switch step {
            case .ready(let bytes):
                let classified = await Self.classify(doc: doc, bytes: bytes, allowDicom: allowDicom, generation: generation,
                                                     approved: inboundApproved || isFileServable(doc.scan_status, fileAvailable: doc.file_available))
                if Task.isCancelled || repo.tokens.formEpoch() != owner { return }
                // The app locked meanwhile, so a file written for this preview is gone: read it again.
                guard LocalPHI.documentsGeneration == generation else { retry += 1; return }
                state = classified
            case .fetchFailed, .unsupported:
                state = .failed
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            if case .unsupported(.some) = state { retry += 1 } // The lock deleted the file.
        }
        // The full-screen page stands over this card: keep what it shows.
        .onDisappear { if !fullScreen { state = .loading } }
        .onChange(of: "\(familyId)|\(doc.id)") { _, _ in page = 1; fullScreen = false }
        .fullScreenCover(isPresented: Binding(get: { fullScreen && !concealed }, set: { fullScreen = $0 })) {
            DocumentFullScreen(title: doc.displayName, pages: loadedPages, failed: failed, page: $page) { fullScreen = false }
        }
    }

    private var loadedPages: PreviewPages? {
        if case .pages(let pages) = state { return pages }
        return nil
    }

    private var failed: Bool {
        switch state {
        case .loading, .pages: return false
        case .text, .unsupported, .failed: return true
        }
    }

    /// Pick the inline renderer for the decrypted bytes: image via UIImage, PDF via
    /// CoreGraphics, plain text, DICOM via DicomDecoder, CDA narrative, email — else share/download.
    private static func classify(doc: DocumentOut, bytes: Data, allowDicom: Bool, generation: UInt64, approved: Bool) async -> PreviewState {
        let safety = classifyStoredFile(filename: doc.filename, declaredType: doc.content_type, head: Data(bytes.prefix(FILE_SIGNATURE_BYTES)))
        if safety.previewKind == "dicom" {
            // Imaging viewer gated (plan-tiered) — offer the download/share fallback.
            guard allowDicom else { return unsupportedFallback(doc: doc, bytes: bytes, generation: generation, approved: approved) }
            let decoded = await Task.detached(priority: .userInitiated) {
                DicomDecoder.decode(bytes)
            }.value
            if let decoded { return .pages(PreviewPages(source: .image(decoded, original: nil))) }
            return unsupportedFallback(doc: doc, bytes: bytes, generation: generation, approved: approved)
        }
        if safety.previewKind == "cda" {
            let narrative = await Task.detached(priority: .userInitiated) {
                cdaToText(bytes)
            }.value
            if let narrative { return .text(cappedPreviewTextWithNote(narrative)) }
            return unsupportedFallback(doc: doc, bytes: bytes, generation: generation, approved: approved)
        }
        if safety.previewKind == "email" {
            return .text(emailPreviewText(bytes: bytes))
        }
        if safety.previewKind == "image" {
            // Size checked from the header, then a bounded thumbnail, off the main actor: a
            // full-resolution UIImage(data:) of a 40,000-pixel-square PNG got the app killed.
            let image = await Task.detached(priority: .userInitiated) { boundedPreviewImage(bytes) }.value
            if let image { return .pages(PreviewPages(source: .image(image, original: bytes))) }
            return unsupportedFallback(doc: doc, bytes: bytes, generation: generation, approved: approved)
        }
        if safety.previewKind == "pdf" { return .pages(PreviewPages(source: .pdf(bytes))) }
        if safety.previewKind == "text", let text = String(data: bytes, encoding: .utf8) { return .text(cappedPreviewTextWithNote(text)) }
        return unsupportedFallback(doc: doc, bytes: bytes, generation: generation, approved: approved)
    }

    private static func unsupportedFallback(doc: DocumentOut, bytes: Data, generation: UInt64, approved: Bool) -> PreviewState {
        guard approved else { return .unsupported(nil) }
        if let file = try? writeDocumentToCache(doc: doc, bytes: bytes, generation: generation) {
            return .unsupported(file)
        }
        return .failed
    }
}

/// What the picture of a page is called, inline and full screen.
private func pageName(_ shown: RenderedDocumentPage, title: String, isPdf: Bool) -> String {
    isPdf ? "Document page \(shown.number)" : title
}

/// The bounded picture of one page, with the way to the full-screen view.
private struct DocumentPagesPreview: View {
    let name: String
    let pages: PreviewPages
    @Binding var page: Int
    let onFullScreen: () -> Void
    @State private var shown: RenderedDocumentPage?
    // Kept when one page can't be drawn, so the others stay in reach.
    @State private var count = 0
    @State private var unreadable = false

    private var isPdf: Bool { if case .pdf = pages.source { return true } else { return false } }

    var body: some View {
        VStack {
            if let shown {
                Image(uiImage: shown.image)
                    .resizable()
                    .scaledToFit()
                    .frame(maxWidth: .infinity, maxHeight: 420)
                    .contentShape(Rectangle())
                    .onTapGesture(perform: onFullScreen)
                    .accessibilityLabel(pageName(shown, title: name, isPdf: isPdf))
                Button("View full screen", action: onFullScreen)
            } else if unreadable {
                Text(UNSUPPORTED_PREVIEW_COPY)
            } else {
                ProgressView().controlSize(.small)
            }
            if isPdf, count > 0 {
                Text("Page \(page) of \(count)")
                HStack {
                    Button("Previous page") { page -= 1 }.disabled(page <= 1)
                    Button("Next page") { page += 1 }.disabled(page >= count)
                }
            }
        }
        .frame(maxWidth: .infinity)
        .task(id: "\(pages.id)|\(page)") {
            let result = await pages.render(page: page)
            guard !Task.isCancelled else { return }
            shown = result
            count = result?.count ?? count
            unreadable = result == nil
        }
    }
}

/// The loaded page on the shared zoomable surface. It only paints: no link, share or external open.
/// Twin: Android ui/DocumentPreview.kt `DocumentFullScreen`.
struct DocumentFullScreen: View {
    let title: String
    /// Nil while the card reads the file again.
    let pages: PreviewPages?
    let failed: Bool
    @Binding var page: Int
    let onDismiss: () -> Void

    @StateObject private var zoom = ZoomState()
    @State private var shown: RenderedDocumentPage?
    // Kept when one page can't be drawn, so the others stay in reach.
    @State private var count = 0
    @State private var unreadable = false
    // The sharper render of exactly the page shown, made once, the first time it is zoomed.
    @State private var detail: (base: UIImage, image: UIImage)?
    @State private var zoomed = false

    private var isPdf: Bool { if case .pdf? = pages?.source { return true } else { return false } }

    var body: some View {
        ViewerScaffold(title: title, subtitle: count > 1 ? "Page \(page) of \(count)" : nil, onDismiss: onDismiss) {
            VStack(spacing: 0) {
                ZStack {
                    if let shown {
                        ZoomableImage(
                            bitmap: shown.image,
                            description: pageName(shown, title: title, isPdf: isPdf),
                            state: zoom,
                            detail: detail.flatMap { $0.base === shown.image ? $0.image : nil },
                            onDismiss: onDismiss
                        )
                    } else if failed || unreadable {
                        Text("Preview unavailable.").foregroundStyle(.white)
                    } else {
                        ProgressView().tint(.white)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                ZoomHint()
                HStack(spacing: 4) {
                    if count > 1 {
                        ViewerIconButton(icon: "chevron.left", label: "Previous page") { page -= 1 }
                            .disabled(page <= 1)
                        ViewerIconButton(icon: "chevron.right", label: "Next page") { page += 1 }
                            .disabled(page >= count)
                    }
                    ZoomControls(state: zoom)
                }
            }
        }
        .onChange(of: zoom.scale) { _, scale in if scale > 1 { zoomed = true } }
        .task(id: "\(pages?.id.uuidString ?? "")|\(page)") {
            let result = await pages?.render(page: page)
            guard !Task.isCancelled else { return }
            detail = nil
            zoomed = false
            shown = result
            count = result?.count ?? count
            unreadable = pages != nil && result == nil
        }
        .task(id: "\(shown.map { "\(ObjectIdentifier($0.image))" } ?? "")|\(zoomed)") {
            guard zoomed, let pages, let base = shown else { return }
            let sharper = await pages.render(page: base.number, detail: true)?.image
            guard !Task.isCancelled else { return }
            detail = sharper.map { (base.image, $0) }
        }
    }
}
