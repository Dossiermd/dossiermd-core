import SwiftUI

// Twin: web components/DocumentLabPanels.tsx ↔ Android ui/DocumentLabPanels.kt.
let ADD_ANOTHER_LAB_PANEL = "Add another lab panel"
let SAVED_PANELS_READ_FAILED = "Couldn't check saved lab panels. Try again."
func editSavedPanelLabel(_ panel: LabPanelOut) -> String { "Edit saved panel: \(panel.panel_name)" }
func openSavedPanelLabel(_ panel: LabPanelOut) -> String { "Open saved panel: \(panel.panel_name)" }

/// Every lab panel linked to one document. `panels` is the family's WHOLE panel history (a panel
/// can belong to another person in the family; nil until a whole read lands, so an incomplete or
/// failed read offers no create), filtered here by `document_id`. A panel saved on this visit
/// replaces its listed copy and stays listed while the list catches up.
struct DocumentLabReview {
    let documentId: String
    var panels: [LabPanelOut]? = nil
    var confirmed: [LabPanelOut] = []
    var linked: [LabPanelOut] {
        let listed = (panels ?? []).filter { $0.document_id == documentId }
            .map { listedPanel in confirmed.first { $0.id == listedPanel.id } ?? listedPanel }
        return listed + confirmed.filter { saved in !listed.contains { $0.id == saved.id } }
    }
    /// A create is offered only from a whole read that found no linked panel.
    var canCreate: Bool { panels != nil && linked.isEmpty }
    /// "Add another lab panel": a blank manual draft, only after a whole read found one.
    var canAddAnother: Bool { panels != nil && !linked.isEmpty }
    var savedThisVisit: Bool { !confirmed.isEmpty }
    mutating func saved(_ panel: LabPanelOut) { confirmed = confirmed.filter { $0.id != panel.id } + [panel] }
}

/// The linked-panel list: one "Edit saved panel" choice per panel (edited by its own id with its
/// own person), or for a viewer an "Open saved panel" toggle per panel.
struct DocumentLabPanelList: View {
    let review: DocumentLabReview
    let editable: Bool
    let catalog: LabCatalog?
    let onEdit: (LabPanelOut) -> Void
    @State private var opened: String?

    var body: some View {
        let linked = review.linked
        if !linked.isEmpty {
            MutedText(linked.count == 1 ? "Saved as a lab panel" : "Saved as \(linked.count) lab panels")
            ForEach(linked, id: \.id) { panel in
                if editable {
                    Button(editSavedPanelLabel(panel)) { onEdit(panel) }
                        .buttonStyle(.bordered)
                        .accessibilityIdentifier("document.panel.\(panel.id)")
                } else {
                    Button(openSavedPanelLabel(panel)) { opened = opened == panel.id ? nil : panel.id }.buttonStyle(.bordered)
                    if opened == panel.id { LabPanelRow(panel: panel, catalog: catalog) }
                }
            }
        }
    }
}

/// The document detail's lab-panel card: the linked panels (any person in the family), the manual
/// create only from a whole read that found none, a panel-only "Try again", and editing a panel by
/// its own id with its own person. Needs `labs`, never `lab_extraction`, and sends no extraction
/// request. TWIN: web DocumentPage `DocumentLabPanels` ↔ Android `DocumentLinkedPanels`.
struct DocumentLinkedPanels: View {
    let repo: DossierMDRepository
    let session: Session
    let currentSession: () -> Session?
    let doc: DocumentOut

    @State private var review = DocumentLabReview(documentId: "")
    @State private var readError: String?
    @State private var catalog: LabCatalog?
    @State private var editing: LabPanelOut?
    @State private var reads = 0
    @State private var lifetime = UUID()

    private var flags: [String] { ["documents", "labs"] }
    private var fid: String { session.activeFamilyId }

    var body: some View {
        let ticket = lifetime
        let editable = session.canEdit
        let canCreate = editable && review.documentId == doc.id && review.canCreate && doc.parse_status == "parsed"
        Group {
            if admitted(ticket), !doc.exclude_from_processing, scanGateFor(doc) == .OPEN,
               review.documentId == doc.id, !review.linked.isEmpty || readError != nil || canCreate {
                SectionCard("Lab results") {
                    if canCreate {
                        DocumentLabPanelButton(repo: repo, fid: fid, doc: doc, session: session, currentSession: currentSession) { saved in
                            guard admitted(ticket) else { return }
                            review.saved(saved)
                        }
                    }
                    DocumentLabPanelList(review: review, editable: editable, catalog: catalog) { panel in
                        guard admitted(ticket) else { return }
                        editing = panel
                    }
                    if let readError {
                        Text(readError).foregroundStyle(Color.brandDestructive)
                        Button("Try again") { reads += 1 }.buttonStyle(.bordered)
                    }
                    if editable, review.canAddAnother {
                        DocumentLabPanelButton(repo: repo, fid: fid, doc: doc, session: session, currentSession: currentSession, label: ADD_ANOTHER_LAB_PANEL) { saved in
                            guard admitted(ticket) else { return }
                            review.saved(saved)
                        }
                    }
                }
            }
        }
        .onChange(of: "\(session.featureReadKey(flags))|\(doc.id)|\(doc.member_id)") { _, _ in
            lifetime = UUID(); review = DocumentLabReview(documentId: doc.id); readError = nil; editing = nil; catalog = nil
        }
        .task(id: "\(lifetime)|\(session.featureReadKey(flags))|\(doc.id)|\(reads)") {
            guard admitted(ticket), !doc.exclude_from_processing, scanGateFor(doc) == .OPEN else { return }
            if review.documentId != doc.id { review = DocumentLabReview(documentId: doc.id) }
            readError = nil
            let api = repo.api, family = fid
            do {
                guard let panels = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
                    try await api.labPanelHistory(family).completeOrThrow()
                }) else { throw URLError(.timedOut) }
                guard admitted(ticket) else { return }
                review.panels = panels
                if !review.linked.isEmpty, catalog == nil {
                    catalog = try? await api.labCatalog(family)
                }
            } catch is CancellationError { return }
            catch { guard admitted(ticket) else { return }; readError = SAVED_PANELS_READ_FAILED }
        }
        .sheet(item: $editing) { panel in
            AddLabPanelDialog(memberId: panel.member_id, catalog: catalog,
                onDismiss: { editing = nil }, onSave: { _, _ in }, panel: panel,
                onUpdate: { update in
                    guard editing?.id == panel.id, admitted(ticket), session.canEdit else { throw CancellationError() }
                    try session.assertCurrentWrite(flags, currentSession: currentSession)
                    let saved = try await repo.api.updateLabPanel(fid, panel.id, update)
                    guard editing?.id == panel.id, admitted(ticket) else { throw CancellationError() }
                    review.saved(saved)
                    editing = nil
                })
        }
    }

    private func admitted(_ ticket: UUID) -> Bool {
        ticket == lifetime && session.featureFlagsLive && session.permitsCurrentRead(flags, currentSession: currentSession)
    }
}
