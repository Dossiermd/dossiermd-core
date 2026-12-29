package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FamilyKeyBlock
import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.FamilyKeyChangeOut
import com.dossiermd.data.Session
import com.dossiermd.data.VaultUnlockPrompt
import com.dossiermd.security.OpaqueAccount
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private fun offersKeyChange(session: Session) =
    session.role == "owner" && session.operatorFlag(FamilyKeyChange.FLAG)

/** The family's attempt, read again while one is waiting or running. A failed read keeps the last answer. */
@Composable
private fun keyChangeState(repo: DossierMDRepository, familyId: String, refresh: Any?): State<FamilyKeyChangeOut?> =
    produceState<FamilyKeyChangeOut?>(null, familyId, refresh, OfflineState.recoveryVersion) {
        while (true) {
            // Read-safe: without an answer the button stays off, and nothing claims "no change".
            boundedRead { repo.api.familyKeyChange(familyId) }.onSuccess { value = it }
            if (value?.attempt?.status !in WORKING) return@produceState
            delay(FamilyKeyChange.POLL_MS)
        }
    }

private val WORKING = setOf("pending", "running")

@Composable
internal fun Announced(text: String) = Text(
    text,
    style = MaterialTheme.typography.bodyMedium,
    fontWeight = FontWeight.Medium,
    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
)

/** One strip under the header with its one action, like [UpdateRequiredOfflineBanner]. */
@Composable
private fun KeyBanner(text: String, action: String, tag: String, onClick: () -> Unit) {
    Surface(color = toneTint(Tone.OCHRE), modifier = Modifier.testTag(tag)) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                text,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.weight(1f).semantics { liveRegion = LiveRegionMode.Polite },
            )
            TextButton(onClick = onClick) { Text(action) }
        }
    }
}

/** On every screen: the keys changed and only the password opens the new ones, or this phone's new
 *  recovery phrase waits to be saved. TWIN: web `FamilyKeyChangeBanner` ↔ iOS `FamilyKeyBanners`. */
@Composable
internal fun FamilyKeyBanners(repo: DossierMDRepository, session: Session, onSecurity: Boolean, openSecurity: () -> Unit) {
    VaultUnlockPrompt.familyId?.let { family ->
        // A family that waits, or whose copy didn't open, has its own page (FamilyKeyGate.kt).
        if (VaultUnlockPrompt.blockOf(family) == null) {
            KeyBanner(KeyChangeCopy.PROMPT_BANNER, KeyChangeCopy.PROMPT_BANNER_ACTION, "keys.prompt.banner", VaultUnlockPrompt::show)
        }
        if (VaultUnlockPrompt.open) VaultUnlockDialog(repo, session.me.email)
    }
    if (FamilyKeyChange.pending?.done == true && !onSecurity) {
        KeyBanner(KeyChangeCopy.PHRASE_READY, KeyChangeCopy.OFFER_ACTION, "keys.phrase.banner", openSecurity)
    }
}

/** The password opens the family's new keys on this phone. The session, the offline copy and the
 *  entries waiting to be sent all stay, whatever the outcome. TWIN: iOS `VaultUnlockSheet`. */
@Composable
internal fun VaultUnlockDialog(repo: DossierMDRepository, email: String) {
    val familyId = VaultUnlockPrompt.familyId ?: return
    val scope = rememberCoroutineScope()
    var password by rememberUntilLock { "" }
    var secretKey by rememberUntilLock { "" }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    // Read-safe: until this answers the field shows anyway, optional.
    val vaultKeys by load(familyId) { repo.api.vaultKeys() }
    val hasSecretKey = vaultKeys?.getOrNull()?.has_secret_key
    fun submit() {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                val opened = repo.unlockVaultInPlace(familyId, email, password, secretKey.trim().ifBlank { null })
                if (!opened) error = when (VaultUnlockPrompt.blockOf(familyId)) {
                    FamilyKeyBlock.UNREADABLE -> FamilyKeyGateCopy.UNREADABLE_TITLE
                    FamilyKeyBlock.WAITING -> FamilyKeyGateCopy.WAITING_STILL
                    null -> KeyChangeCopy.PROMPT_NO_COPY
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                error = vaultUnlockFailure(e)
            } finally {
                busy = false
            }
        }
    }
    FormDialog(
        onDismissRequest = { if (!busy) VaultUnlockPrompt.later() },
        modifier = Modifier.testTag("keys.prompt"),
        title = { Text(KeyChangeCopy.PROMPT_TITLE) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                MutedText(KeyChangeCopy.PROMPT_BODY)
                DossierTextField(password, label = KeyChangeCopy.PROMPT_PASSWORD, onChange = { password = it }, password = true, enabled = !busy)
                if (hasSecretKey != false) {
                    DossierTextField(secretKey, label = KeyChangeCopy.PROMPT_SECRET_KEY, onChange = { secretKey = it }, enabled = !busy)
                }
                error?.let { WriteError(it) }
            }
        },
        confirmButton = {
            TextButton(
                enabled = !busy && password.isNotEmpty() && (hasSecretKey != true || secretKey.isNotBlank()),
                onClick = ::submit,
            ) { Text(KeyChangeCopy.PROMPT_ACTION) }
        },
        dismissButton = {
            TextButton(enabled = !busy, onClick = VaultUnlockPrompt::later) { Text(KeyChangeCopy.PROMPT_LATER) }
        },
    )
}

internal fun vaultUnlockFailure(error: Throwable): String = when (error) {
    is OpaqueAccount.WrongPasswordException -> KeyChangeCopy.PROMPT_WRONG
    is retrofit2.HttpException, is java.io.IOException ->
        authRetryMessage(error) ?: friendlyWriteError(error, KeyChangeCopy.PROMPT_FAILED)
    is com.dossiermd.security.VaultCustody.ServerKeyPinMismatchException -> error.message ?: KeyChangeCopy.PROMPT_FAILED
    else -> KeyChangeCopy.PROMPT_FAILED
}

/** Beside the family's logins: somebody who held the keys has left. */
@Composable
internal fun FamilyKeyChangeOffer(repo: DossierMDRepository, session: Session, refresh: Any?, onOpenSecurity: () -> Unit) {
    if (!offersKeyChange(session)) return
    val state by keyChangeState(repo, session.activeFamilyId, refresh)
    if (state?.recommended != true) return
    Announced(KeyChangeCopy.RECOMMENDED)
    TextButton(onClick = onOpenSecurity) { Text(KeyChangeCopy.OFFER_ACTION) }
}

/** An owner changes the family's keys ([FamilyKeyChange]), usually after somebody left.
 *  TWIN: web components/FamilyKeyChangeCard.tsx ↔ iOS UI/FamilyKeyChangeCard.swift. */
@Composable
internal fun FamilyKeyChangeCard(repo: DossierMDRepository, session: Session, offline: Boolean, onPhraseSaved: () -> Unit = {}) {
    val familyId = session.activeFamilyId
    val pending = FamilyKeyChange.pending
    val mine = pending?.takeIf { it.familyId == familyId }
    // Before anything about THIS family: the only copy of the other one's phrase is on this phone.
    if (pending != null && mine == null) {
        SectionCard(KeyChangeCopy.TITLE) {
            val name = session.me.units.firstOrNull { it.id == pending.familyId }?.name ?: "another family"
            Announced("The keys of $name are being changed. Switch back to it for its new recovery phrase.")
        }
        return
    }
    val on = offersKeyChange(session)
    if (!on && mine == null) return

    val vaultKeys by load(familyId) { repo.api.vaultKeys() }
    // Read-safe: without this answer the card is not offered at all.
    val keys = vaultKeys?.getOrNull()
    // Only a family whose keys live on its members' devices can change them here.
    if (mine == null && keys?.family_keys.orEmpty().none { it.family_id == familyId }) return

    var asked by remember { mutableStateOf(0) }
    val ended = FamilyKeyChange.ended?.takeIf { it.familyId == familyId }
    val state by keyChangeState(repo, familyId, listOf(asked, pending?.attemptId, pending?.done, ended))
    val attempt = state?.attempt
    val working = attempt?.status in WORKING || (mine != null && !mine.done)
    var open by remember(familyId) { mutableStateOf(false) }

    SectionCard(KeyChangeCopy.TITLE) {
        if (working) {
            Announced(if (mine != null) KeyChangeCopy.RUNNING else KeyChangeCopy.RUNNING_ELSEWHERE)
        } else {
            MutedText(KeyChangeCopy.INTRO)
            if (state?.recommended == true) Announced(KeyChangeCopy.RECOMMENDED)
            if (attempt?.status == "done") MutedText("${KeyChangeCopy.DONE} ${KeyChangeCopy.DONE_ELSEWHERE}")
            KeyChangeCopy.unreadable(attempt)?.let { Announced(it) }
            (ended?.message ?: attempt?.takeIf { it.status == "failed" }?.let { KeyChangeCopy.failure(it.error) })?.let { WriteError(it) }
            if (offline) MutedText("Connect to the internet to change the keys.")
            OutlinedButton(
                onClick = { open = true },
                enabled = !offline && state != null && pending == null,
                modifier = Modifier.fillMaxWidth().testTag("keys.change"),
            ) { Text(KeyChangeCopy.START) }
        }
    }
    if (open) {
        FamilyKeyChangeDialog(repo, session) {
            open = false
            asked++
        }
    }
    if (mine?.done == true) {
        RecoveryPhraseResultDialog(mine.recoveryPhrase, KeyChangeCopy.DONE, onAcknowledged = { FamilyKeyChange.forget(); onPhraseSaved() }, note = KeyChangeCopy.unreadable(attempt))
    }
}

@Composable
private fun FamilyKeyChangeDialog(repo: DossierMDRepository, session: Session, onClose: () -> Unit) {
    val scope = rememberCoroutineScope()
    val familyId = session.activeFamilyId
    // Read-safe: an unknown status asks for a passkey only once the server does (`reauth.learn`).
    val twofa by load(familyId) { repo.api.twofaStatus() }
    // Read-safe: until this answers the field shows anyway, optional.
    val vaultKeys by load(familyId) { repo.api.vaultKeys() }
    val hasSecretKey = vaultKeys?.getOrNull()?.has_secret_key
    val totpEnabled = twofa?.getOrNull()?.enabled == true
    val reauth = rememberReauthPasskey(repo.api, me = session.me, twoFactorEnabled = twofa?.getOrNull()?.enabled)
    var password by rememberUntilLock { "" }
    var secretKey by rememberUntilLock { "" }
    var code by rememberUntilLock { "" }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    // The answer may arrive after a rotation has replaced this dialog's coroutine.
    val sent = FamilyKeyChange.pending != null
    LaunchedEffect(sent) { if (sent && !busy) onClose() }

    FormDialog(
        onDismissRequest = { if (!busy) onClose() },
        modifier = Modifier.testTag("keys.change.dialog"),
        title = { Text(KeyChangeCopy.CONFIRM_TITLE) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(KeyChangeCopy.CONFIRM_BODY)
                Text(KeyChangeCopy.EFFECTS_HEADING, fontWeight = FontWeight.Medium)
                KeyChangeCopy.EFFECTS.forEach { MutedText("• $it") }
                DossierTextField(password, label = "Current password", onChange = { password = it }, password = true, enabled = !busy)
                if (hasSecretKey != false) {
                    DossierTextField(
                        secretKey, label = "Current Secret Key", onChange = { secretKey = it },
                        placeholder = "DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX", enabled = !busy,
                    )
                }
                SecondFactorFields(totpEnabled, code, { code = it }, reauth, !busy)
                error?.let { WriteError(it) }
                if (busy) Announced(KeyChangeCopy.PREPARING)
            }
        },
        confirmButton = {
            TextButton(
                enabled = !busy && password.isNotEmpty() && (!totpEnabled || code.isNotBlank()) &&
                    (hasSecretKey != true || secretKey.isNotBlank()),
                onClick = {
                    if (busy) return@TextButton
                    busy = true
                    error = null
                    scope.launch {
                        try {
                            repo.requestFamilyKeyChange(
                                familyId, session.me.email, password, secretKey.trim().ifBlank { null },
                            ) { reauth.secondFactor(familyId, code) }
                            onClose()
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (_: FamilyKeyChange.OldKeysException) {
                            onClose()
                            VaultUnlockPrompt.show()
                        } catch (e: Exception) {
                            reauth.learn(e)
                            error = keyChangeRequestFailure(e)
                        } finally {
                            busy = false
                        }
                    }
                },
            ) { Text(KeyChangeCopy.START) }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = onClose) { Text("Cancel") } },
    )
}

internal fun keyChangeRequestFailure(error: Throwable): String = when (error) {
    is OpaqueAccount.WrongPasswordException -> "That password didn't match."
    is OpaqueAccount.Refusal -> error.message ?: KeyChangeCopy.NOT_PREPARED
    else -> reauthRefusalMessage(error) ?: authRetryMessage(error) ?: friendlyWriteError(error, KeyChangeCopy.NOT_PREPARED)
}
