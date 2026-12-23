import Foundation

// TWIN: Android data/offline/PendingProjection.kt. One capture key, one contribution.
let VAULTED_CAPTURE_KINDS: Set<String> = ["measurement", "supplement_intake", "sleep", "dose", "journal_entry", "newborn_log", "episode", "checkin", "stand_test", "cycle_log", "pregnancy_log", "food_entry", "meal_preset_log"]

final class PendingProjection<T> {
    private var saved: [T]?
    var hasBaseline: Bool { saved != nil }
    func baseline(_ incoming: [T]?, _ awaitingIdentity: Bool, failed: Bool = false, scope: String? = nil) -> [T]? {
        setScope(scope)
        if failed { saved = nil }
        else if !awaitingIdentity, let incoming { saved = incoming }
        return saved
    }
    private var held: [String: OfflineQueue.PendingWrite] = [:]
    private var reconciled: Set<String> = []
    private var scope: String?

    private func setScope(_ scope: String?) {
        if let scope, self.scope != scope {
            self.scope = scope
            held = [:]; reconciled = []; saved = nil
        }
    }

    // Keep PendingWrite's replay decision, including clock/age parks and acknowledgements.
    // TWIN: Android ui/EntryFeedState.kt copies PendingWrite.willReplay into QueuedWrite.
    // [answered]: captures already confirmed when the read behind [savedIds] was sent. When their
    // row is not in that read, it was deleted since.
    func update(_ writes: [OfflineQueue.PendingWrite], _ savedIds: Set<String>, scope: String? = nil, answered: Set<String> = [],
        matchesRead: (OfflineQueue.PendingWrite) -> Bool = { _ in true }) -> [OfflineQueue.PendingWrite] {
        setScope(scope)
        var next = held.filter { $0.value.confirmedId != nil }
        for write in writes { next[write.idempotencyKey] = write }
        for write in next.values {
            if let id = write.confirmedId, savedIds.contains(id) ? matchesRead(write) : answered.contains(write.idempotencyKey) { reconciled.insert(write.idempotencyKey) }
        }
        held = next.filter { !reconciled.contains($0.key) }
        return held.values.sorted { $0.capturedAtEpochMs < $1.capturedAtEpochMs }
    }
}

private func captureObject(_ write: OfflineQueue.PendingWrite) -> [String: Any]? {
    guard let object = try? JSONSerialization.jsonObject(with: Data(write.bodyJson.utf8)) as? [String: Any] else { return nil }
    return object
}

// TWIN: Android data/offline/PendingProjection.kt doseChangeCaptures.
func doseChangeCaptures(_ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String) -> [OfflineQueue.PendingWrite] {
    writes.filter { write in
        guard write.familyId == familyId, write.kind == "episode", let obj = captureObject(write) else { return false }
        return obj["member_id"] as? String == memberId && obj["kind"] as? String == "dose_change"
    }
}

private func captureRow<T: Decodable>(_ object: [String: Any], _ type: T.Type) -> T? {
    guard let data = try? JSONSerialization.data(withJSONObject: object) else { return nil }
    return try? JSONDecoder().decode(type, from: data)
}

func captureInstant(_ value: String?) -> Date? {
    guard let value else { return nil }
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = formatter.date(from: value) { return date }
    formatter.formatOptions = [.withInternetDateTime]
    return formatter.date(from: value)
}

func projectHydration(_ saved: [MeasurementOut], _ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String, _ day: String?, window: MeasurementWindow? = nil) -> [MeasurementOut] {
    let bounds = window ?? day.flatMap { editableMeasurementWindow(TimeRangeSel(preset: "custom", start: $0, end: $0)) }
    let ids = Set(saved.map(\.id))
    var keys: Set<String> = []
    let pending: [MeasurementOut] = writes.compactMap { write in
        guard keys.insert(write.idempotencyKey).inserted, write.kind == "measurement", write.familyId == familyId,
              write.failureStatus == nil, !ids.contains(write.confirmedId ?? ""), var obj = captureObject(write),
              obj["member_id"] as? String == memberId, obj["custom_metric"] as? String == "hydration",
              (bounds == nil || (obj["measured_at"] as? String).map { measurementContains($0, bounds!) } == true) else { return nil }
        obj["id"] = "pending:\(write.idempotencyKey)"
        return captureRow(obj, MeasurementOut.self)
    }
    return saved + pending
}

func projectSleep(_ saved: [SleepEntryOut], _ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String) -> [SleepEntryOut] {
    let ids = Set(saved.map(\.id))
    var nights = Set(saved.map(\.night_of))
    let pending: [SleepEntryOut] = writes.compactMap { write in
        guard write.kind == "sleep", write.familyId == familyId, write.failureStatus == nil,
              !ids.contains(write.confirmedId ?? ""), var obj = captureObject(write),
              obj["member_id"] as? String == memberId, let night = obj["night_of"] as? String,
              nights.insert(night).inserted else { return nil }
        obj["id"] = "pending:\(write.idempotencyKey)"
        // TWIN: Android PendingProjection.kt; clocks establish in-bed time only.
        obj["duration_basis"] = obj["duration_basis"] ?? "unknown"
        guard var row=captureRow(obj, SleepEntryOut.self) else { return nil }
        row.in_bed_min=inBedMinutes(row)
        return row

    }
    return saved + pending
}

func projectFood(_ saved: [FoodEntryOut], _ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String, _ day: String?) -> [FoodEntryOut] {
    let ids = Set(saved.map(\.id))
    var keys: Set<String> = []
    let pending: [FoodEntryOut] = writes.compactMap { write in
        guard keys.insert(write.idempotencyKey).inserted, write.kind == "food_entry", write.familyId == familyId,
              write.failureStatus == nil, !ids.contains(write.confirmedId ?? ""), var obj = captureObject(write),
              obj["member_id"] as? String == memberId, (day == nil || obj["logged_on"] as? String == day) else { return nil }
        obj["id"] = "pending:\(write.idempotencyKey)"
        return captureRow(obj, FoodEntryOut.self)
    }
    return saved + pending
}

func projectIntakes(_ saved: [SupplementIntakeOut], _ writes: [OfflineQueue.PendingWrite], _ regimens: [SupplementOut], _ familyId: String, _ day: String) -> [SupplementIntakeOut] {
    let ids = Set(saved.map(\.id))
    var keys: Set<String> = []
    let pending: [SupplementIntakeOut] = writes.compactMap { write in
        let parts = write.pathSuffix.split(separator: "/")
        guard keys.insert(write.idempotencyKey).inserted, write.kind == "supplement_intake", write.familyId == familyId,
              write.failureStatus == nil, !ids.contains(write.confirmedId ?? ""), parts.count == 3,
              let regimen = regimens.first(where: { $0.id == String(parts[1]) }), var obj = captureObject(write) else { return nil }
        let at = obj["taken_at"] as? String
        let instant = captureInstant(at) ?? Date(timeIntervalSince1970: Double(write.capturedAtEpochMs) / 1000)
        obj["id"] = "pending:\(write.idempotencyKey)"
        obj["member_id"] = regimen.member_id
        obj["supplement_id"] = regimen.id
        if !(obj["taken_on"] is String) { obj["taken_on"] = scheduleDayOf(regimen, isoDate(instant, in: displayZone()), at: instant) }
        return captureRow(obj, SupplementIntakeOut.self)
    }
    return saved + pending
}


// TWIN: Android queuedJournalEntries / queuedNewbornLogs / queuedCycleLogs / queuedDoses.
// Retain confirmed captures until the read contains their exact server identity.
func projectCapturedRows<T: Decodable & Identifiable>(_ saved: [T], _ writes: [OfflineQueue.PendingWrite],
    _ familyId: String, _ memberId: String, _ kind: String, _ type: T.Type, includeRefused: Bool = false) -> [T] where T.ID == String {
    let ids = Set(saved.map(\.id))
    let pending: [T] = writes.compactMap { write in
        guard write.familyId == familyId, write.kind == kind, (includeRefused || write.failureStatus == nil),
              !ids.contains(write.confirmedId ?? ""), var obj = captureObject(write),
              obj["member_id"] as? String == memberId else { return nil }
        obj["id"] = "pending:\(write.idempotencyKey)"
        return captureRow(obj, type)
    }
    return saved + pending
}

/// Revisions are the server's UTC timestamps, whose fraction is left out when it is zero, so they
/// compare as text without the zone. TWIN: Android data/offline/PendingProjection.kt.
func isNewerRevision(_ revision: String?, _ than: String?) -> Bool {
    func order(_ r: String) -> String { r.replacingOccurrences(of: "Z", with: "").replacingOccurrences(of: "+00:00", with: "") }
    guard let revision else { return false }
    guard let than else { return true }
    return order(revision) > order(than)
}

// Journal PUT preserves the row ID. A read must contain the captured content (or a later
// captured revision of the same day), rather than the old version of that ID.
// TWIN: Android data/offline/PendingProjection.kt journalCaptureMatchesRead.
func journalCaptureMatchesRead(_ write: OfflineQueue.PendingWrite, _ saved: [JournalEntryOut], _ writes: [OfflineQueue.PendingWrite]) -> Bool {
    guard let body = try? JSONDecoder().decode(JournalEntryUpsert.self, from: Data(write.bodyJson.utf8)) else { return false }
    let sameDay = writes.filter {
        guard $0.familyId == write.familyId, $0.kind == "journal_entry", $0.failureStatus == nil,
              let b = try? JSONDecoder().decode(JournalEntryUpsert.self, from: Data($0.bodyJson.utf8)) else { return false }
        return b.member_id == body.member_id && b.entry_date == body.entry_date
    }.sorted { $0.capturedAtEpochMs < $1.capturedAtEpochMs }
    guard let index = sameDay.firstIndex(where: { $0.idempotencyKey == write.idempotencyKey }) else { return false }
    return sameDay.suffix(from: index).contains { candidate in
        guard let b = try? JSONDecoder().decode(JournalEntryUpsert.self, from: Data(candidate.bodyJson.utf8)) else { return false }
        return saved.contains { row in
            guard row.id == candidate.confirmedId, row.member_id == b.member_id, row.entry_date == b.entry_date else { return false }
            // A saved entry newer than the one this save replaced is this save, or later. An older
            // one is an offline copy from before it.
            if isNewerRevision(row.updated_at, b.expected_updated_at) { return true }
            return (row.text == b.text || (!(b.encrypted_text ?? "").isEmpty && row.encrypted_text == b.encrypted_text)) &&
                row.mood == b.mood && row.tags == b.tags && row.record_ids == b.record_ids
        }
    }
}

// TWIN: Android JournalScreen.kt latestJournalCapturePerDay + displayed entries.
func projectJournal(_ saved: [JournalEntryOut], _ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String, authorUserId: String? = nil) -> [JournalEntryOut] {
    let scoped = writes.filter {
        guard $0.familyId == familyId, $0.kind == "journal_entry",
              let b = try? JSONDecoder().decode(JournalEntryUpsert.self, from: Data($0.bodyJson.utf8)) else { return false }
        return b.member_id == memberId
    }.sorted { $0.capturedAtEpochMs < $1.capturedAtEpochMs }
    let days = Set(scoped.compactMap { (try? JSONDecoder().decode(JournalEntryUpsert.self, from: Data($0.bodyJson.utf8)))?.entry_date })
    let projected = projectCapturedRows(saved.filter { !days.contains($0.entry_date) }, scoped,
        familyId, memberId, "journal_entry", JournalEntryOut.self, includeRefused: true)
        .map { item -> JournalEntryOut in
            var row = item
            if !(row.encrypted_text ?? "").isEmpty && row.author_user_id == nil {
                row.author_user_id = authorUserId
            }
            // Sealed for the entry it replaces, so it is opened from the capture itself.
            if row.text.isEmpty, let author = authorUserId, let write = scoped.first(where: { "pending:\($0.idempotencyKey)" == row.id }) {
                let synced = saved.first { $0.entry_date == row.entry_date }?.id
                row.text = capturedJournalDraft(write, author, familyId, synced)?.text ?? ""
                return row
            }
            return VaultCustody.decryptJournalEntry(row)
        }
    return Array(Dictionary(projected.map { ($0.entry_date, $0) }, uniquingKeysWith: { _, latest in latest }).values)
}
