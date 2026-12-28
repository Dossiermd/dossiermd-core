package com.dossiermd.data

import com.dossiermd.security.TnoCrypto
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.security.SecureRandom
import java.text.Normalizer

// An archive passphrase: protects a download and opens it again for an import, both on this phone.
// TWIN: web `lib/archivePassphrase.ts`, iOS `Data/ArchivePassphrase.swift`; the format
// belongs to `app/export/archive_crypto.py`. All read `tests/fixtures/archive_unlock_v1.json`.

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

/** A frame's length and its tag. */
private const val FRAME_OVERHEAD = 4 + 16

private fun archiveKey(passphrase: String, salt: ByteArray): ByteArray = TnoCrypto.argon2id(
    canonicalPassphrase(passphrase).toByteArray(Charsets.UTF_8), salt, timeCost = 3, memoryKiB = 64 * 1024, parallelism = 4, hashLen = 32,
)

private val MAGIC = "DMARC1\u0000\u0000".toByteArray(Charsets.US_ASCII)
private const val HEADER = 28

/** A frame's nonce and additional data. */
private fun frameContext(prefix: ByteArray, index: Long, last: Boolean): Pair<ByteArray, ByteArray> =
    ByteBuffer.allocate(12).put(prefix).putLong(index).array() to
        ByteBuffer.allocate(9).putLong(index).put(if (last) 1 else 0).array()

/** Turns the downloaded archive in [file] into its protected form (`wrap_stream_prepared`), on this
 *  phone because the words of its owner's journal are in it and the server never sees them. In
 *  place and from the last frame to the first, as each lands past its own bytes: no second copy. */
fun protectArchive(
    file: File,
    passphrase: String,
    random: (Int) -> ByteArray = { size -> ByteArray(size).also(SecureRandom()::nextBytes) },
    derive: (String, ByteArray) -> ByteArray = ::archiveKey,
) {
    val header = MAGIC + random(16) + random(4)
    val prefix = header.copyOfRange(24, 28)
    val key = derive(passphrase, header.copyOfRange(8, 24))
    try {
        RandomAccessFile(file, "rw").use { archive ->
            val size = archive.length()
            val last = maxOf(0, (size + FRAME - 1) / FRAME - 1)
            for (index in last downTo 0) {
                val plain = ByteArray(minOf(FRAME.toLong(), size - index * FRAME).toInt())
                archive.seek(index * FRAME)
                archive.readFully(plain)
                val (nonce, additional) = frameContext(prefix, index, index == last)
                val sealed = TnoCrypto.aesGcmEncrypt(key, nonce, plain, additional)
                archive.seek(HEADER + index * (FRAME + FRAME_OVERHEAD))
                archive.write(ByteBuffer.allocate(4).putInt(sealed.size).array() + sealed)
            }
            archive.seek(0)
            archive.write(header)
        }
    } finally {
        TnoCrypto.zeroize(key)
    }
}

/** Turns a protected archive in [file] back into its ZIP; any other file stays as it is. In place, as
 *  each frame's plain bytes land before its own. Refuses in the words the import itself answers with. */
fun openProtectedArchive(file: File, passphrase: String, derive: (String, ByteArray) -> ByteArray = ::archiveKey) {
    RandomAccessFile(file, "rw").use { archive ->
        val header = ByteArray(HEADER)
        val size = archive.length()
        archive.readFully(header, 0, minOf(size, HEADER.toLong()).toInt())
        if (!header.copyOf(MAGIC.size).contentEquals(MAGIC)) return
        if (passphrase.isEmpty()) throw IllegalArgumentException("archive_passphrase_required")
        val key = derive(passphrase, header.copyOfRange(8, 24))
        try {
            var at = HEADER.toLong()
            var index = 0L
            var written = 0L
            do {
                archive.seek(at)
                val length = archive.readInt()
                val end = at + 4 + length
                require(length in 16..FRAME + 16 && end <= size)
                val sealed = ByteArray(length).also(archive::readFully)
                val (nonce, additional) = frameContext(header.copyOfRange(24, HEADER), index++, end == size)
                val plain = TnoCrypto.aesGcmDecrypt(key, nonce, sealed, additional)
                archive.seek(written)
                archive.write(plain)
                written += plain.size
                at = end
            } while (at < size)
            archive.setLength(written)
        } catch (e: Exception) {
            if (e !is java.security.GeneralSecurityException && e !is IllegalArgumentException && e !is java.io.EOFException) throw e
            throw IllegalArgumentException("archive_passphrase_incorrect")
        } finally {
            TnoCrypto.zeroize(key)
        }
    }
}
