import SwiftUI

// Port of android ui/Documents.kt (part 2: the shared row/dialog components) —
// DocumentRow, LinkRecordDialog, ShareLinkDialog, CollectionRow, openDocument,
// documentTypeIcon. The screens live in Screens/DocumentsScreen.swift.

/// One document row, shared by DocumentsScreen, CollectionDetailScreen,
/// DocumentDetailScreen and the person detail screen. Tap opens the file; long-press
/// shows actions (share link, link to a record, folder tags, re-parse). Pass [records]
/// (the person's records) to enable the "Link to record" action.
struct DocumentRow: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    var explanationSession: Session? = nil
    var who: String? = nil
    var records: [RecordOut] = []
    var editable: Bool = true // false (viewer) hides the share/link/re-parse actions
    // Plan-tiered feature flags (absent key = enabled), resolved by the caller via
    // Session.flag(). `lab_extraction` gates the "reading(s) found" hint + the re-parse
    // action; `imaging_viewer` gates the in-app DICOM viewer — when off, tapping a DICOM
    // falls back to the system download/Quick Look path (downloads always work).
    // TWIN: web DocumentRow (components/DocumentRow.tsx).
    var labExtractionEnabled: Bool = true
    var imagingViewerEnabled: Bool = true
    // Optional: open the full document page (preview + metadata + editable date). When set,
    // it's offered from the long-press actions sheet (parity with the web row → detail page).
    var onOpenDetails: (() -> Void)? = nil
    // Fired after a record link/unlink or tag edit so a host that shows linked state (the
    // detail screen's "Conditions" line) can re-fetch.
    var onChanged: () -> Void = {}

    /// One sheet slot — switching the item swaps sheets without a dismiss/present race
    /// (the Kotlin actionsOpen/shareOpen/linkOpen/cdaOpen booleans collapsed).
    private enum RowSheet: String, Identifiable {
        case actions, share, link, tags, rename, cda, email, preview
        var id: String { rawValue }
    }

    @State private var busy = false
    @State private var sheet: RowSheet?
    // DICOM images open in the in-app viewer; on an unsupported transfer syntax it
    // falls back to the system download/Quick Look path (with a small note).
    @State private var dicomOpen = false
    // The downloaded decrypted file, presented in Quick Look (the ACTION_VIEW substitution).
    @State private var previewURL: URL?
    @State private var toast: String?
    @State private var preparation = DocumentPreparationAction()

    var body: some View {
        let linkedCount = doc.linked_record_ids.count
        let subtitle = busy
            ? "Opening…"
            : [
                who,
                prettyDocumentType(doc.document_type),
                doc.document_date,
                formatBytes(Int64(doc.size_bytes)),
                linkedCount > 0 ? "\(linkedCount) record\(linkedCount == 1 ? "" : "s")" : nil,
                // The background parser found candidate readings — review on the Extract screen.
                scanGateFor(doc) == .OPEN ? extractionNote(doc, enabled: labExtractionEnabled) : nil,
            ]
            .compactMap { $0 }
            .joined(separator: " · ")

        RecordExplanationButton(repo: repo, session: explanationSession, source: SourceRef(id: doc.id, kind: .document))
        rowItem(subtitle: subtitle)
        // The scan gate: a pending file states its reason to VoiceOver too.
        .scanGated(scanGateFor(doc), localEnabled: true)
        .sheet(item: $sheet) { which in
            switch which {
            case .actions:
                actionsSheet
            case .share:
                ShareLinkDialog(
                    repo: repo,
                    familyId: familyId,
                    key: doc.id,
                    titleName: doc.displayName,
                    scope: "this one file",
                    loadLinks: { try await repo.api.shareLinks(familyId, doc.id) },
                    createLink: { body, stepUp in try await repo.api.createShareLink(familyId, doc.id, body, stepUpToken: stepUp) },
                    prepareSealed: { body, stepUp in
                        try await repo.api.prepareDocumentLink(familyId, doc.id, body, stepUpToken: stepUp)
                    },
                    sealedFiles: { [SharedFile(id: doc.id, name: doc.displayName)] },
                    onDismiss: { sheet = nil }
                )
            case .link:
                LinkRecordDialog(
                    repo: repo,
                    familyId: familyId,
                    document: doc,
                    records: records,
                    onDismiss: { sheet = nil },
                    onChanged: onChanged
                )
            case .tags:
                TagsDialog(
                    repo: repo,
                    familyId: familyId,
                    doc: doc,
                    onDismiss: { sheet = nil },
                    onChanged: onChanged
                )
            case .rename:
                RenameDocumentDialog(
                    repo: repo, familyId: familyId, doc: doc,
                    onDismiss: { sheet = nil }, onChanged: onChanged
                )
            case .preview:
                // No session here: the caller resolved session.flag("imaging_viewer") into
                // imagingViewerEnabled, so a DICOM that fell through to this sheet stays download-only.
                NavigationStack { ScrollView { DocumentPreviewCard(repo: repo, familyId: familyId, doc: doc,
                                                                   allowDicom: imagingViewerEnabled) }
                    .navigationTitle(doc.displayName)
                    .toolbar { Button("Close") { sheet = nil } } }
            case .cda:
                CdaViewer(
                    repo: repo,
                    familyId: familyId,
                    doc: doc,
                    onDismiss: { sheet = nil },
                    // Not parseable as CDA → close and hand to the system download path.
                    onUnsupported: { openUnsupportedDocument() }
                )
            case .email:
                EmailViewer(
                    repo: repo,
                    familyId: familyId,
                    doc: doc,
                    onDismiss: { sheet = nil },
                    // Unsupported as email → close and hand to the system download path.
                    onUnsupported: { openUnsupportedDocument() }
                )
            }
        }
        .fullScreenCover(isPresented: $dicomOpen) {
            DicomViewer(
                repo: repo,
                familyId: familyId,
                doc: doc,
                onDismiss: { dicomOpen = false },
                // Compressed/unsupported syntax: close the viewer and hand the file to the
                // system download/Quick Look path, with a small note (matches the web fallback).
                onUnsupported: {
                    if !busy {
                        busy = true
                        dicomOpen = false
                        Task {
                            // "downloaded" only when it was: this toast used to show after a
                            // download that failed too, so an offline user was told they had a file.
                            do {
                                previewURL = try await openDocument(repo: repo, familyId: familyId, doc: doc)
                                toast = "Can't preview — downloaded."
                            } catch {
                                toast = readFailureMessage(error, "Couldn't open this document.")
                            }
                            busy = false
                        }
                    }
                }
            )
        }
        .decryptedQuickLookPreview($previewURL)
        .toast(message: $toast)
    }

    /// The row itself; a pending or removed file carries the scan tag where the chevron sat.
    @ViewBuilder private func rowItem(subtitle: String) -> some View {
        // Long-press shows the actions sheet (share / link / re-parse) — writes, so
        // read-only viewers don't get it.
        let longClick: (() -> Void)? = editable ? { sheet = .actions } : nil
        if scanStatusLabel(doc.scan_status, fileAvailable: doc.file_available) != nil {
            RowItem(
                title: doc.displayName,
                subtitle: subtitle,
                onClick: { open() },
                onLongClick: longClick,
                leading: { documentIcon },
                trailing: { ScanStatusTag(status: doc.scan_status, fileAvailable: doc.file_available) }
            )
        } else {
            RowItem(
                title: doc.displayName,
                subtitle: subtitle,
                onClick: { open() },
                onLongClick: longClick,
                leading: { documentIcon }
            )
        }
    }

    private var documentIcon: some View {
        Image(systemName: documentTypeIcon(doc.document_type))
            .foregroundStyle(Color.brandPrimary)
            .accessibilityHidden(true)
    }

    private func openUnsupportedDocument() {
        sheet = nil
        if !busy {
            busy = true
            Task {
                do {
                    previewURL = try await openDocument(repo: repo, familyId: familyId, doc: doc)
                } catch {
                    // The sheet has already closed: say so rather than nothing.
                    toast = readFailureMessage(error, "Couldn't open this document.")
                }
                busy = false
            }
        }
    }

    private func open() {
        guard !busy else { return }
        // Pending without a local copy, or removed: nothing to open, so say why (no 409/410 trip).
        // Read live so a poll flips it.
        let gate = scanGateFor(doc)
        if gate == .CHECKING || gate == .REMOVED {
            toast = scanGateHint(gate, fileAvailable: doc.file_available)
            return
        }
        // DICOM / CDA / email → in-app viewer; everything else → system viewer (Quick Look).
        // With the imaging_viewer flag off, DICOM takes the system download path too.
        if doc.isDicom() && imagingViewerEnabled {
            dicomOpen = true
        } else if doc.isCda() {
            sheet = .cda
        } else if doc.isEmail() {
            sheet = .email
        } else {
            sheet = .preview
        }
    }

    private func reparse() {
        sheet = nil
        // The canonical preparation action — one direct call per tap, never queued
        // or replayed, fenced to this session/family/document.
        let familyId = familyId, documentId = doc.id
        let key = preparationKey(LocalPHI.generation, familyId, documentId)
        Task {
            var failure: Error?
            let result = try? await preparation.prepare(
                key, currentKey: { preparationKey(LocalPHI.generation, familyId, documentId) }
            ) {
                do { _ = try await repo.api.reparseDocument(familyId, documentId) }
                catch { failure = error; throw error }
            }
            switch result {
            case .queued?: toast = DOCUMENT_PREPARING
            case .failed?: toast = failure.map { scanFailureMessage($0, PREPARE_FAILED) } ?? PREPARE_FAILED
            default: break
            }
        }
    }

    // A scan parsed before OCR (or that failed) can be re-parsed to extract text now.
    // A removed file has nothing to re-parse.
    private var canReparse: Bool {
        scanGateFor(doc) != .REMOVED && (doc.parse_status == "skipped" || doc.parse_status == "failed")
    }

    private var actionsSheet: some View {
        let linkable = records.contains { $0.member_id == doc.member_id }
        let linkedCount = doc.linked_record_ids.count
        // Blocked: share hidden. Pending (even with a local copy): a link would serve nothing yet,
        // so share and re-parse show the stated reason and do nothing.
        let gate = scanGateFor(doc)
        return NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if let onOpenDetails {
                            RowItem(
                                title: "View details",
                                subtitle: "Preview, linked records, and the document date",
                                onClick: {
                                    sheet = nil
                                    onOpenDetails()
                                }
                            )
                        }
                        RowItem(
                            title: "Rename",
                            subtitle: "Give this document a name you recognise",
                            onClick: { sheet = .rename }
                        )
                        if gate != .REMOVED {
                            let shareReady = gate == .OPEN
                            RowItem(
                                title: "Share with a temporary link",
                                subtitle: shareReady ? "For a physician — expires automatically" : SCAN_PENDING_HINT,
                                onClick: shareReady ? { sheet = .share } : nil
                            )
                        }
                        if linkable {
                            RowItem(
                                title: "Link to a condition / record",
                                subtitle: linkedCount > 0
                                    ? "Linked to \(linkedCount)"
                                    : "Connect to a record it supports",
                                onClick: { sheet = .link }
                            )
                        }
                        RowItem(
                            title: "Edit folder tags",
                            subtitle: doc.tags.isEmpty
                                ? "Group documents into folders on the Documents page"
                                : doc.tags.joined(separator: ", "),
                            onClick: { sheet = .tags }
                        )
                        // Re-parse is an extraction affordance, so it follows the
                        // lab_extraction flag (like the web row's re-parse button).
                        if labExtractionEnabled && canReparse {
                            RowItem(
                                title: "Re-parse (extract text / OCR)",
                                subtitle: gate == .OPEN ? "For a scan showing \"Not parsed\"" : SCAN_PENDING_HINT,
                                onClick: gate == .OPEN ? reparse : nil
                            )
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(doc.displayName)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { sheet = nil }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

/// Twin: Android ui/Documents.kt RenameDocumentDialog.
struct RenameDocumentDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    let onDismiss: () -> Void
    let onChanged: () -> Void
    @State private var name: String
    @State private var submit = CreateSubmit()

    init(repo: DossierMDRepository, familyId: String, doc: DocumentOut,
         onDismiss: @escaping () -> Void, onChanged: @escaping () -> Void) {
        self.repo = repo
        self.familyId = familyId
        self.doc = doc
        self.onDismiss = onDismiss
        self.onChanged = onChanged
        self._name = State(initialValue: doc.displayName)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText("Give it a name that helps you find it. The original file stays the same.")
                        Field("Document name", text: $name)
                            .disabled(submit.saving)
                        MutedText("Up to 400 characters, without slashes or quotes.")
                        if let error = submit.error {
                            Text(error).font(.footnote).foregroundStyle(Color.brandDestructive)
                        }
                    }.padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Rename document")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss).disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(submit.saving ? "Saving…" : "Save name", action: save)
                        .disabled(submit.saving || name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || name.count > 400)
                }
            }
        }
        .interactiveDismissDisabled(submit.saving)
        .presentationDetents([.medium, .large])
    }

    private func save() {
        guard let key = submit.begin() else { return }
        let body = DocumentUpdate(display_name: name)
        Task {
            let error = await runFormWrite(key: key, failure: "Could not save the name. Try again.") { _ in
                _ = try await repo.api.updateDocument(familyId, doc.id, body)
            }
            submit.end(error)
            if error == nil { onChanged(); onDismiss() }
        }
    }
}

// MARK: - Folder tags

/// Edit a document's folder tags (comma-separated → `DocumentUpdate.tags`, normalised
/// server-side). Documents sharing a tag group into a folder on the Documents page.
/// TWIN: web DocumentRow's TagsDialog (components/DocumentRow.tsx).
private struct TagsDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    let onDismiss: () -> Void
    let onChanged: () -> Void

    @State private var value: String
    @State private var busy = false
    @State private var error: String?

    init(
        repo: DossierMDRepository,
        familyId: String,
        doc: DocumentOut,
        onDismiss: @escaping () -> Void,
        onChanged: @escaping () -> Void
    ) {
        self.repo = repo
        self.familyId = familyId
        self.doc = doc
        self.onDismiss = onDismiss
        self.onChanged = onChanged
        self._value = State(initialValue: doc.tags.joined(separator: ", "))
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        Field("Tags", text: $value, placeholder: "insurance, MRI")
                        MutedText(
                            "Comma-separated, e.g. insurance, MRI. Documents sharing a tag " +
                            "group into a folder on the Documents page."
                        )
                        if let error {
                            Text(error)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Tags for \(doc.displayName)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close", action: onDismiss)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "Saving…" : "Save tags") { save() }
                        .fontWeight(.semibold)
                        .disabled(busy)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func save() {
        busy = true
        error = nil
        Task {
            let tags = value
                .split(separator: ",")
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
            do {
                _ = try await repo.api.updateDocument(familyId, doc.id, DocumentUpdate(tags: tags))
                onChanged()
                onDismiss()
            } catch {
                self.error = "Could not save tags."
            }
            busy = false
        }
    }
}

// MARK: - Link to record

/// Link a document OR a whole collection to any of the person's records (conditions,
/// medications, …) and unlink them. Mirrors the web LinkRecordDialog — only same-person records
/// are shown; one dialog for both targets, never a second copy (twin: Android LinkRecordDialog).
struct LinkRecordDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    private let targetId: String
    private let targetMemberId: String
    private let isCollection: Bool
    let records: [RecordOut]
    let onDismiss: () -> Void
    // Fired after a link/unlink so the host (e.g. the document detail screen's "Conditions"
    // line) can re-fetch — the modal body updates from local state, but the page behind it
    // reads its own copy of the document. Mirrors the web LinkRecordDialog cache patch.
    var onChanged: () -> Void = {}

    @State private var refresh = 0
    @State private var busy = false
    @State private var error: String?
    // Local view of the linked ids so the list updates instantly on link/unlink.
    @State private var linkedIds: Set<String>

    init(
        repo: DossierMDRepository,
        familyId: String,
        document: DocumentOut,
        records: [RecordOut],
        onDismiss: @escaping () -> Void,
        onChanged: @escaping () -> Void = {}
    ) {
        self.repo = repo
        self.familyId = familyId
        self.targetId = document.id
        self.targetMemberId = document.member_id
        self.isCollection = false
        self.records = records
        self.onDismiss = onDismiss
        self.onChanged = onChanged
        self._linkedIds = State(initialValue: Set(document.linked_record_ids))
    }

    init(
        repo: DossierMDRepository,
        familyId: String,
        collection: CollectionDetailOut,
        records: [RecordOut],
        onDismiss: @escaping () -> Void,
        onChanged: @escaping () -> Void = {}
    ) {
        self.repo = repo
        self.familyId = familyId
        self.targetId = collection.id
        self.targetMemberId = collection.member_id
        self.isCollection = true
        self.records = records
        self.onDismiss = onDismiss
        self.onChanged = onChanged
        self._linkedIds = State(initialValue: Set(collection.linked_record_ids))
    }

    var body: some View {
        let byId = Dictionary(records.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        // Only records about the same person as the target can be linked.
        let memberRecords = records.filter { $0.member_id == targetMemberId }
        let available = memberRecords.filter { !linkedIds.contains($0.id) }

        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if let error { Text(error).foregroundStyle(Color.red) }
                        MutedText(
                            "Connect this \(isCollection ? "study" : "document") to the records it supports — a condition, " +
                            "medication, procedure, lab result — for a traceable history."
                        )
                        if linkedIds.isEmpty {
                            MutedText("Not linked to any record yet.")
                        } else {
                            ForEach(Array(linkedIds).sorted(), id: \.self) { id in
                                RowItem(
                                    title: byId[id].map { recordLabel($0) } ?? "Record",
                                    subtitle: "Tap to unlink",
                                    onClick: { unlink(id) }
                                )
                            }
                        }
                        Divider().overlay(Color.brandBorder)
                        if !available.isEmpty {
                            MutedText("Add a record")
                            ForEach(available) { r in
                                RowItem(
                                    title: recordLabel(r),
                                    subtitle: "Tap to link",
                                    onClick: { link(r) }
                                )
                            }
                        } else if memberRecords.isEmpty {
                            MutedText("No records for this person yet — add one on their page first.")
                        } else {
                            MutedText("All of this person's records are linked.")
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Linked records")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close", action: onDismiss)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func recordLabel(_ r: RecordOut) -> String {
        "\(r.title) · \(prettyDocumentType(r.record_type))"
    }

    // A refused write keeps the previous links and says so — never a silent success.
    private func unlink(_ id: String) {
        guard !busy else { return }
        busy = true
        error = nil
        Task {
            do {
                if isCollection {
                    try await repo.api.unlinkCollectionRecord(familyId, targetId, id)
                } else {
                    try await repo.api.unlinkDocument(familyId, targetId, id)
                }
                linkedIds.remove(id)
                refresh += 1
                onChanged()
            } catch {
                self.error = "Could not unlink this record. Try again."
            }
            busy = false
        }
    }

    private func link(_ r: RecordOut) {
        guard !busy else { return }
        busy = true
        error = nil
        Task {
            do {
                if isCollection {
                    _ = try await repo.api.linkCollectionRecord(familyId, targetId, DocumentLinkCreate(record_id: r.id))
                } else {
                    _ = try await repo.api.linkDocument(familyId, targetId, DocumentLinkCreate(record_id: r.id))
                }
                linkedIds.insert(r.id)
                refresh += 1
                onChanged()
            } catch {
                self.error = "Could not link this record. Try again."
            }
            busy = false
        }
    }
}

// MARK: - Temporary share links

/// Shown when the server refuses a revoke but sends no message of its own.
/// TWIN: Android ui/ShareLinkForm.kt LINK_REVOKE_FORBIDDEN_MESSAGE.
let LINK_REVOKE_FORBIDDEN_MESSAGE =
    "Only the person who created this link, or a family owner or admin, can revoke it."

/// The server's 403 `link_revoke_forbidden` — this login may not revoke a link someone
/// else made (for example its list was loaded before a role change). It refuses ONE action: the
/// session is valid, so it is not an `ApiError` and never reads as `isSessionRejected`; its message
/// is the server's. TWIN: Android ui/ShareLinkForm.kt LinkRevokeRefused.
struct LinkRevokeRefused: Error, Equatable { let message: String }

/// The refusal in `error` when it is DossierMD's own 403 `link_revoke_forbidden`, else nil.
/// TWIN: Android ui/ShareLinkForm.kt linkRevokeRefusal.
func linkRevokeRefusal(_ error: Error?) -> LinkRevokeRefused? {
    guard let api = error as? ApiError, api.status == 403, OfflinePolicy.isApiRejection(api),
          let detail = api.structuredDetail, detail["code"] as? String == "link_revoke_forbidden" else { return nil }
    let message = (detail["message"] as? String).flatMap {
        $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0
    }
    return LinkRevokeRefused(message: message ?? LINK_REVOKE_FORBIDDEN_MESSAGE)
}

/// Runs a link revoke, turning the server's `link_revoke_forbidden` into `LinkRevokeRefused`.
/// TWIN: Android ui/ShareLinkForm.kt revokeLinkRequest.
func revokeLinkRequest<T>(_ request: () async throws -> T) async throws -> T {
    do {
        return try await request()
    } catch {
        throw linkRevokeRefusal(error) ?? error
    }
}

/// Mint/copy/revoke time-boxed unauthenticated view links — the iOS mirror of the
/// web ShareLinkDialog (e.g. a link to give a physician). Canonical for BOTH a single
/// document and a whole scan collection: the caller supplies the load/create closures;
/// revoke is shared (`document-share-links/{id}`). One dialog, never duplicated.
struct ShareLinkDialog: View {
    @ObservedObject private var sharingRefresh = SharingRefresh.shared
    let repo: DossierMDRepository
    let familyId: String
    let key: String
    let titleName: String
    let scope: String
    let loadLinks: () async throws -> [ShareLinkOut]
    let createLink: @Sendable (ShareLinkCreate, String?) async throws -> ShareLinkOut
    /// The device-sealed prepare (ADR-0061), used instead of `createLink` for a family whose keys
    /// this device holds: the files are sealed here and the URL carries the link key in its fragment.
    /// Nil keeps the one-shot mint (a caller with no sealed route).
    var prepareSealed: (@Sendable (SealedDocumentLinkPrepare, String?) async throws -> OutwardPrepared)? = nil
    /// The files a sealed link carries (the one document, or a collection's servable slices). The
    /// dialog lists them before Share; Share re-reads them and, if they changed, shows the new
    /// list and waits for another press (`sealedShareTargets`). The prepare must then name exactly
    /// the listed files (`OutwardSeal.checkPreparedTargets`) before anything is read.
    var sealedFiles: (@Sendable () async throws -> [SharedFile])? = nil
    /// True for a collection link: the prepare must name exactly the listed files, in any order.
    /// False for one document: exactly that document.
    var sealedCollection = false
    let onDismiss: () -> Void

    @State private var refresh = 0
    @State private var busy = false
    @State private var shareError: String?
    // Recipient email (optional) + password protection (on by default).
    @State private var recipientEmail = ""
    @State private var passwordProtect = true
    // Only the just-created link carries a raw url/token/password; the list endpoint
    // omits them (tokens are hashed at rest, the password only exists once). Hold it
    // so copy keeps working.
    @State private var created: ShareLinkOut?
    @State private var links: LoadState<[ShareLinkOut]> = .loading
    @State private var toast: String?
    // (TWIN: Android ShareLinkForm retries): a busy security-check lane disables Create
    // until its receipt-anchored deadline; expiry only re-enables an explicit tap.
    @StateObject private var retries = AuthRetryState()
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    // A sealed activate whose answer was lost may have made a live link: Create stays off until
    // a deliberate links read lands (TWIN: the doctor flow's mint latch).
    @State private var activateUnconfirmed = false
    @State private var refreshingLinks = false
    // The sealed link's files exactly as listed on screen, and whether Share found them changed.
    @State private var shownFiles: LoadState<[SharedFile]> = .loading
    @State private var filesChanged = false

    /// Sealed links carry their key only in the URL fragment: Copy and share, never email.
    private var sealed: Bool { prepareSealed != nil && sealedFiles != nil && OutwardShares.sealsOnDevice(familyId) }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText("Anyone with a link can view \(scope) until it expires.")
                        if !sealed {
                            RecipientEmailField(repo: repo, familyId: familyId, value: recipientEmail) {
                                recipientEmail = $0
                            }
                        }
                        ToggleRow(label: "Password protect (recommended)", checked: passwordProtect) {
                            passwordProtect = $0
                        }
                        if let shareError { Text(shareError).foregroundStyle(.red) }
                        AuthRetryNotice(state: retries, action: CREATE_LINK_ACTION)
                        if sealed { sealedFileList }
                        if busy && sealed { MutedText(OutwardSharingCopy.PREPARING) }
                        if activateUnconfirmed {
                            Text(DoctorSharingCopy.MINT_UNCONFIRMED).font(.footnote).foregroundStyle(Color.brandDestructive)
                            Button(DoctorSharingCopy.REFRESH_LINKS) { confirmLinks() }
                                .disabled(refreshingLinks)
                        }
                        Button {
                            create()
                        } label: {
                            Text(retries.label(CREATE_LINK_ACTION, "Create link (14 days)"))
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(busy || activateUnconfirmed || !retries.canRetry(CREATE_LINK_ACTION)
                                  || (sealed && (shownFiles.value ?? []).isEmpty))
                        // The full URL + generated password are shown ONCE, right after creation.
                        if let link = created {
                            if let url = link.url {
                                Divider().overlay(Color.brandBorder)
                                MutedText(
                                    "New link — copy it now. For security it's shown only once; " +
                                    "if lost, revoke it and create a new one." +
                                    (link.emailed ? " A copy was emailed to the recipient." : "")
                                )
                                RowItem(
                                    title: url,
                                    subtitle: "Tap to copy link",
                                    onClick: { copy(url, "Link copied") }
                                )
                                ShareLink(item: url) { Text("Share") }
                                    .font(.subheadline)
                            }
                            if link.emailed && link.password_protected { MutedText(SHARE_PASSWORD_EMAIL_NOTE) }
                            if let pw = link.password {
                                RowItem(
                                    title: pw,
                                    subtitle: "Password · shown only once · tap to copy",
                                    onClick: { copy(pw, "Password copied") }
                                )
                                if sealed { MutedText(OutwardSharingCopy.PASSWORD_ONCE) }
                            }
                        }
                        MutedText(activeLinksHeader(anyRevocable: (links.value ?? []).contains { $0.can_revoke != false }))
                        ListState(state: links, empty: "No active links.") { list in
                            ForEach(list) { link in
                                // Only the link's creator or an owner/admin may revoke it;
                                // nil (an older server, which let any member) reads as allowed.
                                RowItem(
                                    title: "Created \(fmtDate(link.created_at))",
                                    subtitle: "Expires \(fmtDate(link.expires_at)) · \(link.access_count) view(s)"
                                        + (link.password_protected ? " · password-protected" : "")
                                        + (link.can_revoke != false ? " · tap to revoke" : ""),
                                    onClick: link.can_revoke != false ? { revoke(link) } : nil
                                )
                            }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Share \"\(titleName)\"")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close", action: onDismiss)
                }
            }
        }
        .sharingAuthHost(sharing, repo: repo, familyId: familyId)
        .presentationDetents([.medium, .large])
        .toast(message: $toast)
        .loadTask(id: "\(key)|\(refresh)|\(sharingRefresh.version)", into: $links) { try await loadLinks() }
        .loadTask(id: "\(key)|files|\(sealed)", into: $shownFiles) { [sealed, sealedFiles] in
            sealed ? try await sealedFiles?() ?? [] : []
        }
    }

    /// What a sealed link will carry, listed before Share (count and names).
    @ViewBuilder private var sealedFileList: some View {
        if filesChanged {
            Text(OutwardSharingCopy.COLLECTION_CHANGED).font(.footnote).foregroundStyle(Color.brandDestructive)
        }
        switch shownFiles {
        case .loading:
            MutedText(OutwardSharingCopy.FILES_CHECKING)
        case .failed:
            Text(OutwardSharingCopy.FILES_LIST_FAILED).font(.footnote).foregroundStyle(Color.brandDestructive)
        case .loaded(let files):
            if files.isEmpty {
                MutedText(OutwardSharingCopy.FILES_NONE)
            } else {
                MutedText(OutwardSharingCopy.filesHeading(files.count))
                ForEach(files, id: \.id) { file in Text(file.name).font(.footnote) }
            }
        }
    }

    @MainActor
    private func copy(_ value: String, _ message: String) {
        copyShareText(value, sensitive: true)
        toast = message
    }

    private func create() {
        guard !busy, !activateUnconfirmed, retries.canRetry(CREATE_LINK_ACTION) else { return }
        busy = true
        shareError = nil
        created = nil
        let sealed = self.sealed
        Task {
            let email = recipientEmail.trimmingCharacters(in: .whitespacesAndNewlines)
            do {
                if sealed, let prepareSealed, let sealedFiles, let shown = shownFiles.value {
                    // The list on screen is what is shared; a changed scan is shown again, unsent.
                    let fresh: [SharedFile]
                    do {
                        fresh = try await sealedFiles()
                    } catch {
                        shownFiles = .failed(OutwardSharingCopy.FILES_LIST_FAILED)
                        busy = false
                        return
                    }
                    guard let files = sealedShareTargets(shown: shown, fresh: fresh) else {
                        shownFiles = .loaded(fresh)
                        filesChanged = true
                        busy = false
                        return
                    }
                    filesChanged = false
                    let target: OutwardScope = sealedCollection
                        ? .collection(documentIds: files) : .document(documentId: files[0])
                    // A sealed send (every file read, Argon2, upload, activate) runs past the form deadline.
                    created = try await sharing.runSharing(repo, deadline: OfflinePolicy.longRequestDeadline) { [repo, familyId, passwordProtect] stepUp in
                        try await createSealed(repo: repo, familyId: familyId, scope: target, prepare: prepareSealed,
                                               password: passwordProtect, stepUp: stepUp)
                    }
                } else {
                    let body = ShareLinkCreate(
                        expires_in_days: 14,
                        password_protect: passwordProtect,
                        recipient_email: email.isEmpty ? nil : email
                    )
                    created = try await sharing.runSharing(repo) { [createLink] stepUp in try await createLink(body, stepUp) }
                }
                retries.clear(CREATE_LINK_ACTION)
            } catch {
                if sealed && mintOutcomeUnconfirmed(error) { activateUnconfirmed = true }
                // A file still being checked (409) or removed (410) says so; it used to fail silently.
                if !retries.record(CREATE_LINK_ACTION, error) {
                    shareError = friendlyWriteError(error, "Couldn't create the link.")
                }
            }
            busy = false
            refresh += 1
        }
    }

    /// Only a list read that lands releases the latch.
    private func confirmLinks() {
        refreshingLinks = true
        Task {
            if (try? await loadLinks()) != nil { activateUnconfirmed = false }
            refreshingLinks = false
            refresh += 1
        }
    }

    private func revoke(_ link: ShareLinkOut) {
        shareError = nil
        Task {
            do {
                try await revokeLinkRequest { try await repo.api.revokeShareLink(familyId, link.id) }
                if created?.id == link.id { created = nil }
            } catch let refused as LinkRevokeRefused {
                // A refused revoke says the server's own sentence; the refresh below then
                // shows the row as not revocable. TWIN: Android ShareLinkForm act("revoke").
                shareError = refused.message
            } catch {
                if !OfflinePolicy.isSessionRejected(error) {
                    shareError = friendlyWriteError(error, "Couldn't save this link. Try again.")
                }
            }
            refresh += 1
        }
    }
}

// MARK: - Collection row

private func collectionSubtitle(_ c: CollectionOut, _ who: String?) -> String {
    [
        who,
        prettyDocumentType(c.document_type),
        "\(c.document_count) file\(c.document_count == 1 ? "" : "s")",
        formatBytes(Int64(c.size_bytes)),
        c.collection_date,
    ]
    .compactMap { $0 }
    .joined(separator: " · ")
}

/// Long-pressable collection row that offers share-link management (used in the
/// documents list and the person page). Tap opens the collection; long-press shares it.
struct CollectionRow: View {
    let repo: DossierMDRepository
    let familyId: String
    let collection: CollectionOut
    var who: String? = nil
    var editable: Bool = true // false (viewer) hides the share-link action
    // The collection DTO carries no scan status; a caller that loaded the slices derives it with
    // collectionScanStatus. "pending" tags the row and holds share until the slices are checked.
    var scanStatus: String? = nil
    let onOpen: (String) -> Void

    @State private var shareOpen = false
    @State private var toast: String?

    var body: some View {
        row
        .sheet(isPresented: $shareOpen) {
            ShareLinkDialog(
                repo: repo,
                familyId: familyId,
                key: collection.id,
                titleName: collection.name,
                scope: "this whole scan",
                loadLinks: { try await repo.api.collectionShareLinks(familyId, collection.id) },
                createLink: { body, stepUp in
                    try await repo.api.createCollectionShareLink(familyId, collection.id, body, stepUpToken: stepUp)
                },
                prepareSealed: { body, stepUp in
                    try await repo.api.prepareCollectionLink(familyId, collection.id, body, stepUpToken: stepUp)
                },
                sealedFiles: { [repo, familyId, collection] in
                    // The scan's files a link can carry: present and servable (web `servableFiles`).
                    try await repo.api.collection(familyId, collection.id).documents
                        .filter { $0.file_available && isFileServable($0.scan_status) }
                        .map { SharedFile(id: $0.id, name: $0.displayName) }
                },
                sealedCollection: true,
                onDismiss: { shareOpen = false }
            )
        }
        .toast(message: $toast)
    }

    @ViewBuilder private var row: some View {
        let longClick: (() -> Void)? = editable ? {
            if isFileServable(scanStatus) { shareOpen = true } else { toast = SCAN_PENDING_HINT }
        } : nil
        if scanStatusLabel(scanStatus) != nil {
            RowItem(
                title: collection.name,
                subtitle: collectionSubtitle(collection, who),
                onClick: { onOpen(collection.id) },
                onLongClick: longClick,
                trailing: { ScanStatusTag(status: scanStatus) }
            )
        } else {
            RowItem(
                title: collection.name,
                subtitle: collectionSubtitle(collection, who),
                onClick: { onOpen(collection.id) },
                onLongClick: longClick
            )
        }
    }
}

// MARK: - System open (the ACTION_VIEW substitution)

extension View {
    /// Every Quick Look presentation of a decrypted temp uses the same dismissal cleanup.
    func decryptedQuickLookPreview(_ url: Binding<URL?>) -> some View {
        sheet(isPresented: Binding(get: { url.wrappedValue != nil }, set: { if !$0 { url.wrappedValue = nil } })) {
            if let file = url.wrappedValue {
                VStack {
                    Text(UNSUPPORTED_PREVIEW_COPY)
                    ShareLink(item: file) { Label("Save or share original", systemImage: "square.and.arrow.up") }
                    Button("Close") { url.wrappedValue = nil }
                }.padding()
            }
        }.onChange(of: url.wrappedValue) { old, new in
            if let old, old != new { try? FileManager.default.removeItem(at: old) }
        }
    }
}

/// Write decrypted bytes to the caches dir under a sanitised name — Quick Look picks its
/// renderer from the extension, so the original filename is preserved.
func writeDocumentToCache(doc: DocumentOut, bytes: Data, generation: UInt64 = LocalPHI.generation) throws -> URL {
    let dir = LocalPHI.documents
    let prepared = try prepareDocumentDownload(doc: doc, bytes: bytes)
    let out = dir.appendingPathComponent(prepared.filename)
    try LocalPHI.write(bytes, to: out, generation: generation)
    return out
}

/// Download the decrypted bytes to the cache and return the file URL for the system
/// viewer (Quick Look — the Android download + ACTION_VIEW chooser substitution).
///
/// A whole document, so bounded by `OfflinePolicy.longRequestDeadline` (twin of Android
/// `openDocument` → `boundedDocumentRead`): URLSession's timer is per-read inactivity, so a link
/// trickling bytes held "Opening…" until the session's 10-minute resource cap. Past the deadline
/// this throws `URLError(.timedOut)`, which every caller already reports as a failed open.
@discardableResult
func openDocument(repo: DossierMDRepository, familyId: String, doc: DocumentOut) async throws -> URL {
    let generation = LocalPHI.generation
    guard isFileServable(doc.scan_status, fileAvailable: doc.file_available) else { throw RepositoryError("File unavailable") }
    let documentId = doc.id
    guard let bytes = try await OfflinePolicy.withDeadline(OfflinePolicy.longRequestDeadline, { [repo] in
        try await repo.api.documentContent(familyId, documentId)
    }) else { throw URLError(.timedOut) }
    return try writeDocumentToCache(doc: doc, bytes: bytes, generation: generation)
}

/// A document's decrypted bytes: the uploader's own copy while it is still being virus-checked
/// (only a pending upload is ever in [PendingUploads], and it holds exactly the stored bytes), so
/// there is no server round trip and no 409; else the server's. Twin of Android `documentBytes`.
/// Serves by id alone: a stale-status window (an entry outliving the scan until the next list load
/// evicts it) is accepted, because the bytes are identical to what was stored.
func documentBytes(repo: DossierMDRepository, familyId: String, doc: DocumentOut) async throws -> Data {
    if doc.scan_status == "pending", let local = PendingUploads.shared.get(doc.id) { return local.bytes }
    guard isFileServable(doc.scan_status, fileAvailable: doc.file_available) else { throw RepositoryError("File unavailable") }
    return try await repo.api.documentContent(familyId, doc.id)
}

/// The parser's candidate readings as a document row's subtitle names them: "found" until someone
/// reviews them, then "reviewed". An empty parse offers manual entry. Android twin: `extractionNote` in
/// `ui/Documents.kt`.
func extractionNote(_ doc: DocumentOut, enabled: Bool = true) -> String? {
    if doc.exclude_from_processing { return nil }
    if doc.extracted_count <= 0 && doc.parse_status != "parsed" { return nil }
    if doc.extracted_count <= 0 && doc.extraction_reviewed_at != nil { return "Results reviewed" }
    if !enabled { return "Automatic suggestions aren't available here. You can add lab results by hand." }
    if doc.extracted_count <= 0 { return "Text read. No results recognised. You can add lab results by hand." }
    if doc.extraction_reviewed_at != nil { return "\(doc.extracted_count) reading(s) reviewed" }
    return "\(doc.extracted_count) reading(s) found"
}

/// The same, as the document detail's pointer to the Extract screen — a review prompt until the
/// readings are reviewed. Android twin: `extractionPrompt` in `ui/Documents.kt`.
func extractionPrompt(_ doc: DocumentOut, enabled: Bool = true) -> String? {
    if doc.exclude_from_processing { return nil }
    if doc.extracted_count <= 0 && doc.parse_status != "parsed" { return nil }
    if doc.extracted_count <= 0 && doc.extraction_reviewed_at != nil { return "Results reviewed" }
    if !enabled { return "Automatic suggestions aren't available here. You can add lab results by hand." }
    if doc.extracted_count <= 0 { return "Text read. No results recognised. Review this document or add lab results by hand." }
    if doc.extraction_reviewed_at != nil {
        return "\(doc.extracted_count) reading(s) reviewed — open Extract to see them again."
    }
    return "\(doc.extracted_count) candidate reading(s) — open Extract to review."
}

/// A distinct SF Symbol per document type for list rows (twin of web `documentTypeIcon`
/// / Android `documentTypeIcon` — the ImageVector platform substitution).
func documentTypeIcon(_ type: String) -> String {
    switch type {
    case "letter": return "envelope"
    case "lab_report": return "testtube.2"
    case "imaging": return "photo"
    case "sleep_study": return "moon.zzz"
    case "discharge_summary": return "list.clipboard"
    case "prescription": return "pills"
    case "vaccination_record": return "syringe"
    case "insurance": return "shield"
    case "email": return "at"
    default: return "doc.text"
    }
}

/// The share-link dialog's Create action key. Twin: Android `CREATE_LINK_ACTION`.
let CREATE_LINK_ACTION = "create-link"

/// One device-sealed document or collection link: every reserved file read through this device's
/// scan-gated download and sealed here, then shown once in the `ShareLinkOut` shape.
private func createSealed(repo: DossierMDRepository, familyId: String, scope: OutwardScope,
                          prepare: @Sendable (SealedDocumentLinkPrepare, String?) async throws -> OutwardPrepared,
                          password: Bool, stepUp: String?) async throws -> ShareLinkOut {
    let api = repo.api
    let link = try await OutwardShares.shareDocuments(
        api, familyId: familyId, scope: scope, password: password,
        prepare: { try await prepare(SealedDocumentLinkPrepare(expires_in_days: 14, password: password), stepUp) },
        readFile: { try await OutwardShares.readDocument(api, familyId: familyId, documentId: $0) }
    )
    return ShareLinkOut(id: link.linkId, token: nil, url: link.url, password: link.password,
                        password_protected: link.password != nil, emailed: false,
                        expires_at: link.expiresAt, created_at: link.asOf)
}
