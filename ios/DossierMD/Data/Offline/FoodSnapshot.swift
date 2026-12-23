import Foundation

// TWIN: Android data/offline/FoodSnapshot.kt. Internal read metadata, never an API DTO.

/// The stored food diary: every person's entries for the days `start`..`end`, both inclusive. The
/// bounds belong to the fetch, so a day outside them is unknown, never empty.
/// `fetched_at` is when the fetch was SENT (epoch ms).
struct FoodSnapshot: Codable {
    let rows: [FoodEntryOut]
    let start: String
    let end: String
    let fetched_at: Int64
}

/// One answer to a food diary read, complete for the days from `start` to the end that was asked for.
/// `start` is later than the start asked for when the saved copy holds only the later days.
struct FoodHistoryRead {
    var rows: [FoodEntryOut]
    var start: String
    /// When the read behind these rows was sent (epoch ms).
    var asOf: Int64
    /// When the saved copy that answered was stored (epoch ms); nil for a live answer.
    var savedAt: Int64? = nil
}

/// Nil when the stored copy cannot be read as a food snapshot.
func foodSnapshot(_ json: String) -> FoodSnapshot? {
    guard let value = try? JSONDecoder().decode(FoodSnapshot.self, from: Data(json.utf8)),
          !value.start.isEmpty, !value.end.isEmpty, value.fetched_at > 0 else { return nil }
    return value
}

/// The captures already confirmed when `read` was sent. One whose row is not in it was deleted since.
func answeredBy(_ read: FoodHistoryRead?, _ writes: [OfflineQueue.PendingWrite]) -> Set<String> {
    guard let read else { return [] }
    return Set(writes.filter { $0.confirmedId != nil && ($0.acknowledgedAtEpochMs ?? Int64.max) < read.asOf }
        .map(\.idempotencyKey))
}

extension OfflineQueue.PendingWrite {
    /// Whether `read` may already hold the row of this capture, whose own answer never came back. A
    /// saved copy cannot hold one that was never sent, or that was captured after the copy was stored.
    func mayBeIn(_ read: FoodHistoryRead?) -> Bool {
        guard let savedAt = read?.savedAt else { return true }
        return lastObservedAtEpochMs != nil && capturedAtEpochMs <= savedAt
    }
}
