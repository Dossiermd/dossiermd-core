package com.dossiermd.data

import com.dossiermd.security.TnoCrypto
import java.io.File
import java.io.RandomAccessFile
import java.net.URLEncoder
import java.nio.ByteBuffer
import java.security.SecureRandom
import java.text.Normalizer

// An archive passphrase: sent to the server for an import, and used on this phone to protect a
// download. TWIN: web `lib/archivePassphrase.ts`, iOS `Data/ArchivePassphrase.swift`; the format
// belongs to `app/export/archive_crypto.py`. All read `tests/fixtures/archive_unlock_v1.json`.

/** Exactly what was typed, as percent-encoded UTF-8: a header can't carry every character. */
fun archivePassphraseHeader(typed: String): String = URLEncoder.encode(typed, "UTF-8").replace("+", "%20")

/** Counted as the server counts: code points, however an accented letter is composed. */
fun archivePassphraseTooShort(typed: String): Boolean =
    typed.isNotEmpty() && Normalizer.normalize(typed, Normalizer.Form.NFKC).let { it.codePointCount(0, it.length) } < 8

/** What the server says of a passphrase it refuses; here before anything is downloaded. */
const val ARCHIVE_PASSPHRASE_REFUSED =
    "Use a passphrase of 8 to 256 characters, with no tabs, line breaks or unknown characters."

private val UNSTABLE_CHARACTERS =
    listOf(Character.CONTROL, Character.UNASSIGNED, Character.SURROGATE).map { it.toInt() }

/** Control, unassigned and broken characters could make another key on another device. */
fun archivePassphraseAccepted(typed: String): Boolean =
    typed.codePointCount(0, typed.length) <= 256 &&
        canonicalPassphrase(typed).let { it.codePointCount(0, it.length) } >= 8 &&
        typed.codePoints().noneMatch { Character.getType(it) in UNSTABLE_CHARACTERS }

/** The form of a typed passphrase the key is made from: `canonical_passphrase` in the format's file,
 *  `canonicalPassphrase` in the unlock page. */
fun canonicalPassphrase(typed: String): String = Normalizer.normalize(typed, Normalizer.Form.NFKC)
    .replace(Regex("[\u2018-\u201b]"), "'")
    .replace(Regex("[\u201c-\u201f\u00ab\u00bb]"), "\"")
    .replace(Regex("[\u2013\u2014]"), "--")

private const val FRAME = 1024 * 1024

private fun archiveKey(passphrase: String, salt: ByteArray): ByteArray = TnoCrypto.argon2id(
    canonicalPassphrase(passphrase).toByteArray(Charsets.UTF_8), salt, timeCost = 3, memoryKiB = 64 * 1024, parallelism = 4, hashLen = 32,
)

/** Turns the downloaded archive in [file] into its protected form (`wrap_stream_prepared`), on this
 *  phone because the words of its owner's journal are in it and the server never sees them. */
fun protectArchive(
    file: File,
    passphrase: String,
    random: (Int) -> ByteArray = { size -> ByteArray(size).also(SecureRandom()::nextBytes) },
    derive: (String, ByteArray) -> ByteArray = ::archiveKey,
) {
    val sealedFile = File("${file.path}.sealed")
    val salt = random(16)
    val prefix = random(4)
    val key = derive(passphrase, salt)
    try {
        RandomAccessFile(file, "r").use { zip ->
            sealedFile.outputStream().use { out ->
                out.write("DMARC1\u0000\u0000".toByteArray(Charsets.US_ASCII))
                out.write(salt)
                out.write(prefix)
                val last = maxOf(0, (zip.length() + FRAME - 1) / FRAME - 1)
                for (index in 0..last) {
                    val plain = ByteArray(minOf(FRAME.toLong(), zip.length() - index * FRAME).toInt())
                    zip.readFully(plain)
                    val nonce = ByteBuffer.allocate(12).put(prefix).putLong(index).array()
                    val additional = ByteBuffer.allocate(9).putLong(index).put(if (index == last) 1 else 0).array()
                    val sealed = TnoCrypto.aesGcmEncrypt(key, nonce, plain, additional)
                    out.write(ByteBuffer.allocate(4).putInt(sealed.size).array())
                    out.write(sealed)
                }
            }
        }
        if (!sealedFile.renameTo(file)) throw java.io.IOException("Could not save download")
    } finally {
        TnoCrypto.zeroize(key)
        sealedFile.delete()
    }
}
