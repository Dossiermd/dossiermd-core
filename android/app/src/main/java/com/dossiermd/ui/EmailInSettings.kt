package com.dossiermd.ui

import android.widget.Toast
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.ui.Alignment
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.Role
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.InboundAddressAction
import com.dossiermd.data.InboundAddressOut
import com.dossiermd.data.Session
import com.dossiermd.data.TrustedSenderCreate
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.readFact
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

// Twins: web/src/components/settings/EmailInCard.tsx ↔ ios/DossierMD/Screens/EmailInSettings.swift.
// Copy: overview Contract → Copy. Address, senders and drafts belong to the signed-in login.
private const val EMAIL_IN_INTRO =
    "Forward results, letters and appointment emails to your own address and they'll wait in your Inbox for you to file."
private const val PRIVATE_TIP = "Add #private to the subject to keep an email private — we won't read it."

/** Fence all five writes, including their failures, before the form can publish a receipt/error. */
internal suspend fun <T> emailInSessionWrite(
    generation: Long?,
    currentGeneration: () -> Long?,
    write: suspend () -> T,
): T {
    fun requireOwner() {
        if (generation == null || generation != currentGeneration()) throw CancellationException("Session changed")
    }
    requireOwner()
    try {
        val result = write()
        currentCoroutineContext().ensureActive()
        requireOwner()
        return result
    } catch (failure: Exception) {
        currentCoroutineContext().ensureActive()
        requireOwner()
        if (failure is CancellationException) throw failure
        throw IllegalStateException(
            if (outcomeUnknown(failure)) UNCONFIRMED_WRITE_MESSAGE
            else friendlyWriteError(failure, "Couldn't save — please try again."),
        )
    }
}

@Composable
fun EmailInSettings(repo: DossierMDRepository, session: Session, onOpenHelp: (() -> Unit)?, onOpenInbox: (() -> Unit)? = null, focusOnOpen: Boolean = false) {
    val generation = sessionGeneration(repo)
    key(repo, session.me.id, generation, session.activeFamilyId, session.role, session.flag("email_in")) {
        if (canEdit(session)) {
            EmailInSettingsContent(repo, generation, session.flag("email_in"), onOpenHelp, onOpenInbox, focusOnOpen)
        }
    }
}

@Composable
private fun EmailInSettingsContent(repo: DossierMDRepository, generation: Long?, receiving: Boolean, onOpenHelp: (() -> Unit)?, onOpenInbox: (() -> Unit)?, focusOnOpen: Boolean) {
    val context = LocalContext.current
    val uriHandler = LocalUriHandler.current
    var addressRetry by remember { mutableStateOf(0) }
    var sendersRefresh by remember { mutableStateOf(0) }
    var addressState by remember { mutableStateOf<Result<InboundAddressOut>?>(null) }
    var addressRevision by remember { mutableStateOf(0) }
    // Use the shared read deadline/failure convention, with a writable result so a mutation's
    // receipt appears immediately. A read begun before that receipt cannot overwrite it.
    LaunchedEffect(addressRetry, OfflineState.recoveryVersion) {
        val revision = addressRevision
        if (addressState?.isFailure == true) addressState = null
        val result = boundedRead { repo.api.inboundAddress() }
        if (generation == repo.tokens.refreshOwner()?.generation && revision == addressRevision) addressState = result
    }
    var newSender by remember { mutableStateOf("") }
    var confirm by remember { mutableStateOf<InboundAddressAction?>(null) }
    var previousId by remember { mutableStateOf<String?>(null) }
    val fact = addressState.readFact()
    val address = (fact as? ReadFact.Known)?.value
    val policy = address?.processor_policy
    // Local only, tied to the exact displayed version/fingerprint; never persisted.
    var accepted by remember(policy?.version, policy?.fingerprint) { mutableStateOf<com.dossiermd.data.InboundProcessorConsent?>(null) }
    var dismissed by remember(policy?.version, policy?.fingerprint) { mutableStateOf(false) }
    LaunchedEffect(policy?.version, policy?.fingerprint) { confirm = null }
    val setupAvailable = receiving && canSubmitProcessorConsent(policy?.version, policy?.fingerprint, address?.setup_available == true, true, false)
    val enabled = setupAvailable && address?.enabled == true && address.consent_current && !address.consent_required && !address.address_id.isNullOrBlank()
    val write = rememberFormWrite(generation ?: "signed-out")
    val busy = write.busy
    val currentGeneration = { repo.tokens.refreshOwner()?.generation }

    fun act(block: suspend () -> Unit, onSuccess: () -> Unit = {}) {
        // Captured synchronously at submit, before FormWriteState launches its coroutine.
        val submitted = currentGeneration()
        if (submitted != generation) return
        write.run("Couldn't save — please try again.", write = {
            emailInSessionWrite(submitted, currentGeneration, block)
        }, onSuccess = {
            if (submitted == currentGeneration()) onSuccess()
        })
    }

    fun addressAction(body: InboundAddressAction?) {
        if (body == null || busy) return
        previousId = address?.address_id
        addressRevision++ // retire any GET begun before the write
        lateinit var saved: InboundAddressOut
        act({
            try {
                saved = repo.api.updateInboundAddress(body)
            } catch (failure: Exception) {
                // Recover lost answers and policy conflicts by GET, never by replaying rotate.
                if (generation == currentGeneration()) {
                    accepted = null
                    confirm = null
                    addressState = null
                    // A new read key cancels the pending GET, as do web EmailInCard's
                    // resetQueries and iOS EmailInSettings' refresh task.
                    addressRetry++
                }
                throw failure
            }
        }) {
            val latest = addressState?.getOrNull()?.processor_policy
            val receipt = body.processor_consent
            if (receipt == null || (latest?.version == receipt.version && latest?.fingerprint == receipt.fingerprint)) {
                addressRevision++
                addressState = Result.success(saved)
            } else {
                addressState = null
                addressRetry++
            }
            accepted = null
            confirm = null
            sendersRefresh++
        }
    }

    val agreed = accepted?.version == policy?.version && accepted?.fingerprint == policy?.fingerprint && accepted != null
    val enableBody = processorConsentAction("enable", accepted?.version, accepted?.fingerprint, null, setupAvailable, agreed, busy)
    val focus = remember { FocusRequester() }
    val bringIntoView = remember { BringIntoViewRequester() }
    LaunchedEffect(focusOnOpen, address != null) {
        if (focusOnOpen && address != null) { bringIntoView.bringIntoView(); focus.requestFocus() }
    }
    Column(Modifier.bringIntoViewRequester(bringIntoView).focusRequester(focus)
        .semantics { contentDescription = "Email in" }.focusable()) {
    SectionCard("Email in") {
        MutedText(EMAIL_IN_INTRO)
        when (fact) {
            ReadFact.Pending -> CircularProgressIndicator(Modifier.size(20.dp))
            is ReadFact.Unavailable -> SectionReadError("Couldn't load — pull again later.", onRetry = { addressRetry++ })
            is ReadFact.Known -> {
                policy?.disclosure?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                if (address?.attachments_scanned == false) MutedText(ATTACHMENTS_UNSCANNED_NOTE)
                // A server-supplied link opens only as https (the same guard as OAuth links).
                policy?.privacy_url?.let(::safeAuthorizeUrl)?.let { url ->
                    TextButton(onClick = { uriHandler.openUri(url) }) { Text("Email-processing policy") }
                }
                if (!setupAvailable) {
                    MutedText(EMAIL_IN_UNAVAILABLE_NOTE)
                    OutlinedButton(enabled = !busy, onClick = { addressRetry++ }) { Text("Retry") }
                } else if (!enabled) {
                    MutedText(if (address?.address_id != null) EMAIL_IN_PAUSED_NOTE else EMAIL_IN_SETUP_OFF_NOTE)
                    if (dismissed) {
                        OutlinedButton(onClick = { dismissed = false }) { Text("Review email-processing policy") }
                    } else {
                        val label = if (policy?.processor == "postmark" && policy.processing_region == "us") EMAIL_IN_CONSENT_LABEL
                            else EMAIL_IN_SELF_HOSTED_CONSENT_LABEL
                        // ↔ iOS EmailInSettings + CheckboxToggleStyle: one labelled control,
                        // with the whole row as its target and a decorative themed checkbox.
                        Row(
                            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).toggleable(value = agreed, enabled = !busy, role = Role.Checkbox) { checked ->
                                accepted = if (checked && policy != null) com.dossiermd.data.InboundProcessorConsent(true, policy.version, policy.fingerprint) else null
                            },
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Checkbox(
                                checked = agreed, onCheckedChange = null, enabled = !busy,
                                modifier = Modifier.size(48.dp).clearAndSetSemantics {},
                                colors = CheckboxDefaults.colors(
                                    checkedColor = MaterialTheme.colorScheme.primary,
                                    uncheckedColor = MaterialTheme.colorScheme.onSurfaceVariant,
                                    checkmarkColor = MaterialTheme.colorScheme.onPrimary,
                                ),
                            )
                            Text(label, modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                        }
                        Button(enabled = enableBody != null, onClick = { addressAction(enableBody) }, modifier = Modifier.fillMaxWidth()) { Text(EMAIL_IN_ENABLE_LABEL) }
                        TextButton(enabled = !busy, onClick = { accepted = null; dismissed = true }) { Text(EMAIL_IN_NOT_NOW) }
                    }
                } else {
                    if (previousId != null && previousId != address?.address_id) MutedText(EMAIL_IN_FORWARDING_CHANGED_NOTE)
                    address?.address?.takeIf { it.isNotBlank() }?.let { value ->
                        MutedText("Your address")
                        Text(value, style = MaterialTheme.typography.bodyLarge, fontFamily = FontFamily.Monospace)
                        OutlinedButton(modifier = Modifier.semantics { contentDescription = "Copy Your address" }, onClick = {
                            if (generation != currentGeneration()) return@OutlinedButton
                            // ↔ iOS Screens/EmailInSettings.swift: the address is a capability.
                            copyShareText(context, "DossierMD address", value, sensitive = true)
                            Toast.makeText(context, "Address copied", Toast.LENGTH_SHORT).showUnlessLocked()
                        }) { Text("Copy") }
                    }
                    OutlinedButton(enabled = !busy, onClick = {
                        write.clear()
                        confirm = processorConsentAction("rotate", policy?.version, policy?.fingerprint, address?.address_id, setupAvailable, true, busy)
                    }) { Text("Get a new address") }
                }
                if (address?.address_id != null) {
                    TextButton(enabled = !busy, onClick = { write.clear(); confirm = InboundAddressAction("disable") }) { Text("Turn off") }
                }
                MutedText(PRIVATE_TIP)
            }
        }
        // The onboarding step shows the card inline and cannot navigate: no help link there.
        onOpenHelp?.let { TextButton(onClick = it) { Text("How to forward") } }
        onOpenInbox?.let { TextButton(onClick = it) { Text("Open Inbox") } }
        if (confirm == null) write.error?.let { WriteError(it) }
    }

    }

    run {
        val sendersState by load(listOf(sendersRefresh, OfflineState.recoveryVersion)) {
            emailInSessionWrite(generation, currentGeneration) { repo.api.trustedSenders() }
        }
        SectionCard("Trusted senders") {
            MutedText(EMAIL_IN_SENDERS_NOTE)
            when (val senders = sendersState.readFact()) {
                ReadFact.Pending -> CircularProgressIndicator(Modifier.size(20.dp))
                is ReadFact.Unavailable -> SectionReadError("Couldn't load — pull again later.", onRetry = { sendersRefresh++ })
                is ReadFact.Known -> senders.value.forEach { sender ->
                    RowItem(
                        title = sender.address,
                        subtitle = trustedSenderChip(sender.origin, sender.confirmed),
                        trailing = {
                            TextButton(
                                enabled = !busy,
                                onClick = { act({ repo.api.removeTrustedSender(sender.id) }) { sendersRefresh++ } },
                                modifier = Modifier.semantics { contentDescription = "Remove ${sender.address}" },
                            ) { Text("Remove") }
                        },
                    )
                    MutedText(trustedSenderExplanation(sender.origin, sender.confirmed, sender.address))
                }
            }
            if (enabled) {
                OutlinedTextField(
                    value = newSender,
                    onValueChange = { newSender = it },
                    enabled = !busy,
                    label = { Text("Email address") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
                    modifier = Modifier.fillMaxWidth(),
                )
                Button(
                    enabled = !busy && newSender.trim().contains('@'),
                    onClick = {
                        val added = newSender.trim().lowercase(java.util.Locale.ROOT)
                        var confirmed = false
                        act({ confirmed = repo.api.addTrustedSender(TrustedSenderCreate(added)).confirmed }) {
                            newSender = ""
                            sendersRefresh++
                            // ↔ web EmailInCard / iOS EmailInSettings: a verified sign-in email is trusted at once.
                            val message = if (confirmed) "Added $added" else "Confirmation sent to $added"
                            Toast.makeText(context, message, Toast.LENGTH_SHORT).showUnlessLocked()
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Add") }
            }
        }
    }

    confirm?.let { action ->
        ConfirmDialog(
            title = if (action.action == "rotate") "Get a new address?" else "Turn off email in?",
            body = if (action.action == "rotate") "Your current address will stop working straight away."
                else "Emails sent to your address will be ignored until you turn it back on.",
            confirmLabel = if (action.action == "rotate") "Get a new address" else "Turn off",
            onConfirm = { addressAction(action) },
            onDismiss = { confirm = null; write.clear() },
            destructive = action.action == "disable",
            busy = busy,
            error = write.error,
        )
    }
}
