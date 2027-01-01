import Foundation
import UserNotifications
import BackgroundTasks

/// Narrow boundaries for deterministic poll tests; nil reads use the raw bounded production path.
struct ReminderPollReads: Sendable {
    var authorize: @Sendable () async -> Void
    var session: @Sendable (_ preferredFamilyId: String?) async throws -> Session
    var widgets: @Sendable (Session) async -> Void
    var feed: @Sendable (String) async throws -> [NotificationOut]
    var regimen: @Sendable (String) async throws -> DoseRegimen
    /// How many doses of an item the server has for one day.
    var dosesOn: @Sendable (_ familyId: String, _ supplementId: String, _ day: String) async throws -> Int
}

// Port of android notify/Reminders.kt (+ notify/SupplementActionReceiver.kt). Platform
// substitutions (ios/PORTING.md):
// - WorkManager periodic/one-shot workers → `BGAppRefreshTask` (health + CGM sync) and, for the
//   reminder poll, an inline foreground fetch (the app calls `pollNow()` on login / resume / an
//   SSE `notifications` event — the same trigger points as Android, which also polled the feed).
// - Android system-notification channels + `NotificationCompat` → `UNUserNotificationCenter` with
//   a `UNNotificationCategory`; the "✓ Taken" supplement action → a `UNNotificationAction`.
// - Deep-link intent extras (`EXTRA_NAV_ROUTE`) → `userInfo["route"]`, delivered on tap by the
//   `UNUserNotificationCenterDelegate` into `PendingNav.shared.route` (MainShell validates it
//   against the strict allowlist for routes emitted below).
//
// The repository is injected once at launch via [configure] (the iOS analogue of Android's
// `DossierMDApp.repository` singleton) so the zero-arg static call sites in MainViewModel/MainShell
// (`Reminders.pollNow()`, `scheduleHealthSync()`, …) resolve without threading a context.

enum Reminders {
    // BGTaskScheduler identifiers — MUST match Info.plist `BGTaskSchedulerPermittedIdentifiers`.
    static let healthTaskId = "com.dossiermd.app.healthsync"
    static let cgmTaskId = "com.dossiermd.app.cgmsync"
    // Cadences (parity with Android's WorkManager intervals: 6 h health / 15 min CGM). iOS decides
    // the ACTUAL run time — `earliestBeginDate` is only the "no sooner than" floor (platform
    // deviation: BG refresh is best-effort/opportunistic, not a guaranteed fixed schedule).
    private static let healthInterval: TimeInterval = 6 * 60 * 60
    private static let cgmInterval: TimeInterval = 15 * 60

    // The supplement "✓ Taken" action (SupplementActionReceiver port).
    static let supplementCategoryId = "SUPPLEMENT_REMINDER"
    static let takenActionId = "TAKEN"

    /// The shared repository, set once at launch (see MainViewModel.init → `Reminders.configure`),
    /// or by [resolveRepository] in a background launch that never built the view model.
    /// Settable, not `private(set)`, for the reason [authRequested] is internal: a test stands in
    /// for a launch that nothing configured, then puts back what the test host had.
    static var repository: DossierMDRepository?

    private static let delegate = NotificationDelegate()
    private static var registered = false
    /// Internal, not private, so a unit test can mark the prompt as already asked: the first
    /// request puts up a system alert that no test can answer, and the poll waits on it.
    static var authRequested = false

    /// Inject the app's shared repository (used by the poll + background sync handlers). Must be
    /// called before any `pollNow`/sync fires; MainViewModel does this in its init.
    static func configure(repository: DossierMDRepository) {
        self.repository = repository
    }

    /// The repository a background entry point runs on: the configured one, else the app's shared
    /// one — built here and configured, as `GlucoseObserver.repository()` does. A "✓ Taken" action
    /// (registered without `.foreground`) and a BGAppRefreshTask launch the app in the background,
    /// and a launch that never renders a scene never creates the `@StateObject` MainViewModel that
    /// calls [configure]. Reading [repository] there, the tap found none: nothing was sent, nothing
    /// was queued. It is the same instance MainViewModel would take.
    static func resolveRepository() -> DossierMDRepository {
        if let repository { return repository }
        let built = MainViewModel.makeDefaultRepository()
        configure(repository: built)
        return built
    }

    /// Register the BGTaskScheduler handlers + the notification category/delegate. MUST be called
    /// once at launch, BEFORE the app finishes launching (BGTaskScheduler contract). The handlers
    /// resolve [repository] lazily at run time, so this may run before [configure].
    static func registerBackgroundTasks() {
        guard !registered else { return }
        registered = true

        LogDoseIntent.queued = { await widgetDoseTapped() }

        let center = UNUserNotificationCenter.current()
        center.delegate = delegate
        // Logging a dose from the lock screen needs the device unlocked first (twin: Android
        // Reminders `setAuthenticationRequired`).
        let taken = UNNotificationAction(identifier: takenActionId, title: "✓ Taken", options: [.authenticationRequired])
        let category = UNNotificationCategory(
            identifier: supplementCategoryId,
            actions: [taken],
            intentIdentifiers: [],
            options: []
        )
        center.setNotificationCategories([category])

        BGTaskScheduler.shared.register(forTaskWithIdentifier: healthTaskId, using: nil) { task in
            handleSync(task, kind: .health)
        }
        BGTaskScheduler.shared.register(forTaskWithIdentifier: cgmTaskId, using: nil) { task in
            handleSync(task, kind: .cgm)
        }
    }

    // MARK: - Reminder poll (ReminderWorker port)

    /// One-off poll of the server's notification feed, e.g. right after login / on app resume / an
    /// SSE `notifications` event. Posts a local notification for each unseen, unread notification
    /// (deduped via the TokenStore shown-ids set, exactly like Android's ReminderWorker).
    ///
    /// Single-flight, with one coalesced rerun ([CoalescedRun]). Every foreground and every
    /// `notifications` SSE event — which the server publishes on every write — used to start
    /// another full poll of about a dozen requests, and on a slow link they piled up faster than
    /// any of them finished. A trigger while a poll is in flight now asks for ONE more poll after
    /// it, never none: the event may announce a notification the running poll has already read
    /// past. Android keeps one in flight too: its unique one-off work REPLACEs a running poll.
    @MainActor static func pollNow() {
        guard let repo = repository, let lease = repo.tokens.reminderPublication.capture() else { return }
        let task = poller.request { await poll(repo, lease: lease) }
        repo.tokens.reminderPublication.registerPoll(task, lease: lease)
    }

    @MainActor private static let poller = CoalescedRun {}

    @MainActor static func beginTeardown(_ tokens: TokenStore, keepingNeutralDoses: Bool = false) -> ReminderRetirement {
        // Main before session/publication, never a blocking Main hop from inside the lock.
        poller.cancel()
        return tokens.reminderPublication.retire(keepingNeutralDoses: keepingNeutralDoses)
    }

    static func finishTeardown(_ retirement: ReminderRetirement) async { await retirement.finish() }

    /// Internal, not private, for `ReminderPollTests`.
    static func poll(_ repo: DossierMDRepository, lease expectedLease: ReminderLease? = nil,
                     reads: ReminderPollReads? = nil, now: @Sendable () -> Date = { Date() }) async {
        // Biometric/PIN lock armed (memory wiped / cold-killed) → no usable token; no-op until the
        // next unlock repopulates the session (parity with the Android worker's hasSession guard).
        let io = reads ?? ReminderPollReads(
            authorize: { await ensureAuthorization() },
            session: { preferredFamilyId in
                try await repo.loadSession(callDeadline: OfflinePolicy.readDeadline, preferredFamilyId: preferredFamilyId, background: true)
            },
            widgets: { await WidgetRefresh.refresh(repo: repo, session: $0) },
            feed: { familyId in
                guard let notes = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
                    [rawApi = repo.rawApi] in try await rawApi.notifications(familyId)
                }) else { throw URLError(.timedOut) }
                return notes
            },
            regimen: { familyId in
                guard let regimen = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
                    [rawApi = repo.rawApi] () async throws -> DoseRegimen in
                    let timed = try await rawApi.supplements(familyId).filter { $0.schedule?.remind == true }
                    let members = try await timed.isEmpty ? [] : rawApi.members(familyId)
                    let today = LocalDate.now(in: TimeZone(secondsFromGMT: 0)!)
                    let events = try await timed.isEmpty ? [] : rawApi.events(
                        familyId, start: today.minusDays(7).description,
                        end: today.plusDays(DOSE_NOTICE_DAYS + 1).description)
                    let living = members.filter { !$0.is_deceased }.map { ($0.id, $0.display_name) }
                    return DoseRegimen(supplements: timed, reminders: events, living: Dictionary(living, uniquingKeysWith: { a, _ in a }))
                }) else { throw URLError(.timedOut) }
                return regimen
            },
            dosesOn: { familyId, supplementId, day in
                guard let doses = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
                    [rawApi = repo.rawApi] in
                    try await rawApi.supplementIntakes(familyId, supplementId: supplementId, start: day, end: day)
                }) else { throw URLError(.timedOut) }
                return doses.count
            }
        )
        let publication = repo.tokens.reminderPublication
        guard let lease = expectedLease ?? publication.capture(),
              !Task.isCancelled, publication.isCurrent(lease) else { return }
        await io.authorize()
        guard !Task.isCancelled, publication.isCurrent(lease) else { return }
        // The session reads are bounded one by one, and the feed read below too: the poll is
        // single-flight, so one that sat on a trickling connection would hold back every later
        // trigger with it. URLSession's 10 s timeout does not bound it — it is an inactivity timer,
        // reset by each byte.
        guard let session = try? await io.session(lease.scope.familyId) else { return }
        guard !Task.isCancelled, publication.isCurrent(lease),
              session.me.id == lease.scope.userId,
              session.activeFamilyId == lease.scope.familyId else { return }
        // Refresh the widget snapshot BEFORE the notification early-returns below — a day with no
        // fresh notifications is exactly the day the widgets still need updating, and hooking it
        // after the `fresh.isEmpty` guard would leave them stale most of the time.
        await io.widgets(session)
        guard !Task.isCancelled, publication.isCurrent(lease) else { return }
        // The RAW client, never `repo.api`: that one is the screens' offline read-fallback. A 5xx or
        // a dead link made it answer from the vault snapshot AND mark the whole app offline, and once
        // the app is known offline it answers from the snapshot without asking at all — so the poll
        // posted reminders from a stale list (one read on another device since came back as new) and
        // raised the offline banner from a poll. Twin: Android ReminderWorker (`repo.rawApi`).
        let heldBefore = Set((publication.scheduledDoses(lease: lease) ?? [:]).filter(\.value.takenDown).map { $0.key })
        let queuedBefore = await loggedHere(repo, familyId: lease.scope.familyId)
        guard let notes = try? await io.feed(lease.scope.familyId) else { return }
        guard !Task.isCancelled, publication.isCurrent(lease),
              let shown = publication.shownNotificationIds(lease: lease) else { return }
        let fresh = notes.filter { !$0.read && !shown.contains($0.id) }
        let pending = Set(await publication.pendingRequests().map(\.identifier))
        for n in fresh {
            guard !Task.isCancelled, let scheduled = publication.scheduledDoses(lease: lease) else { return }
            if let slot = doseNoticeId(n) {
                // The system already showed this dose at its time: never a second notice.
                if doseWasShown(slot, scheduled: scheduled, pending: pending, now: now()) { continue }
                // Logged here. Held back, not marked shown: [reconcileDoses] posts it if that log fell through.
                if let dose = scheduled[slot], dose.takenDown || doseCovered(slot, dose, by: queuedBefore, familyId: lease.scope.familyId) { continue }
                // Listed while still waiting here (this phone's clock runs behind): the feed's goes out.
                if pending.contains(slot) { publication.remove([slot], lease: lease) }
            }
            await postRow(repo, n, lease: lease)
            guard !Task.isCancelled, publication.isCurrent(lease) else { return }
        }
        // Best effort: when this read fails, what is already scheduled stands.
        let regimen = try? await io.regimen(lease.scope.familyId)
        // The regimen counts only today's doses, so an earlier day's are asked for. When that read fails,
        // the dose stays held back until a poll can tell.
        var earlier: [String: ScheduledDose] = [:]
        for row in notes where !row.read {
            guard let slot = doseNoticeId(row), heldBefore.contains(slot), let day = row.due_on, let time = row.scheduled_time,
                  let dose = publication.scheduledDoses(lease: lease)?[slot], day < todayIn(dose.zone, now: now()),
                  let item = regimen?.supplements.first(where: { $0.id == row.supplement_id }),
                  let logged = try? await io.dosesOn(lease.scope.familyId, item.id, day),
                  logged < doseTarget(item, day: day) else { continue }
            // The feed lists it, so the doses so far were for other reminders: at least one more must cover it.
            let cover = max(1, doseCover(item, day: day, time: time, logged: logged))
            earlier[slot] = ScheduledDose(atMs: dose.atMs, neutral: dose.neutral, cover: cover, zone: dose.zone, skips: dose.skips)
        }
        // A dose snoozed past midnight: logged or skipped since, on another device too, or its item paused
        // or gone. The server gives that day's doses without their times, so it stays until all are
        // answered, and when they can't be read.
        var settled: Set<String> = []
        for (id, dose) in publication.scheduledDoses(lease: lease) ?? [:] {
            guard let regimen, !dose.takenDown, dose.atMs > Int64(now().timeIntervalSince1970 * 1000),
                  let slot = doseNoticeParts(id), slot.day < todayIn(dose.zone, now: now()) else { continue }
            guard let item = regimen.supplements.first(where: { $0.id == slot.item }), item.active else {
                settled.insert(id)
                continue
            }
            guard let logged = try? await io.dosesOn(lease.scope.familyId, item.id, slot.day) else { continue }
            if logged >= doseTarget(item, day: slot.day) { settled.insert(id) }
        }
        // Read after the regimen: a dose sent in between must not count twice.
        let queued = await loggedHere(repo, familyId: lease.scope.familyId)
        await reconcileDoses(repo, lease: lease, feed: notes, regimen: regimen, earlier: earlier, settled: settled, queued: queued,
                             queuedBefore: queuedBefore, heldBefore: heldBefore, clock: now)
    }

    /// The doses logged on this phone that the server may not have yet: the offline queue's, and the
    /// widget's taps the app has not handed to it. A stuck tap may never arrive, so it counts for nothing.
    static func loggedHere(_ repo: DossierMDRepository, familyId: String) async -> [OfflineQueue.PendingWrite] {
        // The taps first: one handed over meanwhile is then in both, under the same key.
        let taps = WidgetActionQueue.pending().filter { $0.kind == .dose && !$0.isStuck }
        let queued = await repo.offlineQueue()?.projectionSnapshot() ?? []
        let known = Set(queued.map(\.idempotencyKey))
        return queued + taps.filter { !known.contains($0.idempotencyKey) }.map {
            OfflineQueue.PendingWrite(idempotencyKey: $0.idempotencyKey, kind: "supplement_intake", familyId: familyId,
                                      pathSuffix: "supplements/\($0.supplementId)/log", bodyJson: "{}",
                                      capturedAtEpochMs: widgetEpochMs($0.at))
        }
    }

    private static func postRow(_ repo: DossierMDRepository, _ n: NotificationOut, lease: ReminderLease) async {
        let request = notificationRequest(n, familyId: lease.scope.familyId,
                                          lockArmed: repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled(),
                                          ownerStamp: lease.requestOwnerStamp)
        _ = await repo.tokens.reminderPublication.publish(request, lease: lease, recordShown: true)
    }

    /// Take down dose notices that are no longer due, and bring the scheduled doses in line with the
    /// regimen: logged, paused, ended, deleted or retimed ones go, the coming ones are scheduled.
    /// [earlier]: held-back doses from a day that is over and that the server still asks for.
    /// [settled]: snoozed ones from such a day that no longer need their reminder.
    private static func reconcileDoses(_ repo: DossierMDRepository, lease: ReminderLease, feed: [NotificationOut],
                                       regimen: DoseRegimen?, earlier: [String: ScheduledDose],
                                       settled: Set<String>, queued: [OfflineQueue.PendingWrite],
                                       queuedBefore: [OfflineQueue.PendingWrite], heldBefore: Set<String>,
                                       clock: @Sendable () -> Date) async {
        let now = clock()
        let publication = repo.tokens.reminderPublication
        publication.forgetDoses(before: now.addingTimeInterval(-2 * 86400), lease: lease)
        let delivered = await publication.deliveredRequests()
        let pending = await publication.pendingRequests().filter { isDoseNoticeId($0.identifier) }
        guard !Task.isCancelled, let scheduled = publication.scheduledDoses(lease: lease) else { return }

        let since = now.addingTimeInterval(-DOSE_FEED_GRACE)
        let due = regimen.map { upcomingDoseSlots($0, now: now, from: .distantPast) }
        let slots = due.map { $0.filter { $0.at >= since } }
        // A slot still to come counts too: its notice may go out while this runs.
        let recent = slots.map { $0.map(\.id) }
            ?? scheduled.filter { $0.value.atMs > Int64(since.timeIntervalSince1970 * 1000) }.map { $0.key }
        let onScreen = delivered.filter {
            isDoseNoticeId($0.identifier) || $0.content.userInfo["supplement_id"] != nil
        }.map(\.identifier)
        publication.remove(staleDoseNotices(onScreen, feed: feed, recent: Set(recent)), lease: lease)

        guard let due, let slots else { return }
        let lockArmed = repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled()
        // Taken down for a log that was undone or refused: still due, so it reminds again. One logged or
        // sent while this poll read the server may be missing from both; the poll after that send decides.
        let sent = queuedBefore.filter { old in !queued.contains { $0.idempotencyKey == old.idempotencyKey && $0.confirmedId == nil } }
        let asked = due.map { ($0.id, $0.scheduled(neutral: lockArmed)) } + earlier.map { ($0.key, $0.value) }
        let undone = Set(asked.filter { id, dose in
            heldBefore.contains(id) && scheduled[id]?.takenDown == true
                && !doseCovered(id, dose, by: queued + sent, familyId: lease.scope.familyId)
        }.map(\.0))
        publication.forget(Array(undone), lease: lease)
        for row in feed where !row.read && doseNoticeId(row).map(undone.contains) == true {
            await postRow(repo, row, lease: lease)
        }
        let covered = Set(slots.filter {
            doseCovered($0.id, $0.scheduled(neutral: lockArmed), by: queued, familyId: lease.scope.familyId)
        }.map(\.id))
        publication.takeDown(Array(covered), lease: lease)
        let open = slots.filter {
            !covered.contains($0.id) && (scheduled[$0.id]?.takenDown != true || undone.contains($0.id))
        }
        let wanted = dosesToSchedule(open, listed: Set(feed.compactMap { doseNoticeId($0) }), now: now)
        let wantedIds = Set(wanted.map(\.id))
        // A snoozed dose waits past its own time ([snoozed]) for as long as it is still due. The regimen
        // says nothing about a day that is over: [settled] does.
        let dueIds = Set(due.map(\.id))
        let snoozed = Set(pending.map(\.identifier).filter { id in
            guard let dose = scheduled[id], !dose.takenDown, dose.atMs > Int64(now.timeIntervalSince1970 * 1000) else { return false }
            if dueIds.contains(id) { return true }
            return !settled.contains(id) && doseNoticeParts(id).map { $0.day < todayIn(dose.zone, now: now) } == true
        })
        publication.remove(pending.map(\.identifier).filter {
            !wantedIds.contains($0) && !covered.contains($0) && !snoozed.contains($0)
        }, lease: lease)
        let waiting = Dictionary(pending.map { ($0.identifier, $0) }, uniquingKeysWith: { a, _ in a })
        for slot in wanted {
            guard !Task.isCancelled, publication.isCurrent(lease) else { return }
            // Gone out since this poll began: never a second one, and never a time already past.
            if onScreen.contains(slot.id) || slot.at <= clock() { continue }
            let lockArmed = repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled()
            let request = doseRequest(slot, familyId: lease.scope.familyId, lockArmed: lockArmed,
                                      ownerStamp: lease.requestOwnerStamp)
            let dose = slot.scheduled(neutral: lockArmed)
            if scheduled[slot.id] == dose, let old = waiting[slot.id], sameNotice(old.content, request.content) { continue }
            _ = await publication.publish(request, lease: lease, recordShown: false, dose: dose)
        }
    }

    /// A dose was just logged on this phone, in the app or on a widget. It may not reach the server for a
    /// while, so its scheduled notice is taken down now.
    static func doseLogged(_ repo: DossierMDRepository) async {
        let publication = repo.tokens.reminderPublication
        guard let lease = publication.capture() else {
            let familyId = WidgetSnapshotStore.read().familyId
            let queued = await loggedHere(repo, familyId: familyId)
            publication.takeDownUnbound { doseCovered($0, $1, by: queued, familyId: familyId) }
            return
        }
        let queued = await loggedHere(repo, familyId: lease.scope.familyId)
        guard let scheduled = publication.scheduledDoses(lease: lease) else { return }
        publication.takeDown(scheduled.filter {
            doseCovered($0.key, $0.value, by: queued, familyId: lease.scope.familyId)
        }.map { $0.key }, lease: lease)
    }

    /// A dose was ticked on a widget. `LogDoseIntent` runs in this process, launching it when needed.
    static func widgetDoseTapped() async {
        await doseLogged(resolveRepository())
        await pollNow()
    }

    /// Snoozed on this phone for an hour: its notice goes now. A dose's is handed to the system for the
    /// end of the snooze, because the app may not run then; any other waits for the feed to list it again.
    /// TWIN: Android notify/Reminders.kt `snoozed`, whose poll arms a wake for that moment.
    @discardableResult
    static func snoozed(_ repo: DossierMDRepository, _ n: NotificationOut, now: Date = Date()) -> Task<Void, Never>? {
        let publication = repo.tokens.reminderPublication
        guard let lease = publication.capture() else { return nil }
        let id = doseNoticeId(n)
        let recorded = id.flatMap { publication.scheduledDoses(lease: lease)?[$0] }
        publication.remove([n.id] + [id].compactMap { $0 }, lease: lease)
        guard let id else { return nil }
        let at = now.addingTimeInterval(3600)
        let lockArmed = repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled()
        let notice = notificationRequest(n, familyId: lease.scope.familyId, lockArmed: lockArmed, ownerStamp: lease.requestOwnerStamp)
        let request = timedRequest(notice, id: id, at: at, lockArmed: lockArmed)
        let dose = ScheduledDose(atMs: Int64(at.timeIntervalSince1970 * 1000), neutral: lockArmed,
                                 cover: recorded?.cover ?? 1, zone: recorded?.zone ?? displayZone().identifier,
                                 skips: recorded?.skips ?? 0)
        return Task { _ = await publication.publish(request, lease: lease, recordShown: false, dose: dose) }
    }

    /// The notice the feed would post for this dose, handed to the system for its time. With an app
    /// lock armed it has no "✓ Taken": the app is almost always locked again by then, and a tap that
    /// can't be served would take the reminder with it.
    static func doseRequest(_ slot: DoseSlot, familyId: String, lockArmed: Bool,
                            ownerStamp: String) -> UNNotificationRequest {
        let row = NotificationOut(id: slot.id, member_id: slot.memberId, member_name: slot.memberName,
                                  due_on: slot.day, event_type: "supplement", supplement_id: slot.supplementId,
                                  title: slot.title, scheduled_for: slot.day, scheduled_time: slot.time)
        let notice = notificationRequest(row, familyId: familyId, lockArmed: lockArmed, ownerStamp: ownerStamp)
        return timedRequest(notice, id: slot.id, at: slot.at, lockArmed: lockArmed)
    }

    private static func timedRequest(_ notice: UNNotificationRequest, id: String, at: Date, lockArmed: Bool) -> UNNotificationRequest {
        let content = UNMutableNotificationContent()
        content.title = notice.content.title
        content.body = notice.content.body
        content.sound = notice.content.sound
        content.userInfo = notice.content.userInfo
        content.categoryIdentifier = lockArmed ? "" : notice.content.categoryIdentifier
        // An exact instant: the phone changing time zone doesn't move it.
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = TimeZone(secondsFromGMT: 0)!
        let moment = utc.dateComponents([.calendar, .timeZone, .year, .month, .day, .hour, .minute, .second], from: at)
        return UNNotificationRequest(identifier: id, content: content,
                                     trigger: UNCalendarNotificationTrigger(dateMatching: moment, repeats: false))
    }

    private static func sameNotice(_ a: UNNotificationContent, _ b: UNNotificationContent) -> Bool {
        a.title == b.title && a.body == b.body && a.categoryIdentifier == b.categoryIdentifier
            && a.interruptionLevel == b.interruptionLevel && (a.sound == nil) == (b.sound == nil)
            && a.userInfo as NSDictionary == b.userInfo as NSDictionary
    }

    /// Request notification authorization lazily the first time we post (ios/PORTING.md: no
    /// launch-time permission blast). Repeated calls never re-prompt after the first decision.
    private static func ensureAuthorization() async {
        if authRequested { return }
        authRequested = true
        _ = try? await UNUserNotificationCenter.current()
            .requestAuthorization(options: [.alert, .sound, .badge])
    }

    /// Retain actions only for the current owner. A prior process's notice may be made private,
    /// but its cached action targets must never be adopted by the new publication.
    static func neutralReminderRequest(_ request: UNNotificationRequest, keepTrigger: Bool,
                                       currentOwnerStamp: String? = nil) -> UNNotificationRequest? {
        guard let text = serverNotificationPrivacyReplacement(
            identifier: request.identifier, kind: request.content.userInfo[serverNotificationKindKey] as? String,
            title: request.content.title, body: request.content.body, subtitle: request.content.subtitle
        ) else { return nil }
        let content = UNMutableNotificationContent()
        content.title = text.title
        content.body = text.body
        content.categoryIdentifier = request.content.categoryIdentifier
        content.userInfo = request.content.userInfo
        if let currentOwnerStamp, request.content.userInfo["mm_reminder_owner"] as? String != currentOwnerStamp {
            content.categoryIdentifier = ""
            content.userInfo = [serverNotificationKindKey: request.content.userInfo[serverNotificationKindKey] as? String ?? "reminder"]
        }
        content.threadIdentifier = request.content.threadIdentifier
        content.sound = nil
        content.interruptionLevel = .passive
        if keepTrigger, isDoseNoticeId(request.identifier) {
            // Not shown yet: it still has to alert at its time, as [doseRequest] with a lock armed.
            content.sound = .default
            content.interruptionLevel = .active
            content.categoryIdentifier = ""
        }
        return UNNotificationRequest(identifier: request.identifier, content: content,
                                     trigger: keepTrigger ? request.trigger : nil)
    }

    /// Arming a lock must also replace PHI delivered or scheduled while the lock was disarmed.
    /// Disarming leaves these neutral: restoring cached titles would unnecessarily disclose PHI.
    @discardableResult
    static func neutralizeExistingReminders() -> Task<Void, Never>? {
        guard let publication = repository?.tokens.reminderPublication,
              let lease = publication.capture() else { return nil }
        return Task {
            let delivered = await publication.deliveredRequests()
            guard publication.isCurrent(lease), !Task.isCancelled else { return }
            for request in delivered {
                if let replacement = neutralReminderRequest(request, keepTrigger: false, currentOwnerStamp: lease.requestOwnerStamp) {
                    _ = await publication.publish(replacement, lease: lease, recordShown: false)
                }
            }
            let requests = await publication.pendingRequests()
            guard !Task.isCancelled, let scheduled = publication.scheduledDoses(lease: lease) else { return }
            for request in requests {
                if let replacement = neutralReminderRequest(request, keepTrigger: true, currentOwnerStamp: lease.requestOwnerStamp) {
                    let dose = scheduled[request.identifier].map { ScheduledDose(atMs: $0.atMs, neutral: true, cover: $0.cover, zone: $0.zone, skips: $0.skips) }
                    _ = await publication.publish(replacement, lease: lease, recordShown: false, dose: dose)
                }
            }
        }
    }

    /// Build one server notification; only ReminderPublication may submit or mark it shown.
    /// TWIN: Android notify/Reminders.kt `post`.
    static func notificationRequest(_ n: NotificationOut, familyId: String, lockArmed: Bool,
                                    ownerStamp: String) -> UNNotificationRequest {
        let content = UNMutableNotificationContent()
        let text = reminderDeliveryText(lockArmed: lockArmed, kind: n.kind, title: title(for: n), body: body(for: n))
        content.title = text.title
        content.body = text.body
        content.sound = .default

        var info = notificationUserInfo(n, familyId: familyId)
        info[serverNotificationKindKey] = n.kind
        info["mm_reminder_owner"] = ownerStamp
        // Supplement/medication reminder → the "✓ Taken" action that logs one intake in the
        // background (no app open). Gated on event_type so an adherence_drop nudge or a supply alert
        // (both carry supplement_id) doesn't get a bogus ✓ Taken.
        if n.supplement_id != nil, n.event_type == "supplement" {
            content.categoryIdentifier = supplementCategoryId
        }
        content.userInfo = info

        // nil trigger = deliver now (the feed already decided these are due), matching Android's
        // "post the fresh ones immediately" behaviour.
        return UNNotificationRequest(identifier: n.id, content: content, trigger: nil)
    }

    /// Internal (not private) for `FileScanGateTests`; twin of Android `notificationDeliveryText`.
    static func title(for n: NotificationOut) -> String {
        switch n.kind {
        case "family_history": return "Family health update"
        case "file_blocked": return FILE_BLOCKED_TITLE
        case "support": return "Support replied"
        case "security": return "New sign-in to your account"
        case "security_api_token": return API_TOKEN_NOTIFICATION_TITLE
        case "adherence_drop": return "Doses being missed"
        case "inbox", "inbox_held": return inboxNotificationTitle(n.kind) ?? n.kind
        case "share_used": return SHARE_USED_TITLE
        case "sharing_policy": return SHARING_POLICY_TITLE
        // A supply alert names no item and no date: nothing about the regimen on a lock screen.
        case "supply_low", "supply_out": return supplyOsTitle(n.kind)
        case "security_reset_hold": return resetHoldNotice(n.reset_hold_kind, nil).title
        default: return securityNoticeCopy(n.kind)?.title ?? n.title ?? "Reminder"
        }
    }

    static func body(for n: NotificationOut) -> String {
        if n.kind == "support" {
            return "An operator replied to your support ticket."
        }
        // Never the "Alex · date" line: a supply alert is a standing state, not a dated event.
        if isSupplyAlert(n.kind) { return SUPPLY_COPY.os_body }
        // Never the "Alex · date" reminder line on the lock screen: say what happened.
        if n.kind == "file_blocked" {
            return FILE_BLOCKED_NOTIFICATION
        }
        if n.kind == "security" {
            // No text is stored server-side; compose the copy here (mirrors the web bell).
            return "Your account was signed in from a device we haven't seen before. " +
                "If this was you, no action is needed — otherwise change your password " +
                "and review your devices."
        }
        if n.kind == "security_api_token" { return API_TOKEN_NOTIFICATION_DETAIL }
        if n.kind == "share_used" { return SHARE_USED_NOTICE }
        if n.kind == "sharing_policy" { return SHARING_POLICY_NOTICE }
        // Account security notices: fixed copy, never a member name on the lock screen.
        if let notice = securityNoticeCopy(n.kind) { return notice.body }
        return [n.member_name, n.scheduled_for ?? n.due_on]
            .compactMap { $0 }
            .joined(separator: " · ")
    }

    // MARK: - "✓ Taken" (SupplementActionReceiver port)

    /// Log the one intake a supplement reminder's "✓ Taken" action stands for. True when the dose
    /// is RECORDED: DossierMD has it, or DossierMD could not be reached and it sits in the encrypted
    /// offline queue under the key the attempt carried (`.SAVED_OFFLINE` is durable and replays).
    /// False when nothing holds it: no usable session (locked with memory wiped, or signed out),
    /// DossierMD refused it (the supplement was deleted on another device), or there was no queue
    /// to capture it into.
    ///
    /// Headless: the Taken action runs in a launch that may have no MainViewModel, and a capture
    /// there must not latch `OfflineState.shared` with nothing to clear it — every later `repo.api`
    /// call in the process would short-circuit. Twin: Android SupplementActionReceiver
    /// (`headless = true`).
    ///
    /// Bounded: `logSupplementIntake` gives up on the network at `OfflinePolicy.writeDeadline` and
    /// takes the capture path, so the notification's completion handler — which iOS keeps a
    /// background-launched app awake for, and ends it over — waits that long plus a local queue
    /// write, never on a stalled connection.
    static func logTakenAction(
        _ repo: DossierMDRepository, familyId: String, supplementId: String, dueOn: String? = nil,
        reminderTime: String? = nil,
        idempotencyKey: String = UUID().uuidString
    ) async -> Bool {
        guard WidgetSnapshotStore.read().appCanWrite(lockArmed: repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled(),
                                                     hasSession: repo.hasSession()) else { return false }
        let zone = displayZone(repo.storedDisplayContext())
        do {
            _ = try await repo.logSupplementIntake(
                familyId, supplementId, takenIntake(dueOn: dueOn, reminderTime: reminderTime, now: Date(), zone: zone), headless: true,
                idempotencyKey: idempotencyKey
            )
            return true
        } catch {
            return false
        }
    }

    /// Serve a "✓ Taken" tap on [reminder]: log its dose ([logTakenAction]) and, when nothing holds
    /// it, hand [putBack] the same reminder — same id, userInfo and category — without its sound.
    /// iOS removes a notification the moment one of its actions is chosen, and the poll never
    /// re-posts an id it has shown, so a tap that could not be served took the reminder with it: no
    /// dose, no trace, nothing left to tap. Put back quietly (the user has just acted on it), the
    /// body tap still opens the app and the dose can be logged there. Twin: Android
    /// SupplementActionReceiver, which cancels its notification only once the dose is recorded.
    /// Put-back uses the same acceptance registry as polling. The delegate's pre-dispatch
    /// owner is required; a queued action cannot borrow a newer account's lease.
    @discardableResult
    static func serveTakenTap(
        _ reminder: UNNotificationRequest,
        familyId: String,
        supplementId: String,
        repository: DossierMDRepository,
        owner: ReminderActionOwner
    ) async -> Bool {
        let publication = repository.tokens.reminderPublication
        guard publication.isCurrent(owner) else { return false }
        // One key per tap, minted before the write: its capture and replay share it.
        // TWIN: Android SupplementActionReceiver.
        let idempotencyKey = UUID().uuidString
        let recorded = await logTakenAction(repository, familyId: familyId, supplementId: supplementId,
                                             dueOn: reminder.content.userInfo["due_on"] as? String,
                                             reminderTime: reminder.content.userInfo["reminder_time"] as? String, idempotencyKey: idempotencyKey)
        if !recorded, publication.isCurrent(owner), case .bound(let lease) = owner {
            let quiet = reminder.content.mutableCopy() as? UNMutableNotificationContent
            quiet?.sound = nil
            quiet?.interruptionLevel = .passive
            let text = reminderDeliveryText(lockArmed: repository.tokens.biometricEnabled() || repository.tokens.pinLockEnabled(),
                                            kind: reminder.content.userInfo[serverNotificationKindKey] as? String,
                                            title: reminder.content.title, body: reminder.content.body)
            quiet?.title = text.title
            quiet?.body = text.body
            // A notice an earlier process posted now belongs to this one.
            quiet?.userInfo["mm_reminder_owner"] = lease.requestOwnerStamp
            let content: UNNotificationContent = quiet ?? reminder.content
            _ = await publication.publish(UNNotificationRequest(identifier: reminder.identifier, content: content, trigger: nil),
                                          lease: lease, recordShown: false)
        }
        return recorded
    }

    /// Empty delivered and pending notifications, through ReminderPublication retirement only.
    /// A var so lifecycle tests can count calls and substitute a synthetic shade.
    /// Twin: Android MainViewModel's cancelAll sites.
    static var clearShade: () -> Void = {
        let c = UNUserNotificationCenter.current()
        c.removeAllDeliveredNotifications()
        c.removeAllPendingNotificationRequests()
    }

    // MARK: - Background health / CGM sync (HealthSyncWorker + CgmSyncWorker ports)

    private enum SyncKind { case health, cgm }

    /// Data & background settings: the background health sync has its own switch. Off ⇒ don't
    /// submit, and drop any request already queued — the twin of the Kotlin
    /// `scheduleHealthSync`'s `if (!settings.jobHealth) { cancelHealthSync(context); return }`.
    /// Before [configure] there is no store to read, which reads as the pref's own default (on).
    static func scheduleHealthSync() {
        if let tokens = repository?.tokens, !tokens.bgJobHealthEnabled() {
            cancelHealthSync()
            return
        }
        submit(healthTaskId, after: healthInterval)
    }

    static func cancelHealthSync() { BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: healthTaskId) }
    static func scheduleCgmSync() { submit(cgmTaskId, after: cgmInterval) }
    static func cancelCgmSync() { BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: cgmTaskId) }

    private static func submit(_ id: String, after: TimeInterval) {
        let request = BGAppRefreshTaskRequest(identifier: id)
        request.earliestBeginDate = Date(timeIntervalSinceNow: after)
        try? BGTaskScheduler.shared.submit(request)
    }

    private static func handleSync(_ task: BGTask, kind: SyncKind) {
        // Resolved, not read: a background refresh launch need never build the view model that
        // configures Reminders, and every such run used to end here as a failure without syncing.
        // Before the reschedule, so it reads the health job's switch from the real store.
        let repo = resolveRepository()
        // Reschedule the next run first (Android's periodic worker re-enqueues itself).
        switch kind {
        case .health: scheduleHealthSync()
        case .cgm: scheduleCgmSync()
        }
        let work = Task {
            // A background run sends its writes with no vault keys (ApiService.backgroundWrite).
            // TWIN: Android Network.kt BACKGROUND_WRITE_HEADER on the worker's uploads.
            let ok = await ApiService.$backgroundWrite.withValue(true) {
                await runSync(repo, kind: kind)
            }
            task.setTaskCompleted(success: ok)
        }
        // The OS gives limited time; cancel cleanly if it expires (setTaskCompleted then runs from
        // the Task's own completion path via the cancellation short-circuit below).
        task.expirationHandler = { work.cancel() }
    }

    private static func runSync(_ repo: DossierMDRepository, kind: SyncKind) async -> Bool {
        // Locked (memory wiped) or logged out → nothing to do; a clean success (no retry churn).
        guard repo.hasSession() else { return true }
        // Before the first request: another login may begin while it is under way.
        let login = repo.tokens.loginGeneration()
        // Data & background settings — the health job's own switch and "Sync only on Wi-Fi".
        // Android expresses both declaratively (the switch cancels the work; Wi-Fi-only becomes an
        // UNMETERED constraint, so the worker never starts); BGAppRefreshTaskRequest carries no
        // network constraint, so it is a run-time check here — placed BEFORE loadSession (four API
        // calls) so a refused run spends no mobile data at all. A policy skip is a clean SUCCESS,
        // never a failure: the handler above already re-submitted the next run, and reporting
        // failure would only spend the app's BGTask budget on retry churn.
        if case .health = kind {
            guard repo.tokens.bgJobHealthEnabled(),
                  allowBackgroundRun(
                      wifiOnly: repo.tokens.bgWifiOnly(),
                      isMetered: NetworkStatus.shared.isExpensive
                  )
            else { return true }
        }
        guard let session = try? await repo.loadSession(background: true) else { return false }
        if Task.isCancelled { return false }
        switch kind {
        case .health:
            // No HealthKit access (revoked/never granted) → skip quietly.
            guard await repo.health.hasAllPermissions() else { return true }
            guard (try? repo.tokens.withLogin(login) { repo.tokens.setHealthGranted(true) }) != nil else { return true }
            if session.selfMemberId == nil { return true }
            return (try? await repo.syncHealth(session, login: login)) != nil
        case .cgm:
            // Deliberately exempt from the gate above — tiny medical payloads, and gating a
            // glucose pull on Wi-Fi silently loses readings (Kotlin twin: `scheduleCgmSync`).
            // No CGM connected on this device → nothing to pull. `syncCgm` records provider /
            // credential problems onto its own status and never throws.
            guard repo.tokens.cgmConnected() else { return true }
            _ = await repo.syncCgm(session, login: login)
            return true
        }
    }
}

/// The notification tap / action handler. Delivers deep-links into [PendingNav] and runs the
/// supplement "✓ Taken" background log (SupplementActionReceiver port).
final class NotificationDelegate: NSObject, UNUserNotificationCenterDelegate {
    private let dispatchTaken: (@escaping () async -> Void) -> Void

    init(dispatchTaken: @escaping (@escaping () async -> Void) -> Void = { work in Task { await work() } }) {
        self.dispatchTaken = dispatchTaken
        super.init()
    }

    func handleTakenTap(_ reminder: UNNotificationRequest, familyId: String, supplementId: String,
                        repository: DossierMDRepository, completionHandler: @escaping () -> Void) {
        let publication = repository.tokens.reminderPublication
        let owner = publication.captureActionOwner(familyId: familyId,
            ownerStamp: reminder.content.userInfo["mm_reminder_owner"] as? String)
        guard publication.isCurrent(owner) else { completionHandler(); return }
        dispatchTaken {
            _ = await Reminders.serveTakenTap(reminder, familyId: familyId, supplementId: supplementId,
                                              repository: repository, owner: owner)
            completionHandler()
        }
    }
    /// Fresh notices may alert in foreground; passive privacy replacements only update the list.
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler(notification.request.content.interruptionLevel == .passive
                          ? [.list] : [.banner, .list, .sound])
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let info = response.notification.request.content.userInfo

        // "✓ Taken" — log one intake for the carried supplement in the BACKGROUND (no app open),
        // then finish. Mirrors SupplementActionReceiver: handled without a body-tap; the reminder
        // self-clears server-side once the day is satisfied. Bounded — see [logTakenAction].
        if response.actionIdentifier == Reminders.takenActionId,
           let familyId = info["family_id"] as? String,
           let supplementId = info["supplement_id"] as? String,
           !familyId.isEmpty, !supplementId.isEmpty {
            let reminder = response.notification.request
            // Resolved, not read: this action launches the app in the background, and a launch
            // that renders no scene never builds the view model that configures Reminders.
            let repository = Reminders.resolveRepository()
            handleTakenTap(reminder, familyId: familyId, supplementId: supplementId,
                           repository: repository, completionHandler: completionHandler)
            return
        }

        // Default tap → consume the deep-link (validated against the allowlist in MainShell).
        // A dose reminder has none: it opens the sheet that logs the dose.
        if let route = info["route"] as? String {
            Task { @MainActor in PendingNav.shared.route = route }
        } else if let familyId = info["family_id"] as? String, let memberId = info["member_id"] as? String {
            Task { @MainActor in PendingDose.shared.target = DueDoseTarget(familyId: familyId, memberId: memberId) }
        }
        completionHandler()
    }
}

/// Runs [work] one at a time and coalesces every request made while a run is in flight into ONE
/// more run after it. A request means
/// "something changed", so a run that STARTS after it answers it and one already running may not;
/// a request made before its run has started is served by that run. Used by [Reminders.pollNow] and,
/// for a person's own retry, by [OfflineReplay].
@MainActor
final class CoalescedRun {
    private let work: @Sendable () async -> Void
    private var running: Task<Void, Never>?
    var isRunning: Bool { running != nil }
    private var epoch: UInt64 = 0
    private var rerun: (@Sendable () async -> Void)?

    init(_ work: @escaping @Sendable () async -> Void) { self.work = work }

    /// Start a run, or ask the one in flight for a rerun. Returns the task that serves this
    /// request; it ends once no rerun is pending.
    @discardableResult
    func request(_ work: (@Sendable () async -> Void)? = nil) -> Task<Void, Never> {
        if running?.isCancelled == true { cancel() }
        let requested = work ?? self.work
        if let running {
            rerun = requested
            return running
        }
        let owner = epoch
        let task = Task { @MainActor in
            var next = requested
            repeat {
                guard self.epoch == owner, !Task.isCancelled else { break }
                self.rerun = nil
                await next()
                guard self.epoch == owner, !Task.isCancelled, let again = self.rerun else { break }
                next = again
            } while true
            // An old cancelled read may finish after a new owner's runner has started.
            if self.epoch == owner { self.running = nil; self.rerun = nil }
        }
        running = task
        return task
    }

    func cancel() {
        epoch &+= 1
        running?.cancel()
        running = nil
        rerun = nil
    }
}
