package com.dossiermd.data.offline

import com.dossiermd.DevLog
import java.io.File
import java.nio.channels.FileChannel
import java.nio.file.StandardOpenOption
import java.security.SecureRandom
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.AEADBadTagException
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec

/**
 * The vault data key (VDK) — the software AES-256 key every vault blob is sealed under.
 * The Keystore key ([VaultKey], StrongBox-first)
 * only wraps and unwraps these 32 bytes; it never touches a blob.
 *
 * Why: the vault used to
 * run every blob's AES-GCM through the Keystore key, and on a StrongBox device that is a secure
 * element streaming at ~34 KB/s — `measurements.bin` (731 KB) took 21.5 s to open on an S24 Ultra,
 * past Home's 20 s read deadline. Now the secure element does one 32-byte unwrap per process and
 * the bulk work runs in the default software provider.
 *
 * The wrapped key lives at `<baseDir>/[FILE_NAME]`, framed like a v1 blob (the Keystore refuses
 * caller IVs) under the AAD [AAD]. It is unwrapped once and held in memory until [drop] — the app
 * lock ([OfflineVault.forgetOpened]) and the wipes; the same exposure the decrypted-plaintext
 * cache already has. [wrappingKey] is the Keystore key in the app, a software key in tests.
 *
 * Thread-safe, and deliberately independent of the vault's monitor: [get] and [drop] take only
 * this directory's own lock and call nothing that locks, so a caller may hold any other lock
 * around them (it is always the innermost). One lock per canonical directory, shared by every
 * holder over it: the app has exactly one holder, but tests construct standalone queues and
 * vaults over a directory another instance is using, and two holders minting at once would leave
 * blobs sealed under a key `vault.key` no longer names. [get] also re-checks the file on every
 * call, so a holder notices another one's re-mint (after a wipe) instead of sealing under a stale key.
 */
/** `vault.key` is present and does not open under the device key. Nothing is minted over it.
 *  [newer]: a later build framed it, so it is not damaged. */
class VaultKeyCannotOpenException(val newer: Boolean = false) :
    IllegalStateException("vault.key is present but cannot be opened")

/** `vault.key` provably does not exist, so nothing sealed under it can ever be opened. */
class VaultKeyAbsentException : IllegalStateException("no ${VaultDataKey.FILE_NAME} to open under")

class VaultDataKey(
    private val baseDir: File,
    private val wrappingKey: () -> SecretKey,
) {
    companion object {
        const val FILE_NAME = "vault.key"
        private const val KEY_BYTES = 32
        private const val TAG = "VaultDataKey"
        private val AAD = "offline-vault-key:v1".toByteArray(Charsets.UTF_8)
        private val rng = SecureRandom()
        private val dirLocks = ConcurrentHashMap<String, Any>()

        private fun lockFor(dir: File): Any =
            dirLocks.computeIfAbsent(runCatching { dir.canonicalPath }.getOrElse { dir.absolutePath }) { Any() }
    }

    private val lock = lockFor(baseDir)
    private val file: File get() = File(baseDir, FILE_NAME)

    // Guarded by [lock]. [wrapped] is the file content [key] came from, the identity [get] checks.
    private var key: SecretKey? = null
    private var wrapped: ByteArray? = null

    /** Tests only: runs on every [get] — every v2 seal/open — on the calling thread, before the
     *  lock. The wrapping-key provider now runs once per unwrap, so tests that observed each
     *  blob's crypto (its thread, its count, a stall inside it) through that provider observe it
     *  here instead. */
    @Volatile internal var onUse: (() -> Unit)? = null

    /** Whether [get] may keep the VDK it unwrapped. False while the app is locked
     *  ([OfflineVault.sealOpened] clears it BEFORE the lock's [drop]): a v2 read, write or queue
     *  replay that runs under the lock still gets the key, but it is not held afterwards — the rule
     *  the plaintext cache follows. Without this, the first headless v2 operation after the
     *  lock re-held the VDK until the next lock after an unlock. Costs one Keystore unwrap per v2
     *  operation, only while locked. Read under [lock], so a [drop] after the seal always wins. */
    @Volatile internal var retain = true

    /** The VDK: the held one, else unwrapped from `vault.key`, else freshly minted and written.
     *  Single-flight: concurrent first callers share one unwrap and never mint two keys.
     *  A key is minted ONLY when `vault.key` is provably absent. A file that is there and does
     *  not open (a failed GCM check, a malformed file) throws [VaultKeyCannotOpenException], and
     *  a Keystore failure (the provider, a non-auth cipher error) throws its own error: neither
     *  writes anything, because replacing `vault.key` makes every v2 blob, the unsent queue
     *  included, unreadable.
     *
     *  [mintIfAbsent] false (a snapshot read) throws instead of minting when `vault.key` is absent:
     *  no key minted now can open a blob that already exists. Since F2 a read no longer waits out a
     *  wipe, so one that reached its key fetch after [OfflineVault.wipeAll] minted a fresh
     *  `vault.key` into the vault the wipe had just emptied. */
    fun get(mintIfAbsent: Boolean = true): SecretKey {
        onUse?.invoke()
        synchronized(lock) {
            val keep = retain
            val onDisk = readFile()
            val held = key
            if (keep && held != null && onDisk != null && onDisk.contentEquals(wrapped)) return held
            key = null; wrapped = null
            if (onDisk == null && !mintIfAbsent) throw VaultKeyAbsentException()
            if (onDisk != null) {
                unwrap(onDisk)?.let { return hold(it, onDisk, keep) }
                // A stored wrapped key that does not open is "cannot open", never "absent": minting
                // over it would orphan every v2 blob, the unsent queue included. Only a deliberate
                // wipe ([OfflineVault.wipeAll]) removes it.
                DevLog.w(TAG) { "vault.key could not be unwrapped; keeping it" }
                throw VaultKeyCannotOpenException(newer = VaultCodec.isNewer(onDisk, VaultCodec.KEYSTORE_VERSION))
            }
            return mint(keep)
        }
    }

    /** Forget the in-memory VDK (the app lock, a wipe). The next [get] re-unwraps it. This only
     *  nulls the reference: a [SecretKeySpec] cannot be zeroed, so its bytes stay on the heap
     *  until GC, like the plaintext cache's strings. */
    fun drop() = synchronized(lock) {
        key = null; wrapped = null
    }

    /** A DELIBERATE wipe only, after the Keystore key itself was deleted: remove `vault.key`, so a
     *  write that raced the wipe cannot leave one behind that the next Keystore key will never
     *  open (which [get] now refuses to replace). Never called for a key that merely failed. */
    fun deleteFile() = synchronized(lock) {
        key = null; wrapped = null
        file.delete()
    }

    /** Remove a `vault.key` that will never open again, because the person confirmed discarding what
     *  it protects ([OfflineQueue.discardUnreadable]); the next write then mints a new one. Checked
     *  here, under the lock, and again: a key that opens now, or that a later build wrote, stays and
     *  this answers false. A Keystore error propagates and removes nothing; a file that would not go
     *  throws. */
    fun deleteIfUnreadable(): Boolean = synchronized(lock) {
        val onDisk = readFile() ?: return false
        if (VaultCodec.isNewer(onDisk, VaultCodec.KEYSTORE_VERSION)) return false
        unwrap(onDisk)?.let { it.fill(0); return false }
        key = null; wrapped = null
        if (!file.delete()) throw java.io.IOException("Could not remove the unreadable $FILE_NAME")
        true
    }

    /** `vault.key`, or null only when it provably is not there. A file whose presence cannot be told
     *  throws: reading that as "absent" would mint over it. */
    private fun readFile(): ByteArray? {
        if (file.exists()) return file.readBytes()
        if (!java.nio.file.Files.notExists(file.toPath())) throw java.io.IOException("$FILE_NAME cannot be checked")
        return null
    }

    private fun unwrap(onDisk: ByteArray): ByteArray? {
        // Too short to hold a nonce and a tag: malformed, so replaced like any other malformed
        // file. Checked here, before the cipher, because [VaultCodec.openStrict] only rejects a
        // frame with no ciphertext at all, and a provider handed less than a tag may throw
        // IllegalBlockSizeException/ProviderException rather than AEADBadTagException — which
        // [get] treats as a Keystore error and rethrows on every call, so a truncated `vault.key`
        // failed every vault write and queue persist until reinstall (code review).
        if (onDisk.size < VaultCodec.MIN_FRAME_BYTES) return null
        val raw = try {
            VaultCodec.openStrict(VaultCodec.KEYSTORE_VERSION, wrappingKey(), onDisk, AAD)
        } catch (_: AEADBadTagException) {
            return null
        } ?: return null
        if (raw.size != KEY_BYTES) { raw.fill(0); return null }
        return raw
    }

    private fun mint(keep: Boolean): SecretKey {
        val raw = ByteArray(KEY_BYTES).also { rng.nextBytes(it) }
        try {
            val sealed = VaultCodec.sealWith(VaultCodec.KEYSTORE_VERSION, wrappingKey(), raw, AAD)
            // Persisted BEFORE it is used: a VDK that never reached disk must never seal a blob.
            baseDir.mkdirs()
            val tmp = File(baseDir, "$FILE_NAME.tmp")
            java.io.FileOutputStream(tmp).use { it.write(sealed); it.fd.sync() }
            if (!tmp.renameTo(file)) {
                file.delete()
                check(tmp.renameTo(file)) { "atomic rename failed for $FILE_NAME" }
            }
            // Make the rename itself durable: a crash that lost it after blobs were sealed under
            // this VDK would leave them under a key no file names. Best-effort — not every
            // filesystem lets a directory be opened for a sync.
            runCatching {
                FileChannel.open(baseDir.toPath(), StandardOpenOption.READ).use { it.force(true) }
            }
            return hold(raw, sealed, keep)
        } finally {
            raw.fill(0)
        }
    }

    // SecretKeySpec copies its bytes, so the caller's buffer is zeroed after this. Held only when
    // [keep] ([retain] as [get] read it); otherwise handed to this caller alone.
    private fun hold(raw: ByteArray, onDisk: ByteArray, keep: Boolean): SecretKey =
        SecretKeySpec(raw, "AES").also {
            raw.fill(0)
            if (keep) { key = it; wrapped = onDisk }
        }
}
