import CryptoKit
import Foundation

extension Notification.Name {
    static let recordExplanationAuthorizationChanged = Notification.Name("recordExplanationAuthorizationChanged")
    static let hubAuthorizationChanged = Notification.Name("hubAuthorizationChanged")
}

// Port of data/offline/OfflineVault.kt.

// TWIN: Android HubAccessState. Local vault metadata, never an API DTO or clinical payload.
struct HubAccessState: Codable {
    let epoch: String
    var denied: Int?
    var authorized: Set<String>
}

/// What `OfflineVault.open` found. TWIN: Android `SavedFile`.
enum SavedFile: Equatable {
    case absent
    case opened(String)
    /// `damaged`: no later read can succeed, so the person may be offered to discard it.
    case cannotOpen(damaged: Bool)
}

/// "Sign in again" could not keep a workout; the session is still open, with it in place.
/// TWIN: Android `UnsentWorkNotKeptException`.
struct UnsentWorkNotKeptError: Error {}

/// Dataset names the vault snapshots — one encrypted file each.
/// Shared by the refresher ([VaultSync]) and the read fallback ([OfflineFallbackApi]); the
/// name is part of each blob's AAD, so renaming one orphans (safely) its old file.
enum VaultDatasets {
    static let ME = "me"
    static let FEATURE_FLAGS = "feature_flags_v2"
    static let MEMBERS = "members"
    static let RECORDS = "records"
    static let SUPPLEMENTS = "supplements"
    static let SUPPLEMENT_INTAKES = "supplement_intakes"
    static let MEASUREMENTS = "measurements"
    static let EVENTS = "events"
    static let DOSES = "doses"
    static let SLEEP_ENTRIES = "sleep_entries"
    static let NOTIFICATIONS = "notifications"
    static let FOOD_ENTRIES = "food_entries"
    static let CARE_PROVIDERS = "care_providers"
    static let RECORD_EXPLANATIONS = "record_explanations"
    /// Which of these copies left private entries out (`PrivateOmitted`).
    static let PRIVATE_OMITTED = "private_omitted"
    /// Whom no saved copy may show (`RefusedPeople`).
    static let REFUSED_PEOPLE = "refused_people"
    static let CONDITION_PACK_CATALOG = "condition_pack_catalog"

    /// The copies that hold people or what is recorded about them, by name and by name prefix.
    /// TWIN: Android VaultDatasets.OF_PEOPLE.
    static let OF_PEOPLE: Set<String> = [
        MEMBERS, RECORDS, SUPPLEMENTS, SUPPLEMENT_INTAKES, MEASUREMENTS, EVENTS, DOSES, SLEEP_ENTRIES, NOTIFICATIONS,
        FOOD_ENTRIES, CARE_PROVIDERS,
    ]
    static let OF_PEOPLE_PREFIXES = ["hub_list_", "hub_layout_", "hub_data_", SUMMARY_SNAPSHOT_PREFIX]

    // DIY hubs: one file per person's list / per layout / per hub and preset window. Distinct
    // prefixes so no id can make one name collide with another; ids pass through `safeSegment`
    // because the dataset name is also the file name. TWIN: android VaultDatasets.hub*.
    static func hubList(_ memberId: String) -> String { "hub_list_" + safeSegment(memberId) }
    static func hubLayout(_ hubId: String) -> String { "hub_layout_" + safeSegment(hubId) }
    static func hubData(_ hubId: String, _ windowKey: String) -> String { "hub_data_" + safeSegment(hubId) + "_" + safeSegment(windowKey) }
    // TWIN: Android VaultDatasets.hubAccess — encrypted, per-reader/family/person quarantine.
    static func hubAccess(_ memberId: String) -> String { "hub_access_" + safeSegment(memberId) }

    // Unsaved journal words for one person and day; the login is the vault's directory. Written only
    // on this device, never fetched. TWIN: Android VaultDatasets.journalDraft ↔ web `draftKey`.
    static func journalDraft(_ memberId: String, _ day: String) -> String { "journal_draft_" + safeSegment(memberId) + "_" + safeSegment(day) }
}

/// Ids are server-issued UUIDs, but never trust them as path segments — anything outside
/// the safe set is replaced so a hostile value can't traverse out of the vault dir.
func safeSegment(_ s: String) -> String {
    String(s.map { c in
        (c.isLetter || c.isNumber || c == "-" || c == "_" || c == ".") ? c : "_"
    })
}

/// The encrypted on-device snapshot: one AES-GCM file per dataset
/// under `<baseDir>/<userId>/<familyId>/<dataset>.bin`, sealed via [VaultCodec] with the
/// dataset's AAD, plus a per-family `manifest.json` recording each dataset's `synced_at`
/// (epoch millis — timestamps only, no health data, so it stays plaintext like Tier-0).
///
/// The vault holds exactly what the server already serves the signed-in app over TLS,
/// re-encrypted at rest under the device key — never tokens or the family DEK. Writes are
/// atomic (temp + rename) so a failed refresh leaves the previous snapshot untouched, and the
/// base dir is flagged `isExcludedFromBackup` (the portable archive
/// / encrypted backup are the sanctioned export paths, not an OS backup of a cache).
/// [baseDir] and [key] are injected so tests run with a temp dir + software key (no
/// Keychain) — the [PinLock] testability pattern.
final class OfflineVault: @unchecked Sendable {
    let baseDir: URL
    let key: () -> SymmetricKey?
    private let retryClock: RetryClock

    private static let MANIFEST = "manifest.json"
    private static let ACTIVE = "active.json"
    // A signed-out user's data kept for their own next sign-in: ids
    // only, like [ACTIVE]. TWIN: android data/offline/OfflineVault.kt `HELD`.
    private static let HELD = "held.json"

    // Two locks, always taken in this order, never the reverse: [lock] → [queuesLock] → a queue's
    // own lock (Android: this object's monitor → queueMembership → the queue's monitor).
    //
    // [lock] is the publication lock. A snapshot [write] holds it from its scope check to its last
    // byte and [publishForQueue] across its whole write; [setActiveScope], [wipeAll] and [wipe]
    // take it too, so a wipe or a scope change waits for a write already sealing instead of being
    // undone by it. It also guards the manifest read-modify-write.
    private let lock = NSRecursiveLock()

    // [queuesLock] guards the queue map and the scope cache: the two things the main thread reads
    // (`DossierMDRepository.offlineQueue()` is [activeScope] + [queue], called by the workout
    // editor and the offline workout rows). It is held for a lookup, never across a snapshot write
    // or a read. When both shared [lock], those callers waited behind every whole publish. A wipe
    // still holds it from invalidating the queues to deleting their files: an instance minted in
    // between would read the pre-wipe queue, be dropped from [queues] still valid, and write it
    // back after the wipe.
    private let queuesLock = NSLock()

    /// Told (userId, familyId) whenever that family's saved measurement summaries are
    /// retired, so state derived from them retires too (the repository wires the widget). It must
    /// only schedule work: the retiring caller may hold [lock]. Set once at repository setup.
    /// TWIN: Android OfflineVault.onSummariesRetired.
    var onSummariesRetired: ((_ userId: String, _ familyId: String) -> Void)?

    // In-memory cache of the active (userId, familyId) marker; the hot read-fallback path
    // consults it on every offline read.
    private var scopeCache: (user: String, family: String)?

    // One shared queue instance per user so concurrent enqueue/replay see one locked in-memory list
    // guarded by one shared queue lock (two instances over the same file could lose updates).
    private var queues: [String: OfflineQueue] = [:]

    /// Whom DossierMD refused to show, and so no saved copy may.
    private(set) var refusedPeople: RefusedPeople!

    init(baseDir: URL, key: @escaping () -> SymmetricKey?, retryClock: RetryClock = .system) {
        self.retryClock = retryClock
        self.baseDir = baseDir
        self.key = key
        refusedPeople = RefusedPeople(self)
    }

    private func userDir(_ userId: String) -> URL {
        baseDir.appendingPathComponent(safeSegment(userId), isDirectory: true)
    }

    private func familyDir(_ userId: String, _ familyId: String) -> URL {
        userDir(userId).appendingPathComponent(safeSegment(familyId), isDirectory: true)
    }

    /// Create [dir] (with intermediates) and keep the whole vault out of iCloud/iTunes
    /// backups — an OS backup of the ciphertext is useless (the key never leaves the
    /// Keychain) but shouldn't exist at all.
    private func ensureDir(_ dir: URL) {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        var base = baseDir
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? base.setResourceValues(values)
    }

    /// Atomic replace: Foundation's `.atomic` write is exactly the Android temp-file +
    /// rename-over dance, done by the OS. Returns whether the bytes reached disk (Android's throws):
    /// a full or unwritable disk must not read as a written dataset.
    ///
    /// A sealed dataset is written with complete file protection ([sealedDataset]): unreadable
    /// while the device is locked, on top of its Keychain-key seal. The markers and the manifest
    /// (ids and sync times, no health data) keep the default class, because [hold] and the
    /// cold-start scope read them in the background, and an unreadable marker read as "no active
    /// account" would wipe a snapshot that is meant to be kept. A locked device therefore reads
    /// no dataset (the offline copy shows nothing) and a sweep that runs then writes none.
    @discardableResult
    private func atomicWrite(_ target: URL, _ bytes: Data, sealedDataset: Bool = false) -> Bool {
        ensureDir(target.deletingLastPathComponent())
        let options: Data.WritingOptions = sealedDataset ? [.atomic, .completeFileProtection] : .atomic
        return (try? bytes.write(to: target, options: options)) != nil
    }

    /// Seal + store one dataset's JSON and stamp its `synced_at` in the manifest. Returns false,
    /// before the key is even asked for, unless ([userId], [familyId]) is the active scope: a
    /// sweep response that lands after a wipe must not re-create a dataset file, nor mint the fresh
    /// Keychain key ([VaultKey.get]) it would need to seal one, for an account that has signed out
    /// (or behind the duress decoy, which must hold no snapshot at all). The check and the write
    /// are one step under [lock], which [wipeAll] also takes, so a wipe cannot land in between.
    /// Also false when the blob or its manifest stamp did not reach disk: the sweep counts only
    /// datasets this reports written, and the repository's throttle reads that count.
    @discardableResult
    func write(_ userId: String, _ familyId: String, _ dataset: String, _ json: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard dataset == VaultDatasets.FOOD_ENTRIES else { return store(userId, familyId, dataset, json) }
        guard let scope = activeScope(), scope.user == userId, scope.family == familyId else { return false }
        // The later copy already stored is the better answer, so this one counts as written.
        guard let merged = foodToStore(userId, familyId, json) else { return true }
        return store(userId, familyId, dataset, merged)
    }

    @discardableResult
    private func store(_ userId: String, _ familyId: String, _ dataset: String, _ json: String,
                       syncedAt: Int64 = Int64(Date().timeIntervalSince1970 * 1000)) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard let scope = activeScope(), scope.user == userId, scope.family == familyId,
              let key = key() else { return false }
        let blob = VaultCodec.seal(key, Data(json.utf8), VaultCodec.aad(userId, familyId, dataset))
        let dir = familyDir(userId, familyId)
        guard atomicWrite(dir.appendingPathComponent("\(dataset).bin"), blob, sealedDataset: true) else { return false }
        let manifestFile = dir.appendingPathComponent(Self.MANIFEST)
        var manifest = (try? Data(contentsOf: manifestFile))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        manifest[dataset] = syncedAt
        guard let data = try? JSONSerialization.data(withJSONObject: manifest) else { return false }
        return atomicWrite(manifestFile, data)
    }

    /// What a food answer becomes beside the stored copy. A sweep and a top-up can be on the wire
    /// together and the older answer can land last: nil, the later copy stays. An answer sent before an
    /// edit was confirmed takes the edit. A stored time ahead of the clock (the clock was moved back)
    /// proves nothing. TWIN: Android OfflineVault.foodToStore.
    private func foodToStore(_ userId: String, _ familyId: String, _ json: String) -> String? {
        guard let mine = foodSnapshot(json),
              let saved = read(userId, familyId, VaultDatasets.FOOD_ENTRIES)?.json,
              let stored = foodSnapshot(saved) else { return json }
        let now = Int64(Date().timeIntervalSince1970 * 1000)
        if stored.fetched_at > mine.fetched_at && stored.fetched_at <= now { return nil }
        let since = (stored.edits ?? []).filter { $0.at > mine.fetched_at && $0.at <= now }
        guard !since.isEmpty, let merged = try? JSONEncoder().encode(since.reduce(mine) { $0.with($1) }) else { return json }
        return String(decoding: merged, as: UTF8.self)
    }

    /// Applies a change DossierMD has confirmed to the stored food diary, so it holds even if the
    /// next refresh never lands. TWIN: Android OfflineVault.editFood.
    func editFood(_ userId: String, _ familyId: String, _ edit: FoodEdit) {
        lock.lock()
        defer { lock.unlock() }
        guard let scope = activeScope(), scope.user == userId, scope.family == familyId,
              let saved = read(userId, familyId, VaultDatasets.FOOD_ENTRIES), let stored = foodSnapshot(saved.json),
              let next = try? JSONEncoder().encode(stored.with(edit)) else { return }
        // Nothing was read again, so the copy keeps the time it was last synced.
        store(userId, familyId, VaultDatasets.FOOD_ENTRIES, String(decoding: next, as: UTF8.self), syncedAt: saved.syncedAt)
    }

    private var editCounts: [String: Int64] = [:]

    /// Moves with every change made here to the rows of `dataset`. A list asked for before that may
    /// hold the old row, so it is not stored. TWIN: Android OfflineVault.edits.
    func edits(_ dataset: String) -> Int64 { lock.lock(); defer { lock.unlock() }; return editCounts[dataset] ?? 0 }

    /// Something here changed `dataset`, and the answer did not say which rows.
    func noteEdit(_ dataset: String) { lock.lock(); defer { lock.unlock() }; editCounts[dataset, default: 0] += 1 }

    /// Puts a care contact, record or medication DossierMD has confirmed in the stored list, or takes it
    /// out (`row` nil), so the old one is gone even if the next refresh never lands. A list that can't be
    /// written is deleted. TWIN: Android OfflineVault.editRows.
    func editRows<Row: Encodable>(_ userId: String, _ familyId: String, _ dataset: String, _ id: String, _ row: Row?) {
        lock.lock()
        defer { lock.unlock() }
        guard let scope = activeScope(), scope.user == userId, scope.family == familyId else { return }
        editCounts[dataset, default: 0] += 1
        guard let saved = read(userId, familyId, dataset) else { return }
        guard let next = try? Self.edited(saved.json, dataset, id, row),
              store(userId, familyId, dataset, next, syncedAt: saved.syncedAt) else {
            return remove(userId, familyId, dataset)
        }
    }

    private static func edited<Row: Encodable>(_ json: String, _ dataset: String, _ id: String, _ row: Row?) throws -> String {
        let copy = try JSONSerialization.jsonObject(with: Data(json.utf8))
        var whole = copy as? [String: Any]
        guard var rows = (dataset == VaultDatasets.RECORDS ? whole?["rows"] : copy) as? [[String: Any]] else { throw CocoaError(.coderReadCorrupt) }
        rows.removeAll { $0["id"] as? String == id }
        if let row, let added = try JSONSerialization.jsonObject(with: JSONEncoder().encode(row)) as? [String: Any] { rows.append(added) }
        whole?["rows"] = rows
        return String(decoding: try JSONSerialization.data(withJSONObject: whole ?? rows), as: UTF8.self)
    }

    /// The datasets of one (user, family) whose name starts with [prefix], with their `synced_at`
    /// stamps, oldest first and tied by name — the deterministic eviction order for a capped family
    /// of entries (measurement summaries). Names and stamps only; nothing is decrypted.
    /// TWIN: Android OfflineVault.datasetsWithPrefix.
    func datasets(withPrefix prefix: String, _ userId: String, _ familyId: String) -> [(name: String, syncedAt: Int64)] {
        lock.lock(); defer { lock.unlock() }
        let dir = familyDir(userId, familyId)
        let manifest = (try? Data(contentsOf: dir.appendingPathComponent(Self.MANIFEST)))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        return manifest.compactMap { name, stamp -> (name: String, syncedAt: Int64)? in
            guard name.hasPrefix(prefix),
                  FileManager.default.fileExists(atPath: dir.appendingPathComponent("\(name).bin").path) else { return nil }
            return (name, (stamp as? NSNumber)?.int64Value ?? 0)
        }.sorted { $0.syncedAt != $1.syncedAt ? $0.syncedAt < $1.syncedAt : $0.name < $1.name }
    }

    /// The dataset files on disk whose name starts with `prefix`. Read from the directory, not the
    /// manifest: a file whose stamp was lost is still there. TWIN: Android OfflineVault.datasetFiles.
    func datasetFiles(withPrefix prefix: String, _ userId: String, _ familyId: String) -> [String] {
        ((try? FileManager.default.contentsOfDirectory(atPath: familyDir(userId, familyId).path)) ?? [])
            .filter { $0.hasPrefix(prefix) && $0.hasSuffix(".bin") }.map { String($0.dropLast(4)) }
    }

    /// What opening one dataset found, for data that exists only on this device: a file that cannot be
    /// opened is never "nothing there" (`read` says nil for both). Damaged only when it fails its check
    /// under the vault key; a locked phone, or a Keychain that did not answer, is not damage.
    /// TWIN: Android OfflineVault.open.
    func open(_ userId: String, _ familyId: String, _ dataset: String) -> SavedFile {
        guard hasSnapshot(userId, familyId, dataset) else { return .absent }
        let file = familyDir(userId, familyId).appendingPathComponent("\(dataset).bin")
        guard let blob = try? Data(contentsOf: file), let key = key() else { return .cannotOpen(damaged: false) }
        guard let plain = VaultCodec.open(key, blob, VaultCodec.aad(userId, familyId, dataset)) else {
            return .cannotOpen(damaged: !VaultCodec.isNewer(blob))
        }
        return .opened(String(decoding: plain, as: UTF8.self))
    }

    // One counter per (user, family), moved whenever that family's saved summaries are
    // retired. A summary fetch captures it BEFORE its request; a save whose captured value has moved
    // was answered before the change and must not be written. In memory: an in-flight fetch never
    // outlives the process. Guarded by [queuesLock], like the scope cache: a capture editor reads it on the main thread, so it never waits behind a publish. TWIN: Android OfflineVault.summaryEpochs.
    private var summaryEpochs: [String: Int64] = [:]

    private func summaryEpochKey(_ userId: String, _ familyId: String) -> String { "\(userId)\u{1F}\(familyId)" }

    /// The current summary epoch of (user, family). TWIN: Android OfflineVault.summaryEpoch.
    func summaryEpoch(_ userId: String, _ familyId: String) -> Int64 {
        queuesLock.lock(); defer { queuesLock.unlock() }
        return summaryEpochs[summaryEpochKey(userId, familyId)] ?? 0
    }

    /// Move the summary epoch on; only `MeasurementSummaryVault.invalidate` calls this.
    func bumpSummaryEpoch(_ userId: String, _ familyId: String) {
        queuesLock.lock(); defer { queuesLock.unlock() }
        summaryEpochs[summaryEpochKey(userId, familyId), default: 0] += 1
    }

    /// Run [body] under the publication lock, so an epoch check and the writes it guards are one
    /// step against a concurrent invalidation (the Android twin uses the vault monitor).
    func withSummaryLock<T>(_ body: () -> T) -> T {
        lock.lock(); defer { lock.unlock() }
        return body()
    }

    /// Delete one dataset's file and its `synced_at` stamp. TWIN: Android OfflineVault.remove.
    func remove(_ userId: String, _ familyId: String, _ dataset: String) {
        lock.lock(); defer { lock.unlock() }
        let dir = familyDir(userId, familyId)
        try? FileManager.default.removeItem(at: dir.appendingPathComponent("\(dataset).bin"))
        let manifestFile = dir.appendingPathComponent(Self.MANIFEST)
        guard var manifest = (try? Data(contentsOf: manifestFile))
            .flatMap({ try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }),
              manifest[dataset] != nil else { return }
        manifest.removeValue(forKey: dataset)
        if let data = try? JSONSerialization.data(withJSONObject: manifest) { atomicWrite(manifestFile, data) }
    }

    // TWIN: Android OfflineVault.hasActiveSnapshot; unreadable authorization state fails closed.
    func hasActiveSnapshot(_ dataset: String) -> Bool {
        guard let scope = activeScope() else { return false }
        return hasSnapshot(scope.user, scope.family, dataset)
    }

    /// Whether a [dataset] file is on disk for exactly this (user, family). When it is and [read]
    /// answers nil, the saved copy cannot be opened (`SavedCopyUnreadableError`), never "nothing saved".
    func hasSnapshot(_ userId: String, _ familyId: String, _ dataset: String) -> Bool {
        FileManager.default.fileExists(atPath: familyDir(userId, familyId).appendingPathComponent("\(dataset).bin").path)
    }

    /// The stored JSON + its `synced_at` (epoch ms), or nil when absent/unopenable —
    /// a blob that fails its AAD/auth check reads as "no snapshot", never as garbage.
    /// The blob is loaded BEFORE the key is asked for, as on Android: a read racing a wipe finds
    /// nothing to open and must not mint a fresh Keychain key ([VaultKey.get]) for a signed-out
    /// install, or behind the duress decoy.
    func read(_ userId: String, _ familyId: String, _ dataset: String) -> (json: String, syncedAt: Int64)? {
        let dir = familyDir(userId, familyId)
        let file = dir.appendingPathComponent("\(dataset).bin")
        guard let blob = try? Data(contentsOf: file),
              let key = key(),
              let plain = VaultCodec.open(key, blob, VaultCodec.aad(userId, familyId, dataset)),
              let json = String(data: plain, encoding: .utf8) else { return nil }
        lock.lock()
        let stamped = (try? Data(contentsOf: dir.appendingPathComponent(Self.MANIFEST)))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            .flatMap { ($0[dataset] as? NSNumber)?.int64Value }
        lock.unlock()
        let syncedAt: Int64
        if let stamped, stamped > 0 {
            syncedAt = stamped
        } else {
            let modified = (try? FileManager.default.attributesOfItem(atPath: file.path)[.modificationDate]) as? Date
            syncedAt = Int64((modified?.timeIntervalSince1970 ?? 0) * 1000)
        }
        return (json, syncedAt)
    }

    /// The user's durable offline write queue (one shared instance per user). Cheap enough for the
    /// main thread: it waits only on a wipe or scope change in progress, never on a snapshot
    /// write, a read or a [publishForQueue] publish.
    func queue(_ userId: String) -> OfflineQueue {
        queuesLock.lock()
        defer { queuesLock.unlock() }
        if let existing = queues[userId] { return existing }
        let created = OfflineQueue(baseDir: baseDir, key: key, userId: userId, retryClock: retryClock)
        queues[userId] = created
        return created
    }

    /// Replay publication shares the scope/wipe lock; a delayed old queue cannot recreate files.
    func publishForQueue(_ queue: OfflineQueue, _ userId: String, _ familyId: String, _ write: () -> Void) -> Bool {
        lock.lock(); defer { lock.unlock() }
        queuesLock.lock()
        let owned = queues[userId] === queue
        queuesLock.unlock()
        guard owned, activeScope()?.user == userId, activeScope()?.family == familyId else { return false }
        write()
        return true
    }

    // --- active scope -------------------------------------------------------------------
    // A tiny plaintext pointer to WHICH (user, family) the vault snapshots — ids only, no
    // health data (the same ids ride the JWT payload in TokenStore). It lets an offline cold
    // start find the snapshot before /me is reachable; the AAD still binds every blob.

    /// A change of scope keeps the rest of the snapshot and the user's unsent queue on disk (the
    /// queue is per user, so a same-user family switch loses nothing; see [hold]), but saved
    /// record explanations never outlive their scope: [retireExplanations].
    func setActiveScope(_ userId: String, _ familyId: String) {
        lock.lock()
        defer { lock.unlock() }
        // Read before [queuesLock] is taken: a cache miss fills it under [lock] → [queuesLock].
        let previous = activeScope()
        if previous?.user != userId || previous?.family != familyId { retireExplanations() }
        queuesLock.lock()
        if scopeCache?.user != userId || scopeCache?.family != familyId {
            queues.values.forEach { $0.invalidate() }
            queues.removeAll()
        }
        scopeCache = (userId, familyId)
        queuesLock.unlock()
        // Still under [lock]: a wipe landing between the cache fill and this write would be
        // followed by a marker pointing the next cold start back at the account it wiped.
        if let data = try? JSONSerialization.data(withJSONObject: ["user": userId, "family": familyId]) {
            atomicWrite(baseDir.appendingPathComponent(Self.ACTIVE), data)
        }
    }

    func activeScope() -> (user: String, family: String)? {
        if let cached = cachedScope() { return cached }
        // A miss (cold start, or nothing recorded) reads the marker under [lock], so a wipe or a
        // scope change cannot land between this read and the cache fill and be undone by it: a
        // wiped scope put back in the cache would let the next [write] through.
        lock.lock()
        defer { lock.unlock() }
        if let cached = cachedScope() { return cached }
        let parsed: (String, String)? = (try? Data(contentsOf: baseDir.appendingPathComponent(Self.ACTIVE)))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            .flatMap { json in
                guard let user = json["user"] as? String, let family = json["family"] as? String else {
                    return nil
                }
                return (user, family)
            }
        queuesLock.lock()
        scopeCache = parsed
        queuesLock.unlock()
        return parsed
    }

    private func cachedScope() -> (user: String, family: String)? {
        queuesLock.lock()
        defer { queuesLock.unlock() }
        return scopeCache
    }

    // --- held ----------------------------------------------------------------------
    // A session DossierMD refused as `refresh_expired` keeps its snapshot and unsent queue for the
    // SAME user's next sign-in. Held data sits on disk under its user's directory with no active
    // marker, so nothing serves a read from it, replays it or sweeps it until [release].
    // TWIN: android data/offline/OfflineVault.kt `hold`/`heldUser`/`release` — same names, same rules.

    /// Told where to keep what this phone holds unsaved outside the vault. The sign-out that follows a
    /// hold wipes it, so it is kept here with the unsent queue. Called under [lock]: it must take no
    /// lock of the repository's or the token store's. TWIN: Android OfflineVault.unsentWork.
    /// False when there was a draft and it could not be kept.
    var keepUnsentWork: ((URL) -> Bool)?
    /// Whether there is any, for a hold with no person to keep it for.
    var hasUnsentWork: (() -> Bool)?
    /// Puts it back when the session stays open after all.
    var returnUnsentWork: ((URL) -> Void)?
    /// Something unsaved could not be kept by the last hold: the sign-in form must not say it was.
    private(set) var unsentWorkLost = false

    /// The person's, whichever family they open next: beside their queue.
    private func unsentWorkFile(_ userId: String) -> URL {
        userDir(userId).appendingPathComponent("workout-draft.json")
    }

    /// ``keepUnsentWork``, then `end`. When either fails the session stays open with its work where it
    /// was. `leaveUnkept` goes on without a draft that cannot be kept: the person was told.
    /// TWIN: Android `keepingUnsentWork`.
    private func keepingUnsentWork(_ userId: String, _ leaveUnkept: Bool, _ end: () throws -> Void) throws {
        let kept = unsentWorkFile(userId)
        guard keepUnsentWork?(kept) ?? true || leaveUnkept else { throw UnsentWorkNotKeptError() }
        unsentWorkLost = false
        do { try end() } catch {
            returnUnsentWork?(kept)
            throw error
        }
    }

    /// Where this user's unsaved work is kept, or nil when the active vault is not theirs.
    func unsentWork(of userId: String) -> URL? {
        activeScope().flatMap { $0.user == userId ? unsentWorkFile($0.user) : nil }
    }

    /// Hold the active user's snapshot + queue for their next sign-in. With no active scope there is
    /// nothing to hold: an existing hold is kept, and anything else is wiped as before; so is a hold
    /// whose marker cannot be written. The Keychain key ([VaultKey]) is kept, or the held files could
    /// never be opened again.
    func hold() {
        lock.lock()
        defer { lock.unlock() }
        guard let scope = activeScope() else {
            // Held already, by a hold cut short before the sign-out: work typed since is kept too.
            if let held = held() {
                unsentWorkLost = !(keepUnsentWork?(unsentWorkFile(held.user)) ?? true)
            } else { wipeAll() }
            return
        }
        // A held vault serves nothing. Saved explanations are a server cache, not the entries being
        // held, so they go now rather than at [release].
        retireExplanations()
        queuesLock.lock()
        queues.values.forEach { $0.invalidate() }
        queues.removeAll()
        queuesLock.unlock()
        // The marker first, then the pointer: a crash between the two leaves the data claimable.
        // A marker that did not reach disk (a full disk) holds nothing: the data would sit under no
        // marker at all, and left active it would open offline for whoever signs in next. Wiped, as
        // every refusal used to be.
        guard let data = try? JSONSerialization.data(withJSONObject: ["user": scope.user, "family": scope.family]),
              atomicWrite(baseDir.appendingPathComponent(Self.HELD), data)
        else {
            wipeAll()
            return
        }
        unsentWorkLost = !(keepUnsentWork?(unsentWorkFile(scope.user)) ?? true)
        try? FileManager.default.removeItem(at: baseDir.appendingPathComponent(Self.ACTIVE))
        queuesLock.lock()
        scopeCache = nil
        queuesLock.unlock()
    }

    var beforeRetentionMarkerWrite: () throws -> Void = {}
    var beforeRetentionActiveRemoval: () throws -> Void = {}

    // TWIN: Android retainForReauthentication. hold() retains its existing destructive policy.
    func retainForReauthentication(expected: ScopeStamp, leaveUnkept: Bool = false) throws -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard expected == scopeStamp() else { return false }
        func marker(_ name: String) throws -> [String: String]? {
            let data: Data
            do { data = try Data(contentsOf: baseDir.appendingPathComponent(name)) }
            catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileReadNoSuchFileError { return nil }
            catch { throw CredentialStorageError() }
            guard let value = try? JSONSerialization.jsonObject(with: data) as? [String: String],
                  let user = value["user"], !user.isEmpty, let family = value["family"], !family.isEmpty else {
                throw CredentialStorageError()
            }
            return ["user": user, "family": family]
        }
        let active = try marker(Self.ACTIVE), held = try marker(Self.HELD)
        guard active?["user"] == expected.user, active?["family"] == expected.family else { return false }
        guard let active else {
            if let user = held?["user"] {
                try keepingUnsentWork(user, leaveUnkept) {}
                return true
            }
            let children: [URL]
            do { children = try FileManager.default.contentsOfDirectory(at: baseDir, includingPropertiesForKeys: [.isDirectoryKey]) }
            catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileReadNoSuchFileError { children = [] }
            catch { throw CredentialStorageError() }
            if try children.contains(where: { try $0.resourceValues(forKeys: [.isDirectoryKey]).isDirectory == true }) {
                throw CredentialStorageError()
            }
            // No person to keep it for: said first, like work that cannot be kept.
            if !leaveUnkept, hasUnsentWork?() ?? false { throw UnsentWorkNotKeptError() }
            return true
        }
        if let held, held != active { return false }
        try beforeRetentionMarkerWrite()
        let bytes = try JSONSerialization.data(withJSONObject: active)
        guard atomicWrite(baseDir.appendingPathComponent(Self.HELD), bytes) else { throw CredentialStorageError() }
        guard let user = active["user"] else { throw CredentialStorageError() }
        try keepingUnsentWork(user, leaveUnkept) {
            try beforeRetentionActiveRemoval()
            do { try FileManager.default.removeItem(at: baseDir.appendingPathComponent(Self.ACTIVE)) }
            catch { throw CredentialStorageError() }
            guard try marker(Self.ACTIVE) == nil else { throw CredentialStorageError() }
        }
        retireExplanations()
        queuesLock.lock()
        queues.values.forEach { $0.invalidate() }
        queues.removeAll()
        scopeCache = nil
        queuesLock.unlock()
        return true
    }

    func withReservedScope(_ stamp: ScopeStamp, active: () -> Bool, _ operation: () throws -> Void) rethrows -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard stamp == scopeStamp(), active() else { return false }
        try operation()
        return true
    }

    private func held() -> (user: String, family: String)? {
        (try? Data(contentsOf: baseDir.appendingPathComponent(Self.HELD)))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            .flatMap { json in
                guard let user = json["user"] as? String, let family = json["family"] as? String else {
                    return nil
                }
                return (user, family)
            }
    }

    /// Whose data is held, or nil when nothing is.
    func heldUser() -> String? { held()?.user }

    /// [userId] signed back in: make their held data the active scope again. False (and nothing
    /// changed) when nothing is held or it belongs to someone else.
    @discardableResult
    func release(_ userId: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard let held = held(), held.user == userId else { return false }
        setActiveScope(held.user, held.family)
        try? FileManager.default.removeItem(at: baseDir.appendingPathComponent(Self.HELD))
        return true
    }

    // A memory copy closes access before disk publication and revokes mounted sibling views.
    // Keep it across API recreation, including when the denial marker cannot be written.
    private var hubAccessStates: [[String]: HubAccessState] = [:]
    func hubAccessState(_ user: String, _ family: String, _ member: String) -> HubAccessState? {
        lock.lock()
        defer { lock.unlock() }
        return hubAccessStates[[user, family, member]]
    }
    func setHubAccessState(_ user: String, _ family: String, _ member: String, _ state: HubAccessState) {
        lock.lock()
        hubAccessStates[[user, family, member]] = state
        lock.unlock()
        NotificationCenter.default.post(name: .hubAuthorizationChanged, object: self)
    }

    // --- record explanations ------------------------------------------------------------

    // Advanced only through [advanceGeneration], under [lock] AND [queuesLock], like the scope cache.
    private var generation: UInt64 = 0
    struct ScopeStamp: Equatable { let user: String?; let family: String?; let generation: UInt64 }
    /// The scope an explanation read starts under. The reader takes one on the main thread at every
    /// step, so with the scope cached it reads under [queuesLock] alone: it never waits behind a
    /// snapshot write, a queue publish or an explanation envelope being decrypted and parsed under
    /// [lock]. A cold cache fills under [lock], as [activeScope] does. [withScope] compares it under
    /// [lock], where neither half can change.
    func scopeStamp() -> ScopeStamp {
        queuesLock.lock()
        if let scope = scopeCache {
            defer { queuesLock.unlock() }
            return ScopeStamp(user: scope.user, family: scope.family, generation: generation)
        }
        queuesLock.unlock()
        lock.lock(); defer { lock.unlock() }
        let scope = activeScope()
        queuesLock.lock(); defer { queuesLock.unlock() }
        return ScopeStamp(user: scope?.user, family: scope?.family, generation: generation)
    }
    /// Caller holds [lock] and not [queuesLock].
    private func advanceGeneration() {
        queuesLock.lock(); defer { queuesLock.unlock() }
        generation += 1
    }
    /// Several reads and writes as one step.
    func exclusively<T>(_ body: () -> T) -> T {
        lock.lock(); defer { lock.unlock() }
        return body()
    }

    func withScope<T>(_ stamp: ScopeStamp, _ body: () throws -> T) throws -> T {
        lock.lock(); defer { lock.unlock() }
        guard scopeStamp() == stamp else { throw CancellationError() }
        return try body()
    }

    func explanationAuthorizationChanged() { NotificationCenter.default.post(name: .recordExplanationAuthorizationChanged, object: self) }

    /// Saved record explanations never outlive their scope. The rest of the snapshot is kept per
    /// user and family ([setActiveScope], [hold]), so a scope change and a hold drop EVERY saved
    /// explanation file instead, bump [generation] so an explanation read, save or revalidation
    /// already in flight cannot land in the next scope ([withScope]), and revoke copies on screen.
    /// They are a cache of what the server holds, never an unsent entry, so nothing the user wrote
    /// is lost. Caller holds [lock]. TWIN: android data/offline/OfflineVault.kt `retireExplanations()`.
    private func retireExplanations() {
        advanceGeneration()
        explanationAuthorizationChanged()
        let files = FileManager.default
        for user in (try? files.contentsOfDirectory(at: baseDir, includingPropertiesForKeys: nil)) ?? [] {
            for family in (try? files.contentsOfDirectory(at: user, includingPropertiesForKeys: nil)) ?? [] {
                try? files.removeItem(at: family.appendingPathComponent("\(VaultDatasets.RECORD_EXPLANATIONS).bin"))
            }
        }
    }

    // --- wipe ---------------------------------------------------------------------------

    /// Compare AND dispose under the publication lock: a session answer for an older scope
    /// cannot erase a newly published snapshot, queue or device key. The callbacks record cleanup
    /// before the wipe and dispose the key before another scope can publish.
    /// TWIN: Android OfflineVault.kt `wipeIfScope`.
    func wipeIfScope(_ stamp: ScopeStamp, beforeWipe: () -> Void, afterWipe: () -> Void) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard scopeStamp() == stamp else { return false }
        beforeWipe()
        wipeAll()
        afterWipe()
        return true
    }

    /// Destroy every user's snapshot + queue + the active and held markers (logout / duress /
    /// account close / environment switch / a different user signing in). The Keychain key is
    /// deleted separately ([VaultKey]).
    func wipeAll() {
        lock.lock()
        defer { lock.unlock() }
        hubAccessStates = [:]
        refusedPeople.forget()
        advanceGeneration()
        explanationAuthorizationChanged()
        queuesLock.lock()
        queues.values.forEach { $0.invalidate() }
        try? FileManager.default.removeItem(at: baseDir)
        queues.removeAll()
        scopeCache = nil
        queuesLock.unlock()
    }

    /// Destroy one user's snapshot + queue only.
    func wipe(_ userId: String) {
        lock.lock()
        defer { lock.unlock() }
        hubAccessStates = hubAccessStates.filter { $0.key.first != userId }
        refusedPeople.forget(userId)
        advanceGeneration()
        explanationAuthorizationChanged()
        queuesLock.lock()
        queues[userId]?.invalidate()
        try? FileManager.default.removeItem(at: userDir(userId))
        queues.removeValue(forKey: userId)
        let wasActive = scopeCache?.user == userId
        if wasActive { scopeCache = nil }
        queuesLock.unlock()
        if wasActive {
            try? FileManager.default.removeItem(at: baseDir.appendingPathComponent(Self.ACTIVE))
        }
    }
}
