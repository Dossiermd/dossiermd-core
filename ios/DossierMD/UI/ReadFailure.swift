import Foundation

// Twins: web/src/lib/readFailure.ts ↔ Android ui/ReadFailure.kt.
// `savedCopy` is phones only: web keeps no offline copy.
enum ReadFailureKind: Equatable, Sendable { case connection, server, unavailable, denied, removed, keysChanged, savedCopy }
struct ReadFailure: Equatable, Sendable {
    let kind: ReadFailureKind
    let requestId: String?

    init(kind: ReadFailureKind, requestId: String? = nil) {
        self.kind = kind
        self.requestId = requestId
    }
}

func sanitizeRequestId(_ value: String?) -> String? {
    guard let value, value.utf8.count == 36,
          value.range(of: #"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"#, options: .regularExpression) != nil else { return nil }
    return value
}

func readFailure(_ error: Error) -> ReadFailure {
    if error is SavedCopyUnreadableError { return ReadFailure(kind: .savedCopy) }
    if error is VaultKeysChangedError { return ReadFailure(kind: .keysChanged) }
    if let api = error as? ApiError {
        let status = api.status
        guard api.contentType?.range(of: "json", options: .caseInsensitive) != nil else {
            return ReadFailure(kind: status >= 500 || status == 401 || status == 403 ? .connection : .unavailable)
        }
        let kind: ReadFailureKind = status >= 500 ? .server :
            status == 401 || status == 403 ? .denied :
            status == 404 || status == 410 ? .removed : .unavailable
        return ReadFailure(kind: kind, requestId: sanitizeRequestId(api.requestId))
    }
    return ReadFailure(kind: OfflinePolicy.isTransportFailure(error) ? .connection : .unavailable)
}

final class ReadObservation: @unchecked Sendable {
    @TaskLocal static var current: ReadObservation?
    private let lock = NSLock()
    private var savedFailure: ReadFailure?
    private var savedAt: Int64?
    private var leftOut = false
    var failure: ReadFailure? { lock.withLock { savedFailure } }
    var syncedAt: Int64? { lock.withLock { savedAt } }
    /// Private entries are missing from what was read (`PrivateOmitted`).
    var privateLeftOut: Bool { lock.withLock { leftOut } }
    func recordPrivateLeftOut() { lock.withLock { leftOut = true } }
    func record(failure: ReadFailure, syncedAt: Int64? = nil) {
        lock.withLock { savedFailure = failure; savedAt = syncedAt }
    }
}

struct ObservedRead<T: Sendable>: Sendable {
    let value: T
    let observation: ReadObservation
}

func withReadObservation<T: Sendable>(
    _ operation: @escaping @Sendable () async throws -> T
) async rethrows -> ObservedRead<T> {
    let observation = ReadObservation()
    return try await ReadObservation.$current.withValue(observation) {
        ObservedRead(value: try await operation(), observation: observation)
    }
}

/// The same for one person's `resource` (nil: the whole family's), which can lack private entries.
func withReadObservation<T: Sendable>(
    _ resource: String, _ memberId: String?, _ operation: @escaping @Sendable () async throws -> T
) async rethrows -> ObservedRead<T> {
    let before = PrivateOmitted.shared.answers(resource, memberId)
    let read = try await withReadObservation(operation)
    if PrivateOmitted.shared.answers(resource, memberId) != before { read.observation.recordPrivateLeftOut() }
    return read
}

/// For a screen that asks for every reading: the saved copy holds about 90 days of them, thinned, so it
/// never shows that there are none. TWIN: Android ui/ReadFailure.kt (phones only).
let ONLY_RECENT_READINGS = "Only recent readings are saved on this device. Reconnect to see all of them."

// Fixed copy twins: web/src/lib/readState.ts ↔ Android ui/ReadFailure.kt.
func retainedReadMessage(_ subject: String) -> String {
    "Couldn't refresh \(subject). Showing the last information that loaded."
}
func readFailureMessage(_ failure: ReadFailure) -> String {
    switch failure.kind {
    case .connection: return "Couldn't reach DossierMD. Check your connection and try again."
    case .server: return "DossierMD couldn't load this information. Try again."
    case .unavailable: return "This information couldn't be loaded. Try again."
    case .denied: return "You don't have access to this information."
    case .removed: return "This information is no longer available."
    case .keysChanged: return VAULT_KEYS_CHANGED
    case .savedCopy: return "Couldn't reach DossierMD, and the copy saved on this device can't be opened. Try again when you're online."
    }
}
