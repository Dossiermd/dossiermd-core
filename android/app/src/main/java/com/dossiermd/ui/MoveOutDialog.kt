package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.text.input.KeyboardType
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MoveOutRequest
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.FormDialog
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

// ↔ web MoveOutDialog.tsx / iOS Screens/MoveOutDialog.swift.
internal const val BRIDGE_REQUEST_LABEL = "Send a connection request"
internal const val BRIDGE_REQUEST_HINT = "The other family must accept the request and confirm the person before sharing starts."
internal const val BRIDGE_REQUEST_SENT = "Connection request sent. Sharing starts after both confirmations."
internal fun bridgeRequestMessage(connectionId: String?): String? = connectionId?.let { BRIDGE_REQUEST_SENT }
// Moving out needs the password (+ code) like leave. ↔ web MoveOutDialog / iOS MoveOutDialog.
internal const val MOVE_OUT_REAUTH_HINT = "Confirm it's you. Your new family gets its own recovery phrase."

/** The move-out's failure copy; null for a cancellation, which shows nothing. A deadline is not
 *  a disposal: the move-out may have committed, so it reads as unconfirmed rather than failed.
 *  TWIN: iOS Screens/MoveOutDialog.swift moveOutFailureMessage (iOS sets no deadline here). */
internal fun moveOutFailureMessage(error: Throwable): String? {
    if (error is kotlinx.coroutines.TimeoutCancellationException) return UNCONFIRMED_WRITE_MESSAGE
    if (error is kotlinx.coroutines.CancellationException) return null
    val http = error as? retrofit2.HttpException
    return reauthRefusalMessage(error) ?: when (http?.code()) {
        403 -> "You don't have permission to move this person out."
        400, 409 -> personDepartureMessage(http.response()?.errorBody()?.string().orEmpty())
            ?: "This person can't be moved out."
        else -> "Couldn't move out — please try again."
    }
}

/**
 * Move a login member out to their own personal family — a rare, heavy account action
 * (parity with the web move-out twin). Explains the effect, offers a "keep families
 * connected" toggle (default on), then reveals the NEW family's one-time recovery phrase
 * ONCE through the canonical recovery-result screen.
 */
@Composable
fun MoveOutDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    memberName: String,
    onDismiss: () -> Unit,
    onMovedOut: () -> Unit,
    me: com.dossiermd.data.Me? = null,
    movingSelf: Boolean = false,
) {
    val scope = rememberCoroutineScope()
    var keepConnected by remember { mutableStateOf(true) }
    var stays by remember { mutableStateOf("full_copy") }
    var bridgeMessage by remember { mutableStateOf<String?>(null) }
    var phrase by rememberUntilLock<String?> { null }
    var moved by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var password by rememberUntilLock { "" }
    var totpCode by rememberUntilLock { "" }
    val owner = rememberSigninCodeState(repo, familyId)
    val totpStatus by load(Unit) { repo.api.twofaStatus() }
    val totpEnabled = totpStatus?.getOrNull()?.enabled == true
    val reauth = rememberReauthPasskey(repo.api, me = me, twoFactorEnabled = totpStatus?.getOrNull()?.enabled)

    phrase?.let {
        RecoveryPhraseResultDialog(
            phrase = it,
            title = "Save their recovery phrase",
            intro = "Give these words to $memberName and have them write the phrase down in order. " +
                "It is their last-resort key and won't be shown again." +
                (bridgeMessage?.let { "\n\n$it" } ?: ""),
            onAcknowledged = {
                onMovedOut()
                onDismiss()
            },
        )
        return
    }
    // The app locked while the phrase was up: it is shown once, so all that is left is to finish.
    if (moved) {
        LaunchedEffect(Unit) { onMovedOut(); onDismiss() }
        return
    }

    FormDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        confirmButton = {
            TextButton(
                enabled = !busy && !owner.busy && password.isNotBlank() && (!totpEnabled || totpCode.isNotBlank()),
                onClick = {
                    if (busy) return@TextButton
                    busy = true
                    scope.launch {
                        error = null
                        val result = runCatching {
                            reauth.send(familyId) { passkey -> owner.attempt { proof ->
                                repo.moveOutMember(familyId, memberId, MoveOutRequest(
                                    create_connection = keepConnected, retention = stays,
                                    password = password, totp_code = totpCode.trim().ifBlank { null },
                                    preauth_nonce = proof?.nonce, attempt_grant = proof?.grant,
                                    passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion,
                                ))
                            } }
                        }
                        busy = false
                        result.onSuccess {
                            bridgeMessage = bridgeRequestMessage(it.connection_id)
                            phrase = it.recovery_phrase
                            moved = true
                        }
                            .onFailure { if (isActive) moveOutFailureMessage(it)?.let { message -> error = message } }
                    }
                },
            ) { Text(if (busy) "Working…" else "Move out") }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, enabled = !busy) { Text("Cancel") }
        },
        title = { Text("Move out to own family") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                MutedText(
                    "This gives $memberName their own personal family, seeded with a copy of " +
                        "their health data, and detaches their login from this family. Choose " +
                        "what stays in this family.",
                )
                StaysChooser(stays, { stays = it }, options = RETENTION_OPTIONS.map { it.value to it.label }, enabled = !busy,
                    hints = RETENTION_OPTIONS.associate { it.value to it.hint })
                MutedText("Their journal always moves with them and stays private to them — this family can't open it afterwards.")
                if (stays != "full_copy") {
                    MutedText("Medical data recorded here will be removed from this family — their copy moves with them.")
                }
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(BRIDGE_REQUEST_LABEL, style = MaterialTheme.typography.bodyMedium)
                    Switch(checked = keepConnected, onCheckedChange = { keepConnected = it }, enabled = !busy)
                }
                MutedText(
                    BRIDGE_REQUEST_HINT,
                )
                // Moving yourself out links you to the family you leave; moving someone else, to their new one.
                if (keepConnected) {
                    ConnectionScopeNotice(
                        ConnectionScopeStage.LINK,
                        if (movingSelf) me?.units?.find { it.id == familyId }?.name else "their new family",
                    )
                }
                MutedText(MOVE_OUT_REAUTH_HINT)
                DossierTextField(value = password, onChange = { password = it }, label = "Your password", enabled = !busy, password = true)
                if (totpEnabled) DossierTextField(value = totpCode, onChange = { totpCode = it }, label = "Authentication code",
                    enabled = !busy, keyboardType = KeyboardType.NumberPassword)
                ReauthPasskeyNote(reauth)
                SigninCodeEntry(repo, owner, enabled = !busy, showFactor = false)
                error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                }
            }
        },
    )
}
