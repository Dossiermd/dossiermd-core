package com.dossiermd.operator

import com.google.gson.JsonObject
import java.math.BigInteger
import java.security.MessageDigest
import java.security.interfaces.ECPublicKey
import java.util.Base64
import okhttp3.HttpUrl.Companion.toHttpUrl

/**
 * The messages the phone's key signs. They have the form of a WebAuthn passkey's, so the server
 * checks a phone with the same code as a passkey (ADR-0084).
 */
object PhoneCredential {
    private const val USER_PRESENT = 0x01
    private const val USER_VERIFIED = 0x04
    private const val HAS_KEY = 0x40

    fun base64Url(bytes: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(bytes)

    private fun sha256(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes)

    private fun clientData(type: String, options: JsonObject, origin: String): ByteArray =
        JsonObject().apply {
            addProperty("type", type)
            addProperty("challenge", options["challenge"].asString)
            // Always the paired console, never something the answer named.
            addProperty("origin", origin)
            addProperty("crossOrigin", false)
        }.toString().toByteArray()

    /** Relying party, flags, and a counter that is always 0: the key can't be copied, so none is kept. */
    private fun authenticatorData(origin: String, flags: Int): ByteArray =
        sha256(origin.toHttpUrl().host.toByteArray()) + flags.toByte() + ByteArray(4)

    private fun credential(id: String, response: JsonObject) = JsonObject().apply {
        addProperty("id", id)
        addProperty("rawId", id)
        addProperty("type", "public-key")
        add("response", response)
    }

    /** The answer to a pairing challenge: the public half of the new key. */
    fun registration(options: JsonObject, origin: String, credentialId: ByteArray, key: ECPublicKey): JsonObject {
        val data = authenticatorData(origin, USER_PRESENT or USER_VERIFIED or HAS_KEY) +
            ByteArray(16) + // no authenticator model
            byteArrayOf((credentialId.size shr 8).toByte(), credentialId.size.toByte()) + credentialId +
            coseKey(key)
        // CBOR: {"fmt": "none", "attStmt": {}, "authData": data}
        val attestation = byteArrayOf(0xA3.toByte()) + cborText("fmt") + cborText("none") +
            cborText("attStmt") + 0xA0.toByte() + cborText("authData") + cborBytes(data)
        return credential(base64Url(credentialId), JsonObject().apply {
            addProperty("clientDataJSON", base64Url(clientData("webauthn.create", options, origin)))
            addProperty("attestationObject", base64Url(attestation))
        })
    }

    /** The answer to a sign-in or confirmation challenge, before the key signs [message]. */
    class Unsigned internal constructor(private val clientData: ByteArray, private val data: ByteArray) {
        val message: ByteArray get() = data + sha256(clientData)

        fun signed(id: String, signature: ByteArray) = credential(id, JsonObject().apply {
            addProperty("clientDataJSON", base64Url(clientData))
            addProperty("authenticatorData", base64Url(data))
            addProperty("signature", base64Url(signature))
        })
    }

    fun unsignedAssertion(options: JsonObject, origin: String) =
        Unsigned(clientData("webauthn.get", options, origin), authenticatorData(origin, USER_PRESENT or USER_VERIFIED))

    /** COSE: {1: 2 (EC2), 3: -7 (ES256), -1: 1 (P-256), -2: x, -3: y} */
    private fun coseKey(key: ECPublicKey): ByteArray =
        byteArrayOf(0xA5.toByte(), 0x01, 0x02, 0x03, 0x26, 0x20, 0x01, 0x21) + cborBytes(coordinate(key.w.affineX)) +
            0x22 + cborBytes(coordinate(key.w.affineY))

    /** 32 bytes, big-endian: BigInteger drops leading zeros and may add a sign byte. */
    private fun coordinate(value: BigInteger): ByteArray =
        value.toByteArray().let { if (it.size > 32) it.takeLast(32).toByteArray() else ByteArray(32 - it.size) + it }

    private fun cborText(text: String) = byteArrayOf((0x60 + text.length).toByte()) + text.toByteArray()

    private fun cborBytes(bytes: ByteArray): ByteArray = when {
        bytes.size < 256 -> byteArrayOf(0x58, bytes.size.toByte())
        else -> byteArrayOf(0x59, (bytes.size shr 8).toByte(), bytes.size.toByte())
    } + bytes
}
