package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import com.dossiermd.data.ApiService
import com.dossiermd.data.StepUpPasskeyBeginRequest
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.data.StepUpPasskeysUnavailable
import com.dossiermd.data.errorDetailCode
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import kotlinx.coroutines.CancellationException

/** One passkey assertion for an inline re-auth body (`passkey_handle` + `passkey_assertion`).
 *  Single use: begin a new ceremony per attempt. Never stored, queued or logged. */
class ReauthPasskeyProof(val handle: String, val assertion: JsonObject) {
    override fun toString() = "ReauthPasskeyProof([redacted])"
}

/** A refusal raised before anything was sent: the ceremony could not start, was cancelled, or the
 *  device has no passkeys. Its message is the copy to show. */
class ReauthPasskeyRefusal(message: String) : IllegalStateException(message)

/** True for the server's 400 `passkey_required`: a passkey-only account must present
 *  its passkey with the password. */
fun isPasskeyRequired(error: Throwable): Boolean =
    error is retrofit2.HttpException && error.code() == 400 && errorDetailCode(error) == "passkey_required"

/** Runs the `reauth` ceremony (POST /auth/step-up/passkey/begin, then the platform prompt). */
suspend fun reauthPasskeyProof(api: ApiService, familyId: String, passkeys: StepUpPasskeys): ReauthPasskeyProof {
    val begin = try {
        api.stepUpPasskeyBegin(StepUpPasskeyBeginRequest(familyId, "reauth"))
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        throw ReauthPasskeyRefusal(RECENT_AUTH_FAILED)
    }
    val json = try {
        passkeys.assertion(begin.options.toString())
    } catch (_: StepUpPasskeysUnavailable) {
        throw ReauthPasskeyRefusal(PASSKEY_FACTOR_UNAVAILABLE)
    } ?: throw ReauthPasskeyRefusal(PASSKEY_FACTOR_CANCELLED)
    return ReauthPasskeyProof(begin.handle, JsonParser.parseString(json).asJsonObject)
}

/** What every password-confirmed form says on a password-never-sent account:
 *  the password is never sent, and that account's versions of these flows are web-only for now.
 *  Exact copy. TWIN: iOS UI/ReauthPasskey.swift. */
const val ZERO_KNOWLEDGE_UNAVAILABLE = com.dossiermd.security.VaultCustody.ZERO_KNOWLEDGE_UNAVAILABLE

/** Shown under the password when the passkey will be asked for too.
 *  TWIN: web components/ReauthFields.tsx `REAUTH_PASSKEY_NOTE` ↔ iOS UI/ReauthPasskey.swift. */
const val REAUTH_PASSKEY_NOTE = "You'll also confirm with your passkey."

/** Whether a re-auth form knows before it sends that the passkey is needed: an account with a
 *  passkey (`/me.mfa_enrolled`), not the demo, whose authenticator app is known to be off. A null
 *  2FA status (not loaded yet, or failed) says nothing. TWIN: web lib/useReauthPasskey.ts
 *  `useReauthPasskey` ↔ iOS UI/ReauthPasskey.swift `passkeyNeededUpFront`. */
fun passkeyNeededUpFront(me: com.dossiermd.data.Me?, twoFactorEnabled: Boolean?): Boolean =
    me?.mfa_enrolled == true && !me.is_demo && twoFactorEnabled == false

/**
 * The ONE helper behind every password-confirmed form (the security audit and the security-review
 * follow-up): leave, move-out, person delete, recovery-phrase reissue, family erase, account close,
 * claim permission and API-key creation. [needed] is known up front ([passkeyNeededUpFront]) or
 * learnt: a 400 `passkey_required` turns it on (the form shows [PASSKEY_REQUIRED] through
 * `reauthFactorMessage`). While it is on, the form shows [REAUTH_PASSKEY_NOTE] and every submit
 * first runs the passkey ceremony and sends the password with it. On a password-never-sent account
 * the password is never sent: every submit is refused with [ZERO_KNOWLEDGE_UNAVAILABLE], nothing sent.
 * TWIN: iOS UI/ReauthPasskey.swift.
 */
class ReauthPasskeyState(private val api: ApiService, private val passkeys: StepUpPasskeys) {
    private var learnt by mutableStateOf(false)

    /** Set by [rememberReauthPasskey] on every composition from the form's `/me` and 2FA status. */
    internal var knownUpFront by mutableStateOf(false)

    /** Set by [rememberReauthPasskey]: a password-never-sent account, whose password never leaves the
     *  device. [send] then refuses before the passkey prompt and before [send]'s call runs. */
    internal var zeroKnowledge by mutableStateOf(false)

    val needed: Boolean get() = learnt || knownUpFront

    /** A form write that may wait for the passkey prompt needs a person-sized outer bound
     *  (`FormWriteState.run(..., deadlineMs)`). The send adds no deadline of its own: [call] may
     *  hold a further person-facing prompt (claim mint's sharing step-up), so the deadline stays
     *  where the caller put it, as iOS `boundedFormWrite`. */
    val writeDeadlineMs: Long? get() = if (needed) SHARING_WRITE_DEADLINE_MS else null

    /** [familyId] is any family of the caller (the begin route needs one; the assertion is
     *  account-level); only read once a ceremony is needed. */
    /** The enrolled second factor alone, for a change whose password an OPAQUE exchange on this
     *  device proves (strict mode, the Secret Key): that exchange proves the password, never the
     *  factor. [totpCode] when the authenticator app is on; a passkey proof when [needed]. Unlike
     *  [send] it serves a password-never-sent account, whose password never leaves the device.
     *  TWIN: web components/ReauthFields.tsx `useSecondFactor` ↔ iOS UI/ReauthPasskey.swift
     *  `secondFactor`. */
    suspend fun secondFactor(familyId: String?, totpCode: String?): SecondFactor = SecondFactor(
        totpCode?.trim()?.ifBlank { null },
        if (needed) reauthPasskeyProof(api, familyId ?: throw ReauthPasskeyRefusal(RECENT_AUTH_FAILED), passkeys) else null,
    )

    /** Notes a 400 `passkey_required`, so the next try runs the ceremony; true when it was one. */
    fun learn(error: Throwable): Boolean {
        if (!isPasskeyRequired(error)) return false
        learnt = true
        return true
    }

    suspend fun <T> send(familyId: String?, call: suspend (ReauthPasskeyProof?) -> T): T {
        if (zeroKnowledge) throw ReauthPasskeyRefusal(ZERO_KNOWLEDGE_UNAVAILABLE)
        val proof = if (needed) reauthPasskeyProof(api, familyId ?: throw ReauthPasskeyRefusal(RECENT_AUTH_FAILED), passkeys) else null
        try {
            return call(proof)
        } catch (e: retrofit2.HttpException) {
            if (isPasskeyRequired(e)) learnt = true
            throw e
        }
    }
}

/** [me] and [twoFactorEnabled] (the form's `GET /auth/2fa/status`) let the form know up front. */
@Composable
internal fun rememberReauthPasskey(
    api: ApiService,
    passkeys: StepUpPasskeys? = null,
    me: com.dossiermd.data.Me? = null,
    twoFactorEnabled: Boolean? = null,
): ReauthPasskeyState {
    val context = LocalContext.current
    val state = remember(api) { ReauthPasskeyState(api, passkeys ?: StepUpPasskeys.platform(context)) }
    val upFront = passkeyNeededUpFront(me, twoFactorEnabled)
    val zeroKnowledge = com.dossiermd.security.VaultCustody.isZeroKnowledgeAccount(context)
    SideEffect { state.knownUpFront = upFront; state.zeroKnowledge = zeroKnowledge }
    return state
}

/** The fields for [ReauthPasskeyState.secondFactor]: "Authentication code" when the authenticator
 *  app is on, and the passkey line while the passkey will be asked for.
 *  TWIN: web components/ReauthFields.tsx `SecondFactorFields` ↔ iOS UI/ReauthPasskey.swift. */
@Composable
internal fun SecondFactorFields(
    totpEnabled: Boolean,
    code: String,
    onCode: (String) -> Unit,
    state: ReauthPasskeyState,
    enabled: Boolean,
) {
    if (totpEnabled) {
        com.dossiermd.ui.design.DossierTextField(
            value = code, onChange = onCode, label = "Authentication code",
            enabled = enabled, keyboardType = androidx.compose.ui.text.input.KeyboardType.NumberPassword,
        )
    }
    ReauthPasskeyNote(state)
}

/** The line every re-auth form shows while the passkey will be asked for. */
@Composable
internal fun ReauthPasskeyNote(state: ReauthPasskeyState) {
    if (state.needed) MutedText(REAUTH_PASSKEY_NOTE)
}

/** A second factor for [ReauthPasskeyState.secondFactor]: never stored, queued or logged. */
class SecondFactor(val totpCode: String?, val passkey: ReauthPasskeyProof?) {
    override fun toString() = "SecondFactor([redacted])"

    /** [body] with these fields on it. */
    fun on(body: com.dossiermd.data.StrictTnoIn) =
        body.copy(totp_code = totpCode, passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion)
}

/** The leave dialog's re-auth refusal copy, shared by every password-confirmed family action
 *  (move-out and person delete). Null when [error] is not a re-auth refusal.
 *  TWIN: iOS UI/ReauthPasskey.swift reauthRefusalMessage. */
fun reauthRefusalMessage(error: Throwable): String? {
    if (error is ReauthPasskeyRefusal) return error.message
    val http = error as? retrofit2.HttpException ?: return null
    reauthFactorMessage(http)?.let { return it }
    val detail = com.dossiermd.data.peekErrorDetail(http)
        ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString ?: return null
    return when {
        http.code() == 400 && detail.contains("password", ignoreCase = true) -> "That password didn't match."
        http.code() == 409 && detail == SIGN_IN_SETTINGS_CHANGED -> detail
        else -> null
    }
}

const val SIGN_IN_SETTINGS_CHANGED = "Your sign-in settings changed. Please try again."
