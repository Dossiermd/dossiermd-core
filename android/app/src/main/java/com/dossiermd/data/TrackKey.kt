package com.dossiermd.data

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import com.dossiermd.data.offline.openOrCreateDeviceKey
import java.security.KeyStore
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/**
 * The non-exportable Android Keystore key that seals the recorded GPS route kept on this phone
 * ([com.dossiermd.ui.PendingTrackStore]). It needs no user authentication, because the recorder
 * saves while the screen is locked. Not StrongBox: a long ride is several hundred kilobytes,
 * re-sealed every half minute, and a secure element streams only tens of kilobytes a second.
 */
object TrackKey {
    private const val KEY_ALIAS = "dm_gps_track_v1"
    private const val KEYSTORE = "AndroidKeyStore"

    private fun keyStore(): KeyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }

    private fun createKey(): SecretKey {
        val spec = KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).apply { init(spec) }.generateKey()
    }

    @Synchronized
    fun get(): SecretKey = openOrCreateDeviceKey(
        aliasPresent = { keyStore().containsAlias(KEY_ALIAS) },
        read = { keyStore().getKey(KEY_ALIAS, null) as? SecretKey },
        create = ::createKey,
    )

    fun delete() {
        runCatching { keyStore().deleteEntry(KEY_ALIAS) }
    }
}
