import Foundation

// TWIN: Android data/offline/ReadingClock.kt ↔ web/src/lib/readingClock.ts and components/AddMeasurementDialog.tsx.

/// The refusal of a time that is still in the future once it can't be put right.
let READING_CLOCK_AHEAD = "This time is in the future. Check the date and time set on this device."

/// True for the 422 body that refuses exactly a reading's `measured_at`, which stored nothing.
func refusedAsFuture(_ body: String?) -> Bool {
    guard let body, let root = try? JSONSerialization.jsonObject(with: Data(body.utf8)) as? [String: Any],
          let detail = root["detail"] as? [Any] else { return false }
    return detail.contains { (($0 as? [String: Any])?["loc"] as? [Any]) as? [String] == ["body", "measured_at"] }
}

/// DossierMD's own clock when this answer is its JSON refusal of a reading's time, else nil.
func futureReadingServerMs(_ response: HTTPURLResponse, _ body: String) -> Int64? {
    guard OfflinePolicy.isApiRejection(ApiError.http(status: response.statusCode, body: body,
              contentType: response.value(forHTTPHeaderField: "Content-Type")), statusCodes: [422]),
          refusedAsFuture(body),
          let seconds = authHTTPDate(response.value(forHTTPHeaderField: "Date"), Date().timeIntervalSince1970) else { return nil }
    return Int64(seconds * 1000)
}

/// When a reading refused as future was really taken: DossierMD's own time, less the `elapsedMs` since
/// the reading was captured and the time the form was open before that. Never the time it was sent,
/// however long it waited. nil when the time was typed in, was already put right, or the reading's
/// age is not known (`elapsedMs` nil, or the clock was set back between taking and capturing it).
func readingTimePutRight(_ entry: OfflineQueue.PendingWrite, elapsedMs: Int64?, serverMs: Int64) -> String? {
    guard entry.takenNow, entry.timePutRight == nil, let elapsedMs,
          let object = try? JSONSerialization.jsonObject(with: Data(entry.bodyJson.utf8)) as? [String: Any],
          let measured = (object["measured_at"] as? String).flatMap(captureInstant) else { return nil }
    let formOpenMs = entry.capturedAtEpochMs - Int64((measured.timeIntervalSince1970 * 1000).rounded())
    guard formOpenMs >= 0 else { return nil }
    return isoInstantW(serverMs - elapsedMs - formOpenMs)
}

/// The time a log that belongs to a day (water, a self-rated scale: `hydrationMeasuredAt`) takes once
/// refused as future: DossierMD's own, while that is still on the log's day. nil for any other entry,
/// and when the day has not begun yet by DossierMD's clock. TWIN: web `dayLogSender`.
func dayTimePutRight(_ entry: OfflineQueue.PendingWrite, serverMs: Int64) -> String? {
    guard entry.timePutRight == nil, let dayStartMs = entry.dayStartMs, serverMs >= dayStartMs else { return nil }
    return isoInstantW(serverMs)
}
