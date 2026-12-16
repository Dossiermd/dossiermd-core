package com.dossiermd.data

import android.content.Context
import android.os.Build
import androidx.annotation.RequiresApi
import androidx.credentials.CredentialManager
import androidx.credentials.GetCredentialRequest
import androidx.credentials.GetPublicKeyCredentialOption
import androidx.credentials.PublicKeyCredential
import androidx.credentials.exceptions.GetCredentialCancellationException
import androidx.credentials.exceptions.GetCredentialException

// Assertion only. Twins: web useRecentAuth.tsx ↔ iOS Data/StepUpPasskeys.swift.
class StepUpPasskeysUnavailable:IllegalStateException(com.dossiermd.ui.RECENT_AUTH_PASSKEY_UNAVAILABLE)
class StepUpPasskeys(private val provider:suspend(String)->String?) {
    suspend fun assertion(optionsJson:String):String?=provider(optionsJson)
    companion object {
        internal fun assertionRequest(optionsJson:String)=GetCredentialRequest.Builder()
            .addCredentialOption(GetPublicKeyCredentialOption(requestJson=optionsJson))
            .setPreferImmediatelyAvailableCredentials(false)
            .build()
        fun platform(context:Context)=StepUpPasskeys { options->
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
    }
}
