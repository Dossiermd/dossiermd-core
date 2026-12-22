import Foundation
import Security

// TWIN: android data/NativeCredentials.kt. Representation only; no storage/network.
struct CredentialStorageError: Error, LocalizedError, CustomStringConvertible, CustomDebugStringConvertible {
    var errorDescription: String? { "Credentials unavailable" }
    var description: String { "Credentials unavailable" }
    var debugDescription: String { description }
}

// UTF-8 limits: 256 KiB per encoded item, 128 KiB per payload or seal (including
// lock-mode payloads). Bound JSON before parsing, fields before nested parsing/decryption.
// These leave room for two 16-KiB tokens, JSON escaping and base64/sealer overhead.
private let CREDENTIAL_ITEM_MAX_BYTES = 256 * 1024
private let CREDENTIAL_FIELD_MAX_BYTES = 128 * 1024

private func credentialSize(_ value: String, _ maxBytes: Int) throws {
    // UTF8View needs no Data copy; stop as soon as the limit is exceeded.
    guard value.utf8.prefix(maxBytes + 1).count <= maxBytes else { throw CredentialStorageError() }
}

private func credentialText(_ value: String?) throws -> String {
    guard let value else { throw CredentialStorageError() }
    try credentialSize(value, 16 * 1024)
    guard !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
          !value.unicodeScalars.contains(where: { $0.properties.generalCategory == .control }) else {
        throw CredentialStorageError()
    }
    return value
}

func normalizedApiBase(_ value: String) throws -> String {
    let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
    let base = trimmed.hasSuffix("/") ? trimmed : trimmed + "/"
    guard let url = URLComponents(string: base), ["https", "http"].contains(url.scheme ?? ""),
          let host = url.host, !host.isEmpty, url.user == nil, url.password == nil,
          url.query == nil, url.fragment == nil else { throw CredentialStorageError() }
    return base
}

struct SessionMetadata: Equatable {
    var session_id: String
    var refresh_generation: Int64
    var session_expires_at: String
    var idle_expires_at: String
}

private func validSessionDate(_ value: String) -> Bool {
    // ISO8601DateFormatter alone normalizes some impossible calendar dates. Check the day too.
    guard value.range(of: #"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})\z"#,
                      options: .regularExpression) != nil else { return false }
    let fields = value.prefix(10).split(separator: "-").compactMap { Int($0) }
    guard fields.count == 3, (1...12).contains(fields[1]) else { return false }
    let year = fields[0]
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
    let days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    guard (1...days[fields[1] - 1]).contains(fields[2]) else { return false }
    let clock = value.dropFirst(11).prefix(8).split(separator: ":").compactMap { Int($0) }
    guard clock.count == 3, clock[0] < 24, clock[1] < 60, clock[2] < 60 else { return false }
    if !value.hasSuffix("Z") {
        let zone = value.suffix(5).split(separator: ":").compactMap { Int($0) }
        guard zone.count == 2, zone[0] <= 18, zone[1] < 60,
              zone[0] < 18 || zone[1] == 0 else { return false }
    }
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = value.contains(".") ? [.withInternetDateTime, .withFractionalSeconds] : [.withInternetDateTime]
    return formatter.date(from: value) != nil
}

private func metadata(_ sid: String?, _ generation: Int64?, _ absolute: String?, _ idle: String?) throws -> SessionMetadata? {
    if sid == nil, generation == nil, absolute == nil, idle == nil { return nil }
    guard let sid, let generation, let absolute, let idle, generation >= 0,
          sid.range(of: #"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\z"#,
                    options: .regularExpression) != nil,
          validSessionDate(absolute), validSessionDate(idle) else { throw CredentialStorageError() }
    // Parse shape only. Neither these dates nor a refresh JWT determine local expiry.
    return SessionMetadata(session_id: sid, refresh_generation: generation,
                           session_expires_at: absolute, idle_expires_at: idle)
}

extension TokenPair: CustomStringConvertible, CustomDebugStringConvertible {
    var description: String { "TokenPair([redacted])" }
    var debugDescription: String { description }

    func sessionMetadata() throws -> SessionMetadata? {
        _ = try credentialText(access_token)
        _ = try credentialText(refresh_token)
        guard (transport ?? "native") == "native", token_type == "bearer" else { throw CredentialStorageError() }
        guard let group = try metadata(session_id, refresh_generation, session_expires_at, idle_expires_at) else { return nil }
        // Reconcile the complete native group with the server's actual DTO, never BrowserSessionOut.
        let native = NativeSessionOut(
            access_token: access_token, refresh_token: refresh_token, session_id: group.session_id,
            refresh_generation: group.refresh_generation, session_expires_at: group.session_expires_at,
            idle_expires_at: group.idle_expires_at, transport: transport ?? "native", token_type: token_type
        )
        return SessionMetadata(session_id: native.session_id, refresh_generation: native.refresh_generation,
                               session_expires_at: native.session_expires_at, idle_expires_at: native.idle_expires_at)
    }
}

extension LoginResult: CustomStringConvertible, CustomDebugStringConvertible {
    var description: String { "LoginResult([redacted])" }
    var debugDescription: String { description }

    func tokenPair() throws -> TokenPair {
        TokenPair(access_token: try credentialText(access_token), refresh_token: try credentialText(refresh_token),
                  token_type: token_type, session_id: session_id, refresh_generation: refresh_generation,
                  session_expires_at: session_expires_at, idle_expires_at: idle_expires_at,
                  transport: transport ?? "native")
    }
}

private func base64url(_ data: Data) -> String {
    data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
        .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
}

func newRefreshRequestId() throws -> String {
    var bytes = [UInt8](repeating: 0, count: 32)
    guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
        throw CredentialStorageError()
    }
    return base64url(Data(bytes))
}

private func validateRequestId(_ value: String) throws {
    guard value.range(of: #"\A[A-Za-z0-9_-]{43}\z"#, options: .regularExpression) != nil else {
        throw CredentialStorageError()
    }
    let padded = value.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/") + "="
    guard let data = Data(base64Encoded: padded), data.count == 32, base64url(data) == value else {
        throw CredentialStorageError()
    }
}

struct CredentialRecord: CustomStringConvertible, CustomDebugStringConvertible {
    var api_base: String
    var refresh_token: String
    var version: Int = 1
    var access_token: String? = nil
    var session_id: String? = nil
    var refresh_generation: Int64? = nil
    var session_expires_at: String? = nil
    var idle_expires_at: String? = nil
    var pending_request_id: String? = nil
    var refresh_superseded: Bool = false
    /// A password change that was sent and has no known outcome yet (`TokenStore.beginPasswordChange`).
    var pending_change_id: String? = nil

    var description: String { "CredentialRecord([redacted])" }
    var debugDescription: String { description }

    private func validate(_ apiBase: String) throws {
        guard version == 1, api_base == (try normalizedApiBase(apiBase)) else { throw CredentialStorageError() }
        _ = try credentialText(refresh_token)
        if let access_token { _ = try credentialText(access_token) }
        _ = try metadata(session_id, refresh_generation, session_expires_at, idle_expires_at)
        if let pending_request_id { try validateRequestId(pending_request_id) }
        if let pending_change_id { try validateRequestId(pending_change_id) }
    }

    static func fromPair(_ pair: TokenPair, apiBase: String) throws -> CredentialRecord {
        let group = try pair.sessionMetadata()
        return CredentialRecord(
            api_base: try normalizedApiBase(apiBase), refresh_token: pair.refresh_token,
            access_token: pair.access_token, session_id: group?.session_id,
            refresh_generation: group?.refresh_generation, session_expires_at: group?.session_expires_at,
            idle_expires_at: group?.idle_expires_at
        )
    }

    func encode(includeAccess: Bool) throws -> String {
        do {
            try validate(api_base)
            var record = self
            if !includeAccess { record.access_token = nil }
            // Sorted: the unlock compares two encodings, and JSONEncoder's own key order varies.
            let encoder = JSONEncoder()
            encoder.outputFormatting = .sortedKeys
            let encoded = String(decoding: try encoder.encode(record), as: UTF8.self)
            try credentialSize(encoded, CREDENTIAL_ITEM_MAX_BYTES)
            return encoded
        } catch { throw CredentialStorageError() }
    }

    static func decode(_ value: String, apiBase: String) throws -> CredentialRecord {
        do {
            try credentialSize(value, CREDENTIAL_ITEM_MAX_BYTES)
            let record = try JSONDecoder().decode(CredentialRecord.self, from: Data(value.utf8))
            try record.validate(apiBase)
            return record
        } catch { throw CredentialStorageError() }
    }

    /// Only authenticated, already-unlocked old blob plaintext may enter this migration path.
    static func decodeUnlocked(_ value: String, apiBase: String) throws -> CredentialRecord {
        try credentialSize(value, CREDENTIAL_ITEM_MAX_BYTES)
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.hasPrefix("{") || trimmed.hasPrefix("[") { return try decode(value, apiBase: apiBase) }
        return CredentialRecord(api_base: try normalizedApiBase(apiBase), refresh_token: try credentialText(value))
    }
}

extension CredentialRecord: Codable {
    private enum CodingKeys: String, CodingKey {
        case version, api_base, access_token, refresh_token, session_id, refresh_generation
        case session_expires_at, idle_expires_at, pending_request_id, refresh_superseded, pending_change_id
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let superseded = c.contains(.refresh_superseded) ? try c.decode(Bool.self, forKey: .refresh_superseded) : false
        self.init(
            api_base: try c.decode(String.self, forKey: .api_base),
            refresh_token: try c.decode(String.self, forKey: .refresh_token),
            version: try c.decode(Int.self, forKey: .version),
            access_token: try c.decodeIfPresent(String.self, forKey: .access_token),
            session_id: try c.decodeIfPresent(String.self, forKey: .session_id),
            refresh_generation: try c.decodeIfPresent(Int64.self, forKey: .refresh_generation),
            session_expires_at: try c.decodeIfPresent(String.self, forKey: .session_expires_at),
            idle_expires_at: try c.decodeIfPresent(String.self, forKey: .idle_expires_at),
            pending_request_id: try c.decodeIfPresent(String.self, forKey: .pending_request_id),
            refresh_superseded: superseded,
            pending_change_id: try c.decodeIfPresent(String.self, forKey: .pending_change_id)
        )
    }
}

struct StoredCredentials: Codable, CustomStringConvertible, CustomDebugStringConvertible {
    var mode: String
    var payload: String
    var version: Int = 1
    var duress_seal: String? = nil

    var description: String { "StoredCredentials([redacted])" }
    var debugDescription: String { description }

    private func validate() throws {
        try credentialSize(payload, CREDENTIAL_FIELD_MAX_BYTES)
        if let duress_seal { try credentialSize(duress_seal, CREDENTIAL_FIELD_MAX_BYTES) }
        guard version == 1, ["none", "pin", "biometric"].contains(mode),
              !payload.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { throw CredentialStorageError() }
    }

    func encode() throws -> String {
        do {
            try validate()
            let encoded = String(decoding: try JSONEncoder().encode(self), as: UTF8.self)
            try credentialSize(encoded, CREDENTIAL_ITEM_MAX_BYTES)
            return encoded
        } catch { throw CredentialStorageError() }
    }

    static func decode(_ value: String) throws -> StoredCredentials {
        do {
            try credentialSize(value, CREDENTIAL_ITEM_MAX_BYTES)
            let stored = try JSONDecoder().decode(StoredCredentials.self, from: Data(value.utf8))
            try stored.validate()
            return stored
        } catch { throw CredentialStorageError() }
    }
}

// TWIN: Android NativeCredentials.kt. Only the captured credential fence, or a refresh that asked
// about a password change (`TokenStore.saveRefreshed`), may replace a sid.
func isSameSessionSuccessor(_ current: CredentialRecord, _ incoming: TokenPair) throws -> Bool {
    guard let metadata = try incoming.sessionMetadata(), let generation = current.refresh_generation else { return false }
    return metadata.session_id == current.session_id && (metadata.refresh_generation > generation ||
        (metadata.refresh_generation == generation && incoming.refresh_token == current.refresh_token))
}
