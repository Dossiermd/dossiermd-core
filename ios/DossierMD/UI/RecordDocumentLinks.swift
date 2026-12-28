import SwiftUI

// Twin: web components/RecordDocumentLinks.tsx ↔ Android ui/RecordDocumentLinks.kt.
let LINKED_DOCUMENTS_ERROR = "Could not load linked documents. Try again."
let NO_LINKED_DOCUMENTS = "No linked documents."

/// The record-side half of the record ↔ document association: every document and whole
/// collection linked to one record, metadata only — each opens its own detail; nothing here
/// reads bytes, parses or extracts. A study's directly linked slices collapse into the study.
/// A failed read says so with "Try again", never "No linked documents." Not vaulted: offline it
/// is unavailable while the record itself stays readable.
struct RecordDocumentLinksPanel: View {
    let repo: DossierMDRepository
    let session: Session
    let recordId: String
    let onOpenDocument: (String) -> Void
    let onOpenCollection: (String) -> Void

    @State private var links: LoadState<RecordDocumentsOut> = .loading
    @State private var retry = 0
    @ObservedObject private var omitted = PrivateOmitted.shared

    var body: some View {
        if session.flag("documents") {
            let fid = session.activeFamilyId
            SectionCard("Linked documents") {
                switch links {
                case .loading:
                    ProgressView().controlSize(.small)
                case .failed:
                    MutedText(LINKED_DOCUMENTS_ERROR)
                    Button("Try again") { OfflineState.shared.retry(); retry += 1 }
                case .loaded(let value):
                    let documents = visibleRecordDocuments(value.documents, value.collections)
                    let resource = [linkedDocumentsOf(recordId)]
                    PrivateOmittedLine(resources: resource, memberId: nil)
                    if value.collections.isEmpty && documents.isEmpty && !omitted.has(resource, nil) {
                        MutedText(NO_LINKED_DOCUMENTS)
                    }
                    ForEach(value.collections) { c in
                        RowItem(
                            title: c.name,
                            subtitle: c.document_count == 1 ? "1 file" : "\(c.document_count) files",
                            onClick: { onOpenCollection(c.id) }
                        )
                    }
                    ForEach(documents) { d in
                        RowItem(
                            title: d.displayName,
                            // One subtitle source on every client: web's scan/availability badge only.
                            subtitle: scanStatusLabel(d.scan_status, fileAvailable: d.file_available) ?? "",
                            onClick: { onOpenDocument(d.id) }
                        )
                    }
                }
            }
            .loadTask(id: "\(fid)|\(recordId)|\(retry)", session: session, flags: ["documents"], into: $links) {
                try await repo.api.recordDocumentLinks(fid, recordId)
            }
        }
    }
}

/// The document/study side: the records one document or study is linked to, labelled by
/// `linkedRecordOptions`. Negative copy only when the item lists no IDs; while the owner's
/// records load it shows progress, and a failed read says so with "Try again" (ReadFact rule).
/// Twin: Android ui/RecordDocumentLinks.kt `LinkedRecordsCard`; web `LinkedRecordChips`.
/// `action` is the writer's "Link a record".
struct LinkedRecordsCard<Action: View>: View {
    let linkedIds: [String]
    let memberId: String
    let memberName: String?
    let records: LoadState<[RecordOut]>
    let onRetry: () -> Void
    let onOpen: ((RecordOut) -> Void)?
    /// Whether `action` shows anything (the writer's "Link a record").
    var hasAction: Bool = true
    @ViewBuilder let action: () -> Action

    /// The resolved rows once records loaded for a linked item; nil otherwise.
    private var options: [LinkedRecordOption]? {
        guard !linkedIds.isEmpty, case .loaded(let rows) = records else { return nil }
        return linkedRecordOptions(rows, linkedIds: linkedIds, memberName: memberName, memberId: memberId)
    }

    var body: some View {
        // Loaded, linked, yet nothing resolves (another person's or a deleted record): no list,
        // like web's LinkedRecordChips returning null — only the writer's action keeps the card.
        if let resolved = options, resolved.isEmpty, !hasAction {
            EmptyView()
        } else {
            SectionCard(LINKED_RECORDS_HEADING) {
                if linkedIds.isEmpty {
                    MutedText(NOT_LINKED_YET)
                } else {
                    switch records {
                    case .loading:
                        ProgressView().controlSize(.small)
                    case .failed:
                        MutedText(emergencySectionError("linked records"))
                        Button("Try again") { OfflineState.shared.retry(); onRetry() }
                    case .loaded:
                        ForEach(options ?? [], id: \.record.id) { option in
                            RowItem(
                                title: option.label,
                                subtitle: prettyDocumentType(option.record.record_type),
                                onClick: onOpen.map { open in { open(option.record) } }
                            )
                        }
                    }
                }
                action()
            }
        }
    }
}

extension LinkedRecordsCard where Action == EmptyView {
    init(linkedIds: [String], memberId: String, memberName: String?, records: LoadState<[RecordOut]>,
         onRetry: @escaping () -> Void, onOpen: ((RecordOut) -> Void)?) {
        self.init(linkedIds: linkedIds, memberId: memberId, memberName: memberName, records: records,
                  onRetry: onRetry, onOpen: onOpen, hasAction: false, action: { EmptyView() })
    }
}
