// TWIN: web/src/lib/emailVerification.ts ↔ ios/DossierMD/UI/EmailVerification.swift ↔ server
// app/services/email_verification.py normalize_code. Vectors pinned in TwinLogicTest.kt.
package com.dossiermd.ui

import com.google.gson.JsonParser
import retrofit2.HttpException

const val CODE_LENGTH = 6
const val CODE_INVALID_COPY = "That code is wrong or has expired."
const val RESEND_COPY = "Didn't get it? Resend"
const val VERIFIED_COPY = "Verified"
const val UNVERIFIED_COPY = "Unverified"
const val PENDING_COPY = "Waiting for confirmation"
const val CANCEL_CHANGE_COPY = "Cancel change"
const val CHANGE_CANCELLED_COPY = "Email change cancelled."
const val CANCEL_CHANGE_FAILED_COPY = "Couldn't cancel the change. Try again."
fun codeSentCopy(email: String) = "We sent a 6-digit code to $email."
// TWIN: web/src/lib/emailVerification.ts ↔ ios/DossierMD/UI/EmailVerification.swift.
fun changeCodeSentCopy(email: String) = "If this address can be used, we sent a 6-digit code to $email."

// Keep ONLY ASCII digits: a digit range is identical in every language, whereas
// "whitespace" is not (JS \s, Python isspace(), Kotlin isWhitespace() all differ).
fun normalizeCode(s: String): String = s.filter { it in '0'..'9' }

fun isCompleteCode(s: String): Boolean =
    normalizeCode(s).let { c -> c.length == CODE_LENGTH && c.all { it in '0'..'9' } }

fun emailBadge(status: String): String? = when (status) {
    "verified" -> VERIFIED_COPY
    "unverified" -> UNVERIFIED_COPY
    else -> null
}

fun canVerify(status: String): Boolean = status == "unverified"

fun isVerificationSent(x: Any?): Boolean =
    (x as? Map<*, *>)?.get("status") == "verification_sent"

fun codeErrorMessage(err: Throwable): String? {
    val http = err as? HttpException ?: return null
    if (http.code() != 400) return null
    val detail = runCatching {
        JsonParser.parseString(http.response()?.errorBody()?.string().orEmpty())
            .takeIf { it.isJsonObject }?.asJsonObject?.get("detail")
            ?.takeIf { it.isJsonObject }?.asJsonObject
    }.getOrNull()
    val code = detail?.get("code")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
    if (code == null || code == "code_invalid") return CODE_INVALID_COPY
    return detail?.get("message")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
}
