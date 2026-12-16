import Foundation

// TWIN: Android data/ServerAddress.kt. The own-server entry on the sign-in screen: how a typed
// address becomes an API base URL (`normalizeServerAddress`) and every string it shows
// (`ServerAddressCopy`). Both read tests/fixtures/server_address_v1.json (ServerAddressTests.swift ↔
// ServerAddressTest.kt). Change both together.

enum ServerAddressCopy {
    static let own_server_label = "Your own server"
    static let dialog_title = "Connect to your own server"
    static let dialog_body = "Enter the address of a DossierMD server. The app checks it before you sign in."
    static let address_label = "Server address"
    static let address_placeholder = "health.example.org"
    static let trust_warning = "Only connect to a server that you run or trust. Whoever runs it holds your health records."
    static let connect = "Connect"
    static let checking = "Checking the server…"
    static let cancel = "Cancel"
    static let error_empty = "Enter your server's address."
    static let error_https_required = "Your server must use https."
    static let error_invalid = "That doesn't look like a server address. Enter one like health.example.org."

    static func errorUnreachable(_ host: String) -> String {
        "Couldn't reach a DossierMD server at \(host). Check the address and try again."
    }

    static func signingInTo(_ host: String) -> String { "Signing in to \(host)" }
}

/// A typed server address, read. `.ok` carries the API base URL (always `https://host[:port]/api/`)
/// and the host to show; `.invalid` the reason, `empty` / `https_required` / `invalid`.
enum ServerAddress: Equatable {
    case ok(baseUrl: String, host: String)
    case invalid(String)

    var message: String? {
        guard case .invalid(let error) = self else { return nil }
        switch error {
        case "empty": return ServerAddressCopy.error_empty
        case "https_required": return ServerAddressCopy.error_https_required
        default: return ServerAddressCopy.error_invalid
        }
    }
}

/// Read a typed server address — the rules of Android `normalizeServerAddress`, character for
/// character. ASCII whitespace around it is dropped; with no scheme `https://` is assumed, and any
/// other scheme is refused. Only a server at the root of its origin is supported, so the path may
/// be empty, `/`, `/api` or `/api/`. No user info, query or fragment. The host is ASCII letters,
/// digits and hyphens in dot-separated labels; an optional port is 1–65535, and 443 is dropped.
func normalizeServerAddress(_ input: String) -> ServerAddress {
    let ws: Set<Unicode.Scalar> = [" ", "\t", "\n", "\r"]
    var scalars = Array(input.unicodeScalars)
    while let first = scalars.first, ws.contains(first) { scalars.removeFirst() }
    while let last = scalars.last, ws.contains(last) { scalars.removeLast() }
    let s = String(String.UnicodeScalarView(scalars))
    if s.isEmpty { return .invalid("empty") }
    var rest = s
    if let range = s.range(of: "://") {
        if s[..<range.lowerBound].lowercased() != "https" { return .invalid("https_required") }
        rest = String(s[range.upperBound...])
    }
    let invalid = ServerAddress.invalid("invalid")
    if rest.unicodeScalars.contains(where: { $0.value < 0x21 || $0.value > 0x7E || $0 == "@" || $0 == "?" || $0 == "#" }) {
        return invalid
    }
    let authority: String, path: String
    if let slash = rest.firstIndex(of: "/") {
        authority = String(rest[..<slash]); path = String(rest[slash...])
    } else {
        authority = rest; path = ""
    }
    if !["", "/", "/api", "/api/"].contains(path) { return invalid }
    let parts = authority.split(separator: ":", omittingEmptySubsequences: false).map(String.init)
    if parts.count > 2 { return invalid }
    let host = parts[0].lowercased()
    if host.isEmpty || host.count > 253 || !host.split(separator: ".", omittingEmptySubsequences: false).allSatisfy({ isHostLabel(String($0)) }) {
        return invalid
    }
    var port: Int?
    if parts.count == 2 {
        let p = parts[1]
        guard !p.isEmpty, p.count <= 5, p.unicodeScalars.allSatisfy({ $0.value >= 0x30 && $0.value <= 0x39 }),
              let value = Int(p), (1...65535).contains(value) else { return invalid }
        port = value == 443 ? nil : value
    }
    let shown = port.map { "\(host):\($0)" } ?? host
    return .ok(baseUrl: "https://\(shown)/api/", host: shown)
}

/// One DNS label: 1–63 of `[a-z0-9-]`, not starting or ending with `-`.
private func isHostLabel(_ label: String) -> Bool {
    let scalars = Array(label.unicodeScalars)
    guard (1...63).contains(scalars.count), scalars.first != "-", scalars.last != "-" else { return false }
    return scalars.allSatisfy { ($0.value >= 0x61 && $0.value <= 0x7A) || ($0.value >= 0x30 && $0.value <= 0x39) || $0 == "-" }
}

/// The host to show for an API base URL `https://host[:port]/api/`.
func serverHost(_ baseUrl: String) -> String {
    guard let range = baseUrl.range(of: "://") else { return baseUrl }
    let rest = baseUrl[range.upperBound...]
    return String(rest.prefix { $0 != "/" })
}
