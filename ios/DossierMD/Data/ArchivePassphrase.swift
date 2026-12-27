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
/// A frame's length and its tag.
private let frameOverhead = 4 + 16

private func archiveKey(_ passphrase: String, _ salt: Data) throws -> Data {
    try TnoCrypto.argon2idHashRaw(
        password: Data(canonicalPassphrase(passphrase).utf8), salt: salt, timeCost: 3, memoryKiB: 64 * 1024, parallelism: 4, hashLen: 32
    )
}

private func randomArchiveBytes(_ count: Int) -> Data {
    var generator = SystemRandomNumberGenerator()
    return Data((0..<count).map { _ in UInt8.random(in: .min ... .max, using: &generator) })
}

/// Turns a downloaded archive into its protected form (`wrap_stream_prepared`), on this phone
/// because the words of its owner's journal are in it and the server never sees them. In place and
/// from the last frame to the first, as each lands past its own bytes: no second copy in memory.
func protectArchive(
    _ archive: inout Data,
    passphrase: String,
    random: (Int) -> Data = randomArchiveBytes,
    derive: (String, Data) throws -> Data = archiveKey
) throws {
    func bigEndian<T: FixedWidthInteger>(_ value: T) -> Data { withUnsafeBytes(of: value.bigEndian) { Data($0) } }
    let salt = random(16)
    let prefix = random(4)
    let key = try derive(passphrase, salt)
    let header = Data("DMARC1\0\0".utf8) + salt + prefix
    let size = archive.count
    let last = max(0, (size + frameLength - 1) / frameLength - 1)
    archive.append(Data(count: header.count + (last + 1) * frameOverhead))
    let start = archive.startIndex
    for index in stride(from: last, through: 0, by: -1) {
        let from = index * frameLength
        let counter = bigEndian(UInt64(index))
        let sealed = try TnoCrypto.aesGcmEncrypt(
            key: key, nonce: prefix + counter, plaintext: Data(archive[(start + from)..<(start + min(from + frameLength, size))]),
            aad: counter + Data([index == last ? 1 : 0])
        )
        let frame = bigEndian(UInt32(sealed.count)) + sealed
        let to = start + header.count + index * (frameLength + frameOverhead)
        archive.replaceSubrange(to..<(to + frame.count), with: frame)
    }
    archive.replaceSubrange(start..<(start + header.count), with: header)
}
