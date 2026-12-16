import SwiftUI

/// One record's canonical READ view, reachable from a document or study for every role
/// (route `record/<id>`; no hub or extra flag). Content comes from the single-record read
/// (offline: the vaulted records snapshot); the linked-documents panel loads separately, so a
/// failed association read never hides the record. Twin: web RecordDetailDialog read view ↔
/// Android ui/RecordDetailScreen.kt.
struct RecordDetailScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let recordId: String
    let onOpenDocument: (String) -> Void
    let onOpenCollection: (String) -> Void

    @State private var record: LoadState<RecordOut> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var retry = 0
    @State private var notFound = false

    var body: some View {
        let fid = session.activeFamilyId
        ScreenColumn(record.value?.title ?? "Record") {
            SectionCard {
                switch record {
                case .loading:
                    ProgressView().controlSize(.small)
                case .failed:
                    MutedText(recordReadFailureMessage(notFound: notFound))
                    if !notFound {
                        Button("Try again") { OfflineState.shared.retry(); retry += 1 }
                    }
                case .loaded(let r):
                    let person = (members.value ?? []).first { $0.id == r.member_id }?.display_name
                    RowItem(title: person ?? UNKNOWN_PERSON, subtitle: "Person")
                    RowItem(title: prettyDocumentType(r.record_type), subtitle: "Type")
                    // The canonical date (UI/Records.swift): a year stays a year, never a made-up day.
                    RowItem(title: recordDateLabel(r) + (r.ended_on.map { " → " + fmtDate($0) } ?? ""), subtitle: "When")
                    if let coding = codedTermLabel(r.code_system, r.code, r.code_display) {
                        RowItem(title: coding, subtitle: "Coding")
                    }
                    if let body = r.body, !body.isEmpty {
                        RowItem(title: body, subtitle: "Notes")
                    }
                }
            }
            RecordDocumentLinksPanel(
                repo: repo,
                session: session,
                recordId: recordId,
                onOpenDocument: onOpenDocument,
                onOpenCollection: onOpenCollection
            )
        }
        .loadTask(id: "\(fid)|\(recordId)|\(retry)", session: session, flags: [], into: $record) {
            // Reset before each read, so a retried or re-addressed read never keeps an old 404.
            notFound = false
            do {
                let value = try await repo.api.record(fid, recordId)
                return value
            } catch let error as ApiError where error.status == 404 {
                notFound = true
                throw error
            }
        }
        .loadTask(id: fid, session: session, flags: [], into: $members) { try await repo.api.members(fid) }
    }
}
