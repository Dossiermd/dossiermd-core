package com.dossiermd.security

import org.bouncycastle.crypto.agreement.ECDHBasicAgreement
import org.bouncycastle.crypto.digests.SHA3Digest
import org.bouncycastle.crypto.digests.SHAKEDigest
import org.bouncycastle.crypto.ec.CustomNamedCurves
import org.bouncycastle.crypto.generators.Argon2BytesGenerator
import org.bouncycastle.crypto.kems.MLKEMExtractor
import org.bouncycastle.crypto.kems.MLKEMGenerator
import org.bouncycastle.crypto.params.Argon2Parameters
import org.bouncycastle.crypto.params.ECDomainParameters
import org.bouncycastle.crypto.params.ECPrivateKeyParameters
import org.bouncycastle.crypto.params.ECPublicKeyParameters
import org.bouncycastle.crypto.params.MLKEMParameters
import org.bouncycastle.crypto.params.MLKEMPrivateKeyParameters
import org.bouncycastle.crypto.params.MLKEMPublicKeyParameters
import org.bouncycastle.math.ec.ECPoint
import org.bouncycastle.math.ec.FixedPointCombMultiplier
import org.bouncycastle.math.ec.rfc7748.X25519
import org.bouncycastle.math.ec.rfc8032.Ed25519
import org.bouncycastle.util.BigIntegers
import java.math.BigInteger
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.security.SecureRandom
import java.text.Normalizer
import java.util.Base64
import java.util.Locale
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * TNO Zero-Standing-Key client cryptography (`X-Wing`, RFC 9807 `OPAQUE-P256-SHA256`, `X-Vault-Grant`).
 *
 * Twin implementations (pinned byte-for-byte on `tests/fixtures/tno_crypto_vectors_v1.json`):
 * - Backend Python: `app/security/{xwing,opaque,vault_grant,envelope,boundary}.py`
 * - Web TypeScript: `web/src/lib/tnoCrypto.ts`
 * - iOS Swift: `ios/DossierMD/Security/TnoCrypto.swift`
 *
 * Uses BouncyCastle lightweight API (`bcprov-jdk18on`, no JCA provider registration needed)
 * for ML-KEM-768, SHA-3/SHAKE, X25519, Ed25519, P-256, and Argon2id, plus standard JCA
 * for SHA-256, HMAC-SHA-256, and AES-256-GCM (`minSdk = 26`).
 */
object TnoCrypto {
    private val rng = SecureRandom()

    const val MLKEM768_PK_LEN = 1184
    const val MLKEM768_SK_LEN = 2400
    const val MLKEM768_CT_LEN = 1088
    const val XWING_PK_LEN = 1216
    const val XWING_CT_LEN = 1120

    const val OPAQUE_RECORD_LEN = 130 // 0x02(1) || client_pub(33) || masking_key(32) || envelope(64)
    const val OPAQUE_KE1_LEN = 98 // blinded(33) || client_nonce(32) || client_eph_pub(33)
    const val OPAQUE_KE2_LEN = 259 // evaluated(33) || masking_nonce(32) || masked_resp(97) || server_nonce(32) || server_eph_pub(33) || server_mac(32)
    const val OPAQUE_KE3_LEN = 32 // client_mac(32)

    const val ARGON2_TIME = 2
    const val ARGON2_MEMORY_KIB = 19_456
    const val ARGON2_PARALLELISM = 1
    const val ARGON2_HASH_LEN = 32

    const val RECOVERY_WRAP_V4_LEN = 173 // 0x04(1) || salt(16) || nonce(12) || ct(128 + 16)
    const val RECOVERY_ESCROW_V4_PLAINTEXT_LEN = 138
    const val RECOVERY_ESCROW_V4_BLOB_LEN = XWING_CT_LEN + 12 + RECOVERY_ESCROW_V4_PLAINTEXT_LEN + 16 // 1286
    const val DEFAULT_RECOVERY_DELAY_SEC = 259_200 // 72 hours

    private val XWING_LABEL = "\\.//^\\".toByteArray(Charsets.UTF_8)
    private const val SECRET_KEY_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    private val OPAQUE_CONTEXT = "dossiermd-opaque-v2".toByteArray(Charsets.US_ASCII)
    private val OPAQUE_SERVER_IDENTITY = "dossiermd-server".toByteArray(Charsets.US_ASCII)

    // --- Byte & encoding helpers ---------------------------------------------
    fun concat(vararg parts: ByteArray): ByteArray {
        val total = parts.sumOf { it.size }
        val out = ByteArray(total)
        var pos = 0
        for (p in parts) {
            System.arraycopy(p, 0, out, pos, p.size)
            pos += p.size
        }
        return out
    }

    fun bytesToHex(bytes: ByteArray): String =
        buildString(bytes.size * 2) {
            for (b in bytes) append(String.format("%02x", b.toInt() and 0xff))
        }

    fun hexToBytes(hex: String): ByteArray {
        val clean = hex.trim()
        require(clean.length % 2 == 0) { "invalid hex length" }
        return ByteArray(clean.length / 2) { i ->
            clean.substring(2 * i, 2 * i + 2).toInt(16).toByte()
        }
    }

    fun b64uEncode(bytes: ByteArray): String =
        Base64.getUrlEncoder().withoutPadding().encodeToString(bytes)

    fun b64uDecode(text: String): ByteArray {
        val norm = text.trim()
            .replace('+', '-')
            .replace('/', '_')
            .trimEnd('=')
        return Base64.getUrlDecoder().decode(norm)
    }

    fun constantTimeEqual(a: ByteArray, b: ByteArray): Boolean =
        MessageDigest.isEqual(a, b)

    fun zeroize(buf: ByteArray?) {
        buf?.fill(0)
    }

    private fun u16be(n: Int): ByteArray =
        byteArrayOf(((n ushr 8) and 0xff).toByte(), (n and 0xff).toByte())

    private fun u32be(n: Int): ByteArray =
        ByteBuffer.allocate(4).putInt(n).array()

    private fun u64be(n: Long): ByteArray =
        ByteBuffer.allocate(8).putLong(n).array()

    private fun uuidToBytes(uuidStr: String): ByteArray =
        hexToBytes(uuidStr.replace("-", ""))

    // --- Digests: SHA-256 (JCA) & SHA-3 / SHAKE (BouncyCastle) ---------------
    fun sha256(data: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(data)

    fun sha3_256(msg: ByteArray): ByteArray {
        val d = SHA3Digest(256)
        d.update(msg, 0, msg.size)
        return ByteArray(32).also { d.doFinal(it, 0) }
    }

    fun sha3_512(msg: ByteArray): ByteArray {
        val d = SHA3Digest(512)
        d.update(msg, 0, msg.size)
        return ByteArray(64).also { d.doFinal(it, 0) }
    }

    fun shake128(msg: ByteArray, outLen: Int): ByteArray {
        val d = SHAKEDigest(128)
        d.update(msg, 0, msg.size)
        return ByteArray(outLen).also { d.doFinal(it, 0, outLen) }
    }

    fun shake256(msg: ByteArray, outLen: Int): ByteArray {
        val d = SHAKEDigest(256)
        d.update(msg, 0, msg.size)
        return ByteArray(outLen).also { d.doFinal(it, 0, outLen) }
    }

    // --- RFC 7748 X25519 & RFC 8032 Ed25519 (BouncyCastle) -------------------
    fun x25519ScalarMult(scalarBytes: ByteArray, uBytes: ByteArray): ByteArray {
        require(scalarBytes.size == 32 && uBytes.size == 32) { "invalid X25519 input length" }
        val out = ByteArray(32)
        X25519.scalarMult(scalarBytes, 0, uBytes, 0, out, 0)
        return out
    }

    fun x25519PublicFromPrivate(sk: ByteArray): ByteArray {
        require(sk.size == 32) { "invalid X25519 private key length" }
        val out = ByteArray(32)
        X25519.scalarMultBase(sk, 0, out, 0)
        return out
    }

    fun ed25519PublicKeyFromSeed(seed32: ByteArray): ByteArray {
        require(seed32.size == 32) { "invalid Ed25519 seed length" }
        val pub = ByteArray(32)
        Ed25519.generatePublicKey(seed32, 0, pub, 0)
        return pub
    }

    fun ed25519Sign(seed32: ByteArray, msg: ByteArray): ByteArray {
        require(seed32.size == 32) { "invalid Ed25519 seed length" }
        val sig = ByteArray(64)
        Ed25519.sign(seed32, 0, msg, 0, msg.size, sig, 0)
        return sig
    }

    fun ed25519Verify(pub32: ByteArray, msg: ByteArray, sig64: ByteArray): Boolean {
        if (pub32.size != 32 || sig64.size != 64) return false
        return try {
            if (!Ed25519.validatePublicKeyFull(pub32, 0)) return false
            if (!Ed25519.validatePublicKeyFull(sig64, 0)) return false
            Ed25519.verify(sig64, 0, pub32, 0, msg, 0, msg.size)
        } catch (_: Exception) {
            false
        }
    }

    // --- FIPS 203 ML-KEM-768 (BouncyCastle) + IETF X-Wing --------------------
    class XWingKeyPair(
        val publicKey: ByteArray,
        val seed: ByteArray,
        internal val mlkemPrivate: MLKEMPrivateKeyParameters,
        internal val skX: ByteArray,
    ) {
        fun zeroize() {
            TnoCrypto.zeroize(seed)
            mlkemPrivate.destroy()
            TnoCrypto.zeroize(skX)
        }
    }

    fun xwingKeygenDerand(seed: ByteArray): XWingKeyPair {
        require(seed.size == 32) { "X-Wing seed must be 32 bytes" }
        val exp = shake256(seed, 96)
        val mlkemSeed = exp.copyOfRange(0, 64) // d(32) || z(32)
        val skX = exp.copyOfRange(64, 96)
        val mlkemPriv = MLKEMPrivateKeyParameters(MLKEMParameters.ml_kem_768, mlkemSeed)
        val ekPke = mlkemPriv.publicKey
        val pkX = x25519PublicFromPrivate(skX)
        zeroize(exp)
        zeroize(mlkemSeed)
        return XWingKeyPair(concat(ekPke, pkX), seed.copyOf(), mlkemPriv, skX)
    }

    fun xwingKeygen(): XWingKeyPair {
        val seed = ByteArray(32).also { rng.nextBytes(it) }
        return xwingKeygenDerand(seed)
    }

    fun xwingEncapsDerand(pk: ByteArray, eseed: ByteArray): Pair<ByteArray, ByteArray> {
        require(pk.size == XWING_PK_LEN && eseed.size == 64) { "invalid X-Wing encaps inputs" }
        val pkM = pk.copyOfRange(0, MLKEM768_PK_LEN)
        val pkX = pk.copyOfRange(MLKEM768_PK_LEN, XWING_PK_LEN)
        val m = eseed.copyOfRange(0, 32)
        val ekX = eseed.copyOfRange(32, 64)
        val encap = MLKEMGenerator.internalGenerateEncapsulated(
            MLKEMPublicKeyParameters(MLKEMParameters.ml_kem_768, pkM),
            m,
        )
        val ctM = encap.encapsulation
        val ssM = encap.secret
        val ctX = x25519PublicFromPrivate(ekX)
        val ssX = x25519ScalarMult(ekX, pkX)
        val ss = sha3_256(concat(ssM, ssX, ctX, pkX, XWING_LABEL))
        zeroize(ssM)
        zeroize(ssX)
        return concat(ctM, ctX) to ss
    }

    fun xwingEncaps(pk: ByteArray): Pair<ByteArray, ByteArray> {
        val eseed = ByteArray(64).also { rng.nextBytes(it) }
        return try {
            xwingEncapsDerand(pk, eseed)
        } finally {
            zeroize(eseed)
        }
    }

    fun xwingDecaps(ct: ByteArray, kp: XWingKeyPair): ByteArray {
        require(ct.size == XWING_CT_LEN) { "invalid X-Wing ciphertext length" }
        val ctM = ct.copyOfRange(0, MLKEM768_CT_LEN)
        val ctX = ct.copyOfRange(MLKEM768_CT_LEN, XWING_CT_LEN)
        val ssM = MLKEMExtractor(kp.mlkemPrivate).extractSecret(ctM)
        val ssX = x25519ScalarMult(kp.skX, ctX)
        val pkX = kp.publicKey.copyOfRange(MLKEM768_PK_LEN, XWING_PK_LEN)
        val ss = sha3_256(concat(ssM, ssX, ctX, pkX, XWING_LABEL))
        zeroize(ssM)
        zeroize(ssX)
        return ss
    }

    // --- HMAC-SHA-256, HKDF-SHA-256, Argon2id, AES-256-GCM -------------------
    private fun hmacSha256(key: ByteArray, data: ByteArray): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        return mac.doFinal(data)
    }

    fun hkdfExtract(salt: ByteArray, ikm: ByteArray): ByteArray {
        val realSalt = if (salt.isEmpty()) ByteArray(32) else salt
        return hmacSha256(realSalt, ikm)
    }

    fun hkdfExpand(prk: ByteArray, info: ByteArray, length: Int): ByteArray {
        val out = ByteArray(length)
        var t = ByteArray(0)
        var pos = 0
        var ctr = 1
        while (pos < length) {
            t = hmacSha256(prk, concat(t, info, byteArrayOf(ctr.toByte())))
            val take = minOf(t.size, length - pos)
            System.arraycopy(t, 0, out, pos, take)
            pos += take
            ctr++
        }
        return out
    }

    fun hkdfSha256(ikm: ByteArray, salt: ByteArray?, info: ByteArray, length: Int): ByteArray {
        val prk = hkdfExtract(salt ?: ByteArray(0), ikm)
        return try {
            hkdfExpand(prk, info, length)
        } finally {
            zeroize(prk)
        }
    }

    /** RFC 9807 §3.1 `ExpandLabel` with `"OPAQUE-"` prefix. */
    fun expandLabel(secret: ByteArray, label: ByteArray, context: ByteArray, length: Int): ByteArray {
        val fullLabel = concat("OPAQUE-".toByteArray(Charsets.US_ASCII), label)
        require(fullLabel.size <= 255 && context.size <= 255) { "ExpandLabel length overflow" }
        val hkdfLabel = concat(
            u16be(length),
            byteArrayOf(fullLabel.size.toByte()),
            fullLabel,
            byteArrayOf(context.size.toByte()),
            context,
        )
        return hkdfExpand(secret, hkdfLabel, length)
    }

    /** Argon2id (RFC 9106) via BouncyCastle `Argon2BytesGenerator`. */
    fun argon2id(
        password: ByteArray,
        salt: ByteArray,
        timeCost: Int = ARGON2_TIME,
        memoryKiB: Int = ARGON2_MEMORY_KIB,
        parallelism: Int = ARGON2_PARALLELISM,
        hashLen: Int = ARGON2_HASH_LEN,
    ): ByteArray {
        val params = Argon2Parameters.Builder(Argon2Parameters.ARGON2_id)
            .withVersion(Argon2Parameters.ARGON2_VERSION_13)
            .withSalt(salt)
            .withIterations(timeCost)
            .withMemoryAsKB(memoryKiB)
            .withParallelism(parallelism)
            .build()
        val gen = Argon2BytesGenerator()
        gen.init(params)
        val out = ByteArray(hashLen)
        gen.generateBytes(password, out)
        return out
    }

    internal fun aesGcmEncrypt(key32: ByteArray, nonce12: ByteArray, pt: ByteArray, aad: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key32, "AES"), GCMParameterSpec(128, nonce12))
        cipher.updateAAD(aad)
        return cipher.doFinal(pt)
    }

    /** Internal (not private) so `OutwardSeal` reuses it (ADR-0061). */
    internal fun aesGcmDecrypt(key32: ByteArray, nonce12: ByteArray, ct: ByteArray, aad: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key32, "AES"), GCMParameterSpec(128, nonce12))
        cipher.updateAAD(aad)
        return cipher.doFinal(ct)
    }

    // --- NIST P-256 (BouncyCastle) + RFC 9807 OPAQUE-P256-SHA256 -------------
    private val BIG_TWO = BigInteger.valueOf(2L)
    private val P256_X9 = CustomNamedCurves.getByName("P-256")
    private val P256_DOMAIN = ECDomainParameters(P256_X9.curve, P256_X9.g, P256_X9.n, P256_X9.h)
    private val P256_CURVE = P256_DOMAIN.curve
    private val P256_N = P256_DOMAIN.n
    private val P256_P = P256_CURVE.field.characteristic
    private val P256_A = P256_CURVE.a.toBigInteger()
    private val P256_B = P256_CURVE.b.toBigInteger()
    private val P256_BASE_MUL = FixedPointCombMultiplier()
    private val SSWU_Z = P256_P.subtract(BigInteger.TEN)
    private val SQRT_EXP = P256_P.add(BigInteger.ONE).divide(BigInteger.valueOf(4))

    private val OPRF_HASH_DST = "HashToGroup-OPRFV1-\u0000-P256-SHA256".toByteArray(Charsets.US_ASCII)
    private val OPRF_DERIVE_KEYPAIR_DST = "DeriveKeyPairOPRFV1-\u0000-P256-SHA256".toByteArray(Charsets.US_ASCII)
    private val OPRF_FINALIZE_DST = "Finalize-OPRFV1-\u0000-P256-SHA256".toByteArray(Charsets.US_ASCII)
    private val OPAQUE_DERIVE_DH_INFO = "OPAQUE-DeriveDiffieHellmanKeyPair".toByteArray(Charsets.US_ASCII)

    private fun modP(x: BigInteger): BigInteger = x.mod(P256_P)
    private fun invMod(x: BigInteger, m: BigInteger): BigInteger = x.modPow(m.subtract(BIG_TWO), m)

    private fun sqrtModP(a: BigInteger): BigInteger? {
        val v = modP(a)
        if (v == BigInteger.ZERO) return BigInteger.ZERO
        val r = v.modPow(SQRT_EXP, P256_P)
        return if (modP(r.multiply(r)) == v) r else null
    }

    private fun p256DecodePoint(raw: ByteArray): ECPoint {
        require(raw.size == 33 && (raw[0] == 0x02.toByte() || raw[0] == 0x03.toByte())) { "invalid P-256 point" }
        val pt = P256_CURVE.decodePoint(raw).normalize()
        require(!pt.isInfinity && pt.isValid) { "invalid P-256 point" }
        return pt
    }

    private fun p256BaseMulCompressed(kIn: BigInteger): ByteArray {
        val k = kIn.mod(P256_N)
        require(k != BigInteger.ZERO) { "zero scalar" }
        return P256_BASE_MUL.multiply(P256_DOMAIN.g, k).normalize().getEncoded(true)
    }

    private fun p256PointMulCompressed(kIn: BigInteger, pt: ECPoint): ByteArray {
        val k = kIn.mod(P256_N)
        require(k != BigInteger.ZERO) { "zero scalar" }
        val res = pt.multiply(k).normalize()
        require(!res.isInfinity) { "infinity point" }
        return res.getEncoded(true)
    }

    private fun p256Ecdh(privScalar: BigInteger, peerPub: ECPoint): ByteArray {
        val agreement = ECDHBasicAgreement()
        agreement.init(ECPrivateKeyParameters(privScalar, P256_DOMAIN))
        val shared = agreement.calculateAgreement(ECPublicKeyParameters(peerPub, P256_DOMAIN))
        return BigIntegers.asUnsignedByteArray(32, shared)
    }

    private fun expandMessageXmdSha256(msg: ByteArray, dst: ByteArray, lenInBytes: Int): ByteArray {
        val ell = (lenInBytes + 31) / 32
        val dstPrime = concat(dst, byteArrayOf(dst.size.toByte()))
        val zPad = ByteArray(64)
        val b0 = sha256(concat(zPad, msg, u16be(lenInBytes), byteArrayOf(0), dstPrime))
        val bVals = ArrayList<ByteArray>(ell)
        bVals.add(sha256(concat(b0, byteArrayOf(1), dstPrime)))
        for (i in 2..ell) {
            val prev = bVals.last()
            val xored = ByteArray(32) { j -> (b0[j].toInt() xor prev[j].toInt()).toByte() }
            bVals.add(sha256(concat(xored, byteArrayOf(i.toByte()), dstPrime)))
        }
        return concat(*bVals.toTypedArray()).copyOfRange(0, lenInBytes)
    }

    private fun mapToCurveSswuP256(uIn: BigInteger): Pair<BigInteger, BigInteger> {
        val u = modP(uIn)
        val u2 = modP(u.multiply(u))
        val tv1 = modP(SSWU_Z.multiply(u2))
        val tv2 = modP(tv1.multiply(tv1).add(tv1))
        val x1 = if (tv2 == BigInteger.ZERO) {
            modP(P256_B.multiply(invMod(modP(SSWU_Z.multiply(P256_A)), P256_P)))
        } else {
            modP(modP(P256_B.negate().multiply(invMod(P256_A, P256_P))).multiply(modP(BigInteger.ONE.add(invMod(tv2, P256_P)))))
        }
        val gx1 = modP(x1.modPow(BigInteger.valueOf(3), P256_P).add(P256_A.multiply(x1)).add(P256_B))
        val x2 = modP(tv1.multiply(x1))
        val gx2 = modP(x2.modPow(BigInteger.valueOf(3), P256_P).add(P256_A.multiply(x2)).add(P256_B))
        val y1 = sqrtModP(gx1)
        var x: BigInteger
        var y: BigInteger
        if (y1 != null) {
            x = x1; y = y1
        } else {
            x = x2; y = requireNotNull(sqrtModP(gx2)) { "SSWU failed" }
        }
        if (u.testBit(0) != y.testBit(0)) y = modP(P256_P.subtract(y))
        return x to y
    }

    private fun hashToP256Group(msg: ByteArray): ECPoint {
        val uniform = expandMessageXmdSha256(msg, OPRF_HASH_DST, 96)
        val u0 = BigInteger(1, uniform.copyOfRange(0, 48)).mod(P256_P)
        val u1 = BigInteger(1, uniform.copyOfRange(48, 96)).mod(P256_P)
        val (x0, y0) = mapToCurveSswuP256(u0)
        val (x1, y1) = mapToCurveSswuP256(u1)
        val sum = P256_CURVE.createPoint(x0, y0).add(P256_CURVE.createPoint(x1, y1)).normalize()
        require(!sum.isInfinity) { "HashToGroup produced infinity" }
        return sum
    }

    /** RFC 9497 §3.2.1 `DeriveKeyPair(seed, info)` for `OPRF(P-256, SHA-256)`. */
    private fun deriveKeyPairP256(seed: ByteArray, info: ByteArray): BigInteger {
        val deriveInput = concat(seed, u16be(info.size), info)
        for (ctr in 0..255) {
            val u = expandMessageXmdSha256(concat(deriveInput, byteArrayOf(ctr.toByte())), OPRF_DERIVE_KEYPAIR_DST, 48)
            val s = BigInteger(1, u).mod(P256_N)
            if (s != BigInteger.ZERO) return s
        }
        throw IllegalStateException("DeriveKeyPair failed")
    }

    private fun randomP256Scalar(): BigInteger {
        val raw = ByteArray(48).also { rng.nextBytes(it) }
        return BigInteger(1, raw).mod(P256_N.subtract(BigInteger.ONE)).add(BigInteger.ONE)
    }

    fun generateClientSecretKey(): String {
        val rnd = ByteArray(24).also { rng.nextBytes(it) }
        val groups = (0 until 4).map { g ->
            buildString(6) {
                for (i in 0 until 6) append(SECRET_KEY_CHARS[rnd[g * 6 + i].toInt() and 31])
            }
        }
        return "DM3-" + groups.joinToString("-")
    }

    fun normalizeClientSecretKey(secretKey: String?): ByteArray {
        if (secretKey.isNullOrBlank()) return ByteArray(0)
        val out = ByteArray(secretKey.length)
        var len = 0
        for (ch in secretKey) {
            val c = if (ch in 'a'..'z') (ch.code - 32) else ch.code
            if (c in 0x30..0x39 || c in 0x41..0x5A) {
                out[len++] = c.toByte()
            }
        }
        return out.copyOf(len)
    }

    private fun normalizePassword(password: String): ByteArray =
        Normalizer.normalize(password, Normalizer.Form.NFKC).toByteArray(Charsets.UTF_8)

    private fun normalizeClientIdentity(userIdentity: String): ByteArray =
        Normalizer.normalize(userIdentity.trim().lowercase(Locale.ROOT), Normalizer.Form.NFKC).toByteArray(Charsets.UTF_8)

    private fun passwordInput(password: String, secretKey: String?): ByteArray {
        val pw = normalizePassword(password)
        val sk = normalizeClientSecretKey(secretKey)
        if (sk.isEmpty()) return pw
        return concat(u16be(pw.size), pw, sk)
    }

    private fun opaqueStretch(oprfOutput: ByteArray, ksf: String): ByteArray = when (ksf) {
        "argon2id" -> argon2id(oprfOutput, ByteArray(16))
        "identity" -> oprfOutput
        else -> throw IllegalArgumentException("unsupported OPAQUE KSF: $ksf")
    }

    private fun cleartextCredentials(
        serverPub: ByteArray,
        serverIdentity: ByteArray,
        clientIdentity: ByteArray,
    ): ByteArray = concat(
        serverPub,
        u16be(serverIdentity.size),
        serverIdentity,
        u16be(clientIdentity.size),
        clientIdentity,
    )

    fun oprfBlind(password: String, secretKey: String? = null, detBlind: BigInteger? = null): Pair<BigInteger, ByteArray> {
        val b = detBlind ?: randomP256Scalar()
        val pt = hashToP256Group(passwordInput(password, secretKey))
        return b to p256PointMulCompressed(b, pt)
    }

    fun oprfFinalize(password: String, blindScalar: BigInteger, evaluatedElement: ByteArray, secretKey: String? = null): ByteArray {
        val evalPt = p256DecodePoint(evaluatedElement)
        val unblinded = p256PointMulCompressed(invMod(blindScalar, P256_N), evalPt)
        val pwIn = passwordInput(password, secretKey)
        return sha256(concat(u16be(pwIn.size), pwIn, u16be(unblinded.size), unblinded, OPRF_FINALIZE_DST))
    }

    fun opaqueClientFinishRegistration(
        password: String,
        blindScalar: BigInteger,
        evaluatedElement: ByteArray,
        serverPublicKey: ByteArray,
        userIdentity: String,
        secretKey: String? = null,
        ksf: String = "argon2id",
        detEnvNonce: ByteArray? = null,
        serverIdentity: ByteArray = OPAQUE_SERVER_IDENTITY,
        clientIdentityBytes: ByteArray? = null,
    ): Pair<ByteArray, ByteArray> {
        p256DecodePoint(serverPublicKey)
        val oprfOut = oprfFinalize(password, blindScalar, evaluatedElement, secretKey)
        val stretched = opaqueStretch(oprfOut, ksf)
        val randomizedPwd = hkdfExtract(ByteArray(0), concat(oprfOut, stretched))
        val maskingKey = hkdfExpand(randomizedPwd, "MaskingKey".toByteArray(Charsets.US_ASCII), 32)
        val envNonce = detEnvNonce ?: ByteArray(32).also { rng.nextBytes(it) }
        require(envNonce.size == 32) { "envelope nonce must be 32 bytes" }
        val authKey = hkdfExpand(randomizedPwd, concat(envNonce, "AuthKey".toByteArray(Charsets.US_ASCII)), 32)
        val exportKey = hkdfExpand(randomizedPwd, concat(envNonce, "ExportKey".toByteArray(Charsets.US_ASCII)), 32)
        val seed = hkdfExpand(randomizedPwd, concat(envNonce, "PrivateKey".toByteArray(Charsets.US_ASCII)), 32)
        val clientPriv = deriveKeyPairP256(seed, OPAQUE_DERIVE_DH_INFO)
        val clientPub = p256BaseMulCompressed(clientPriv)
        val clientId = clientIdentityBytes ?: normalizeClientIdentity(userIdentity)
        val cred = cleartextCredentials(serverPublicKey, serverIdentity, clientId)
        val authTag = hmacSha256(authKey, concat(envNonce, cred))
        val envelope = concat(envNonce, authTag)
        val regRecord = concat(byteArrayOf(0x02), clientPub, maskingKey, envelope)
        val muk = hkdfSha256(exportKey, null, "dm-muk-from-opaque-export-v2".toByteArray(Charsets.US_ASCII), 32)
        zeroize(oprfOut)
        if (stretched !== oprfOut) zeroize(stretched)
        zeroize(randomizedPwd)
        zeroize(authKey)
        zeroize(exportKey)
        zeroize(seed)
        return regRecord to muk
    }

    class OpaqueClientLoginState(
        val password: String,
        val secretKey: String?,
        val userIdentity: String,
        val blindScalar: BigInteger,
        val clientNonce: ByteArray,
        val clientEphPriv: BigInteger,
        val ke1: ByteArray,
        val ksf: String = "argon2id",
        val context: ByteArray = OPAQUE_CONTEXT,
        val serverIdentity: ByteArray = OPAQUE_SERVER_IDENTITY,
        val clientIdentityBytes: ByteArray? = null,
    )

    fun opaqueClientStartLogin(
        password: String,
        userIdentity: String,
        secretKey: String? = null,
        ksf: String = "argon2id",
        detBlind: BigInteger? = null,
        detNonce: ByteArray? = null,
        detEphPriv: BigInteger? = null,
        context: ByteArray = OPAQUE_CONTEXT,
        serverIdentity: ByteArray = OPAQUE_SERVER_IDENTITY,
        clientIdentityBytes: ByteArray? = null,
    ): OpaqueClientLoginState {
        val (blind, blinded) = oprfBlind(password, secretKey, detBlind)
        val cNonce = detNonce ?: ByteArray(32).also { rng.nextBytes(it) }
        require(cNonce.size == 32) { "client nonce must be 32 bytes" }
        val cEphPriv = detEphPriv ?: randomP256Scalar()
        val cEphPub = p256BaseMulCompressed(cEphPriv)
        return OpaqueClientLoginState(
            password = password,
            secretKey = secretKey,
            userIdentity = userIdentity,
            blindScalar = blind,
            clientNonce = cNonce,
            clientEphPriv = cEphPriv,
            ke1 = concat(blinded, cNonce, cEphPub),
            ksf = ksf,
            context = context,
            serverIdentity = serverIdentity,
            clientIdentityBytes = clientIdentityBytes,
        )
    }

    data class OpaqueLoginFinishResult(
        val ke3: ByteArray,
        val muk: ByteArray,
        val sessionKey: ByteArray,
        val exportKey: ByteArray,
    )

    fun opaqueClientFinishLogin(state: OpaqueClientLoginState, ke2: ByteArray): OpaqueLoginFinishResult {
        require(ke2.size == OPAQUE_KE2_LEN) { "invalid KE2 length" }
        val evaluated = ke2.copyOfRange(0, 33)
        val maskingNonce = ke2.copyOfRange(33, 65)
        val maskedResponse = ke2.copyOfRange(65, 162)
        val serverEphPubBytes = ke2.copyOfRange(194, 227)
        val serverMac = ke2.copyOfRange(227, 259)
        val ke2WithoutMac = ke2.copyOfRange(0, 227)

        val oprfOut = oprfFinalize(state.password, state.blindScalar, evaluated, state.secretKey)
        val stretched = opaqueStretch(oprfOut, state.ksf)
        val randomizedPwd = hkdfExtract(ByteArray(0), concat(oprfOut, stretched))
        val maskingKey = hkdfExpand(randomizedPwd, "MaskingKey".toByteArray(Charsets.US_ASCII), 32)
        val pad = hkdfExpand(maskingKey, concat(maskingNonce, "CredentialResponsePad".toByteArray(Charsets.US_ASCII)), 97)
        val unmasked = ByteArray(97) { i -> (maskedResponse[i].toInt() xor pad[i].toInt()).toByte() }
        val serverStaticPubBytes = unmasked.copyOfRange(0, 33)
        val envelope = unmasked.copyOfRange(33, 97)
        val envNonce = envelope.copyOfRange(0, 32)
        val authTag = envelope.copyOfRange(32, 64)

        val authKey = hkdfExpand(randomizedPwd, concat(envNonce, "AuthKey".toByteArray(Charsets.US_ASCII)), 32)
        val exportKey = hkdfExpand(randomizedPwd, concat(envNonce, "ExportKey".toByteArray(Charsets.US_ASCII)), 32)
        val seed = hkdfExpand(randomizedPwd, concat(envNonce, "PrivateKey".toByteArray(Charsets.US_ASCII)), 32)
        val clientStaticPriv = deriveKeyPairP256(seed, OPAQUE_DERIVE_DH_INFO)

        val clientId = state.clientIdentityBytes ?: normalizeClientIdentity(state.userIdentity)
        val cred = cleartextCredentials(serverStaticPubBytes, state.serverIdentity, clientId)
        val expectedTag = hmacSha256(authKey, concat(envNonce, cred))
        require(constantTimeEqual(authTag, expectedTag)) { "OPAQUE envelope authentication failed" }

        val serverEphPt = p256DecodePoint(serverEphPubBytes)
        val serverStaticPt = p256DecodePoint(serverStaticPubBytes)
        val dh1 = p256Ecdh(state.clientEphPriv, serverEphPt)
        val dh2 = p256Ecdh(state.clientEphPriv, serverStaticPt)
        val dh3 = p256Ecdh(clientStaticPriv, serverEphPt)

        val preamble = concat(
            "OPAQUEv1-".toByteArray(Charsets.US_ASCII),
            u16be(state.context.size),
            state.context,
            u16be(clientId.size),
            clientId,
            state.ke1,
            u16be(state.serverIdentity.size),
            state.serverIdentity,
            ke2WithoutMac,
        )
        val prk = hkdfExtract(ByteArray(0), concat(dh1, dh2, dh3))
        val preambleHash = sha256(preamble)
        val handshakeSecret = expandLabel(prk, "HandshakeSecret".toByteArray(Charsets.US_ASCII), preambleHash, 32)
        val sessionKey = expandLabel(prk, "SessionKey".toByteArray(Charsets.US_ASCII), preambleHash, 32)
        val km2 = expandLabel(handshakeSecret, "ServerMAC".toByteArray(Charsets.US_ASCII), ByteArray(0), 32)
        val km3 = expandLabel(handshakeSecret, "ClientMAC".toByteArray(Charsets.US_ASCII), ByteArray(0), 32)
        val expectedServerMac = hmacSha256(km2, preambleHash)
        require(constantTimeEqual(serverMac, expectedServerMac)) { "OPAQUE server MAC failed" }
        val ke3 = hmacSha256(km3, sha256(concat(preamble, serverMac)))
        val muk = hkdfSha256(exportKey, null, "dm-muk-from-opaque-export-v2".toByteArray(Charsets.US_ASCII), 32)

        zeroize(oprfOut)
        if (stretched !== oprfOut) zeroize(stretched)
        zeroize(randomizedPwd)
        zeroize(maskingKey)
        zeroize(authKey)
        zeroize(seed)
        zeroize(dh1)
        zeroize(dh2)
        zeroize(dh3)
        zeroize(prk)
        zeroize(handshakeSecret)
        zeroize(km2)
        zeroize(km3)
        return OpaqueLoginFinishResult(ke3 = ke3, muk = muk, sessionKey = sessionKey, exportKey = exportKey)
    }

    // --- Recovery Key Wrap v4 (0x04 Argon2id, 173 bytes) ---------------------
    // One rule for a typed or pasted recovery phrase on every platform: server
    // `app/security/opaque.py` `normalize_recovery_key` ↔ web `tnoCrypto.ts` `normalizeRecoveryKey`
    // ↔ iOS `TnoCrypto.normalizeRecoveryKey`, pinned by `recovery_phrase_normalization` in
    // tests/fixtures/tno_crypto_vectors_v1.json. NFKC, then split on this explicit separator set
    // (Unicode White_Space plus U+200B and the byte-order mark U+FEFF; never `\\s`, whose set
    // differs per language) and drop empty words, then lowercase ASCII A-Z only.
    private val RECOVERY_PHRASE_SEPARATORS =
        Regex("[\\t\\n\\u000B\\f\\r \\u0085\\u00A0\\u1680\\u2000-\\u200B\\u2028\\u2029\\u202F\\u205F\\u3000\\uFEFF]+")

    fun normalizeRecoveryKey(recoveryKey: String): String =
        Normalizer.normalize(recoveryKey, Normalizer.Form.NFKC)
            .split(RECOVERY_PHRASE_SEPARATORS)
            .filter { it.isNotEmpty() }
            .joinToString(" ")
            .replace(Regex("[A-Z]")) { it.value.lowercase(Locale.ROOT) }

    /**
     * Recovery Key wrap `0x04` (173 bytes):
     * `key = Argon2id(NFKC(normalized_recovery_key), salt(16), t=2, m=19456 KiB, p=1, len=32)`
     * `blob = 0x04(1) || salt(16) || nonce(12) || AES-256-GCM(key, nonce, plaintext(128), aad="dm-recovery-v4:" + familyId)`
     */
    fun wrapRecoveryV4(
        recoveryKey: String,
        familyId: String,
        plaintext128: ByteArray,
        detSalt: ByteArray? = null,
        detNonce: ByteArray? = null,
    ): ByteArray {
        require(plaintext128.size == 128) { "v4 recovery payload must be 128 bytes" }
        val salt = detSalt ?: ByteArray(16).also { rng.nextBytes(it) }
        val nonce = detNonce ?: ByteArray(12).also { rng.nextBytes(it) }
        require(salt.size == 16 && nonce.size == 12) { "invalid v4 recovery salt/nonce length" }
        val normBytes = normalizeRecoveryKey(recoveryKey).toByteArray(Charsets.UTF_8)
        val key = argon2id(normBytes, salt)
        val fidStr = familyId.trim().lowercase(Locale.ROOT)
        val aad = "dm-recovery-v4:$fidStr".toByteArray(Charsets.US_ASCII)
        return try {
            concat(byteArrayOf(0x04), salt, nonce, aesGcmEncrypt(key, nonce, plaintext128, aad))
        } finally {
            zeroize(key)
            zeroize(normBytes)
        }
    }

    fun unwrapRecoveryV4(
        recoveryKey: String,
        familyId: String,
        blob: ByteArray,
    ): ByteArray {
        require(blob.size == RECOVERY_WRAP_V4_LEN && blob[0] == 0x04.toByte()) {
            "invalid v4 recovery wrap blob"
        }
        val salt = blob.copyOfRange(1, 17)
        val nonce = blob.copyOfRange(17, 29)
        val ct = blob.copyOfRange(29, RECOVERY_WRAP_V4_LEN)
        val normBytes = normalizeRecoveryKey(recoveryKey).toByteArray(Charsets.UTF_8)
        val key = argon2id(normBytes, salt)
        val fidStr = familyId.trim().lowercase(Locale.ROOT)
        val aad = "dm-recovery-v4:$fidStr".toByteArray(Charsets.US_ASCII)
        return try {
            aesGcmDecrypt(key, nonce, ct, aad)
        } finally {
            zeroize(key)
            zeroize(normBytes)
        }
    }

    fun wrapUserPrivateBundle(
        muk: ByteArray,
        xwingSeed: ByteArray,
        ed25519Seed: ByteArray,
        userId: String,
        detNonce: ByteArray? = null,
    ): ByteArray {
        val key = hkdfSha256(muk, null, "dm-user-bundle-v1|$userId".toByteArray(Charsets.UTF_8), 32)
        val nonce = detNonce ?: ByteArray(12).also { rng.nextBytes(it) }
        val aad = "user_keys:$userId".toByteArray(Charsets.UTF_8)
        return concat(byteArrayOf(1), nonce, aesGcmEncrypt(key, nonce, concat(xwingSeed, ed25519Seed), aad))
    }

    fun unwrapUserPrivateBundle(muk: ByteArray, wrapped: ByteArray, userId: String): Pair<ByteArray, ByteArray> {
        require(wrapped.size == 93 && wrapped[0] == 1.toByte()) { "invalid wrapped user bundle" }
        val key = hkdfSha256(muk, null, "dm-user-bundle-v1|$userId".toByteArray(Charsets.UTF_8), 32)
        val pt = aesGcmDecrypt(key, wrapped.copyOfRange(1, 13), wrapped.copyOfRange(13, 93), "user_keys:$userId".toByteArray(Charsets.UTF_8))
        return pt.copyOfRange(0, 32) to pt.copyOfRange(32, 64)
    }

    // --- SignedGrantEpoch & X-Vault-Grant ------------------------------------
    data class SignedGrantEpochWire(
        val kid: String,
        val issuedAt: Long,
        val expiresAt: Long,
        val publicKeyB64u: String,
        val issuerPublicKeyB64u: String,
        val signatureB64u: String,
    )

    class VaultKeyBundle(
        val familyId: String,
        val keyEpoch: Int,
        val dkStandard: ByteArray,
        val dkPrivate: ByteArray? = null,
        val privVaultSeed: ByteArray? = null,
        val privVaultPrivateSeed: ByteArray? = null,
        /** The device holds no private key at all, as opposed to not sending it yet. */
        val noPrivateKey: Boolean = false,
    )

    fun verifyGrantEpoch(
        epoch: SignedGrantEpochWire,
        pinnedIssuerPublicKey: ByteArray? = null,
        nowSec: Long = System.currentTimeMillis() / 1000L,
    ): ByteArray {
        val pk = b64uDecode(epoch.publicKeyB64u)
        val issuer = b64uDecode(epoch.issuerPublicKeyB64u)
        val sig = b64uDecode(epoch.signatureB64u)
        if (pinnedIssuerPublicKey != null) {
            require(constantTimeEqual(issuer, pinnedIssuerPublicKey)) { "grant epoch issuer key mismatch" }
        }
        require(epoch.issuedAt > 0L && epoch.issuedAt <= epoch.expiresAt && (epoch.expiresAt - epoch.issuedAt) <= 86_400L) {
            "grant epoch invalid window"
        }
        require(nowSec >= epoch.issuedAt - 300L && nowSec <= epoch.expiresAt + 300L) {
            "grant epoch expired or not yet valid"
        }
        val msg = concat(
            "dm-grant-epoch-v1|".toByteArray(Charsets.US_ASCII),
            epoch.kid.toByteArray(Charsets.US_ASCII),
            u64be(epoch.issuedAt),
            u64be(epoch.expiresAt),
            pk,
        )
        require(ed25519Verify(issuer, msg, sig)) { "invalid grant epoch signature" }
        return pk
    }

    fun sealVaultGrant(
        epoch: SignedGrantEpochWire,
        bundle: VaultKeyBundle,
        bearerToken: String,
        method: String,
        path: String,
        timestamp: Long,
        pinnedIssuerPublicKey: ByteArray? = null,
        detEseed: ByteArray? = null,
        detNonce: ByteArray? = null,
    ): String {
        val epochPk = verifyGrantEpoch(epoch, pinnedIssuerPublicKey, nowSec = timestamp)
        val (kemCt, ss) = if (detEseed != null) xwingEncapsDerand(epochPk, detEseed) else xwingEncaps(epochPk)
        val tokenHash = sha256(bearerToken.toByteArray(Charsets.UTF_8))
        val cleanPath = path.substringBefore('?')
        val aad = concat(
            "dm-vault-grant-v1|".toByteArray(Charsets.US_ASCII),
            epoch.kid.toByteArray(Charsets.US_ASCII),
            u64be(timestamp),
            tokenHash,
            "|${method.trim().uppercase()}|$cleanPath".toByteArray(Charsets.UTF_8),
        )
        val aeadKey = hkdfSha256(ss, null, concat("dm-grant-aead-v1|".toByteArray(Charsets.US_ASCII), aad), 32)
        var flags = 0
        val parts = ArrayList<ByteArray>()
        parts.add(bundle.dkStandard)
        if (bundle.dkPrivate != null) { flags = flags or 0x01; parts.add(bundle.dkPrivate) }
        if (bundle.privVaultSeed != null) { flags = flags or 0x02; parts.add(bundle.privVaultSeed) }
        if (bundle.privVaultPrivateSeed != null) { flags = flags or 0x04; parts.add(bundle.privVaultPrivateSeed) }
        if (bundle.noPrivateKey) flags = flags or 0x08
        val header = concat(byteArrayOf(1), uuidToBytes(bundle.familyId), u16be(bundle.keyEpoch), byteArrayOf(flags.toByte()))
        val nonce = detNonce ?: ByteArray(12).also { rng.nextBytes(it) }
        val ct = aesGcmEncrypt(aeadKey, nonce, concat(header, *parts.toTypedArray()), aad)
        return b64uEncode(concat(byteArrayOf(1), epoch.kid.toByteArray(Charsets.US_ASCII), u64be(timestamp), kemCt, nonce, ct))
    }

    // --- Envelope v2.1, v3 & Blind Index -------------------------------------
    private val FIELD_LABEL = Regex("^[a-z][a-z0-9_-]*$")
    private val FIELD_COLUMN = Regex("^[a-z][a-z0-9_]*$")

    /**
     * An encrypted field's context: `label:rowId|column` (ADR-0067). Twin of the server's
     * `app/security/field_aad.py` `field_context_str`, web `fieldContext` in `lib/tnoCrypto.ts`
     * and iOS `TnoCrypto.fieldContext`, pinned by `field_context` in
     * tests/fixtures/tno_crypto_vectors_v1.json. A blob moved to a sibling column fails.
     */
    fun fieldContext(label: String, rowId: String, column: String): String {
        require(FIELD_LABEL.matches(label)) { "invalid AAD label" }
        require(FIELD_COLUMN.matches(column)) { "invalid AAD column" }
        require(rowId.isNotEmpty() && !rowId.contains('|')) { "invalid AAD row id" }
        return "$label:$rowId|$column"
    }

    fun decryptEnvelopeV21(familyId: String, slotKey: ByteArray, blob: ByteArray, context: String): ByteArray {
        require(blob.size >= 32 && blob[0] == 0x21.toByte()) { "not Envelope v2.1" }
        val header = blob.copyOfRange(0, 4)
        val fullAad = concat(header, "|$familyId|$context".toByteArray(Charsets.UTF_8))
        val subkey = hkdfSha256(slotKey, null, concat("dossiermd/envelope/v2.1|".toByteArray(Charsets.UTF_8), fullAad), 32)
        return aesGcmDecrypt(subkey, blob.copyOfRange(4, 16), blob.copyOfRange(16, blob.size), fullAad)
    }

    fun decapsulateBatchDek(
        kemCiphertext: ByteArray,
        commitTag: ByteArray,
        keypair: XWingKeyPair,
        familyId: String,
        batchId: String,
        slot: Int = 1,
    ): ByteArray {
        val ss = xwingDecaps(kemCiphertext, keypair)
        val binding = concat("$familyId|".toByteArray(Charsets.UTF_8), byteArrayOf(slot.toByte()), uuidToBytes(batchId))
        val batchDek = hkdfSha256(ss, null, concat("dossiermd/envelope/v3/batch-dek|".toByteArray(Charsets.UTF_8), binding), 32)
        val expectedCommit = hkdfSha256(ss, null, concat("dossiermd/envelope/v3/batch-commit|".toByteArray(Charsets.UTF_8), binding), 32)
        require(constantTimeEqual(commitTag, expectedCommit)) { "Envelope v3 batch commit tag mismatch" }
        return batchDek
    }

    fun decryptEnvelopeV3(familyId: String, batchDek: ByteArray, blob: ByteArray, context: String): ByteArray {
        require(blob.size >= 46 && blob[0] == 0x03.toByte()) { "not Envelope v3" }
        val header = blob.copyOfRange(0, 18)
        val fullAad = concat(header, "|$familyId|$context".toByteArray(Charsets.UTF_8))
        val subkey = hkdfSha256(batchDek, null, concat("dossiermd/envelope/v3/row|".toByteArray(Charsets.UTF_8), fullAad), 32)
        return aesGcmDecrypt(subkey, blob.copyOfRange(18, 30), blob.copyOfRange(30, blob.size), fullAad)
    }

    fun computeBlindIndex(dkStandard: ByteArray, domain: String, value: String): String {
        val key = hkdfSha256(dkStandard, null, "dossiermd/blind-index/v1|$domain".toByteArray(Charsets.UTF_8), 32)
        return bytesToHex(hmacSha256(key, value.trim().lowercase().toByteArray(Charsets.UTF_8)))
    }

    // --- X-Wing Key Wrapping & 72h Recovery Escrow ---------------------------
    fun wrapKeyToXwing(recipientPubKey: ByteArray, secretBytes: ByteArray, aad: ByteArray): ByteArray {
        require(secretBytes.size in 32..256) { "secretBytes must be between 32 and 256 bytes" }
        val (ct, ss) = xwingEncaps(recipientPubKey)
        val wrapKey = hkdfSha256(ss, null, concat("dm-xwing-keywrap-v3|".toByteArray(Charsets.UTF_8), aad), 32)
        val nonce = ByteArray(12).also { rng.nextBytes(it) }
        return concat(ct, nonce, aesGcmEncrypt(wrapKey, nonce, secretBytes, aad))
    }

    fun unwrapKeyFromXwing(recipientKeypair: XWingKeyPair, wrapped: ByteArray, aad: ByteArray): ByteArray {
        require(wrapped.size >= XWING_CT_LEN + 12 + 32 + 16) { "invalid X-Wing wrapped bundle length" }
        val ct = wrapped.copyOfRange(0, XWING_CT_LEN)
        val nonce = wrapped.copyOfRange(XWING_CT_LEN, XWING_CT_LEN + 12)
        val body = wrapped.copyOfRange(XWING_CT_LEN + 12, wrapped.size)
        val ss = xwingDecaps(ct, recipientKeypair)
        val wrapKey = hkdfSha256(ss, null, concat("dm-xwing-keywrap-v3|".toByteArray(Charsets.UTF_8), aad), 32)
        return aesGcmDecrypt(wrapKey, nonce, body, aad)
    }

    private const val RFC4648_BASE32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

    /**
     * Human-verifiable server-key fingerprint:
     * `RFC4648-base32(SHA-256("dm-server-keys-v1|" || issuer_pk(32) || pub_recovery(1216)))[:32]`
     * formatted as 8 groups of 4 separated by `-`.
     *
     * Twins: web `tnoCrypto.ts` `serverKeyFingerprint`, iOS `TnoCrypto.swift` `serverKeyFingerprint`.
     */
    fun serverKeyFingerprint(issuerPk: ByteArray, pubRecovery: ByteArray): String {
        require(issuerPk.size == 32) { "issuerPk must be 32 bytes" }
        require(pubRecovery.size == XWING_PK_LEN) { "pubRecovery must be $XWING_PK_LEN bytes" }
        val digest = sha256(
            concat("dm-server-keys-v1|".toByteArray(Charsets.US_ASCII), issuerPk, pubRecovery),
        )
        val chars = CharArray(32)
        var buffer = 0
        var bitsLeft = 0
        var outIdx = 0
        for (b in digest) {
            buffer = (buffer shl 8) or (b.toInt() and 0xff)
            bitsLeft += 8
            while (bitsLeft >= 5 && outIdx < 32) {
                bitsLeft -= 5
                chars[outIdx++] = RFC4648_BASE32[(buffer ushr bitsLeft) and 0x1f]
            }
            if (outIdx >= 32) break
        }
        return buildString(39) {
            for (i in 0 until 32) {
                if (i > 0 && i % 4 == 0) append('-')
                append(chars[i])
            }
        }
    }

    /** Contact hash: `SHA-256("dm-recovery-contact-v1|" || NFKC(lower(trim(email))) UTF-8)`. */
    fun recoveryContactHash(email: String): ByteArray {
        val norm = Normalizer.normalize(email.trim().lowercase(Locale.ROOT), Normalizer.Form.NFKC)
        return sha256(concat("dm-recovery-contact-v1|".toByteArray(Charsets.US_ASCII), norm.toByteArray(Charsets.UTF_8)))
    }

    /**
     * Recovery Escrow v4 (1286 B blob):
     * `plaintext (138 B) = "DMRE" || 0x04 || 0x00 || family_id(16) || owner_user_id(16) || contact_hash(32) || min_delay_seconds(u32be) || dk_standard(32) || priv_vault_seed(32)`
     */
    fun sealTier1ToRecovery(
        pubRecovery: ByteArray,
        familyId: String,
        ownerUserId: String,
        email: String,
        dkStandard: ByteArray,
        privVaultSeed: ByteArray,
        minDelaySeconds: Int = DEFAULT_RECOVERY_DELAY_SEC,
        detEseed: ByteArray? = null,
        detNonce: ByteArray? = null,
    ): ByteArray {
        require(pubRecovery.size == XWING_PK_LEN) { "invalid Pub_Recovery length" }
        require(dkStandard.size == 32 && privVaultSeed.size == 32) { "Tier-1 escrow expects 32B keys" }
        require(minDelaySeconds > 0) { "minDelaySeconds must be positive" }
        val fidStr = familyId.trim().lowercase(Locale.ROOT)
        val uidStr = ownerUserId.trim().lowercase(Locale.ROOT)
        val fidBytes = uuidToBytes(fidStr)
        val uidBytes = uuidToBytes(uidStr)
        require(fidBytes.size == 16 && uidBytes.size == 16) { "invalid UUID bytes for recovery escrow" }
        val contactHash = recoveryContactHash(email)
        val plaintext = concat(
            "DMRE".toByteArray(Charsets.US_ASCII),
            byteArrayOf(0x04, 0x00),
            fidBytes,
            uidBytes,
            contactHash,
            u32be(minDelaySeconds),
            dkStandard,
            privVaultSeed,
        )
        require(plaintext.size == RECOVERY_ESCROW_V4_PLAINTEXT_LEN) { "unexpected v4 escrow plaintext size" }
        val (ct, ss) = if (detEseed != null) xwingEncapsDerand(pubRecovery, detEseed) else xwingEncaps(pubRecovery)
        val key = hkdfSha256(ss, null, "dm-recovery-escrow-v4|$fidStr".toByteArray(Charsets.US_ASCII), 32)
        val nonce = detNonce ?: ByteArray(12).also { rng.nextBytes(it) }
        val aad = "recovery-hsm:v4:$fidStr:$uidStr".toByteArray(Charsets.US_ASCII)
        val blob = concat(ct, nonce, aesGcmEncrypt(key, nonce, plaintext, aad))
        plaintext.fill(0)
        return blob
    }

    fun unsealTier1FromRecoveryRelease(
        clientRecKeypair: XWingKeyPair,
        familyId: String,
        holdId: String,
        sealedBundle: ByteArray,
    ): Pair<ByteArray, ByteArray> {
        require(sealedBundle.size == XWING_CT_LEN + 12 + 64 + 16) { "invalid released recovery bundle length" }
        val fidStr = familyId.trim().lowercase(Locale.ROOT)
        val ct = sealedBundle.copyOfRange(0, XWING_CT_LEN)
        val nonce = sealedBundle.copyOfRange(XWING_CT_LEN, XWING_CT_LEN + 12)
        val body = sealedBundle.copyOfRange(XWING_CT_LEN + 12, sealedBundle.size)
        val ss = xwingDecaps(ct, clientRecKeypair)
        val key = hkdfSha256(ss, null, "dm-recovery-release-v4|$fidStr|$holdId".toByteArray(Charsets.US_ASCII), 32)
        val aad = "recovery-release:v4:$fidStr:$holdId".toByteArray(Charsets.US_ASCII)
        val pt = aesGcmDecrypt(key, nonce, body, aad)
        return pt.copyOfRange(0, 32) to pt.copyOfRange(32, 64)
    }

    /**
     * Open the one-hour grant a released 72-hour recovery returns (server
     * `password_reset_hold.seal_recovery_grant`): `X-Wing ct || nonce || AES-GCM`, keyed by
     * `HKDF-SHA256(ss, info = "dm-recovery-grant-v1|" || ctx)` with AAD `ctx` =
     * `recovery-grant:v1:<user_id>:<hold_id>`. Only the device key the hold was started with opens
     * it. TWIN: web `tnoCrypto.unsealRecoveryGrant` ↔ iOS `TnoCrypto.unsealRecoveryGrant`; vector in
     * `tests/fixtures/recovery_escrow_v1.json` `grant_unseal`.
     */
    fun unsealRecoveryGrant(
        clientRecKeypair: XWingKeyPair,
        userId: String,
        holdId: String,
        sealedGrant: ByteArray,
    ): String {
        require(sealedGrant.size >= XWING_CT_LEN + 12 + 16 + 1) { "invalid recovery grant length" }
        val ct = sealedGrant.copyOfRange(0, XWING_CT_LEN)
        val nonce = sealedGrant.copyOfRange(XWING_CT_LEN, XWING_CT_LEN + 12)
        val body = sealedGrant.copyOfRange(XWING_CT_LEN + 12, sealedGrant.size)
        val context = "recovery-grant:v1:${userId.trim().lowercase(Locale.ROOT)}:${holdId.trim().lowercase(Locale.ROOT)}"
            .toByteArray(Charsets.US_ASCII)
        val ss = xwingDecaps(ct, clientRecKeypair)
        try {
            val key = hkdfSha256(ss, null, concat("dm-recovery-grant-v1|".toByteArray(Charsets.US_ASCII), context), 32)
            return String(aesGcmDecrypt(key, nonce, body, context), Charsets.US_ASCII)
        } finally {
            zeroize(ss)
        }
    }

    /**
     * The proof a password reset presents for one family (server `_possession_tag`):
     * `HMAC-SHA256(ss, "dm-reset-pop-v1|<family>|<user>|<epoch>|" || SHA256(pub_user_kem || wrapped_vk))`
     * where `ss` is decapsulated from the server's challenge with the family's vault private key.
     * TWIN: web `tnoCrypto.resetPossessionProof`.
     */
    fun resetPossessionProof(
        possessionChallenge: ByteArray,
        privVaultSeed: ByteArray,
        familyId: String,
        userId: String,
        keyEpoch: Int,
        pubUserKem: ByteArray,
        wrappedVk: ByteArray,
    ): ByteArray {
        val kp = xwingKeygenDerand(privVaultSeed)
        val ss = xwingDecaps(possessionChallenge, kp)
        try {
            val binding = sha256(concat(pubUserKem, wrappedVk))
            return hmacSha256(ss, concat("dm-reset-pop-v1|$familyId|$userId|$keyEpoch|".toByteArray(Charsets.UTF_8), binding))
        } finally {
            zeroize(ss)
            kp.zeroize()
        }
    }

    // --- Slot 0x04 Client-Only Personal Diary (`VK_Journal`) -----------------
    const val SLOT_JOURNAL: Byte = 0x04

    fun wrapVkJournal(
        muk: ByteArray,
        vkJournal: ByteArray,
        userId: String,
        detNonce: ByteArray? = null,
    ): ByteArray {
        require(muk.size == 32 && vkJournal.size == 32) { "expected 32-byte MUK and vkJournal" }
        val key = hkdfSha256(muk, null, "dm-vk-journal-wrap-v1|$userId".toByteArray(Charsets.UTF_8), 32)
        val nonce = detNonce ?: ByteArray(12).also { rng.nextBytes(it) }
        val aad = "vk_journal:$userId".toByteArray(Charsets.UTF_8)
        return concat(byteArrayOf(1), nonce, aesGcmEncrypt(key, nonce, vkJournal, aad))
    }

    fun unwrapVkJournal(muk: ByteArray, wrapped: ByteArray, userId: String): ByteArray {
        require(wrapped.size == 61 && wrapped[0] == 1.toByte()) { "invalid wrapped vk_journal" }
        val key = hkdfSha256(muk, null, "dm-vk-journal-wrap-v1|$userId".toByteArray(Charsets.UTF_8), 32)
        val aad = "vk_journal:$userId".toByteArray(Charsets.UTF_8)
        return aesGcmDecrypt(key, wrapped.copyOfRange(1, 13), wrapped.copyOfRange(13, 61), aad)
    }

    fun deriveFallbackVkJournal(xwingSeed: ByteArray, userId: String): ByteArray {
        require(xwingSeed.size == 32) { "expected 32-byte xwingSeed" }
        return hkdfSha256(xwingSeed, null, "dm-vk-journal-v1|${userId.trim().lowercase()}".toByteArray(Charsets.UTF_8), 32)
    }

    /** Journal words with the place they were sealed for. The place is inside the seal, so the server
     *  can neither read nor change it. [familyId] is null for an entry sealed before the place was
     *  written; [memberId] alone is null for one that an earlier version edited, whose seal names the
     *  family only. */
    data class OpenedJournal(val text: String, val familyId: String?, val memberId: String?) {
        /** Whether the words were sealed for this journal. False for one that an import or a move
         *  brought, for one sealed before the place was written, and for one a server put in the wrong
         *  list. TWIN: web `journalWrittenHere`. */
        fun writtenIn(family: String, member: String): Boolean =
            familyId == family.trim().lowercase(Locale.ROOT) && (memberId == null || memberId == member.trim().lowercase(Locale.ROOT))
    }

    private fun journalDayAad(version: String, authorUserId: String, entryDateIso: String): String =
        "dossiermd/journal/$version|user:${authorUserId.trim().lowercase(Locale.ROOT)}|date:${entryDateIso.trim()}"

    private fun journalSubkey(version: String, vkJournal: ByteArray, aad: ByteArray): ByteArray =
        hkdfSha256(vkJournal, null, concat("dossiermd/envelope/$version/journal|".toByteArray(Charsets.US_ASCII), aad), 32)

    private val journalPlace = Regex("^family:([^|\n]+)\\|member:([^|\n]+)\n")

    /** The seal is bound to the author and the day only, so the words still open after an import or a
     *  move, which give the entry new ids. The family and the person whose journal it is are written
     *  before the words, so the app can tell where an entry was written.
     *  TWIN: web `tnoCrypto.ts` ↔ iOS `TnoCrypto.swift`. */
    fun encryptJournalProse(
        vkJournal: ByteArray,
        text: String,
        authorUserId: String,
        entryDateIso: String,
        familyId: String,
        memberId: String,
        detNonce: ByteArray? = null,
    ): String {
        require(vkJournal.size == 32) { "vkJournal must be 32 bytes" }
        val place = "family:${familyId.trim().lowercase(Locale.ROOT)}|member:${memberId.trim().lowercase(Locale.ROOT)}\n"
        require(journalPlace.matches(place)) { "a journal entry needs its family and person" }
        val aad = journalDayAad("v5", authorUserId, entryDateIso).toByteArray(Charsets.US_ASCII)
        val nonce = detNonce ?: ByteArray(12).also { rng.nextBytes(it) }
        val ct = aesGcmEncrypt(journalSubkey("v5", vkJournal, aad), nonce, (place + text).toByteArray(Charsets.UTF_8), aad)
        return b64uEncode(concat(byteArrayOf(SLOT_JOURNAL), nonce, ct))
    }

    /** Is this journal text in the one format this build writes? Another build's may be another. */
    fun isJournalProse(encryptedTextB64: String): Boolean =
        runCatching { b64uDecode(encryptedTextB64).let { it.size >= 29 && it[0] == SLOT_JOURNAL } }.getOrDefault(false)

    /** Opens every form: today's, then the two before it. [familyId] and [entryId] are only for an
     *  entry that an earlier version edited. */
    fun decryptJournalProse(
        vkJournal: ByteArray,
        encryptedTextB64: String,
        authorUserId: String,
        entryDateIso: String,
        familyId: String? = null,
        entryId: String? = null,
    ): OpenedJournal {
        require(vkJournal.size == 32) { "vkJournal must be 32 bytes" }
        val raw = b64uDecode(encryptedTextB64)
        require(raw.size >= 29 && raw[0] == SLOT_JOURNAL) { "invalid 0x04 journal ciphertext" }
        fun open(version: String, aadText: String): String {
            val aad = aadText.toByteArray(Charsets.US_ASCII)
            val pt = aesGcmDecrypt(journalSubkey(version, vkJournal, aad), raw.copyOfRange(1, 13), raw.copyOfRange(13, raw.size), aad)
            return String(pt, Charsets.UTF_8)
        }
        runCatching { open("v5", journalDayAad("v5", authorUserId, entryDateIso)) }.getOrNull()?.let { placed ->
            val place = requireNotNull(journalPlace.find(placed)) { "invalid journal place" }
            return OpenedJournal(placed.substring(place.value.length), place.groupValues[1], place.groupValues[2])
        }
        val family = familyId?.trim()?.lowercase(Locale.ROOT).orEmpty()
        val entry = entryId?.trim()?.lowercase(Locale.ROOT).orEmpty()
        if (family.isNotEmpty() && entry.isNotEmpty()) {
            runCatching { open("v4", "dm-journal-v3:v2:$family:$entry") }.getOrNull()?.let { return OpenedJournal(it, family, null) }
        }
        return OpenedJournal(open("v4", journalDayAad("v4", authorUserId, entryDateIso)), null, null)
    }
}
