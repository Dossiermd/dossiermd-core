// TWIN: ios/DossierMD/Data/SessionEnd.swift - keep the codes and keepsOfflineData identical.
package com.dossiermd.data

import com.dossiermd.data.offline.OfflinePolicy
import retrofit2.HttpException

/**
 * Why DossierMD refused a token refresh. The backend answers every refusal on `/auth/refresh` as
 * `{"detail":{"code":"refresh_expired|invalid|revoked|device_revoked","message":...}}`, checking
 * revocation before expiry, so an expired token that was also revoked answers `revoked`.
 *
 * Only [EXPIRED] may keep the offline vault and the unsent queue: the same person signs back in and
 * finds them. Every other refusal, and anything we cannot read ([UNKNOWN]), wipes as before.
 */
enum class RefreshRefusal(val code: String?) {
    EXPIRED("refresh_expired"), REVOKED("revoked"), DEVICE_REVOKED("device_revoked"), INVALID("invalid"), UNKNOWN(null);

    val keepsOfflineData: Boolean get() = this == EXPIRED

    companion object {
        fun fromCode(code: String?): RefreshRefusal = entries.firstOrNull { it.code != null && it.code == code } ?: UNKNOWN

        /** UNKNOWN unless OfflinePolicy.isApiRejection(e). Shared-flight callers inspect a buffered
         *  copy, so a first caller reading EXPIRED cannot make another caller see UNKNOWN. */
        fun of(e: Throwable?): RefreshRefusal {
            // isApiRejection reads only the Content-Type header, never the body, so it goes first.
            if (!OfflinePolicy.isApiRejection(e)) return UNKNOWN
            // The same exception isApiRejection accepted: the first 401/403 in the cause chain.
            val http = generateSequence(e) { it.cause }.take(8)
                .filterIsInstance<HttpException>()
                .firstOrNull { it.code() == 401 || it.code() == 403 } ?: return UNKNOWN
            return try {
                val detail = peekErrorDetail(http)?.takeIf { it.isJsonObject }?.asJsonObject ?: return UNKNOWN
                fromCode(detail.get("code")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString)
            } catch (_: Exception) {
                UNKNOWN
            }
        }
    }
}

/** A password change the server accepted but answered without a token pair. NOT an IOException:
 *  OfflinePolicy reads those as "offline", and this is DossierMD answering. */
class PasswordChangedWithoutTokens : Exception("password changed; server sent no tokens")

/** The server never saved a credential change whose answer was lost, and now never will. The message
 *  is the copy to show. TWIN: web `ChangeNotSavedError` ↔ iOS `ChangeNotSaved`. */
class ChangeNotSaved(message: String) : Exception(message)
