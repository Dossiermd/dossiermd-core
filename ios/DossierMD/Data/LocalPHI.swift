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
        HubLauncherShortcuts.clear()
        WorkoutDraftStore.clear()
        SharingReceipts.shared.clear()
        EmergencyApprovalSeqs.clear() // not secret, but per login
        GlucoseObserver.clearBuffer() // the backfill re-imports what was pending
        for key in keys { UserDefaults.standard.removeObject(forKey: key) }
        // Every API session is ephemeral; this retires responses and cookies older builds cached on disk.
        URLCache.shared.removeAllCachedResponses()
        HTTPCookieStorage.shared.removeCookies(since: .distantPast)
        // A failure in one directory must never prevent the others being swept.
        for folder in folders {
            do {
                for file in try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil) {
                    try? FileManager.default.removeItem(at: file)
                }
            } catch { continue }
        }
        // Older builds wrote report PDFs and picked photos loose in tmp; retire those copies too.
        if let files = try? FileManager.default.contentsOfDirectory(at: FileManager.default.temporaryDirectory,
                                                                   includingPropertiesForKeys: nil) {
            for file in files where file.lastPathComponent.hasPrefix("DossierMD-report-") || file.lastPathComponent.hasPrefix("photo_") {
                try? FileManager.default.removeItem(at: file)
            }
        }
    }

    /// Decrypted files are unreadable while the phone is locked.
    static let writeOptions: Data.WritingOptions = [.atomic, .completeFileProtection]

    /// A fetch/photo pick started before teardown must not recreate plaintext after the sweep.
    static func write(_ bytes: Data, to file: URL, generation expected: UInt64) throws {
        try withGeneration(expected) {
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try bytes.write(to: file, options: writeOptions)
        }
    }

    /// The draft and ordinary file writers share the teardown lock, in the same lock order.
    static func withGeneration(_ expected: UInt64, write: () throws -> Void) throws {
        lock.lock(); defer { lock.unlock() }
        guard expected == revision else { throw CancellationError() }
        try write()
    }
}
