import SwiftUI

/// One record's page: everything it says, then the condition's own page and the linked documents. Opened
/// from Medical history, Allergies, a document or a study, by every role (route `record/<id>`); writers
/// also edit and delete here. Content comes from the single-record read
/// (offline: the vaulted records snapshot); the linked-documents panel loads separately, so a
/// failed association read never hides the record. Twin: web RecordDetailDialog read view ↔
/// Android ui/RecordDetailScreen.kt.
struct RecordDetailScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let recordId: String
    let onOpenDocument: (String) -> Void
    let onOpenCollection: (String) -> Void
    var onOpenHub: (String) -> Void = { _ in }

    @Environment(\.currentFeatureSession) private var currentSession
    @Environment(\.dismiss) private var dismiss
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    @StateObject private var actions = ActionWrites()
    @State private var editing = false
    @State private var hubs: LoadState<[HubSummaryOut]> = .loading
    @State private var usage: LoadState<UsageOut> = .loading
    @State private var record: LoadState<RecordOut> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var retry = 0
    @State private var notFound = false

    var body: some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session) && record.value != nil
        ScreenColumn(record.value?.title ?? "Record", trailing: editable ? AnyView(editButton) : nil) {
            switch record {
            case .loading:
                SectionCard { ProgressView().controlSize(.small) }
            case .failed:
                SectionCard {
                    MutedText(recordReadFailureMessage(notFound: notFound))
                    if !notFound {
                        Button("Try again") { OfflineState.shared.retry(); retry += 1 }
                    }
                }
            case .loaded(let r):
                RecordFactsCard(
                    record: r,
                    person: (members.value ?? []).first { $0.id == r.member_id }?.display_name ?? UNKNOWN_PERSON,
                    onAddNote: editable ? { editing = true } : nil
                )
                if let hub = hubForRecord(hubs.value ?? [], r.id), !hub.hidden {
                    SectionCard("Condition page") {
                        RowItem(title: hubPageName(hub, r.title), subtitle: "Everything tracked for this condition",
                                onClick: { onOpenHub(hub.id) }, leading: { KindTile(kind: "measurement") })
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
        .loadTask(id: fid, session: session, flags: [], into: $usage) { try await repo.api.usage(fid) }
        .loadTask(id: "\(fid)|\(record.value?.member_id ?? "")|\(record.value?.record_type ?? "")|\(hubsRefresh.layout)",
                  session: session, flags: ["condition_hubs"], into: $hubs) {
            guard let r = record.value, r.record_type == "condition" else { return [] }
            return try await repo.api.memberHubs(fid, r.member_id)
        }
        .actionWriteErrors(actions)
        .sheet(isPresented: $editing) {
            if let r = record.value { editor(r, fid: fid) }
        }
    }

    private var editButton: some View {
        Button { editing = true } label: {
            Image(systemName: "pencil").frame(minWidth: 44, minHeight: 44).contentShape(Rectangle())
        }
        .accessibilityLabel("Edit")
    }

    private func editor(_ r: RecordOut, fid: String) -> some View {
        AddRecordDialog(
            memberId: r.member_id,
            repo: repo,
            familyId: fid,
            session: session, currentSession: currentSession,
            onDismiss: { editing = false },
            onSave: { upd, _ in
                // An edit is a PATCH: no key. A throw keeps the edit open with its reason
                // instead of closing as if it had saved.
                _ = try await repo.api.updateRecord(fid, r.id, upd)
                editing = false
                retry += 1
            },
            preferredTaxonomy: usage.value?.preferred_taxonomy ?? "none",
            existing: r,
            onDelete: {
                // The sheet goes first: a failure is said, with its retry, on the page behind it.
                editing = false
                actions.run("delete|\(r.id)", "Couldn't delete the record.", deleting: true) {
                    try await repo.api.deleteRecord(fid, r.id)
                } onLanded: { dismiss() } onDone: { retry += 1 }
            }
        )
        .id("\(fid)|\(r.member_id)|\(r.id)|\(repo.tokens.formEpoch())")
    }
}
