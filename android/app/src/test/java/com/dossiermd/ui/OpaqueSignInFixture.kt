package com.dossiermd.ui

import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.math.BigInteger
import java.nio.ByteBuffer
import java.text.Normalizer
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.bouncycastle.crypto.ec.CustomNamedCurves
import org.bouncycastle.util.BigIntegers

/**
 * A minimal RFC 9807 `OPAQUE-P256-SHA256` SERVER for sign-in fixtures: it registers one account
 * through the app's own client code, then answers that account's `KE1` with a `KE2` the real
 * client accepts. The app never posts to the legacy `/auth/login`, so a fixture that wants a
 * session has to speak this. Fixed keys and nonces: a test double, never a security boundary.
 */
internal class FakeOpaqueAccount(private val email: String, password: String, secretKey: String? = null) {
    private val curve = CustomNamedCurves.getByName("secp256r1")
    private val oprfKey = scalar(0x21)
    private val serverPriv = scalar(0x41)
    private val serverPub = curve.g.multiply(serverPriv).normalize().getEncoded(true)
    private val record: ByteArray

    /** The unlock key the client derives at sign-in, for a fixture that wraps vault keys under it. */
    val muk: ByteArray

    init {
        val (blind, blinded) = TnoCrypto.oprfBlind(password, secretKey)
        val registered = TnoCrypto.opaqueClientFinishRegistration(
            password = password,
            blindScalar = blind,
            evaluatedElement = multiply(oprfKey, blinded),
            serverPublicKey = serverPub,
            userIdentity = email,
            secretKey = secretKey,
        )
        record = registered.first
        muk = registered.second
    }

    private fun scalar(seed: Int): BigInteger = BigInteger(1, ByteArray(32) { (it + seed).toByte() }).mod(curve.n)

    private fun multiply(k: BigInteger, point: ByteArray): ByteArray =
        curve.curve.decodePoint(point).multiply(k).normalize().getEncoded(true)

    private fun dh(k: BigInteger, point: ByteArray): ByteArray = BigIntegers.asUnsignedByteArray(
        32, curve.curve.decodePoint(point).multiply(k).normalize().affineXCoord.toBigInteger(),
    )

    private fun u16(n: Int): ByteArray = byteArrayOf((n ushr 8).toByte(), n.toByte())

    private fun ascii(text: String): ByteArray = text.toByteArray(Charsets.US_ASCII)

    /** What `auth/opaque/reset/start` answers for a new password's blinded element. */
    fun evaluate(blinded: ByteArray): Pair<ByteArray, ByteArray> = multiply(oprfKey, blinded) to serverPub

    /** The server's `KE2` for the client's [ke1]. */
    fun ke2(ke1: ByteArray): ByteArray {
        require(ke1.size == TnoCrypto.OPAQUE_KE1_LEN) { "invalid KE1 length" }
        val clientEphPub = ke1.copyOfRange(65, 98)
        val clientPub = record.copyOfRange(1, 34)
        val maskingKey = record.copyOfRange(34, 66)
        val envelope = record.copyOfRange(66, 130)
        val maskingNonce = ByteArray(32) { 0x5b }
        val serverNonce = ByteArray(32) { 0x5c }
        val pad = TnoCrypto.hkdfExpand(maskingKey, TnoCrypto.concat(maskingNonce, ascii("CredentialResponsePad")), 97)
        val credentials = TnoCrypto.concat(serverPub, envelope)
        val masked = ByteArray(97) { (pad[it].toInt() xor credentials[it].toInt()).toByte() }
        val ephPriv = scalar(0x61)
        val ke2WithoutMac = TnoCrypto.concat(
            multiply(oprfKey, ke1.copyOfRange(0, 33)),
            maskingNonce,
            masked,
            serverNonce,
            curve.g.multiply(ephPriv).normalize().getEncoded(true),
        )
        val context = ascii("dossiermd-opaque-v2")
        val serverId = ascii("dossiermd-server")
        val clientId = Normalizer.normalize(email.trim().lowercase(Locale.ROOT), Normalizer.Form.NFKC)
            .toByteArray(Charsets.UTF_8)
        val preambleHash = TnoCrypto.sha256(
            TnoCrypto.concat(
                ascii("OPAQUEv1-"), u16(context.size), context, u16(clientId.size), clientId,
                ke1, u16(serverId.size), serverId, ke2WithoutMac,
            ),
        )
        val prk = TnoCrypto.hkdfExtract(
            ByteArray(0),
            TnoCrypto.concat(dh(ephPriv, clientEphPub), dh(serverPriv, clientEphPub), dh(ephPriv, clientPub)),
        )
        val handshake = TnoCrypto.expandLabel(prk, ascii("HandshakeSecret"), preambleHash, 32)
        val serverMacKey = TnoCrypto.expandLabel(handshake, ascii("ServerMAC"), ByteArray(0), 32)
        val serverMac = Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(serverMacKey, "HmacSHA256")) }
            .doFinal(preambleHash)
        return TnoCrypto.concat(ke2WithoutMac, serverMac)
    }
}

/** The issuer key every [onOpaqueSignIn] fixture signs its grant epoch with. */
internal val FIXTURE_ISSUER_SEED = ByteArray(32) { (it + 0x71).toByte() }

/** A grant epoch signed by [issuerSeed], valid now: what `auth/vault-epoch` and `auth/vault-keys` carry. */
internal fun fixtureGrantEpoch(issuerSeed: ByteArray = FIXTURE_ISSUER_SEED): Map<String, Any> {
    val epochKey = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 0x11).toByte() }).publicKey
    val kid = "fixture-epoch-01"
    val issuedAt = System.currentTimeMillis() / 1000L - 60L
    val expiresAt = issuedAt + 3_600L
    val message = TnoCrypto.concat(
        "dm-grant-epoch-v1|".toByteArray(Charsets.US_ASCII),
        kid.toByteArray(Charsets.US_ASCII),
        ByteBuffer.allocate(8).putLong(issuedAt).array(),
        ByteBuffer.allocate(8).putLong(expiresAt).array(),
        epochKey,
    )
    return mapOf(
        "kid" to kid,
        "issued_at" to issuedAt,
        "expires_at" to expiresAt,
        "public_key" to TnoCrypto.b64uEncode(epochKey),
        "issuer_public_key" to TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)),
        "signature" to TnoCrypto.b64uEncode(TnoCrypto.ed25519Sign(issuerSeed, message)),
    )
}

/**
 * Stub the sign-in the app performs. It never posts to the legacy `auth/login`: a round is the
 * server-key check (`auth/vault-epoch`), the two OPAQUE steps and the key fetch (`auth/vault-keys`).
 *
 * Any email signs in with [password]. [finish] answers `auth/opaque/login/finish`, which is where a
 * token pair or a second-factor challenge comes back (what an `auth/login` stub used to answer).
 * This fixture's issuer key is confirmed as the server's first-use pin, as a person would on the
 * sign-in form, so call [resetOpaqueSignIn] when the test ends. The account has no vault keys: the
 * round unlocks an empty vault, which is enough for every flow that does not read sealed data.
 */
internal fun FakeApi.onOpaqueSignIn(password: String, finish: (RecordedRequest) -> MockResponse): FakeApi {
    val gson = Gson()
    val epoch = fixtureGrantEpoch()
    val accounts = ConcurrentHashMap<String, FakeOpaqueAccount>()
    VaultCustody.confirmServerKeyPin(
        baseUrl,
        TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(FIXTURE_ISSUER_SEED)),
        null,
    )
    on("auth/vault-epoch", gson.toJson(mapOf("epoch" to epoch, "recovery_escrow_enabled" to false, "tno_mode" to "enforce")))
    on("auth/vault-keys", gson.toJson(mapOf("user_id" to "fixture-user", "has_secret_key" to false, "vault_epoch" to epoch)))
    onMethodResponse("auth/opaque/login/start", "POST") { request ->
        val sent = JsonParser.parseString(request.body.readUtf8()).asJsonObject
        val email = sent.get("email").asString
        val account = accounts.getOrPut(email.trim().lowercase(Locale.ROOT)) { FakeOpaqueAccount(email, password) }
        val ke2 = account.ke2(TnoCrypto.b64uDecode(sent.get("ke1").asString))
        MockResponse().setHeader("Content-Type", "application/json")
            .setBody(gson.toJson(mapOf("ceremony_id" to "fixture-ceremony", "ke2" to TnoCrypto.b64uEncode(ke2))))
    }
    onMethodResponse("auth/opaque/login/finish", "POST", finish)
    return this
}

/** [onOpaqueSignIn] answering `auth/opaque/login/finish` with [finishBody]. */
internal fun FakeApi.onOpaqueSignIn(password: String, finishBody: String): FakeApi =
    onOpaqueSignIn(password) { MockResponse().setHeader("Content-Type", "application/json").setBody(finishBody) }

/** Answer the password proof every password-confirmed form of [account] runs first. */
internal fun FakeApi.onPasswordProof(account: FakeOpaqueAccount): FakeApi =
    onMethodResponse("auth/opaque/reauth/start", "POST") { request ->
        val ke1 = JsonParser.parseString(request.body.readUtf8()).asJsonObject.get("ke1").asString
        MockResponse().setHeader("Content-Type", "application/json").setBody(
            Gson().toJson(mapOf("ceremony_id" to "reauth-1", "ke2" to TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(ke1))))),
        )
    }

/** Forget what [onOpaqueSignIn] and a fixture sign-in left in the process-wide custody state. */
internal fun resetOpaqueSignIn() {
    VaultCustody.clearAll()
    VaultCustody.resetPinsForTest()
}
