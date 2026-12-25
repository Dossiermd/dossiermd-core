package com.dossiermd.data
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36],application=android.app.Application::class)
class StepUpPasskeysTest {
    @Test fun publicKeyRequestPopulatesBothProviderBundlesAndSubtype() {
        val json="""{"challenge":"dGVzdA","rpId":"example.com","userVerification":"required"}"""
        val request=StepUpPasskeys.assertionRequest(json)
        assertFalse(request.preferImmediatelyAvailableCredentials)
        assertEquals(1,request.credentialOptions.size)
        val option=request.credentialOptions.single()
        assertTrue(option is androidx.credentials.GetPublicKeyCredentialOption)
        assertEquals("androidx.credentials.TYPE_PUBLIC_KEY_CREDENTIAL",option.type)
        for(bundle in listOf(option.requestData,option.candidateQueryData)) {
            assertEquals(json,bundle.getString("androidx.credentials.BUNDLE_KEY_REQUEST_JSON"))
            assertEquals("androidx.credentials.BUNDLE_VALUE_SUBTYPE_GET_PUBLIC_KEY_CREDENTIAL_OPTION",bundle.getString("androidx.credentials.BUNDLE_KEY_SUBTYPE"))
        }
    }
    @Test fun assertionProviderReturnsWebAuthnWithoutCreatingSession()=runBlocking {
        val expected="""{"id":"abc","rawId":"abc","type":"public-key","response":{"clientDataJSON":"YQ","authenticatorData":"Yg","signature":"Yw","userHandle":null}}"""
        val adapter=StepUpPasskeys { options->assertTrue(options.contains("challenge"));expected }
        assertEquals(expected,adapter.assertion("""{"challenge":"test","rpId":"example.com","userVerification":"required"}"""))
    }
    @Test fun cancellationDoesNotProduceAnAssertion()=runBlocking { assertNull(StepUpPasskeys {null}.assertion("{}")) }
    @Test fun creatingAPasskeySaysWhyItFailedAndCancellingIsNotAFailure() {
        assertNull(StepUpPasskeys.createRefusal(androidx.credentials.exceptions.CreateCredentialCancellationException()))
        assertEquals(com.dossiermd.ui.PASSKEY_NO_PROVIDER,StepUpPasskeys.createRefusal(androidx.credentials.exceptions.CreateCredentialNoCreateOptionException())!!.message)
        assertEquals(com.dossiermd.ui.PASSKEY_ALREADY_ADDED,StepUpPasskeys.createRefusal(androidx.credentials.exceptions.publickeycredential.CreatePublicKeyCredentialDomException(androidx.credentials.exceptions.domerrors.InvalidStateError()))!!.message)
        assertEquals(com.dossiermd.ui.PASSKEY_CREATE_FAILED,StepUpPasskeys.createRefusal(androidx.credentials.exceptions.CreateCredentialUnknownException())!!.message)
    }
}
