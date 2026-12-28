package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.launch

// TWIN: ios/DossierMD/Screens/SecurityScreen.swift (REISSUE_UNCONFIRMED_NOTICE, reissueUnconfirmed,
// reissueFailureMessage) and web components/SecurityCards.tsx RecoveryPhraseCard — same strings.

/** Said while a unit's reissue outcome is unknown. The server voids the old
 *  phrase and commits BEFORE it answers with the only copy of the new one, so when the answer is
 *  lost the old phrase may already be dead — "check your password" there sent the user away still
 *  trusting it. */
internal const val REISSUE_UNCONFIRMED_NOTICE =
    "We couldn't confirm the reissue. Your previous recovery phrase may no longer work — " +
        "verify it with \u201CCheck your recovery phrase\u201D on the Security page. If it doesn't " +
        "work, reissue again to get a new one."

/** The units whose reissue answer was lost, after an attempt for [familyId] ended ([failure] null =
 *  a new phrase was shown). Sticky until a reissue for that unit lands: a later refusal (a mistyped
 *  password, a 429) is only the RETRY being refused and says nothing about the lost attempt. */
internal fun reissueUnconfirmed(units: Set<String>, familyId: String, failure: Throwable?): Set<String> = when {
    failure == null -> units - familyId
    failure is ReauthPasskeyRefusal -> units // the passkey prompt failed; nothing was sent
    outcomeUnknown(failure) -> units + familyId
    else -> units
}

/** What a failed reissue attempt says under the password: only DossierMD's own refusal, which
 *  changed nothing. A lost answer is [REISSUE_UNCONFIRMED_NOTICE]'s to say (null here). */
internal fun reissueFailureMessage(e: Throwable): String? = when {
    authRetryMessage(e) != null -> authRetryMessage(e)
    securityHoldMessage(e) != null -> securityHoldMessage(e)
    e is ReauthPasskeyRefusal -> e.message
    reauthFactorMessage(e) != null -> reauthFactorMessage(e)
    outcomeUnknown(e) -> null
    (e as? retrofit2.HttpException)?.code() == 429 -> "Too many attempts — please wait a moment and try again."
    else -> "Couldn't reissue — check your password."
}

/**
 * Reissue the unit's recovery phrase: re-auth with the current login password, then show the
 * fresh 24-word phrase ONCE (it can't be shown again) — same framing as registration. Twin of
 * the web Security page's reissue surface.
 *
 * [unconfirmed] is the Security screen's lost-reissue set ([reissueUnconfirmed]), held there so
 * the warning outlives this dialog; [onUnconfirmedChange] updates it. SecurityScreen passes both.
 */
@Composable
internal fun ReissueRecoveryDialog(
    repo: DossierMDRepository,
    familyId: String,
    unconfirmed: Set<String> = emptySet(),
    onUnconfirmedChange: (Set<String>) -> Unit = {},
    me: com.dossiermd.data.Me? = null,
    onReissued: () -> Unit = {},
    onDismiss: () -> Unit,
) {
    val owner = rememberSigninCodeState(repo, familyId)
    // Only an enrolled account can be passkey-only, so only it asks for the 2FA status (as web).
    val enrolled = me?.mfa_enrolled == true && !me.is_demo
    val twofa by load(enrolled) { if (enrolled) repo.api.twofaStatus() else null }
    val reauth = rememberReauthPasskey(repo.api, me = me, twoFactorEnabled = twofa?.getOrNull()?.enabled)
    val dismissOwner: () -> Unit = { owner.clear(); onDismiss() }
    val retries = rememberAuthRetryState(listOf(formEpoch(repo), familyId))
    val retryNow = authRetryNow()
    val scope = rememberCoroutineScope()
    var password by rememberUntilLock { "" }
    var phrase by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }

    phrase?.let {
        RecoveryPhraseResultDialog(
            phrase = it,
            title = "Save your recovery phrase",
            onAcknowledged = { dismissOwner(); onReissued() },
        )
        return
    }

    FormDialog(
        onDismissRequest = { if (!busy) dismissOwner() },
        confirmButton = {
            TextButton(
                enabled = password.isNotBlank() && !busy && !owner.busy && (owner.ready || retries.canRetry("reissue", retryNow)),
                onClick = {
                    if (busy || owner.busy || (!owner.ready && !retries.canRetry("reissue"))) return@TextButton
                    busy = true
                    scope.launch {
                        error = null
                        val failure = try {
                            phrase = reauth.send(familyId) { passkey -> owner.attempt { proof -> repo.api.reissueRecoveryPhrase(familyId, com.dossiermd.data.RecoveryReissueRequest(password, proof?.nonce, proof?.grant, owner.factor.ifBlank { null },
                                passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion)).recovery_phrase } }
                            retries.clear("reissue")
                            password = ""
                            null
                        } catch (e: kotlinx.coroutines.CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            retries.record("reissue", e)
                            e
                        }
                        busy = false
                        onUnconfirmedChange(reissueUnconfirmed(unconfirmed, familyId, failure))
                        error = failure?.let(::reissueFailureMessage)
                    }
                },
            ) { Text(if (busy) "Working…" else retries.label("reissue", "Reissue", retryNow)) }
        },
        dismissButton = {
            TextButton(enabled = !busy, onClick = dismissOwner) { Text("Cancel") }
        },
        title = { Text("Reissue recovery phrase") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                MutedText(
                    "This replaces your recovery phrase. The current one stops working " +
                        "immediately. Confirm your password to continue.",
                )
                // The one shared field style — see `design/TextField.kt`.
                com.dossiermd.ui.design.DossierTextField(
                    value = password,
                    label = "Current password",
                    onChange = { password = it },
                    password = true,
                )
                ReauthPasskeyNote(reauth)
                SigninCodeEntry(repo, owner, enabled = !busy)
                // Beside, never replaced by, a later attempt's refusal.
                if (familyId in unconfirmed) {
                    Text(
                        REISSUE_UNCONFIRMED_NOTICE,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
                error?.let {
                    Text(retries.errorMessage(it, retryNow, "reissue"), color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                }
            }
        },
    )
}

/** Why to keep the phrase. TWIN: web `components/RecoveryReveal.tsx`: backups and new servers only
 *  concern someone who runs their own. */
internal fun recoveryPhraseIntro(wordCount: Int): String =
    "Write these $wordCount words down in order. If you forget your password and " +
        "have no other signed-in device, you need this phrase to reset it and keep your records." +
        if (ApiEnvironment.current.isManagedService) "" else " It also restores your data from a backup or onto a new server."

/**
 * Canonical shown-once recovery result. It deliberately cannot be dismissed with Back or by
 * tapping outside: acknowledging the phrase is the only exit, matching the prior security guard.
 */
@Composable
internal fun RecoveryPhraseResultDialog(
    phrase: String,
    title: String,
    onAcknowledged: () -> Unit,
    intro: String? = null,
    note: String? = null,
) {
    val words = remember(phrase) { phrase.trim().split(Regex("\\s+")).filter { it.isNotBlank() } }
    Dialog(
        onDismissRequest = {},
        properties = DialogProperties(
            dismissOnBackPress = false,
            dismissOnClickOutside = false,
            usePlatformDefaultWidth = false,
        ),
    ) {
        Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            DossierScreen(
                footer = {
                    Column {
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        Button(
                            onClick = onAcknowledged,
                            modifier = Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 14.dp)
                                .heightIn(min = 48.dp),
                            shape = RoundedCornerShape(12.dp),
                        ) {
                            Text("I've written it down")
                        }
                    }
                },
                contentSpacing = 18.dp,
            ) {
                SectionLabel("Recovery phrase")
                Text(title, style = MaterialTheme.typography.displaySmall)
                Text(
                    intro ?: recoveryPhraseIntro(words.size),
                    style = MaterialTheme.typography.bodyLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                note?.let { Announced(it) }
                RecoveryPhraseWords(words)
                Surface(
                    modifier = Modifier.fillMaxWidth(),
                    color = toneTint(Tone.OCHRE),
                    shape = RoundedCornerShape(16.dp),
                ) {
                    Text(
                        "Write it on paper and keep it somewhere safe. A screenshot lives in your " +
                            "photo library, which is not somewhere safe.",
                        modifier = Modifier.padding(16.dp),
                        style = MaterialTheme.typography.bodyLarge,
                    )
                }
                ExpandSection("What is this, technically?") {
                    MutedText(
                        "Your recovery phrase protects an encrypted recovery copy of this family's key. " +
                            "You don't need to understand the cryptography to use it.",
                    )
                }
            }
        }
    }
}

/** The reusable word grid; screen-level shown-once results use [RecoveryPhraseResultDialog]. */
@Composable
internal fun RecoveryPhraseCard(phrase: String) {
    val words = remember(phrase) { phrase.trim().split(Regex("\\s+")).filter { it.isNotBlank() } }
    RecoveryPhraseWords(words)
}

/** Displays only the returned secret; never saves it, logs it or offers fictitious re-display. */
@Composable
private fun RecoveryPhraseWords(words: List<String>) {
    val columns = if (LocalDensity.current.fontScale >= 1.5f) 2 else 3
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Column(
            Modifier.fillMaxWidth().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            words.withIndex().toList().chunked(columns).forEach { row ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    row.forEach { word ->
                        Surface(
                            modifier = Modifier.weight(1f),
                            color = MaterialTheme.colorScheme.surfaceContainer,
                            shape = RoundedCornerShape(10.dp),
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 10.dp, vertical = 12.dp),
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                Text(
                                    "${word.index + 1}",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                Text(
                                    word.value,
                                    style = MaterialTheme.typography.bodyMedium,
                                    fontWeight = FontWeight.SemiBold,
                                )
                            }
                        }
                    }
                    repeat(columns - row.size) { Spacer(Modifier.weight(1f)) }
                }
            }
        }
    }
}
