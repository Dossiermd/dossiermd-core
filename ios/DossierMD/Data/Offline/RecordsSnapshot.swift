import Foundation

// TWIN: Android data/offline/RecordsSnapshot.kt. Internal read metadata, never an API DTO.

/// The stored records of a family, newest first. `complete` is false when they stop at the copy's
/// size limit: older records are then missing, so the copy can't show that something isn't recorded.
/// `people_left_out` is never stored: `withoutPeople` sets it when it took a refused person's rows out.
struct RecordsSnapshot: Codable, Sendable {
    let rows: [RecordOut]
    let complete: Bool
    var people_left_out: Bool? = nil
}

/// Every record of the family, read page by page, up to the limits a history read has.
func fetchRecordsSnapshot(_ api: ApiService, _ familyId: String) async throws -> RecordsSnapshot {
    var bytes = 0
    var complete = true
    let rows = try await collectAllRecords(
        leftOutAnswers: { PrivateOmitted.shared.answers("records", nil) },
        enough: { records in
            guard records >= historyMaxRows || bytes >= historyMaxBytes else { return false }
            complete = false
            return true
        },
        readPage: { limit, offset in
            let page = try await api.records(familyId, limit: limit, offset: offset)
            if offset == 0 { bytes = 0 }
            bytes += try JSONEncoder().encode(page).count
            return page
        }
    )
    return RecordsSnapshot(rows: rows, complete: complete)
}
