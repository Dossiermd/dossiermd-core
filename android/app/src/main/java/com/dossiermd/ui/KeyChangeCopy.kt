package com.dossiermd.ui

/**
 * The words of a family key change and of the password prompt that follows it, all from
 * `tests/fixtures/family_key_change_v1.json`.
 * TWIN: web lib/familyKeyChange.ts (`KEY_CHANGE_COPY`, `KEY_CHANGE_FAILED`, `KEY_CHANGE_NOTICES`)
 * ↔ iOS UI/KeyChangeCopy.swift. The web app has its own unlock dialog, so the prompt is phones only.
 */
internal object KeyChangeCopy {
    const val TITLE = "Change your family's keys"
    const val INTRO = "Everything your family has saved is encrypted again with new keys. Do this if somebody who has left could have kept a copy of the old ones."
    const val RECOMMENDED = "Somebody who could open your family's records has left. We suggest changing the keys."
    const val EFFECTS_HEADING = "What happens"
    val EFFECTS = listOf(
        "It can take several minutes. Your family can't open its records until it has finished.",
        "You get a new recovery phrase, and the old one stops working.",
        "Everyone else has to enter their password once on each device.",
        "AI assistants and API tokens are disconnected, and scheduled reports with a sealed link stop until you set them up again.",
        "Emergency access has to be confirmed again.",
        "Files keep the key they were saved with. Only the way to that key is locked again.",
    )
    const val START = "Change the keys"
    const val CONFIRM_TITLE = "Change your family's keys?"
    const val CONFIRM_BODY = "Keep DossierMD open until the new recovery phrase appears."
    const val PREPARING = "Making the new keys. This takes a few seconds."
    const val RUNNING = "Your family's keys are being changed. Keep DossierMD open until the new recovery phrase appears."
    const val RUNNING_ELSEWHERE = "Your family's keys are being changed. This was started somewhere else."
    const val DONE = "Your family's keys have changed."
    const val DONE_ELSEWHERE = "If you didn't save the new recovery phrase, make a new one with Reissue recovery phrase."
    const val UNREADABLE_DAY = "1 journal or cycle day was damaged and couldn't be opened, so what it said can no longer be recovered. It stays listed as damaged until somebody replaces or deletes it."
    const val UNREADABLE_DAYS = "{count} journal or cycle days were damaged and couldn't be opened, so what they said can no longer be recovered. They stay listed as damaged until somebody replaces or deletes them."

    /** What a finished change says about the damaged days it could not open; null when there were none. */
    fun unreadable(attempt: com.dossiermd.data.FamilyKeyChangeAttempt?): String? {
        val count = attempt?.takeIf { it.status == "done" }?.unreadable_days ?: 0
        return when (count) {
            0 -> null
            1 -> UNREADABLE_DAY
            else -> UNREADABLE_DAYS.replace("{count}", count.toString())
        }
    }

    const val NOT_RECEIVED = "We couldn't reach the server, so nothing has changed. Please try again."
    const val NOT_PREPARED = "We couldn't make the new keys on this device, so nothing has changed. Please try again."
    const val PHRASE_READY = "Your family's new recovery phrase is ready. Save it on the Security page."
    const val OFFER_ACTION = "Go to Security"
    const val SIGN_OUT = "You haven't saved your family's new recovery phrase yet. Signing out deletes it, and the old one stops working once the keys have changed."

    /** Why an attempt ended without changing anything, by the server's `attempt.error`. */
    val FAILED = mapOf(
        "busy" to "The server was busy, so nothing has changed. Please try again.",
        "expired" to "The change took too long to start, so nothing has changed. Please try again.",
        "owner_changed" to "Your sign-in or your role changed while the change was waiting, so nothing has changed. Please try again.",
        "members_changed" to "The people in your family changed, so the keys have not. Please try again.",
        "keys_changed" to "Your family's keys had already been changed. Please try again.",
        "entries_unreadable" to "Some entries could not be opened with the current keys, so nothing has changed. Please ask the person who runs this server for help.",
        "failed" to "Something went wrong, so nothing has changed. Please try again.",
    )
    fun failure(error: String?): String = FAILED[error] ?: FAILED.getValue("failed")

    const val NOTICE_TITLE = "Your family's keys have changed"
    const val NOTICE = "Enter your password once on each device to open your family's records again."
    const val EMERGENCY_NOTICE_TITLE = "Confirm a new safety code"
    const val EMERGENCY_NOTICE = "A family with emergency access to yours has new keys. The access works again once you confirm their new safety code in Connections."

    const val PROMPT_TITLE = "Your family's keys have changed"
    const val PROMPT_BODY = "Enter your password to open your family's records on this phone again. Your password is never sent to the server."
    const val PROMPT_PASSWORD = "Password"
    const val PROMPT_SECRET_KEY = "Secret Key"
    const val PROMPT_ACTION = "Open records"
    const val PROMPT_LATER = "Not now"
    const val PROMPT_BANNER = "Your family's keys have changed. Enter your password to open your family's records."
    const val PROMPT_BANNER_ACTION = "Enter password"
    const val PROMPT_WRONG = "Incorrect password or Secret Key."
    const val PROMPT_FAILED = "We couldn't open the new keys on this phone. Please try again."
    const val PROMPT_NO_COPY = "This phone couldn't get the family's new keys. Ask an owner of your family for help."
}
