package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.FamilyEraseRequest
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.widget.clearWidgets

internal fun deleteFamilyFailureMessage(error: Throwable, fallback: String): String =
    reauthFactorMessage(error) ?: friendlyWriteError(error, fallback)

/**
 * Whole-family erasure — owner-only, immediate and irreversible
 * (crypto-shred). Loads the destruction preview first (Tier-0 counts of what goes), then gates
 * the confirm behind password (+TOTP when 2FA is on) AND the shared [ConfirmDialog]
 * `typeToConfirm` gate. Twin: iOS `Screens/AccountDialogs.swift` `DeleteFamilyDialog`.
 *
 * Only reached from the "Delete this family" card, itself owner-only ([DataExportScreen]).
 */
@Composable
internal fun DeleteFamilyDialog(
    vm: MainViewModel,
    familyId: String,
    onDismiss: () -> Unit,
    onErased: () -> Unit,
    onAccepted: ((String) -> Unit)? = null,
) {
    val repo = vm.repo
    val owner = rememberSigninCodeState(repo, familyId)
    val dismissOwner: () -> Unit = { owner.clear(); onDismiss() }
    val context = LocalContext.current
    val write = rememberFormWrite(repo, failureMessage = ::deleteFamilyFailureMessage)
    var requestId by remember { mutableStateOf<String?>(null) }
    val acceptedRequestId = requestId
    if (acceptedRequestId != null) {
        ErasureStatusDialog(
            acceptedRequestId,
            pendingTitle = "This family is being deleted",
            completedTitle = "This family has been deleted",
            load = repo.api::erasureRequest,
            onDismiss = { completed -> if (completed) onErased() else dismissOwner() },
        )
        return
    }
    var previewRefresh by remember(familyId) { mutableStateOf(0) }
    val preview by load(listOf(familyId, previewRefresh)) { repo.api.familyErasePreview(familyId) }
    val totpStatus by load(familyId) { repo.api.twofaStatus() }
    val reauth = rememberReauthPasskey(repo.api, me = (vm.auth as? AuthState.LoggedIn)?.session?.me,
        twoFactorEnabled = totpStatus?.getOrNull()?.enabled)
    var password by rememberUntilLock { "" }
    var totpCode by rememberUntilLock { "" }

    val loaded = preview?.getOrNull()
    val totpEnabled = totpStatus?.getOrNull()?.enabled == true

    if (loaded == null) {
        AlertDialog(
            onDismissRequest = dismissOwner,
            confirmButton = {
                if (preview?.isFailure == true) {
                    TextButton(onClick = { previewRefresh++ }) { Text("Try again") }
                }
            },
            dismissButton = { TextButton(onClick = dismissOwner) { Text("Cancel") } },
            title = { Text("Delete this family?") },
            text = {
                if (preview?.isFailure == true) {
                    Text("Couldn't load what this would remove. Check your connection and try again.")
                } else {
                    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                        CircularProgressIndicator(Modifier.size(24.dp))
                    }
                }
            },
        )
        return
    }

    val body = buildString {
        append("This removes ${loaded.members} ${if (loaded.members == 1) "person" else "people"}, ")
        append("${loaded.records} records, ${loaded.documents} documents and every share link")
        if (loaded.shares_revoked > 0) append(" (${loaded.shares_revoked})")
        append(". ")
        val otherLogins = loaded.logins_affected - 1
        if (otherLogins > 0) {
            append("$otherLogins other login${if (otherLogins == 1) "" else "s"} will lose access. ")
        }
        append("It cannot be undone, and support cannot recover it.")
    }

    ConfirmDialog(
        title = "Delete this family's record?",
        body = body,
        confirmLabel = "Delete everything",
        destructive = true,
        typeToConfirm = "DELETE",
        confirmEnabled = password.isNotBlank() && !owner.busy,
        busy = write.busy,
        error = write.error,
        onDismiss = { if (!write.busy) dismissOwner() },
        extraContent = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText("Consider exporting your data first — Your data → Portable archive.")
                DossierTextField(
                    value = password,
                    onChange = { password = it },
                    label = "Password",
                    enabled = !write.busy,
                    password = true,
                    keyboardType = KeyboardType.Password,
                    contentType = androidx.compose.ui.autofill.ContentType.Password,
                )
                if (totpEnabled) {
                    DossierTextField(
                        value = totpCode,
                        onChange = { totpCode = it },
                        label = "Authenticator code",
                        enabled = !write.busy,
                        keyboardType = KeyboardType.NumberPassword,
                    )
                }
                ReauthPasskeyNote(reauth)
                SigninCodeEntry(repo, owner, enabled = !write.busy, showFactor = false)
            }
        },
        onConfirm = {
            write.run("Couldn't confirm whether this family was deleted.", {
                // Security review: a passkey-only account confirms with its passkey too.
                val response = try {
                    reauth.send(familyId) { passkey -> owner.attempt { proof -> repo.api.eraseFamily(
                        familyId,
                        FamilyEraseRequest(
                            password = password,
                            totp_code = totpCode.trim().ifBlank { null },
                            confirm = "DELETE",
                            preauth_nonce = proof?.nonce, attempt_grant = proof?.grant,
                            passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion,
                        ),
                    ) } }
                } catch (e: retrofit2.HttpException) {
                    reauthFactorMessage(e)?.let { throw IllegalStateException(it) }
                    throw e
                }
                // Retrofit accepts 202 as success (isSuccessful covers 2xx). Access is cut;
                // the worker finishes deletion, tracked by request_id.
                // Everything from here is best-effort
                // local cleanup that MUST run to completion even if the surrounding form-write
                // deadline fires mid-way (NonCancellable — the same idiom `endVaultSession`/the
                // duress teardown use). A hiccup here must never read as "did this actually
                // delete?": a retry would re-POST erase against a family the caller is no longer
                // a member of, which 404s by design (anti-enumeration/IDOR).
                kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                    // Publish BEFORE adoption disposes the old family's route and its form.
                    response.request_id?.let { onAccepted?.invoke(it) }
                    runCatching { repo.wipeOfflineVault() }
                    runCatching { clearWidgets(context) }
                    runCatching { vm.adoptErasedFamilySession() }
                    // Standalone status begins after the replacement session is installed.
                    requestId = response.request_id
                }
            }, { if (requestId == null) onErased() }, reauth.writeDeadlineMs)
        },
    )
}

/** Owner-only delete action; its accepted status survives adopting a non-owner family. */
@Composable
internal fun DeleteFamilyCard(vm: MainViewModel, familyId: String, canErase: Boolean, onErased: () -> Unit,
    acceptedRequestId: String? = null, onAccepted: ((String?) -> Unit)? = null,
) {
    var open by remember { mutableStateOf(false) }
    if (canErase) {
        SectionCard("Delete") {
            MutedText("Remove this family's record from every device and from this server.")
            OutlinedButton(onClick = { open = true }, modifier = Modifier.fillMaxWidth()) {
                Text("Delete this family", color = androidx.compose.material3.MaterialTheme.colorScheme.error)
            }
        }
    }
    if (acceptedRequestId != null) {
        ErasureStatusDialog(acceptedRequestId,
            pendingTitle = "This family is being deleted", completedTitle = "This family has been deleted",
            load = vm.repo.api::erasureRequest,
            onDismiss = { completed -> onAccepted?.invoke(null); if (completed) onErased() },
        )
    } else if (open) {
        DeleteFamilyDialog(vm, familyId, onDismiss = { open = false }, onErased = { open = false; onErased() },
            onAccepted = onAccepted?.let { publish -> { id -> open = false; publish(id) } })
    }
}
