import Foundation

// TWIN: web/src/lib/returnDestinations.ts ↔ app/services/return_destinations.py
// ↔ Android ui/ReturnDestinations.kt. tests/fixtures/return_destinations_v1.json pins parity.
private let returnOrigin = "https://return.invalid"
private let returnID = "[A-Za-z0-9-]{1,128}"
private let returnExact: Set<String> = [
    "caregiver", "security", "api-keys", "plan", "health", "history", "connections", "calendar",
    "support", "inbox", "journal", "cycle", "intimacy", "measurements", "medications", "nutrition",
]
private let returnDetail: Set<String> = [
    "log", "support", "person", "journal", "cycle", "intimacy", "inbox", "document", "condition", "measurements",
]

private func returnMatches(_ value: String, _ pattern: String) -> Bool {
    value.range(of: "\\A(?:\(pattern))\\z", options: .regularExpression) != nil
}

private func unsafeReturnCharacter(_ value: String) -> Bool {
    value.unicodeScalars.contains { $0.value <= 31 || (127...159).contains($0.value) || $0.value == 92 }
}

// nil distinguishes a valid Home from a refused OS input. No URL is opened here.
private func validatedReturnPath(_ raw: String?, origin: String) -> String? {
    guard let raw, !raw.isEmpty, raw.utf8.count <= 2048,
          raw.trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: "\u{FEFF}"))) == raw,
          !unsafeReturnCharacter(raw), raw.hasPrefix("/"), !raw.hasPrefix("//"),
          raw.range(of: "%(?![0-9A-Fa-f]{2})", options: .regularExpression) == nil,
          let decoded = raw.removingPercentEncoding, !unsafeReturnCharacter(decoded)
    else { return nil }
    let beforeHash = String(raw.split(separator: "#", maxSplits: 1, omittingEmptySubsequences: false)[0])
    let rawParts = beforeHash.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
    let rawPath = String(rawParts[0])
    guard let decodedPath = rawPath.removingPercentEncoding,
          rawPath.range(of: "%(?:2f|3f|23)", options: [.regularExpression, .caseInsensitive]) == nil,
          !decodedPath.contains("%"), !decodedPath.hasPrefix("//"),
          !decodedPath.split(separator: "/", omittingEmptySubsequences: false).contains(where: { $0 == "." || $0 == ".." }),
          let base = URLComponents(string: origin), ["http", "https"].contains(base.scheme ?? ""),
          base.host != nil, base.user == nil, base.password == nil,
          ["", "/"].contains(base.path), base.query == nil, base.fragment == nil,
          let baseURL = base.url
    else { return nil }
    let path = rawPath.replacingOccurrences(of: "%3a", with: "%3A", options: .caseInsensitive)
    let key = String(path.dropFirst())
    let parts = key.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
    let name = parts[0]
    let detail = parts.count == 2 && returnMatches(parts[1], returnID)
    let hub = name == "hubs" && parts.count == 2
        && returnMatches(parts[1], "(?:\(returnID)|r%3A\(returnID)%3A[0-9]+)")
    guard path == "/" || returnExact.contains(key) || (detail && returnDetail.contains(name))
            || (["sleep", "assessments"].contains(name) && (parts.count == 1 || detail)) || hub
    else { return nil }
    var pairs: [(String, String)] = []
    if rawParts.count == 2 {
        for item in rawParts[1].split(separator: "&", omittingEmptySubsequences: true) {
            let pair = item.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            guard let key = String(pair[0]).replacingOccurrences(of: "+", with: " ").removingPercentEncoding,
                  let value = (pair.count == 2 ? String(pair[1]) : "").replacingOccurrences(of: "+", with: " ").removingPercentEncoding
            else { return nil }
            pairs.append((key, value))
        }
    }
    func single(_ key: String) -> String? {
        let values = pairs.filter { $0.0 == key }
        return values.count == 1 ? values[0].1 : nil
    }
    var query: URLQueryItem?
    switch name {
    case "sleep":
        guard single("log") == "true" else { return nil }
        query = URLQueryItem(name: "log", value: "true")
    case "assessments":
        guard let take = single("take"), returnMatches(take, "[A-Za-z0-9_-]{1,64}") else { return nil }
        query = URLQueryItem(name: "take", value: take)
    case "condition", "hubs":
        if single("do") == "checkin" { query = URLQueryItem(name: "do", value: "checkin") }
    case "measurements":
        if let metric = single("metric"), returnMatches(metric, "[A-Za-z0-9_-]{1,64}") {
            query = URLQueryItem(name: "metric", value: metric)
        }
    default: break
    }
    // Every admitted selector is ASCII unreserved. Foundation does not get to reinterpret it.
    let result = path + (query.map { "?\($0.name)=\($0.value!)" } ?? "")
    // TWIN: all four policies bound the canonical output as well as the input.
    guard result.utf8.count <= 2048 else { return nil }
    guard let url = URL(string: result, relativeTo: baseURL)?.absoluteURL,
          let checked = URLComponents(url: url, resolvingAgainstBaseURL: true),
          checked.scheme == base.scheme, checked.host == base.host, checked.port == base.port,
          checked.user == nil, checked.password == nil
    else { return nil }
    return result
}

func safeAppPath(_ raw: String?, origin: String) -> String {
    validatedReturnPath(raw, origin: origin) ?? "/"
}

func pendingNavDestination(_ route: String?) -> String? {
    guard let route, !route.isEmpty, !route.hasPrefix("/"),
          let safe = validatedReturnPath("/" + route, origin: returnOrigin)
    else { return nil }
    return safe == "/" ? "home" : String(safe.dropFirst())
}
