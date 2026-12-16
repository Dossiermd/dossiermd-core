import Foundation

// Twins: web/src/lib/deviceIdentity.ts ↔ Android ui/DeviceIdentity.kt.
// Exact copy vectors: deviceIdentity.test.ts ↔ DeviceIdentityTest.kt ↔ DeviceIdentityTests.swift.
func deviceIpLine(_ ip: String?, _ source: String?) -> String {
    guard let ip, !ip.isEmpty else { return "IP unavailable" }
    switch source {
    case "tailnet": return "Tailnet IP \(ip)"
    case "direct", "caddy", "app_platform": return "IP \(ip)"
    default: return "IP unavailable"
    }
}

func deviceReference(_ id: String) -> String {
    String(id.replacingOccurrences(of: "-", with: "").lowercased().suffix(8))
}

func deviceSoftwareLine(_ os: String?, _ browser: String?) -> String {
    if let os, !os.isEmpty, let browser, !browser.isEmpty { return "\(browser) on \(os)" }
    if let browser, !browser.isEmpty { return browser }
    if let os, !os.isEmpty { return os }
    return "OS/browser unavailable"
}

// Only successfully loaded active rows participate; labels are exact user-controlled hints.
func deviceRowReference(_ device: DeviceOut, _ rows: [DeviceOut]) -> String? {
    let peers = rows.filter { $0.label == device.label }
    guard peers.count > 1 else { return nil }
    let reference = deviceReference(device.id)
    return peers.contains { $0.id != device.id && deviceReference($0.id) == reference }
        ? device.id.lowercased() : reference
}
