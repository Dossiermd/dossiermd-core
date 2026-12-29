package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.CloseAccountRequest
import com.dossiermd.data.ClosePreviewOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SharedFamilyChoice
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError

/** Membership identity ignores names, counts and ordering, as in web SettingsPage.closeMembership. */
private fun closeMembership(preview: ClosePreviewOut): Any =
    preview.erase.map { it.family_id }.toSet() to preview.shared.associate {
        it.family_id to Triple(it.is_last_owner, it.left_without_owner, it.candidates.map { candidate -> candidate.user_id }.toSet())
    }

/** Preview and explicit per-family choices, then the canonical irreversible confirmation gate.
 * TWIN: web SettingsPage.AccountActions ↔ iOS AccountDialogs.CloseAccountDialog. */
@Composable
internal fun CloseAccountDialog(repo: DossierMDRepository, onDismiss: () -> Unit, onClosed: () -> Unit, me: com.dossiermd.data.Me? = null) {
    val owner = rememberSigninCodeState(repo)
    val dismissOwner: () -> Unit = { owner.clear(); onDismiss() }
    val write = rememberFormWrite(repo)
    var previewRefresh by remember { mutableStateOf(0) }
    val preview by load(previewRefresh) { repo.api.closeAccountPreview() }
    var selectedMode by remember { mutableStateOf<String?>(null) }
    var choices by remember { mutableStateOf<Map<String, SharedFamilyChoice>>(emptyMap()) }
    var retrySeconds by remember { mutableStateOf(0L) }
    LaunchedEffect(retrySeconds) { if (retrySeconds > 0) { kotlinx.coroutines.delay(retrySeconds * 1000); retrySeconds = 0 } }
    var password by rememberUntilLock { "" }
    var totpCode by rememberUntilLock { "" }
    // Memory only. An unknown result re-sends this exact payload, never rebuilt from a fresh preview.
    // It holds the password, so after a lock the person confirms again.
    var submitted by rememberUntilLock<CloseAccountRequest?> { null }
    var submittedMembership by remember { mutableStateOf<Any?>(null) }
    var reviewError by remember { mutableStateOf<String?>(null) }
    val loaded = preview?.getOrNull()
    val sharedChoices = loaded?.shared.orEmpty().map { family ->
        (choices[family.family_id] ?: SharedFamilyChoice(family.family_id, "everything"))
            .let { if (family.is_last_owner) it else it.copy(new_owner_user_id = null) }
            .copy(accept_no_owner = family.left_without_owner)
    }
    val needsPassword = true // Every closure requires current credentials.
    val missingOwner = loaded?.shared.orEmpty().zip(sharedChoices).any { (family, choice) ->
        family.is_last_owner && family.candidates.none { it.user_id == choice.new_owner_user_id }
    }
    var factorRefresh by remember { mutableStateOf(0) }
    val factorInFlight = remember { mutableStateOf(true) }
    val totpStatus by load(factorRefresh, inFlight = factorInFlight) { repo.api.twofaStatus() }
    val reauth = rememberReauthPasskey(repo.api, me = me, twoFactorEnabled = totpStatus?.getOrNull()?.enabled)
    val totpEnabled = totpStatus?.getOrNull()?.enabled == true
    val ambiguous = submitted != null && !write.busy && write.error != null
    LaunchedEffect(loaded, ambiguous) {
        if (ambiguous && loaded != null && closeMembership(loaded) != submittedMembership) {
            submitted = null
            selectedMode = null
            reviewError = "Your family memberships changed. Review the updated choices and confirm again."
            write.clear()
        }
    }

    fun close(mode: String) {
        if (write.busy || owner.busy || (retrySeconds > 0 && !owner.ready)) return
        val request = submitted ?: run {
            if (loaded == null || preview?.isFailure == true || missingOwner || factorInFlight.value || totpStatus?.isSuccess != true || password.isBlank() || (totpEnabled && totpCode.isBlank())) return
            CloseAccountRequest(
                shared_data = mode,
                password = password,
                totp_code = totpCode.trim().ifBlank { null },
                shared_families = sharedChoices.toList(),
            ).also { submitted = it; submittedMembership = closeMembership(loaded) }
        }
        reviewError = null
        write.run("We couldn't confirm whether your account closed.", {
            try {
                // Security review: a passkey-only account confirms with its passkey too. The ceremony
                // is begun under any family of the caller; the assertion is account-level.
                val ceremonyFamily = loaded?.erase?.firstOrNull()?.family_id ?: loaded?.shared?.firstOrNull()?.family_id
                val response = reauth.send(ceremonyFamily) { passkey -> owner.attempt { proof -> repo.api.closeAccount(request.copy(preauth_nonce = proof?.nonce, attempt_grant = proof?.grant,
                    passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion)) } }
                check(response.closed) { "We couldn't confirm whether your account closed." }
            } catch (e: retrofit2.HttpException) {
                if (com.dossiermd.data.offline.OfflinePolicy.isApiRejection(e, statusCodes = (400..499).toSet())) {
                    submitted = null
                    val factorMessage = reauthFactorMessage(e)
                    val passkeyRequired = isPasskeyRequired(e) // read before httpDetail consumes the body
                    retrySeconds = e.response()?.headers()?.get("Retry-After")?.toLongOrNull()?.coerceAtLeast(0) ?: 0
                    val detail = httpDetail(e).orEmpty()
                    // passkey_required keeps what was typed: the next Close adds the passkey to it.
                    if (!passkeyRequired && (e.code() in setOf(400, 403) || detail.contains("reauth"))) { password = ""; totpCode = ""; factorRefresh++ }
                    val message = when {
                        passkeyRequired -> PASSKEY_REQUIRED
                        e.code() == 400 && detail.contains("password_required") -> {
                            "Enter your password to close your account, even when your family keeps its data."
                        }
                        e.code() in setOf(400, 403) && detail.contains("password", ignoreCase = true) -> "That password didn't match."
                        factorMessage != null -> factorMessage
                        e.code() == 429 -> "Too many security checks. Try again later."
                        e.code() == 409 && (detail.contains("reauth_changed") || detail.contains("reauthentication_required")) -> { factorRefresh++; "Your sign-in settings changed. Enter your password and code again." }
                        e.code() == 409 || e.code() == 422 -> {
                            selectedMode = null
                            previewRefresh++
                            if (detail.contains("new_owner_required")) "Choose a new owner for each family where you are the last owner."
                            else if (detail.contains("no_owner_left")) ErasureCopy.NO_OWNER_LEFT
                            else if (detail.contains("membership_changed")) "Your family memberships changed. Review the updated choices and confirm again."
                            else detail.ifBlank { "Review your choices and confirm again." }
                        }
                        else -> detail.ifBlank { "Couldn't close your account. Try again." }
                    }
                    throw IllegalStateException(message)
                }
                throw e
            }
        }, { submitted = null; password = ""; totpCode = ""; dismissOwner(); onClosed() }, reauth.writeDeadlineMs)
    }
    val mode = selectedMode
    if (mode != null) {
        ConfirmDialog(
            title = "Close your account?",
            body = "You won't be able to sign in again. Families only you can sign into will be deleted. " +
                "Your choices decide what stays in shared families, and " +
                (if (mode == "keep") "relatives keep the family history you shared with them." else "relatives lose access to everything you shared with them."),
            confirmLabel = "Close account",
            destructive = true,
            typeToConfirm = "CLOSE",
            confirmEnabled = !owner.busy && (owner.ready || retrySeconds == 0L) && (submitted != null || (loaded != null && preview?.isSuccess == true && !factorInFlight.value && totpStatus?.isSuccess == true && !missingOwner && (!needsPassword ||
                (password.isNotBlank() && (!totpEnabled || totpCode.isNotBlank()))))),
            busy = write.busy,
            error = if (ambiguous) {
                "We couldn't confirm whether your account closed. Your choice was: " +
                    (if (mode == "keep") "leave shared copies in place." else "revoke everything you shared.") +
                    " You can try the same choice again. If you can no longer sign in, account closure may already have completed."
            } else write.error,
            extraContent = {
                ClosureCredentials(password, { password = it }, totpCode, { totpCode = it },
                    if (factorInFlight.value) null else totpStatus, !write.busy && !ambiguous, { factorRefresh++ })
                ReauthPasskeyNote(reauth)
                SigninCodeEntry(repo, owner, enabled = !write.busy, showFactor = false)
            },
            onConfirm = { close(mode) },
            onDismiss = { if (!write.busy) dismissOwner() },
        )
        return
    }
    FormDialog(
        onDismissRequest = { if (!write.busy) dismissOwner() },
        title = { Text("Close your account?") },
        confirmButton = {},
        dismissButton = { TextButton(onClick = dismissOwner, enabled = !write.busy) { Text("Cancel") } },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                Text("You won't be able to sign in again. Families only you can sign into will be deleted. " +
                    "Choose what stays in shared families and what happens to copies you shared with relatives.")
                when {
                    preview?.isFailure == true -> {
                        MutedText("Couldn't preview account closure.")
                        TextButton(onClick = { previewRefresh++ }) { Text("Retry") }
                    }
                    loaded == null -> CircularProgressIndicator()
                    else -> {
                        if (loaded.erase.isNotEmpty()) {
                            Text("Families to be deleted")
                            loaded.erase.forEach { family ->
                                Text(family.name)
                                MutedText("${family.members} ${if (family.members == 1) "person" else "people"} · " +
                                    "${family.records} ${if (family.records == 1) "record" else "records"} · " +
                                    "${family.documents} ${if (family.documents == 1) "document" else "documents"}")
                            }
                        }
                        loaded.shared.zip(sharedChoices).forEach { (family, choice) ->
                            Text(family.name)
                            StaysChooser(choice.stays, { stays -> choices = choices + (family.family_id to choice.copy(stays = stays)) }, enabled = !write.busy)
                            if (family.left_without_owner) Text(noOwnerWarning(family.name))
                            if (family.is_last_owner) {
                                NewOwnerPicker(family.candidates, choice.new_owner_user_id, enabled = !write.busy) { owner ->
                                    choices = choices + (family.family_id to choice.copy(new_owner_user_id = owner))
                                }
                            }
                        }
                        ClosureCredentials(password, { password = it }, totpCode, { totpCode = it },
                            if (factorInFlight.value) null else totpStatus, !write.busy, { factorRefresh++ })
                        ReauthPasskeyNote(reauth)
                        SigninCodeEntry(repo, owner, enabled = !write.busy, showFactor = false)
                        MutedText(ErasureCopy.NOT_REACHED)
                        listOf("keep" to "Leave shared copies in place", "revoke" to "Revoke everything I shared").forEach { (value, label) ->
                            // A pill clips wrapped multi-line content at large font scales.
                            OutlinedButton(onClick = { write.clear(); reviewError = null; selectedMode = value },
                                enabled = !write.busy && !missingOwner, modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(12.dp)) {
                                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                    Text(label, color = if (value == "revoke") MaterialTheme.colorScheme.error else LocalContentColor.current)
                                    Text(if (value == "keep") "Copies shared from families used by other logins stay. Shares from families only you used are removed." else "Relatives lose access to what you shared.",
                                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            }
                        }
                    }
                }
                (reviewError ?: write.error)?.let { WriteError(it) }
            }
        },
    )
}


// TWIN: web AccountActions ↔ iOS CloseAccountDialog.credentials.
@Composable
private fun ClosureCredentials(password: String, onPassword: (String) -> Unit, code: String, onCode: (String) -> Unit,
                               status: Result<com.dossiermd.data.TwoFAStatus>?, enabled: Boolean, retry: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        MutedText("Enter your password to close your account, even when your family keeps its data.")
        DossierTextField(value = password, onChange = onPassword, label = "Your password", enabled = enabled, password = true)
        when {
            status == null -> MutedText("Checking two-factor authentication…")
            status.isFailure -> { MutedText("Couldn't check two-factor authentication. Try again."); TextButton(onClick = retry) { Text("Try again") } }
            status.getOrNull()?.enabled == true -> {
                DossierTextField(value = code, onChange = onCode, label = "Authentication code", enabled = enabled)
                MutedText("Use an authenticator code or an unused recovery code.")
            }
        }
    }
}
