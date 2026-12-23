import SwiftUI

/// A mounted Original controller belongs to the exact source/person/artifact that opened it.
/// Masking keeps its ScrollView layout alive for live AND saved copies, so overlapping access
/// checks never replace the last visible offset with a collapsed zero position.
struct RecordExplanationOriginal: View {
    let repo: DossierMDRepository
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    let source: SourceRef
    let member: String
    let ownerId: String?
    let owner: ExplanationOut?
    let offline: Bool
    let pending: Bool
    let refreshKey: String
    let onDenied: () -> Void
    @State private var mounted = true
    @State private var lifetime = UUID()
    @State private var snapshot: SourceSnapshot?
    @State private var document: DocumentOut?
    @State private var checking = true
    @State private var localRetry = 0
    // DossierMD could not be asked: not a denial, so the reading stays.
    @State private var unchecked = false
    private var family: String { session.activeFamilyId }
    private var saved: Bool { offline || owner?.state == .historical || owner?.result?.historical == true }
    private var key: String { "\(lifetime):\(session.featureReadKey):\(source):\(member):\(ownerId ?? ""):\(owner?.state.rawValue ?? ""):\(owner?.result?.generated_at ?? ""):\(pending):\(offline):\(refreshKey):\(localRetry)" }
    var body: some View {
        let ticket = lifetime
        ZStack(alignment:.topLeading) {
            ScrollView {
                VStack(alignment:.leading,spacing:14) {
                    if let snapshot {
                        Text(explanationTitle(snapshot).title).font(.title2)
                        Text(explanationDate(snapshot))
                        Text(explanationVisibleCoverage(snapshot)).font(.footnote)
                        if saved || unchecked {
                            Text("Saved selected passages — not a current complete original")
                            if source.kind == .document { Text("The original file is not saved in the offline vault.") }
                        } else if source.kind == .document {
                            if let document {
                                DocumentPreviewCard(repo:repo,familyId:family,doc:document,allowDicom:session.flag("imaging_viewer"),concealed:pending || checking)
                                DocumentRow(repo:repo,familyId:family,doc:document,editable:false,imagingViewerEnabled:session.flag("imaging_viewer"))
                            } else { Text("Original file unavailable. Read the extracted text below or retry."); Button("Retry original file") { guard mounted, ticket == lifetime, session.featureFlagsLive, session.permitsCurrentRead(explanationReadFlags(source), currentSession: currentSession) else { return }; localRetry += 1 } }
                            Text("Extracted text").font(.headline)
                        } else { Text("Current record details").font(.headline) }
                        ForEach(snapshot.blocks,id:\.id) { block in
                            if saved || unchecked { Text(block.label).font(.headline); Text(block.text).textSelection(.enabled) }
                            else { ForEach(Array(explanationFacts(snapshot,block).enumerated()),id:\.offset) { _,field in Text(field.0).font(.headline); Text(field.1).textSelection(.enabled) } }
                        }
                    } else if saved || unchecked {
                        // No saved passages for this source: still labelled as saved, as on Android.
                        Text("Saved selected passages — not a current complete original")
                        if source.kind == .document { Text("The original file is not saved in the offline vault.") }
                    }
                    if unchecked { Text(LoadState<Void>.timedOutMessage); Button("Retry original") { guard mounted, ticket == lifetime, session.featureFlagsLive, session.permitsCurrentRead(explanationReadFlags(source), currentSession: currentSession) else { return }; localRetry += 1 } }
                }.padding().frame(maxWidth:.infinity,alignment:.leading)
            }.opacity(pending || checking ? 0 : 1).accessibilityHidden(pending || checking).allowsHitTesting(!pending && !checking)
            if pending || checking { Text("Checking access…").padding() }
        }
        .onAppear { mounted = true }
        .onDisappear { mounted = false; lifetime = UUID() }
        .onChange(of: session.featureReadKey) { _, _ in lifetime = UUID(); checking = true }
        .task(id:key) {
            guard mounted, ticket == lifetime, !pending else { return }
            checking = true; unchecked = false
            let stamp = repo.explanationScopeStamp()
            if ownerId != nil && (owner?.id != ownerId || owner?.result == nil) { onDenied(); return }
            if saved {
                switch savedOriginal(owner, source, family, member) {
                case .passages(let value): snapshot = value; document = nil; checking = false
                // Offline with no saved passages for this source: not checked, never a denial. Nothing
                // to retry either: the saved answer is all there is until the key changes (twin:
                // Android, `allowed = saved` with no retry).
                case .unchecked: snapshot = nil; document = nil; checking = false
                case .denied: onDenied()
                }
                return
            }
            guard session.featureFlagsLive, session.permitsCurrentRead(explanationReadFlags(source), currentSession: currentSession) else { return }
            do {
                let opening = try await boundedExplanationRead { [repo, family, source] in
                    try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(source), currentSession: currentSession) }
                    return try await repo.openRecordExplanation(family,source)
                }
                guard mounted, ticket == lifetime, session.featureFlagsLive, session.permitsCurrentRead(explanationReadFlags(source), currentSession: currentSession), stamp == repo.explanationScopeStamp() else { return }
                // Discovery that could only answer from the saved copy did not reach DossierMD.
                guard opening.preview != nil else { showUnchecked(); return }
                guard let value = opening.preview?.source, value.source == source, value.family_id == family, value.member_id == member else { onDenied(); return }
                // Metadata is not authorization; retain the current authorized text if its fetch fails.
                try session.assertCurrentRead(explanationReadFlags(source), currentSession: currentSession)
                let doc = source.kind == .document ? try? await boundedExplanationRead({ [repo, family, source] in
                    try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(source), currentSession: currentSession) }
                    return try await repo.api.document(family,source.id)
                }) : nil
                guard mounted, ticket == lifetime, session.featureFlagsLive, session.permitsCurrentRead(explanationReadFlags(source), currentSession: currentSession), stamp == repo.explanationScopeStamp() else { return }
                snapshot = value; document = doc?.member_id == member && doc?.id == source.id ? doc : nil; checking = false
            } catch {
                guard mounted, ticket == lifetime, session.featureFlagsLive, session.permitsCurrentRead(explanationReadFlags(source), currentSession: currentSession), stamp == repo.explanationScopeStamp() else { return }
                // A cancellation is not an answer. The saved copies changed mid-call, so ask
                // again; a vault still scoped to another family is re-scoped, and that closes this
                // Original through the authorization notice, so it is not re-asked in a loop.
                if explanationCancelled(error) { if stamp?.family == nil || stamp?.family == family { localRetry += 1 }; return }
                // Only DossierMD's own answer denies; anything else could not ask it.
                if explanationDenied(error) { onDenied() } else { showUnchecked() }
            }
        }
    }
    /// DossierMD could not be asked: the saved passages this reader already holds stand in, labelled
    /// as saved, with a retry. Only an answer from DossierMD is a denial.
    private func showUnchecked() {
        snapshot = owner?.result?.sources.first { $0.source == source && $0.family_id == family && $0.member_id == member }
        document = nil; unchecked = true; checking = false
    }
}
