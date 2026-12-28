import Foundation

struct WorkoutRejected: LocalizedError {
    let status: Int
    var errorDescription: String? { "Workout was not accepted (\(status)). Your draft is still here." }
}

/// A body this large is not a tiny quick-log POST: a GPS route of a long run is hundreds of KB, and
/// ``OfflinePolicy/writeDeadline`` abandoned it on a slow but WORKING uplink — saved on the device,
/// and the whole app flipped offline after every long run. Roughly what a poor uplink moves in that
/// deadline. Twin of Android `LARGE_WORKOUT_BODY_CHARS` (Kotlin `String.length`, so UTF-16 units).
private let largeWorkoutBodyChars = 32 * 1024

/// How long ``captureWorkout`` waits for DossierMD before leaving the workout in the queue: the
/// quick-log bound, or the form bound for a body the size of a GPS route.
func workoutSendDeadline(_ entry: OfflineQueue.PendingWrite) -> TimeInterval {
    entry.bodyJson.utf16.count > largeWorkoutBodyChars ? OfflinePolicy.formWriteDeadline : OfflinePolicy.writeDeadline
}

/// Capture a new workout durably, then try to send it. Twin of Android WorkoutSubmission.kt. No DTO
/// decoding: replay receipts are deliberately id-only.
///
/// [send] answers with DossierMD's status and content type (`ApiService.replayQuickLog`). Only
/// DossierMD's own answer decides ([replayUnreachable]): its 2xx removes the capture, its 401 keeps
/// it queued, and any other 4xx is a [WorkoutRejected]. A 5xx, an appliance's non-JSON page, a
/// timeout or a transport failure leaves the capture queued and marks the app offline. [deadline]
/// replaces [workoutSendDeadline] (tests).
func captureWorkout(
    _ queue: OfflineQueue?, _ entry: OfflineQueue.PendingWrite, _ attemptOnline: Bool,
    _ isCurrent: () -> Bool, deadline: TimeInterval? = nil, capture: (() async throws -> Void)? = nil,
    _ send: @escaping @Sendable (OfflineQueue.PendingWrite) async throws -> (status: Int, contentType: String?)
) async throws -> QuickLogOutcome {
    func checkOwner() throws { try Task.checkCancellation(); if !isCurrent() { throw CancellationError() } }
    try checkOwner()
    let previous = await queue?.projectionSnapshot() ?? []
    let alreadyCaptured = previous.contains { $0.idempotencyKey == entry.idempotencyKey }
    try checkOwner()
    if let capture { try await capture() } else { try await queue?.enqueue(entry) }
    try checkOwner()
    if alreadyCaptured || (!attemptOnline && queue != nil) { return .SAVED_OFFLINE }
    await queue?.sender.acquire()
    func sendOwned() async throws -> QuickLogOutcome {
        try checkOwner()
        let stored: OfflineQueue.PendingWrite
        if let queue {
            let rows = await queue.snapshot()
            guard !rows.prefix(while: { $0.idempotencyKey != entry.idempotencyKey }).contains(where: {
                $0.willReplay && $0.familyId == entry.familyId && !replayIndependent($0, entry)
            }) else { return .SAVED_OFFLINE }
            guard let prepared = try await queue.prepareForSend(entry.idempotencyKey, queue.retryClock.wallMs()) else { return .SAVED_OFFLINE }
            stored = prepared
        } else { stored = entry }
        try checkOwner()
        let answer: (status: Int, contentType: String?)
        do {
            // Bounded like a quick-log attempt. The send used to run bare, so a network that associates
            // but never routes held the finish sheet — which cannot be dismissed while it saves —
            // through URLSession's timers. Giving up loses nothing: the capture above is durable and
            // replays under the same key, so a request the server did commit is answered with that
            // workout's receipt rather than creating a second one.
            let bound = deadline ?? workoutSendDeadline(stored)
            guard let sent = try await OfflinePolicy.withDeadline(bound, { try await send(stored) }) else {
                throw URLError(.timedOut)
            }
            // A portal's HTML 403, a proxy's 502, or the 200 sign-in page URLSession followed a redirect
            // to is not DossierMD's verdict. By status class alone it deleted the capture — reported as
            // refused, or as saved when it was not. Treated as "could not reach", like a dropped socket.
            if replayUnreachable(sent.status, sent.contentType) { throw URLError(.badServerResponse) }
            answer = sent
        } catch {
            // The caller leaving is not the network failing. URLSession reports a cancelled task as
            // URLError(.cancelled), which used to be read as offline: the app flipped offline behind a
            // screen that had simply closed. The capture stays queued either way.
            if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled {
                throw CancellationError()
            }
            try checkOwner()
            guard OfflinePolicy.isUnreachable(error), queue != nil else { throw error }
            // Known-offline from here, as a quick-log capture does: the next save goes straight to the
            // queue instead of paying the deadline again. The recovery loop clears it. An app lock is not offline.
            if !isAppLocked(error) { await MainActor.run { if isCurrent() { OfflineState.shared.markOffline(nil) } } }
            return .SAVED_OFFLINE
        }
        try checkOwner()
        let status = answer.status
        if (200..<300).contains(status) {
            try await queue?.remove(entry.idempotencyKey)
            return .SYNCED
        }
        // 401 is "this session", never "this body" (the replay rule below): a refresh that could not
        // reach DossierMD already arrived as a transport failure above, and one DossierMD refused ends
        // the session. The capture stays queued for the drain; it used to be deleted and reported as
        // a refused workout.
        if status == 401 {
            guard queue != nil else { throw ApiError.http(status: status, body: "", contentType: answer.contentType, requestId: nil, retryAfterSeconds: nil) }
            return .SAVED_OFFLINE
        }
        if (400..<500).contains(status) {
            try await queue?.remove(entry.idempotencyKey)
            throw WorkoutRejected(status: status)
        }
        guard queue != nil else { throw URLError(.badServerResponse) }
        return .SAVED_OFFLINE
    }
    do {
        let outcome = try await sendOwned()
        await queue?.sender.release()
        return outcome
    } catch {
        await queue?.sender.release()
        throw error
    }
}

/// Decide one replay answer: true when the entry was handled (dequeued, or parked for review) and
/// the drain may go on; false when it must stop and leave the entry live for a later trigger.
func applyReplayResponse(
    _ queue: OfflineQueue, _ entry: OfflineQueue.PendingWrite, _ status: Int, _ contentType: String?
) async throws -> Bool {
    // Not DossierMD's verdict on this entry: an outage (5xx), an appliance's page (a hotel portal's
    // HTML 403, a WAF block, a self-hosted auth gate), or the 200 page a redirect led to. Parking on
    // status class alone put every queued row behind "won't send on its own" in one drain, and a
    // redirected 200 deleted the queue's only copy.
    if replayUnreachable(status, contentType) { return false }
    switch status {
    case 200..<300: try await queue.remove(entry.idempotencyKey)
    case 401: return false
    // A rejected entry is RETAINED, whatever its kind, and keeps its failure status for review.
    //
    // This used to delete everything but a workout, and the queue is the only copy — the capture
    // path serialised the body into the encrypted FIFO and told the user "Saved on this device".
    // So an ordinary multi-device 4xx (a 403 after a role change, a 404 because the member or
    // supplement was deleted from the web app, a 422 from a phone whose clock is fast) destroyed
    // a medical entry, and the single trace was a notification that is a silent no-op when
    // notification permission was never granted.
    //
    // Nothing else has to change for the retained row: `peek` already skips a failed entry, so it
    // cannot block the drain behind it, and `setFailure(_, nil)` releases it again.
    case 400..<500: try await queue.setFailure(entry.idempotencyKey, status)
    default: return false
    }
    return true
}

// Twin of Android ReplayDispatch.kt, kept beside `applyReplayResponse`: the replay's dispatch and
// its verdict.

/// True when a queued write replays as a PUT (the per-day journal upsert). Everything else the
/// queue holds is a create and replays as a POST — including entries persisted before
/// `PendingWrite.method` existed, which `OfflineQueue` reads back as "POST".
func replayIsPut(_ method: String) -> Bool {
    method.caseInsensitiveCompare("PUT") == .orderedSame
}

/// Whether [later] may be sent ahead of [earlier] — which the drain does when [earlier] got a 5xx and
/// it tries the next entry to learn whether the server or the entry is at fault. Twin of Android
/// `replayIndependent` (ReplayDispatch.kt).
///
/// Two creates may: each POST carries its own capture time and makes its own row, so their order on
/// the server means nothing. A PUT may not pass, or be passed by, a write to the same path: the
/// journal's whole-day upsert keeps whichever body is sent LAST, so the older save replaying after
/// the newer one would leave the older text as the day's entry.
func replayIndependent(_ earlier: OfflineQueue.PendingWrite, _ later: OfflineQueue.PendingWrite) -> Bool {
    earlier.pathSuffix != later.pathSuffix || (!replayIsPut(earlier.method) && !replayIsPut(later.method))
}

/// The next entry the drain should send: the first live one for [family] that this drain has not
/// already sent, and that nothing it passed over ([passedOver], still live) must precede. Twin of
/// Android `nextReplay` (ReplayWorker.kt).
func nextReplay(
    _ queue: OfflineQueue, _ family: String, _ passedOver: Set<String>
) async -> OfflineQueue.PendingWrite? {
    if passedOver.isEmpty { return await queue.peek(family) }
    let live = await queue.snapshot().filter { $0.willReplay && $0.familyId == family }
    let held = live.filter { passedOver.contains($0.idempotencyKey) }
    return live.first { next in
        !passedOver.contains(next.idempotencyKey) && held.allSatisfy { replayIndependent($0, next) }
    }
}

/// Sends ONE queued write verbatim — `families/<familyId>/<pathSuffix>` with its `Idempotency-Key` —
/// as its `method`. Answers with the status and content type rather than a DTO, so the drain tells
/// the outcomes apart without exceptions; a transport failure still throws.
func sendReplay(_ api: ApiService, _ entry: OfflineQueue.PendingWrite) async throws -> (status: Int, contentType: String?) {
    let body = Data(entry.bodyJson.utf8)
    if replayIsPut(entry.method) {
        return try await api.replayQuickLogPut(entry.familyId, entry.pathSuffix, entry.idempotencyKey, body)
    }
    return try await api.replayQuickLog(entry.familyId, entry.pathSuffix, entry.idempotencyKey, body)
}

/// True when a replay's answer means "we could not reach DossierMD" and so says nothing about the
/// entry. Our API (FastAPI) answers every body as JSON, so the content type is the discriminator,
/// as in ``OfflinePolicy/isApiRejection(_:)``:
/// - a 2xx counts only when it is JSON, or a body-less 204 (URLSession follows redirects, so a
///   portal that answers the POST with a redirect to its sign-in page arrives as that page's 200);
/// - otherwise ``OfflinePolicy/isUnreachable(_:)`` (any 5xx, a non-JSON 401/403), and any other
///   non-JSON 4xx, which is an appliance's page too.
/// TWIN: Android data/offline/ReplayDispatch.kt `replayUnreachable`.
func replayUnreachable(_ status: Int, _ contentType: String?) -> Bool {
    let json = contentType?.range(of: "json", options: .caseInsensitive) != nil
    if (200..<300).contains(status) { return status != 204 && !json }
    return OfflinePolicy.isUnreachable(ApiError.http(status: status, body: "", contentType: contentType, requestId: nil, retryAfterSeconds: nil))
        || ((400..<500).contains(status) && !json)
}

/// Whether an answer that ``replayUnreachable(_:_:)`` calls unreachable may still be about the one
/// entry: a 5xx, or the page a proxy or firewall gives for this body (an HTML 403, 404, 405 or 413).
/// The drain then finds out which, instead of stopping at that entry for ever. A 401, a 408 and a 429
/// are about the session or the moment, and a 2xx page is a portal's.
/// TWIN: Android data/offline/ReplayDispatch.kt `replayMayBlameEntry`.
func replayMayBlameEntry(_ status: Int) -> Bool { status >= 400 && ![401, 408, 429].contains(status) }

/// The 428 codes a keyed request gets when this device did not send the family keys it needs.
/// `ApiService.replayQuickLogReceipt` already re-sends once with keys when
/// it holds them, so one that reaches the drain means the keys are not on hand right now (app
/// locked, vault not yet unlocked, an epoch this device has not caught up with). Never a verdict
/// on the entry: the drain stops with every entry live, as for the restore 503, and the next
/// foreground trigger sends it again. Never a session end.
/// TWIN: Android data/offline/ReplayDispatch.kt `VAULT_KEY_REFUSAL_CODES` / `replayAwaitsVaultKeys`.
let VAULT_KEY_REFUSAL_CODES: Set<String> = [
    "vault_locked", "vault_grant_stale", "vault_private_key_required", "vault_pending_batches",
    "vault_key_epoch_mismatch",
]

/// True when a replay's answer is DossierMD's JSON 428 asking for vault keys
/// (`VAULT_KEY_REFUSAL_CODES`), read from the body the replay returned.
func replayAwaitsVaultKeys(_ status: Int, _ body: String?) -> Bool {
    guard status == 428, let data = body?.data(using: .utf8),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = obj["detail"] as? [String: Any],
          let code = detail["code"] as? String else { return false }
    return VAULT_KEY_REFUSAL_CODES.contains(code)
}

/// True when a read was refused because this phone holds no key for the family, or an old one.
func lacksFamilyKey(_ error: Error) -> Bool {
    if error is VaultKeysChangedError { return true }
    guard let refused = error as? ApiError, refused.status == 428 else { return false }
    return ["vault_locked", "vault_key_epoch_mismatch"].contains(errorDetailCode(refused))
}
