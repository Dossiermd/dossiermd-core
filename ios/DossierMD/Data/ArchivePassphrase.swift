import Foundation

// An archive passphrase: protects a download and opens it again for an import, both on this phone.
// TWIN: web `lib/archivePassphrase.ts`, Android `data/ArchivePassphrase.kt`; the format
// belongs to `app/export/archive_crypto.py`. All read `tests/fixtures/archive_unlock_v1.json`.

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

private let magic = Data("DMARC1\0\0".utf8)
private let headerLength = 28

private func bigEndian<T: FixedWidthInteger>(_ value: T) -> Data { withUnsafeBytes(of: value.bigEndian) { Data($0) } }

/// A frame's nonce and additional data.
private func frameContext(_ prefix: Data, _ index: Int, last: Bool) -> (nonce: Data, additional: Data) {
    let counter = bigEndian(UInt64(index))
    return (prefix + counter, counter + Data([last ? 1 : 0]))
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
    let salt = random(16)
    let prefix = random(4)
    let key = try derive(passphrase, salt)
    let header = magic + salt + prefix
    let size = archive.count
    let last = max(0, (size + frameLength - 1) / frameLength - 1)
    archive.append(Data(count: header.count + (last + 1) * frameOverhead))
    let start = archive.startIndex
    for index in stride(from: last, through: 0, by: -1) {
        let from = index * frameLength
        let context = frameContext(prefix, index, last: index == last)
        let sealed = try TnoCrypto.aesGcmEncrypt(
            key: key, nonce: context.nonce, plaintext: Data(archive[(start + from)..<(start + min(from + frameLength, size))]),
            aad: context.additional
        )
        let frame = bigEndian(UInt32(sealed.count)) + sealed
        let to = start + header.count + index * (frameLength + frameOverhead)
        archive.replaceSubrange(to..<(to + frame.count), with: frame)
    }
    archive.replaceSubrange(start..<(start + header.count), with: header)
}

/// Turns a protected archive back into its ZIP; any other file stays as it is. In place, as each
/// frame's plain bytes land before its own. Refuses in the words the import itself answers with.
func openProtectedArchive(
    _ archive: inout Data, passphrase: String, derive: (String, Data) throws -> Data = archiveKey
) throws {
    guard archive.starts(with: magic) else { return }
    if passphrase.isEmpty { throw RepositoryError("archive_passphrase_required") }
    let incorrect = RepositoryError("archive_passphrase_incorrect")
    let start = archive.startIndex
    let size = archive.count
    guard size > headerLength else { throw incorrect }
    let prefix = Data(archive[(start + 24)..<(start + headerLength)])
    let key = try derive(passphrase, Data(archive[(start + 8)..<(start + 24)]))
    var (at, index, written) = (headerLength, 0, 0)
    repeat {
        guard at + 4 <= size else { throw incorrect }
        let length = archive[(start + at)..<(start + at + 4)].reduce(0) { $0 << 8 | Int($1) }
        let end = at + 4 + length
        guard length <= frameLength + 16, end <= size else { throw incorrect }
        let context = frameContext(prefix, index, last: end == size)
        let sealed = Data(archive[(start + at + 4)..<(start + end)])
        guard let plain = try? TnoCrypto.aesGcmDecrypt(
            key: key, nonce: context.nonce, ciphertextAndTag: sealed, aad: context.additional
        ) else { throw incorrect }
        archive.replaceSubrange((start + written)..<(start + written + plain.count), with: plain)
        written += plain.count
        index += 1
        at = end
    } while at < size
    archive.removeSubrange((start + written)..<archive.endIndex)
}
