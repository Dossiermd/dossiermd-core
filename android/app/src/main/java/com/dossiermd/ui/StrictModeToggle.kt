package com.dossiermd.ui

import com.dossiermd.data.StrictTnoIn
import com.dossiermd.data.StrictTnoOut
import com.dossiermd.security.OpaqueAccount
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

// What the "Getting back into your account" card says. Where the server offers no 72-hour
// recovery and the family has no copy, there is nothing to switch, so the card shows no button. "Strict mode" is the server's name for
// recovery turned off (`strict_tno`) and never appears on screen. TWIN, byte-identical: web
// `components/SecurityCards.tsx` and `pages/LoginPage.tsx` (the Secret Key field) ↔ iOS
// `Screens/SecurityScreen.swift` and `App/AppRoot.swift`. Pinned against the web source by
// `StrictModeToggleTest`.
const val CUSTODY_CARD_TITLE = "Getting back into your account"
const val CUSTODY_STANDARD_NOTE =
    "If you forget your password, use another signed-in device or your 24-word recovery phrase. " +
        "The people who run this server can't recover your records for you."
const val CUSTODY_RECOVERY_ACTIVE = "72-hour recovery is on"
const val CUSTODY_RECOVERY_ACTIVE_NOTE =
    "If the family owner forgets their password and doesn't have the recovery phrase, they can " +
        "ask for recovery by email. A warning email goes out first. If nobody cancels within 72 " +
        "hours, they get the standard records back, but not private records or a personal diary."
const val CUSTODY_RECOVERY_OFF = "72-hour recovery is off"
const val CUSTODY_RECOVERY_OFF_NOTE =
    "If you forget your password, use another signed-in device or your 24-word recovery phrase. " +
        "AI assistants that connect by signing in are blocked while this is off."
const val CUSTODY_TURN_OFF_RECOVERY = "Turn off 72-hour recovery"
const val CUSTODY_TURN_ON_RECOVERY = "Turn on 72-hour recovery"
const val CUSTODY_ALLOW_ASSISTANTS = "Allow AI assistants again"
const val STRICT_PROMPT_DESCRIPTION_ON =
    "This changes your whole family. It also stops scheduled email reports, turns off emergency " +
        "access and disconnects AI assistants that connect by signing in. You can set up reports and " +
        "emergency access again afterwards. AI assistants stay blocked until you turn 72-hour " +
        "recovery back on."
const val STRICT_PROMPT_DESCRIPTION_OFF =
    "This device seals a recovery copy of the key to your standard records. It can never restore " +
        "private records or a personal diary. If AI assistants were blocked, they can connect again."
const val STRICT_PROMPT_DESCRIPTION_ALLOW =
    "This server doesn't offer 72-hour recovery, so only the block on AI assistants changes."
const val STRICT_PROMPT_PROOF =
    "Enter your current password to confirm. It is checked on this device and is never sent to " +
        "the server."
const val SECRET_KEY_TITLE = "Ask for an extra key at sign-in"
const val SECRET_KEY_ON = "Your Secret Key is on"
const val SECRET_KEY_NOTE =
    "A Secret Key is a 31-character code you enter with your password when you sign in, so a " +
        "guessed password isn't enough. If you lose it, you need your 24-word recovery phrase to get " +
        "back in. While it's on, the phone apps can't change your password or email, or confirm " +
        "actions with your password. Use the web app for those."
const val SECRET_KEY_ADD = "Add a Secret Key"
const val SECRET_KEY_REPLACE = "Replace your Secret Key"
const val SECRET_KEY_FIELD_LABEL = "Secret Key"

// The confirmation's field labels and refusals are the web dialog's.
const val STRICT_PROMPT_PASSWORD_LABEL = "Current password"
const val STRICT_PROMPT_SECRET_KEY_LABEL = "Current Secret Key"
const val STRICT_WRONG_PASSWORD = "Incorrect current password."
const val STRICT_WRONG_PASSWORD_OR_KEY = "Incorrect current password or Secret Key."
const val STRICT_UPDATE_FAILED = "Could not save this change. Try again."
// Re-enabling 72-hour recovery stores a copy of the family key sealed on this device, so it needs
// the keys unlocked here. The confirmation's own password unlocks them; this is what is left when
// it cannot, because the server holds no copy of the family's keys for this login.
// TWIN, byte-identical: web `SecurityCards.tsx` STRICT_RECOVERY_LOCKED ↔ iOS `Screens/SecurityScreen.swift`.
const val STRICT_RECOVERY_LOCKED =
    "Your encryption keys aren't unlocked on this device. Sign in again, then turn on 72-hour recovery."
// The web card's sentence for a server that offers no recovery key. TWIN, byte-identical: web
// `SecurityCards.tsx` STRICT_RECOVERY_UNAVAILABLE ↔ iOS `Screens/SecurityScreen.swift`.
const val STRICT_RECOVERY_UNAVAILABLE = "72-hour recovery is not available on this server."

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
 * Re-enabling never goes without that copy, unless the server has no recovery to offer
 * ([noServerRecovery]): the change then only lifts the block on AI assistants.
 * The server charges a sign-in attempt when the proof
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
    noServerRecovery: Boolean = false,
): StrictTnoOut {
    val wrongPassword = if (hasSecretKey) STRICT_WRONG_PASSWORD_OR_KEY else STRICT_WRONG_PASSWORD
    val sealsCopy = !nextStrict && !noServerRecovery
    // Asked for first: a cancelled passkey prompt spends no attempt and no mailed code.
    val factor = secondFactor()
    if (sealsCopy) {
        val unlocked = try {
            unlockKeys()
        } catch (_: OpaqueAccount.WrongPasswordException) {
            throw StrictModeProofException(wrongPassword)
        }
        if (!unlocked) throw StrictModeRecoveryException(STRICT_RECOVERY_LOCKED)
    }
    // Built before the challenge (see above), so a copy that cannot be made charges nothing.
    val recoveryCopy = if (!sealsCopy) null else {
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
    return apply(if (ke3 != null) factor.on(change) else change)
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
