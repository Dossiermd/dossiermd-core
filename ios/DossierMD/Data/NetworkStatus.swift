import Foundation
import Network
import Combine

// Port of data/NetworkStatus.kt (`isMetered(context)`) — the platform read that feeds
// `allowBackgroundRun`/`shouldConfirmLargeTransfer` in Data/BackgroundPolicy.swift.
//
// Android can answer synchronously from ConnectivityManager; NWPathMonitor is callback-driven, so
// this keeps ONE long-lived monitor for the process and caches its latest answer for the
// synchronous call sites. Started once from DossierMDApp.init — which is every process launch,
// including the ones HealthKit background delivery wakes — so a background sync decision always
// has an answer.
//
// NOTE (module shadowing): the app declares its own `enum Network` (Data/Network.swift), which
// shadows the imported module name inside this target. Unqualified `NWPathMonitor`/`NWPath`
// resolve fine; never write `Network.NWPathMonitor` here.

/// Whether the phone's active network is "expensive" — cellular, a personal hotspot, or Low Data
/// Mode. Maps to the Kotlin twin's `isMetered` parameter.
final class NetworkStatus: @unchecked Sendable {
    static let shared = NetworkStatus()

    private let monitor = NWPathMonitor()
    private let queue = DispatchQueue(label: "networkstatus")
    // The cached answer is written off-main by the path handler and read from anywhere, so it is
    // guarded rather than made @Published — the callers are policy checks, not views.
    private let lock = NSLock()
    private var _isExpensive = false
    private var started = false
    /// Decides the hint for each path update (guarded by `lock`).
    private var hintGate = PathHintGate()
    /// A new reachable path is only a retry hint; the authenticated API proves server reachability.
    /// Sent once per path, not once per update — see `isNewReachablePath`.
    let available = PassthroughSubject<Void, Never>()
    /// Whether the phone is on a usable network. Keeps its value: the monitor starts before anyone listens.
    let connected = CurrentValueSubject<Bool, Never>(false)

    private init() {}

    /// What makes a path "the same network" for the hint: whether it is usable, and which
    /// interfaces carry it, in preference order. The iOS stand-in for Android's `Network` handle.
    struct PathKey: Equatable {
        let satisfied: Bool
        let interfaces: [String]
    }

    /// Whether `current` is a network return worth waking recovery for: a satisfied path that
    /// differs from the last one reported (`previous` is the last update, satisfied or not, so
    /// losing and regaining the same Wi-Fi hints again).
    ///
    /// Twin of Android `RecoveryNetworkMonitor`: each hint wakes the recovery loop, and
    /// that wake IS the end of its backoff wait. NWPathMonitor reports every path change — Low
    /// Data Mode, metering, gateways, DNS — so hinting on every satisfied update collapsed the
    /// 2 → 30 s backoff into one attempt per update against a server that was not answering.
    static func isNewReachablePath(previous: PathKey?, current: PathKey) -> Bool {
        current.satisfied && current != previous
    }

    /// The handler's fold over path updates: it remembers EVERY update, satisfied or not, as the
    /// next `previous`. Remembering only the paths that hinted would compare a regained Wi-Fi
    /// with the Wi-Fi before the drop and stay silent, so recovery would sit out its whole
    /// backoff on every network return. A value type so the tests drive this exact fold
    /// (NWPath has no public initializer).
    struct PathHintGate {
        private var last: PathKey?

        mutating func admit(_ key: PathKey) -> Bool {
            let hint = NetworkStatus.isNewReachablePath(previous: last, current: key)
            last = key
            return hint
        }
    }

    /// Fail-open: **false** until the first path callback lands (and whenever we can't tell), so a
    /// missing answer never wrongly blocks a sync — the same rule as the Kotlin twin's "no manager
    /// and no active network both read as unmetered".
    var isExpensive: Bool {
        lock.lock()
        defer { lock.unlock() }
        return _isExpensive
    }

    /// Begin watching the active path. Idempotent — call once at launch.
    func start() {
        lock.lock()
        if started {
            lock.unlock()
            return
        }
        started = true
        lock.unlock()
        monitor.pathUpdateHandler = { [weak self] path in
            guard let self else { return }
            // Low Data Mode (`isConstrained`) counts as expensive: the user has already said
            // "spend less here", which is the same intent as this setting.
            let expensive = path.status == .satisfied && (path.isExpensive || path.isConstrained)
            let key = PathKey(satisfied: path.status == .satisfied, interfaces: path.availableInterfaces.map(\.name))
            self.lock.lock()
            self._isExpensive = expensive
            let hint = self.hintGate.admit(key)
            self.lock.unlock()
            self.connected.send(key.satisfied)
            if hint { self.available.send(()) }
        }
        monitor.start(queue: queue)
    }
}
