import XCTest
@testable import DossierMD

/// One network-return hint per new reachable path.
///
/// `NetworkStatus.available` wakes the offline recovery loop (MainViewModel `requestRecovery`), and
/// that wake IS the end of its backoff wait: a hint landing mid-attempt sets `recoveryRequested`,
/// so the next 2 → 30 s wait is skipped. NWPathMonitor reports every NWPath change — Low Data
/// Mode, metering, gateways, DNS — and the handler used to hint on each satisfied one, so on a
/// network that could not reach DossierMD the backoff collapsed into one attempt per path update.
///
/// Twin of `android/app/src/test/java/com/dossiermd/RecoveryNetworkMonitorTest.kt`
/// (`repeatedCapabilityUpdatesForTheSameNetworkYieldOneHint`, `aNetworkThatRevalidatesIsANewHint`).
/// iOS has no `Network` handle, so a path is keyed by its status and its interface list.
final class NetworkStatusHintTests: XCTestCase {

    private typealias PathKey = NetworkStatus.PathKey

    private let wifi = PathKey(satisfied: true, interfaces: ["en0"])
    private let cellular = PathKey(satisfied: true, interfaces: ["pdp_ip0"])
    private let noPath = PathKey(satisfied: false, interfaces: [])

    /// Feeds a run of path updates through the SAME `PathHintGate` the handler holds, and counts
    /// the hints it admits. The gate owns the fold — every update, satisfied or not, becomes the
    /// next comparison — so this pins it rather than a copy of it (NWPath has no public
    /// initializer; only the handler's `if hint { send }` line is outside the test).
    private func hints(_ updates: [PathKey]) -> Int {
        var gate = NetworkStatus.PathHintGate()
        var count = 0
        for key in updates where gate.admit(key) { count += 1 }
        return count
    }

    func testRepeatedUpdatesForTheSamePathYieldOneHint() {
        // The first path the monitor reports is a hint (there is nothing to compare it with).
        XCTAssertTrue(NetworkStatus.isNewReachablePath(previous: nil, current: wifi))
        // The same interfaces again — Low Data Mode toggled, a DNS or gateway change — is not.
        XCTAssertFalse(NetworkStatus.isNewReachablePath(previous: wifi, current: wifi))
        XCTAssertEqual(
            hints([wifi, wifi, wifi, wifi, wifi]), 1,
            "one network return is one hint, however many updates the path emits"
        )
    }

    func testAnInterfaceChangeYieldsAHint() {
        // A Wi-Fi → cellular handover is a different route to the server.
        XCTAssertTrue(NetworkStatus.isNewReachablePath(previous: wifi, current: cellular))
        XCTAssertEqual(hints([wifi, wifi, cellular, cellular]), 2)
        // A new interface joining the path (a VPN coming up) is a change too.
        let wifiAndVpn = PathKey(satisfied: true, interfaces: ["en0", "utun3"])
        XCTAssertTrue(NetworkStatus.isNewReachablePath(previous: wifi, current: wifiAndVpn))
        // The list is in preference order, so the preferred interface switching is a new path.
        let wifiFirst = PathKey(satisfied: true, interfaces: ["en0", "pdp_ip0"])
        let cellularFirst = PathKey(satisfied: true, interfaces: ["pdp_ip0", "en0"])
        XCTAssertTrue(NetworkStatus.isNewReachablePath(previous: wifiFirst, current: cellularFirst))
    }

    func testLosingAndRegainingThePathYieldsAHint() {
        // The dedup keeps every hint that means something: the same Wi-Fi dropping and coming
        // back is a genuine return, and it is exactly when a retry is worth trying.
        XCTAssertEqual(hints([wifi, noPath, noPath, wifi, wifi]), 2)
        // `.requiresConnection` keeps its interface list but is not satisfied; getting past it
        // (a captive portal signed in to, an on-demand VPN connected) is a return as well.
        let waiting = PathKey(satisfied: false, interfaces: ["en0"])
        XCTAssertTrue(NetworkStatus.isNewReachablePath(previous: waiting, current: wifi))
        XCTAssertEqual(hints([wifi, waiting, wifi]), 2)
        // The gate must remember the loss itself, not only the last path that hinted: one that
        // stored only hinted paths would compare the regained Wi-Fi with the Wi-Fi before the
        // drop and stay silent, leaving recovery to sit out its whole backoff on every return.
        var gate = NetworkStatus.PathHintGate()
        XCTAssertTrue(gate.admit(wifi))
        XCTAssertFalse(gate.admit(noPath))
        XCTAssertTrue(gate.admit(wifi), "the same Wi-Fi coming back after a drop is a new return")
    }

    func testAnUnsatisfiedPathNeverHints() {
        XCTAssertFalse(NetworkStatus.isNewReachablePath(previous: nil, current: noPath))
        XCTAssertFalse(NetworkStatus.isNewReachablePath(previous: wifi, current: noPath))
        let waiting = PathKey(satisfied: false, interfaces: ["en0"])
        XCTAssertFalse(NetworkStatus.isNewReachablePath(previous: noPath, current: waiting))
        XCTAssertEqual(hints([noPath, noPath, waiting, noPath]), 0)
    }
}
