package com.dossiermd.ui

import com.dossiermd.security.ServerKeyPromptReason

/**
 * Device-sealed outward sharing copy (ADR-0061) — every string byte-identical to the
 * `copy` block of `tests/fixtures/outward_sharing_v1.json`, pinned by `OutwardSharingTest.kt`.
 *
 * TWINS: web `web/src/lib/outwardSharing.ts` ↔ iOS `UI/OutwardSharing.swift`.
 */
object OutwardSharingCopy {
    const val PREPARING = "Preparing a sealed copy on this device…"
    const val AS_OF = "As of {datetime}"
    const val SNAPSHOT_NOTE = "This is a copy made on {date}. Changes made after that are not in it."
    const val EMAIL_KEY_NOTE =
        "Emailing the link sends its key through this server's mail service once. To keep the key off the server, copy the link and send it yourself."
    const val PASSWORD_ONCE =
        "Give this password to the recipient separately. DossierMD can't show it again or recover it."
    const val LINK_KEY_MISSING = "This link is missing part of its key. Ask the sender for the full link."
    const val ENTER_PASSWORD = "Enter the password you were given."
    const val SCHEDULE_NOT_PREPARED =
        "Your scheduled report to {recipient} wasn't sent. Open DossierMD on a signed-in device to prepare it."
    const val SCHEDULE_SKIPPED =
        "Your scheduled report to {recipient} was skipped because no device prepared it in time."
    const val RESEAL_REQUIRED = "This schedule needs a new password before it can send again."
    const val EMERGENCY_NONE_OWNER =
        "No emergency copy has been prepared yet. Open DossierMD on this device to prepare one."
    const val EMERGENCY_STALE = "Your emergency copy was last updated {date}."
    const val EMERGENCY_NONE_CONTACT = "{owner} hadn't prepared an emergency copy, so there is nothing to show."
    const val EMERGENCY_RELEASED_NOTE = "This copy was released to you on {date} and won't change."
    const val EMERGENCY_OPEN_FAILED =
        "Couldn't open this copy on this device. Sign in to DossierMD on this device and try again."
    const val COLLECTION_CHANGED = "The files in this study changed. Check the list and press Create link again."
    const val FILES_CHECKING = "Checking the files…"
    const val FILES_NONE = "No files can be shared from here."
    const val FILES_LIST_FAILED = "Couldn't list these files. Close and try again."
    const val FILES_HEADING_ONE = "1 file will be shared:"
    const val FILES_HEADING_MANY = "{count} files will be shared:"
    const val SAFETY_CODE_LABEL = "Safety code"
    const val SAFETY_CODE_OWN_HINT =
        "Your family's safety code. Read it to a family you set up emergency access with, so they can check it matches what they see."
    const val SAFETY_CODE_CONTACT_HINT =
        "{family}'s safety code. Ask them to read you theirs. If it doesn't match, don't save."
    const val EMERGENCY_REVIEW_REQUIRED =
        "Emergency access for {person} needs your review before a copy can be prepared."
    const val EMERGENCY_REVIEW_ACTION = "Review"
    const val EMERGENCY_SETTINGS_MISMATCH =
        "The saved settings don't match what you entered. Nothing was prepared. Try again."
    /** A grant's settings were saved, but this device could not make its emergency copy yet. */
    const val EMERGENCY_COPY_NOT_PREPARED =
        "Emergency access was saved, but its emergency copy isn't prepared yet. It will be tried again while you're signed in."

    /** Every key of the fixture's `copy` block (bar `server_key_prompt`), for the pin test. */
    val ALL: Map<String, String> = linkedMapOf(
        "PREPARING" to PREPARING,
        "AS_OF" to AS_OF,
        "SNAPSHOT_NOTE" to SNAPSHOT_NOTE,
        "EMAIL_KEY_NOTE" to EMAIL_KEY_NOTE,
        "PASSWORD_ONCE" to PASSWORD_ONCE,
        "LINK_KEY_MISSING" to LINK_KEY_MISSING,
        "ENTER_PASSWORD" to ENTER_PASSWORD,
        "SCHEDULE_NOT_PREPARED" to SCHEDULE_NOT_PREPARED,
        "SCHEDULE_SKIPPED" to SCHEDULE_SKIPPED,
        "RESEAL_REQUIRED" to RESEAL_REQUIRED,
        "EMERGENCY_NONE_OWNER" to EMERGENCY_NONE_OWNER,
        "EMERGENCY_STALE" to EMERGENCY_STALE,
        "EMERGENCY_NONE_CONTACT" to EMERGENCY_NONE_CONTACT,
        "EMERGENCY_RELEASED_NOTE" to EMERGENCY_RELEASED_NOTE,
        "EMERGENCY_OPEN_FAILED" to EMERGENCY_OPEN_FAILED,
        "COLLECTION_CHANGED" to COLLECTION_CHANGED,
        "FILES_CHECKING" to FILES_CHECKING,
        "FILES_NONE" to FILES_NONE,
        "FILES_LIST_FAILED" to FILES_LIST_FAILED,
        "FILES_HEADING_ONE" to FILES_HEADING_ONE,
        "FILES_HEADING_MANY" to FILES_HEADING_MANY,
        "SAFETY_CODE_LABEL" to SAFETY_CODE_LABEL,
        "SAFETY_CODE_OWN_HINT" to SAFETY_CODE_OWN_HINT,
        "SAFETY_CODE_CONTACT_HINT" to SAFETY_CODE_CONTACT_HINT,
        "EMERGENCY_REVIEW_REQUIRED" to EMERGENCY_REVIEW_REQUIRED,
        "EMERGENCY_REVIEW_ACTION" to EMERGENCY_REVIEW_ACTION,
        "EMERGENCY_SETTINGS_MISMATCH" to EMERGENCY_SETTINGS_MISMATCH,
        "EMERGENCY_COPY_NOT_PREPARED" to EMERGENCY_COPY_NOT_PREPARED,
    )

    fun asOf(datetime: String): String = AS_OF.replace("{datetime}", datetime)
    fun snapshotNote(date: String): String = SNAPSHOT_NOTE.replace("{date}", date)
    fun scheduleNotPrepared(recipient: String): String = SCHEDULE_NOT_PREPARED.replace("{recipient}", recipient)
    fun scheduleSkipped(recipient: String): String = SCHEDULE_SKIPPED.replace("{recipient}", recipient)
    fun emergencyStale(date: String): String = EMERGENCY_STALE.replace("{date}", date)
    fun emergencyNoneContact(owner: String): String = EMERGENCY_NONE_CONTACT.replace("{owner}", owner)
    fun emergencyReleasedNote(date: String): String = EMERGENCY_RELEASED_NOTE.replace("{date}", date)
    fun safetyCodeContactHint(family: String): String = SAFETY_CODE_CONTACT_HINT.replace("{family}", family)
    fun emergencyReviewRequired(person: String): String = EMERGENCY_REVIEW_REQUIRED.replace("{person}", person)
    fun filesHeading(count: Int): String =
        if (count == 1) FILES_HEADING_ONE else FILES_HEADING_MANY.replace("{count}", count.toString())

    /** An emergency copy older than this reads `EMERGENCY_STALE` in the owner's settings. */
    const val EMERGENCY_STALE_AFTER_MS = 7L * 24 * 60 * 60 * 1000

    /**
     * The owner's emergency-copy line for a grant: none yet, stale, or plain "as of".
     * [asOfMs] is the grant's `snapshot_as_of` (null when no copy exists for the current key);
     * [formatDate]/[formatDateTime] are the account formatters.
     */
    fun ownerEmergencyLine(
        asOfMs: Long?,
        nowMs: Long,
        formatDate: (Long) -> String,
        formatDateTime: (Long) -> String,
    ): String = when {
        asOfMs == null -> EMERGENCY_NONE_OWNER
        nowMs - asOfMs > EMERGENCY_STALE_AFTER_MS -> emergencyStale(formatDate(asOfMs))
        else -> asOf(formatDateTime(asOfMs))
    }

    /** A schedule's status line from its `last_status`, or null when there is nothing to say. */
    fun scheduleStatusLine(lastStatus: String?, recipient: String): String? = when (lastStatus) {
        "not_prepared" -> scheduleNotPrepared(recipient)
        "skipped_not_prepared" -> scheduleSkipped(recipient)
        "reseal_required" -> RESEAL_REQUIRED
        else -> null
    }
}

/**
 * Decision D: the "Verify server security keys" prompt's copy for its
 * [ServerKeyPromptReason] (set by `VaultCustody.checkServerKeyPin`).
 * TWINS: web `vaultCustody.ts` `serverKeyPromptCopy` ↔ iOS `MainViewModel.serverKeyPromptMessage`.
 */
object ServerKeyPromptCopy {
    const val TITLE = "Verify server security keys"
    const val FIRST_USE =
        "DossierMD hasn't confirmed the security keys of {origin} on this device yet. Check them before it sends your encrypted vault keys."
    const val RECOVERY_KEY_ADDED =
        "{origin} has added a recovery key since you last confirmed its security keys on this device. Check them again before it sends your encrypted vault keys."

    fun body(reason: ServerKeyPromptReason, origin: String): String = when (reason) {
        ServerKeyPromptReason.FIRST_USE -> FIRST_USE
        ServerKeyPromptReason.RECOVERY_KEY_ADDED -> RECOVERY_KEY_ADDED
    }.replace("{origin}", origin)
}
