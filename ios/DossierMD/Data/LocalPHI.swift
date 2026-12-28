import Foundation

/// Registry of decrypted device-local content.
/// ADD A KEY / FOLDER HERE whenever a feature persists decrypted content.
/// Twins: Android ui/LocalPhi and web LOCAL_PHI_KEYS / LOCAL_PHI_PREFIXES (web/src/lib/api.ts).
/// `dm.exercise.favs` is excluded: exercise-picker preferences, not recorded health content.
/// Every session end, including duress, sweeps these stores; display preferences stay.
enum LocalPHI {
    static let keys = [WorkoutDraftStore.key]
    private static let lock = NSRecursiveLock()
    private static var revision: UInt64 = 0
    static var generation: UInt64 {
        lock.lock(); defer { lock.unlock() }
        return revision
    }
    private static var documentsRevision: UInt64 = 0
    /// Like `generation`, for `documents` only: it moves at an app lock too.
    static var documentsGeneration: UInt64 {
        lock.lock(); defer { lock.unlock() }
        return documentsRevision
    }

    static var documents: URL {
        FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("docs", isDirectory: true)
    }
    static var exports: URL { temporaryFolder("exports") }
    static var reports: URL { temporaryFolder("reports") }
    static var pickedPhotos: URL { temporaryFolder("picked-photos") }
    static var folders: [URL] { [documents, exports, reports, pickedPhotos] }

    private static func temporaryFolder(_ name: String) -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent(name, isDirectory: true)
    }

    static func clearAll() {
        lock.lock(); defer { lock.unlock() }
        revision &+= 1
        documentsRevision &+= 1
        HubLauncherShortcuts.clear()
        WorkoutDraftStore.clear()
        SharingReceipts.shared.clear()
        EmergencyApprovalSeqs.clear() // not secret, but per login
        JournalShareAgreement.clear() // the same
        GlucoseObserver.clearBuffer() // the backfill re-imports what was pending
        for key in keys { UserDefaults.standard.removeObject(forKey: key) }
        // Every API session is ephemeral; this retires responses and cookies older builds cached on disk.
        URLCache.shared.removeAllCachedResponses()
        HTTPCookieStorage.shared.removeCookies(since: .distantPast)
        // A failure in one directory must never prevent the others being swept.
        folders.forEach(sweep)
        // Older builds wrote report PDFs and picked photos loose in tmp; retire those copies too.
        if let files = try? FileManager.default.contentsOfDirectory(at: FileManager.default.temporaryDirectory,
                                                                   includingPropertiesForKeys: nil) {
            for file in files where file.lastPathComponent.hasPrefix("DossierMD-report-") || file.lastPathComponent.hasPrefix("photo_") {
                try? FileManager.default.removeItem(at: file)
            }
        }
    }

    /// The app locked: the opened originals behind the lock go. A preview reads its own again after the unlock. A
    /// download that finishes later can't write one again. The session and its other content stay.
    static func clearDocuments() {
        lock.lock(); defer { lock.unlock() }
        documentsRevision &+= 1
        sweep(documents)
    }

    private static func sweep(_ folder: URL) {
        let files = try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        for file in files ?? [] { try? FileManager.default.removeItem(at: file) }
    }

    /// Decrypted files are unreadable while the phone is locked.
    static let writeOptions: Data.WritingOptions = [.atomic, .completeFileProtection]

    /// A fetch/photo pick started before teardown must not recreate plaintext after the sweep.
    static func write(_ bytes: Data, to file: URL, generation expected: UInt64) throws {
        try withGeneration(expected) { try write(bytes, to: file) }
    }

    fileprivate static func writeDocument(_ bytes: Data, to file: URL, generation expected: UInt64) throws {
        lock.lock(); defer { lock.unlock() }
        guard expected == documentsRevision else { throw CancellationError() }
        try write(bytes, to: file)
    }

    private static func write(_ bytes: Data, to file: URL) throws {
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try bytes.write(to: file, options: writeOptions)
    }

    /// The draft and ordinary file writers share the teardown lock, in the same lock order.
    static func withGeneration(_ expected: UInt64, write: () throws -> Void) throws {
        lock.lock(); defer { lock.unlock() }
        guard expected == revision else { throw CancellationError() }
        try write()
    }
}

/// A decrypted original in `LocalPHI.documents`, deleted when nothing holds it any more: its preview
/// closed, its page went, or it arrived too late to be shown. Each has its own folder, so letting one
/// go never deletes a newer copy of the same document.
final class DecryptedFile: Sendable {
    let url: URL

    init(name: String, bytes: Data, generation: UInt64) throws {
        url = LocalPHI.documents.appendingPathComponent(UUID().uuidString, isDirectory: true)
            .appendingPathComponent(name)
        try LocalPHI.writeDocument(bytes, to: url, generation: generation)
    }

    deinit { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
}
