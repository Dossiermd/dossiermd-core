import Foundation

// Port of android ui/WorkoutDraft.kt — device-local workout-logger persistence (the Android
// DataStore pattern, atomic protected file here with legacy UserDefaults read): the in-progress **workout draft** (so a live session
// survives being backgrounded / killed and can be resumed — twin of web localStorage
// `dm.workout.draft`) and the **exercise-picker favourites** (twin of web `dm.exercise.favs`).
// Both are app-private device state, never synced; the draft is cleared on successful save, on
// an explicit discard, and whenever the session ends (see `LocalPHI`).
//
// Parity note: Android's `PendingTrackStore` (the finished-but-unsaved GPS track stash) is NOT
// ported — iOS has no on-device GPS recorder (import + viewer only, like web; recorded parity
// exception).

/// One set's editor state, serialised exactly as typed (display-unit strings, not kg).
struct WorkoutDraftSet: Codable, Hashable {
    var setType: String = "working"
    var completed: Bool = false
    var weight: String = ""
    var reps: String = ""
    var distanceKm: String = ""
    var duration: String = ""
    var rpe: String = ""
    var rir: String = ""
}

struct WorkoutDraftExercise: Codable, Hashable {
    var catalogItemId: String? = nil
    var name: String
    var measurementType: String = "weight_reps"
    var restSeconds: String = ""
    var supersetGroup: Int? = nil
    var sets: [WorkoutDraftSet] = []
}

/// The whole in-progress editor, incl. startedAt + member.
struct WorkoutDraftData: Codable, Hashable {
    var familyId: String
    var memberId: String
    var day: String
    var live: Bool = false
    var startedAtMs: Int64 = 0
    var finishedAtMs: Int64? = nil
    var title: String = ""
    var activity: String = "strength_training"
    var notes: String = ""
    var studio: String = ""
    var instructor: String = ""
    var durationInput: String = ""
    var exercises: [WorkoutDraftExercise] = []
    var submissionKey: String? = nil
    var submissionBody: String? = nil
    var ownerUserId: String? = nil
}

enum WorkoutDraftStore {
    private static let lock = NSRecursiveLock()
    // Not private: `LocalPHI` below enrols this key, so the registry and the store can't drift.
    static let key = "dm.workout.draft" // same key the web twin uses in localStorage

    static func toJson(_ draft: WorkoutDraftData) -> String? {
        // Deterministic output — the editor keys its debounced persist task on this string,
        // so identical drafts must serialise identically.
        let enc = JSONEncoder()
        enc.outputFormatting = [.sortedKeys]
        return (try? enc.encode(draft)).flatMap { String(data: $0, encoding: .utf8) }
    }

    private static var file: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("workout-draft.json")
    }

    /// Atomic completion is required before handing the retry key/body to the encrypted queue.
    static func save(_ json: String, generation: UInt64) throws {
        try LocalPHI.withGeneration(generation) {
            lock.lock(); defer { lock.unlock() }
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data(json.utf8).write(to: file, options: [.atomic, .completeFileProtection])
            var protected = file
            var values = URLResourceValues(); values.isExcludedFromBackup = true
            try protected.setResourceValues(values)
            UserDefaults.standard.removeObject(forKey: key)
        }
    }

    static var isStored: Bool { FileManager.default.fileExists(atPath: file.path) }

    static func load() -> WorkoutDraftData? {
        lock.lock(); defer { lock.unlock() }
        let data = (try? Data(contentsOf: file)) ?? UserDefaults.standard.string(forKey: key)?.data(using: .utf8)
        return data.flatMap { try? JSONDecoder().decode(WorkoutDraftData.self, from: $0) }
    }

    static func clear() {
        lock.lock(); defer { lock.unlock() }
        try? FileManager.default.removeItem(at: file)
        UserDefaults.standard.removeObject(forKey: key)
    }

    /// A session expired: move the draft into the vault with the unsent queue. With no draft now, a copy
    /// already there stays: it may be this one, moved by a hold that was cut short. Another workout kept
    /// there is never replaced. A move keeps the file's protection and, unlike a read, works while the
    /// device is locked; that is why it is not sealed with the vault key.
    /// TWIN: Android keeps it as a vault dataset (`VaultDatasets.WORKOUT_DRAFT`).
    /// False when there is a draft and it could not be moved.
    @discardableResult static func keep(at kept: URL) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard FileManager.default.fileExists(atPath: file.path) else { return true }
        if FileManager.default.fileExists(atPath: kept.path) {
            guard let old = submissionKey(at: kept), old == submissionKey(at: file) else { return false }
            return (try? FileManager.default.replaceItemAt(kept, withItemAt: file)) != nil
        }
        try? FileManager.default.createDirectory(at: kept.deletingLastPathComponent(), withIntermediateDirectories: true)
        return (try? FileManager.default.moveItem(at: file, to: kept)) != nil
    }

    private static func submissionKey(at url: URL) -> String? {
        (try? Data(contentsOf: url)).flatMap { try? JSONDecoder().decode(WorkoutDraftData.self, from: $0) }?.submissionKey
    }

    /// The same user signed back in: put the kept draft back, never over a newer one. A move that
    /// fails leaves it where it is, for the next start of the app. A later version of the same workout
    /// means it was back already.
    static func restore(from kept: URL) {
        lock.lock(); defer { lock.unlock() }
        guard FileManager.default.fileExists(atPath: kept.path) else { return }
        if FileManager.default.fileExists(atPath: file.path) {
            if let old = submissionKey(at: kept), old == submissionKey(at: file) { try? FileManager.default.removeItem(at: kept) }
            return
        }
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? FileManager.default.moveItem(at: kept, to: file)
    }

    static func clearCapture(_ submissionKey: String) {
        lock.lock(); defer { lock.unlock() }
        if load()?.submissionKey == submissionKey { clear() }
    }
}

/// A favourited exercise — enough to add it to a workout without a catalog round-trip.
struct FavouriteExercise: Codable, Hashable {
    var name: String
    var measurementType: String = "weight_reps"
    var catalogItemId: String? = nil
}

enum ExerciseFavourites {
    private static let key = "dm.exercise.favs" // same key as the web twin

    static func load() -> [FavouriteExercise] {
        UserDefaults.standard.string(forKey: key)
            .flatMap { $0.data(using: .utf8) }
            .flatMap { try? JSONDecoder().decode([FavouriteExercise].self, from: $0) } ?? []
    }

    /// Star/unstar by name (case-insensitive) — returns the new list.
    static func toggle(_ fav: FavouriteExercise) -> [FavouriteExercise] {
        let current = load()
        let next: [FavouriteExercise]
        if current.contains(where: { $0.name.lowercased() == fav.name.lowercased() }) {
            next = current.filter { $0.name.lowercased() != fav.name.lowercased() }
        } else {
            next = current + [fav]
        }
        if let data = try? JSONEncoder().encode(next), let json = String(data: data, encoding: .utf8) {
            UserDefaults.standard.set(json, forKey: key)
        }
        return next
    }
}
