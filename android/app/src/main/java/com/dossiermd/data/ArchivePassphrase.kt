package com.dossiermd.data

import java.net.URLEncoder
import java.text.Normalizer

// An archive passphrase on its way to the server. TWIN: web `lib/archivePassphrase.ts`, iOS
// `Data/ArchivePassphrase.swift`; the server half is `app/export/archive_crypto.py`. All read
// `tests/fixtures/archive_unlock_v1.json`.

/** Exactly what was typed, as percent-encoded UTF-8: a header can't carry every character. */
fun archivePassphraseHeader(typed: String): String = URLEncoder.encode(typed, "UTF-8").replace("+", "%20")

/** Counted as the server counts: code points, however an accented letter is composed. */
fun archivePassphraseTooShort(typed: String): Boolean =
    typed.isNotEmpty() && Normalizer.normalize(typed, Normalizer.Form.NFKC).let { it.codePointCount(0, it.length) } < 8
