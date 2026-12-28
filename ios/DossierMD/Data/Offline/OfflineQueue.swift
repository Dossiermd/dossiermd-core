import CryptoKit
import Foundation

/// Durable FIFO of quick-log writes captured offline, stored as ONE
/// encrypted file per user (`<baseDir>/<userId>/queue.bin`) sealed via [VaultCodec] with the
/// user-scoped AAD `"offline:<userId>::queue"` — a queued write is evidence of the entry it
/// describes, so it's encrypted exactly like the snapshot and wiped with it.
///
/// Thread-safe: one lock serializes the in-memory list, durable persistence and synchronous
/// owner invalidation; [OfflineVault.queue] hands out one shared instance per user so
/// app-task enqueues and the replay drain never race. Every mutation persists atomically
/// (Foundation `.atomic` = temp + rename); an empty queue deletes the file.
/// [baseDir]/[key] are injected so `OfflineQueueTests` runs with a temp dir + software key.
///
/// The persisted plaintext is `{"schema_version": 1, "entries": [...]}` ([QUEUE_SCHEMA_VERSION]).
/// A bare JSON array is the pre-version layout (schema 0) and is read as such, then written back
/// versioned by the next mutation. "Cannot open" is never "empty" ([QueueOpen]): a file that is
/// present but cannot be decrypted or parsed, was written at a NEWER schema version, or whose key
/// cannot be read stays byte for byte where it is; nothing is written over it, new captures are
/// refused ([QueueCannotOpenError]) and every access tries the read again. One entry that does
/// not decode does not cost the others: the readable entries load, and the raw one is kept and
/// written back after them on every rewrite. Deliberate wipes go through [OfflineVault], which
/// deletes the file whatever its state.
///
/// Port of data/offline/OfflineQueue.kt.

/// The queue file's schema version. TWIN: Android data/offline/OfflineQueue.kt.
let QUEUE_SCHEMA_VERSION = 1

/// The one line shown wherever the queue's count is read while it cannot be opened.
/// TWIN: Android `QUEUE_CANNOT_OPEN_MESSAGE` (identical text).
let QUEUE_CANNOT_OPEN_MESSAGE = "Entries waiting to be sent can't be opened on this device right now. They are kept."

/// The sign-out confirmation's line for the same state: signing out deletes the queue file.
let QUEUE_CANNOT_OPEN_SIGN_OUT = "Entries waiting to be sent can't be opened on this device right now. Signing out deletes them."

/// What opening the queue found. TWIN: Android `QueueOpen`.
enum QueueOpen {
    /// `unreadable` are the entries of the file this build cannot read. They are waiting too, so a
    /// file holding only those is still `.entries`, with no readable ones.
    case entries([OfflineQueue.PendingWrite], unreadable: [UnreadableEntry] = [])
    case empty
    /// `damage` is nil when the file may open later: the key or the file cannot be read right now
    /// (the phone is locked), or a newer build wrote it. Nothing may offer to discard it then.
    case cannotOpen(damage: QueueDamage? = nil)
}

/// The unsent entry a new one was to replace is being sent, or has gone out. Nothing was stored.
/// TWIN: Android UnsentEntryGone.
struct UnsentEntryGone: Error {}

/// What can never be read again, and so what `OfflineQueue.discardUnreadable` may delete.
/// TWIN: Android `QueueDamage`, whose `KEY` has no counterpart: the Keychain item is the key itself.
enum QueueDamage: Equatable {
    /// Some entries of a file that opens.
    case entries
    /// The whole file: it fails its check under the key, or is not a queue.
    case file
}

/// What an entry this build cannot read still says about itself; nil for what it does not.
/// TWIN: Android `UnreadableEntry`.
struct UnreadableEntry: Equatable {
    let kind: String?
    let capturedAtEpochMs: Int64?

    init(kind: String?, capturedAtEpochMs: Int64?) {
        self.kind = kind
        self.capturedAtEpochMs = capturedAtEpochMs
    }

    init(_ raw: JSONValue) {
        guard case .object(let fields) = raw else { self.init(kind: nil, capturedAtEpochMs: nil); return }
        var kind: String?
        if case .string(let text)? = fields["kind"], !text.trimmingCharacters(in: .whitespaces).isEmpty { kind = text }
        var captured: Int64?
        if case .number(let ms)? = fields["capturedAtEpochMs"], let whole = Int64(exactly: ms),
           whole > 0, whole < Self.latestShownMs { captured = whole }
        self.init(kind: kind, capturedAtEpochMs: captured)
    }

    /// The year 10000: a later stamp is not a time anyone captured something.
    static let latestShownMs: Int64 = 253_402_300_800_000
}

/// What a render needs to know about the unreadable part of the queue, from memory alone.
struct UnreadableQueue: Equatable {
    var cannotOpen = false
    var entries: [UnreadableEntry] = []
    var damage: QueueDamage?
}

/// A mutation refused because the queue file is present but cannot be opened. Nothing was written.
struct QueueCannotOpenError: LocalizedError {
    var errorDescription: String? { QUEUE_CANNOT_OPEN_MESSAGE }
}

final class OfflineQueue {
    static let didChange = Notification.Name("DossierMD.OfflineQueue.changed")
    let sender = CaptureSender()
    let retryClock: RetryClock
    /// One captured write, replayed verbatim: [method] `families/<familyId>/<pathSuffix>` with
    /// header `Idempotency-Key: <idempotencyKey>` and [bodyJson] as the JSON body. The body
    /// already carries its capture-time timestamps (measured_at/taken_at/night_of), so a dose
    /// logged offline at 09:00 replays as 09:00, not at replay time.
    struct PendingWrite: Codable, Equatable {
        let idempotencyKey: String // fresh UUID; matches the backend's ^[A-Za-z0-9_-]{8,64}$
        let kind: String // measurement | dose | sleep | supplement_intake | workout
        let familyId: String
        let pathSuffix: String // measurements | doses | sleep-entries | supplements/<id>/log | workout-sessions
        let bodyJson: String
        let capturedAtEpochMs: Int64
        var failureStatus: Int? = nil
        var retryBlockedReason: String? = nil
        var lastObservedAtEpochMs: Int64? = nil
        // POST for every create; PUT for the per-day journal upsert (`replayIsPut`). Entries
        // persisted before the field existed are read back as POST (the decoder below). Twin of
        // Android `PendingWrite.method`.
        var method: String = "POST"
        // How many drains this entry failed in while DossierMD answered another request — an
        // error its own body causes, not an outage ([recordServerFailure]). Reset by a retry. An
        // entry persisted before the field existed reads back as 0 (the decoder below). Twin of
        // Android `PendingWrite.serverFailures`.
        var serverFailures: Int = 0
        var confirmedId: String? = nil
        var acknowledgedAtEpochMs: Int64? = nil
        var failureBody: String? = nil
        var notificationId: String? = nil
        var sourceDocumentId: String? = nil // encrypted local review routing; never sent to the API
        // A reading whose time is this phone's clock, not one typed in. [timePutRight] is that time
        // corrected after DossierMD refused it as future (`readingTimePutRight`).
        var takenNow: Bool = false
        var timePutRight: String? = nil
        // The monotonic clock at the capture of a [takenNow] reading, so its age never rests on the wall clock.
        var capturedMonoMs: Int64? = nil
        // Set on a log that belongs to a day rather than a moment: when that day began (`dayTimePutRight`).
        var dayStartMs: Int64? = nil

        /// What is sent: [bodyJson], with the time put right once it was. Every send uses this one.
        var sentBodyJson: String {
            guard let timePutRight, var body = try? JSONDecoder().decode(MeasurementCreate.self, from: Data(bodyJson.utf8)) else { return bodyJson }
            body.measured_at = timePutRight
            return (try? captureBodyJson(body)) ?? bodyJson
        }

        /// Whether this row is still in the drain and WILL be sent — the queue's own definition,
        /// so a reader never has to infer it from [failureStatus]. Twin of Android `willReplay`.
        /// Refusals, acknowledgements and clock/age parks all stop replay. Projections must keep
        /// this decision; Android ui/EntryFeedState.kt copies it into QueuedWrite.willReplay.
        var willReplay: Bool { failureStatus == nil && confirmedId == nil && retryBlockedReason == nil }
    }

    /// One persisted entry: a write this build can read, or the raw JSON of one it cannot.
    private struct Slot: Codable {
        let write: PendingWrite?
        let raw: JSONValue

        init(_ write: PendingWrite) { self.write = write; raw = .null }
        init(raw: JSONValue) { write = nil; self.raw = raw }

        init(from decoder: Decoder) throws {
            write = try? PendingWrite(from: decoder)
            raw = try write == nil ? JSONValue(from: decoder) : .null
        }

        func encode(to encoder: Encoder) throws {
            if let write { try write.encode(to: encoder) } else { try raw.encode(to: encoder) }
        }
    }

    /// Read before anything else of the file: a newer build may have changed the rest of it.
    private struct FileVersion: Decodable { let schema_version: Decimal }

    private struct QueueFile: Codable {
        var schema_version: Int
        var entries: [Slot]
    }

    private let baseDir: URL
    private let key: () -> SymmetricKey?
    private let userId: String
    /// The file is present and could not be opened at the last attempt. Guarded by [lock].
    private var cannotOpen = false
    /// Why, when no later read can succeed ([QueueOpen]). Guarded by [lock].
    private var damage: QueueDamage?
    /// Entries of the opened file this build could not decode, kept verbatim for every rewrite.
    private var kept: [JSONValue] = []
    private var openedUnreadable = UnreadableQueue()

    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()
    private var loaded = false
    private var entries: [PendingWrite] = []
    private struct AgeAnchor { let age: Int64; let wall: Int64; let mono: Int64 }
    private var ageAnchors: [String: AgeAnchor] = [:]
    /// Readings this process stamped, so its monotonic clock has run ever since. TWIN: Android stampedHere.
    private var stampedHere: Set<String> = []
    /// How far two clocks may differ and still tell the same story. TWIN: Android CLOCK_AGREEMENT_MS.
    static let CLOCK_AGREEMENT_MS: Int64 = 60_000
    private var receipts: [String: PendingWrite] = [:]
    /// Ticked doses whose Undo window is still open (`holdNow`): key to when the hold ends by itself,
    /// on the monotonic clock. In memory only, so after the process dies nothing is held and the next
    /// drain sends the dose. TWIN: Android OfflineQueue.holds.
    private var holds: [String: Int64] = [:]
    /// Far longer than the Undo window: a hold nobody ended is over after this, so none lasts for ever.
    private static let HOLD_MS: Int64 = 60_000
    private func isHeld(_ write: PendingWrite) -> Bool {
        guard let until = holds[write.idempotencyKey] else { return false }
        let now = retryClock.monotonicMs()
        return now >= 0 && now < until
    }
    private let lock = NSLock()
    // This lock protects only a reference copy, never file/key work.
    private let memoryLock = NSLock()
    private var unreconciledKeys: Set<String> = []
    private var opened: [PendingWrite]?
    private var valid = true

    private func locked<T>(_ block: () throws -> T) rethrows -> T {
        lock.lock(); defer { lock.unlock() }
        return try block()
    }

    func invalidate() {
        locked { valid = false; entries = []; kept = []; cannotOpen = false; damage = nil; receipts = [:]; ageAnchors = [:]; holds = [:]; loaded = true; publishMemory() }
        DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) }
    }

    init(baseDir: URL, key: @escaping () -> SymmetricKey?, userId: String, retryClock: RetryClock = .system) {
        self.retryClock = retryClock
        self.baseDir = baseDir
        self.key = key
        self.userId = userId
    }

    private var file: URL {
        baseDir.appendingPathComponent(safeSegment(userId), isDirectory: true)
            .appendingPathComponent("queue.bin")
    }

    private func aad() -> Data {
        VaultCodec.aad(userId, "", "queue")
    }

    /// Read the file. Absent is empty; present but unreadable is cannot-open, never empty.
    private func load() -> QueueOpen {
        guard FileManager.default.fileExists(atPath: file.path) else { return .empty }
        guard let key = key(),
              let blob = try? Data(contentsOf: file) else { return .cannotOpen() }
        guard let plain = VaultCodec.open(key, blob, aad()) else {
            return .cannotOpen(damage: VaultCodec.isNewer(blob) ? nil : .file)
        }
        // A version this build does not know (a newer build wrote it) is not ours to rewrite.
        if let version = try? decoder.decode(FileVersion.self, from: plain).schema_version,
           version > Decimal(QUEUE_SCHEMA_VERSION) { return .cannotOpen() }
        let slots: [Slot]
        if let current = try? decoder.decode(QueueFile.self, from: plain) {
            guard current.schema_version >= 1 else { return .cannotOpen(damage: .file) }
            slots = current.entries
        } else if let legacy = try? decoder.decode([Slot].self, from: plain) {
            slots = legacy // schema 0: the bare array written before the version field
        } else {
            return .cannotOpen(damage: .file)
        }
        kept = slots.filter { $0.write == nil }.map(\.raw)
        let list = slots.compactMap(\.write)
        return list.isEmpty && kept.isEmpty ? .empty : .entries(list)
    }

    // Load once under the lock. While the file cannot be opened every access tries again (the key
    // may only be unreadable until the device is first unlocked), and nothing is written.
    private func ensureLoaded() {
        if loaded && !cannotOpen { retireAcknowledged(); return }
        guard valid else { return }
        loaded = true
        defer { publishMemory() }
        switch load() {
        case .cannotOpen(let found):
            cannotOpen = true
            damage = found
        case .empty:
            cannotOpen = false
            damage = nil
        case .entries(let list, _):
            cannotOpen = false
            damage = nil
            entries.append(contentsOf: list)
            entries.forEach(observeAge)
            retireAcknowledged()
        }
    }

    // TWIN: Android retireAcknowledged. Expire accepted payloads on disk access/open only.
    private func retireAcknowledged() {
        let cutoff = retryClock.wallMs() - 30 * 86_400_000
        func expired(_ write: PendingWrite) -> Bool {
            write.confirmedId != nil && (write.acknowledgedAtEpochMs ?? write.capturedAtEpochMs) <= cutoff
        }
        let next = entries.filter { !expired($0) }
        if next.count != entries.count {
            // Failed deletion keeps the prior durable model for the next access to retry.
            guard (try? publish(next)) != nil else { return }
        }
        receipts = receipts.filter { !expired($0.value) }
        publishMemory()
    }

    private func persist(_ next: [PendingWrite]) throws {
        guard valid else { throw CocoaError(.fileWriteNoPermission) }
        // Never write over, or delete, a file this build could not open.
        guard !cannotOpen else { throw QueueCannotOpenError() }
        if next.isEmpty && kept.isEmpty {
            if FileManager.default.fileExists(atPath: file.path) { try FileManager.default.removeItem(at: file) }
            return
        }
        guard let key = key() else { throw CocoaError(.fileWriteNoPermission) }
        let json = try encoder.encode(QueueFile(
            schema_version: QUEUE_SCHEMA_VERSION,
            entries: next.map { Slot($0) } + kept.map { Slot(raw: $0) }
        ))
        let blob = VaultCodec.seal(key, json, aad())
        try FileManager.default.createDirectory(
            at: file.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try blob.write(to: file, options: .atomic)
    }

    private func publishMemory() {
        let shown = entries.filter { !isHeld($0) }
        var all = receipts
        for item in shown { all[item.idempotencyKey] = item }
        let snapshot = Array(all.values)
        let unreadable = UnreadableQueue(cannotOpen: cannotOpen, entries: kept.map { UnreadableEntry($0) },
                                         damage: kept.isEmpty ? damage : .entries)
        memoryLock.lock(); unreconciledKeys = Set(shown.map(\.idempotencyKey)); opened = snapshot; openedUnreadable = unreadable; memoryLock.unlock()
    }

    private func publish(_ next: [PendingWrite], confirmed: [PendingWrite] = []) throws {
        try persist(next)
        entries = next
        if !holds.isEmpty { let keys = Set(next.map(\.idempotencyKey)); holds = holds.filter { keys.contains($0.key) } }
        for item in confirmed { receipts[item.idempotencyKey] = item }
        publishMemory()
        DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) }
    }

    func enqueue(_ entry: PendingWrite) async throws { try enqueueNow(entry) }

    // TWIN: Android enqueueNow; the repository holds the vault publication boundary throughout.
    /// `replaceRefused`: a keyed form runner corrects a capture the server REFUSED under the same
    /// key. A refusal commits no server receipt for the key (the reservation rolls back with the
    /// refused request), so the corrected body replaces the parked one and sends once. Only an
    /// unconfirmed, unblocked refusal of the same route is replaced; anything else still throws.
    /// `replaces`: the key of an unsent entry this one takes the place of, in one write. The caller
    /// holds `sender`, so that entry is not on its way; `UnsentEntryGone` when it no longer waits.
    /// TWIN: Android OfflineQueue.enqueueNow(replaces).
    func enqueueNow(_ write: PendingWrite, replaceRefused: Bool = false, replaces: String? = nil) throws {
        try locked {
            guard valid else { throw CocoaError(.fileWriteNoPermission) }
            ensureLoaded()
            var entry = stampCapture(write)
            if replaceRefused, let refused = entries.first(where: { $0.idempotencyKey == entry.idempotencyKey }),
               refused.failureStatus != nil, refused.confirmedId == nil, refused.retryBlockedReason == nil,
               refused.familyId == entry.familyId, refused.kind == entry.kind,
               refused.pathSuffix == entry.pathSuffix, refused.method == entry.method,
               !refused.bodyJson.utf8.elementsEqual(entry.bodyJson.utf8) {
                // Corrected later, the reading was still captured when the refused one was.
                entry.capturedMonoMs = refused.capturedMonoMs
                try publish(entries.map { $0.idempotencyKey == entry.idempotencyKey ? entry : $0 })
                ageAnchors[entry.idempotencyKey] = nil
                observeAge(entry)
                return
            }
            if let existing = entries.first(where: { $0.idempotencyKey == entry.idempotencyKey }) ?? receipts[entry.idempotencyKey] {
                // Byte for byte, as Android: every body is encoded with `.sortedKeys`, so an unchanged
                // one is the same text. A looser compare would call an edit (`true` for `1`) unchanged.
                guard existing.bodyJson.utf8.elementsEqual(entry.bodyJson.utf8) && existing.sourceDocumentId == entry.sourceDocumentId && existing.familyId == entry.familyId &&
                    existing.kind == entry.kind && existing.pathSuffix == entry.pathSuffix &&
                    existing.method == entry.method else {
                    throw CocoaError(.fileWriteUnknown)
                }
                // The Undo window closed and the dose is being saved for good: it may be sent now.
                if holds.removeValue(forKey: entry.idempotencyKey) != nil {
                    publishMemory()
                    DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) }
                }
                // Re-capturing a write the server REFUSED clears its failure status. Since
                // [applyReplayResponse] retains a refused entry, the flag that marks it also makes
                // [peek] step over it — so without this the editor would re-save the same draft
                // (the workout editor keeps its submission key), say "Saved on this device" and
                // park the entry behind the very flag the user was trying to clear. Written out
                // rather than delegated to [setFailure]: this is already inside the lock, and
                // NSLock is not recursive.
                if existing.failureStatus != nil && existing.retryBlockedReason == nil && existing.confirmedId == nil {
                    try publish(entries.map { item in
                        var next = item
                        if item.idempotencyKey == entry.idempotencyKey { next.failureStatus = nil; next.failureBody = nil; next.serverFailures = 0 }
                        return next
                    })
                }
            } else if let replaces {
                guard entries.contains(where: { $0.idempotencyKey == replaces && $0.willReplay }) else { throw UnsentEntryGone() }
                try publish(entries.map { $0.idempotencyKey == replaces ? entry : $0 })
                ageAnchors[replaces] = nil
                observeAge(entry)
            } else {
                try publish(entries + [entry])
                observeAge(entry)
            }
        }
    }

    /// Put `ticked` doses on disk while their Undo window is open, in one write. Until `enqueueNow`
    /// saves the same key for good, `discardHeld` undoes it, or `HOLD_MS` passes, they are not sent
    /// and no reader sees them but `open`, which sign-out asks what it would delete. A key that is
    /// already here is left as it is. TWIN: Android OfflineQueue.holdNow.
    func holdNow(_ ticked: [PendingWrite]) throws {
        try locked {
            guard valid else { throw CocoaError(.fileWriteNoPermission) }
            ensureLoaded()
            let now = retryClock.monotonicMs()
            guard now >= 0 else { throw CocoaError(.fileWriteUnknown) } // no clock to hold an entry by
            let fresh = ticked.filter { new in receipts[new.idempotencyKey] == nil && !entries.contains { $0.idempotencyKey == new.idempotencyKey } }
            for item in fresh { holds[item.idempotencyKey] = now + Self.HOLD_MS }
            do { try publish(entries + fresh) } catch {
                for item in fresh { holds[item.idempotencyKey] = nil }
                throw error
            }
            fresh.forEach(observeAge)
        }
    }

    /// Undo: remove held entries. False when one may still be sent: it is no longer held, or the file
    /// could not be rewritten. TWIN: Android OfflineQueue.discardHeld.
    func discardHeld(_ keys: Set<String>) -> Bool {
        locked {
            ensureLoaded()
            if entries.contains(where: { keys.contains($0.idempotencyKey) && !isHeld($0) }) { return false }
            let next = entries.filter { !keys.contains($0.idempotencyKey) }
            do { try publish(next); return true } catch {
                // Gone from memory all the same, and the next save drops it from the file. Until then a
                // reopened queue reads it back, which is why the person is told it may still be saved.
                entries = next; publishMemory()
                DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) }
                return false
            }
        }
    }

    /// The held dose's own save never reached this queue: end the hold, so a drain sends it like any
    /// other entry. False when none of `keys` was held. TWIN: Android OfflineQueue.releaseHeld.
    func releaseHeld(_ keys: Set<String>) -> Bool {
        locked {
            guard holds.keys.contains(where: keys.contains) else { return false }
            holds = holds.filter { !keys.contains($0.key) }
            if loaded { publishMemory() }
            DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) }
            return true
        }
    }

    /// Note the monotonic time of a `takenNow` reading captured just now. TWIN: Android stampCapture.
    private func stampCapture(_ entry: PendingWrite) -> PendingWrite {
        let age = retryClock.wallMs() - entry.capturedAtEpochMs, mono = retryClock.monotonicMs()
        guard entry.takenNow, mono >= 0, (0...Self.CLOCK_AGREEMENT_MS).contains(age) else { return entry }
        if !entries.contains(where: { $0.idempotencyKey == entry.idempotencyKey }) { stampedHere.insert(entry.idempotencyKey) }
        var next = entry
        next.capturedMonoMs = mono - age
        return next
    }

    /// How old `entry` was when it was sent (`prepareForSend`), or nil when that can't be shown. The
    /// monotonic clock starts again when the phone does, so after an app restart it counts only while
    /// the wall clock agrees. An answer read long after the send (the app was suspended) shows nothing:
    /// its `Date` may be from either end of the wait. TWIN: Android provenAge.
    private func provenAge(_ entry: PendingWrite) -> Int64? {
        let mono = retryClock.monotonicMs()
        guard let captured = entry.capturedMonoMs, let sent = ageAnchors[entry.idempotencyKey]?.mono, sent >= 0, sent >= captured,
              (0...Self.CLOCK_AGREEMENT_MS).contains(mono - sent) else { return nil }
        let agrees = abs(retryClock.wallMs() - entry.capturedAtEpochMs - (mono - captured)) <= Self.CLOCK_AGREEMENT_MS
        return agrees || stampedHere.contains(entry.idempotencyKey) ? sent - captured : nil
    }

    // TWIN: Android observeAge. Count the first lease/offline wait, never renew an existing origin.
    private func observeAge(_ entry: PendingWrite) {
        guard ageAnchors[entry.idempotencyKey] == nil, entry.confirmedId == nil, entry.retryBlockedReason == nil else { return }
        let now = retryClock.wallMs()
        ageAnchors[entry.idempotencyKey] = OfflinePolicy.retryBlockReason(entry.capturedAtEpochMs, entry.lastObservedAtEpochMs, now) == "clock"
            ? AgeAnchor(age: 0, wall: now, mono: -1)
            : AgeAnchor(age: max(now - entry.capturedAtEpochMs, 0), wall: now, mono: retryClock.monotonicMs())
    }

    /// TWIN: Android prepareForSend. Persist the age verdict before the sender can dispatch.
    func prepareForSend(_ id: String, _ nowEpochMs: Int64) async throws -> PendingWrite? {
        try locked {
            guard valid else { throw CocoaError(.fileWriteNoPermission) }
            ensureLoaded()
            guard let entry = entries.first(where: { $0.idempotencyKey == id && $0.willReplay && !isHeld($0) }) else { return nil }
            let mono = retryClock.monotonicMs(), anchor = ageAnchors[id]
            var elapsed: Int64?
            if mono < 0 { elapsed = -1 }
            else if let anchor {
                if anchor.mono < 0 || mono < anchor.mono || nowEpochMs < anchor.wall - OfflinePolicy.CLOCK_STEP_BACK_MS { elapsed = -1 }
                else {
                    let sum = anchor.age.addingReportingOverflow(mono - anchor.mono)
                    elapsed = sum.overflow ? -1 : sum.partialValue
                }
            }
            let reason = OfflinePolicy.retryBlockReason(entry.capturedAtEpochMs, entry.lastObservedAtEpochMs, nowEpochMs, elapsed)
            var next = entry
            next.retryBlockedReason = reason
            next.lastObservedAtEpochMs = max(entry.lastObservedAtEpochMs ?? entry.capturedAtEpochMs, nowEpochMs)
            if next.retryBlockedReason != entry.retryBlockedReason || next.lastObservedAtEpochMs != entry.lastObservedAtEpochMs {
                try publish(entries.map { $0.idempotencyKey == id ? next : $0 })
            }
            guard reason == nil else { return nil }
            ageAnchors[id] = AgeAnchor(age: max(nowEpochMs - entry.capturedAtEpochMs, elapsed ?? 0), wall: nowEpochMs, mono: mono)
            return next
        }
    }

    /// DossierMD refused this reading's time as future: keep the time put right, so that every later
    /// send carries the same one. nil, and nothing changes, when it can't be (`readingTimePutRight`,
    /// `dayTimePutRight`).
    /// TWIN: Android putTimeRight.
    func putTimeRight(_ id: String, serverMs: Int64) async throws -> PendingWrite? {
        try locked {
            guard valid else { throw CocoaError(.fileWriteNoPermission) }
            ensureLoaded()
            guard let entry = entries.first(where: { $0.idempotencyKey == id && $0.willReplay }) else { return nil }
            guard let corrected = dayTimePutRight(entry, serverMs: serverMs) ?? readingTimePutRight(entry, elapsedMs: provenAge(entry), serverMs: serverMs) else { return nil }
            var next = entry
            next.timePutRight = corrected
            try publish(entries.map { $0.idempotencyKey == id ? next : $0 })
            return next
        }
    }

    func peek(_ familyId: String? = nil) async -> PendingWrite? {
        locked { ensureLoaded(); return entries.first { $0.willReplay && !isHeld($0) && (familyId == nil || $0.familyId == familyId) } }
    }

    func removeFirst() async throws -> PendingWrite? {
        try locked {
            ensureLoaded()
            guard let first = entries.first else { return nil }
            try publish(Array(entries.dropFirst()))
            return first
        }
    }

    func remove(_ id: String) async throws {
        try locked { ensureLoaded(); try publish(entries.filter { $0.idempotencyKey != id }) }
    }

    /// Park ([status]) or release (nil — "Retry sync") an entry. Either way its 5xx count starts
    /// again: a retried entry earns a fresh set of strikes before [recordServerFailure] parks it.
    func setFailure(_ id: String, _ status: Int?, failureBody: String? = nil) async throws {
        try locked {
            ensureLoaded()
            let next = entries.map { item in
                var next = item
                if item.idempotencyKey == id { next.failureStatus = status; next.failureBody = failureBody; next.serverFailures = 0 }
                return next
            }
            do { try publish(next) } catch {
                // TWIN: Android setFailure: a known refusal cannot automatically replay while
                // receipt publication is unavailable; the durable original body stays intact.
                if status != nil {
                    entries = next; publishMemory()
                    DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) }
                }
                throw error
            }
        }
    }

    /// Count one failure this entry got in a drain where DossierMD then answered another request — so the
    /// server was up, and failing THIS body. At [limit] the entry is parked for review with that
    /// [status], through [PendingWrite.failureStatus] like a refusal: kept, shown, retryable, and no
    /// longer sent. Until then it stays in the drain. Returns true when this strike parked it; an
    /// entry that is gone or already parked collects no strike. Twin of Android
    /// `OfflineQueue.recordServerFailure`.
    func recordServerFailure(_ id: String, _ status: Int, limit: Int) async throws -> Bool {
        try locked {
            ensureLoaded()
            guard let current = entries.first(where: { $0.idempotencyKey == id && $0.willReplay }) else { return false }
            let strikes = current.serverFailures + 1
            let parked = strikes >= limit
            try publish(entries.map { item in
                var next = item
                if item.idempotencyKey == id { next.serverFailures = strikes; next.failureStatus = parked ? status : nil }
                return next
            })
            return parked
        }
    }

    func snapshot() async -> [PendingWrite] { locked { ensureLoaded(); return entries.filter { $0.confirmedId == nil && !isHeld($0) } } }

    // TWIN: Android openedProjection. Read already-open memory during a render, never files/crypto.
    // TWIN: Android awaitingHistory. No disk access during shell rendering.
    func awaitingHistory(_ key: String) -> Bool {
        memoryLock.lock(); defer { memoryLock.unlock() }
        return unreconciledKeys.contains(key)
    }

    func openedProjection() -> [PendingWrite]? {
        memoryLock.lock(); defer { memoryLock.unlock() }
        return opened
    }

    func projectionSnapshot() async -> [PendingWrite] {
        locked {
            ensureLoaded()
            var all = receipts
            for item in entries where !isHeld(item) { all[item.idempotencyKey] = item }
            return Array(all.values)
        }
    }

    func acknowledge(_ id: String, _ confirmedId: String) async throws {
        try locked {
            ensureLoaded()
            if var confirmed = entries.first(where: { $0.idempotencyKey == id }),
               !VAULTED_CAPTURE_KINDS.contains(confirmed.kind) {
                confirmed.confirmedId = confirmedId
                confirmed.acknowledgedAtEpochMs = retryClock.wallMs()
                // TWIN: Android acknowledge. Only non-vaulted kinds use a memory handoff;
                // vaulted accepted contents survive failed refresh and restart.
                try publish(entries.filter { $0.idempotencyKey != id }, confirmed: [confirmed])
                return
            }
            try publish(entries.map { item in
                var next = item
                if item.idempotencyKey == id {
                    next.confirmedId = confirmedId
                    next.acknowledgedAtEpochMs = item.acknowledgedAtEpochMs ?? retryClock.wallMs()
                }
                return next
            })
        }
    }

    /// `readSentAtEpochMs`: when the read behind `savedIds` was sent. A capture confirmed before that,
    /// whose row the read does not hold, was deleted since or belongs to a day outside it.
    func reconcile(_ kind: String, _ familyId: String, _ savedIds: Set<String>, readSentAtEpochMs: Int64? = nil,
                   matchesRead: (PendingWrite) -> Bool = { _ in true }) async throws {
        try locked {
            ensureLoaded()
            func answered(_ write: PendingWrite) -> Bool {
                guard let id = write.confirmedId else { return false }
                if savedIds.contains(id) { return matchesRead(write) }
                guard let readSentAtEpochMs else { return false }
                return (write.acknowledgedAtEpochMs ?? Int64.max) < readSentAtEpochMs
            }
            let next = entries.filter { !($0.kind == kind && $0.familyId == familyId && answered($0)) }
            if next.count != entries.count {
                let confirmed = entries.filter { item in !next.contains { $0.idempotencyKey == item.idempotencyKey } }
                try publish(next, confirmed: confirmed)
            }
        }
    }

    /// The row `confirmedId` was deleted, so its receipt must not add it back to a saved copy.
    /// TWIN: Android OfflineQueue.forgetDeleted.
    func forgetDeleted(_ familyId: String, _ confirmedId: String) async throws {
        try locked {
            ensureLoaded()
            func deleted(_ write: PendingWrite) -> Bool { write.familyId == familyId && write.confirmedId == confirmedId }
            receipts = receipts.filter { !deleted($0.value) }
            let next = entries.filter { !deleted($0) }
            if next.count != entries.count {
                try publish(next)
            } else {
                publishMemory()
                DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) }
            }
        }
    }

    // TWIN: Android reconcileSnapshot. The publisher verifies the durable dataset first.
    func reconcileSnapshot(_ kind: String, _ familyId: String, _ json: String) async throws {
        if kind == "food_entry" || kind == "meal_preset_log" {
            guard let food = foodSnapshot(json) else { return }
            return try await reconcile(kind, familyId, Set(food.rows.map(\.id)), readSentAtEpochMs: food.fetched_at)
        }
        let data = kind == "supplement_intake" ? try intakeRowsData(json) : Data(json.utf8)
        guard let rows = try JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { return }
        let ids = Set(rows.compactMap { $0["id"] as? String })
        let writes = await projectionSnapshot()
        let journal = kind == "journal_entry" ? try JSONDecoder().decode([JournalEntryOut].self, from: data) : []
        try await reconcile(kind, familyId, ids, matchesRead: {
            kind != "journal_entry" || journalCaptureMatchesRead($0, journal, writes)
        })
    }

    /// What opening the queue finds now: entries, empty, or cannot-open (never reported as empty).
    func open() async -> QueueOpen {
        locked {
            ensureLoaded()
            if cannotOpen { return .cannotOpen(damage: damage) }
            let live = entries.filter { $0.confirmedId == nil }
            return live.isEmpty && kept.isEmpty ? .empty : .entries(live, unreadable: kept.map { UnreadableEntry($0) })
        }
    }

    /// Delete what can never be read, after the person confirmed it for [shown], the damage they
    /// were told about. Looks again first, under the lock: when that exact damage is no longer what
    /// is there (the file reads again, the queue was wiped or handed over), it changes nothing and
    /// answers false. Every entry that can be read stays queued as it is. Nothing calls this on its
    /// own. TWIN: Android OfflineQueue.discardUnreadable.
    func discardUnreadable(_ shown: QueueDamage) async throws -> Bool {
        defer { DispatchQueue.main.async { NotificationCenter.default.post(name: Self.didChange, object: nil) } }
        return try locked {
            guard valid else { return false }
            ensureLoaded()
            guard (kept.isEmpty ? damage : .entries) == shown else { return false }
            switch shown {
            case .entries:
                let raw = kept
                kept = []
                do { try publish(entries) } catch { kept = raw; throw error }
            case .file:
                try FileManager.default.removeItem(at: file)
                cannotOpen = false
                damage = nil
                publishMemory()
            }
            return true
        }
    }

    /// The unreadable part as last read, for a render: memory only, never files or crypto.
    func unreadableNow() -> UnreadableQueue {
        memoryLock.lock(); defer { memoryLock.unlock() }
        return openedUnreadable
    }

    func size() async -> Int {
        locked { ensureLoaded(); return entries.filter { $0.confirmedId == nil && !isHeld($0) }.count }
    }
}

extension OfflineQueue.PendingWrite {
    /// Written out (in an extension, so the memberwise initializer survives) for the keys added
    /// later, `method`, `serverFailures` and `takenNow`: the synthesized decoder requires every non-optional
    /// key, and entries already on a device predate them. an entry that fails to decode is kept raw but no longer sent
    /// (`Slot`), so the first launch after the field was added would have parked every unsent entry.
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        idempotencyKey = try container.decode(String.self, forKey: .idempotencyKey)
        kind = try container.decode(String.self, forKey: .kind)
        familyId = try container.decode(String.self, forKey: .familyId)
        pathSuffix = try container.decode(String.self, forKey: .pathSuffix)
        bodyJson = try container.decode(String.self, forKey: .bodyJson)
        capturedAtEpochMs = (try? container.decode(Int64.self, forKey: .capturedAtEpochMs)) ?? 0
        retryBlockedReason = try container.decodeIfPresent(String.self, forKey: .retryBlockedReason)
        if container.contains(.lastObservedAtEpochMs), (try? container.decodeNil(forKey: .lastObservedAtEpochMs)) != true {
            lastObservedAtEpochMs = (try? container.decode(Int64.self, forKey: .lastObservedAtEpochMs)) ?? 0
        } else { lastObservedAtEpochMs = nil }
        failureStatus = try container.decodeIfPresent(Int.self, forKey: .failureStatus)
        method = try container.decodeIfPresent(String.self, forKey: .method) ?? "POST"
        serverFailures = try container.decodeIfPresent(Int.self, forKey: .serverFailures) ?? 0
        confirmedId = try container.decodeIfPresent(String.self, forKey: .confirmedId)
        acknowledgedAtEpochMs = try container.decodeIfPresent(Int64.self, forKey: .acknowledgedAtEpochMs)
        failureBody = try container.decodeIfPresent(String.self, forKey: .failureBody)
        notificationId = try container.decodeIfPresent(String.self, forKey: .notificationId)
        sourceDocumentId = try container.decodeIfPresent(String.self, forKey: .sourceDocumentId)
        takenNow = try container.decodeIfPresent(Bool.self, forKey: .takenNow) ?? false
        timePutRight = try container.decodeIfPresent(String.self, forKey: .timePutRight)
        capturedMonoMs = try container.decodeIfPresent(Int64.self, forKey: .capturedMonoMs)
        dayStartMs = try container.decodeIfPresent(Int64.self, forKey: .dayStartMs)
    }
}
