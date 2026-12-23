package com.dossiermd.ui

import com.dossiermd.data.StrictTnoIn
import com.dossiermd.data.StrictTnoOut
import com.dossiermd.security.OpaqueAccount
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

// Key-custody copy. TWIN, byte-identical: web `components/SecurityCards.tsx` (the "Key custody"
// card) and `pages/LoginPage.tsx` (the Secret Key field) ↔ iOS `Screens/SecurityScreen.swift` and
// `App/AppRoot.swift`. Pinned against the web source by `StrictModeToggleTest`.
const val CUSTODY_CARD_TITLE = "Key custody"
const val CUSTODY_INTRO =
    "Your vault uses post-quantum X-Wing and OPAQUE v3 keys. By default, a 72-hour email-warned " +
        "recovery exists and, if nobody cancels it, can restore access to standard records — 72-hour " +
        "recovery does not restore sealed diary text or private records. Strict mode " +
        "removes 72-hour server-assisted recovery, pauses scheduled email reports, and disables " +
        "hosted OAuth AI connectors, while your self-custodied 24-word recovery-phrase backup stays " +
        "because only the phrase holder can open it."
const val CUSTODY_STRICT_MODE = "Strict mode"
const val CUSTODY_RECOVERY_ACTIVE = "72-Hour Email-Warned Recovery Active"
const val CUSTODY_STANDARD = "Standard custody (no hosted recovery)"
const val CUSTODY_STRICT_MODE_NOTE =
    "72-hour server-assisted recovery is removed. Your self-custodied 24-word recovery-phrase " +
        "backup stays because only the phrase holder can open it."
const val CUSTODY_RECOVERY_ACTIVE_NOTE =
    "A 72-hour email-warned recovery is active. If nobody cancels it, it can restore access to " +
        "standard records (not private records or your personal diary). 72-hour recovery does not " +
        "restore sealed diary text."
const val CUSTODY_STANDARD_NOTE =
    "No 72-hour server-assisted recovery is stored on this server. Your self-custodied 24-word " +
        "recovery-phrase backup stays because only the phrase holder can open it."
const val CUSTODY_TURN_ON_STRICT = "Turn on strict mode"
const val CUSTODY_REENABLE_RECOVERY = "Re-enable 72h recovery escrow"
const val SECRET_KEY_FIELD_LABEL = "Secret Key (strict mode)"

// The strict-mode confirmation. Titles, field labels, the confirm labels and the refusals are the
// web dialog's; the two descriptions are the iOS card's (the web's says "this browser").
const val STRICT_PROMPT_TITLE_ON = "Turn on strict mode?"
const val STRICT_PROMPT_TITLE_OFF = "Re-enable 72-hour recovery?"
const val STRICT_PROMPT_DESCRIPTION_ON =
    "Confirm your current password to turn on strict mode and remove the 72-hour server-assisted recovery."
const val STRICT_PROMPT_DESCRIPTION_OFF =
    "Confirm your current password to re-enable 72-hour email-warned recovery for standard records " +
        "(private records and sealed personal diary text are never restored by 72-hour recovery)."
const val STRICT_PROMPT_PASSWORD_LABEL = "Current password"
const val STRICT_PROMPT_SECRET_KEY_LABEL = "Current Secret Key"
const val STRICT_PROMPT_REENABLE = "Re-enable recovery"
const val STRICT_WRONG_PASSWORD = "Incorrect current password."
const val STRICT_WRONG_PASSWORD_OR_KEY = "Incorrect current password or Secret Key."
const val STRICT_UPDATE_FAILED = "Could not update strict mode."
// Re-enabling 72-hour recovery stores a copy of the family key sealed on this device, so it needs
// the keys unlocked here. The confirmation's own password unlocks them; this is what is left when
// it cannot, because the server holds no copy of the family's keys for this login.
// TWIN, byte-identical: web `SecurityCards.tsx` STRICT_RECOVERY_LOCKED ↔ iOS `Screens/SecurityScreen.swift`.
const val STRICT_RECOVERY_LOCKED =
    "Your encryption keys aren't unlocked on this device. Sign in again, then re-enable 72-hour recovery."
// The web card's sentence for a server that offers no recovery key. TWIN, byte-identical: web
// `SecurityCards.tsx` STRICT_RECOVERY_UNAVAILABLE ↔ iOS `Screens/SecurityScreen.swift`.
const val STRICT_RECOVERY_UNAVAILABLE = "72-hour recovery escrow is not available on this server."

/** Re-enabling 72-hour recovery could not build its recovery copy here (keys locked, or no
 *  recovery key on this server). Found on this device, so the change itself was never sent. */
class StrictModeRecoveryException(message: String) : Exception(message)

/** The current password (or Secret Key) typed into the strict-mode confirmation was wrong. Found
 *  on this device, so the change itself was never sent. */
class StrictModeProofException(message: String) : Exception(message)

/**
 * Turn strict mode on or off, proving the current password to the server without sending it.
 *
 * `POST /auth/strict-tno` refuses a change that carries no proof of the current credential, so
 * the toggle is two calls, the same exchange the Secret Key rebind in the custody card performs:
 * 1. [challenge] sends only `rebind_ke1`; the server answers `rebind_ceremony_id` + `rebind_ke2`.
 * 2. [apply] sends the change with `rebind_ceremony_id` + `rebind_ke3`, which only the right
 *    password (and Secret Key) yields.
 *
 * A wrong password fails the check of the server's answer here and throws
 * [StrictModeProofException]: [apply] is never called. An account with no sign-in record gets no
 * challenge; the change then goes without a proof and the server applies its own recent-sign-in
 * rule. [sealRecoveryCopy] builds the recovery copy that re-enabling 72-hour recovery stores.
 * Re-enabling never goes without that copy. The server charges a sign-in attempt when the proof
 * starts and only [apply] settles it, so the local work that can fail without the server's answer
 * (locked keys, a copy that cannot be built or throws) runs BEFORE [challenge]. [unlockKeys] opens
 * locked keys in place with the same password first (true when they are open); it settles its own
 * sign-in attempt, and a wrong password there reads like one in the exchange. The password
 * stretch (Argon2id) cannot: it runs inside [TnoCrypto.opaqueClientFinishLogin], which needs the
 * server's `rebind_ke2`, so it runs AFTER [challenge] — and a stretch that fails there (or is
 * cancelled) still costs one of the account's attempts, like every stop short of [apply] after the
 * start: a wrong password (a real failed attempt, [StrictModeProofException]), an unreadable
 * `rebind_ke2`, or cancellation.
 * TWIN: web `SecurityCards.tsx` `toggleStrict` ↔ iOS `Screens/SecurityScreen.swift`.
 */
internal suspend fun changeStrictMode(
    familyId: String,
    nextStrict: Boolean,
    email: String,
    password: String,
    hasSecretKey: Boolean,
    currentSecretKey: String?,
    unlockKeys: suspend () -> Boolean,
    challenge: suspend (StrictTnoIn) -> StrictTnoOut,
    sealRecoveryCopy: suspend () -> String?,
    apply: suspend (StrictTnoIn) -> StrictTnoOut,
    secondFactor: suspend () -> SecondFactor = { SecondFactor(null, null) },
): StrictTnoOut {
    val wrongPassword = if (hasSecretKey) STRICT_WRONG_PASSWORD_OR_KEY else STRICT_WRONG_PASSWORD
    if (!nextStrict) {
        val unlocked = try {
            unlockKeys()
        } catch (_: OpaqueAccount.WrongPasswordException) {
            throw StrictModeProofException(wrongPassword)
        }
        if (!unlocked) throw StrictModeRecoveryException(STRICT_RECOVERY_LOCKED)
    }
    // Built before the challenge (see above), so a copy that cannot be made charges nothing.
    val recoveryCopy = if (nextStrict) null else {
        sealRecoveryCopy() ?: throw StrictModeRecoveryException(STRICT_RECOVERY_LOCKED)
    }
    val secretKey = currentSecretKey?.trim()?.takeIf { hasSecretKey && it.isNotEmpty() }
    // Only the first OPAQUE message here; the deliberately slow password stretch runs in
    // `opaqueClientFinishLogin` below, after the challenge. Neither runs on the main thread.
    val state = withContext(Dispatchers.Default) {
        TnoCrypto.opaqueClientStartLogin(
            password = password,
            userIdentity = email.trim().lowercase(java.util.Locale.ROOT),
            secretKey = secretKey,
        )
    }
    val answer = challenge(StrictTnoIn(family_id = familyId, rebind_ke1 = TnoCrypto.b64uEncode(state.ke1)))
    val ceremonyId = answer.rebind_ceremony_id?.takeIf { it.isNotBlank() }
    val ke2 = answer.rebind_ke2?.takeIf { it.isNotBlank() }
    var ke3: String? = null
    if (ceremonyId != null && ke2 != null) {
        val finished = try {
            withContext(Dispatchers.Default) { TnoCrypto.opaqueClientFinishLogin(state, TnoCrypto.b64uDecode(ke2)) }
        } catch (_: IllegalArgumentException) {
            throw StrictModeProofException(wrongPassword)
        }
        ke3 = TnoCrypto.b64uEncode(finished.ke3)
        TnoCrypto.zeroize(finished.muk)
        TnoCrypto.zeroize(finished.sessionKey)
        TnoCrypto.zeroize(finished.exportKey)
    }
    val change = StrictTnoIn(
        family_id = familyId,
        strict_tno = nextStrict,
        recovery_hsm_wrapped = recoveryCopy,
        rebind_ceremony_id = ceremonyId.takeIf { ke3 != null },
        rebind_ke3 = ke3,
    )
    // The exchange proves the password only: the enrolled second factor rides the change.
    return apply(if (ke3 != null) secondFactor().on(change) else change)
}

/** What the strict-mode confirmation shows for [error]: the wrong-password sentence, the
 *  recovery-copy refusal, the pin refusal's own sentence, else the fixed fallback. Never a server's or an exception's raw text. */
internal fun strictModeFailureMessage(error: Throwable): String = when (error) {
    is StrictModeProofException -> error.message ?: STRICT_UPDATE_FAILED
    is ReauthPasskeyRefusal -> error.message ?: STRICT_UPDATE_FAILED
    is retrofit2.HttpException -> reauthFactorMessage(error) ?: STRICT_UPDATE_FAILED
    is StrictModeRecoveryException -> error.message ?: STRICT_UPDATE_FAILED
    is VaultCustody.ServerKeyPinMismatchException -> error.message ?: STRICT_UPDATE_FAILED
    else -> STRICT_UPDATE_FAILED
}
