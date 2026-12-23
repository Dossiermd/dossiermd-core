import Foundation

// TWIN: android data/SessionEnd.kt — keep the codes, the parse and `keepsOfflineData` identical.

/// Why DossierMD refused a refresh token: the `detail.code` of the backend's JSON 401/403 from
/// `/auth/refresh` (`app/api/auth.py` `_refresh_refused`). It travels from the refresh flight to the
/// session-rejection cleanup, so the cleanup can tell a session that merely aged out
/// (`refresh_expired`) from one DossierMD ended on purpose.
///
/// `.unknown` covers everything else: an older server's string detail, a missing code, a code this
/// build does not know, and any error that is not DossierMD itself refusing
/// (``OfflinePolicy/isApiRejection(_:)``). It is treated as a revocation.
enum RefreshRefusal: String, Sendable, Equatable {
    case expired = "refresh_expired"
    case revoked
    case deviceRevoked = "device_revoked"
    case invalid
    case unknown

    /// Only an expired refresh token keeps this user's offline data (the vault and the unsent
    /// queue) for their next sign-in; every other refusal wipes it.
    var keepsOfflineData: Bool { self == .expired }

    /// The refusal a `detail.code` names; `.unknown` for nil, for a code this build does not know
    /// and for the literal "unknown" (which is not a code the server sends).
    static func fromCode(_ code: String?) -> RefreshRefusal {
        guard let code, code != RefreshRefusal.unknown.rawValue else { return .unknown }
        return RefreshRefusal(rawValue: code) ?? .unknown
    }

    /// The refusal `error` carries: `.unknown` unless it is DossierMD's own JSON 401/403
    /// (``OfflinePolicy/isApiRejection(_:)``), whose body is `{"detail":{"code":…,"message":…}}`.
    /// A string detail (an older server) or a detail with no code is `.unknown`.
    static func of(_ error: Error?) -> RefreshRefusal {
        guard OfflinePolicy.isApiRejection(error), let api = error as? ApiError,
              let data = api.body.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let detail = object["detail"] as? [String: Any] else { return .unknown }
        return fromCode(detail["code"] as? String)
    }
}

/// The server never saved a change whose answer was lost, and now never will.
/// TWIN: web `ChangeNotSavedError` ↔ Android `ChangeNotSaved`.
struct ChangeNotSaved: Error {
    /// The copy to show.
    let message: String
}
