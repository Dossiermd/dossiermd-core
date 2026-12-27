import Foundation

// An archive passphrase: sent to the server for an import, and used on this phone to protect a
// download. TWIN: web `lib/archivePassphrase.ts`, Android `data/ArchivePassphrase.kt`; the format
// belongs to `app/export/archive_crypto.py`. All read `tests/fixtures/archive_unlock_v1.json`.

/// Exactly what was typed, as percent-encoded UTF-8: a header can't carry every character.
func archivePassphraseHeader(_ typed: String) -> String {
    let unreserved = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    return typed.addingPercentEncoding(withAllowedCharacters: unreserved) ?? ""
}

/// Counted as the server counts: code points, however an accented letter is composed.
func archivePassphraseTooShort(_ typed: String) -> Bool {
    !typed.isEmpty && typed.precomposedStringWithCompatibilityMapping.unicodeScalars.count < 8
}

/// What the server says of a passphrase it refuses; here before anything is downloaded.
let ARCHIVE_PASSPHRASE_REFUSED =
    "Use a passphrase of 8 to 256 characters, with no tabs, line breaks or unknown characters."

/// Control and unassigned characters could make another key on another device.
func archivePassphraseAccepted(_ typed: String) -> Bool {
    typed.unicodeScalars.count <= 256 && canonicalPassphrase(typed).unicodeScalars.count >= 8
        && !typed.unicodeScalars.contains { [.control, .unassigned].contains($0.properties.generalCategory) }
}

/// The form of a typed passphrase the key is made from: `canonical_passphrase` in the format's file,
/// `canonicalPassphrase` in the unlock page.
func canonicalPassphrase(_ typed: String) -> String {
    var out = String.UnicodeScalarView()
    for scalar in typed.precomposedStringWithCompatibilityMapping.unicodeScalars {
        switch scalar.value {
        case 0x2018...0x201b: out.append("'")
        case 0x201c...0x201f, 0xab, 0xbb: out.append("\"")
        case 0x2013, 0x2014: out.append(contentsOf: "--".unicodeScalars)
        default: out.append(scalar)
        }
    }
    return String(out)
}

private let frameLength = 1024 * 1024

private func archiveKey(_ passphrase: String, _ salt: Data) throws -> Data {
    try TnoCrypto.argon2idHashRaw(
        password: Data(canonicalPassphrase(passphrase).utf8), salt: salt, timeCost: 3, memoryKiB: 64 * 1024, parallelism: 4, hashLen: 32
    )
}

private func randomArchiveBytes(_ count: Int) -> Data {
    var generator = SystemRandomNumberGenerator()
    return Data((0..<count).map { _ in UInt8.random(in: .min ... .max, using: &generator) })
}

/// The protected form of a downloaded archive (`wrap_stream_prepared`), made on this phone because
/// the words of its owner's journal are in it and the server never sees them.
func protectArchive(
    _ zip: Data,
    passphrase: String,
    random: (Int) -> Data = randomArchiveBytes,
    derive: (String, Data) throws -> Data = archiveKey
) throws -> Data {
    func bigEndian<T: FixedWidthInteger>(_ value: T) -> Data { withUnsafeBytes(of: value.bigEndian) { Data($0) } }
    let salt = random(16)
    let prefix = random(4)
    let key = try derive(passphrase, salt)
    var out = Data(capacity: zip.count + zip.count / frameLength * 20 + 64)
    out.append(Data("DMARC1\0\0".utf8) + salt + prefix)
    let last = max(0, (zip.count + frameLength - 1) / frameLength - 1)
    for index in 0...last {
        let from = zip.startIndex + index * frameLength
        let counter = bigEndian(UInt64(index))
        let sealed = try TnoCrypto.aesGcmEncrypt(
            key: key, nonce: prefix + counter, plaintext: Data(zip[from..<min(from + frameLength, zip.endIndex)]),
            aad: counter + Data([index == last ? 1 : 0])
        )
        out.append(bigEndian(UInt32(sealed.count)))
        out.append(sealed)
    }
    return out
}
