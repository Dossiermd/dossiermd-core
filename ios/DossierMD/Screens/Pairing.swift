import Foundation

// Twins: web/src/lib/pairing.ts ↔ Android ui/Pairing.kt ↔ app/services/connection_codes.py.
// Conformance: tests/fixtures/connection_codes_v1.json. A code authorizes requesting only.
private let PAIR_PREFIX = "dossiermd:connect:v1:"
let CONNECTION_COPY: [String: String] = [
    "create": "Create code",
    "share": "Share this code with a relative. It lets them request a connection. You still choose whether to accept.",
    "revisit": "Create a new code to share. Earlier codes will stop working.",
    "replace": "Replace code",
    "replaceEffect": "Replacing this code stops the earlier code working immediately. Existing connections and requests stay in place.",
    "stop": "Stop sharing this code",
    "stopEffect": "This code will stop working immediately. Existing connections and requests stay in place.",
    "expires": "Expires {date/time}",
    "invalid": "That connection code is invalid or has expired. Ask your relative for a new one.",
    "upgrade": "Update DossierMD, then ask your relative for a new connection code. Family IDs can no longer be used to request a connection.",
    "scanAlternative": "You can also type or paste the connection code.",
    "unknownMint": "The code may have been created, but could not be shown. Create a new code to share; the earlier code will stop working.",
]

func pairingQrValue(_ code: String) -> String { PAIR_PREFIX + code }

func parsePairingCode(_ raw: String) -> String? {
    guard raw.unicodeScalars.count <= 256, raw.unicodeScalars.allSatisfy({ $0.value < 128 }) else { return nil }
    var body = raw.trimmingCharacters(in: CharacterSet(charactersIn: " "))
    if body.hasPrefix(PAIR_PREFIX) { body = String(body.dropFirst(PAIR_PREFIX.count)) }
    body = body.uppercased().replacingOccurrences(of: "-", with: "").replacingOccurrences(of: " ", with: "")
        .replacingOccurrences(of: "O", with: "0").replacingOccurrences(of: "I", with: "1").replacingOccurrences(of: "L", with: "1")
    guard body.count == 23, body.hasPrefix("DC1"), body.dropFirst(3).allSatisfy({ "0123456789ABCDEFGHJKMNPQRSTVWXYZ".contains($0) }) else { return nil }
    let chars = Array(body.dropFirst(3))
    return "DC1-" + stride(from: 0, to: 20, by: 4).map { String(chars[$0..<($0 + 4)]) }.joined(separator: "-")
}
