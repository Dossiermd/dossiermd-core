import SwiftUI

// The report review: the canonical copy, the 409 review refusals, the pure
// in-memory review state and the ONE review view every native consumer reuses (the person
// share-link dialog, the Reports builder and the hub share dialog).
// TWIN: web/src/lib/reportReview.ts (+ components/ReportReview.tsx) ↔ Android ui/ReportReview.kt.
// Copy and refusal vectors pinned by tests/fixtures/report_review_v1.json.
//
// The receipt (`preview.review_token`) lives ONLY in this state: never a URL, preferences,
// clipboard, analytics, offline queue or vault. `invalidateReview` drops it.

// MARK: - pure (begin) — Foundation only; the harness runs this block standalone.

/// The canonical copy (byte-identical on web, Android and iOS).
enum ReportReviewCopy {
    static let REVIEW_HEADING = "Review what your doctor will see"
    static let REVIEW_ACTION = "Review what your doctor will see"
    static let SECTIONS_HEADING = "Sections to include"
    static let SENSITIVE_GROUP = "Only include these if you want to share them."
    static let UNSUPPORTED_DOMAINS = "Journal entries and sexual-activity logs are not included in reports."
    static let HEREDITARY_ACK =
        "I understand this includes health information about relatives. Their names are hidden, but their relationship may identify them."
    static let LIVE_LINK_WARNING =
        "This link shows the selected sections as they change until it expires. Anyone with the link and password can open it. Revoking it stops future access; it cannot remove copies already saved."
    static let EMPTY_REPORT = "No data in these sections"
    static let REVIEW_REQUIRED = "Review this report before sharing. Update the app if you cannot see a review step."
    static let REPORT_CHANGED = "This report changed. Review it again before sharing."
    static let WEB_RENDERER_HOLD = "A complete preview is not available here yet. You can still manage existing links."
    static let NATIVE_RENDERER_HOLD =
        "Use the web app to review and share this report. You can still manage existing links here."
    static let VIEWER_RENDERER_HOLD =
        "A complete preview is not available here yet. Edit the sections to print a report without documents."
    static let LEGACY_LINK_REVIEW = "Review this link’s sections"
    static let EDIT_SECTIONS = "Edit sections"
    static let CONTINUE = "Continue"
    static let REVIEW_AGAIN = "Review again"
    static let EXCLUDED_HEADING = "Not included"
    static let LABEL_FIELD = "Label (optional)"
    static let LABEL_HINT = "Don't include health details in the label."
}

enum ReviewRefusalKind: Equatable { case reviewRequired, reportChanged }

/// A 409 review refusal of a mint / reviewed template save, by its `detail.code` only. Anything
/// else (private_source, the legacy string detail, other codes or statuses) is not a review
/// refusal and keeps its existing handling. `detail` is a JSONSerialization value.
func reviewRefusalOf(status: Int, detail: Any?) -> ReviewRefusalKind? {
    guard status == 409, let object = detail as? [String: Any] else { return nil }
    switch object["code"] as? String {
    case "report_review_required": return .reviewRequired
    case "report_changed": return .reportChanged
    default: return nil
    }
}

func reviewRefusalMessage(_ kind: ReviewRefusalKind) -> String {
    kind == .reviewRequired ? ReportReviewCopy.REVIEW_REQUIRED : ReportReviewCopy.REPORT_CHANGED
}

/// Everything a receipt is bound to, as the client sees it. Any change invalidates a review.
/// Value equality: `sections` order matters, `conditionIds` is a set.
struct ReviewScope: Equatable {
    /// Session generation + user id: a sign-out, account switch or lock changes it.
    let owner: String
    let familyId: String
    let memberId: String
    let sections: [String]
    let windowDays: Int?
    let conditionIds: Set<String>
    let hubRef: String?
    let expiresInDays: Int
    /// The reviewer's resolved display context (country/date/time styles/timezone).
    let format: String
}

enum ReviewPhase: Equatable { case selection, review, delivery }

/// The initial value is (nil, 0, nil, false, .selection).
struct ReportReviewState: Equatable {
    var scope: ReviewScope? = nil
    var generation: Int = 0
    var preview: ReportPreviewOut? = nil
    var acknowledgedHereditary: Bool = false
    var phase: ReviewPhase = .selection
}

/// Drop the preview, receipt and acknowledgment; any in-flight preview is now stale.
func invalidateReview(_ state: ReportReviewState) -> ReportReviewState {
    var next = state
    next.generation = state.generation + 1
    next.preview = nil
    next.acknowledgedHereditary = false
    next.phase = .selection
    return next
}

/// Begin a review of [scope]; the returned state's generation is what the preview must match.
func startReview(_ state: ReportReviewState, _ scope: ReviewScope) -> ReportReviewState {
    ReportReviewState(scope: scope, generation: state.generation + 1, preview: nil, acknowledgedHereditary: false, phase: .review)
}

/// Apply a preview only to the scope and generation it was requested for.
func applyPreview(_ state: ReportReviewState, _ scope: ReviewScope, _ generation: Int, _ preview: ReportPreviewOut) -> ReportReviewState {
    guard state.phase == .review, generation == state.generation, state.scope == scope else { return state }
    var next = state
    next.preview = preview
    return next
}

/// The scope on screen changed: a review of another scope is no longer valid.
func changeReviewScope(_ state: ReportReviewState, _ scope: ReviewScope) -> ReportReviewState {
    guard let current = state.scope, current != scope else { return state }
    var next = invalidateReview(state)
    next.scope = scope
    return next
}

func acknowledgeHereditary(_ state: ReportReviewState, _ on: Bool) -> ReportReviewState {
    guard state.preview != nil else { return state }
    var next = state
    next.acknowledgedHereditary = on
    return next
}

func reviewNeedsAcknowledgment(_ state: ReportReviewState) -> Bool {
    !(state.preview?.report.hereditary.isEmpty ?? true)
}

/// Review → delivery: a landed preview, and the relatives warning ticked when it applies.
func canContinueReview(_ state: ReportReviewState) -> Bool {
    state.phase == .review && state.preview != nil
        && (!reviewNeedsAcknowledgment(state) || state.acknowledgedHereditary)
}

func continueReview(_ state: ReportReviewState) -> ReportReviewState {
    guard canContinueReview(state) else { return state }
    var next = state
    next.phase = .delivery
    return next
}

/// The receipt a final action may send, or nil.
func currentReviewToken(_ state: ReportReviewState) -> String? {
    state.phase != .selection ? state.preview?.review_token : nil
}

/// A final action (link, reviewed template, print) is allowed only from delivery AND only when
/// this surface actually renders everything the preview returned.
func canFinishReview(_ state: ReportReviewState, _ rendererComplete: Bool) -> Bool {
    state.phase == .delivery && state.preview != nil && rendererComplete
        && (!reviewNeedsAcknowledgment(state) || state.acknowledgedHereditary)
}

/// Staged renderer boundary: the native report body is partial (no documents or
/// treatments block yet), so every native consumer passes this and no native surface may
/// finish a review — hub-only reports included. Row 3 lifts it with a complete renderer.
let NATIVE_RENDERER_COMPLETE = false

// MARK: - pure (end)

/// The 409 review refusal of a failed mint / reviewed template save — only DossierMD's own JSON
/// answer counts. Twin: web `reviewRefusalOfError`. A refusal is a normal form state: it never
/// ends the session (only a JSON 401/403 does) and nothing is queued (it is not unreachable).
func reviewRefusalOfError(_ error: Error) -> ReviewRefusalKind? {
    guard let api = error as? ApiError, OfflinePolicy.isApiRejection(api, statusCodes: [409]),
          let data = api.body.data(using: .utf8),
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
    return reviewRefusalOf(status: api.status, detail: object["detail"])
}

/// The scope's owner: the session generation and the signed-in user.
func reviewOwner(_ repo: DossierMDRepository) -> String {
    "\(repo.tokens.refreshOwner()?.generation ?? -1)|\(repo.sessionUserId ?? "")"
}

/// The scope's display context: the confirmed account format the reviewer sees.
func reviewFormat(_ context: FormatContext = DateFormatPrefs.context) -> String {
    [context.country ?? "", context.dateStyle, context.timeStyle, context.timezone].joined(separator: "|")
}

/// True when the assembled report carries nothing in any section ("No data in these sections").
/// Twin: web `reportIsEmpty` (web/src/lib/report.ts).
func reportIsEmpty(_ r: ReportOut) -> Bool {
    let lists = [
        r.records.isEmpty, r.measurements.isEmpty, r.measurement_summaries.isEmpty, r.labs.isEmpty,
        r.immunizations.isEmpty, r.hereditary.isEmpty, r.supplements.isEmpty, r.treatments.isEmpty,
        r.nutrition.isEmpty, r.exercise.isEmpty, r.assessments.isEmpty, r.documents.isEmpty, r.triggers.isEmpty,
    ]
    return lists.allSatisfy { $0 } && r.profile == nil && r.lifestyle == nil && r.sleep == nil
        && r.cycle == nil && r.hub == nil
}

/// The preview request for exactly [scope]. A hub review is hub-only.
func reportPreviewRequest(_ scope: ReviewScope) -> ReportPreviewRequest {
    ReportPreviewRequest(
        sections: scope.hubRef == nil ? scope.sections : [],
        condition_ids: scope.hubRef == nil ? scope.conditionIds.sorted() : [],
        expires_in_days: scope.expiresInDays,
        window_days: scope.windowDays,
        hub_ref: scope.hubRef
    )
}

/// The ONE review state per consumer. Owns the in-memory receipt: a preview response is applied
/// only to the scope and generation it was asked for (`applyPreview`), any scope change drops it,
/// and a session boundary drops it too. The preview is a bounded online read through `rawApi`
/// (never the vault fallback, never the write queue). Twin: web `useReportReview`.
@MainActor
final class ReportReviewModel: ObservableObject {
    @Published private(set) var state = ReportReviewState()
    @Published private(set) var loading = false
    @Published private(set) var error: String? = nil
    @Published private(set) var refusal: ReviewRefusalKind? = nil
    private var task: Task<Void, Never>? = nil

    var token: String? { currentReviewToken(state) }
    var active: Bool { state.phase != .selection || refusal != nil }

    func start(_ api: ApiService, _ scope: ReviewScope) {
        task?.cancel()
        state = startReview(state, scope)
        let generation = state.generation
        refusal = nil
        error = nil
        loading = true
        let body = reportPreviewRequest(scope)
        task = Task { @MainActor [weak self] in
            do {
                let landed = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
                    try await api.previewReport(scope.familyId, scope.memberId, body)
                })
                guard let self, self.state.generation == generation else { return }
                guard let preview = landed else { throw URLError(.timedOut) }
                self.state = applyPreview(self.state, scope, generation, preview)
                self.loading = false
            } catch is CancellationError {
            } catch {
                guard let self, self.state.generation == generation else { return }
                self.loading = false
                if let kind = reviewRefusalOfError(error) {
                    self.refuse(kind)
                } else {
                    self.error = reportRefusal(error)?.message
                        ?? friendlyWriteError(error, "Couldn't load the review. Check your connection and try again.")
                }
            }
        }
    }

    /// The scope on screen changed (sections, window, expiry, person, owner, format …).
    func changeScope(_ scope: ReviewScope) {
        let before = state.generation
        state = changeReviewScope(state, scope)
        if state.generation != before { settle() }
    }

    /// Edit sections / back: the receipt is gone and the selection is editable again.
    func edit() {
        state = invalidateReview(state)
        settle()
    }

    /// A final action came back 409 review-required / changed: drop the receipt, keep the draft.
    func refuse(_ kind: ReviewRefusalKind) {
        state = invalidateReview(state)
        settle()
        refusal = kind
    }

    /// A session boundary or owner change: nothing of this review survives.
    func clear() {
        var next = invalidateReview(state)
        next.scope = nil
        state = next
        settle()
    }

    func acknowledge(_ on: Bool) { state = acknowledgeHereditary(state, on) }
    func proceed() { state = continueReview(state) }

    private func settle() {
        task?.cancel()
        task = nil
        loading = false
        error = nil
        refusal = nil
    }
}

/// The canonical review panel: the Review action, what the doctor will see (person, window,
/// included and excluded sections, the unsupported domains), the existing read-only report body,
/// the relatives acknowledgment (only when the report really carries relatives' rows), the native
/// renderer hold (announced) and the 409 recovery alert. The caller's final action stays withheld
/// while `canFinishReview(review.state, NATIVE_RENDERER_COMPLETE)` is false.
struct ReportReview: View {
    @ObservedObject var review: ReportReviewModel
    let repo: DossierMDRepository
    /// nil while there is nothing reviewable (no person, no section).
    let scope: ReviewScope?
    /// The sections this unit's flags allow; [] for a hub review (nothing to exclude).
    let available: [String]
    var canStart: Bool = true
    var onEdit: () -> Void = {}
    /// The doctor flow labels this "Continue to delivery" and enables it only when the
    /// delivery step could finish (held natively until row 3); `idPrefix` names its Edit and hold
    /// for automation ("doctor" → doctor.edit / doctor.renderer-hold). Twin: Android ReportReview.
    var continueLabel: String = ReportReviewCopy.CONTINUE
    var continueEnabled: Bool = true
    var idPrefix: String? = nil

    @AccessibilityFocusState private var headingFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if review.state.phase == .selection {
                Button(ReportReviewCopy.REVIEW_ACTION) { if let scope { review.start(repo.rawApi, scope) } }
                    .buttonStyle(.bordered)
                    .disabled(scope == nil || !canStart)
            } else {
                reviewBody
            }
        }
        // Any scope change (or the view returning with another scope) drops the review; nothing
        // reviewable left (nil) ends it too.
        .onAppear { sync(scope) }
        .onChange(of: scope) { _, next in sync(next) }
        .onChange(of: review.state.phase) { _, phase in if phase == .review { headingFocused = true } }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            review.clear()
        }
        .alert(
            review.refusal.map(reviewRefusalMessage) ?? "",
            isPresented: Binding(get: { review.refusal != nil && review.state.phase == .selection }, set: { _ in })
        ) {
            // Review again issues a NEW preview only; nothing is resubmitted automatically.
            Button(ReportReviewCopy.REVIEW_AGAIN) { if let scope { review.start(repo.rawApi, scope) } else { review.edit() } }
            Button(ReportReviewCopy.EDIT_SECTIONS, role: .cancel) { review.edit(); onEdit() }
        }
    }

    private func sync(_ next: ReviewScope?) {
        if let next { review.changeScope(next) } else if review.active { review.edit() }
    }

    @ViewBuilder private var reviewBody: some View {
        Text(ReportReviewCopy.REVIEW_HEADING)
            .font(.headline)
            .accessibilityAddTraits(.isHeader)
            .accessibilityFocused($headingFocused)
        Button(ReportReviewCopy.EDIT_SECTIONS) { review.edit(); onEdit() }
            .font(.subheadline)
            .accessibilityIdentifier(idPrefix.map { "\($0).edit" } ?? "")
        if review.loading {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                MutedText("Assembling the report…")
            }
        }
        if let error = review.error, !review.loading {
            Text(error).font(.footnote).foregroundStyle(Color.brandDestructive)
        }
        if let preview = review.state.preview {
            let report = preview.report
            let hubTitle = report.hub?.objectValue?["title"]?.stringValue
            let excluded = REPORT_SECTIONS.map { $0.0 }.filter { available.contains($0) && !report.sections.contains($0) }
            RowItem(title: report.member_name, subtitle: "Person")
            RowItem(title: report.window_days.map { "Last \($0) days" } ?? "Default windows", subtitle: "Window")
            RowItem(title: hubTitle ?? report.sections.map(reportReviewSectionLabel).joined(separator: ", "), subtitle: "Included")
            if hubTitle == nil && !excluded.isEmpty {
                RowItem(title: excluded.map(reportReviewSectionLabel).joined(separator: ", "), subtitle: ReportReviewCopy.EXCLUDED_HEADING)
            }
            MutedText(ReportReviewCopy.UNSUPPORTED_DOMAINS)
            if reportIsEmpty(report) {
                MutedText(ReportReviewCopy.EMPTY_REPORT)
            } else {
                ReportView(r: report)
                    .padding(12)
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder))
            }
            if !NATIVE_RENDERER_COMPLETE {
                VStack(alignment: .leading) {
                    Text(ReportReviewCopy.NATIVE_RENDERER_HOLD)
                        .font(.subheadline)
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: 12).fill(toneTint(.OCHRE)))
                        // A polite status: announced once when the preview lands, never stealing focus.
                        .onAppear { AccessibilityNotification.Announcement(ReportReviewCopy.NATIVE_RENDERER_HOLD).post() }
                }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier(idPrefix.map { "\($0).renderer-hold" } ?? "")
            }
            if reviewNeedsAcknowledgment(review.state) {
                ToggleRow(label: ReportReviewCopy.HEREDITARY_ACK, checked: review.state.acknowledgedHereditary) {
                    review.acknowledge($0)
                }
            }
            if review.state.phase == .review {
                Button(continueLabel) { review.proceed() }
                    .buttonStyle(.bordered)
                    .disabled(!continueEnabled || !canContinueReview(review.state))
            }
        }
    }
}

private func reportReviewSectionLabel(_ key: String) -> String {
    REPORT_SECTIONS.first { $0.0 == key }?.1 ?? key
}
