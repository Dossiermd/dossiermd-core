import SwiftUI

/// Keep the entire source-owned layout mounted while authorization is pending, including
/// its title and expanded passage controls. The checking notice is outside this scroll view.
struct RecordExplanationProtectedScroll<Content: View>: View {
    let pending: Bool
    @ViewBuilder let content: () -> Content
    var body: some View {
        ScrollView { content() }
            .opacity(pending ? 0 : 1).accessibilityHidden(pending).allowsHitTesting(!pending)
    }
}

struct RecordExplanationSourceSelection: View {
    let blocks: [EvidenceBlock]
    @Binding var selected: Set<String>
    let disabled: Bool
    var body: some View {
        ForEach(blocks,id:\.id) { block in
            Toggle(isOn:Binding(get:{ selected.contains(block.id) },set:{ if $0 { selected.insert(block.id) } else { selected.remove(block.id) } })) {
                VStack(alignment:.leading) { ForEach(Array(selectedExplanationFacts(block.source.kind,block).enumerated()),id:\.offset) { _,field in Text(field.0); Text(field.1) } }
            }.disabled(disabled)
        }
    }
}

/// What a reader write that failed says. One the client stopped waiting for (a timeout) may still
/// have landed, so it is unconfirmed (`UNCONFIRMED_WRITE_MESSAGE`), never "couldn't"; anything else
/// keeps the reader's own line.
func explanationWriteFailure(_ error: Error, _ copy: String) -> String {
    (error as? URLError)?.code == .timedOut ? UNCONFIRMED_WRITE_MESSAGE : copy
}

@MainActor final class RecordExplanationsRefresh: ObservableObject {
    static let shared = RecordExplanationsRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}
struct RecordExplanationButton: View {
    let repo: DossierMDRepository; let session: Session?; let source: SourceRef
    @State private var showing = false
    var body: some View {
        if let session, session.flag("record_explanations") {
            Button("Understand this record") { showing = true }.fullScreenCover(isPresented: $showing) {
                RecordExplanation(repo: repo, session: session, source: source).id("\(session.me.id):\(session.activeFamilyId):\(source.kind):\(source.id)")
            }
        }
    }
}
private struct ReaderEvidence { var out: ExplanationOut; let block: EvidenceBlock; let key: String; let fromSaved: Bool }
private struct ReaderOriginal: Identifiable { let id = UUID(); let source: SourceRef; let member: String; let ownerId: String?; let fromSaved: Bool }

struct RecordExplanation: View {
    let repo: DossierMDRepository; let session: Session; let source: SourceRef
    @Environment(\.currentFeatureSession) private var currentSession
    @State private var mounted = true
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
    @ObservedObject private var connection = OfflineState.shared
    @ObservedObject private var realtime = RecordExplanationsRefresh.shared
    @State private var activeSource: SourceRef
    @State private var capability: CapabilityOut?
    @State private var members: [MemberDto] = []
    @State private var preview: SourcePreviewOut?
    @State private var authorizedMember: String?
    @State private var related: [SourceSnapshot] = []
    @State private var comparator: SourceSnapshot?
    @State private var selected: Set<String> = []
    @State private var comparisonSelected: Set<String> = []
    @State private var reading = RecordExplanationReading()
    @State private var offlineComparison: ExplanationRead?
    @State private var offlineNormal: ExplanationRead?
    @State private var evidence: ReaderEvidence?
    @State private var original: ReaderOriginal?
    @State private var returnCitation: String?
    @State private var pendingReturnCitation: String?
    @AccessibilityFocusState private var focusedSavedCitation: String?
    @State private var showParts = false
    @State private var showComparisonParts = false
    // The status line and whether the last read could not reach DossierMD (`RecordExplanationStatus`,
    // twin of Android's). Every other line is set through `error`.
    @State private var status = RecordExplanationStatus()
    private var error: String? { get { status.line } nonmutating set { status.say(newValue) } }
    private var readFailed: Bool { status.readFailed }
    @State private var busy = false
    @State private var checks = 0
    @State private var retry = 0
    @State private var readVersion = 0
    @State private var epoch = UUID()
    @State private var picker: String?
    @State private var candidates: [ExplanationCandidate] = []
    @State private var candidateLimit = 3
    @State private var candidateOffset = 0
    @State private var moreCandidates = false
    @State private var search = ""
    @State private var showSaved = false
    @State private var savedItems: [ExplanationOut] = []
    @State private var savedCursors: [String?] = [nil]
    @State private var nextCursor: String?
    @State private var savedChecking = 0
    @State private var savingId: String?
    // A read that failed is never shown as "unavailable" or "none": these
    // hold the failure so the view says so and offers the retry instead.
    @State private var savedFailed = false
    @State private var savedFromCache = false
    @State private var capabilityFailed = false
    @State private var candidatesFailed = false
    // The picker's Try again retries exactly the read that failed (twin: Android `candidatesFailedMore`).
    @State private var candidatesFailedMore = false
    // A saved explanation or comparison that could not be opened, and why (twin: Android `comparisonFailed`).
    @State private var cachedFailed: (saved: ExplanationRead, line: String)?
    // A related or earlier record discovery could not re-check: it stays as it was, and says so.
    @State private var relatedUnchecked = false

    init(repo: DossierMDRepository, session: Session, source: SourceRef) { self.repo = repo; self.session = session; self.source = source; _activeSource = State(initialValue: source) }
    private var family: String { session.activeFamilyId }
    private var subject: SourceSnapshot? { reading.read?.out.result?.sources.first ?? preview?.source }
    private var member: String? { subject?.member_id ?? authorizedMember }
    private var offline: Bool { connection.offline || reading.read?.isSaved == true || offlineComparison?.isSaved == true }
    private var canWrite: Bool { session.canEdit && !session.me.is_demo }
    private var blocks: [EvidenceBlock] { ([preview?.source].compactMap { $0 } + related).flatMap(\.blocks) }
    private var comparisonBlocks: [EvidenceBlock] { [preview?.source,comparator].compactMap { $0 }.flatMap(\.blocks) }
    private var selectionIdentity: String { "\(activeSource):\(selected.sorted()):\(related.map(\.source))" }
    private var comparisonIdentity: String { "\(activeSource):\(String(describing: comparator?.source)):\(comparisonSelected.sorted())" }
    private var refreshKey: String { "\(session.featureReadKey):\(retry):\(realtime.version):\(connection.offline):\(phase)" }
    private var pollKey: String { "\(reading.id ?? ""):\(readVersion):\(refreshKey)" }
    private var modal: Binding<Bool> { Binding(get: { original != nil || evidence != nil }, set: { if !$0 { closeEvidence() } }) }

    var body: some View {
        let ticket = epoch
        NavigationStack {
            RecordExplanationProtectedScroll(pending:checks > 0) {
                VStack(alignment: .leading, spacing: 16) {
                    if let subject {
                        Text(explanationTitle(subject).title).font(.title)
                        Text((members.first { $0.id == member }?.display_name ?? "Person in this family") + " · " + explanationDate(subject)).font(.subheadline)
                    }
                    if reading.read?.isSaved == true || offlineComparison != nil { Text(SAVED_EXPLANATION_BANNER).font(.footnote) }
                    HStack {
                        if let member { Button("Show original") { guard mounted, ticket == epoch, admits(activeSource) else { return }; original = ReaderOriginal(source:activeSource,member:member,ownerId:reading.read?.out.result == nil ? nil : reading.read?.out.id,fromSaved:false) } }
                        if member != nil { Button("Saved appointment questions") { showSaved.toggle() } }
                    }.disabled(checks > 0)
                    if let error { Text(error).foregroundStyle(Color.brandDestructive) }
                    ZStack(alignment: .topLeading) {
                        VStack(alignment: .leading, spacing: 16) {
                            if showSaved { savedList }
                            else if let out = reading.read?.out, out.result != nil {
                                RecordExplanationContent(out:out,canSave:canWrite && !offline,saving:savingId != nil,returningCitation:returnCitation,evidence:{ guard mounted, ticket == epoch else { return }; openEvidence($0,$1,$2,false) },save:{ guard mounted, ticket == epoch else { return }; saveQuestion($0,$1,$2) },isDemo:session.me.is_demo)
                            } else if offlineComparison != nil {
                                Text("A saved comparison is available.")
                            } else if [.queued,.working].contains(reading.read?.out.state) { Text(reading.read?.out.state == .queued ? "Queued" : "Preparing explanation…") }
                            else if !readFailed { Text(explanationReasonCopy(reading.read?.out.reason ?? preview?.reason)) }
                        }
                    }
                    if !connection.offline { Button("Reread") { guard mounted, ticket == epoch, admits(activeSource) else { return }; retry += 1 } }
                    if let saved = offlineComparison, reading.id != saved.out.id { Button("View saved comparison") { Task { guard mounted, ticket == epoch else { return }; await selectCached(saved) } } }
                    if let saved = offlineNormal, reading.id != saved.out.id { Button("View saved explanation") { Task { guard mounted, ticket == epoch else { return }; await selectCached(saved) } } }
                    cachedFailure
                    if let id = preview?.latest_historical_result_id { Button("View saved historical explanation") { openArtifact(id) } }
                    if let id = preview?.latest_comparison_result_id { Button("View saved comparison") { openArtifact(id) } }
                    if !showSaved, canWrite { writeControls.disabled(checks > 0) }
                }.padding().frame(maxWidth:760,alignment:.leading).frame(maxWidth:.infinity)
            }
            .overlay(alignment:.topLeading) { if checks > 0 { Text("Checking access…").padding() } }
            .navigationTitle("Understand this record").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement:.cancellationAction) { Button("Close") { dismiss() } } }
        }
        .task(id:"\(activeSource):\(refreshKey)") { await discover() }
        .task(id:pollKey) { await poll() }
        .task(id:"\(preview?.source?.revision ?? ""):\(offline):\(epoch):\(retry)") { await loadCapability() }
        .task(id:"\(member ?? ""):\(family)") {
            let expected = epoch; let stamp = repo.explanationScopeStamp()
            let value = (try? await repo.api.members(family)) ?? []
            if !Task.isCancelled, expected == epoch, stamp == repo.explanationScopeStamp() { members = value }
        }
        .task(id:"\(showSaved):\(member ?? ""):\(refreshKey)") { if showSaved { await loadSaved() } }
        .sheet(isPresented:modal,onDismiss:{ returnCitation = pendingReturnCitation; focusedSavedCitation = pendingReturnCitation; pendingReturnCitation = nil }) { overlay }
        .sheet(isPresented:Binding(get:{ picker != nil },set:{ if !$0 { picker = nil } })) { candidatePicker }
        .onReceive(NotificationCenter.default.publisher(for:.recordExplanationAuthorizationChanged).receive(on:RunLoop.main)) { note in
            if repo.ownsExplanationAuthorizationChange(note) { invalidate(); error = "The saved explanation is no longer available. Reread to check the current record." }
        }
        .onChange(of: session.featureReadKey) { _, _ in
            epoch = UUID(); candidates = []; picker = nil
            if !offline {
                for old in related where !session.permitsRead(explanationReadFlags(old.source)) { selected.subtract(old.blocks.map(\.id)) }
                related.removeAll { !session.permitsRead(explanationReadFlags($0.source)) }
                if let old = comparator, !session.permitsRead(explanationReadFlags(old.source)) { comparator = nil; comparisonSelected = [] }
                if !session.permitsRead(explanationReadFlags(activeSource)) { preview = nil; reading.discard(); original = nil; evidence = nil }
            }
        }
        .onAppear { mounted = true }
        .onDisappear { mounted = false; epoch = UUID(); candidates = []; picker = nil }
    }
    @ViewBuilder private var cachedFailure: some View {
        if let failed = cachedFailed {
            Text(failed.line).foregroundStyle(Color.brandDestructive)
            Button("Try again") { let ticket = epoch; Task { guard mounted, ticket == epoch else { return }; await selectCached(failed.saved) } }
        }
    }
    private var savedList: some View {
        VStack(alignment:.leading,spacing:14) {
            Text("Saved appointment questions").font(.title2)
            if savedFromCache { Text(SAVED_EXPLANATION_BANNER).font(.footnote) }
            ZStack(alignment:.topLeading) {
                VStack(alignment:.leading,spacing:14) {
                    ForEach(savedItems) { out in
                        if let result = out.result, let source = result.sources.first {
                            Text(explanationTitle(source).title).font(.headline); Text(explanationDate(source))
                            ForEach(result.saved_question_indices,id:\.self) { index in
                                Text(result.statements[index].text)
                                Text("Saved with this explanation").font(.footnote)
                                ForEach(result.statements[index].evidence_ids,id:\.self) { id in
                                    if let block = result.sources.flatMap(\.blocks).first(where:{ $0.id == id }) {
                                        Button("[\(explanationEvidenceNumbers(result)[id] ?? 0)]") { openEvidence(out,block,"\(out.id):saved:\(index):\(id)",true) }.accessibilityLabel("View source \(explanationEvidenceNumbers(result)[id] ?? 0) for saved question").accessibilityFocused($focusedSavedCitation,equals:"\(out.id):saved:\(index):\(id)")
                                    }
                                }
                                if canWrite { Button("Remove saved question") { saveQuestion(out,index,false) }.disabled(offline || savedFromCache || savingId != nil) }
                            }
                            Button("Open saved explanation") { openSaved(out) }
                        }
                    }
                    // A failed read is said where the list would be, with its retry, in web's and
                    // Android's words (SavedAppointmentQuestions, SectionReadError), offline included.
                    if savedFailed { Text("Saved questions are unavailable.").foregroundStyle(Color.brandDestructive); Button("Try again") { retry += 1 } }
                    else if savedItems.isEmpty { Text("No saved appointment questions in these results.") }
                }.opacity(savedChecking > 0 ? 0 : 1).accessibilityHidden(savedChecking > 0).allowsHitTesting(savedChecking == 0)
                if savedChecking > 0 { Text("Checking saved questions…") }
            }
            if let cursor = nextCursor { Button("Show more saved questions") { savedCursors.append(cursor); Task { await loadSaved() } }.disabled(savedChecking > 0) }
        }
    }
    private var writeControls: some View {
        let ticket = epoch
        return VStack(alignment:.leading,spacing:12) {
            if let primary = preview?.source {
                Text("Using this record").font(.headline)
                Button("Add related records") { guard mounted, ticket == epoch else { return }; openPicker("related") }.disabled(offline || related.count >= 5)
                ForEach(related,id:\.source) { source in Button("Remove related record: " + explanationTitle(source).title) { related.removeAll { $0.source == source.source }; selected.subtract(source.blocks.map(\.id)) }.disabled(offline) }
                if relatedUnchecked { Text("Couldn't check the related records."); Button("Try again") { retry += 1 } }
                DisclosureGroup("Choose specific parts",isExpanded:$showParts) { selection(blocks,$selected) }
                if !primary.blocks.contains(where:{ selected.contains($0.id) }) { Text("Choose at least one readable passage from the primary record.") }
                if !explanationWithinBudget(blocks.filter { selected.contains($0.id) }) { Text("Choose fewer passages (up to 24,000 characters and 256 passages).") }
                if capability?.available == false { Text("A plain-language explanation isn’t available. You can read the original text and details.") }
                if capabilityFailed { Text("Couldn't check whether a plain-language explanation is available. Reread to try again.") }
                Button(reading.read?.out.result == nil ? "Explain" : "Generate an updated explanation") { Task { guard mounted, ticket == epoch else { return }; await generate(compare:false,mode:.auto) } }.disabled(offline || busy || capability?.available != true || !primary.blocks.contains { selected.contains($0.id) } || !explanationWithinBudget(blocks.filter { selected.contains($0.id) }))
                Button("Read original text and details") { Task { guard mounted, ticket == epoch else { return }; await generate(compare:false,mode:.basic) } }.disabled(offline || busy || !primary.blocks.contains { selected.contains($0.id) } || !explanationWithinBudget(blocks.filter { selected.contains($0.id) }))
                Button("Compare with an earlier record") { guard mounted, ticket == epoch else { return }; openPicker("comparison") }.disabled(offline)
                if let comparator {
                    Text("Earlier: " + explanationTitle(comparator).title); Text(explanationDate(comparator))
                    DisclosureGroup("Choose specific parts to compare",isExpanded:$showComparisonParts) { selection(comparisonBlocks,$comparisonSelected) }
                    Button("Compare selected records") { Task { guard mounted, ticket == epoch else { return }; await generate(compare:true,mode:.basic) } }.disabled(offline || busy || !primary.blocks.contains { comparisonSelected.contains($0.id) } || !comparator.blocks.contains { comparisonSelected.contains($0.id) } || !explanationWithinBudget(comparisonBlocks.filter { comparisonSelected.contains($0.id) }))
                    Button("Remove earlier record") { self.comparator = nil; comparisonSelected = []; epoch = UUID() }.disabled(offline)
                }
            }
            if let out = reading.read?.out {
                Button("Delete explanation",role:.destructive) { Task {
                    let expected = epoch; let stamp = repo.explanationScopeStamp(); let mark = status.writeStarted()
                    // A delete that lands after the reader moved on leaves what it now shows (twin:
                    // Android's Delete explanation, `epoch == authorizationEpoch`).
                    do { try await boundedFormWrite { [repo, family, id = out.id] in try await repo.deleteRecordExplanation(family,id) }; if expected == epoch, stamp == repo.explanationScopeStamp() { withdraw(out.id); reading.discard(); retry += 1 } }
                    // Says its own outcome whatever else moved (a timed-out delete may have landed)
                    // unless the reader was withdrawn since. Twin: Android's Delete explanation.
                    catch { if !explanationCancelled(error), !status.withdrawnSince(mark), stamp == repo.explanationScopeStamp() { self.error = explanationWriteFailure(error,"Couldn't delete this explanation.") } }
                } }.disabled(offline || busy)
            }
        }
    }
    private func selection(_ blocks: [EvidenceBlock], _ selected: Binding<Set<String>>) -> some View {
        RecordExplanationSourceSelection(blocks:blocks,selected:selected,disabled:offline)
    }
    private var overlay: some View {
        NavigationStack {
            ZStack {
                if let evidence {
                    ScrollView {
                        VStack(alignment:.leading,spacing:14) {
                            if let source = evidence.out.result?.sources.first(where:{ $0.source == evidence.block.source }) { Text(explanationTitle(source).title).font(.title2); Text(explanationDate(source)) }
                            Text(evidence.block.label).font(.headline); Text(evidence.block.text).textSelection(.enabled)
                            Button("Open original") {
                                guard let source = evidence.out.result?.sources.first(where:{ $0.source == evidence.block.source }) else { return }
                                original = ReaderOriginal(source:source.source,member:source.member_id,ownerId:evidence.out.id,fromSaved:evidence.fromSaved)
                            }
                        }.padding().frame(maxWidth:.infinity,alignment:.leading)
                    }.opacity(original == nil && !evidencePending(evidence) ? 1 : 0).accessibilityHidden(original != nil || evidencePending(evidence)).allowsHitTesting(original == nil && !evidencePending(evidence))
                    if original == nil && evidencePending(evidence) { Text("Checking access…") }
                }
                if let original {
                    RecordExplanationOriginal(repo:repo,session:session,source:original.source,member:original.member,ownerId:original.ownerId,owner:owner(original.ownerId),offline:offline,pending:checks > 0 || original.fromSaved && savedChecking > 0 || savingId == original.ownerId,refreshKey:refreshKey + ":" + epoch.uuidString,onDenied:{
                        if let id = original.ownerId { withdraw(id); if reading.read?.out.id == id { reading.discard() } }
                        self.original = nil; error = "This original is no longer available. Reread to check access."
                    }).id(original.id)
                }
            }.navigationTitle(original == nil ? "Source evidence" : "Original")
                .toolbar { ToolbarItem(placement:.cancellationAction) { Button(original != nil && evidence != nil ? "Back to source" : "Back to record") { if original != nil && evidence != nil { original = nil } else { closeEvidence() } } } }
        }.presentationDetents([.large])
    }
    private var candidatePicker: some View {
        let ticket = epoch
        return NavigationStack {
            List {
                if let primary = preview?.source {
                    let rows = explanationCandidates(candidates,primary).filter { candidate in (picker == "comparison" || !related.contains { $0.source == candidate.source }) && (search.isEmpty || candidate.title.localizedCaseInsensitiveContains(search)) }
                    ForEach(Array(rows.prefix(candidateLimit))) { candidate in
                        Button { guard mounted, ticket == epoch, admits(candidate.source) else { return }; let compare = picker == "comparison"; picker = nil; Task { guard mounted, ticket == epoch else { return }; await choose(candidate.source,compare) } } label: { VStack(alignment:.leading) { Text(candidate.title); Text(candidate.dateLabel ?? explanationDate(candidate.date,approximate:candidate.approximate)).font(.footnote); Text(explanationCandidateReason(candidate,primary)).font(.footnote) } }
                    }
                    if rows.count > candidateLimit { Button("Show more") { candidateLimit += 3 } }
                    // A failed read is not an empty list: say so here, where the picker covers the reader.
                    if candidatesFailed { Text("Couldn't load related records."); Button("Try again") { candidatesFailed = false; Task { guard mounted, ticket == epoch else { return }; await loadCandidates(more:candidatesFailedMore) } } }
                    else if moreCandidates { Button("Load more records") { Task { guard mounted, ticket == epoch else { return }; await loadCandidates(more:true) } } }
                }
            }.opacity(checks > 0 ? 0 : 1).accessibilityHidden(checks > 0).allowsHitTesting(checks == 0)
                .searchable(text:$search).navigationTitle(picker == "comparison" ? "Choose an earlier record" : "Add related records").toolbar { Button("Close") { picker = nil } }
        }
    }
    private func owner(_ id: String?) -> ExplanationOut? {
        guard let id else { return nil }
        return reading.read?.out.id == id ? reading.read?.out : savedItems.first { $0.id == id }
    }
    private func evidencePending(_ evidence: ReaderEvidence) -> Bool { checks > 0 || evidence.fromSaved && savedChecking > 0 || savingId == evidence.out.id }
    private func openEvidence(_ out: ExplanationOut, _ block: EvidenceBlock, _ key: String, _ fromSaved: Bool) { returnCitation = nil; evidence = ReaderEvidence(out:out,block:block,key:key,fromSaved:fromSaved) }
    private func closeEvidence() { if let evidence { pendingReturnCitation = evidence.key }; original = nil; evidence = nil }
    private func withdraw(_ id: String) { if evidence?.out.id == id { evidence = nil }; if original?.ownerId == id { original = nil }; savedItems.removeAll { $0.id == id } }
    private func accept(_ next: ExplanationRead) {
        reading.read = next
        if let person = next.out.result?.sources.first?.member_id { authorizedMember = person }
        // An Original opened beside one still being written has no owner ("Show original"), so it stays
        // open here and answers only to its own access check. Android's has one: see its accept.
        if next.out.result == nil { withdraw(next.out.id) }
        else if evidence?.out.id == next.out.id { evidence?.out = next.out }
    }
    private func invalidate() {
        epoch = UUID(); reading.discard(); evidence = nil; original = nil; preview = nil; capability = nil; authorizedMember = nil; related = []; comparator = nil; selected = []; comparisonSelected = []; savedItems = []; savedCursors = [nil]; nextCursor = nil; offlineComparison = nil; offlineNormal = nil; relatedUnchecked = false; cachedFailed = nil
        // Nothing was read: the saved-questions view must not say there are none. Back to the
        // record, where the Reread the line names is. Twin: Android invalidate().
        showSaved = false; savedFailed = false; savedFromCache = false
    }
    /// What the reader shows was built from a source DossierMD says is gone: drop it, and read
    /// whatever discovery points the reader at next afresh, even the same id. Twin: Android `withdrawShown`.
    private func withdrawShown() { if let id = reading.id { withdraw(id) }; reading.discard() }
    /// `askAgainPastFence`, each ask bounded, until the reader moves on: a revocation moves the fence
    /// too, and withdrew the reader, so there is nothing to ask again for. Twin: Android `askAgain`.
    @MainActor private func askAgain<T: Sendable>(_ expected: UUID, _ ask: @escaping @Sendable () async throws -> T) async throws -> T {
        try await askAgainPastFence {
            guard expected == epoch else { throw CancellationError() }
            return try await boundedExplanationRead(ask)
        }
    }
    private func openArtifact(_ id: String) { reading.read = nil; evidence = nil; original = nil; reading.id = id; readVersion += 1 }
    @MainActor private func selectCached(_ cached: ExplanationRead) async {
        guard mounted, offline || (cached.out.result?.sources.allSatisfy { admits($0.source) } ?? admits(activeSource)) else { return }
        cachedFailed = nil
        if !session.featureFlagsLive || !session.permitsRead(explanationReadFlags(activeSource)) {
            guard currentSession()?.featureReadKey == session.featureReadKey else { return }
            reading.id = cached.out.id; accept(cached)
            return
        }
        let expected = epoch, ref = activeSource, stamp = repo.explanationScopeStamp()
        checks += 1; defer { checks -= 1 }
        do {
            let next = try await askAgain(expected) { [repo, family, member] in try await selectCachedExplanation(family,cached,ref,member,read:{ family, id in
                try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(ref), currentSession: currentSession) }
                return try await repo.readRecordExplanation(family,id)
            }) }
            guard !Task.isCancelled, expected == epoch, ref == activeSource, stamp == repo.explanationScopeStamp() else { return }
            reading.id = next.out.id; accept(next)
            if next.out.result == nil {
                if offlineComparison?.out.id == next.out.id { offlineComparison = nil }
                if offlineNormal?.out.id == next.out.id { offlineNormal = nil }
            }
        } catch {
            guard !Task.isCancelled, !explanationCancelled(error), expected == epoch, stamp == repo.explanationScopeStamp() else { return }
            let line = explanationReadFailure(error,"This saved explanation is unavailable. Reread to check access.")
            // Only DossierMD's own denial withdraws it; otherwise what is on screen stays, with a retry.
            guard explanationDenied(error) else { cachedFailed = (cached, line); return }
            withdraw(cached.out.id)
            if offlineComparison?.out.id == cached.out.id { offlineComparison = nil }
            if offlineNormal?.out.id == cached.out.id { offlineNormal = nil }
            self.error = line
        }
    }
    private func openSaved(_ out: ExplanationOut) {
        guard let primary = out.result?.sources.first else { return }
        epoch = UUID(); related = []; comparator = nil; selected = []; comparisonSelected = []; preview = nil; evidence = nil; original = nil
        authorizedMember = primary.member_id; reading.read = offline ? ExplanationRead(out:out,isSaved:true) : nil; reading.id = out.id; activeSource = primary.source; showSaved = false; readVersion += 1; retry += 1
    }
    @MainActor private func discover() async {
        guard mounted, !Task.isCancelled, currentSession()?.featureReadKey == session.featureReadKey, phase == .active else { return }
        cachedFailed = nil
        if !session.featureFlagsLive || !session.permitsRead(explanationReadFlags(activeSource)) {
            // An unavailable live domain cannot take away an already authorized local copy.
            // This branch never calls live discovery and never catches a live 401/403.
            let expected = epoch, ref = activeSource, stamp = repo.explanationScopeStamp()
            let saved = try? await repo.savedRecordExplanation(family, ref)
            let comparison = try? await repo.savedRecordComparison(family, ref)
            guard mounted, !Task.isCancelled, expected == epoch, currentSession()?.featureReadKey == session.featureReadKey,
                  stamp == repo.explanationScopeStamp(), ref == activeSource else { return }
            preview = nil; capability = nil; related = []; comparator = nil
            offlineNormal = saved; offlineComparison = comparison
            reading.discard()
            if let local = saved ?? comparison {
                authorizedMember = local.out.result?.sources.first?.member_id
                accept(local)
            }
            return
        }
        guard admits(activeSource) else { return }
        // Re-captured after a drop this discovery makes itself, so it carries on with the rest, the
        // earlier record and the tail. Twin: Android discover's `epoch = authorizationEpoch`.
        var expected = epoch; let ref = activeSource, stamp = repo.explanationScopeStamp()
        let previous = preview?.source
        let said = status.discoveryStarted()
        checks += 1; defer { checks -= 1 }
        do {
            let opening = try await askAgain(expected) { [repo, family] in
                try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(ref), currentSession: currentSession) }
                return try await repo.openRecordExplanation(family,ref)
            }
            guard admits(ref), expected == epoch, stamp == repo.explanationScopeStamp(), ref == activeSource else { return }
            status.discoveryLanded(since: said); relatedUnchecked = false
            if let current = opening.preview?.source {
                guard current.family_id == family, current.source == ref, member == nil || current.member_id == member else { status.withdrawn(); invalidate(); error = "This record changed person. Reread to check the current record."; return }
                preview = opening.preview; authorizedMember = current.member_id
                if reading.id == nil && selected.isEmpty && explanationWithinBudget(current.blocks) { selected = Set(current.blocks.map(\.id)) }
                for old in related {
                    let value = await recheck(old.source, expected)
                    guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp() else { return }
                    // A cancellation says nothing: a revocation announces itself. Twin: Android
                    // rethrows the CancellationException.
                    if case .cancelled = value { return }
                    // The first record that could not be checked stops the rest (the earlier record
                    // too): each would spend a full budget behind "Checking access…". Twin: Android.
                    guard case .current(let checked) = value else { relatedUnchecked = true; break }
                    if let next = checked, next.member_id == current.member_id, next.family_id == family, next.source == old.source { related = related.map { $0.source == old.source ? next : $0 } }
                    else {
                        // DossierMD says this one can no longer be used: drop it, say so, and check the
                        // rest, the earlier record and the saved copies too. The new epoch ends the
                        // poll, so readVersion starts it again. Twin: Android.
                        related.removeAll { $0.source == old.source }; selected.subtract(old.blocks.map(\.id)); epoch = UUID(); expected = epoch; readVersion += 1
                        if reading.read?.out.result?.sources.contains(where:{ $0.source == old.source }) == true { withdrawShown() }
                        error = "A related record is no longer available."
                    }
                }
                if !relatedUnchecked, let old = comparator {
                    let value = await recheck(old.source, expected)
                    guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp() else { return }
                    switch value {
                    case .cancelled: return
                    case .unchecked: relatedUnchecked = true
                    case .current(let checked):
                        if let next = checked, next.member_id == current.member_id, next.family_id == family, next.source == old.source { comparator = next }
                        else { comparator = nil; comparisonSelected = []; epoch = UUID(); expected = epoch; readVersion += 1; if reading.read?.out.result?.comparison != nil { withdrawShown() }; error = "The earlier record is no longer available." }
                    }
                }
            } else {
                preview = opening.preview
                if opening.saved == nil {
                    if previous != nil || comparator != nil || !related.isEmpty || busy { epoch = UUID() }
                    related = []; comparator = nil; selected = []; comparisonSelected = []; capability = nil
                    if previous != nil && reading.read?.out.state != .historical { if let id = reading.id { withdraw(id) }; reading.discard() }
                }
            }
            // Off the main actor: the saved comparison is decrypted and parsed from the vault.
            var comparison = opening.comparison
            if comparison == nil, opening.saved != nil { comparison = try? await repo.savedRecordComparison(family,ref) }
            guard !Task.isCancelled, stamp == repo.explanationScopeStamp(), ref == activeSource else { return }
            offlineNormal = opening.saved
            offlineComparison = comparison
            if let saved = opening.saved, reading.id == nil || reading.id == saved.out.id { accept(saved) }
            reading.id = reading.id ?? opening.saved?.out.id ?? opening.preview?.latest_result_id
        } catch {
            // A cancellation is not DossierMD's answer, and a revocation announces itself. Nothing is
            // withdrawn and nothing reads as unavailable.
            guard !Task.isCancelled, !explanationCancelled(error), stamp == repo.explanationScopeStamp(), ref == activeSource else { return }
            // Only DossierMD's own denial withdraws what is on screen, and it does so even when the
            // notice of its evicted saved copy got here first. Any other failure keeps it, and says
            // nothing over a reader that moved on meanwhile. Twin: Android discover.
            let denied = explanationDenied(error)
            guard denied || expected == epoch else { return }
            if denied { status.withdrawn(); invalidate() }
            status.failedRead(explanationReadFailure(error,"This record is unavailable. Try again."), denied: denied)
        }
    }
    /// See `recheckExplanationSource`: only DossierMD's own answer says the record is gone.
    private func recheck(_ ref: SourceRef, _ expected: UUID) async -> ExplanationRecheck {
        await recheckExplanationSource { [repo, family] in
            try await MainActor.run { guard expected == epoch else { throw CancellationError() }; try session.assertCurrentRead(explanationReadFlags(ref), currentSession: currentSession) }
            return try await repo.openRecordExplanation(family,ref)
        }
    }
    @MainActor private func loadCapability() async {
        guard admits(activeSource), !offline, let source = preview?.source else { capability = nil; capabilityFailed = false; return }
        let expected = epoch, stamp = repo.explanationScopeStamp()
        let value: CapabilityOut?
        do { value = try await boundedExplanationRead { [repo, family] in
            try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(activeSource), currentSession: currentSession) }
            return try await repo.rawApi.explanationCapability(family)
        } } catch { value = nil }
        if admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp(), source.revision == preview?.source?.revision { capability = value; capabilityFailed = value == nil }
    }
    @MainActor private func poll() async {
        guard admits(activeSource), let id = reading.id, phase == .active, !connection.offline else { return }
        let expected = epoch, stamp = repo.explanationScopeStamp(), start = Date()
        do {
            while admits(activeSource) {
                checks += 1
                let next: ExplanationRead
                do { next = try await askAgain(expected) { [repo, family] in try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(activeSource), currentSession: currentSession) }; return try await repo.readRecordExplanation(family,id) }; checks -= 1 }
                catch { checks -= 1; throw error }
                guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp(), reading.id == id else { return }
                status.pollLanded()
                if let primary = next.out.result?.sources.first, primary.source != activeSource || primary.family_id != family || member != nil && primary.member_id != member { withdraw(id); reading.discard(); return }
                accept(next)
                guard let interval = explanationPollInterval(next.out.state,Int64(Date().timeIntervalSince(start)*1000),phase == .active,!next.isSaved && !connection.offline) else { break }
                try await Task.sleep(nanoseconds:UInt64(interval)*1_000_000)
            }
        } catch { if !Task.isCancelled, !explanationCancelled(error), expected == epoch, stamp == repo.explanationScopeStamp() {
            // Only DossierMD's own denial withdraws the explanation on screen.
            let denied = explanationDenied(error)
            if denied { withdraw(id); reading.read = nil }
            status.failedRead(explanationReadFailure(error,"This explanation is unavailable. Try again."), denied: denied, poll: true)
        } }
    }
    @MainActor private func generate(compare: Bool, mode: ExplanationCreateMode) async {
        guard admits(activeSource), !offline, canWrite, let primary = preview?.source else { return }
        if compare && (comparator == nil || comparator?.member_id != primary.member_id) { return }
        let identity = compare ? comparisonIdentity : selectionIdentity, expected = epoch, stamp = repo.explanationScopeStamp()
        busy = true; defer { busy = false }
        let mark = status.writeStarted()
        do {
            var body = ExplanationCreate(block_ids:(compare ? comparisonSelected : selected).sorted(),mode:compare ? .basic : mode,refresh:!compare && (reading.read?.out.result != nil || reading.read?.out.state == .failed),related_sources:compare ? [comparator!.source] : related.map(\.source),source:activeSource)
            body.comparison = compare
            let value = try await boundedFormWrite { [repo, family, body] in
                try await MainActor.run {
                    guard mounted, expected == epoch else { throw CancellationError() }
                    for ref in [body.source] + body.related_sources { try session.assertCurrentRead(explanationReadFlags(ref), currentSession: currentSession) }
                }
                return try await repo.requestRecordExplanation(family,body)
            }
            guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp(), identity == (compare ? comparisonIdentity : selectionIdentity) else { return }
            openArtifact(value.id)
        } catch {
            // Says its own outcome whatever else moved unless it was cancelled or the reader
            // was withdrawn since (`RecordExplanationStatus`). Twin: Android generate.
            guard !explanationCancelled(error), !status.withdrawnSince(mark), stamp == repo.explanationScopeStamp() else { return }
            self.error = explanationWriteFailure(error,"Couldn't create this result. Try again.")
        }
    }
    private func saveQuestion(_ out: ExplanationOut, _ index: Int, _ save: Bool) {
        guard !offline, canWrite, savingId == nil, let result = out.result else { return }
        guard let indices = try? explanationQuestionSelection(result,index,save:save) else { error = "You can save up to three questions with this explanation."; return }
        let expected = epoch, stamp = repo.explanationScopeStamp(); savingId = out.id
        let mark = status.writeStarted()
        Task { @MainActor in
            defer { savingId = nil }
            do {
                let confirmed = try await boundedFormWrite { [repo, family, id = out.id] in try await repo.saveRecordExplanationQuestions(family,id,indices) }
                guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp() else { return }
                if reading.read?.out.id == out.id { accept(confirmed) }
                if confirmed.out.result == nil { withdraw(out.id) }
                savedItems.removeAll { $0.id == out.id }
                if confirmed.out.result?.saved_question_indices.isEmpty == false { savedItems.append(confirmed.out) }
                if evidence?.out.id == out.id { evidence?.out = confirmed.out }
            } catch {
                // Nothing to say for a cancellation, or when the reader was withdrawn since it
                // started (an answered denial's revocation, a scope change): that withdrawal's own line
                // says why. Otherwise the write says its own outcome whatever else moved
                // meanwhile, a move to another explanation included. Twin: Android saveQuestion.
                guard !explanationCancelled(error), !status.withdrawnSince(mark), stamp == repo.explanationScopeStamp() else { return }
                // Only DossierMD's own answer withdraws the explanation or the saved entry. A request
                // that never reached it, or one the client stopped waiting for (it may have landed),
                // keeps what is on screen rather than reading as unavailable or "none".
                if explanationDenied(error) { withdraw(out.id); if reading.read?.out.id == out.id { reading.read = nil } }
                self.error = explanationWriteFailure(error,"Couldn't save this question. Reread to check access.")
            }
        }
    }
    @MainActor private func loadSaved() async {
        guard mounted, session.permitsCurrentRead(["record_explanations"], currentSession: currentSession), let member else { return }
        let expected = epoch, stamp = repo.explanationScopeStamp(); savedChecking += 1; defer { savedChecking -= 1 }
        do {
            var items: [ExplanationOut] = []; var cursor: String?; var fromCache = offline
            // Offline nothing was asked: an empty vault is not "no saved questions".
            if offline { items = try savedQuestionsNotChecked(try await repo.offlineRecordExplanationQuestions(family,member),URLError(.notConnectedToInternet)) }
            else {
                do {
                    for requested in savedCursors {
                        let page = try await askAgain(expected) { [repo, family] in
                            try await MainActor.run { try session.assertCurrentRead(["record_explanations"], currentSession: currentSession) }
                            return try await repo.savedRecordExplanationQuestions(family,member,requested)
                        }
                        guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp(), self.member == member else { return }
                        items += page.items; cursor = page.next_cursor
                    }
                } catch let error where OfflinePolicy.isUnreachable(error) {
                    // DossierMD could not be asked: the saved copies answer, as they do offline. None
                    // saved is not "none": the failure surfaces instead.
                    items = try savedQuestionsNotChecked(try await repo.offlineRecordExplanationQuestions(family,member),error)
                    cursor = nil; fromCache = true
                }
            }
            guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp(), self.member == member else { return }
            var seen: Set<String> = []; savedItems = items.filter { seen.insert($0.id).inserted }; nextCursor = cursor; savedFailed = false; savedFromCache = fromCache
            if let id = evidence?.out.id, evidence?.fromSaved == true { if let refreshed = savedItems.first(where:{ $0.id == id }) { evidence?.out = refreshed } else { withdraw(id) } }
            if let original, original.fromSaved, !savedItems.contains(where:{ $0.id == original.ownerId }) { self.original = nil }
        } catch { if !Task.isCancelled, !explanationCancelled(error), expected == epoch, stamp == repo.explanationScopeStamp() { if let id = evidence?.out.id, evidence?.fromSaved == true { withdraw(id) }; if original?.fromSaved == true { original = nil }; savedItems = []; nextCursor = nil; savedFailed = true; savedFromCache = false } }
    }
    private func admits(_ source: SourceRef) -> Bool {
        mounted && session.featureFlagsLive && session.permitsCurrentRead(explanationReadFlags(source), currentSession: currentSession)
    }
    private func openPicker(_ mode: String) { guard admits(activeSource) else { return }; picker = mode; search = ""; candidateLimit = 3; candidatesFailed = false; Task { await loadCandidates(more:false) } }
    @MainActor private func loadCandidates(more: Bool) async {
        guard admits(activeSource), let primary = preview?.source else { return }
        let expected = epoch, stamp = repo.explanationScopeStamp(), offset = more ? candidateOffset : 0, active = activeSource
        do {
            // ONE outer bound over every request the picker needs, not one per request.
            let (docs, records, document, panels, supplements) = try await boundedExplanationRead { [repo, family] () async throws -> ([DocumentOut], [RecordOut], DocumentOut?, [LabPanelOut], [SupplementOut]) in
                try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(active), currentSession: currentSession) }
                let docs = session.flag("documents") ? try await repo.rawApi.documents(family,memberId:primary.member_id,limit:100,offset:offset) : []
                try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(active), currentSession: currentSession) }
                let records = try await repo.rawApi.records(family,memberId:primary.member_id,limit:100,offset:offset)
                var document: DocumentOut?
                if active.kind == .document, session.flag("documents") { document = try? await repo.rawApi.document(family,active.id) }
                if more { return (docs, records, document, [], []) }
                try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(active), currentSession: currentSession) }
                let panels = session.flag("labs") ? try await repo.rawApi.labPanelHistory(family,memberId:primary.member_id).items : []
                try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(active), currentSession: currentSession) }
                let supplements = try await repo.rawApi.supplements(family,memberId:primary.member_id,includeInactive:true)
                return (docs, records, document, panels, supplements)
            }
            var rows = records.map { ExplanationCandidate(source:SourceRef(id:$0.id,kind:.record),title:$0.title,member:$0.member_id,date:$0.occurred_on,type:$0.record_type,approximate:$0.occurred_on_approximate,dateLabel:recordDateLabel(precision:$0.date_precision,year:$0.occurred_year,day:$0.occurred_on,approximate:$0.occurred_on_approximate)) }
            var linked = explanationLinkedSources(active,docs)
            if let document, document.member_id == primary.member_id {
                linked.formUnion(document.linked_record_ids.map { SourceRef(id:$0,kind:.record) })
            }
            rows += docs.map { doc in ExplanationCandidate(source:SourceRef(id:doc.id,kind:.document),title:doc.displayName,member:doc.member_id,date:doc.document_date,type:doc.document_type) }
            rows += panels.map { ExplanationCandidate(source:SourceRef(id:$0.id,kind:.lab_panel),title:$0.panel_name,member:$0.member_id,date:$0.collected_on,type:$0.panel_type) }
            rows += supplements.map { ExplanationCandidate(source:SourceRef(id:$0.id,kind:.supplement),title:$0.name,member:$0.member_id,date:$0.started_on,type:$0.kind) }
            guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp(), primary.source == preview?.source?.source, primary.member_id == preview?.source?.member_id else { return }
            rows = rows.map { var item = $0; item.linked = linked.contains(item.source); return item }
            candidates = (more ? candidates : []) + rows; candidateOffset = offset + 100; candidatesFailed = false
            // A page that left private entries out can be short, or empty, without being the last.
            moreCandidates = docs.count == 100 || records.count == 100
                || PrivateOmitted.shared.pageLeftOut(family, "records", offset: offset)
                || PrivateOmitted.shared.pageLeftOut(family, "documents", offset: offset)
        } catch { if expected == epoch { candidatesFailed = true; candidatesFailedMore = more } }
    }
    @MainActor private func choose(_ ref: SourceRef, _ compare: Bool) async {
        guard admits(ref) else { return }
        let expected = epoch, stamp = repo.explanationScopeStamp()
        do {
            let next = try await askAgain(expected) { [repo, family] in
                try await MainActor.run { try session.assertCurrentRead(explanationReadFlags(ref), currentSession: currentSession) }
                return try await repo.openRecordExplanation(family,ref)
            }
            guard admits(activeSource), expected == epoch, stamp == repo.explanationScopeStamp() else { return }
            // Discovery that could only answer from the saved copy did not reach DossierMD.
            guard next.preview != nil else { error = LoadState<Void>.timedOutMessage; return }
            guard let snapshot = next.preview?.source, snapshot.source == ref, snapshot.family_id == family, snapshot.member_id == preview?.source?.member_id else { error = "This related record is unavailable."; return }
            if compare { comparator = snapshot; comparisonSelected = Set(([preview?.source].compactMap { $0 } + [snapshot]).flatMap(\.blocks).map(\.id)) }
            else if related.count < 5 && !related.contains(where:{ $0.source == ref }) { related.append(snapshot); selected.formUnion(snapshot.blocks.map(\.id)) }
        } catch {
            // Only DossierMD's own answer says the record is unavailable (twin: Android's picker).
            guard expected == epoch, !explanationCancelled(error) else { return }
            self.error = explanationDenied(error) ? "This related record is unavailable." : OfflinePolicy.isUnreachable(error) ? LoadState<Void>.timedOutMessage : "Couldn't check this related record. Try again."
        }
    }
}

// TWIN: web/src/lib/recordExplanations.ts / Android ui/RecordExplanation.kt source admission.
func explanationReadFlags(_ source: SourceRef) -> [String] {
    ["record_explanations"] + (source.kind == .document ? ["documents"] : source.kind == .lab_panel ? ["labs"] : [])
}
