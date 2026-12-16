import SwiftUI

// The ONE capture comparison for manual entry, voice review and document review. The
// draft's own entered values are compared (`captureStatus`) with the SERVER-RESOLVED policy of the
// draft's person, series and proposed account date (a label-only summary, hist 12 / AGP 0). No local
// default, override or condition matching: without a delivered policy the comparison says it is
// unavailable. It never gates Save/Confirm/Import.
//
// TWIN: web `components/CaptureRangeContext.tsx` ↔ Android `ui/CaptureRangeContext.kt`.

let CAPTURE_UNAVAILABLE = "Target comparison unavailable"
// User-owned ranges: the one verdict wording (never "target"); twin web `CAPTURE_LABELS` / Android `CAPTURE_LABELS`.
let CAPTURE_LABELS: [String: String] = ["high": RangeCopy.ABOVE, "low": RangeCopy.BELOW, "normal": RangeCopy.WITHIN]

struct CaptureComparison: Equatable {
    let status: String?
    let band: String?
}

/// Pure: the comparison a capture surface shows for this draft and policy. TWIN: web `captureComparison`.
func captureComparison(_ draft: CaptureDraft, _ policy: SummaryState) -> CaptureComparison {
    let status = captureStatus(draft, policy)
    var range: ResolvedRangeOut? = nil
    if case .ready(let summary) = policy { range = summary.resolved_range }
    let shown = drawableBand(effectiveRange(range, draft.metric, draft.unit))
    // Without a draft unit the band stays in the delivered range's own unit, so name that one.
    let shownUnit = [draft.unit, range?.unit].compactMap { $0 }.first { !$0.isEmpty }
    let unit = shownUnit.map { " \($0)" } ?? ""
    var band: String? = nil
    if status != nil, let range, let low = shown.low, let high = shown.high {
        band = "\(range.label) \(fmtBand(low, high, shown.value2Low, shown.value2High))\(unit)"
    }
    return CaptureComparison(status: status, band: band)
}

/// The person a single-entry log dialog's "Choose a range" offer saves a range for.
/// Only the single-entry CREATE dialog passes one; editing, the day sheet and the compact
/// review rows (voice, document) never do. `enabled` is false while the reading's save is pending
/// (the form is locked). TWIN: web `offerRangeFor` ↔ Android `CaptureRangeOffer`.
struct CaptureRangeOffer: Equatable {
    let memberId: String
    let memberName: String
    var enabled: Bool = true
}

/// Context only: an unavailable policy never prevents saving a measured value.
struct CaptureRangeContext: View {
    let repo: DossierMDRepository?
    let familyId: String?
    /// Nil while the entry is blank or invalid: nothing to compare.
    let draft: CaptureDraft?
    var offerRange: CaptureRangeOffer? = nil
    @State private var policy: SummaryState = .unavailable(SUMMARY_UNAVAILABLE)
    /// The scope `policy` answers; a re-read of the same scope keeps the shown answer until it lands.
    @State private var policyKey = ""
    /// Bumped when the range editor saved, to re-read the same scope. Twin: Android `reload`.
    @State private var reload = 0
    @State private var editingRange = false
    /// The read (`readId`) a saved range started: when THAT read lands, the verdict that replaces the
    /// offer is announced once. The focused "Choose a range" button leaves with the offer, so
    /// VoiceOver would otherwise say nothing. Any other read (a changed scope) drops it.
    /// Twin: web `aria-live` / Android `liveRegion` on the log dialog's line.
    @State private var announceRead: String? = nil
    @ObservedObject private var connection = OfflineState.shared

    private var scope: SummaryScope? { draft.flatMap { captureScope($0, displayZone()) } }
    /// One policy read: the scope, and the re-read count after a saved range.
    private var readId: String { "\(scopeKey)#\(reload)" }
    /// The scope's identity — never its values, so typing does not refetch.
    private var scopeKey: String {
        guard let scope else { return "" }
        return "\(familyId ?? "")|\(scope.memberId)|\(scope.metric)|\(scope.customMetric ?? "")|\(scope.unit ?? "")|\(scope.window.start)|\(scope.window.tz)"
    }

    /// The delivered policy, only for the scope on screen (a switched series must not offer the old
    /// series' suggestion before its own read lands). Twin: Android `stateForScope`.
    private var delivered: SeriesSummaryOut? {
        guard policyKey == scopeKey, case .ready(let summary) = policy else { return nil }
        return summary
    }

    /// The offer: a single-entry dialog's person, a series that is not a
    /// per-day total (one logged amount of one is never compared, `captureStatus`, so a range chosen
    /// here could never change the line), a policy delivered by a reachable DossierMD (one the vault
    /// answered offline is not offered: range writes are not queued) and no bound of the person's
    /// own. Twin: Android `CaptureRangeUnavailable`.
    private var offersRange: Bool {
        guard offerRange != nil, repo != nil, familyId != nil, let draft else { return false }
        if isCumulativeMetric(draft.metric, draft.customMetric) || delivered?.daily_totals != nil { return false }
        return offersRangeChoice(delivered: delivered != nil && !connection.offline, resolved: delivered?.resolved_range)
    }

    /// The verdict line as VoiceOver reads it ("Within your range, Personal target 90–120/60–80
    /// mmHg"); nil while there is no comparison.
    private var verdictLine: String? {
        guard let draft else { return nil }
        let comparison = captureComparison(draft, policy)
        guard let status = comparison.status, let label = CAPTURE_LABELS[status] else { return nil }
        return [label, comparison.band].compactMap { $0 }.joined(separator: ", ")
    }

    var body: some View {
        Group {
            if let draft {
                let comparison = captureComparison(draft, policy)
                if let status = comparison.status {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(CAPTURE_LABELS[status] ?? "")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(toneColor(status == "normal" ? Tone.SAGE : Tone.CLAY))
                        if let band = comparison.band {
                            Text(band).font(.caption).foregroundStyle(Color.brandMutedFg)
                        }
                    }
                    .accessibilityElement(children: .combine)
                } else if offersRange {
                    // "No range set yet" + the canonical entry point; never gates Save.
                    HStack(spacing: 8) {
                        Text(RangeCopy.NO_RANGE_YET).font(.caption).foregroundStyle(Color.brandMutedFg)
                        Spacer(minLength: 0)
                        Button(RangeCopy.CHOOSE_RANGE) { editingRange = true }
                            .disabled(!(offerRange?.enabled ?? true))
                            .font(.subheadline)
                            .frame(minHeight: 44)
                            .accessibilityLabel(rangeActionAccessibilityLabel(RangeCopy.CHOOSE_RANGE, prettyMetric(draft.metric, draft.customMetric)))
                    }
                } else {
                    Text(CAPTURE_UNAVAILABLE).font(.caption).foregroundStyle(Color.brandMutedFg)
                }
            }
        }
        .task(id: readId) {
            let read = readId
            // Only the read a saved range started may speak; a new scope forgets that request.
            if announceRead != read { announceRead = nil }
            // Only a new scope forgets the shown policy; a re-read after a saved range keeps it.
            if policyKey != scopeKey { policy = .unavailable(SUMMARY_UNAVAILABLE) }
            guard let repo, let familyId, let scope else { return }
            let next = await repo.measurementSummaryState(familyId, scope)
            guard !Task.isCancelled else { return }
            policy = next; policyKey = scopeKey
            // Only the re-read a saved range asked for speaks, and only when it produced a verdict;
            // a verdict produced by typing never does.
            if announceRead == read {
                announceRead = nil
                if let line = verdictLine { AccessibilityNotification.Announcement(line).post() }
            }
        }
        .sheet(isPresented: $editingRange) {
            if let repo, let familyId, let offerRange, let draft {
                // The canonical editor with no stored row, pre-filled from the delivered suggestion.
                // Saving re-reads the policy; Cancel changes nothing.
                EditRangeDialog(
                    repo: repo,
                    familyId: familyId,
                    memberId: offerRange.memberId,
                    memberName: offerRange.memberName,
                    metric: draft.metric,
                    customMetric: draft.customMetric,
                    unit: draft.unit,
                    override: nil,
                    suggestion: delivered?.suggested_range,
                    summaryDelivered: true,
                    onDismiss: { editingRange = false },
                    onSaved: {
                        editingRange = false
                        reload += 1
                        announceRead = readId
                    }
                )
            }
        }
    }
}
