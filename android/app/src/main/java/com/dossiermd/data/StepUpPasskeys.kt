package com.dossiermd.data

import android.content.Context
import android.os.Build
import androidx.annotation.RequiresApi
import androidx.credentials.CreatePublicKeyCredentialRequest
import androidx.credentials.CreatePublicKeyCredentialResponse
import androidx.credentials.CredentialManager
import androidx.credentials.GetCredentialRequest
import androidx.credentials.GetPublicKeyCredentialOption
import androidx.credentials.PublicKeyCredential
import androidx.credentials.exceptions.CreateCredentialCancellationException
import androidx.credentials.exceptions.CreateCredentialException
import androidx.credentials.exceptions.CreateCredentialNoCreateOptionException
import androidx.credentials.exceptions.CreateCredentialProviderConfigurationException
import androidx.credentials.exceptions.GetCredentialCancellationException
import androidx.credentials.exceptions.GetCredentialException
import androidx.credentials.exceptions.domerrors.InvalidStateError
import androidx.credentials.exceptions.publickeycredential.CreatePublicKeyCredentialDomException

// The platform passkey prompts: confirm with a passkey, and add one.
// Twins: web useRecentAuth.tsx and SecurityCards.tsx PasskeysCard ↔ iOS Data/StepUpPasskeys.swift.
class StepUpPasskeysUnavailable:IllegalStateException(com.dossiermd.ui.RECENT_AUTH_PASSKEY_UNAVAILABLE)
/** Why this phone could not add a passkey; the message is the copy to show. */
class PasskeyCreateRefused(message:String):IllegalStateException(message)
class StepUpPasskeys(private val creator:suspend(String)->String? = { throw StepUpPasskeysUnavailable() },private val supported:Boolean=true,private val provider:suspend(String)->String?) {
    /** Ask before the server starts a check: one that cannot be answered here must not be started. */
    fun requireSupported() { if(!supported) throw StepUpPasskeysUnavailable() }
    suspend fun assertion(optionsJson:String):String?=provider(optionsJson)
    /** The new credential's registration JSON, or null when the person closed the prompt. */
    suspend fun create(optionsJson:String):String?=creator(optionsJson)
    companion object {
        internal fun assertionRequest(optionsJson:String)=GetCredentialRequest.Builder()
            .addCredentialOption(GetPublicKeyCredentialOption(requestJson=optionsJson))
            .setPreferImmediatelyAvailableCredentials(false)
            .build()
        fun platform(context:Context)=StepUpPasskeys(creator={ options->
            if(Build.VERSION.SDK_INT<34) throw StepUpPasskeysUnavailable()
            platformCreate(context,options)
        },supported=Build.VERSION.SDK_INT>=34) { options->
            if(Build.VERSION.SDK_INT<34) throw StepUpPasskeysUnavailable()
            platformAssertion(context,options)
        }
        @RequiresApi(34)
        private suspend fun platformAssertion(context:Context,options:String):String? {
            return try {
                val result=CredentialManager.create(context).getCredential(context=context,request=assertionRequest(options))
                (result.credential as? PublicKeyCredential)?.authenticationResponseJson ?:throw StepUpPasskeysUnavailable()
            }catch(error:GetCredentialCancellationException){null}
            catch(error:GetCredentialException){throw StepUpPasskeysUnavailable()}
        }
        @RequiresApi(34)
        private suspend fun platformCreate(context:Context,options:String):String? {
            return try {
                val result=CredentialManager.create(context).createCredential(context=context,request=CreatePublicKeyCredentialRequest(options))
                (result as? CreatePublicKeyCredentialResponse)?.registrationResponseJson ?:throw PasskeyCreateRefused(com.dossiermd.ui.PASSKEY_CREATE_FAILED)
            }catch(error:CreateCredentialException){createRefusal(error)?.let{throw it};null}
        }
        /** Null when the person closed the prompt: that is not an error. */
        internal fun createRefusal(error:CreateCredentialException):PasskeyCreateRefused? = when {
            error is CreateCredentialCancellationException -> null
            error is CreateCredentialNoCreateOptionException || error is CreateCredentialProviderConfigurationException ->
                PasskeyCreateRefused(com.dossiermd.ui.PASSKEY_NO_PROVIDER)
            error is CreatePublicKeyCredentialDomException && error.domError is InvalidStateError ->
                PasskeyCreateRefused(com.dossiermd.ui.PASSKEY_ALREADY_ADDED)
            else -> PasskeyCreateRefused(com.dossiermd.ui.PASSKEY_CREATE_FAILED)
        }
    }
}
