package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.dossiermd.data.InvitationOut
import com.dossiermd.ui.design.TextButton

/** TWIN: web/src/lib/invites.ts ↔ iOS UI/Invites.swift. Sending is not proof of receipt.
 *  A handover email carries no link (the link holds the key to the record), and says so. */
fun inviteDeliveryMessage(delivery: String?, name: String?, email: String, handover: Boolean = false): String {
    val who = name ?: "them"
    return when (delivery) {
        "sent" -> if (handover) {
            "We've emailed $email to expect a link from you. The email doesn't contain the link, so copy it and send it to $who yourself."
        } else {
            "We've sent an invite email to $email. You can also copy the link and share it with $who."
        }
        "failed" -> "We couldn't send the invite email to $email. Copy the link and share it with $who."
        "not_configured" -> "No email was sent to $email. Copy the link and share it with $who."
        else -> "Copy the link and share it with $who."
    }
}

/** TWIN: web/src/lib/invites.ts ↔ iOS UI/Invites.swift. Whether an email really went is `inviteDeliveryMessage`'s job. */
fun giveLoginIntro(name: String, emailConfigured: Boolean = true): String =
    if (emailConfigured) {
        "We'll email $name an invite to set up their own login."
    } else {
        "Invite $name to set up their own login. Email isn't set up here, so you'll get a link to share with them."
    }

/** TWIN: web/src/lib/invites.ts ↔ iOS UI/Invites.swift. */
fun familyAccessNote(name: String): String =
    "Everyone in your family can see and change each other's records, except private journals. For more privacy, $name can start their own family and connect it to yours."

// TWIN: web/src/lib/invites.ts ↔ iOS UI/Invites.swift.
fun inviteInboxRequirement(): String =
    "They'll need a code sent to the invited email address before they can accept."

fun inviteProofSentCopy(email: String): String =
    "Check $email for a 6-digit code. Use the newest code you've received. Delivery may be delayed or limited."

fun inviteReplayMessage(email: String): String =
    "The invite for $email was already created. Use Resend under Users for a fresh link."

// TWIN: app/services/email.py capability_fragment ↔ web lib/invites.ts ↔ iOS UI/Invites.swift,
// pinned by tests/fixtures/capability_links_v1.json. Every UTF-8 byte except RFC 3986 unreserved
// characters is percent-encoded (upper-case hex); the token rides the fragment.
fun capabilityFragment(token: String): String {
    val out = StringBuilder("token=")
    for (byte in token.toByteArray(Charsets.UTF_8)) {
        val c = byte.toInt() and 0xFF
        val ch = c.toChar()
        if (ch in 'A'..'Z' || ch in 'a'..'z' || ch in '0'..'9' || ch == '-' || ch == '.' || ch == '_' || ch == '~') {
            out.append(ch)
        } else {
            out.append('%').append("0123456789ABCDEF"[c shr 4]).append("0123456789ABCDEF"[c and 0xF])
        }
    }
    return out.toString()
}

/** The copyable invitation link: the tokenless accept page with the token in the fragment. A
 *  handover link also carries its key there, as a parameter of its own (`handover_fragments`). */
fun invitationLink(
    token: String,
    origin: String = com.dossiermd.data.ApiEnvironment.baseUrl.trimEnd('/').removeSuffix("/api"),
    linkKey: String? = null,
): String = "$origin/accept-invite#${capabilityFragment(token)}" + (linkKey?.let { "&gk=$it" } ?: "")

/** One result for person invites, user invites and resends; the copy action never scrolls away. */
@Composable
fun InviteLinkResult(invite: InvitationOut, name: String? = null) {
    val context = LocalContext.current
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(inviteInboxRequirement())
        val link = invite.token?.let { invitationLink(it, linkKey = invite.link_key) }
        if (link == null) {
            Text(inviteReplayMessage(invite.email))
        } else {
            Text(inviteDeliveryMessage(invite.email_delivery, name, invite.email, handover = invite.link_key != null))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(link, modifier = Modifier.weight(1f)) // the whole link, wrapped — never an ellipsis
                TextButton(onClick = { copyShareText(context, "Invite link", link, sensitive = true) }) { Text("Copy link") }
            }
            TextButton(onClick = {
                val send = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
                    type = "text/plain"
                    putExtra(android.content.Intent.EXTRA_TEXT, link)
                }
                runCatching { context.startActivity(android.content.Intent.createChooser(send, "Share invite link")) }
            }) { Text("Share") }
        }
    }
}
