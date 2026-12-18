import SwiftUI

/// Manual results reuse the panel form and retain the source report, on every plan.
struct DocumentLabPanelButton: View {
    let repo: DossierMDRepository
    let fid: String
    let doc: DocumentOut
    let session: Session
    let currentSession: () -> Session?
    var label = "Add lab results by hand"
    @State private var live = true
    @State private var lifetime = UUID()
    var onSaved: (LabPanelOut) -> Void = { _ in }
    @State private var open = false
    @State private var catalog: LoadState<LabCatalog> = .loading

    var body: some View {
        let ticket = lifetime
        Button(label) {
            guard allowed(ticket) else { return }; open = true
        }
            .disabled(!allowed(ticket))
            .buttonStyle(.bordered)
            .background {
                AddLabPanelDialog(repo: repo, familyId: fid, isPresented: $open, 
                    memberId: doc.member_id, catalog: catalog.value,
                    onDismiss: { open = false },
                    onSave: { create, createKey in
                        guard allowed(ticket) else { throw CancellationError() }
                        let saved = try await repo.api.createLabPanel(fid, idempotencyKey: createKey, bodyJson: formWriteBody(create))
                        try formWriteCheckCurrent(repo)
                        guard allowed(ticket) else { throw CancellationError() }
                        open = false
                        onSaved(saved)
                    },
                    seed: LabPanelSeed(panelType: "custom", panelName: "Test results",
                        collectedOn: doc.document_date, documentId: doc.id, results: [])
                )
                .id("\(session.featureReadKey(["documents", "labs"]))|\(doc.id)|\(doc.member_id)|\(doc.exclude_from_processing)|\(doc.scan_status ?? "")")
                .loadTask(id: "\(fid)|\(open)", session: session, flags: ["documents", "labs"], currentSession: currentSession, into: $catalog) {
                    guard open, allowed(ticket) else { throw CancellationError() }
                    return try await repo.api.labCatalog(fid)
                }
            }
            .onChange(of: "\(session.featureReadKey(["documents", "labs"]))|\(fid)|\(doc.id)|\(doc.member_id)|\(doc.exclude_from_processing)|\(doc.scan_status ?? "")") { _, _ in lifetime = UUID(); open = false }
            .onAppear { live = true }
            .onDisappear { live = false; lifetime = UUID(); open = false }
    }

    private func allowed(_ ticket: UUID) -> Bool {
        live && ticket == lifetime && fid == session.activeFamilyId && session.canEdit && session.featureFlagsLive &&
            session.permitsCurrentRead(["documents", "labs"], currentSession: currentSession) &&
            !doc.exclude_from_processing && scanGateFor(doc) == .OPEN
    }
}
