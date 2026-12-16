import Foundation

// Client version + capability signal and the minimum-version floor (ADR-0062).
//
// TWIN: app/services/client_signal.py ↔ web/src/lib/clientSignal.ts ↔ Android
// data/ClientSignal.kt ↔ iOS Data/ClientSignal.swift. Fixture: tests/fixtures/client_signal_v1.json
// (read by ClientSignalTests.swift). Keep the grammar, the constants and the copy identical.
//
// Pure (Foundation only). Every request carries three headers that are the same for every user
// of one build: no user, device, OS or locale data. Parsing is lenient everywhere: a value that
// cannot be read is "unknown", never a failure.

let CLIENT_KIND = "ios"
let CLIENT_CAPABILITIES = ["upgrade_required", "vault_key_epoch"]

let CLIENT_KIND_HEADER = "X-Client"
let CLIENT_VERSION_HEADER = "X-Client-Version"
let CLIENT_CAPABILITIES_HEADER = "X-Client-Capabilities"

let UPGRADE_STATUS = 426
let UPGRADE_CODE = "client_upgrade_required"
let CLIENT_POLICY_PATH = "/client-policy"

let CLIENT_VERSION_MAX_CHARS = 32
let CLIENT_VERSION_MAX_PARTS = 4
let CLIENT_VERSION_PART_MAX_DIGITS = 6
let CLIENT_CAPABILITY_MAX_CHARS = 32
let CLIENT_CAPABILITIES_MAX_COUNT = 32
let CLIENT_CAPABILITIES_HEADER_MAX_CHARS = 512

/// The 428 a keyed request gets when its grant carried a family key at an older key epoch than
/// the family's current one (a family-key rotation).
let VAULT_KEY_EPOCH_STATUS = 428
let VAULT_KEY_EPOCH_CODE = "vault_key_epoch_mismatch"
let VAULT_KEYS_CHANGED = "This family's keys changed and this device could not get the new ones. Try again."

let UPDATE_REQUIRED_TITLE = "Update required"
let UPDATE_REQUIRED_BODY_IOS = "This version of DossierMD is no longer supported. Update the app from the App Store to continue."
let UPDATE_REQUIRED_KEPT_NOTE = "Nothing saved on this device was removed. You stay signed in, and entries waiting to be sent are kept."
let UPDATE_REQUIRED_OPEN_STORE_IOS = "Open the App Store"
let UPDATE_REQUIRED_CHECK_AGAIN = "Check again"
let UPDATE_REQUIRED_STILL = "This version is still not supported."
let UPDATE_REQUIRED_CHECK_FAILED = "Couldn't check. Try again when you're connected."
let UPDATE_REQUIRED_VIEW_OFFLINE = "View offline copy"
let UPDATE_REQUIRED_OFFLINE_BANNER = "Update required. You're viewing the copy saved on this device. Nothing is sent until you update."
let UPDATE_REQUIRED_OFFLINE_BACK = "Update"
let SERVER_NEEDS_NEWER_APP = "This server needs a newer version of DossierMD."

/// This build's version: the bundle's `CFBundleShortVersionString` (`MARKETING_VERSION`), or ""
/// when there is none, which the server reads as unknown.
let CLIENT_VERSION: String = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""

private let asciiSpace: Unicode.Scalar = " "
private let asciiTab: Unicode.Scalar = "\t"

/// The scalars of `text` without leading and trailing ASCII space (0x20) and tab (0x09). Nothing else is trimmed.
private func trimSpaceTab<S: Sequence>(_ text: S) -> [Unicode.Scalar] where S.Element == Unicode.Scalar {
    var scalars = Array(text)
    while let first = scalars.first, first == asciiSpace || first == asciiTab { scalars.removeFirst() }
    while let last = scalars.last, last == asciiSpace || last == asciiTab { scalars.removeLast() }
    return scalars
}

/// `"v1.4.2-rc1"` → `[1, 4, 2, 0]`; nil when it cannot be read.
///
/// Trim ASCII space/tab, refuse more than 32 scalars, drop ONE leading `v`/`V`, cut at the first
/// `-` or `+`, then 1 to 4 dot-separated parts of 1 to 6 ASCII digits. Missing parts are zero.
func parseClientVersion(_ raw: String?) -> [Int]? {
    guard let raw else { return nil }
    var text = trimSpaceTab(raw.unicodeScalars)
    guard !text.isEmpty, text.count <= CLIENT_VERSION_MAX_CHARS else { return nil }
    if text[0] == "v" || text[0] == "V" { text.removeFirst() }
    if let cut = text.firstIndex(where: { $0 == "-" || $0 == "+" }) { text = Array(text[..<cut]) }
    let parts = text.split(separator: ".", omittingEmptySubsequences: false)
    guard parts.count <= CLIENT_VERSION_MAX_PARTS else { return nil }
    var numbers: [Int] = []
    for part in parts {
        guard (1 ... CLIENT_VERSION_PART_MAX_DIGITS).contains(part.count) else { return nil }
        var number = 0
        for scalar in part {
            guard scalar.value >= 0x30, scalar.value <= 0x39 else { return nil }
            number = number * 10 + Int(scalar.value - 0x30)
        }
        numbers.append(number)
    }
    while numbers.count < CLIENT_VERSION_MAX_PARTS { numbers.append(0) }
    return numbers
}

/// -1, 0 or 1, part by part; a missing part counts as zero.
func compareClientVersions(_ a: [Int], _ b: [Int]) -> Int {
    for index in 0 ..< max(a.count, b.count) {
        let left = index < a.count ? a[index] : 0
        let right = index < b.count ? b[index] : 0
        if left != right { return left < right ? -1 : 1 }
    }
    return 0
}

/// Comma-separated `[a-z0-9_]{1,32}` tokens, in order, deduplicated; anything else is dropped.
func parseClientCapabilities(_ raw: String?) -> [String] {
    guard let raw, raw.unicodeScalars.count <= CLIENT_CAPABILITIES_HEADER_MAX_CHARS else { return [] }
    var seen: [String] = []
    for piece in raw.unicodeScalars.split(separator: ",", omittingEmptySubsequences: false) {
        let token = trimSpaceTab(piece)
        guard (1 ... CLIENT_CAPABILITY_MAX_CHARS).contains(token.count),
              token.allSatisfy({ scalar in
                  (scalar.value >= 0x61 && scalar.value <= 0x7A) || (scalar.value >= 0x30 && scalar.value <= 0x39)
                      || scalar.value == 0x5F
              }) else { continue }
        var text = ""
        text.unicodeScalars.append(contentsOf: token)
        if seen.contains(text) { continue }
        seen.append(text)
        if seen.count == CLIENT_CAPABILITIES_MAX_COUNT { break }
    }
    return seen
}

/// The three headers every DossierMD request carries. Build constants only.
func clientSignalHeaders(version: String) -> [String: String] {
    [
        CLIENT_KIND_HEADER: CLIENT_KIND,
        CLIENT_VERSION_HEADER: version,
        CLIENT_CAPABILITIES_HEADER: CLIENT_CAPABILITIES.joined(separator: ","),
    ]
}

/// True only when `kind` is a known kind with a readable floor and `version` is readable and
/// below it. A nil map, a missing key, a non-string or unreadable floor, an unreadable own
/// version or an unknown kind is never below the floor.
func clientBelowFloor(kind: String, version: String, minimumVersions: [String: Any?]?) -> Bool {
    guard ["web", "android", "ios"].contains(kind),
          let own = parseClientVersion(version),
          let entry = minimumVersions?[kind], let floorText = entry as? String,
          let floor = parseClientVersion(floorText) else { return false }
    return compareClientVersions(own, floor) < 0
}

/// True ONLY for a 426 whose body is a JSON object with `detail.code == "client_upgrade_required"`.
func isClientUpgradeRequired(status: Int, body: Data?) -> Bool {
    guard status == UPGRADE_STATUS, let body,
          let object = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
          let detail = object["detail"] as? [String: Any] else { return false }
    return detail["code"] as? String == UPGRADE_CODE
}

/// True ONLY for a 428 whose body is a JSON object with `detail.code == "vault_key_epoch_mismatch"`.
func isVaultKeyEpochMismatch(status: Int, body: Data?) -> Bool {
    guard status == VAULT_KEY_EPOCH_STATUS, let body,
          let object = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
          let detail = object["detail"] as? [String: Any] else { return false }
    return detail["code"] as? String == VAULT_KEY_EPOCH_CODE
}

/// A request answered 428 `vault_key_epoch_mismatch` whose one refresh of the family's keys and
/// one re-send did not get through. Not a session end and not "offline": the message says it.
struct VaultKeysChangedError: LocalizedError, Equatable {
    var errorDescription: String? { VAULT_KEYS_CHANGED }
}

/// A sign-in, unlock or recovery ceremony refused before it sent any credential, because the
/// server's `tno_mode` is one this build does not know (`tnoModeOf` → `.updateRequired`).
struct ServerNeedsNewerAppError: LocalizedError, Equatable {
    var errorDescription: String? { SERVER_NEEDS_NEWER_APP }
}

/// The server's sign-in mode as this build understands it.
enum TnoMode: Equatable {
    case compat, enforce, updateRequired
}

/// Anything but the exact strings "compat" / "enforce" (unknown, blank, missing, not a string)
/// is `.updateRequired`: a mode this build does not know is never treated as an older one.
func tnoModeOf(_ value: Any?) -> TnoMode {
    switch value as? String {
    case "compat": return .compat
    case "enforce": return .enforce
    default: return .updateRequired
    }
}
