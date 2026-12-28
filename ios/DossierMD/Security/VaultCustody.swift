import CryptoKit
import Foundation
import Security

/// TNO v3 Mobile Vault Custody — Swift twin of `security/VaultCustody.kt` and `web/src/lib/vaultCustody.ts`.
///
/// Custody modes:
/// - Mode A (Biometric App Lock OFF, default): wraps active `TnoCrypto.VaultKeyBundle`s under a
///   device-only Keychain key (`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`) so background
///   `HKObserverQuery` CGM sync and widgets continue operating after device reboot.
/// - Mode B (Biometric App Lock ON): deletes the background Keychain key and `lockInMemory()`
///   wipes all RAM bundles whenever the app locks.
enum VaultPinError: LocalizedError, Equatable {
    case mismatch(String)
    case unconfirmed(origin: String, fingerprint: String)

    var errorDescription: String? {
        switch self {
        case .mismatch(let msg):
            return msg
        case .unconfirmed(_, let fp):
            return fp.isEmpty
                ? "Confirm this server's security keys before sending your vault keys."
                : "Confirm this server's security key fingerprint (\(fp)) before sending your vault keys."
        }
    }
}

enum VaultCustody {
    static let pinMismatchMessage =
        "For your safety, DossierMD stopped: it couldn't confirm that this is the right server, so it won't send your keys. " +
        "Don't try to work around this. Contact the people who run your DossierMD service."

    /// One host of `shared/tno-pins.json`. The two `*_backup_*` arrays list ADDITIONAL accepted
    /// keys, so the server key can be rotated without locking out installed apps; a file written
    /// before they existed decodes with both nil. TWIN: web `vaultCustody.ts` ↔ Android `VaultCustody.kt`.
    struct HostedPinEntry: Codable, Hashable {
        let issuer_ed25519_b64u: String?
        let recovery_xwing_sha256_hex: String?
        var issuer_ed25519_backup_b64u: [String]? = nil
        var recovery_xwing_sha256_backup_hex: [String]? = nil
    }

    private struct TnoPinsFile: Codable {
        let version: Int
        let hosts: [String: HostedPinEntry]
    }

    struct ServerKeyPin: Codable, Hashable {
        let issuerPublicKeyB64u: String
        let recoveryXwingSha256Hex: String?
        /// Additional accepted keys of a hosted pin (never set on a user-confirmed first-use pin).
        var issuerBackupB64u: [String]? = nil
        var recoveryBackupSha256Hex: [String]? = nil
    }

    enum ServerPinStatus: Equatable {
        case verified(ServerKeyPin)
        /// `reason` is Decision D: a first-use pin, or a confirmed pin that named no recovery
        /// key while the server now offers one (never trusted silently).
        case needsConfirmation(origin: String, fingerprint: String, issuerPublicKey: Data, recoverySha256Hex: String?,
                               reason: ServerKeyPromptReason)
        case mismatch(String)
    }

    struct OpaqueRegistrationFinishResult {
        let finishIn: OpaqueRegisterFinishIn
        let bundle: TnoCrypto.VaultKeyBundle
        let vkJournal: Data
        let recoveryPhrase: String
    }

    private static let hwKeyAccount = "mm_tno_vault_hw_v1"
    private static let hwBlobAccount = "dm_tno_vault_hw_blob_v1"
    private static let pinnedIssuerAccount = "dm_tno_pinned_issuer_v1"
    private static let serverPinsAccount = "dm_tno_server_pins_v1"
    private static let maxClockSkewSec: Int64 = 900
    private static let maxEpochRollbackSec: UInt64 = 3_600
    private static let httpMonths: [String: Int] = [
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    ]
    /// Serializes all Keychain & UserDefaults I/O. Lock order: `ioLock` -> `lock` (never `lock` -> `ioLock`).
    private static let ioLock = NSLock()
    private static let lock = NSLock()
    private static var bundles: [String: TnoCrypto.VaultKeyBundle] = [:]
    /// Client-only `0x04` journal keys (`VK_Journal`), keyed by lowercase `userId`. NEVER enters `X-Vault-Grant`.
    private static var journalKeys: [String: Data] = [:]
    private static var pendingTwofaMuk: Data?
    private static var pendingTwofaChallenge: String?
    private static var pendingTwofaExpiresAt: TimeInterval = 0
    /// How long the key of a password sign-in waits for its second factor. TWIN: web
    /// `vaultCustody.ts` (5 minutes) ↔ Android `VaultCustody.kt`.
    static let pendingTwofaLifetimeSec: TimeInterval = 300
    private static var currentEpoch: TnoCrypto.SignedGrantEpochWire?
    private static var pinnedIssuerPublicKey: Data?
    private static var serverPins: [String: ServerKeyPin] = [:]
    private static var serverPinsLoaded = false
    private static var bundledPinsCache: [String: HostedPinEntry]?
    private static var bundledPinsOverrideForTest: [String: HostedPinEntry]?
    private static var clockSkewSec: Int64 = 0

    private static let recoveryWords = [
        "anchor", "autumn", "beacon", "birch", "breeze", "canyon", "cedar", "cipher",
        "cobalt", "coral", "crystal", "dawn", "delta", "ember", "falcon", "fjord",
        "forest", "glacier", "granite", "harbor", "horizon", "ivory", "jasper", "lantern",
        "linen", "maple", "meadow", "meridian", "mist", "nebula", "obsidian", "onyx",
        "opal", "orbit", "osprey", "pebble", "phoenix", "pine", "quartz", "raven",
        "ridge", "river", "saffron", "sage", "sequoia", "shadow", "silver", "solstice",
        "sparrow", "spruce", "summit", "timber", "topaz", "tundra", "velvet", "vermilion",
        "vertex", "violet", "voyage", "willow", "winter", "zephyr", "zenith", "zircon",
    ]

    static func canonicalApiPath(_ rawPath: String) -> String {
        let rawClean = rawPath.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? rawPath
        let clean = rawClean.hasPrefix("/") ? rawClean : "/" + rawClean
        if clean == "/api" { return "/" }
        if clean.hasPrefix("/api/") && !clean.hasPrefix("/api/v1/") {
            return String(clean.dropFirst(4))
        }
        return clean
    }

    static func familyIdFromPath(_ rawPath: String) -> String? {
        let canon = canonicalApiPath(rawPath)
        let rest: Substring
        if canon.hasPrefix("/families/") {
            rest = canon.dropFirst("/families/".count)
        } else if canon.hasPrefix("/units/") {
            rest = canon.dropFirst("/units/".count)
        } else {
            return nil
        }
        let seg = rest.split(separator: "/", maxSplits: 1, omittingEmptySubsequences: true).first.map(String.init) ?? String(rest)
        guard UUID(uuidString: seg) != nil else { return nil }
        return seg.lowercased()
    }

    static func parseEpochDict(_ dict: [String: JSONValue]?) -> TnoCrypto.SignedGrantEpochWire? {
        guard let dict,
              let kid = dict["kid"]?.stringValue,
              let issued = dict["issued_at"]?.doubleValue,
              let expires = dict["expires_at"]?.doubleValue,
              let pk = dict["public_key"]?.stringValue,
              let issuer = dict["issuer_public_key"]?.stringValue,
              let sig = dict["signature"]?.stringValue else { return nil }
        return TnoCrypto.SignedGrantEpochWire(
            kid: kid,
            issuedAt: UInt64(max(0, issued)),
            expiresAt: UInt64(max(0, expires)),
            publicKeyB64u: pk,
            issuerPublicKeyB64u: issuer,
            signatureB64u: sig
        )
    }

    /// Pure-integer RFC-1123 IMF-fixdate parser (`"Sun, 06 Nov 1994 08:49:37 GMT"` -> Unix epoch seconds).
    static func parseHttpDateSec(_ dateHeader: String?) -> Int64? {
        guard let dateHeader else { return nil }
        let parts = dateHeader.trimmingCharacters(in: .whitespacesAndNewlines)
            .split(whereSeparator: { $0 == " " || $0 == "\t" })
            .map(String.init)
        guard parts.count == 6 else { return nil }
        let tz = parts[5].uppercased()
        guard tz == "GMT" || tz == "UTC" else { return nil }
        guard let day = Int(parts[1]),
              let month = httpMonths[parts[2].lowercased()],
              let year = Int(parts[3]),
              (1970...9999).contains(year) else { return nil }
        let isLeap = (year % 4 == 0 && year % 100 != 0) || (year % 400 == 0)
        let maxDay: Int
        switch month {
        case 2: maxDay = isLeap ? 29 : 28
        case 4, 6, 9, 11: maxDay = 30
        default: maxDay = 31
        }
        guard (1...maxDay).contains(day) else { return nil }
        let hms = parts[4].split(separator: ":", omittingEmptySubsequences: false).map(String.init)
        guard hms.count == 3,
              let hour = Int(hms[0]), (0...23).contains(hour),
              let minute = Int(hms[1]), (0...59).contains(minute),
              let second = Int(hms[2]), (0...60).contains(second) else { return nil }
        let yAdj = Int64(month <= 2 ? (year - 1) : year)
        let era = yAdj >= 0 ? (yAdj / 400) : ((yAdj - 399) / 400)
        let yoe = yAdj - era * 400
        let doy = (153 * Int64(month + (month > 2 ? -3 : 9)) + 2) / 5 + Int64(day) - 1
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
        let days = era * 146097 + doe - 719468
        return days * 86_400 + Int64(hour) * 3_600 + Int64(minute) * 60 + Int64(second)
    }

    static func canonicalOrigin(_ url: URL) -> String {
        let scheme = (url.scheme ?? "https").lowercased()
        let host = (url.host ?? "").lowercased()
        let portPart: String
        if let port = url.port,
           !((scheme == "http" && port == 80) || (scheme == "https" && port == 443)) {
            portPart = ":\(port)"
        } else {
            portPart = ""
        }
        return "\(scheme)://\(host)\(portPart)"
    }

    private static func bundledHostedPins() -> [String: HostedPinEntry] {
        if let override = lock.withLock({ bundledPinsOverrideForTest }) {
            return override
        }
        if let cached = lock.withLock({ bundledPinsCache }) {
            return cached
        }
        var hosts: [String: HostedPinEntry] = [:]
        let candidates: [Bundle] = [Bundle.main] + Bundle.allBundles
        for bundle in candidates {
            if let url = bundle.url(forResource: "tno-pins", withExtension: "json"),
               let data = try? Data(contentsOf: url),
               let parsed = try? JSONDecoder().decode(TnoPinsFile.self, from: data) {
                for (k, v) in parsed.hosts {
                    hosts[k.lowercased()] = v
                }
                break
            }
        }
        lock.withLock { bundledPinsCache = hosts }
        return hosts
    }

    private static func ensureServerPinsLoaded() {
        if lock.withLock({ serverPinsLoaded }) { return }
        ioLock.lock()
        defer { ioLock.unlock() }
        let stored = KeychainStore.data(serverPinsAccount) ?? UserDefaults.standard.data(forKey: serverPinsAccount)
        let decoded = stored.flatMap { try? JSONDecoder().decode([String: ServerKeyPin].self, from: $0) } ?? [:]
        lock.withLock {
            if !serverPinsLoaded {
                for (k, v) in decoded where serverPins[k] == nil {
                    serverPins[k] = v
                }
                serverPinsLoaded = true
            }
        }
    }

    private static func persistServerPins(_ snapshot: [String: ServerKeyPin]) {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        guard let data = try? encoder.encode(snapshot) else { return }
        ioLock.lock()
        defer { ioLock.unlock() }
        KeychainStore.setData(data, for: serverPinsAccount)
        UserDefaults.standard.set(data, forKey: serverPinsAccount)
    }

    private static func ensurePinnedIssuerLoaded() {
        ensureServerPinsLoaded()
        if lock.withLock({ pinnedIssuerPublicKey != nil }) { return }
        ioLock.lock()
        defer { ioLock.unlock() }
        let stored = KeychainStore.data(pinnedIssuerAccount) ?? UserDefaults.standard.data(forKey: pinnedIssuerAccount)
        guard let stored, stored.count == 32 else { return }
        lock.withLock {
            if pinnedIssuerPublicKey == nil { pinnedIssuerPublicKey = stored }
        }
    }

    private static func persistPinnedIssuer(_ issuer32: Data) {
        guard issuer32.count == 32 else { return }
        ioLock.lock()
        defer { ioLock.unlock() }
        KeychainStore.setData(issuer32, for: pinnedIssuerAccount)
        UserDefaults.standard.set(issuer32, forKey: pinnedIssuerAccount)
    }

    /// Returns the active server-key pin for `baseURL`: either a populated hosted pin from
    /// `shared/tno-pins.json`, or a user-confirmed TOFU pin persisted for `canonicalOrigin(baseURL)`.
    static func activePin(for baseURL: URL = Network.baseURL) -> ServerKeyPin? {
        let host = (baseURL.host ?? "").lowercased()
        if let hosted = bundledHostedPins()[host] {
            // Primary first, then the backups: any one of them is an accepted issuer.
            let issuers = ([hosted.issuer_ed25519_b64u ?? ""] + (hosted.issuer_ed25519_backup_b64u ?? []))
                .filter { !$0.isEmpty }
            if let issuer = issuers.first {
                return ServerKeyPin(
                    issuerPublicKeyB64u: issuer,
                    recoveryXwingSha256Hex: hosted.recovery_xwing_sha256_hex?.lowercased(),
                    issuerBackupB64u: Array(issuers.dropFirst()),
                    recoveryBackupSha256Hex: (hosted.recovery_xwing_sha256_backup_hex ?? []).map { $0.lowercased() }
                )
            }
        }
        ensureServerPinsLoaded()
        let origin = canonicalOrigin(baseURL)
        return lock.withLock { serverPins[origin] }
    }

    /// The pinned issuer key equal to `issuer` (the primary or any backup), or nil when none is.
    private static func acceptedIssuer(_ pin: ServerKeyPin, matching issuer: Data) -> Data? {
        for b64u in [pin.issuerPublicKeyB64u] + (pin.issuerBackupB64u ?? []) {
            if let pinned = try? TnoCrypto.b64uDecode(b64u), pinned.count == 32,
               TnoCrypto.constantTimeEqual(pinned, issuer) {
                return pinned
            }
        }
        return nil
    }

    /// Every pinned recovery-key hash (the primary and the backups), lowercase hex.
    private static func acceptedRecoveryHashes(_ pin: ServerKeyPin) -> [String] {
        ([pin.recoveryXwingSha256Hex ?? ""] + (pin.recoveryBackupSha256Hex ?? []))
            .map { $0.lowercased() }
            .filter { !$0.isEmpty }
    }

    private static func recoveryHashAccepted(_ pin: ServerKeyPin, _ actualHex: String) -> Bool {
        acceptedRecoveryHashes(pin).contains {
            TnoCrypto.constantTimeEqual(Data($0.utf8), Data(actualHex.utf8))
        }
    }

    static func evaluateServerKeys(
        issuerPublicKey: Data,
        pubRecovery: Data?,
        baseURL: URL = Network.baseURL
    ) throws -> ServerPinStatus {
        guard issuerPublicKey.count == 32 else {
            throw TnoCryptoError.invalidInput("invalid issuer public key length")
        }
        if let pubRecovery, pubRecovery.count != TnoCrypto.xwingPkLen {
            throw TnoCryptoError.invalidInput("invalid pub_recovery length")
        }
        let recHex = pubRecovery.map { TnoCrypto.bytesToHex(TnoCrypto.sha256($0)).lowercased() }
        if let pin = activePin(for: baseURL) {
            guard acceptedIssuer(pin, matching: issuerPublicKey) != nil else {
                return .mismatch(pinMismatchMessage)
            }
            if !acceptedRecoveryHashes(pin).isEmpty, let recHex, !recoveryHashAccepted(pin, recHex) {
                return .mismatch(pinMismatchMessage)
            }
            // Decision D: a first-use pin confirmed before this server offered a recovery key.
            // The person confirms the new fingerprint (twin: Android checkServerKeyPin
            // RECOVERY_KEY_ADDED, web ensureServerKeysPinned). A bundled pin is never re-prompted.
            if acceptedRecoveryHashes(pin).isEmpty, let recHex, let pubRecovery,
               bundledHostedPins()[(baseURL.host ?? "").lowercased()] == nil {
                let fp = try TnoCrypto.serverKeyFingerprint(issuerPk: issuerPublicKey, pubRecovery: pubRecovery)
                return .needsConfirmation(
                    origin: canonicalOrigin(baseURL),
                    fingerprint: fp,
                    issuerPublicKey: issuerPublicKey,
                    recoverySha256Hex: recHex,
                    reason: .recoveryKeyAdded
                )
            }
            return .verified(pin)
        }
        // With no recovery key: the issuer key itself, as web and the server-fingerprint command show.
        let fp = try pubRecovery.map { try TnoCrypto.serverKeyFingerprint(issuerPk: issuerPublicKey, pubRecovery: $0) }
            ?? TnoCrypto.b64uEncode(issuerPublicKey)
        return .needsConfirmation(
            origin: canonicalOrigin(baseURL),
            fingerprint: fp,
            issuerPublicKey: issuerPublicKey,
            recoverySha256Hex: recHex,
            reason: .firstUse
        )
    }

    static func evaluateEpochOut(_ epochOut: VaultEpochOut, baseURL: URL = Network.baseURL) throws -> ServerPinStatus {
        guard let ep = parseEpochDict(epochOut.epoch) else {
            throw TnoCryptoError.invalidInput("invalid vault epoch")
        }
        let issuerPk = try TnoCrypto.b64uDecode(ep.issuerPublicKeyB64u)
        let pubRec: Data? = try epochOut.pub_recovery.flatMap { $0.isEmpty ? nil : try TnoCrypto.b64uDecode($0) }
        return try evaluateServerKeys(issuerPublicKey: issuerPk, pubRecovery: pubRec, baseURL: baseURL)
    }

    /// Persist a user-confirmed TOFU pin for `origin`. Refuses to overwrite a conflicting existing pin.
    static func confirmServerKeyPin(
        origin: String,
        issuerPublicKey: Data,
        pubRecovery: Data? = nil
    ) throws {
        if let pubRecovery, pubRecovery.count != TnoCrypto.xwingPkLen {
            throw TnoCryptoError.invalidInput("invalid pub_recovery length")
        }
        let recHex = pubRecovery.map { TnoCrypto.bytesToHex(TnoCrypto.sha256($0)).lowercased() }
        try confirmServerKeyPin(origin: origin, issuerPublicKey: issuerPublicKey, recoverySha256Hex: recHex)
    }

    static func confirmServerKeyPin(
        origin: String,
        issuerPublicKey: Data,
        recoverySha256Hex: String?
    ) throws {
        guard issuerPublicKey.count == 32 else {
            throw TnoCryptoError.invalidInput("invalid issuer public key length")
        }
        ensureServerPinsLoaded()
        let issuerB64 = TnoCrypto.b64uEncode(issuerPublicKey)
        let normRec = recoverySha256Hex?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let normalizedRec = (normRec?.isEmpty == false) ? normRec : nil
        let snapshot: [String: ServerKeyPin]? = try lock.withLock {
            if let existing = serverPins[origin] {
                let existingIssuer = try TnoCrypto.b64uDecode(existing.issuerPublicKeyB64u)
                guard TnoCrypto.constantTimeEqual(existingIssuer, issuerPublicKey) else {
                    throw VaultPinError.mismatch(pinMismatchMessage)
                }
                if let exp = existing.recoveryXwingSha256Hex?.lowercased(), !exp.isEmpty,
                   let got = normalizedRec,
                   !TnoCrypto.constantTimeEqual(Data(exp.utf8), Data(got.utf8)) {
                    throw VaultPinError.mismatch(pinMismatchMessage)
                }
                if existing.recoveryXwingSha256Hex == nil, let got = normalizedRec {
                    serverPins[origin] = ServerKeyPin(issuerPublicKeyB64u: existing.issuerPublicKeyB64u, recoveryXwingSha256Hex: got)
                    pinnedIssuerPublicKey = issuerPublicKey
                    return serverPins
                }
                return nil
            }
            serverPins[origin] = ServerKeyPin(issuerPublicKeyB64u: issuerB64, recoveryXwingSha256Hex: normalizedRec)
            pinnedIssuerPublicKey = issuerPublicKey
            return serverPins
        }
        if let snapshot {
            persistServerPins(snapshot)
            persistPinnedIssuer(issuerPublicKey)
        }
    }

    /// Hard-verify `pub_recovery` against the active pin before sealing any recovery escrow blob.
    static func verifyRecoveryKeyAgainstPin(_ pubRecovery: Data, baseURL: URL = Network.baseURL) throws {
        guard pubRecovery.count == TnoCrypto.xwingPkLen else {
            throw TnoCryptoError.invalidInput("invalid pub_recovery length")
        }
        guard let pin = activePin(for: baseURL) else {
            throw VaultPinError.unconfirmed(origin: canonicalOrigin(baseURL), fingerprint: "")
        }
        // Fails closed: a pin with no recovery hash at all (primary or backup) accepts none.
        let actualHex = TnoCrypto.bytesToHex(TnoCrypto.sha256(pubRecovery)).lowercased()
        guard recoveryHashAccepted(pin, actualHex) else {
            throw VaultPinError.mismatch(pinMismatchMessage)
        }
    }

    static func currentClockSkewSecForTest() -> Int64 { lock.withLock { clockSkewSec } }
    static func currentEpochForTest() -> TnoCrypto.SignedGrantEpochWire? { lock.withLock { currentEpoch } }
    static func pinnedIssuerForTest(baseURL: URL = Network.baseURL) -> Data? {
        guard let pin = activePin(for: baseURL) else { return nil }
        return try? TnoCrypto.b64uDecode(pin.issuerPublicKeyB64u)
    }
    static func setBundledPinsOverrideForTest(_ pins: [String: HostedPinEntry]?) {
        lock.withLock { bundledPinsOverrideForTest = pins }
    }
    /// Test-only helper to clear persisted server-key pins between isolated unit tests.
    /// Production logout (`clearAll()`) MUST NEVER clear server-key pins.
    static func resetPinsForTest() {
        lock.withLock {
            pinnedIssuerPublicKey = nil
            serverPins.removeAll()
            serverPinsLoaded = false
            bundledPinsCache = nil
            bundledPinsOverrideForTest = nil
        }
        ioLock.lock()
        KeychainStore.remove(pinnedIssuerAccount)
        KeychainStore.remove(serverPinsAccount)
        UserDefaults.standard.removeObject(forKey: pinnedIssuerAccount)
        UserDefaults.standard.removeObject(forKey: serverPinsAccount)
        ioLock.unlock()
    }

    static func cacheEpoch(
        _ epoch: TnoCrypto.SignedGrantEpochWire,
        dateHeader: String? = nil,
        baseURL: URL = Network.baseURL
    ) {
        guard let pin = activePin(for: baseURL),
              let epochIssuer = try? TnoCrypto.b64uDecode(epoch.issuerPublicKeyB64u),
              let pinnedIssuer = acceptedIssuer(pin, matching: epochIssuer) else { return }
        let localNow = Int64(Date().timeIntervalSince1970)
        let serverSec = parseHttpDateSec(dateHeader)
        let curSkew = lock.withLock { clockSkewSec }
        let candidateSkew: Int64
        if let serverSec {
            candidateSkew = min(maxClockSkewSec, max(-maxClockSkewSec, serverSec - localNow))
        } else {
            candidateSkew = curSkew
        }
        let effectiveNow = UInt64(max(0, localNow + candidateSkew))
        guard (try? TnoCrypto.verifyGrantEpoch(epoch, pinnedIssuerPublicKey: pinnedIssuer, nowSec: effectiveNow)) != nil else {
            return
        }
        lock.lock()
        if let cur = currentEpoch,
           epoch.issuedAt <= UInt64.max - maxEpochRollbackSec,
           epoch.issuedAt + maxEpochRollbackSec < cur.issuedAt {
            lock.unlock()
            return
        }
        pinnedIssuerPublicKey = pinnedIssuer
        currentEpoch = epoch
        if serverSec != nil {
            clockSkewSec = candidateSkew
        }
        lock.unlock()
    }

    static func cacheEpochFromHeader(_ rawJson: String?, dateHeader: String? = nil, baseURL: URL = Network.baseURL) {
        guard let rawJson, let data = rawJson.data(using: .utf8),
              let ep = try? JSONDecoder().decode(TnoCrypto.SignedGrantEpochWire.self, from: data) else { return }
        cacheEpoch(ep, dateHeader: dateHeader, baseURL: baseURL)
    }

    /// Shown when key material arrives from a server whose keys could not be checked.
    /// TWIN: Android VaultCustody.kt `PIN_UNVERIFIED_MESSAGE` (same words).
    static let serverKeysUnverifiedMessage = "Couldn't check that this is the right DossierMD server. Try again."

    /// A key bundle came with no epoch, an epoch whose issuer is not pinned for this server, or an
    /// epoch whose signature does not verify: nothing was stored. TWIN: Android `ServerKeyUnverifiedException`.
    struct ServerKeyUnverifiedError: LocalizedError, Equatable {
        var errorDescription: String? { VaultCustody.serverKeysUnverifiedMessage }
    }

    /// The server's fresh epoch lies outside its validity window by THIS device's clock: the date
    /// or time here is wrong, not the server's keys. Still a refusal; only the copy differs.
    /// TWIN: Android `DeviceClockWrongException`, web `api.ts` `verifyServerKeys`.
    struct DeviceClockWrongError: LocalizedError, Equatable {
        var errorDescription: String? { DEVICE_CLOCK_WRONG }
    }

    /// True when the device clock (corrected by any server-date skew already learnt) puts `epoch`
    /// outside its validity window — the same ±300 s grace `verifyGrantEpoch` allows.
    static func deviceClockRefusesEpoch(_ epoch: TnoCrypto.SignedGrantEpochWire) -> Bool {
        guard epoch.issuedAt <= UInt64(Int64.max), epoch.expiresAt <= UInt64(Int64.max) else { return false }
        let skew = lock.withLock { clockSkewSec }
        return epochOutsideDeviceClock(Int64(Date().timeIntervalSince1970) + skew,
                                       Int64(epoch.issuedAt), Int64(epoch.expiresAt))
    }

    /// (fail closed): the same checks sign-in runs before an epoch is trusted — a pin exists for
    /// `baseURL` (shipped or confirmed), the epoch's issuer is one of its accepted keys, and the
    /// epoch's Ed25519 signature verifies under that key inside its validity window.
    private static func epochIsPinnedAndSigned(_ epoch: TnoCrypto.SignedGrantEpochWire?, baseURL: URL) -> Bool {
        guard let epoch, let pin = activePin(for: baseURL),
              let issuer = try? TnoCrypto.b64uDecode(epoch.issuerPublicKeyB64u),
              let pinned = acceptedIssuer(pin, matching: issuer) else { return false }
        let skew = lock.withLock { clockSkewSec }
        let nowSec = UInt64(max(0, Int64(Date().timeIntervalSince1970) + skew))
        return (try? TnoCrypto.verifyGrantEpoch(epoch, pinnedIssuerPublicKey: pinned, nowSec: nowSec)) != nil
    }

    /// Hold key bundles for the signed-in server. Throws ``ServerKeyUnverifiedError`` and stores
    /// nothing unless `epoch` passes ``epochIsPinnedAndSigned(_:baseURL:)``.
    static func storeBundles(
        _ incoming: [TnoCrypto.VaultKeyBundle],
        epoch: TnoCrypto.SignedGrantEpochWire?,
        appLockEnabled: Bool = false,
        baseURL: URL = Network.baseURL
    ) throws {
        guard let epoch, epochIsPinnedAndSigned(epoch, baseURL: baseURL) else {
            throw ServerKeyUnverifiedError()
        }
        cacheEpoch(epoch, baseURL: baseURL)
        lock.lock()
        for b in incoming {
            bundles[b.familyId.lowercased()] = b
        }
        lock.unlock()
        for b in incoming where b.dkPrivate != nil { PrivateOmitted.shared.keyArrived(b.familyId) }

        if appLockEnabled {
            deleteHardwareBackgroundWrap()
        } else {
            persistCurrentHardwareWrap()
        }
        for b in incoming { VaultUnlockPrompt.shared.held(b.familyId, epoch: b.keyEpoch) }
    }

    /// The keys this phone made for a key change that is now done (`FamilyKeyChange`), so it does
    /// not have to ask for the password again. TWIN: Android `adoptChangedFamilyKeys`.
    static func adoptChangedFamilyKeys(
        userId: String, bundle: TnoCrypto.VaultKeyBundle, appLockEnabled: Bool, baseURL: URL = Network.baseURL
    ) throws {
        if let held = heldKeyEpoch(bundle.familyId), held >= bundle.keyEpoch { return }
        try storeBundles([bundle], epoch: lock.withLock { currentEpoch }, appLockEnabled: appLockEnabled, baseURL: baseURL)
        raiseKeyEpochFloors(userId, [bundle])
    }

    static func hasBundle(_ familyId: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return bundles[familyId.lowercased()] != nil
    }

    /// Set only by a demo sign-in. The phones have none (the public demo is web-only), so in the
    /// app this stays false and `demo_bundles` are never read. TWIN: web `isDemoSession`.
    static var acceptDemoBundles = false

    /// Per login, the highest key epoch adopted for each family on this device: ids and numbers
    /// only, in `UserDefaults`, kept across sign-out (``clearAll`` leaves it).
    /// TWIN: web `KEY_EPOCH_FLOOR_PREFIX`, Android `FLOOR_PREFS_NAME`.
    static let keyEpochFloorKey = "dm_tno_key_epoch_floor_v1"

    static func keyEpochFloor(_ userId: String, _ familyId: String) -> Int? {
        let floors = UserDefaults.standard.dictionary(forKey: keyEpochFloorKey) as? [String: Int]
        return floors?["\(userId.lowercased())|\(familyId.lowercased())"]
    }

    private static func raiseKeyEpochFloors(_ userId: String, _ bundles: [TnoCrypto.VaultKeyBundle]) {
        var floors = (UserDefaults.standard.dictionary(forKey: keyEpochFloorKey) as? [String: Int]) ?? [:]
        for b in bundles {
            let key = "\(userId.lowercased())|\(b.familyId.lowercased())"
            floors[key] = max(floors[key] ?? 0, b.keyEpoch)
        }
        UserDefaults.standard.set(floors, forKey: keyEpochFloorKey)
    }

    /// The key epoch of the bundle held for `familyId`, or nil when none is held.
    static func heldKeyEpoch(_ familyId: String) -> Int? {
        lock.withLock { bundles[familyId.lowercased()]?.keyEpoch }
    }

    /// After a 428 `vault_key_epoch_mismatch`: take ONE family's newer bundle from a fresh
    /// `GET /auth/vault-keys`, through ``unlockFromVaultKeys(_:muk:appLockEnabled:baseURL:onlyFamily:)``
    /// (the unlock path: the same pin, epoch, signature and AAD checks, no second unwrap). True only
    /// when a bundle at a HIGHER key epoch than the one held is held afterwards; a lower one is
    /// never taken, and no other family's bundle is touched.
    ///
    /// The user's private keys are not kept after sign-in (only family bundles are), so this can
    /// take only a bundle the server sends unwrapped (`demo_bundles`), and only in a demo session
    /// (``acceptDemoBundles``): a member's wrap needs the unlock key, which only a sign-in has.
    /// Otherwise it answers false, the caller fails with `VAULT_KEYS_CHANGED` and the app asks for
    /// the password (`VaultUnlockPrompt`).
    /// TWIN: Android security/VaultCustody.kt, same name.
    static func refreshFamilyBundle(
        _ vaultKeys: VaultKeysOut, familyId: String, appLockEnabled: Bool = false, baseURL: URL = Network.baseURL
    ) -> Bool {
        let fid = familyId.lowercased()
        let before = heldKeyEpoch(fid)
        guard (try? unlockFromVaultKeys(vaultKeys, muk: nil, appLockEnabled: appLockEnabled,
                                        baseURL: baseURL, onlyFamily: fid)) != nil,
              let after = heldKeyEpoch(fid) else { return false }
        return before.map { after > $0 } ?? true
    }

    static func getUnlockedTier1ForEscrow(_ familyId: String) -> (dkStandard: Data, privVaultSeed: Data)? {
        lock.withLock {
            guard let b = bundles[familyId.lowercased()], let pv = b.privVaultSeed else { return nil }
            return (b.dkStandard, pv)
        }
    }

    /// After an email change the server marks the owner's 72-hour recovery copies out of date
    /// (`recovery_escrow_stale`): the recovery service checks a hold against the address a copy
    /// was sealed with. Seal each one again under the current address from the keys this device
    /// holds, and `send` it (`POST /auth/strict-tno` with only `recovery_hsm_wrapped`). A family
    /// this device has not unlocked, or a recovery key that is not pinned, is skipped: the
    /// Security screen says the copy needs updating. Never throws; returns how many copies were
    /// sealed again.
    /// TWIN: web `lib/vaultCustody.ts` `resealStaleRecoveryCopies`, Android `VaultCustody.resealStaleRecoveryCopies`.
    @discardableResult
    static func resealStaleRecoveryCopies(
        _ vaultKeys: VaultKeysOut,
        baseURL: URL,
        email: () async throws -> String,
        pubRecovery: () async throws -> String?,
        send: (StrictTnoIn) async throws -> Void
    ) async -> Int {
        let stale = (vaultKeys.family_keys ?? []).filter { $0.recovery_escrow_stale == true }
        if stale.isEmpty { return 0 }
        var resealed = 0
        do {
            guard let pubRecB64 = try await pubRecovery(), !pubRecB64.isEmpty else { return 0 }
            let pubRec = try TnoCrypto.b64uDecode(pubRecB64)
            try verifyRecoveryKeyAgainstPin(pubRec, baseURL: baseURL)
            let address = try await email()
            for fk in stale {
                // An older key would make a recovery copy that opens nothing.
                guard heldKeyEpoch(fk.family_id) == fk.key_epoch,
                      let tier1 = getUnlockedTier1ForEscrow(fk.family_id) else { continue }
                let sealed = try TnoCrypto.sealTier1ToRecovery(
                    pubRecovery: pubRec,
                    familyId: fk.family_id,
                    ownerUserId: vaultKeys.user_id,
                    ownerEmail: address,
                    dkStandard: tier1.dkStandard,
                    privVaultSeed: tier1.privVaultSeed
                )
                try await send(StrictTnoIn(family_id: fk.family_id, recovery_hsm_wrapped: TnoCrypto.b64uEncode(sealed)))
                resealed += 1
            }
        } catch {
            // Left out of date: the next sign-in tries again, and the Security screen says so.
        }
        return resealed
    }

    /// The family keys a device-sealed outward share needs (ADR-0061): DK_Standard
    /// (and DK_Private when held) to seal schedule / emergency keys, and the vault seed whose
    /// X-Wing keypair opens a released emergency share. Nil when this device holds no bundle.
    /// TWIN: Android `VaultCustody.outwardFamilyKeys`. Callers keep the copies in locals only.
    struct OutwardFamilyKeys {
        let dkStandard: Data
        let dkPrivate: Data?
        let vaultSeed: Data?
    }

    static func outwardFamilyKeys(_ familyId: String) -> OutwardFamilyKeys? {
        lock.withLock {
            guard let b = bundles[familyId.lowercased()] else { return nil }
            return OutwardFamilyKeys(dkStandard: b.dkStandard, dkPrivate: b.dkPrivate, vaultSeed: b.privVaultSeed)
        }
    }

    /// `now` is a test seam (epoch seconds); production passes nothing.
    static func stashPendingTwofaMuk(_ muk: Data, challenge: String? = nil, now: TimeInterval = Date().timeIntervalSince1970) {
        lock.withLock {
            pendingTwofaMuk = muk
            pendingTwofaChallenge = challenge
            pendingTwofaExpiresAt = now + pendingTwofaLifetimeSec
        }
    }

    /// Whether ``consumePendingTwofaMuk`` would still hand over the key for `challenge`; consumes nothing.
    /// TWIN: Android hasPendingTwofaMuk.
    static func hasPendingTwofaMuk(challenge: String, now: TimeInterval = Date().timeIntervalSince1970) -> Bool {
        lock.withLock {
            pendingTwofaMuk != nil && now <= pendingTwofaExpiresAt &&
                (pendingTwofaChallenge == nil || pendingTwofaChallenge == challenge)
        }
    }

    static func consumePendingTwofaMuk(challenge: String? = nil, now: TimeInterval = Date().timeIntervalSince1970) -> Data? {
        lock.withLock {
            guard let held = pendingTwofaMuk else { return nil }
            let exp = pendingTwofaExpiresAt
            let expectedChallenge = pendingTwofaChallenge
            pendingTwofaMuk = nil
            pendingTwofaChallenge = nil
            pendingTwofaExpiresAt = 0
            if now > exp ||
                (challenge != nil && expectedChallenge != nil && challenge != expectedChallenge) {
                return nil
            }
            return held
        }
    }

    static func clearPendingTwofaMuk() {
        lock.withLock {
            pendingTwofaMuk = nil
            pendingTwofaChallenge = nil
            pendingTwofaExpiresAt = 0
        }
    }

    static func buildSecretKeyRebind(
        familyId: String,
        strictTno: Bool,
        oldMuk: Data,
        password: String,
        email: String,
        newSecretKey: String,
        blindScalar: TnoCrypto.BigUInt,
        evaluatedElementB64: String,
        serverPublicKeyB64: String,
        credVersion: Int,
        vaultKeys: VaultKeysOut,
        rebindCeremonyId: String? = nil,
        rebindKe3: String? = nil
    ) throws -> StrictTnoIn {
        // The server cannot see it: an empty password would silently become the account's password.
        guard !password.isEmpty else { throw TnoCryptoError.invalidInput("No password") }
        guard let wrappedUk = vaultKeys.wrapped_user_keys, !wrappedUk.isEmpty else {
            throw TnoCryptoError.invalidInput("No TNO v3 user key bundle")
        }
        let (xwingSeed, edSeed) = try TnoCrypto.unwrapUserPrivateBundle(
            muk: oldMuk,
            wrapped: try TnoCrypto.b64uDecode(wrappedUk),
            userId: vaultKeys.user_id
        )
        let vkJournal: Data
        if let wj = vaultKeys.wrapped_vk_journal, !wj.isEmpty {
            vkJournal = try TnoCrypto.unwrapVkJournal(
                muk: oldMuk,
                wrapped: try TnoCrypto.b64uDecode(wj),
                userId: vaultKeys.user_id
            )
        } else {
            vkJournal = try TnoCrypto.deriveFallbackVkJournal(xwingSeed: xwingSeed, userId: vaultKeys.user_id)
        }
        let (regRecord, newMuk) = try TnoCrypto.opaqueClientFinishRegistration(
            password: password,
            blindScalar: blindScalar,
            evaluatedElement: try TnoCrypto.b64uDecode(evaluatedElementB64),
            serverPublicKey: try TnoCrypto.b64uDecode(serverPublicKeyB64),
            userIdentity: email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
            secretKey: newSecretKey.trimmingCharacters(in: .whitespacesAndNewlines)
        )
        let rewrappedUk = try TnoCrypto.wrapUserPrivateBundle(
            muk: newMuk,
            xwingSeed: xwingSeed,
            ed25519Seed: edSeed,
            userId: vaultKeys.user_id
        )
        let rewrappedJk = try TnoCrypto.wrapVkJournal(
            muk: newMuk,
            vkJournal: vkJournal,
            userId: vaultKeys.user_id
        )
        return StrictTnoIn(
            family_id: familyId,
            strict_tno: strictTno,
            rebind_ceremony_id: rebindCeremonyId,
            rebind_ke3: rebindKe3,
            opaque_record: TnoCrypto.b64uEncode(regRecord),
            cred_version: credVersion,
            wrapped_user_keys: TnoCrypto.b64uEncode(rewrappedUk),
            wrapped_vk_journal: TnoCrypto.b64uEncode(rewrappedJk),
            has_secret_key: true
        )
    }

    /// Builds an `X-Vault-Grant` header strictly for `familyId`, or without one for the family
    /// addressed by `rawPath`.
    /// Requires a verified server-key pin for `baseURL` (populated hosted pin or user-confirmed TOFU pin).
    ///
    /// Default grants carry ONLY `dk_standard` (`flags = 0x00`, or `0x08` from a phone that holds no
    /// private key, so lists leave private entries out instead of asking for it). Private keys (`0x01`) and
    /// blind-ingest seeds (`0x02`) are attached only on a re-send of the same request after a matching
    /// `428` (`vault_private_key_required` / `vault_pending_batches`).
    static func grantHeaderForRequest(
        rawPath: String,
        method: String,
        bearerToken: String,
        baseURL: URL = Network.baseURL,
        includePrivate: Bool = false,
        includeBlindSeeds: Bool = false,
        familyId: String? = nil
    ) -> String? {
        let fid = familyId?.lowercased() ?? familyIdFromPath(rawPath)
        guard let fid, let bundle = lock.withLock({ bundles[fid] }) else { return nil }
        if includePrivate, bundle.dkPrivate == nil { return nil }
        if includeBlindSeeds, bundle.privVaultSeed == nil { return nil }
        let scopedBundle = TnoCrypto.VaultKeyBundle(
            familyId: bundle.familyId,
            keyEpoch: bundle.keyEpoch,
            dkStandard: bundle.dkStandard,
            dkPrivate: includePrivate ? bundle.dkPrivate : nil,
            privVaultSeed: includeBlindSeeds ? bundle.privVaultSeed : nil,
            privVaultPrivateSeed: (includePrivate && includeBlindSeeds) ? bundle.privVaultPrivateSeed : nil,
            noPrivateKey: bundle.dkPrivate == nil
        )
        return sealForServer(scopedBundle, rawPath: rawPath, method: method, bearerToken: bearerToken, baseURL: baseURL)
    }

    /// `bundle` sealed to this server's verified epoch key for exactly this one request.
    /// TWIN: Android `sealForServer`.
    static func sealForServer(
        _ bundle: TnoCrypto.VaultKeyBundle, rawPath: String, method: String, bearerToken: String,
        baseURL: URL = Network.baseURL
    ) -> String? {
        guard !bearerToken.isEmpty, let pin = activePin(for: baseURL) else { return nil }
        let (held, skew) = lock.withLock { (currentEpoch, clockSkewSec) }
        guard let epoch = held else { return nil }
        // The epoch's signer must be one of this server's pinned issuers (primary or a backup).
        guard let epochIssuer = try? TnoCrypto.b64uDecode(epoch.issuerPublicKeyB64u),
              let pinned = acceptedIssuer(pin, matching: epochIssuer) else { return nil }
        let nowSec = max(0, Int64(Date().timeIntervalSince1970) + skew)
        return try? TnoCrypto.sealVaultGrant(
            epoch: epoch,
            bundle: bundle,
            bearerToken: bearerToken,
            method: method,
            path: canonicalApiPath(rawPath),
            timestamp: UInt64(nowSec),
            pinnedIssuerPublicKey: pinned
        )
    }

    static func prepareRequestHeaders(
        rawPath: String,
        method: String,
        bearerToken: String,
        baseURL: URL = Network.baseURL,
        includePrivate: Bool = false,
        includeBlindSeeds: Bool = false
    ) -> [String: String] {
        guard let grant = grantHeaderForRequest(
            rawPath: rawPath,
            method: method,
            bearerToken: bearerToken,
            baseURL: baseURL,
            includePrivate: includePrivate,
            includeBlindSeeds: includeBlindSeeds
        ) else {
            return [:]
        }
        return ["X-Vault-Grant": grant]
    }

    static func lockInMemory() {
        lock.lock()
        bundles.removeAll()
        journalKeys.removeAll()
        pendingTwofaMuk = nil
        pendingTwofaChallenge = nil
        pendingTwofaExpiresAt = 0
        lock.unlock()
    }

    /// Wipes session vault material on logout. Server-key pins (`serverPinsAccount` /
    /// `pinnedIssuerAccount`) deliberately survive logout.
    /// A new sign-in sets `newSignIn`. It keeps the server's epoch and clock offset, just checked:
    /// storing the new keys needs the offset on a phone with a wrong clock. It keeps the
    /// password-never-sent mark too: every sign-in sets it, and if this one's credential can't be
    /// written, the account still on the phone needs it.
    static func clearAll(newSignIn: Bool = false) {
        lock.lock()
        bundles.removeAll()
        journalKeys.removeAll()
        pendingTwofaMuk = nil
        pendingTwofaChallenge = nil
        pendingTwofaExpiresAt = 0
        if !newSignIn {
            currentEpoch = nil
            clockSkewSec = 0
        }
        lock.unlock()
        PrivateOmitted.shared.clear()
        ioLock.lock()
        _ = SecItemDelete(hwKeyQuery() as CFDictionary)
        KeychainStore.remove(hwBlobAccount)
        UserDefaults.standard.removeObject(forKey: hwBlobAccount)
        ioLock.unlock()
    }

    static func storeJournalKey(_ userId: String, vkJournal: Data, persistWrap: Bool = false, appLockEnabled: Bool = false) {
        guard vkJournal.count == 32, !userId.isEmpty else { return }
        lock.lock()
        journalKeys[userId.lowercased()] = vkJournal
        lock.unlock()
        if persistWrap {
            if appLockEnabled {
                deleteHardwareBackgroundWrap()
            } else {
                persistCurrentHardwareWrap()
            }
        }
    }

    static func hasJournalKey(_ userId: String) -> Bool {
        lock.withLock { journalKeys[userId.lowercased()] != nil }
    }

    static func encryptJournalText(
        authorUserId: String,
        entryDateIso: String,
        plaintext: String,
        familyId: String,
        memberId: String
    ) -> String? {
        guard !authorUserId.isEmpty, !plaintext.isEmpty else { return nil }
        guard let vk = lock.withLock({ journalKeys[authorUserId.lowercased()] }) else { return nil }
        return try? TnoCrypto.encryptJournalProse(
            vkJournal: vk,
            text: plaintext,
            authorUserId: authorUserId,
            entryDateIso: entryDateIso,
            familyId: familyId,
            memberId: memberId
        )
    }

    /// `familyId` and `entryId` open an entry that an earlier version edited.
    static func openJournalText(
        authorUserId: String,
        entryDateIso: String,
        encryptedTextB64: String,
        familyId: String? = nil,
        entryId: String? = nil
    ) -> TnoCrypto.OpenedJournal? {
        guard !authorUserId.isEmpty, !encryptedTextB64.isEmpty else { return nil }
        guard let vk = lock.withLock({ journalKeys[authorUserId.lowercased()] }) else { return nil }
        return try? TnoCrypto.decryptJournalProse(
            vkJournal: vk,
            encryptedTextB64: encryptedTextB64,
            authorUserId: authorUserId,
            entryDateIso: entryDateIso,
            familyId: familyId,
            entryId: entryId
        )
    }

    static func decryptJournalText(
        authorUserId: String,
        entryDateIso: String,
        encryptedTextB64: String,
        familyId: String? = nil,
        entryId: String? = nil
    ) -> String? {
        openJournalText(
            authorUserId: authorUserId, entryDateIso: entryDateIso, encryptedTextB64: encryptedTextB64, familyId: familyId, entryId: entryId
        )?.text
    }

    /// The entry with its words, and whether they were sealed for this journal. `familyId` and
    /// `memberId` are the ones the app asked for, never the row's own.
    static func decryptJournalEntry(_ entry: JournalEntryOut, familyId: String, memberId: String) -> JournalEntryOut {
        guard entry.text.isEmpty,
              let enc = entry.encrypted_text, !enc.isEmpty,
              let uid = entry.author_user_id, !uid.isEmpty else {
            return entry
        }
        guard let opened = openJournalText(
            authorUserId: uid, entryDateIso: entry.entry_date, encryptedTextB64: enc, familyId: familyId, entryId: entry.id
        ) else { return entry }
        var copy = entry
        copy.text = opened.text
        copy.words_from_here = opened.writtenIn(familyId, memberId)
        return copy
    }

    // MARK: - Keychain Background Custody (Mode A) & Mode B Envelope

    private struct StoredCustodyPayload: Codable {
        let epoch: TnoCrypto.SignedGrantEpochWire?
        let bundles: [TnoCrypto.VaultKeyBundle]
        var journalKeys: [String: Data]? = nil
        var pinnedIssuerPublicKey: Data? = nil
    }

    private static func snapshotPayloadLocked() -> StoredCustodyPayload? {
        guard !bundles.isEmpty || !journalKeys.isEmpty else { return nil }
        let sortedBundles = bundles.values.sorted { $0.familyId < $1.familyId }
        return StoredCustodyPayload(
            epoch: currentEpoch,
            bundles: sortedBundles,
            journalKeys: journalKeys,
            pinnedIssuerPublicKey: pinnedIssuerPublicKey
        )
    }

    /// Mode B: export active vault keys + `VK_Journal` into the `AppLock` / `PinLock` credential envelope.
    static func exportForAppLock() -> String? {
        guard let payload = lock.withLock({ snapshotPayloadLocked() }) else { return nil }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        guard let plain = try? encoder.encode(payload) else { return nil }
        return TnoCrypto.b64uEncode(plain)
    }

    /// Mode B: restore active vault keys + `VK_Journal` from the unlocked `AppLock` / `PinLock` credential envelope.
    @discardableResult
    static func restoreFromAppLock(_ encoded: String?) -> Bool {
        guard let encoded, !encoded.isEmpty,
              let plain = try? TnoCrypto.b64uDecode(encoded),
              let decoded = try? JSONDecoder().decode(StoredCustodyPayload.self, from: plain) else {
            return false
        }
        ensurePinnedIssuerLoaded()
        restorePayloadIntoMemory(decoded)
        return true
    }

    private static func restorePayloadIntoMemory(_ decoded: StoredCustodyPayload) {
        if let rawPin = decoded.pinnedIssuerPublicKey, rawPin.count == 32 {
            var newlyPinned = false
            lock.withLock {
                if pinnedIssuerPublicKey == nil {
                    pinnedIssuerPublicKey = rawPin
                    newlyPinned = true
                }
            }
            if newlyPinned { persistPinnedIssuer(rawPin) }
        }
        if let ep = decoded.epoch { cacheEpoch(ep) }
        lock.lock()
        for b in decoded.bundles { bundles[b.familyId.lowercased()] = b }
        for (uid, vk) in decoded.journalKeys ?? [:] where vk.count == 32 {
            journalKeys[uid.lowercased()] = vk
        }
        lock.unlock()
    }

    private static func hwKeyQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: KeychainStore.service,
            kSecAttrAccount as String: hwKeyAccount,
        ]
    }

    private static func getOrCreateHwKey() -> Data? {
        var readQ = hwKeyQuery()
        readQ[kSecReturnData as String] = true
        readQ[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        if SecItemCopyMatching(readQ as CFDictionary, &item) == errSecSuccess,
           let d = item as? Data, d.count == 32 {
            return d
        }
        let fresh = TnoCrypto.randomBytes(32)
        var addQ = hwKeyQuery()
        addQ[kSecValueData as String] = fresh
        addQ[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        _ = SecItemDelete(hwKeyQuery() as CFDictionary)
        return SecItemAdd(addQ as CFDictionary, nil) == errSecSuccess ? fresh : nil
    }

    static func persistCurrentHardwareWrap() {
        ioLock.lock()
        defer { ioLock.unlock() }
        guard let payload = lock.withLock({ snapshotPayloadLocked() }),
              let key = getOrCreateHwKey(),
              let plain = try? JSONEncoder().encode(payload) else { return }
        let nonce = TnoCrypto.randomBytes(12)
        guard let ct = try? TnoCrypto.aesGcmEncrypt(key: key, nonce: nonce, plaintext: plain, aad: Data("dm-ios-hw-custody-v1".utf8)) else { return }
        KeychainStore.setData(nonce + ct, for: hwBlobAccount)
    }

    @discardableResult
    static func restoreHardwareBackgroundWrap() -> Bool {
        ensurePinnedIssuerLoaded()
        if lock.withLock({ !bundles.isEmpty || !journalKeys.isEmpty }) { return true }
        ioLock.lock()
        defer { ioLock.unlock() }
        if lock.withLock({ !bundles.isEmpty || !journalKeys.isEmpty }) { return true }
        guard let blob = KeychainStore.data(hwBlobAccount), blob.count > 28 else { return false }
        var readQ = hwKeyQuery()
        readQ[kSecReturnData as String] = true
        readQ[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(readQ as CFDictionary, &item) == errSecSuccess,
              let key = item as? Data, key.count == 32 else { return false }
        guard let plain = try? TnoCrypto.aesGcmDecrypt(
            key: key,
            nonce: Data(blob[0..<12]),
            ciphertextAndTag: Data(blob[12..<blob.count]),
            aad: Data("dm-ios-hw-custody-v1".utf8)
        ), let decoded = try? JSONDecoder().decode(StoredCustodyPayload.self, from: plain) else { return false }
        restorePayloadIntoMemory(decoded)
        return true
    }

    static func deleteHardwareBackgroundWrap() {
        ioLock.lock()
        defer { ioLock.unlock() }
        _ = SecItemDelete(hwKeyQuery() as CFDictionary)
        KeychainStore.remove(hwBlobAccount)
        UserDefaults.standard.removeObject(forKey: hwBlobAccount)
    }

    // MARK: - OPAQUE v3 Unlock & Registration Helpers

    /// One family's keys out of the copy sealed to this login: the signature over the context and the
    /// wrap, the unwrap itself, then the public keys they must match. Throws on any of them.
    /// TWIN: web `openFamilyKeyWrap` ↔ Android `openFamilyKeyWrap`.
    private static func openFamilyKeyWrap(
        _ fk: FamilyMemberKeyOut, userId: String, userKp: TnoCrypto.XWingKeyPair, ownEdPub: Data
    ) throws -> TnoCrypto.VaultKeyBundle {
        let aad = Data("fmk:v3:\(fk.family_id):\(userId):\(fk.key_epoch)".utf8)
        let wrappedBytes = try TnoCrypto.b64uDecode(fk.wrapped_vk)
        guard let sigB64 = fk.signature, !sigB64.isEmpty else {
            throw TnoCryptoError.authenticationFailed
        }
        let sigBytes = try TnoCrypto.b64uDecode(sigB64)
        guard sigBytes.count == 64 else {
            throw TnoCryptoError.authenticationFailed
        }
        let isSelfSigned = (fk.signer_user_id ?? "").isEmpty ||
            fk.signer_user_id?.lowercased() == userId.lowercased()
        let signerPubBytes: Data
        if isSelfSigned {
            if let sp = fk.signer_pub_user_sign, !sp.isEmpty {
                guard TnoCrypto.constantTimeEqual(try TnoCrypto.b64uDecode(sp), ownEdPub) else {
                    throw TnoCryptoError.authenticationFailed
                }
            }
            signerPubBytes = ownEdPub
        } else {
            guard let sp = fk.signer_pub_user_sign, !sp.isEmpty else {
                throw TnoCryptoError.authenticationFailed
            }
            signerPubBytes = try TnoCrypto.b64uDecode(sp)
        }
        let sigMsg = Data("dm-fmk-sig-v3|".utf8) + aad + Data("|".utf8) + wrappedBytes
        guard TnoCrypto.ed25519Verify(signerPubBytes, sigMsg, sigBytes) else {
            throw TnoCryptoError.authenticationFailed
        }
        let raw = try TnoCrypto.unwrapKeyFromXwing(
            recipientKeypair: userKp,
            wrapped: wrappedBytes,
            aad: aad
        )
        guard raw.count == 128 || raw.count == 64 else {
            throw TnoCryptoError.invalidInput("Invalid unwrapped FamilyMemberKey length")
        }
        let privVaultSeed = Data(raw[32..<64])
        if let pubVaultB64 = fk.pub_vault, !pubVaultB64.isEmpty {
            let pvKp = try TnoCrypto.xwingKeygenDerand(privVaultSeed)
            guard TnoCrypto.constantTimeEqual(pvKp.publicKey, try TnoCrypto.b64uDecode(pubVaultB64)) else {
                throw TnoCryptoError.authenticationFailed
            }
        }
        var privVaultPrivateSeed: Data?
        if raw.count == 128 {
            let seed = Data(raw[96..<128])
            if let pubVaultPrivB64 = fk.pub_vault_private, !pubVaultPrivB64.isEmpty {
                let pvpKp = try TnoCrypto.xwingKeygenDerand(seed)
                guard TnoCrypto.constantTimeEqual(pvpKp.publicKey, try TnoCrypto.b64uDecode(pubVaultPrivB64)) else {
                    throw TnoCryptoError.authenticationFailed
                }
            }
            privVaultPrivateSeed = seed
        }
        return TnoCrypto.VaultKeyBundle(
            familyId: fk.family_id,
            keyEpoch: fk.key_epoch,
            dkStandard: Data(raw[0..<32]),
            dkPrivate: raw.count == 128 ? Data(raw[64..<96]) : nil,
            privVaultSeed: privVaultSeed,
            privVaultPrivateSeed: privVaultPrivateSeed
        )
    }

    /// Opens what a `GET auth/vault-keys` answer seals to this login and returns how many families
    /// were stored. One family whose copy does not open (or fails any check) never blocks the others:
    /// nothing of it is stored, and its pages say so (`VaultUnlockPrompt.blockOf`) unless keys of that
    /// epoch are already held. A failure of the login's OWN keys fails the whole unlock.
    /// TWIN: web `unlockFromVaultKeys` ↔ Android `unlockFromVaultKeys`.
    @discardableResult
    static func unlockFromVaultKeys(
        _ vaultKeys: VaultKeysOut,
        muk: Data? = nil,
        appLockEnabled: Bool = false,
        baseURL: URL = Network.baseURL,
        // Set by `refreshFamilyBundle` only: unlock this one family (lowercased id) and leave every
        // other bundle as held; a bundle at a lower key epoch than the one held is dropped.
        onlyFamily: String? = nil
    ) throws -> Int {
        let epoch = parseEpochDict(vaultKeys.vault_epoch)
        // (fail closed): nothing is unwrapped or held before the server's epoch is pinned and
        // its signature verified (`storeBundles` checks again when the bundles land).
        guard epochIsPinnedAndSigned(epoch, baseURL: baseURL) else { throw ServerKeyUnverifiedError() }
        VaultUnlockPrompt.shared.note(vaultKeys)
        var unlocked: [TnoCrypto.VaultKeyBundle] = []
        var refused: [(family: String, epoch: Int)] = []

        // Unwrapped demo keys are taken only in a demo session (``acceptDemoBundles``), and never
        // for a family this answer also wraps to the login: a server must not swap a real
        // family's keys for ones it knows.
        let wrapped = Set((vaultKeys.family_keys ?? []).map { $0.family_id.lowercased() })
        for d in vaultKeys.demo_bundles ?? []
        where acceptDemoBundles && !wrapped.contains(d.family_id.lowercased())
            && (onlyFamily == nil || d.family_id.lowercased() == onlyFamily) {
            unlocked.append(TnoCrypto.VaultKeyBundle(
                familyId: d.family_id,
                keyEpoch: d.key_epoch,
                dkStandard: try TnoCrypto.b64uDecode(d.dk_standard),
                dkPrivate: try d.dk_private.map(TnoCrypto.b64uDecode),
                privVaultSeed: try d.priv_vault_seed.map(TnoCrypto.b64uDecode),
                privVaultPrivateSeed: try d.priv_vault_private_seed.map(TnoCrypto.b64uDecode)
            ))
        }

        if let muk, let wrappedUser = vaultKeys.wrapped_user_keys, !wrappedUser.isEmpty {
            let (xwingSeed, edSeed) = try TnoCrypto.unwrapUserPrivateBundle(
                muk: muk,
                wrapped: try TnoCrypto.b64uDecode(wrappedUser),
                userId: vaultKeys.user_id
            )
            let ownEdPub = try TnoCrypto.ed25519PublicKeyFromSeed(edSeed)
            if let pubSignB64 = vaultKeys.pub_user_sign, !pubSignB64.isEmpty {
                let serverPubSign = try TnoCrypto.b64uDecode(pubSignB64)
                guard TnoCrypto.constantTimeEqual(serverPubSign, ownEdPub) else {
                    throw TnoCryptoError.authenticationFailed
                }
            }
            let userKp = try TnoCrypto.xwingKeygenDerand(xwingSeed)
            let vkJournal: Data
            if let wrappedJk = vaultKeys.wrapped_vk_journal, !wrappedJk.isEmpty {
                vkJournal = try TnoCrypto.unwrapVkJournal(
                    muk: muk,
                    wrapped: try TnoCrypto.b64uDecode(wrappedJk),
                    userId: vaultKeys.user_id
                )
            } else {
                vkJournal = try TnoCrypto.deriveFallbackVkJournal(xwingSeed: xwingSeed, userId: vaultKeys.user_id)
            }
            storeJournalKey(vaultKeys.user_id, vkJournal: vkJournal, persistWrap: false, appLockEnabled: appLockEnabled)
            for fk in vaultKeys.family_keys ?? [] where onlyFamily == nil || fk.family_id.lowercased() == onlyFamily {
                do {
                    unlocked.append(try openFamilyKeyWrap(fk, userId: vaultKeys.user_id, userKp: userKp, ownEdPub: ownEdPub))
                } catch {
                    refused.append((fk.family_id, fk.key_epoch))
                }
            }
        }

        // No rollback: never a bundle older than the one held, or than the highest epoch this
        // login adopted for the family on this device (kept across sign-out).
        unlocked.removeAll { b in
            let floor = max(heldKeyEpoch(b.familyId) ?? 0, keyEpochFloor(vaultKeys.user_id, b.familyId) ?? 0)
            guard b.keyEpoch < floor else { return false }
            if onlyFamily == nil { refused.append((b.familyId, b.keyEpoch)) }
            return true
        }
        // Before the others are stored, while the sheet still answers for the family it asked about.
        for (family, epoch) in refused where (heldKeyEpoch(family) ?? 0) < epoch {
            VaultUnlockPrompt.shared.unreadable(family, epoch: epoch)
        }
        if !unlocked.isEmpty || muk != nil {
            try storeBundles(unlocked, epoch: epoch, appLockEnabled: appLockEnabled, baseURL: baseURL)
            raiseKeyEpochFloors(vaultKeys.user_id, unlocked)
        } else if let epoch {
            cacheEpoch(epoch, baseURL: baseURL)
        }
        return unlocked.count
    }

    // MARK: - OPAQUE v3 Registration

    static func prepareOpaqueRegistration(
        password: String,
        secretKey: String? = nil
    ) throws -> (blindScalar: TnoCrypto.BigUInt, blindedElementB64: String) {
        let (blindScalar, blindedElement) = try TnoCrypto.oprfBlind(password: password, secretKey: secretKey)
        return (blindScalar, TnoCrypto.b64uEncode(blindedElement))
    }

    /// Mirrors web `vaultCustody.ts` `buildOpaqueRegistrationFinish` & Android `VaultCustody.buildOpaqueRegistrationFinish`.
    /// Generates user + family X-Wing/Ed25519 keys, wraps `wrapped_user_keys`, `wrapped_vk_journal`,
    /// `wrapped_vk`, 24-word Recovery Key backup (`0x04` Argon2id), and (unless `strictTno`) the C2 v4
    /// recovery escrow after verifying `pub_recovery` against the server-key pin.
    static func buildOpaqueRegistrationFinish(
        password: String,
        secretKey: String? = nil,
        email: String,
        blindScalar: TnoCrypto.BigUInt,
        startOut: OpaqueRegisterStartOut,
        strictTno: Bool = false,
        baseURL: URL = Network.baseURL
    ) throws -> OpaqueRegistrationFinishResult {
        let cleanEmail = email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let cleanSk = secretKey?.trimmingCharacters(in: .whitespacesAndNewlines)
        let activeSk = (cleanSk?.isEmpty == false) ? cleanSk : nil

        let (regRecord, muk) = try TnoCrypto.opaqueClientFinishRegistration(
            password: password,
            blindScalar: blindScalar,
            evaluatedElement: try TnoCrypto.b64uDecode(startOut.evaluated_element),
            serverPublicKey: try TnoCrypto.b64uDecode(startOut.server_public_key),
            userIdentity: cleanEmail,
            secretKey: activeSk
        )

        let userXwingSeed = TnoCrypto.randomBytes(32)
        let userEdSeed = TnoCrypto.randomBytes(32)
        let vkJournal = TnoCrypto.randomBytes(32)
        let userXwingKp = try TnoCrypto.xwingKeygenDerand(userXwingSeed)
        let userEdPub = try TnoCrypto.ed25519PublicKeyFromSeed(userEdSeed)
        let wrappedUser = try TnoCrypto.wrapUserPrivateBundle(
            muk: muk,
            xwingSeed: userXwingSeed,
            ed25519Seed: userEdSeed,
            userId: startOut.user_id
        )
        let wrappedVkJournal = try TnoCrypto.wrapVkJournal(
            muk: muk,
            vkJournal: vkJournal,
            userId: startOut.user_id
        )

        let dkStandard = TnoCrypto.randomBytes(32)
        let dkPrivate = TnoCrypto.randomBytes(32)
        let pvSeed = TnoCrypto.randomBytes(32)
        let pvpSeed = TnoCrypto.randomBytes(32)
        let pvKp = try TnoCrypto.xwingKeygenDerand(pvSeed)
        let pvpKp = try TnoCrypto.xwingKeygenDerand(pvpSeed)

        let familyId = startOut.family_id
        let userId = startOut.user_id
        let vkAad = Data("fmk:v3:\(familyId):\(userId):1".utf8)
        let vkBundle = dkStandard + pvSeed + dkPrivate + pvpSeed
        let wrappedVk = try TnoCrypto.wrapKeyToXwing(
            recipientPubKey: userXwingKp.publicKey,
            secretBytes: vkBundle,
            aad: vkAad
        )

        let wrappedVkSig = try TnoCrypto.ed25519Sign(
            userEdSeed,
            Data("dm-fmk-sig-v3|".utf8) + vkAad + Data("|".utf8) + wrappedVk
        )
        let pvSig = try TnoCrypto.ed25519Sign(
            userEdSeed,
            Data("dm-pv-sig-v3|\(familyId)|1|1|".utf8) + pvKp.publicKey
        )
        let pvpSig = try TnoCrypto.ed25519Sign(
            userEdSeed,
            Data("dm-pv-sig-v3|\(familyId)|1|2|".utf8) + pvpKp.publicKey
        )

        var recoveryHsmWrapped: String? = nil
        if !strictTno, let pubRecB64 = startOut.pub_recovery, !pubRecB64.isEmpty {
            let pubRec = try TnoCrypto.b64uDecode(pubRecB64)
            try verifyRecoveryKeyAgainstPin(pubRec, baseURL: baseURL)
            let sealed = try TnoCrypto.sealTier1ToRecovery(
                pubRecovery: pubRec,
                familyId: familyId,
                ownerUserId: userId,
                ownerEmail: cleanEmail,
                dkStandard: dkStandard,
                privVaultSeed: pvSeed
            )
            recoveryHsmWrapped = TnoCrypto.b64uEncode(sealed)
        }

        let recoveryPhrase = generateRecoveryPhrase24()
        let recoveryWrappedBlob = try TnoCrypto.wrapRecoveryKeyV4(
            recoveryKey: recoveryPhrase,
            familyId: familyId,
            vkBundle: vkBundle
        )
        let recoveryWrapped = TnoCrypto.b64uEncode(recoveryWrappedBlob)

        // Per-epoch key commitments (KeyCommitment.swift): the server checks every later key
        // bundle for this family against them. Epoch 1, like the wrap AAD above. Never logged.
        let kcStd = try KeyCommitment.commitStandard(dkStandard, familyId: familyId, epoch: 1)
        let kcPriv = try KeyCommitment.commitPrivate(dkPrivate, familyId: familyId, epoch: 1)

        let finishIn = OpaqueRegisterFinishIn(
            ceremony_id: startOut.ceremony_id,
            opaque_record: TnoCrypto.b64uEncode(regRecord),
            has_secret_key: activeSk != nil,
            pub_user_kem: TnoCrypto.b64uEncode(userXwingKp.publicKey),
            pub_user_sign: TnoCrypto.b64uEncode(userEdPub),
            wrapped_user_keys: TnoCrypto.b64uEncode(wrappedUser),
            wrapped_vk_journal: TnoCrypto.b64uEncode(wrappedVkJournal),
            pub_vault: TnoCrypto.b64uEncode(pvKp.publicKey),
            pub_vault_owner_sig: TnoCrypto.b64uEncode(pvSig),
            pub_vault_private: TnoCrypto.b64uEncode(pvpKp.publicKey),
            pub_vault_private_owner_sig: TnoCrypto.b64uEncode(pvpSig),
            wrapped_vk: TnoCrypto.b64uEncode(wrappedVk),
            wrapped_vk_sig: TnoCrypto.b64uEncode(wrappedVkSig),
            kc_std: TnoCrypto.b64uEncode(kcStd),
            kc_priv: TnoCrypto.b64uEncode(kcPriv),
            recovery_wrapped: recoveryWrapped,
            strict_tno: strictTno,
            recovery_hsm_wrapped: recoveryHsmWrapped
        )
        let bundle = TnoCrypto.VaultKeyBundle(
            familyId: familyId,
            keyEpoch: 1,
            dkStandard: dkStandard,
            dkPrivate: dkPrivate,
            privVaultSeed: pvSeed,
            privVaultPrivateSeed: pvpSeed
        )
        return OpaqueRegistrationFinishResult(
            finishIn: finishIn,
            bundle: bundle,
            vkJournal: vkJournal,
            recoveryPhrase: recoveryPhrase
        )
    }

    static func generateRecoveryPhrase24() -> String {
        let rnd = TnoCrypto.randomBytes(24)
        return rnd.map { recoveryWords[Int($0) & 63] }.joined(separator: " ")
    }
}
