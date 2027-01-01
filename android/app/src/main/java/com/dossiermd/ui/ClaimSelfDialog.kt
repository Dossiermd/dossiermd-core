package com.dossiermd.ui

import androidx.compose.ui.Modifier
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.Button
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ClaimSelfRequest
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError

/** One direct claim flow for archive suggestions and PersonScreen. TWIN: web ClaimSelfDialog ↔ iOS. */
@Composable
fun ClaimSelfDialog(repo: DossierMDRepository, familyId: String, memberId: String, onDismiss: () -> Unit, onClaimed: () -> Unit) {
    key(repo, familyId, memberId) {
        val member by load(listOf(repo, familyId, memberId)) { repo.api.member(familyId, memberId) }
        val write = rememberFormWrite(listOf(repo, familyId, memberId), failureMessage = { e, _ -> claimPermissionError(e) })
        var code by rememberUntilLock { "" }
        var success by remember { mutableStateOf<String?>(null) }
        DisposableEffect(Unit) { onDispose { code = "" } }
        val target = member?.getOrNull()
        val stale = target?.user_id != null
        FormSheet(
            busy = write.busy, asksToDiscard = success == null,
            onDismissRequest = { if (!write.busy) { code = ""; onDismiss() } },
            title = { Text("Link your login") },
            confirmButton = {
                Button(enabled = !write.busy && target != null && !stale && code.isNotBlank() && success == null, onClick = {
                    val token = code.trim()
                    write.run("Could not complete the claim.", {
                        try {
                            val claimed = repo.api.claimSelf(familyId, memberId, ClaimSelfRequest(grant_token = token))
                            success = "Your login is now linked to ${claimed.display_name}."
                        } finally { code = "" }
                    }, { onClaimed() })
                }) { Text(if (write.busy) "Linking…" else "Link my login") }
            },
            dismissButton = { TextButton(enabled = !write.busy, onClick = { code = ""; onDismiss() }) { Text("Close") } },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    MutedText("An archive suggestion is not permission to claim a person. Ask another family owner or admin for a claim code for your login. Linking removes your empty starter profile.")
                    when {
                        member == null -> CircularProgressIndicator()
                        member?.isFailure == true -> MutedText(if ((member?.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404) "This person is no longer available." else "Couldn't check this person. Try again before linking your login.")
                        stale -> MutedText("That person is already linked to another login.")
                        else -> DossierTextField(value = code, onChange = { code = it.take(128) }, label = "Claim code", enabled = !write.busy && success == null)
                    }
                    if (target != null && !stale && code.isBlank()) MutedText("Enter the claim code a family owner or admin gave you.")
                    success?.let { Text(it) }
                    write.error?.let { WriteError(if (it == UNCONFIRMED_WRITE_MESSAGE) "We couldn't confirm whether your login was linked. Check this person before trying again." else it) }
                }
            },
        )
    }
}
