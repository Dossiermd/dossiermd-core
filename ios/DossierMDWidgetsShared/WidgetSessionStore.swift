import Foundation

/// Persisted authority shared by the app and extensions. Teardown retires all in-flight writers.
struct WidgetSessionState: Codable {
    var generation = UUID().uuidString
    var actions: [PendingWidgetAction] = []
    var doseTaps: [String: Int64] = [:]
}

func widgetGenerationIsCurrent(_ expected: String?, _ current: String) -> Bool {
    !current.isEmpty && expected != nil && expected == current
}

enum WidgetSessionStore {
    private static let lock = NSRecursiveLock()

    static var directory: URL? {
        guard let group = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: dossierAppGroup) else { return nil }
        var dir = group.appendingPathComponent("widget-cache", isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            var values = URLResourceValues(); values.isExcludedFromBackup = true
            try dir.setResourceValues(values)
            return dir
        } catch { return nil }
    }

    /// All snapshot and queue transactions coordinate on the same durable authority file.
    static func access<T>(_ operation: @escaping (inout WidgetSessionState, URL) -> T) -> T? {
        lock.lock(); defer { lock.unlock() }
        guard let dir = directory else { return nil }
        // Old queued taps have no proven session owner; never adopt them into this generation.
        let defaults = UserDefaults(suiteName: dossierAppGroup)
        defaults?.removeObject(forKey: "widget_pending_actions_v1")
        defaults?.removeObject(forKey: "widget_dose_taps_v1")
        let file = dir.appendingPathComponent("session.json")
        var result: T?
        NSFileCoordinator().coordinate(writingItemAt: file, options: [], error: nil) { url in
            var state = (try? Data(contentsOf: url)).flatMap { try? JSONDecoder().decode(WidgetSessionState.self, from: $0) }
                ?? WidgetSessionState()
            // Persist a missing/new generation before permitting a content write.
            do {
                try writeFile(try JSONEncoder().encode(state), to: url)
                let value = operation(&state, dir)
                try writeFile(try JSONEncoder().encode(state), to: url)
                result = value
            } catch { return }
        }
        return result
    }

    static func writeFile(_ data: Data, to url: URL) throws {
        try data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        var excluded = url
        var values = URLResourceValues(); values.isExcludedFromBackup = true
        try excluded.setResourceValues(values)
    }
}
