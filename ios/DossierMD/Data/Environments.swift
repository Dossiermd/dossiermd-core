import Foundation

// TWIN: Android data/Environments.kt (`ApiEnv` / `ApiEnvironment`), and web lib/regions.ts for the
// region ids, labels and hosts. Change them together.
//
// The servers one build can talk to: the two hosted regions (Europe & UK by default), "Your own
// server" (a self-hosted DossierMD server whose address the person typed on the sign-in screen,
// read by `normalizeServerAddress` and checked by `probeServer` before it is chosen), and, in a
// DEBUG build only, the local dev stack. Android's testers-only Staging has no iOS entry.
enum ApiEnv: String, CaseIterable {
    case prodEu = "prod_eu"
    case prodUs = "prod_us"
    case custom = "custom"
    case dev = "dev"

    var label: String {
        switch self {
        case .prodEu: return "Europe & UK"
        case .prodUs: return "United States"
        case .custom: return ServerAddressCopy.own_server_label
        case .dev: return "Dev"
        }
    }

    /// The fixed base URL of a preset; nil for the own server, whose address is stored.
    var presetBaseUrl: String? {
        switch self {
        case .prodEu: return "https://app.eu.dossiermd.com/api/"
        case .prodUs: return "https://app.us.dossiermd.com/api/"
        case .custom: return nil
        // The simulator reaches the host's local stack here (the API's own port, no /api prefix).
        case .dev: return "http://localhost:7400/"
        }
    }

    /// The two production regions — the visible data-residency choice on the sign-in screen.
    static let regions: [ApiEnv] = [.prodEu, .prodUs]

    /// The preset choices this build offers beside "Your own server": the regions, plus Dev in a
    /// DEBUG build.
    static func presets(debug: Bool = ApiEnvironment.isDebug) -> [ApiEnv] {
        debug ? regions + [.dev] : regions
    }

    /// Release default = Europe & UK; debug default = the local dev stack.
    static func defaultFor(debug: Bool = ApiEnvironment.isDebug) -> ApiEnv { debug ? .dev : .prodEu }
}

/// The active server, kept in UserDefaults: device config, not session state, so signing out
/// keeps it (TokenStore.clear never touches these keys). Changed only while signed out, by
/// `MainViewModel.switchServer`, which also clears the session and wipes the offline vault and
/// queue, so neither ever crosses servers.
enum ApiEnvironment {
    static let envKey = "api_env"
    static let customUrlKey = "api_custom_url"

    static var isDebug: Bool {
        #if DEBUG
        return true
        #else
        return false
        #endif
    }

    /// The own server's API base URL, or nil when none is stored (or what is stored no longer
    /// reads as an address).
    static func customBaseUrl(_ defaults: UserDefaults = .standard) -> String? {
        guard let raw = defaults.string(forKey: customUrlKey),
              case .ok(let baseUrl, _) = normalizeServerAddress(raw) else { return nil }
        return baseUrl
    }

    /// The stored choice. An unknown id, Dev outside a DEBUG build, or the own server with no
    /// usable address falls back to the build default.
    static func current(_ defaults: UserDefaults = .standard, debug: Bool = isDebug) -> ApiEnv {
        guard let env = defaults.string(forKey: envKey).flatMap(ApiEnv.init(rawValue:)) else { return .defaultFor(debug: debug) }
        if env == .dev && !debug { return .defaultFor(debug: debug) }
        if env == .custom && customBaseUrl(defaults) == nil { return .defaultFor(debug: debug) }
        return env
    }

    /// The base URL every request is built against (always ends in "/").
    static func baseUrl(_ defaults: UserDefaults = .standard, debug: Bool = isDebug) -> String {
        let env = current(defaults, debug: debug)
        return env == .custom ? customBaseUrl(defaults)! : env.presetBaseUrl!
    }

    /// The web app's recovery page (`/recover`: reset with the recovery phrase alone) on the chosen
    /// server's own origin; nil when the base URL can't be read or isn't https (http only in a
    /// DEBUG build, for the local stack). TWIN: Android ui/AuthScreens.kt `loginRecoveryUrl`.
    static func recoveryUrl(baseUrl: String, debug: Bool = isDebug) -> URL? {
        guard let base = URLComponents(string: baseUrl), let host = base.host, !host.isEmpty,
              base.scheme == "https" || (debug && base.scheme == "http") else { return nil }
        var page = URLComponents()
        page.scheme = base.scheme
        page.host = host
        page.port = base.port
        page.path = "/recover"
        return page.url
    }

    /// The own server's host while it is chosen, shown plainly on the sign-in screen.
    static func ownServerHost(_ defaults: UserDefaults = .standard) -> String? {
        current(defaults) == .custom ? customBaseUrl(defaults).map(serverHost) : nil
    }

    /// Store a preset (the own server's address is forgotten) or, with `customBaseUrl`, the own server.
    static func store(_ env: ApiEnv, customBaseUrl: String? = nil, _ defaults: UserDefaults = .standard) {
        precondition((env == .custom) == (customBaseUrl != nil))
        defaults.set(env.rawValue, forKey: envKey)
        if let customBaseUrl { defaults.set(customBaseUrl, forKey: customUrlKey) } else { defaults.removeObject(forKey: customUrlKey) }
    }
}
