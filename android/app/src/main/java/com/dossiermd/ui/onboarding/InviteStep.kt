package com.dossiermd.ui.onboarding

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.InvitationCreate
import com.dossiermd.data.InvitationOut
import com.dossiermd.ui.ChipRow
import com.dossiermd.ui.FormActionMessage
import com.dossiermd.ui.InviteLinkResult
import com.dossiermd.ui.MembersRefresh
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.OnboardSaveButton
import com.dossiermd.ui.RecapItem
import com.dossiermd.ui.SHARING_WRITE_DEADLINE_MS
import com.dossiermd.ui.networkFormBlockReason
import com.dossiermd.ui.rememberSharingAuth
import com.dossiermd.ui.rememberUntilLock
import com.dossiermd.ui.requestBody
import com.dossiermd.ui.retryAction
import com.dossiermd.ui.roleLabel
import com.dossiermd.ui.startNewAction

// TWIN: web/src/components/onboarding/InviteStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.

internal const val DEFAULT_INVITE_ROLE = "member"
internal const val INVITE_ROLE_HINT = "Admins can manage users and settings."

/** What the invite does, said truthfully about whether this instance sends email. */
internal fun inviteStepIntro(emailConfigured: Boolean): String =
    if (emailConfigured) {
        "We'll email them an invite to set up their own login and join your family."
    } else {
        "Email isn't set up here, so you'll get an invite link to share with them. They set up their own login and join your family."
    }

/** View only, can edit, admin, and Owner only when the signed-in person may grant it. */
internal fun inviteRoleChoices(grantable: List<String>): List<String> =
    listOf("viewer", "member", "admin", "owner").filter { it in grantable }

internal fun inviteDirty(email: String, role: String): Boolean = email.isNotBlank() || role != DEFAULT_INVITE_ROLE

internal fun canSendInvite(email: String): Boolean = email.isNotBlank()

internal fun inviteBody(email: String, role: String) = InvitationCreate(email = email.trim(), role = role)

internal fun inviteRecap(invite: InvitationOut, email: String) = RecapItem("invite", invite.id, email.trim(), "users")

/** Give a partner or relative their own login (email + role), through the same call as the Users
 *  screen's invite, then show the shared invite result (link + truthful delivery line). */
@Composable
internal fun InviteStep(scope: FollowUpScope) {
    val write = requireNotNull(scope.write) { "InviteStep needs the wizard's write" }
    var email by remember { mutableStateOf("") }
    var role by remember { mutableStateOf(DEFAULT_INVITE_ROLE) }
    var created by rememberUntilLock<InvitationOut?> { null }
    SideEffect { scope.markDirty(created == null && inviteDirty(email, role)) }
    val locked = write.editsLocked
    // An invite hands records to someone else: the sharing step-up wraps it, as on the Users screen.
    val sharing = rememberSharingAuth(scope.repo, scope.familyId)
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        created?.let { invite ->
            InviteLinkResult(invite)
            Button(onClick = scope.onDone, modifier = Modifier.fillMaxWidth()) { Text("Done") }
            return@Column
        }
        MutedText(inviteStepIntro(scope.emailConfigured))
        FormActionMessage(write.error, networkFormBlockReason(OfflineState.offline),
            onRetry = write.retryAction, failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
        OutlinedTextField(
            value = email, onValueChange = { email = it }, enabled = !locked,
            label = { Text("Email") }, singleLine = true,
            keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(keyboardType = KeyboardType.Email),
            modifier = Modifier.fillMaxWidth(),
        )
        MutedText("Role")
        ChipRow(inviteRoleChoices(scope.grantableRoles).map { it to roleLabel(it) }, role, enabled = !locked) {
            if (!locked) role = it
        }
        MutedText(INVITE_ROLE_HINT)
        OnboardSaveButton(!locked && !OfflineState.offline && canSendInvite(email), "Create invite") {
            if (locked) return@OnboardSaveButton
            val body = inviteBody(email, role)
            write.runKeyed(scope.repo, scope.familyId, scope.selfId, "units/${scope.familyId}/invitations", body,
                write = { frozen -> sharing.runSharing { stepUp -> scope.repo.api.inviteMember(frozen.owner.familyId, frozen.requestBody(), frozen.key, stepUp) } },
                onSuccess = { invite ->
                    scope.addRecap(inviteRecap(invite, body.email))
                    MembersRefresh.bump()
                    scope.markDirty(false)
                    created = invite
                },
                deadlineMs = SHARING_WRITE_DEADLINE_MS)
        }
    }
}
