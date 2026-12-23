// TWIN: web/src/lib/authMessages.ts ↔ ios/DossierMD/UI/AuthMessages.swift.
// Strict ASCII durations, English HTTP dates (RFC850 receipt-year +50 rule), local deadlines and copy.
package com.dossiermd.ui

import org.json.JSONObject
import retrofit2.HttpException
import com.dossiermd.data.peekErrorDetail
import java.time.LocalDateTime
import java.time.ZoneOffset
import kotlin.math.ceil

const val INVALID_SIGNIN = "We couldn't sign you in. Check your email and password, or reset your password."
const val EMAIL_ALTERNATIVE = "For your security, open a fresh sign-in link from your email, or enter its sign-in code here."
const val EMAIL_LINK_REQUESTED = "If this address can receive a sign-in link, we'll email one. You can also use a passkey or reset your password."
const val PASSKEY_CANCELLED = "Passkey sign-in was cancelled or no passkey was available. Try again, or use your password."
const val SECURITY_STORE_UNAVAILABLE = "Sign-in checks are temporarily unavailable. Try again in 5 seconds."
// 400 reset_invalid. Reset links open on the web; the copy is shared, no native endpoint.
const val RESET_INVALID = "This reset link is no longer valid. Request a new one."
// 400 totp_used: one authenticator step authorises one change, once.
const val TOTP_USED = "That code was already used. Wait for a new code and try again."
// Account security notices (bell, lock screen); twin of web authMessages.ts securityNoticeCopy.
const val SESSION_REUSE_TITLE = "A DossierMD session was signed out"
const val SESSION_REUSE_NOTICE = "We signed out this session because its sign-in credential was used again. Sign in again and review Settings → Security if this wasn't you."
const val TWOFA_ENABLED_TITLE = "Two-factor authentication turned on"
const val TWOFA_ENABLED_NOTICE = "Two-factor authentication was turned on for your DossierMD account. If this wasn't you, change your password and review your signed-in devices."
const val TWOFA_DISABLED_TITLE = "Two-factor authentication turned off"
const val TWOFA_DISABLED_NOTICE = "Two-factor authentication was turned off for your DossierMD account. If this wasn't you, change your password and review your signed-in devices."
const val TWOFA_REISSUE_TITLE = "New recovery codes created"
const val TWOFA_RECOVERY_REISSUE = "New recovery codes were created for your DossierMD account. All earlier recovery codes were replaced. If this wasn't you, change your password and review your signed-in devices."
// 409 refresh_superseded: a newer owner replaced this session; queued work is kept.
const val REFRESH_SUPERSEDED = "Sign in again to continue. Your saved records are safe."
// TWIN: iOS, which has no route recorder and names the workout only.
const val UNSENT_WORK_NOT_KEPT = "Couldn't keep your unfinished workout or recorded route. Sign in again to continue without it."
// Recovery-code step (ui/TwoFactorRecovery.kt); twin of web authMessages.ts.
const val RECOVERY_SAVED_LABEL = "I saved these recovery codes somewhere safe."
const val RECOVERY_FINISH = "Finish"
const val RECOVERY_REPLACED = "These recovery codes were replaced. Get new recovery codes to see the ones that work."
const val RECOVERY_NOT_SHOWN = "Your recovery codes were created, but they never reached you. Get new recovery codes to see the ones that work."
const val RECOVERY_ACK_RETRY = "We couldn't record that you saved these codes. They still work. Press Finish again."
const val RECOVERY_REISSUE_WARNING = "New codes replace all earlier recovery codes."
const val RECOVERY_GET_NEW = "Get new recovery codes"
// A factor or Secret Key change whose answer was lost (DossierMDRepository.sendChange).
const val CHANGE_NOT_SAVED = "The change wasn't saved. Check your connection and try again."
const val SECRET_KEY_UNCONFIRMED = "We couldn't confirm the change. Keep this Secret Key: you may now need it to sign in."
const val SECRET_KEY_SAVED = "I've saved this key"
// The passkey step after a correct password.
const val PASSKEY_FACTOR_UNAVAILABLE = "This device can't use passkeys. Sign in on a device that can, reset your password, or add an authenticator app."
const val PASSKEY_FACTOR_CANCELLED = "Passkey check was cancelled. Try again."
// A passkey-only account proves it with the passkey; a held reset needs a proof.
const val PASSKEY_REQUIRED = "Use your passkey to confirm it's you."
const val RESET_HOLD_PROOF_REQUIRED = "Enter your password or use a passkey to cancel the reset."
const val RESET_HOLD_PASSKEY_TOO_NEW = "That passkey was added after the reset was requested. Use your password or an older passkey."
/** A wrong current password in a re-auth (the server's 400 "current password is incorrect"). */
const val REAUTH_WRONG_PASSWORD = "That password didn't match."
/** A sign-in refused because this device's clock puts the server's signed key epoch outside its
 *  validity window ([epochOutsideDeviceClock]). */
const val DEVICE_CLOCK_WRONG = "Check your device's date and time, then try again. Sign-in needs them to be set correctly."
/** The grace either side of a signed grant epoch, the same 300 s as `TnoCrypto.verifyGrantEpoch`. */
private const val EPOCH_CLOCK_GRACE_SEC = 300L

// TWIN: web/src/lib/authMessages.ts ↔ iOS UI/AuthMessages.swift epochOutsideDeviceClock.
/** True when this device's clock ([nowSec]) lies outside a signed epoch's validity window, so the
 *  epoch check failed because of the clock. */
fun epochOutsideDeviceClock(nowSec: Long, issuedAt: Long, expiresAt: Long): Boolean =
    nowSec < issuedAt - EPOCH_CLOCK_GRACE_SEC || nowSec > expiresAt + EPOCH_CLOCK_GRACE_SEC
// Notification-bell rows for account security; twin of web NotificationsBell.tsx.
const val RESET_HOLD_TITLE = "A password reset is waiting"
const val RESET_HOLD_NOTICE = "It takes effect after a waiting period. If this wasn't you, cancel it in Settings → Security."
const val SHARE_USED_TITLE = "Someone opened a link you shared"
const val SHARE_USED_NOTICE = "If you didn't expect this, revoke the link in Sharing & access."
// A widening change to automatic family sharing tells every owner. Twin: web NotificationsBell.tsx ↔ iOS UI/AuthMessages.swift.
const val SHARING_POLICY_TITLE = "Automatic family sharing changed"
const val SHARING_POLICY_NOTICE = "Someone in your family let automatic sharing reach further. Check it in Settings."
// A full export tells every owner of the family. Fixed copy, no names. Twin: web NotificationsBell.tsx ↔ iOS UI/AuthMessages.swift.
const val EXPORT_ORDERED_TITLE = "A copy of your family's data was requested"
const val EXPORT_ORDERED_NOTICE = "If you didn't expect this, change your password and review your devices in Settings → Security."

const val RECOVERY_HOLD_TITLE = "An account recovery is waiting"

/** The `security_reset_hold` bell row. One row serves every hold, so its copy follows `/me`'s
 *  `reset_hold_kind`: [banner] is that hold's own sentence (`ui/RecoveryEscrow.kt` holdBanner).
 *  TWIN: web authMessages.ts ↔ iOS UI/AuthMessages.swift `resetHoldNotice`; pinned by
 *  auth_messages_v1.json `resetHoldNoticeCases`. */
fun resetHoldNotice(kind: String?, banner: String?): Pair<String, String> =
    (if (kind == "recovery" || kind == "recovery_ready") RECOVERY_HOLD_TITLE else RESET_HOLD_TITLE) to
        (banner?.takeIf { it.isNotEmpty() } ?: RESET_HOLD_NOTICE)

/** Fixed title and body for a projected account-security bell kind; null for any other kind. */
fun securityNoticeCopy(kind: String): Pair<String, String>? = when (kind) {
    "session_reuse" -> SESSION_REUSE_TITLE to SESSION_REUSE_NOTICE
    "twofa_enable" -> TWOFA_ENABLED_TITLE to TWOFA_ENABLED_NOTICE
    "twofa_disable" -> TWOFA_DISABLED_TITLE to TWOFA_DISABLED_NOTICE
    "twofa_reissue" -> TWOFA_REISSUE_TITLE to TWOFA_RECOVERY_REISSUE
    "security_reset_hold" -> RESET_HOLD_TITLE to RESET_HOLD_NOTICE
    "security_export" -> EXPORT_ORDERED_TITLE to EXPORT_ORDERED_NOTICE
    "key_change" -> KeyChangeCopy.NOTICE_TITLE to KeyChangeCopy.NOTICE
    "emergency_key_change" -> KeyChangeCopy.EMERGENCY_NOTICE_TITLE to KeyChangeCopy.EMERGENCY_NOTICE
    else -> null
}

// TWIN: web SecurityCards.tsx ↔ iOS UI/AuthMessages.swift. [formattedDate] is already in the
// account's format; this never decides how a date reads.
const val RESET_HOLD_CANCEL = "Cancel reset"
const val RESET_HOLD_CANCEL_FAILED = "Could not cancel the reset."
fun resetHoldBanner(formattedDate: String): String =
    "A password reset is waiting. It takes effect on $formattedDate. If this wasn't you, cancel it."

/** `detail.message` of the 403 a new device gets on a sensitive change.
 *  Only DossierMD's own refusal counts, and the server's sentence is shown as it came.
 *  TWIN: iOS UI/AuthMessages.swift securityHoldMessage. */
fun securityHoldMessage(error: Throwable?): String? {
    val http = generateSequence(error) { it.cause }.take(8).filterIsInstance<HttpException>().firstOrNull() ?: return null
    if (!com.dossiermd.data.offline.OfflinePolicy.isSecurityHold(http)) return null
    return authDetail(http)
}
// 503 security_store_unavailable on a /capabilities/* link route. Links open on the web.
const val LINK_CHECKS_UNAVAILABLE = "Link checks are temporarily unavailable. Try again in 5 seconds."
/** A retired link format (HTTP 410 `legacy_link_retired`); the server sends the same words. */
const val LEGACY_LINK_RETIRED = "This link format has expired. Ask for a new link."

// TWIN: web/src/lib/authMessages.ts ↔ iOS UI/AuthMessages.swift reauthFactorMessage.
// verify_reauth sends exact string details (no detail.code); never infer the failure from form input.
fun reauthFactorMessage(error: Throwable): String? {
    val http = error as? retrofit2.HttpException ?: return null
    if (http.code() != 400) return null
    val detail = peekErrorDetail(http)
    // Coded cases: a spent authenticator step is 400 totp_used; reset-hold and passkey re-auth codes: mapped by detail.code, never by the server's text.
    when (detail?.takeIf { it.isJsonObject }?.asJsonObject?.get("code")?.takeIf { it.isJsonPrimitive }?.asString) {
        "totp_used" -> return TOTP_USED
        "passkey_required" -> return PASSKEY_REQUIRED
        "reauth_required" -> return RESET_HOLD_PROOF_REQUIRED
        "passkey_too_new" -> return RESET_HOLD_PASSKEY_TOO_NEW
        "reauth_failed" -> return RECENT_AUTH_FAILED
    }
    val message = when {
        detail?.isJsonPrimitive == true && detail.asJsonPrimitive.isString -> detail.asString
        detail?.isJsonObject == true -> detail.asJsonObject.get("message")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
        else -> null
    }
    return when (message) {
        "two-factor code is required" -> "Enter the 6-digit code from your app or a recovery code."
        "invalid two-factor code" -> "Invalid code. Try again."
        "current password is incorrect", "current password incorrect" -> REAUTH_WRONG_PASSWORD
        else -> null
    }
}

private const val MAX_AUTH_RETRY_EPOCH = 253402300799.0

data class AuthRetry(
    val retryAfterSeconds: Long,
    val deadlineEpochSeconds: Double,
    val afterDate: Boolean,
    val securityStoreUnavailable: Boolean = false,
)

private val httpMonths = listOf("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
private val imfDate = Regex("^(Mon|Tue|Wed|Thu|Fri|Sat|Sun), ([0-9]{2}) ([A-Z][a-z]{2}) ([0-9]{4}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) (?:GMT|UTC)$")
private val rfc850Date = Regex("^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), ([0-9]{2})-([A-Z][a-z]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) (?:GMT|UTC)$")
private val asctimeDate = Regex("^(Mon|Tue|Wed|Thu|Fri|Sat|Sun) ([A-Z][a-z]{2}) ( [0-9]|[0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) ([0-9]{4})$")
private fun asciiTrim(value: String): String = value.trim(' ', '\t', '\r', '\n')

private fun httpDate(value: String?, receiptYear: Int): Double? {
    val text = value?.let(::asciiTrim) ?: return null
    val standard = imfDate.matchEntire(text)
    val old = rfc850Date.matchEntire(text)
    val asc = asctimeDate.matchEntire(text)
    val groups = (standard ?: old ?: asc)?.groupValues ?: return null
    return runCatching {
        val year: Int
        val month: Int
        val day: Int
        val hour: Int
        val minute: Int
        val second: Int
        if (asc != null) {
            year = groups[7].toInt(); month = httpMonths.indexOf(groups[2]) + 1
            day = groups[3].trim().toInt(); hour = groups[4].toInt()
            minute = groups[5].toInt(); second = groups[6].toInt()
        } else {
            val rawYear = groups[4].toInt()
            year = if (old != null) {
                val candidate = receiptYear / 100 * 100 + rawYear
                if (candidate > receiptYear + 50) candidate - 100 else candidate
            } else rawYear
            month = httpMonths.indexOf(groups[3]) + 1; day = groups[2].toInt()
            hour = groups[5].toInt(); minute = groups[6].toInt(); second = groups[7].toInt()
        }
        require(year in 1..9999)
        LocalDateTime.of(year, month, day, hour, minute, second).toEpochSecond(ZoneOffset.UTC).toDouble()
    }.getOrNull()
}

/** `fallbackSeconds` (default 60, the unchanged auth meaning) applies only to an absent or
 *  invalid header; the busy-lane admission passes 1 for a busy lane and 5 for an unavailable one. */
fun parseAuthRetry(
    retryAfter: String?,
    responseDate: String?,
    nowEpochSeconds: Double,
    fallbackSeconds: Long = 60L,
): AuthRetry {
    val header = retryAfter?.let(::asciiTrim)
    val receiptYear = LocalDateTime.ofEpochSecond(nowEpochSeconds.toLong(), 0, ZoneOffset.UTC).year
    val seconds = if (header != null && Regex("^[0-9]+$").matches(header)) {
        header.toLongOrNull()?.takeIf { it > 0 && nowEpochSeconds + it <= MAX_AUTH_RETRY_EPOCH }
    } else {
        httpDate(header, receiptYear)?.let { deadline ->
            val interval = ceil(deadline - (httpDate(responseDate, receiptYear) ?: nowEpochSeconds)).coerceAtLeast(1.0)
            interval.takeIf { it.isFinite() && nowEpochSeconds + it <= MAX_AUTH_RETRY_EPOCH }?.toLong()
        }
    } ?: fallbackSeconds
    return AuthRetry(seconds, nowEpochSeconds + seconds, seconds > 86_400)
}

/** "Try again in 7 seconds." / "Try again after <deadline>." — shared by auth and the busy-lane admission
 *  foreground retries. TWIN: web authMessages.ts ↔ iOS UI/AuthMessages.swift `retryWaitText`. */
fun retryWaitText(wait: AuthRetry, formattedDeadline: String): String {
    if (wait.afterDate) return "Try again after $formattedDeadline."
    val seconds = wait.retryAfterSeconds
    val count = if (seconds >= 60) ceil(seconds / 60.0).toLong() else seconds
    val unit = if (seconds >= 60) "minute" else "second"
    return "Try again in $count $unit${if (count == 1L) "" else "s"}."
}

fun authWaitMessage(retry: AuthRetry, formattedDeadline: String): String {
    if (retry.securityStoreUnavailable) return SECURITY_STORE_UNAVAILABLE
    if (retry.afterDate) return retryWaitText(retry, formattedDeadline)
    return "Too many attempts. ${retryWaitText(retry, formattedDeadline)}"
}

fun remainingAuthRetry(retry: AuthRetry, nowEpochSeconds: Double): AuthRetry {
    val remaining = ceil(retry.deadlineEpochSeconds - nowEpochSeconds).coerceAtLeast(0.0).toLong()
    return retry.copy(retryAfterSeconds = remaining, afterDate = remaining > 86_400)
}

fun formatAuthRetryDeadline(retry: AuthRetry): String = fmtInstant((retry.deadlineEpochSeconds * 1_000).toLong())

// TWIN: web/src/lib/authMessages.ts ↔ ios/DossierMD/UI/AuthMessages.swift.
// Copy/interpretation only: the server owns password screening.
data class PasswordPolicyIssue(val field: String, val message: String)

object AuthMessages {
    // Whole-input, ASCII-only Crockford encoding. Admission codes are never factor codes.
    fun normalizeSigninCode(input: String): String? {
        if (input.any { it !in 'a'..'z' && it !in 'A'..'Z' && it !in '0'..'9' && it != ' ' && it != '-' }) return null
        val code = input.filter { it != ' ' && it != '-' }.uppercase(java.util.Locale.ROOT)
        return code.takeIf { it.length == 26 && it.first() in '0'..'7' && it.all { symbol -> symbol in "0123456789ABCDEFGHJKMNPQRSTVWXYZ" } }
    }

    const val PASSWORD_HINT = "Use at least 12 characters. Several unrelated words work well. Avoid common passwords and personal details."
    const val PASSWORD_PREDICTABLE_MESSAGE = "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD."
    const val PASSWORD_LENGTH_MESSAGE = "Use 12 to 256 characters."

    fun passwordPolicyError(status: Int, detail: Any?): PasswordPolicyIssue? {
        if (status != 422 || detail !is JSONObject) return null
        val field = detail.opt("field")
        val code = detail.opt("code")
        if (field != "password" && field != "new_password") return null
        if (code != "password_too_common" && code != "password_contains_context" && code != "password_length") return null
        return PasswordPolicyIssue(field as String, if (code == "password_length") PASSWORD_LENGTH_MESSAGE else PASSWORD_PREDICTABLE_MESSAGE)
    }

    // Adapt the HTTP body once; the dialog passes this result to the fallback copy helper.
    fun passwordPolicyError(error: Throwable): PasswordPolicyIssue? {
        val http = error as? HttpException ?: return null
        if (http.code() != 422) return null
        return runCatching {
            val body = http.response()?.errorBody()?.string() ?: return null
            passwordPolicyError(http.code(), JSONObject(body).opt("detail"))
        }.getOrNull()
    }
}
