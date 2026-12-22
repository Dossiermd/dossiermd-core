package com.dossiermd.ui

import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import android.os.PersistableBundle
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.text.Normalizer
import java.util.Locale

// ↔ web/src/lib/sharePasswords.ts ↔ iOS UI/SharePasswords.swift
const val SHARE_PASSWORD_EMAIL_NOTE = "The email does not include the password. Copy it now — it is shown only once. Give it to the recipient another way, such as a text or a call."

// ↔ web/src/lib/sharePasswords.ts ↔ iOS UI/SharePasswords.swift
const val SCHEDULE_PASSWORD_NOTE = "Copy this password now — it is shown only once. Each future link from this schedule uses it. Emails do not include it; give it to the recipient another way, such as a text or a call. Already-sent links keep their previous password until they expire or you revoke them."

// ↔ web/src/lib/sharePasswords.ts ↔ iOS UI/SharePasswords.swift
const val SCHEDULE_PASSWORD_TITLE = "Schedule password"
const val SCHEDULE_CREATE_NOTE = "Each run emails a fresh report link. One password protects every future link from this schedule; you will see it once after creating the schedule. Give it to the recipient by a text or a call. The first send is one period from now."
const val SCHEDULE_CREATE_FAILED = "Couldn't create the schedule. Try again."
const val SCHEDULE_PASSWORD_REPLACE_FAILED = "Couldn't set a new password. Try again."
const val SCHEDULE_CREATE_RETRY_NOTE = "Press Schedule again to finish — it won't create a second schedule, and you'll see its password."
const val SCHEDULE_PASSWORD_RETRY_NOTE = "Press New password again — the password you see next is the one that works."
const val SCHEDULE_PASSWORD_REPLACE_TITLE = "Replace the password?"
const val SCHEDULE_PASSWORD_REPLACE_NOTE = "Links already sent keep their old password. Future links will need the new one, which you'll see once."
const val SCHEDULE_PASSWORD_REPLACE_LABEL = "Replace password"
fun schedulePasswordRecipient(recipient: String) = "Links go to $recipient."
fun scheduleRecoveredRecipient(recipient: String) =
    "This schedule was already created for $recipient. Delete it and create a new one if that's not right."

// TWIN: web/src/lib/sharePasswords.ts comparableRecipient ↔ iOS UI/SharePasswords.swift.
fun comparableRecipient(value: String): String {
    val unwrapped = Regex("<([^<>]+)>\\s*$").find(value)?.groupValues?.get(1) ?: value
    val address = Normalizer.normalize(unwrapped.trim(), Normalizer.Form.NFC).lowercase(Locale.ROOT)
    val at = address.lastIndexOf('@')
    if (at < 1) return address
    return runCatching {
        val host = ("https://" + address.substring(at + 1)).toHttpUrlOrNull()?.host ?: error("Invalid host")
        address.take(at) + "@" + host
    }.getOrDefault(address)
}

/** A share link on the clipboard, always marked sensitive: the link is the capability, and a
 *  sealed link carries its decryption key in the fragment. TWIN: iOS UI/SharePasswords.swift `copyShareLink`. */
fun copyShareLink(context: Context, label: String, url: String) = copyShareText(context, label, url, sensitive = true)

/** Clipboard writes for links and shown-once secrets, including recovery phrases. */
fun copyShareText(context: Context, label: String, value: String, sensitive: Boolean = false) {
    val clip = ClipData.newPlainText(label, value)
    if (sensitive && Build.VERSION.SDK_INT >= 33) {
        clip.description.extras = PersistableBundle().apply {
            putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true)
        }
    }
    (context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(clip)
}
