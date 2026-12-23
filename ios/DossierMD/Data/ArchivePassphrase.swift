import Foundation

// An archive passphrase on its way to the server. TWIN: web `lib/archivePassphrase.ts`, Android
// `data/ArchivePassphrase.kt`; the server half is `app/export/archive_crypto.py`. All read
// `tests/fixtures/archive_unlock_v1.json`.

/// Exactly what was typed, as percent-encoded UTF-8: a header can't carry every character.
func archivePassphraseHeader(_ typed: String) -> String {
    let unreserved = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    return typed.addingPercentEncoding(withAllowedCharacters: unreserved) ?? ""
}

/// Counted as the server counts: code points, however an accented letter is composed.
func archivePassphraseTooShort(_ typed: String) -> Bool {
    !typed.isEmpty && typed.precomposedStringWithCompatibilityMapping.unicodeScalars.count < 8
}
