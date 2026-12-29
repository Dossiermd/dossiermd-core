import Foundation
import UserNotifications

// Port of data/offline/ReplayWorker.kt. Platform substitution (ios/PORTING.md): there is no
// WorkManager — the drain runs from foreground triggers (app active in MainShell, app launch
// in MainViewModel.init, and after every offline capture in DossierMDRepository.quickLog),
// the same trigger points Reminders.pollNow uses. "Retry with backoff" becomes "return; the
// next trigger retries".

/// Schedules the offline-queue replay: single-flight (unique KEEP parity — an in-flight drain
/// isn't restarted), except that a person's own retry always gets a drain that starts after the tap
/// (Android `ReplayTrigger.USER_RETRY`): the one in flight may be past that entry already.
/// Called on app start, on foreground, and after every offline capture
/// ([DossierMDRepository]'s quick-log path). Resolves the shared repository via
/// [Reminders.repository] (the iOS analogue of Android's `DossierMDApp.repository`).
enum OfflineReplay {
    @MainActor static var runner = CoalescedRun {
        guard let repo = Reminders.repository else { return }
        // The queue holds captures a person made on a screen. A drain asked for from inside a
        // background run must not inherit that run's keyless scope (ApiService.backgroundWrite).
        await ApiService.$backgroundWrite.withValue(false) {
            await ReplayWorker.drain(repo)
        }
    }

    static func schedule(userRetry: Bool = false) {
        Task { @MainActor in
            if userRetry || !runner.isRunning { runner.request() }
        }
    }
}

/// Drains the offline write queue FIFO. Each entry is sent
/// verbatim (POST, or PUT for the journal upsert — `sendReplay`) with its `Idempotency-Key`
/// header, so a replay that already landed (drain crashed after the POST, before the dequeue)
/// answers `{"id": …, "idempotent_replay": true}` with the original 2xx and is simply
/// dequeued — never double-logged.
///
/// Outcome rules (`applyReplayResponse`): DossierMD's JSON 2xx → dequeue + continue; 401 → stop
/// and retry later (an auth hiccup isn't bad data — dropping a valid entry over an expired token
/// would lose it); a 428 asking for vault keys (`replayAwaitsVaultKeys`) or the restore 503 → stop,
/// every entry left live, nothing counted against it; DossierMD's JSON 409/other 4xx → RETAIN the entry whatever its kind, with its
/// failure status — nothing is deleted, because the queue is the only copy of that captured
/// write. A retained entry is skipped until an explicit retry clears the flag; its encrypted body
/// stays reviewable. Anything that means "could not reach DossierMD" (`replayUnreachable`: a
/// transport error, a 5xx, an appliance's non-JSON page, the 200 page a portal redirected the
/// POST to) → stop with the entry live; the next foreground trigger retries. The one exception is
/// a failure that may be about the entry itself (`replayMayBlameEntry`): it passes over its entry
/// ONCE to the next that may go first (`nextReplay`). If DossierMD answers that one, the failure was
/// about the entry and counts a strike against it (`OfflineQueue.recordServerFailure`), and the third
/// parks it for review like a refusal. When no other entry gets an answer, one `/me` read decides
/// instead (`dossierMDAnswers`). After a drain that ran the queue dry the vault
/// is refreshed so the snapshot reflects the replayed rows. Twin of Android `drainOfflineQueue`.
enum ReplayWorker {
    static func drain(_ repo: DossierMDRepository) async {
        guard let queue = repo.offlineQueue(), let owner = repo.offlineScope() else { return }
        let lease = repo.tokens.reminderPublication.capture()
        await queue.sender.acquire()
        await drainOwned(repo, queue, owner, lease: lease)
        await queue.sender.release()
    }

    /// Send one entry, and once more when DossierMD refused a reading's time because this phone's clock
    /// runs fast. `current`: whether the drain still holds its session and queue; a lock ends it. TWIN: Android `sendReplayPuttingTimeRight`.
    private static func sendPuttingTimeRight(_ api: ApiService, _ queue: OfflineQueue, _ entry: OfflineQueue.PendingWrite,
                                             _ current: () -> Bool) async throws
        -> (status: Int, contentType: String?, id: String?, failureBody: String?, futureServerMs: Int64?) {
        func send(_ write: OfflineQueue.PendingWrite) async throws -> (status: Int, contentType: String?, id: String?, failureBody: String?, futureServerMs: Int64?) {
            try await api.replayQuickLogReceipt(write.method, write.familyId, write.pathSuffix, write.idempotencyKey, Data(write.sentBodyJson.utf8))
        }
        let answer = try await send(entry)
        // When it can't be stored the refusal stands: left waiting, the wrong time would be accepted once it is past.
        guard let serverMs = answer.futureServerMs, current(),
              let corrected = try? await queue.putTimeRight(entry.idempotencyKey, serverMs: serverMs) else { return answer }
        return try await send(corrected)
    }

    private static func drainOwned(_ repo: DossierMDRepository, _ queue: OfflineQueue, _ owner: (user: String, family: String),
                                   lease: ReminderLease?) async {
        func current() -> Bool {
            repo.hasSession() && repo.offlineScope()?.user == owner.user &&
                repo.offlineScope()?.family == owner.family && repo.offlineQueue() === queue
        }
        // TWIN: Android drainOwnedQueue — retain the identity whose lease we acquired.
        guard await repo.prepareQueuedSend(), current() else { return }
        if await queue.size() == 0 { return }
        // Locked (memory wiped) / logged out → no usable token; wait for the next unlock.
        // (Logout wipes the queue, so this can't spin forever for a signed-out account.)
        guard repo.hasSession() else { return }

        var drained = false
        var failures = 0
        // Entries this drain sent and got a failure for: not sent again in this drain, and nothing that
        // must follow one of them (`replayIndependent`) is sent ahead of it.
        var passedOver = Set<String>()
        // The latest of them, until another entry's answer shows DossierMD is up after all. A page's
        // 4xx is held as a 502: kept as a 403 or 404, it would read as DossierMD's own refusal, and the
        // screens offer no Retry for those.
        var unconfirmed: (entry: OfflineQueue.PendingWrite, status: Int)?
        var asked = false

        /// Count the failure in `unconfirmed` against its entry. True when that parked it.
        func strike() async throws -> Bool {
            guard let failed = unconfirmed else { return false }
            unconfirmed = nil
            let parked = try await queue.recordServerFailure(failed.entry.idempotencyKey, failed.status, limit: SERVER_FAILURES_BEFORE_REVIEW)
            if parked && failed.entry.kind != "workout" { failures += 1 }
            return parked
        }

        /// No other entry's answer can show whether DossierMD is up, so ask it, once per drain: a
        /// drain blames one entry at most this way, and an outage blames none. A 503 says "not now",
        /// which a read that works does not contradict. True when that parked it.
        func strikeIfDossierMDAnswers() async -> Bool {
            if (unconfirmed?.status ?? 503) == 503 || asked { return false }
            asked = true
            guard await dossierMDAnswers(repo, owner.user), await repo.prepareQueuedSend(), current() else { return false }
            return (try? await strike()) ?? false
        }

        // The loop is a local function so that EVERY way it ends passes through the ONE report
        // below (twin of Android `sendQueued`). True when the queue ran dry; false for every
        // "stop, the next trigger retries" — and for an owner change, which `current()` then stops
        // from reporting or refreshing.
        func sendQueued() async -> Bool {
            while true {
                guard await repo.prepareQueuedSend() else { return false }
                guard current() else { return false }
                guard let candidate = await nextReplay(queue, owner.family, passedOver) else {
                    // Only the entries passed over are left: not finished, just held for a retry.
                    let rows = await queue.snapshot()
                    if !rows.contains(where: { $0.willReplay && passedOver.contains($0.idempotencyKey) }) { return true }
                    // Parked now: what had to wait behind it may go.
                    if await strikeIfDossierMDAnswers() { continue }
                    return false
                }
                let entry: OfflineQueue.PendingWrite
                do {
                    guard let prepared = try await queue.prepareForSend(candidate.idempotencyKey, queue.retryClock.wallMs()) else { continue }
                    entry = prepared
                } catch { return false }
                guard current() else { return false }
                let answer: (status: Int, contentType: String?, id: String?, failureBody: String?, futureServerMs: Int64?)
                do {
                    answer = try await sendPuttingTimeRight(repo.rawApi, queue, entry, current)
                } catch {
                    // Still offline / flaky transport: stop; the next foreground trigger retries.
                    return false
                }
                guard current() else { return false }
                let status = answer.status
                // A 5xx, an appliance's page, or the 200 page a portal redirected the POST to, is not
                // a verdict on this entry: leave it live for the next trigger, exactly as for a
                // dropped connection.
                //
                // Except that a body the server fails DETERMINISTICALLY used to sit at the head for
                // ever — every drain sent it, got the 500 and stopped, and everything captured after
                // it waited behind it. So does one a proxy refuses every time with a page of its
                // own. So ONE failure passes over its entry to the next that may go first; a second
                // in a row looks like an outage, and the drain stops.
                // Records being restored (or a busy gate) answer EVERY entry with the same
                // exact JSON 503. Stop now, keep them all live and record nothing against this one
                // (no pass-over, no server-failure count toward review). TWIN: Android ReplayWorker.kt.
                if status == 503, isRestoreRefusal(.http(status: status, body: answer.failureBody ?? "",
                                                        contentType: answer.contentType)) {
                    return false
                }
                // tno_v3: a 428 asking for vault keys this device does not hold right now is not a
                // verdict on this entry either. Stop with every entry live, park and count nothing;
                // the next foreground trigger (after unlock) sends it. TWIN: Android ReplayWorker.kt.
                if replayAwaitsVaultKeys(status, answer.failureBody) {
                    // Remembered, so the unlock that brings the keys runs the drain again at once
                    // (`repo.onVaultUnlocked`). TWIN: Android ReplayWorker.kt.
                    repo.noteReplayAwaitsVaultKeys()
                    return false
                }
                if replayUnreachable(status, answer.contentType) {
                    if !replayMayBlameEntry(status) { return false }
                    if unconfirmed != nil {
                        _ = await strikeIfDossierMDAnswers()
                        return false
                    }
                    passedOver.insert(entry.idempotencyKey)
                    unconfirmed = (entry, status < 500 ? 502 : status)
                    continue
                }
                // `applyReplayResponse` decides every other outcome: 2xx dequeues, a 4xx parks the
                // entry for review, and a 401 (this session, never this body) answers false.
                do {
                    if (200..<300).contains(status) {
                        guard let id = answer.id, !id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
                        try await queue.acknowledge(entry.idempotencyKey, id)
                    } else if (400..<500).contains(status), status != 401 {
                        try await queue.setFailure(entry.idempotencyKey, status, failureBody: answer.failureBody)
                    } else {
                        guard try await applyReplayResponse(queue, entry, status, answer.contentType) else { return false }
                    }
                } catch { return false } // A failed durable mutation must leave its payload retryable.
                // DossierMD just answered this entry, so the failure before it was about THAT entry, not
                // the server. A few of those and it is parked for review like a refusal, so it stops
                // being sent — and stops holding the entries that must follow it.
                do { _ = try await strike() } catch { return false }
                if (200 ..< 300).contains(status) {
                    drained = true
                } else if entry.kind != "workout" {
                    // Only DossierMD's own 4xx gets here. Every kind stays in the queue with its failure
                    // metadata now. A refused workout already says so where the user is looking
                    // ([PendingWorkouts] renders the body with Retry sync / Discard), so only the other
                    // kinds need the notification to be the thing that tells them anything happened.
                    failures += 1
                }
            }
        }

        let finished = await sendQueued()
        // Only report while this drain's queue is still the live one: after a sign-out the entries
        // the notification says are "still on this device" have just been wiped.
        if failures > 0 && current(), let lease,
           lease.scope.userId == owner.user, lease.scope.familyId == owner.family {
            await notifySyncFailed(failures, publication: repo.tokens.reminderPublication, lease: lease)
        }
        // The server counts the replayed doses now, and a refused one needs its reminder back.
        // TWIN: Android `pollForSession` after a drain.
        if (drained || failures > 0) && current() { await Reminders.pollNow() }
        if finished && drained && current() {
            // The replayed rows are server-side now — refresh the snapshot to include them.
            if let session = try? await repo.loadSession(refreshVault: false, applyPreferences: false, background: true),
               current(), session.me.id == owner.user, session.activeFamilyId == owner.family {
                await repo.refreshVaultNow(session, queueOwner: queue)
            }
        }
    }

    /// Whether DossierMD itself answers right now, with this person's own account. A failed or
    /// unreadable read is no. TWIN: Android ReplayWorker.kt `dossierMDAnswers`.
    private static func dossierMDAnswers(_ repo: DossierMDRepository, _ userId: String) async -> Bool {
        let me = try? await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline) { [api = repo.rawApi] in try await api.me() }
        return me?.id == userId
    }

    /// How many drains may see an entry fail while DossierMD answers other requests before
    /// it is parked for review. More than one, so a server that failed one request mid-restart does
    /// not ask the user about an entry that would have gone through; few enough that a poisoned
    /// entry is surfaced within a few foreground triggers rather than retried, unseen, for ever.
    /// Twin of Android `SERVER_FAILURES_BEFORE_REVIEW`.
    private static let SERVER_FAILURES_BEFORE_REVIEW = 3

    // Fixed identifier, so repeated failures update rather than stack (the Android fixed
    // notify-id convention).
    private static let SYNC_FAILED_NOTIF_ID = "mm-offline-sync-failed"

    /// ONE collapsed notification for entries the server REFUSED during replay. If
    /// notification permission was never granted the add is a silent no-op (the Android
    /// permission-check parity).
    private static func notifySyncFailed(_ count: Int, publication: ReminderPublication, lease: ReminderLease) async {
        let content = UNMutableNotificationContent()
        content.title = refusedSyncNotificationTitle(count)
        content.body = refusedSyncNotificationBody(count)
        content.sound = .default
        let request = UNNotificationRequest(identifier: SYNC_FAILED_NOTIF_ID, content: content, trigger: nil)
        _ = await publication.publish(request, lease: lease, recordShown: false)
    }
}

// TWIN: Android ReplayWorker.kt, word for word.
func refusedSyncNotificationTitle(_ count: Int) -> String {
    count == 1 ? "The server wouldn't accept an entry" : "The server wouldn't accept \(count) entries"
}

func refusedSyncNotificationBody(_ count: Int) -> String {
    count == 1
        ? "It's still saved on this device. Open DossierMD to retry it or discard it."
        : "They're still saved on this device. Open DossierMD to retry them or discard them."
}
