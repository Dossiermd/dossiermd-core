import SwiftUI

/// The ONE document-review control: "Mark review complete" with the version the review was
/// opened at, "Reopen review", and the two 409 refusals in the server's words. Stateless: the host
/// owns the pin (one login, family and document), the live reads and the write; this view only
/// renders and reports taps. Nothing is queued offline or retried automatically.
/// TWIN: web components/DocumentReviewSection.tsx ↔ Android ui/DocumentReviewSection.kt; logic in
/// `UI/DocumentReview.swift`.
struct DocumentReviewSection: View {
    /// The latest server-confirmed metadata (its stamp is the status shown).
    let document: DocumentOut
    /// nil until the host has pinned this review from a live read.
    let pin: ReviewPin?
    /// A writer: viewers see the status, never an action.
    let editable: Bool
    /// Suggestions or the pin read are still loading: completion and refresh wait for them.
    let settling: Bool
    /// A review write is on the wire.
    let busy: Bool
    let message: String?
    let onRefresh: () -> Void
    let onMark: (DocumentUpdate) -> Void
    let onReopen: () -> Void
    /// "Refresh suggestions" on the extraction screen; "Refresh review" where no preview runs.
    var refreshLabel = REFRESH_SUGGESTIONS

    var body: some View {
        let status = reviewStatusLabel(reviewedAt: document.extraction_reviewed_at, method: document.reviewMethod)
        let stale = pin?.stale == true
        // A pin read that did not land leaves the version unknown: offer the same re-read.
        let needsRefresh = stale || (pin == nil && !settling)
        let completion = pin.flatMap(completeReviewBody)
        // Rendered inside the host's extraction card, so a heading rather than a nested card.
        VStack(alignment: .leading, spacing: 8) {
            Divider()
            Text("Review").font(.headline).accessibilityAddTraits(.isHeader)
            if let status {
                Text(status).font(.subheadline.weight(.medium))
                    .accessibilityIdentifier("document.review.status")
            }
            if stale {
                // Announced like web's role="alert" and Android's polite live region.
                Text(REVIEW_CHANGED_MESSAGE).font(.subheadline).foregroundStyle(Color.brandDestructive)
                    .onAppear { AccessibilityNotification.Announcement(REVIEW_CHANGED_MESSAGE).post() }
            }
            if needsRefresh {
                Button { onRefresh() } label: { Text(refreshLabel).frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .disabled(settling)
                    .accessibilityIdentifier("document.review.refresh")
            }
            if editable {
                if status != nil {
                    Button { onReopen() } label: { Text(REOPEN_REVIEW).frame(maxWidth: .infinity) }
                        .buttonStyle(.bordered)
                        .disabled(busy)
                        .accessibilityIdentifier("document.review.reopen")
                } else {
                    MutedText(REVIEW_HELPER)
                    Button { if let completion { onMark(completion) } } label: { Text(MARK_REVIEW_COMPLETE).frame(maxWidth: .infinity) }
                        .buttonStyle(.borderedProminent)
                        .disabled(completion == nil || settling || busy)
                        .accessibilityIdentifier("document.review.mark")
                }
            }
            if let message {
                Text(message).font(.subheadline).foregroundStyle(Color.brandDestructive)
                    .onAppear { AccessibilityNotification.Announcement(message).post() }
                    .onChange(of: message) { _, next in AccessibilityNotification.Announcement(next).post() }
            }
        }
    }
}

/// The review of ONE login/family/document: the version pinned from a LIVE document read
/// (rawApi: never the offline vault), the one bounded write (rawApi: never queued, never retried)
/// and its refusals. Both hosts use it — `ExtractSection` and `MetadataDocumentReview` — so the
/// action exists wherever metadata says parsed/skipped: with zero suggestions, a preview error, a
/// denied extraction, or no extraction at all (a document excluded from processing, or one whose
/// scan gate is not open). TWIN: Android `DocumentReviewState` ↔ web ParseDocumentPage review pin.
@MainActor final class DocumentReviewModel: ObservableObject {
    /// The latest server-confirmed metadata this review read or wrote.
    @Published var doc: DocumentOut?
    @Published var pin: ReviewPin?
    @Published var busy = false
    @Published var message: String?
    /// The pin read is in flight (true until the first one settles, so nothing flashes).
    @Published var reading = true

    /// A suggestion response's stamped version: a different one retires the pin.
    func observe(_ version: Int?) { pin = pin.map { observePreviewVersion($0, version) } }

    /// The host's scope changed: drop the pin and anything on the wire's busy state.
    func reset() { pin = nil; message = nil; busy = false }

    /// Start a new pinned review from a LIVE read. A read that fails leaves the version unknown,
    /// which never sends; `accept` drops an answer for a retired host.
    func repin(documentId: String, parseStatus: String?,
               read: @escaping @Sendable () async throws -> DocumentOut, accept: () -> Bool) async {
        pin = nil
        message = nil
        guard isReviewable(parseStatus) else { reading = false; return }
        reading = true
        defer { reading = false }
        guard let live = try? await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, read),
              !Task.isCancelled, accept(), live.id == documentId else { return }
        doc = live
        pin = pinReview(live)
    }

    /// "Mark review complete" / "Reopen review": one bounded PATCH. Only a success changes the
    /// shown state; `document_review_changed` retires the pin until a refresh re-pins. `owns` says
    /// the attempt still belongs to the host's scope, `accept` that its answer may be shown.
    func send(_ body: DocumentUpdate, write: @escaping @Sendable () async throws -> DocumentOut,
              owns: @escaping @MainActor () -> Bool, accept: @escaping @MainActor () -> Bool) -> Task<Void, Never>? {
        guard !busy else { return nil }
        let reopening = body.extraction_reviewed == false
        busy = true
        message = nil
        return Task { @MainActor in
            var answer: DocumentOut?
            var failure: Error?
            do {
                answer = try await OfflinePolicy.withDeadline(OfflinePolicy.formWriteDeadline, write)
            } catch is CancellationError {
                if owns() { busy = false }
                return
            } catch { failure = error }
            guard owns() else { return }
            busy = false
            guard accept() else { return }
            if let answer { doc = answer; return }
            let refusal = documentReviewRefusalOf(failure)
            if refusal == REVIEW_CHANGED_CODE {
                pin = pin.map(retireReview)
            } else {
                message = refusal.map(documentReviewRefusalMessage) ?? (reopening ? REVIEW_REOPEN_FAILED : REVIEW_MARK_FAILED)
            }
        }
    }
}

/// The review where no suggestions load: a document excluded from processing (the server marks it
/// "skipped") or whose scan gate is not open. Metadata alone pins it, and "Refresh suggestions"
/// re-reads only the document. Web renders its one section for every parsed/skipped document the
/// same way (ParseDocumentPage); TWIN: Android `MetadataDocumentReview`.
struct MetadataDocumentReview: View {
    let repo: DossierMDRepository
    let session: Session
    let currentSession: () -> Session?
    let doc: DocumentOut
    let editable: Bool

    @StateObject private var review = DocumentReviewModel()
    @State private var lifetime = UUID()
    @State private var mounted = true
    @State private var refresh = 0
    @State private var jobs: [Task<Void, Never>] = []

    // Metadata only: independent of automatic extraction, and never an extraction request.
    private var flags: [String] { ["documents"] }

    var body: some View {
        let ticket = lifetime
        let shown = review.doc ?? doc
        Group {
            if isReviewable(shown.parse_status) {
                DocumentReviewSection(document: shown, pin: review.pin, editable: editable && session.canEdit,
                    settling: review.reading, busy: review.busy, message: review.message,
                    onRefresh: { guard admitted(ticket), !review.reading else { return }; refresh += 1 },
                    onMark: { send($0, ticket) },
                    onReopen: { send(reopenReviewBody(), ticket) },
                    refreshLabel: REFRESH_REVIEW)
            }
        }
        .onAppear { mounted = true }
        .onDisappear {
            mounted = false; lifetime = UUID(); jobs.forEach { $0.cancel() }; jobs = []; review.reset()
        }
        .onChange(of: "\(session.featureReadKey(flags))|\(doc.id)") { _, _ in
            lifetime = UUID(); jobs.forEach { $0.cancel() }; jobs = []; review.reset()
        }
        .task(id: "\(lifetime)|\(session.featureReadKey(flags))|\(doc.id)|\(refresh)") {
            guard admitted(ticket) else { return }
            let api = repo.rawApi, family = session.activeFamilyId, id = doc.id
            await review.repin(documentId: id, parseStatus: (review.doc ?? doc).parse_status,
                read: { try await api.document(family, id) }, accept: { admitted(ticket) })
        }
    }

    private func admitted(_ ticket: UUID) -> Bool {
        mounted && ticket == lifetime && session.featureFlagsLive
            && session.permitsCurrentRead(flags, currentSession: currentSession)
    }

    private func send(_ body: DocumentUpdate, _ ticket: UUID) {
        guard admitted(ticket), editable, session.canEdit,
              (try? session.assertCurrentWrite(flags, currentSession: currentSession)) != nil else { return }
        let api = repo.rawApi, family = session.activeFamilyId, id = doc.id
        if let job = review.send(body, write: { try await api.updateDocument(family, id, body) },
                                 owns: { ticket == lifetime }, accept: { admitted(ticket) }) {
            jobs.append(job)
        }
    }
}
