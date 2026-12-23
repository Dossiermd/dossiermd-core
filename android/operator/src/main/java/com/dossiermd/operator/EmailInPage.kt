package com.dossiermd.operator

import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.text.font.FontFamily
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.theme.Tone

// TWIN: the maps below are admin/src/pages/EmailInPage.tsx's, and ConsoleLabelsTest compares them.
internal val INBOUND_STATUS = mapOf(
    "received" to "Waiting to be processed",
    "processing" to "Being processed",
    "policy_paused" to "Paused until the person agrees to the processing statement",
    "ready" to "Ready to file",
    "held" to "Held: sender not trusted",
    "failed" to "Failed",
    "filed" to "Filed",
    "discarded" to "Discarded",
    "expired" to "Expired",
)
internal val INBOUND_VIA = mapOf("postmark" to "Postmark webhook", "imap" to "IMAP mailbox", "cli" to "Command line")
internal val EMAIL_DROPS = mapOf(
    "too_large" to "Larger than the size limit",
    "unknown_address" to "Unknown or turned-off address",
    "not_accepted" to "Email in is off or not agreed to for that address",
    "rate_limited" to "Over the daily limit for one address",
    "inbox_full" to "The family's Inbox is full",
)
internal val ATTACHMENT_DROPS = mapOf(
    "unscanned" to "The malware scan could not finish",
    "infected" to "Malware found",
    "blocked_type" to "File type not allowed",
    "blocked_container" to "Archive, protected or broken file",
    "too_many_parts" to "Too many attachments in one email",
    "logo" to "Logo",
    "tracking_pixel" to "Tracking image",
    "signature" to "Signature file",
    "vcard" to "Contact card",
)
private val SCANNER = mapOf(
    "off" to ("Off" to Tone.MUTED),
    "checking" to ("Checking" to Tone.MUTED),
    "verified" to ("Verified" to Tone.SAGE),
    "unverified" to ("Failed" to Tone.CLAY),
    "unavailable" to ("No answer" to Tone.CLAY),
)

/** Whether forwarded mail arrives: counts, times and fixed codes. */
@Composable
internal fun EmailInPage(page: PageScope) = PageBody(
    "Whether forwarded mail arrives, and what is dropped. Counts for the whole installation: no addresses, senders or content.",
) {
    Loaded(rememberLoad { page.api.emailInHealth() }, "Couldn't load Email in.") { Health(it) }
}

@Composable
private fun Health(health: InboundHealthOut) {
    if (!health.configured) {
        Text("Email in is not set up on this installation, or its processing statement is incomplete.")
    } else {
        ScannerWarning(health.scanner.state)
        if (!health.switched_on) {
            Text(
                "Email in is turned off in Feature flags, so new mail is not accepted. Mail from an IMAP mailbox is dropped " +
                    "and counted below. The Postmark webhook refuses it, and that is not counted.",
            )
        }
    }
    ListCard("Last email received", health.receipts, "None on record") {
        Item(
            INBOUND_VIA.name(it.via),
            listOf(if (it.configured) "Set up" to Tone.SAGE else "Not set up" to Tone.MUTED),
            listOf(it.last_received_at?.let(::stamp) ?: "None on record"),
        )
    }
    ListCard("Emails received, by status now", health.statuses, "No email received in the last 7 days.") {
        Counts(INBOUND_STATUS.name(it.status), it.last_24h, it.last_7d)
    }
    val drops = health.drops
    if (drops == null) {
        SectionCard("Dropped mail") {
            Text("The drop counts are unavailable, so this is not a sign that nothing was dropped. Try again in a minute.")
        }
    } else {
        Drops("Emails dropped", drops, EMAIL_DROPS, "No email dropped in the last 7 days.")
        MutedText("An email that the mail service delivers again is counted again.")
        Drops("Attachments dropped", drops, ATTACHMENT_DROPS, "No attachment dropped in the last 7 days.")
        MutedText("Attachments of emails marked private are not counted.")
    }
    SectionCard("Malware scanner limits check") {
        Tags(listOf(SCANNER[health.scanner.state] ?: (health.scanner.state to Tone.MUTED)))
        Text(
            when {
                health.scanner.checked_at != null -> "Last checked ${stamp(health.scanner.checked_at)}"
                health.scanner.state != "off" -> "The first check is still running. Refresh in a moment."
                else -> "Malware scanning is off, so attachments are not scanned."
            },
        )
    }
}

@Composable
private fun Counts(label: String, lastDay: Int, lastWeek: Int) =
    Item(label, details = listOf("$lastDay in the last 24 hours · $lastWeek in the last 7 days"))

@Composable
private fun Drops(title: String, drops: List<InboundDropCount>, labels: Map<String, String>, empty: String) =
    ListCard(title, drops.filter { it.reason in labels }, empty) { Counts(labels.name(it.reason), it.last_24h, it.last_7d) }

@Composable
private fun ScannerWarning(state: String) {
    val (title, cause) = when (state) {
        "unverified" -> "Every attachment is being dropped: the malware scanner failed its limits check" to
            "ClamAV is running without the size limits Email in needs. This happens when it still runs with an old " +
            "configuration. Recreate it:"
        "unavailable" -> "Incoming mail is waiting: the malware scanner does not answer" to
            "ClamAV can take a few minutes to load its signatures after a start. Email in tries each email again for a few " +
            "minutes; one that already reads Failed needs Try again in the person's Inbox. If this lasts, read ClamAV's log " +
            "and recreate it:"
        else -> return
    }
    SectionCard(tone = Tone.CLAY) {
        Text(title, style = MaterialTheme.typography.titleSmall)
        Text(cause)
        SelectionContainer {
            Text(
                "docker compose --profile scan up -d --force-recreate clamav",
                style = MaterialTheme.typography.bodySmall,
                fontFamily = FontFamily.Monospace,
            )
        }
        Text("If you run your own ClamAV, give it the limits from the malware scanning guide and restart it.")
    }
}
