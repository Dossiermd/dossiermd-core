import Foundation

// The records endpoint has a 2,000-row default cap: only explicit paging establishes completeness.
// TWINS: web `web/src/lib/allRecords.ts` ↔ Android `ui/FamilyRecords.kt`.

/// The server's cap on one records request: the page size of a read that must have every record.
let ALL_RECORDS_PAGE = 2_000

/// A saved copy that can't prove it holds every record a read asked for.
/// TWIN: Android `IncompleteSavedCopyException`.
struct IncompleteSavedCopyError: LocalizedError {
    var errorDescription: String? { EMERGENCY_INCOMPLETE }
}

/// Reads pages until a short one. Any page that fails fails the whole read, so a part of the list is
/// never handed out as all of it. The caller bounds the traversal with one deadline.
func collectAllRecords(
    pageSize: Int = ALL_RECORDS_PAGE,
    admission: (() throws -> Void)? = nil,
    readPage: (_ limit: Int, _ offset: Int) async throws -> [RecordOut]
) async throws -> [RecordOut] {
    var records: [RecordOut] = []
    var indices: [String: Int] = [:]
    var offset = 0
    while true {
        try Task.checkCancellation()
        try await MainActor.run { try admission?() }
        let page = try await readPage(pageSize, offset)
        try await MainActor.run { try admission?() }
        // A record added while the pages are read moves the later ones along, so a row can repeat.
        for record in page {
            if let index = indices[record.id] { records[index] = record }
            else { indices[record.id] = records.count; records.append(record) }
        }
        offset += page.count
        if page.count < pageSize { return records }
    }
}

extension ApiService {
    /// Every record of the family, or of one person. A saved copy answers only when it is sure to hold
    /// them all (`IncompleteSavedCopyError`). For a screen read, which is bounded by its load task.
    func allRecords(_ familyId: String, memberId: String? = nil) async throws -> [RecordOut] {
        try await collectAllRecords { limit, offset in
            try await records(familyId, memberId: memberId, limit: limit, offset: offset)
        }
    }
}
