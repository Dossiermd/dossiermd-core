package com.dossiermd.ui

import com.google.gson.JsonElement

/*
 * The 72-hour recovery escrow's client rules and ALL its copy (server: `app/api/opaque_auth.py`
 * `start_recovery_escrow` / `release_recovery_escrow`, `password_reset_hold.hold_kind`).
 *
 * TWIN: web `web/src/lib/recoveryEscrow.ts` ↔ iOS `UI/RecoveryEscrow.swift`. All three read ONE
 * fixture, `tests/fixtures/recovery_escrow_v1.json` (`recoveryEscrow.test.ts` ↔
 * `RecoveryEscrowTest.kt` ↔ `RecoveryEscrowTests.swift`), as does
 * `tests/test_recovery_escrow_contract.py` for the server half. Pure: no I/O, no clock, no
 * storage; the device record and the crypto live in `security/RecoveryEscrowDevice.kt`.
 */

/** The wait, in hours. Fixed server-side; shown, never computed from. */
const val RECOVERY_ESCROW_HOLD_HOURS = 72
/** How long a released grant lets the device finish (`_RECOVERY_GRANT_TTL_S`). */
const val RECOVERY_GRANT_MINUTES = 60
/** The device's X-Wing key seed. */
const val RECOVERY_DEVICE_SEED_BYTES = 32

/** Every string, byte-identical to web `RECOVERY_ESCROW_COPY` (keys as in the fixture). */
object RecoveryEscrowCopy {
    const val page_title = "72-hour recovery"
    const val entry_body =
        "If you've lost your recovery phrase, this device can ask for your family's keys back. The request waits 72 hours before anything is released, so the account's owner has time to stop it."
    const val start_title = "Start a 72-hour recovery"
    val start_points: List<String> = listOf(
        "The wait is 72 hours and can't be shortened.",
        "We send a notice with a cancel link to the account's email address. Anyone who opens that link, or who signs in to this account, can cancel the request.",
        "Finish on this device, in the same browser or app. No other device can finish it.",
        "Until you finish, nothing changes: your current password and passkeys keep working.",
        "When you finish, every device is signed out and your passkeys are removed.",
        "Private items and sealed journal entries can't be recovered this way.",
        "This uses your reset link. Once the recovery starts, the same link can't also reset your password.",
    )
    const val start_button = "Start the 72-hour recovery"
    const val start_unavailable = "72-hour recovery isn't switched on for your family, so it can't be used here."
    const val waiting_title = "Recovery requested"
    const val waiting_body = "Your family's keys can be released to this device from {release}."
    const val waiting_keep_browser =
        "Keep this browser or app. Clearing its data, closing a private window or removing the app can lose the request on this device, and you would have to start again."
    const val waiting_cancel_note =
        "Didn't ask for this? Sign in and cancel it in Settings → Security, or use the cancel link in the notice we email to the account's address."
    const val check_button = "Check again"
    const val forget_button = "Forget this request on this device"
    const val forget_confirm =
        "This device will no longer be able to finish the recovery. Forgetting it doesn't cancel the request: use the cancel link in the notice, or sign in and cancel it."
    const val ready_title = "Set your new password"
    const val ready_body = "The 72 hours have passed. Choose a new password to finish the recovery on this device."
    const val ready_retry_note =
        "If finishing fails, try again within an hour. After that you would need to start a new recovery."
    const val finish_button = "Finish recovery"
    const val ready_effect = "When you finish, every device is signed out and your passkeys are removed."
    const val forget_confirm_button = "Forget it here"
    const val help_link = "Recovery help"
    const val none_title = "No recovery is waiting on this device"
    const val none_body =
        "To start one, open the reset link from your email on the device you'll finish on, then choose \"I don't have my recovery phrase\"."
    const val closed_title = "This recovery request has ended"
    const val closed_body =
        "It was cancelled, replaced by a newer request, or it ran out of time. Nothing was released to this device. To try again, request a new reset link."
    const val signin_waiting = "A 72-hour recovery is waiting on this device."
    const val signin_continue = "Continue the recovery"
    const val banner_reset = "A password reset is waiting. It takes effect on {release}. If this wasn't you, cancel it."
    const val banner_recovery =
        "A 72-hour account recovery was requested. On {release}, your family's keys will be released to the device that asked, and it can then set a new password. If this wasn't you, cancel it."
    const val banner_recovery_ready =
        "A 72-hour account recovery has finished waiting. The device that asked can set a new password now. If this wasn't you, cancel it now."
    const val banner_cancel_reset = "Cancel reset"
    const val banner_cancel_recovery = "Cancel recovery"
    const val cancelled_reset = "Password reset cancelled"
    const val cancelled_recovery = "Recovery cancelled"
    const val cancelled_keys_released = "Recovery stopped, but the keys were already released"
    const val released_notice = "On {date}, a 72-hour recovery gave a device a copy of {family}'s keys."
    const val released_change = "If that wasn't you, change this family's keys now, on this page. If it was you, changing them is still the safest choice."
    const val released_switch = "Switch to {family} first."
    const val released_cannot_change = "This login can't change them, because it doesn't have all of the family's keys. Another owner can, or you can after you reset your password with the recovery phrase."
    const val released_change_off = "Changing keys is switched off on this server. Ask the person who runs it."
    const val error_disabled = "72-hour recovery isn't available on this server."
    const val error_refused =
        "A 72-hour recovery can't be started with this link. The link may already be used or expired, or recovery isn't switched on for your family. Request a new reset link to try again."
    const val error_unavailable =
        "The recovery service isn't answering right now. Nothing has changed. Try again in a few minutes."
    const val error_pending = "The recovery isn't ready yet. Try again after the time shown."
    const val error_key_required =
        "The recovery didn't return the key for every family only you can open, so your password wasn't changed."
    const val error_stale = "Your sign-in settings changed while the recovery was finishing. Try again."
    const val error_key_mismatch = "The released key didn't match your family, so nothing was changed."
    const val error_device_key =
        "This device's copy of the request can't be read, so it can't finish the recovery. Start a new recovery from a fresh reset link."
    const val error_storage =
        "This device can't keep the request here (private browsing, or storage is blocked), so nothing was started. Use a normal browser window or the app, on the device you'll finish on."
    const val ready_now = "Ready now"
    const val start_unconfirmed =
        "We couldn't confirm that the 72-hour recovery started. Try again. If the reset link no longer works, request a new one and start again on this device: a new request replaces any earlier one, and its 72 hours start again."
    const val escrow_stale =
        "Your sign-in email changed, so your 72-hour recovery needs updating before it can be used. It updates by itself the next time you sign in or unlock your vault."

    /** The text strings by fixture key (every key but `start_points`), in fixture order. */
    val text: Map<String, String> = linkedMapOf(
        "page_title" to page_title, "entry_body" to entry_body, "start_title" to start_title,
        "start_button" to start_button, "start_unavailable" to start_unavailable,
        "waiting_title" to waiting_title, "waiting_body" to waiting_body,
        "waiting_keep_browser" to waiting_keep_browser, "waiting_cancel_note" to waiting_cancel_note,
        "check_button" to check_button, "forget_button" to forget_button, "forget_confirm" to forget_confirm,
        "ready_title" to ready_title, "ready_body" to ready_body, "ready_retry_note" to ready_retry_note,
        "finish_button" to finish_button, "ready_effect" to ready_effect,
        "forget_confirm_button" to forget_confirm_button, "help_link" to help_link,
        "none_title" to none_title, "none_body" to none_body, "closed_title" to closed_title,
        "closed_body" to closed_body, "signin_waiting" to signin_waiting, "signin_continue" to signin_continue,
        "banner_reset" to banner_reset, "banner_recovery" to banner_recovery,
        "banner_recovery_ready" to banner_recovery_ready, "banner_cancel_reset" to banner_cancel_reset,
        "banner_cancel_recovery" to banner_cancel_recovery, "cancelled_reset" to cancelled_reset,
        "cancelled_recovery" to cancelled_recovery, "cancelled_keys_released" to cancelled_keys_released,
        "released_notice" to released_notice, "released_change" to released_change, "released_switch" to released_switch, "released_cannot_change" to released_cannot_change, "released_change_off" to released_change_off,
        "error_disabled" to error_disabled,
        "error_refused" to error_refused, "error_unavailable" to error_unavailable,
        "error_pending" to error_pending, "error_key_required" to error_key_required,
        "error_stale" to error_stale, "error_key_mismatch" to error_key_mismatch,
        "error_device_key" to error_device_key, "error_storage" to error_storage, "ready_now" to ready_now,
        "start_unconfirmed" to start_unconfirmed, "escrow_stale" to escrow_stale,
    )
}

/** Fill `{release}` in a copy template. */
fun withRelease(template: String, release: String): String = template.replaceFirst("{release}", release)

/** One family whose keys a recovery gave out (`/me` `keys_released`), told until they change.
 *  [active]: it is the family the page's key change acts on. */
fun keysReleasedNotice(date: String, family: String, active: Boolean, canChange: Boolean, changeOff: Boolean): String = listOfNotNull(
    RecoveryEscrowCopy.released_notice.replace("{date}", date),
    when {
        changeOff -> RecoveryEscrowCopy.released_change_off
        canChange -> RecoveryEscrowCopy.released_change
        else -> RecoveryEscrowCopy.released_cannot_change
    },
    RecoveryEscrowCopy.released_switch.takeUnless { active || changeOff || !canChange },
).joinToString(" ") { it.replace("{family}", family) }

/** What the screens do with a refusal (web `RecoveryEscrowOutcome`):
 *  `wait` not ready, keep the request; `retry` nothing changed; `closed` the request is over,
 *  forget it here; `new_link` a start was refused; `unavailable` no 72-hour recovery on this
 *  server; `failed` the finish was refused for a reason a retry can't fix, keep the request. */
enum class RecoveryEscrowOutcome(val wire: String) {
    WAIT("wait"), RETRY("retry"), CLOSED("closed"), NEW_LINK("new_link"), UNAVAILABLE("unavailable"), FAILED("failed"),
}

data class RecoveryEscrowRefusal(val copy: String, val message: String, val outcome: RecoveryEscrowOutcome)

/** The ONE table: `[status, detail.code]` → copy key + outcome. Anything else is null. */
private val REFUSALS: List<Triple<Pair<Int, String>, String, RecoveryEscrowOutcome>> = listOf(
    Triple(404 to "recovery_escrow_disabled", "error_disabled", RecoveryEscrowOutcome.UNAVAILABLE),
    Triple(400 to "recovery_escrow_refused", "error_refused", RecoveryEscrowOutcome.NEW_LINK),
    Triple(503 to "recovery_escrow_unavailable", "error_unavailable", RecoveryEscrowOutcome.RETRY),
    Triple(425 to "recovery_hold_pending", "error_pending", RecoveryEscrowOutcome.WAIT),
    Triple(404 to "recovery_hold_not_found", "closed_body", RecoveryEscrowOutcome.CLOSED),
    Triple(409 to "recovery_hold_closed", "closed_body", RecoveryEscrowOutcome.CLOSED),
    Triple(409 to "recovery_hold_superseded", "closed_body", RecoveryEscrowOutcome.CLOSED),
    // At the finish: the grant is spent, expired, or its hold was cancelled after the release.
    Triple(400 to "reset_unavailable", "closed_body", RecoveryEscrowOutcome.CLOSED),
    Triple(409 to "recovery_key_required", "error_key_required", RecoveryEscrowOutcome.FAILED),
    Triple(409 to "stale_credential_version", "error_stale", RecoveryEscrowOutcome.RETRY),
    Triple(400 to "possession_proof_invalid", "error_key_mismatch", RecoveryEscrowOutcome.FAILED),
)

private fun detailCode(detail: JsonElement?): String? {
    if (detail == null || !detail.isJsonObject) return null
    val code = detail.asJsonObject.get("code") ?: return null
    return if (code.isJsonPrimitive && code.asJsonPrimitive.isString) code.asString else null
}

/** A DossierMD refusal of a recovery-escrow call, by `detail.code` only (never its words). */
fun recoveryEscrowRefusal(status: Int, detail: JsonElement?): RecoveryEscrowRefusal? {
    val code = detailCode(detail) ?: return null
    val row = REFUSALS.firstOrNull { it.first.first == status && it.first.second == code } ?: return null
    return RecoveryEscrowRefusal(row.second, RecoveryEscrowCopy.text.getValue(row.second), row.third)
}

/** The release time a 425 `recovery_hold_pending` names (epoch seconds), else null. */
fun pendingReleaseAt(detail: JsonElement?): Long? {
    if (detailCode(detail) != "recovery_hold_pending") return null
    val at = detail!!.asJsonObject.get("release_at") ?: return null
    if (!at.isJsonPrimitive || !at.asJsonPrimitive.isNumber) return null
    val n = at.asBigDecimal
    return runCatching { n.longValueExact() }.getOrNull()
}

enum class RecoveryEscrowPhase(val wire: String) { WAITING("waiting"), READY("ready") }

/** Whole seconds until [releaseAt] (epoch seconds), rounded up, never negative. */
fun remainingSeconds(releaseAt: Long, nowMs: Long): Long {
    val diff = releaseAt * 1000 - nowMs
    if (diff <= 0) return 0
    return (diff + 999) / 1000
}

/** `waiting` before the release time, `ready` from it (the server still decides). */
fun recoveryEscrowPhase(releaseAt: Long, nowMs: Long): RecoveryEscrowPhase =
    if (remainingSeconds(releaseAt, nowMs) > 0) RecoveryEscrowPhase.WAITING else RecoveryEscrowPhase.READY

private fun plural(n: Long, one: String) = "$n $one${if (n == 1L) "" else "s"}"

/** "2 days 5 hours left" / "5 hours 12 minutes left" / "12 minutes left" / "Ready now".
 *  A day or more: whole hours rounded UP; under a day: whole minutes rounded UP. */
fun timeRemainingLabel(seconds: Long): String {
    if (seconds <= 0) return RecoveryEscrowCopy.ready_now
    if (seconds >= 86_400) {
        val hours = (seconds + 3599) / 3600
        val days = hours / 24
        val rest = hours % 24
        return "${plural(days, "day")}${if (rest != 0L) " ${plural(rest, "hour")}" else ""} left"
    }
    val minutes = (seconds + 59) / 60
    if (minutes < 60) return "${plural(minutes, "minute")} left"
    val hours = minutes / 60
    val rest = minutes % 60
    return "${plural(hours, "hour")}${if (rest != 0L) " ${plural(rest, "minute")}" else ""} left"
}

/** Offer the 72-hour recovery only when the server runs it (`vault-epoch`
 *  `recovery_escrow_enabled`) AND a family in the reset says its key can come back that way. */
fun recoveryEscrowOffered(serverEnabled: Boolean, families: List<Boolean?>): Boolean =
    serverEnabled && families.any { it == true }

data class HoldBanner(val text: String, val button: String)

/** The signed-in banner for `/me` `reset_hold_kind`: its sentence and its cancel button. A kind
 *  that needs a release time and has none, or an unknown kind, shows nothing. */
fun holdBanner(kind: String?, release: String?): HoldBanner? = when {
    kind == "reset" && !release.isNullOrEmpty() ->
        HoldBanner(withRelease(RecoveryEscrowCopy.banner_reset, release), RecoveryEscrowCopy.banner_cancel_reset)
    kind == "recovery" && !release.isNullOrEmpty() ->
        HoldBanner(withRelease(RecoveryEscrowCopy.banner_recovery, release), RecoveryEscrowCopy.banner_cancel_recovery)
    kind == "recovery_ready" ->
        HoldBanner(RecoveryEscrowCopy.banner_recovery_ready, RecoveryEscrowCopy.banner_cancel_recovery)
    else -> null
}
