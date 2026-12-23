package com.dossiermd.operator

import com.google.gson.JsonParser
import java.math.BigInteger
import java.security.AlgorithmParameters
import java.security.KeyFactory
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec
import java.security.spec.ECParameterSpec
import java.security.spec.ECPoint
import java.security.spec.ECPublicKeySpec
import java.util.Base64
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** The same bytes as the server suite's phone, which the real routes accept (tests/test_admin_phones.py). */
class PhoneCredentialTest {
    private val fixture = JsonParser.parseString(
        javaClass.getResource("/operator_phone_key_v1.json")!!.readText(),
    ).asJsonObject
    private val origin = fixture["origin"].asString
    private val id = fixture["credential_id"].asString
    private val key = fixture["public_key"].asJsonObject.let {
        val curve = AlgorithmParameters.getInstance("EC").apply { init(ECGenParameterSpec("secp256r1")) }
        val point = ECPoint(BigInteger(it["x"].asString, 16), BigInteger(it["y"].asString, 16))
        KeyFactory.getInstance("EC")
            .generatePublic(ECPublicKeySpec(point, curve.getParameterSpec(ECParameterSpec::class.java))) as ECPublicKey
    }

    private fun decoded(text: String) = Base64.getUrlDecoder().decode(text)

    @Test fun registersTheKeyAsTheServerReadsIt() = assertEquals(
        fixture["registration"],
        PhoneCredential.registration(fixture["creation_options"].asJsonObject, origin, decoded(id), key),
    )

    @Test fun signsWhatTheServerChecks() {
        val expected = fixture["assertion"].asJsonObject
        val signature = decoded(expected["response"].asJsonObject["signature"].asString)
        val unsigned = PhoneCredential.unsignedAssertion(fixture["request_options"].asJsonObject, origin)
        assertEquals(expected, unsigned.signed(id, signature))
        assertTrue(Signature.getInstance("SHA256withECDSA").run {
            initVerify(key)
            update(unsigned.message)
            verify(signature)
        })
    }

    @Test fun signsForThePairedConsoleWhateverTheAnswerNames() {
        val options = JsonParser.parseString("""{"challenge":"abc","rpId":"evil.example","origin":"https://evil.example"}""")
        val response = PhoneCredential.unsignedAssertion(options.asJsonObject, origin).signed(id, ByteArray(1))["response"].asJsonObject
        val honest = fixture["assertion"].asJsonObject["response"].asJsonObject
        assertEquals(honest["authenticatorData"], response["authenticatorData"])
        assertTrue(origin in String(decoded(response["clientDataJSON"].asString)))
    }
}
