/**
 * An archive passphrase on its way to the server. TWIN: Android `data/ArchivePassphrase.kt`, iOS
 * `Data/ArchivePassphrase.swift`; the server half is `app/export/archive_crypto.py`. All read
 * `tests/fixtures/archive_unlock_v1.json`.
 */

/** Exactly what was typed, as percent-encoded UTF-8: a header can't carry every character. */
export const archivePassphraseHeader = (typed: string) => encodeURIComponent(typed);

/** Counted as the server counts: code points, however an accented letter is composed. */
export const archivePassphraseTooShort = (typed: string) => typed !== "" && [...typed.normalize("NFKC")].length < 8;
