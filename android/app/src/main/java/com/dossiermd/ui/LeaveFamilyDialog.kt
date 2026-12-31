package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ClosePreviewShared
import com.dossiermd.data.LeaveFamilyOut
import com.dossiermd.data.LeaveFamilyRequest
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.Switch
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ensureActive

/** Kept in the view model, above family-scoped pages, until acknowledged. Never persisted. */
// TWIN: iOS Screens/LeaveFamilyDialog.swift AcceptedLeave (receipt belongs to one login).
internal data class AcceptedLeave(val userId: String, val familyId: String, val familyName: String, val result: LeaveFamilyOut,
    /** Set when the person moved out into their own new family, which has its own wording. */
    val movedOut: MovedOut? = null,
    /** The answer was lost: there may be a new family, whose phrase was lost with it. */
    val unconfirmed: Boolean = false, val onDismiss: () -> Unit)
internal data class MovedOut(val requestSent: Boolean)

// ↔ web LeaveFamilyResultProvider.tsx / iOS Screens/LeaveFamilyDialog.swift.
internal const val MOVED_OUT_TITLE = "Your new family is ready"
internal const val MOVED_OUT_BODY = "You now have your own family with a copy of your data. It has its own recovery phrase, shown once below."
internal const val MOVE_OUT_UNCONFIRMED_TITLE = "Check your families"
internal const val MOVE_OUT_UNCONFIRMED = "We couldn't confirm the move. If you now have your own family, make a new recovery phrase for it in Settings → Security."

/** Refused on the device, before any request: the form stays and says why. */
internal fun departureNotSent(e: Throwable) = e is com.dossiermd.data.offline.KnownOfflineException

/** Send a departure that makes a new family. A lost answer goes to [LeaveFamilyResultHost] like the
 *  answer itself: by the time it is known to be lost, the page and its form may be gone. */
internal suspend fun <T> MainViewModel.sendDeparture(userId: String, familyId: String, familyName: String, call: suspend () -> T): T =
    try {
        call()
    } catch (e: Exception) {
        if (outcomeUnknown(e) && !departureNotSent(e)) acceptLeave(AcceptedLeave(userId, familyId, familyName, LeaveFamilyOut(), unconfirmed = true) {})
        throw e
    }

/** Any membership may leave, including a viewer or a login with no claimed person.
 * TWIN: web/components/LeaveFamilyDialog.tsx. */
@Composable
fun LeaveFamilyDialog(
    vm: MainViewModel,
    familyId: String,
    familyName: String,
    onDismiss: () -> Unit,
    family: ClosePreviewShared? = null,
    onLeft: () -> Unit = {},
) {
    val repo = vm.repo
    val owner = rememberSigninCodeState(repo, familyId)
    val dismissOwner: () -> Unit = { owner.clear(); onDismiss() }
    val write = rememberFormWrite(familyId)
    var refresh by remember { mutableStateOf(0) }
    val preview by load(refresh) { repo.api.closeAccountPreview() }
    val totpStatus by load(Unit) { repo.api.twofaStatus() }
    val reauth = rememberReauthPasskey(repo.api, me = (vm.auth as? AuthState.LoggedIn)?.session?.me,
        twoFactorEnabled = totpStatus?.getOrNull()?.enabled)
    val current = preview?.getOrNull()?.shared?.find { it.family_id == familyId }
        ?: family.takeIf { refresh == 0 }
    var stays by remember { mutableStateOf("everything") }
    var takeCopy by remember { mutableStateOf(false) }
    var newOwner by remember { mutableStateOf<String?>(null) }
    var password by rememberUntilLock { "" }
    var totpCode by rememberUntilLock { "" }
    val totpEnabled = totpStatus?.getOrNull()?.enabled == true
    val missingOwner = current?.is_last_owner == true && current.candidates.none { it.user_id == newOwner }
    FormDialog(
        onDismissRequest = { if (!write.busy) dismissOwner() },
        title = { Text("Leave $familyName?") },
        confirmButton = {
            TextButton(
                enabled = !write.busy && !owner.busy && current != null && password.isNotBlank() && !missingOwner && (!totpEnabled || totpCode.isNotBlank()),
                onClick = {
                    write.run("We couldn't confirm whether you left. Check your families before trying again.", {
                        val userId = (vm.auth as? AuthState.LoggedIn)?.session?.me?.id ?: return@run
                        try {
                            reauth.send(familyId) { passkey -> owner.attempt { proof ->
                                val request = LeaveFamilyRequest(
                                    stays = stays, take_copy = takeCopy,
                                    new_owner_user_id = if (current?.is_last_owner == true) newOwner else null,
                                    accept_no_owner = current?.left_without_owner == true,
                                    password = password, totp_code = totpCode.trim().ifBlank { null },
                                    preauth_nonce = proof?.nonce, attempt_grant = proof?.grant,
                                    passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion,
                                )
                                val result = if (takeCopy) vm.sendDeparture(userId, familyId, familyName) { repo.api.leaveFamily(familyId, request) }
                                    else repo.api.leaveFamily(familyId, request)
                                // Accepted as the answer lands, whatever happened to this form: it may hold
                                // the only copy of a phrase. The normal /me read performs membership-scoped
                                // vault/export cleanup. Recovery outlives this form and can never re-POST the
                                // accepted leave.
                                vm.acceptLeave(AcceptedLeave(userId, familyId, familyName, result, onDismiss = onLeft))
                            } }
                        } catch (e: ReauthPasskeyRefusal) {
                            throw e
                        } catch (e: retrofit2.HttpException) {
                            val factorMessage = reauthFactorMessage(e)
                            val passkeyRequired = isPasskeyRequired(e) // read before httpDetail consumes the body
                            val detail = httpDetail(e).orEmpty()
                            val message = when {
                                passkeyRequired -> PASSKEY_REQUIRED
                                detail.contains("nothing_to_copy") -> "You don't have a person record in this family to copy. Turn off the copy option to leave."
                                detail.contains("sole_login") -> "You are the only login in this family. Use Delete this family in Your data to remove it."
                                detail.contains("no_owner_left") -> ErasureCopy.NO_OWNER_LEFT
                                detail.contains("new_owner_required") -> "Choose a new owner before leaving this family."
                                detail.contains("membership_changed") -> "Your family memberships changed. Review the updated choices and confirm again."
                                e.code() == 400 && detail.contains("password", true) -> "That password didn't match."
                                factorMessage != null -> factorMessage
                                e.code() >= 500 -> "We couldn't confirm whether you left. Check your families before trying again."
                                else -> detail.ifBlank { "Couldn't leave this family. Try again." }
                            }
                            if (e.code() == 409 || detail.contains("new_owner_required")) refresh++
                            throw IllegalStateException(message)
                        } catch (e: Exception) {
                            if (e is CancellationException) throw e
                            if (departureNotSent(e)) throw IllegalStateException(OFFLINE_WRITE_MESSAGE)
                            throw IllegalStateException("We couldn't confirm whether you left. Check your families before trying again.")
                        } finally {
                            if (vm.acceptedLeave?.unconfirmed == true) dismissOwner()
                        }
                    }, onSuccess = dismissOwner, deadlineMs = reauth.writeDeadlineMs)
                },
            ) { Text(if (write.busy) "Leaving…" else "Leave family") }
        },
        dismissButton = { TextButton(onClick = dismissOwner, enabled = !write.busy) { Text("Cancel") } },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("Choose what stays with this family. You lose access as soon as you leave. Your account stays open.")
                when {
                    current != null -> {
                        StaysChooser(stays, { stays = it }, enabled = !write.busy)
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text("Take a copy into a new personal family", Modifier.weight(1f))
                            Switch(takeCopy, { takeCopy = it }, enabled = !write.busy,
                                modifier = Modifier.semantics { contentDescription = "Take a copy into a new personal family" })
                        }
                        if (current.left_without_owner) Text(noOwnerWarning(familyName))
                        if (current.is_last_owner) NewOwnerPicker(current.candidates, newOwner, enabled = !write.busy) { newOwner = it }
                        DossierTextField(value = password, onChange = { password = it }, label = "Your password", enabled = !write.busy, password = true)
                        if (totpEnabled) DossierTextField(value = totpCode, onChange = { totpCode = it }, label = "Authentication code",
                            enabled = !write.busy, keyboardType = KeyboardType.NumberPassword)
                        ReauthPasskeyNote(reauth)
                        SigninCodeEntry(repo, owner, enabled = !write.busy, showFactor = false)
                        MutedText(ErasureCopy.NOT_REACHED)
                    }
                    preview?.isFailure == true -> {
                        MutedText("Couldn't check this family's owners.")
                        TextButton(onClick = { refresh++ }) { Text("Retry") }
                    }
                    preview == null -> CircularProgressIndicator()
                    else -> MutedText("You are the only login in this family. Use Delete this family in Your data to remove it.")
                }
                write.error?.let { WriteError(it) }
            }
        },
    )
}

/** Mounted outside navigation and owner/write gates; active-family changes cannot unmount it. */
@Composable
internal fun LeaveFamilyResultHost(vm: MainViewModel) {
    if (!vm.canPresentAcceptedLeave) return
    val accepted = vm.acceptedLeave ?: return
    key(accepted) {
        val context = LocalContext.current
        var completed by remember { mutableStateOf(false) }
        val hasPhrase = accepted.result.recovery_code != null
        val dismiss = {
            // Read now, not when the answer was lost: the server may still have been working then.
            if (accepted.unconfirmed) vm.refreshAfterLeave()
            vm.acceptedLeave = null
            accepted.onDismiss()
        }
        FormDialog(
            onDismissRequest = { if (!hasPhrase) dismiss() },
            title = { Text(when {
                accepted.unconfirmed -> MOVE_OUT_UNCONFIRMED_TITLE
                accepted.movedOut != null -> MOVED_OUT_TITLE
                else -> "You have left the family"
            }) },
            confirmButton = { TextButton(onClick = dismiss) { Text(if (hasPhrase) "I've written it down" else "Done") } },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(when {
                        accepted.unconfirmed -> MOVE_OUT_UNCONFIRMED
                        accepted.movedOut != null -> MOVED_OUT_BODY
                        else -> "You have left ${accepted.familyName}."
                    })
                    if (accepted.movedOut?.requestSent == true) Text(BRIDGE_REQUEST_SENT)
                    accepted.result.request_id?.let { requestId ->
                        Text(if (completed) "Your data has been deleted according to your choice."
                            else "Your data is being deleted according to your choice. Your access to this family has ended.")
                        ErasureStatusCard(requestId, onCompleted = { completed = true }, load = vm.repo.api::erasureRequest)
                    }
                    if (accepted.movedOut == null && !accepted.unconfirmed) MutedText(ErasureCopy.NOT_REACHED)
                    LeaveSessionRefreshStatus(vm)
                    accepted.result.recovery_code?.let { phrase ->
                        Text("Save your recovery phrase")
                        MutedText("Save this recovery phrase. If you forget your password and have no other signed-in device, you need it to reset your password and keep your records. It won't be shown again.")
                        RecoveryPhraseCard(phrase)
                        OutlinedButton(onClick = {
                            copyShareText(context, "Recovery phrase", phrase, sensitive = true)
                        }) { Text("Copy recovery phrase") }
                    }
                }
            },
        )
    }
}

/** Recovery stays reachable after acknowledging the result, including on re-entering Settings. */
@Composable
internal fun LeaveSessionRefreshStatus(vm: MainViewModel) {
    if (vm.leaveSessionRefreshing) MutedText("Refreshing your account…")
    else if (vm.leaveSessionRefreshFailed) {
        MutedText("Couldn't refresh your account. Try again.")
        OutlinedButton(onClick = vm::refreshAfterLeave) { Text("Retry account refresh") }
    }
}

/** Membership-based entry point, independent of canEdit and the claimed-person state. */
@Composable
internal fun FamiliesCard(vm: MainViewModel, onOpenData: () -> Unit) {
    var refresh by remember { mutableStateOf(0) }
    val preview by load(refresh) { vm.repo.api.closeAccountPreview() }
    var leaving by remember { mutableStateOf<ClosePreviewShared?>(null) }
    SectionCard("Families") {
        if (vm.acceptedLeave == null) LeaveSessionRefreshStatus(vm)
        MutedText("Leave a shared family and choose what stays behind. Your account stays open.")
        val loaded = preview?.getOrNull()
        when {
            preview?.isFailure == true -> {
                MutedText("Couldn't load your families.")
                TextButton(onClick = { refresh++ }) { Text("Retry") }
            }
            loaded == null -> CircularProgressIndicator()
            else -> {
                loaded.shared.forEach { family ->
                    Text(family.name)
                    OutlinedButton(onClick = { leaving = family }) { Text("Leave family…") }
                }
                if (loaded.shared.isEmpty()) MutedText("You have no shared families to leave.")
                if (loaded.erase.isNotEmpty()) {
                    MutedText("For a family only you can sign into, use Delete this family in Your data to remove it.")
                    TextButton(onClick = onOpenData) { Text("Your data") }
                }
            }
        }
    }
    // Outside the fetched-row loop, just as DeleteFamilyCard holds its dialog above the owner gate.
    leaving?.let { family ->
        LeaveFamilyDialog(vm, family.family_id, family.name, onDismiss = { leaving = null; refresh++ }, family = family)
    }
}
