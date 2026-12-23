import Foundation

// TWIN: Android data/offline/FoodSnapshot.kt. Internal read metadata, never an API DTO.

/// The stored food diary: every person's entries for the days `start`..`end`, both inclusive. The
/// bounds belong to the fetch, so a day outside them is unknown, never empty.
/// `fetched_at` is when the fetch was SENT (epoch ms). `edits` are already in `rows`.
struct FoodSnapshot: Codable {
    var rows: [FoodEntryOut]
    let start: String
    let end: String
    let fetched_at: Int64
    var edits: [FoodEdit]? = nil

    func with(_ edit: FoodEdit) -> FoodSnapshot {
        var inside = edit
        inside.added = edit.added.filter { $0.logged_on >= start && $0.logged_on <= end }
        var copy = self
        copy.rows = foodRows(rows, with: [inside])
        copy.edits = (edits ?? []) + [inside]
        return copy
    }
}

/// A delete or batch DossierMD confirmed at `at` (epoch ms). An answer sent before it does not know of it.
struct FoodEdit: Codable {
    let at: Int64
    var removed: String? = nil
    var added: [FoodEntryOut] = []
}

func foodRows(_ rows: [FoodEntryOut], with edits: [FoodEdit]) -> [FoodEntryOut] {
    edits.reduce(rows) { rows, edit in
        let ids = Set(edit.added.map(\.id))
        return rows.filter { $0.id != edit.removed && !ids.contains($0.id) } + edit.added
    }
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
    /// What was confirmed since the saved copy was read; already in `rows`.
    var edits: [FoodEdit] = []
    /// The person and window the screen asked for. A retained answer outlives a change of either.
    var scope = ""

    /// For a surface that shows the whole window: these rows, or the failed read they are when the
    /// saved copy does not go back to `day`.
    func requireFrom(_ day: String) throws -> FoodHistoryRead {
        guard start <= day else { throw URLError(.notConnectedToInternet) }
        return self
    }
}

/// Nil when the stored copy cannot be read as a food snapshot.
func foodSnapshot(_ json: String) -> FoodSnapshot? {
    guard let value = try? JSONDecoder().decode(FoodSnapshot.self, from: Data(json.utf8)),
          !value.start.isEmpty, !value.end.isEmpty, value.fetched_at > 0 else { return nil }
    return value
}

extension OfflineQueue.PendingWrite {
    /// Whether `read` may already hold the row of this capture, whose own answer never came back. A
    /// saved copy cannot hold one that was never sent, or that was captured after the copy was stored.
    func mayBeIn(_ read: FoodHistoryRead?) -> Bool {
        guard let savedAt = read?.savedAt else { return true }
        return lastObservedAtEpochMs != nil && capturedAtEpochMs <= savedAt
    }
    /// Whether `read` leaves this capture out. One confirmed before the read was sent, whose row is
    /// not in it, was deleted since.
    func isMissing(from read: FoodHistoryRead?) -> Bool {
        guard let confirmedId, let read else { return true }
        return !read.rows.contains { $0.id == confirmedId } && (acknowledgedAtEpochMs ?? Int64.max) >= read.asOf
    }
}

/// The newest answer a food diary screen has, with the captures that answer does not hold yet. One
/// per person and day (Android) or window (iOS). TWIN: Android FoodSnapshot.kt FoodProjection.
final class FoodProjection {
    private var read: FoodHistoryRead?
    private var held: [String: OfflineQueue.PendingWrite] = [:]
    private var removed = Set<String>()
    private var edits: [FoodEdit] = []
    private var saved: FoodHistoryRead?

    /// As `PendingProjection.baseline`: a live answer may already hold a capture that has no server
    /// identity yet, so the last answer stays. A saved copy older than that answer never replaces it:
    /// only its edits are taken. An answer dated ahead of the clock (the clock was moved back) never
    /// blocks a new one.
    func adopt(_ incoming: FoodHistoryRead?, awaitingIdentity: Bool, failed: Bool = false) -> FoodHistoryRead? {
        if failed {
            read = nil
        } else if !awaitingIdentity, let incoming {
            take(incoming)
            // A saved copy that reaches less far back never cuts a longer answer short.
            if let saved, saved.scope == incoming.scope { take(saved, whole: saved.start <= incoming.start) }
        }
        guard var answer = read else { return nil }
        answer.rows = foodRows(answer.rows, with: edits.filter { $0.at > answer.asOf })
        answer.rows.removeAll { removed.contains($0.id) }
        return answer
    }

    private func take(_ answer: FoodHistoryRead, whole: Bool = true) {
        if let current = read,
           !whole || (answer.asOf < current.asOf && current.asOf <= Int64(Date().timeIntervalSince1970 * 1000)) {
            if !answer.edits.isEmpty { edits = answer.edits }
        } else {
            read = answer
        }
    }

    /// A screen keeps its last live answer when a refresh ends at the saved copy, which can be the
    /// later of the two or know of a later delete or batch, so it hands every answer over here.
    func offer(_ answer: FoodHistoryRead) {
        if answer.savedAt != nil, answer.asOf <= Int64(Date().timeIntervalSince1970 * 1000) { saved = answer }
    }

    /// The captures to add to the adopted answer. A confirmed one stays after its receipt has left
    /// the queue, until an answer holds its row or was sent after the confirmation.
    func waiting(_ writes: [OfflineQueue.PendingWrite]) -> [OfflineQueue.PendingWrite] {
        held = held.filter { $0.value.confirmedId != nil }
        for write in writes { held[write.idempotencyKey] = write }
        return held.values.filter { write in
            !removed.contains(write.confirmedId ?? "") && write.isMissing(from: read)
        }.sorted { ($0.capturedAtEpochMs, $0.idempotencyKey) < ($1.capturedAtEpochMs, $1.idempotencyKey) }
    }

    /// The person removed this row and DossierMD confirmed it.
    func remove(_ id: String) { removed.insert(id) }
}
