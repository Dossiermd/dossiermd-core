package com.dossiermd.operator

import android.content.SharedPreferences
import androidx.core.content.edit

/** The console this phone is paired with. Nothing here is a secret: the key stays in the Keystore,
 *  and a session is never stored. */
data class PairedConsole(val origin: String, val email: String, val credentialId: String) {
    val keyAlias get() = "operator-$credentialId"
}

class PairedConsoleStore(private val preferences: SharedPreferences) {
    fun read(): PairedConsole? {
        return PairedConsole(
            preferences.getString("origin", null) ?: return null,
            preferences.getString("email", null) ?: return null,
            preferences.getString("credential_id", null) ?: return null,
        )
    }

    fun write(paired: PairedConsole) = preferences.edit(commit = true) {
        putString("origin", paired.origin)
        putString("email", paired.email)
        putString("credential_id", paired.credentialId)
    }

    fun clear() = preferences.edit(commit = true) { clear() }
}
