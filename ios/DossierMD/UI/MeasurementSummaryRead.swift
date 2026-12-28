import SwiftUI

// The read adapters over the repository's exact-scope summary wrapper. One complete
// label/analytics summary per scope, validated by `summaryForScope`; while a read is pending, failed
// or mismatched the state is unavailable — never a local band or a placeholder from another scope.
// TWIN: web `lib/useMeasurementSummary.ts` (useReadingPolicies) ↔ Android `ui/MeasurementSummaryRead.kt`.

/// A summary state remembered with the scope key it answered, so a stale answer is never shown.
struct ScopedSummaryState: Equatable {
    let key: String
    let state: SummaryState
}

/// The answer for the scope on screen, or nil while it is being read. A read that timed out is unavailable.
func scopedSummary(_ read: LoadState<ScopedSummaryState>, _ key: String) -> SummaryState? {
    if read.error != nil { return .unavailable(SUMMARY_UNAVAILABLE) }
    return read.value.flatMap { $0.key == key ? $0.state : nil }
}

/// The one way back from a summary that could not be read. TWIN: Android `SummaryRetryButton`.
struct SummaryRetryButton: View {
    let onRetry: () -> Void

    var body: some View {
        Button("Try again", action: onRetry)
            .font(.subheadline)
            .frame(minHeight: 44)
    }
}

/// The identity of a scope for caches and task ids: every field the request carries.
func summaryScopeKey(_ familyId: String, _ scope: SummaryScope?) -> String {
    guard let scope else { return "" }
    return "\(familyId)|\(scope.memberId)|\(scope.metric)|\(scope.customMetric ?? "")|\(scope.unit ?? "")|" +
        "\(scope.window.start)|\(scope.window.end)|\(scope.window.tz)|\(scope.histBins)|\(scope.agpSlots)"
}

/// Per-reading label policy: one label-only summary per visible series span, keyed by
/// `summarySeriesKey`. Each row is then judged on its own canonical values (`readingStatus`).
func loadReadingPolicies(_ repo: DossierMDRepository?, _ familyId: String?, _ rows: [MeasurementOut],
                         _ zone: TimeZone = displayZone()) async -> [String: SummaryState] {
    guard let repo, let familyId else { return [:] }
    var groups: [String: [MeasurementOut]] = [:]
    for row in rows { groups[summarySeriesKey(row), default: []].append(row) }
    var out: [String: SummaryState] = [:]
    for (series, group) in groups {
        if Task.isCancelled { break }
        guard let scope = visibleSpanScope(group, zone) else { continue }
        out[series] = await repo.measurementSummaryState(familyId, scope)
    }
    return out
}

/// The policy for one row out of a loaded table; unavailable when absent.
func policyFor(_ policies: [String: SummaryState], _ row: MeasurementOut) -> SummaryState {
    policies[summarySeriesKey(row)] ?? .unavailable(SUMMARY_UNAVAILABLE)
}
