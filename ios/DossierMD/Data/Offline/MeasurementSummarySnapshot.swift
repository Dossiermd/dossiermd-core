import CryptoKit
import Foundation

/*
 * Complete summaries saved in the encrypted vault, one envelope per EXACT
 * summary scope (person, series and unit, half-open window and zone, histogram bins, AGP slots).
 * The envelope keeps the whole `SeriesSummaryOut` — resolved range numbers, states, sources and
 * inclusivity, both versions, suppressions, latest identity — never a mean or a preformatted
 * status. An empty `summaries` array is saved only when a successful complete response proved
 * the series absent from that window; it carries no policy and can classify nothing.
 * TWIN: Android data/offline/MeasurementSummarySnapshot.kt. Shared key vectors:
 * tests/fixtures/measurement_summary_snapshot_v1.json.
 */

let SUMMARY_SNAPSHOT_VERSION = 1
/// At most this many summary envelopes per family; the oldest synced is evicted first.
let SUMMARY_SNAPSHOT_CAP = 16
let SUMMARY_SNAPSHOT_PREFIX = "measurement_summary_v1_"

// Versions are set explicitly by `summarySnapshotFor`, never by a default: an envelope that has
// none must decode as ineligible (TWIN: Android's null defaults).
struct MeasurementSummarySnapshot: Codable, Equatable {
    var snapshot_version: Int?
    var policy_version: Int?
    var canonical_version: Int?
    var family_id: String?
    var member_id: String?
    var metric_type: String?
    var custom_metric: String?
    var unit: String?
    var window_start: String?
    var window_end_exclusive: String?
    var tz: String?
    var hist_bins: Int?
    var agp_slots: Int?
    var generated_at: String?
    var summaries: [SeriesSummaryOut]?
}

/// Decimal UTC epoch microseconds of an ISO instant — the key's spelling, identical for `Z`/`+00:00`.
func epochMicros(_ iso: String) -> String? {
    var fraction = ""
    var whole = iso
    if let range = iso.range(of: #"\.\d+"#, options: .regularExpression) {
        fraction = String(iso[range].dropFirst())
        whole.removeSubrange(range)
    }
    guard let millis = isoMillis(whole) else { return nil }
    let micros = Int64((fraction + "000000").prefix(6)) ?? 0
    return String(millis * 1000 + micros)
}

private func jsonString(_ value: String) -> String {
    var out = "\""
    for scalar in value.unicodeScalars {
        switch scalar {
        case "\"": out += "\\\""
        case "\\": out += "\\\\"
        case "\n": out += "\\n"
        case "\r": out += "\\r"
        case "\t": out += "\\t"
        case "\u{08}": out += "\\b"
        case "\u{0C}": out += "\\f"
        default:
            if scalar.value < 0x20 { out += String(format: "\\u%04x", scalar.value) }
            else { out.unicodeScalars.append(scalar) } // non-ASCII and "/" stay as they are
        }
    }
    return out + "\""
}

/// The canonical request JSON: `[familyId,memberId,metric,customMetric,unit,startUTC,endExclusiveUTC,
/// tz,1,1,histBins,agpSlots]`, compact, explicit nulls, non-ASCII and "/" unescaped, instants as
/// decimal epoch-microsecond strings. Hand-written (not JSONEncoder) so both clients produce the same bytes.
func summaryKeyPreimage(_ familyId: String, _ scope: SummaryScope) -> String {
    func s(_ v: String?) -> String { v.map(jsonString) ?? "null" }
    let parts = [
        s(familyId), s(scope.memberId), s(scope.metric), s(scope.customMetric), s(scope.unit),
        s(epochMicros(scope.window.start)), s(epochMicros(scope.window.end)), s(scope.window.tz),
        String(SUMMARY_POLICY_VERSION), String(SUMMARY_CANONICAL_VERSION), String(scope.histBins), String(scope.agpSlots),
    ]
    return "[" + parts.joined(separator: ",") + "]"
}

/// The vault dataset for one scope: no names or values in the file name, only a SHA-256.
func summaryDatasetName(_ familyId: String, _ scope: SummaryScope) -> String {
    SUMMARY_SNAPSHOT_PREFIX + SHA256.hash(data: Data(summaryKeyPreimage(familyId, scope).utf8))
        .map { String(format: "%02x", $0) }.joined()
}

func summarySnapshotFor(_ familyId: String, _ scope: SummaryScope, _ summaries: [SeriesSummaryOut]) -> MeasurementSummarySnapshot {
    MeasurementSummarySnapshot(
        snapshot_version: SUMMARY_SNAPSHOT_VERSION, policy_version: SUMMARY_POLICY_VERSION,
        canonical_version: SUMMARY_CANONICAL_VERSION, family_id: familyId, member_id: scope.memberId, metric_type: scope.metric, custom_metric: scope.customMetric,
        unit: scope.unit, window_start: scope.window.start, window_end_exclusive: scope.window.end, tz: scope.window.tz,
        hist_bins: scope.histBins, agp_slots: scope.agpSlots, generated_at: summaries.first?.generated_at, summaries: summaries)
}

/// Whether a saved envelope answers exactly [scope] for [familyId]: current versions (absent is
/// ineligible), the same person, series, unit, both instants, zone and options, and at most one
/// series — which must itself be a complete, current summary of that scope.
func summarySnapshotMatches(_ snapshot: MeasurementSummarySnapshot?, _ familyId: String, _ scope: SummaryScope) -> Bool {
    guard let snapshot,
          snapshot.snapshot_version == SUMMARY_SNAPSHOT_VERSION, snapshot.policy_version == SUMMARY_POLICY_VERSION,
          snapshot.canonical_version == SUMMARY_CANONICAL_VERSION,
          snapshot.family_id == familyId, snapshot.member_id == scope.memberId, snapshot.metric_type == scope.metric,
          snapshot.custom_metric == scope.customMetric, snapshot.unit == scope.unit, snapshot.tz == scope.window.tz,
          snapshot.hist_bins == scope.histBins, snapshot.agp_slots == scope.agpSlots,
          let start = snapshot.window_start, let end = snapshot.window_end_exclusive,
          epochMicros(start) != nil, epochMicros(start) == epochMicros(scope.window.start),
          epochMicros(end) == epochMicros(scope.window.end),
          let rows = snapshot.summaries, rows.count <= 1 else { return false }
    return rows.allSatisfy { if case .ready = summaryForScope($0, scope) { return true } else { return false } }
}

/// Unreachable, with no saved summary for this exact scope. TWIN: Android's IOException carrying
/// `SUMMARY_UNAVAILABLE_OFFLINE`.
struct MeasurementSummaryOffline: LocalizedError {
    var errorDescription: String? { SUMMARY_UNAVAILABLE_OFFLINE }
}

struct SummarySeriesId: Hashable {
    let metric: String
    let customMetric: String?
    let unit: String?
}

extension SeriesSummaryOut {
    var seriesId: SummarySeriesId { SummarySeriesId(metric: metric_type, customMetric: custom_metric, unit: unit) }
}

/// Split one SUCCESSFUL response for (person, window, options) into per-series envelopes. Every
/// row must be a complete current summary of this exact request, or the whole batch supplies
/// nothing. [absent] are series this same-option response proves absent (seen in another window's
/// successful response): each gets an EMPTY envelope.
func summaryEnvelopes(
    _ familyId: String, _ memberId: String, _ window: MeasurementWindow, _ histBins: Int, _ agpSlots: Int,
    _ rows: [SeriesSummaryOut], absent: Set<SummarySeriesId> = []
) -> [(SummaryScope, MeasurementSummarySnapshot)] {
    let scoped = rows.map { row in
        (SummaryScope(memberId: memberId, metric: row.metric_type, customMetric: row.custom_metric, unit: row.unit,
                      window: window, histBins: histBins, agpSlots: agpSlots), row)
    }
    for (scope, row) in scoped { guard case .ready = summaryForScope(row, scope) else { return [] } }
    let present = Set(rows.map(\.seriesId))
    guard present.count == rows.count else { return [] }
    let empties = absent.subtracting(present).sorted { "\($0.metric)\($0.customMetric ?? "")\($0.unit ?? "")" < "\($1.metric)\($1.customMetric ?? "")\($1.unit ?? "")" }
        .map { id -> (SummaryScope, MeasurementSummarySnapshot) in
            let scope = SummaryScope(memberId: memberId, metric: id.metric, customMetric: id.customMetric, unit: id.unit,
                                     window: window, histBins: histBins, agpSlots: agpSlots)
            return (scope, summarySnapshotFor(familyId, scope, []))
        }
    return scoped.map { ($0.0, summarySnapshotFor(familyId, $0.0, [$0.1])) } + empties
}

/// The vault side of the envelopes. Every call runs under the caller's existing publication
/// fence (sweep, write-through); nothing here decides scope. TWIN: Android MeasurementSummaryVault.
enum MeasurementSummaryVault {
    /// Write [envelopes] — ordered LOWEST priority first — then evict beyond [SUMMARY_SNAPSHOT_CAP].
    /// Returns false and writes nothing when [epoch] (captured before the fetch) is no longer the
    /// family's summary epoch: the answer predates an invalidation.
    ///
    /// Eviction removes, in order: envelopes this call did not write (oldest `synced_at`, then name),
    /// then this call's own envelopes from the lowest priority up — so a sweep never evicts a
    /// higher-priority scope it wrote in the same pass. Only this prefix is evicted.
    @discardableResult
    static func save(_ vault: OfflineVault, _ userId: String, _ familyId: String,
                     _ envelopes: [(SummaryScope, MeasurementSummarySnapshot)], epoch: Int64? = nil) -> Bool {
        vault.withSummaryLock {
            if let epoch, vault.summaryEpoch(userId, familyId) != epoch { return false }
            var written: [String] = []
            for (scope, envelope) in envelopes {
                guard let data = try? JSONEncoder().encode(envelope), let json = String(data: data, encoding: .utf8) else { continue }
                let name = summaryDatasetName(familyId, scope)
                vault.write(userId, familyId, name, json)
                written.append(name)
            }
            evict(vault, userId, familyId, written: written)
            return true
        }
    }

    static func evict(_ vault: OfflineVault, _ userId: String, _ familyId: String, written: [String] = []) {
        let saved = vault.datasets(withPrefix: SUMMARY_SNAPSHOT_PREFIX, userId, familyId).map(\.name)
        let excess = saved.count - SUMMARY_SNAPSHOT_CAP
        guard excess > 0 else { return }
        var mine: [String] = []
        for name in written where saved.contains(name) && !mine.contains(name) { mine.append(name) }
        let order = saved.filter { !mine.contains($0) } + mine
        for name in order.prefix(excess) { vault.remove(userId, familyId, name) }
    }

    /// Retire every saved summary of this family — a measurement, range, condition or roster change
    /// makes them stale before any refetch has answered. The epoch moves first, so a fetch already
    /// on the wire can no longer save its pre-change answer.
    static func invalidate(_ vault: OfflineVault, _ userId: String, _ familyId: String) {
        vault.withSummaryLock {
            vault.bumpSummaryEpoch(userId, familyId)
            for entry in vault.datasets(withPrefix: SUMMARY_SNAPSHOT_PREFIX, userId, familyId) { vault.remove(userId, familyId, entry.name) }
        }
        // Everything computed from those summaries retires on the same change (the widget's saved
        // status). The listener only schedules work. TWIN: Android MeasurementSummaryVault.invalidate.
        vault.onSummariesRetired?(userId, familyId)
    }

    /// The saved envelope for exactly [scope] with its `synced_at`, or nil (absent, corrupt or ineligible).
    static func read(_ vault: OfflineVault, _ userId: String, _ familyId: String, _ scope: SummaryScope) -> (MeasurementSummarySnapshot, Int64)? {
        guard let stored = vault.read(userId, familyId, summaryDatasetName(familyId, scope)),
              let snapshot = try? JSONDecoder().decode(MeasurementSummarySnapshot.self, from: Data(stored.json.utf8)),
              summarySnapshotMatches(snapshot, familyId, scope) else { return nil }
        return (snapshot, stored.syncedAt)
    }
}
