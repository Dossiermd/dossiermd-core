package com.dossiermd.ui

import com.dossiermd.ui.design.Button
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.*
import com.dossiermd.ui.theme.Tone
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.dossiermd.data.InvitationCreate
import com.dossiermd.data.InvitationOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField

// Patient-friendly labels come from the shared roleLabel in ui/Roles.kt (web twin:
// lib/roles.ts). Only an owner may grant the "owner" role — mirrors web `canGrantOwner`.
private val ROLES = listOf("owner", "admin", "member", "viewer")

internal fun grantableRoles(session: Session): List<String> =
    if (session.role == "owner") ROLES else ROLES.filter { it != "owner" }

/** Tone from the ACTUAL role, not from whether the row is you — the role tag is the
 *  whole point of the row ("who holds the most access"), and every role rendering the same
 *  muted pill defeats it. "(you)" in the title still marks self separately. */
internal fun roleTone(role: String): Tone = when (role) {
    "owner" -> Tone.SAGE
    "admin" -> Tone.OCHRE
    "member" -> Tone.STEEL
    else -> Tone.MUTED // viewer, and any unrecognised role
}

/** True once an invite's link is past its expiry window — the invitee never responded
 *  in time and it should be resent. Mirrors the web `expires_at < now` check. */
internal fun inviteExpired(iso: String?, now: java.time.Instant = java.time.Instant.now()): Boolean =
    iso != null &&
        runCatching {
            java.time.OffsetDateTime.parse(iso).toInstant().isBefore(now)
        }.getOrDefault(false)

/**
 * Mirrors the web Users page: the logins that can access THIS family plus the pending
 * invitations, rendered by the canonical [FamilyAccessInventory] (shared with Sharing & access).
 * This screen keeps its chrome, the role explanation and invitation CREATE. A managed person
 * (a FamilyMember with no login yet) can be attached to an invite so the invitee claims that
 * exact person on accept.
 */
@Composable
fun UsersScreen(
    repo: DossierMDRepository,
    session: Session,
    onOpenPerson: (String) -> Unit = {},
    onOpenHelp: () -> Unit = {},
    onOpenSecurity: () -> Unit = {},
    onOpenPlan: () -> Unit = {},
) = androidx.compose.runtime.key(repo, session.me.id, session.activeFamilyId, session.role) {
    val fid = session.activeFamilyId
    val members by load(fid) { repo.api.members(fid) }

    var inviting by remember { mutableStateOf(false) }
    var lastInvitation by remember(fid) { mutableStateOf<InvitationOut?>(null) }
    var showToken by remember(fid) { mutableStateOf(false) }
    var rolesOpen by remember(fid) { mutableStateOf(false) }
    val sharing = rememberSharingAuth(repo, fid)

    ScreenColumn("Users", eyebrow = "More · System", intro = "People who can sign in to this family",
        trailing = if (canManage(session)) ({ TextButton(onClick = { inviting = true }) { Text("Invite") } }) else null,
    ) {
        FamilyAccessInventory(repo, session, onOpenPerson = onOpenPerson, onOpenHelp = onOpenHelp, onOpenSecurity = onOpenSecurity)
        if (canManage(session) && lastInvitation != null) TextButton(onClick = { showToken = true }, contentPadding = PaddingValues(0.dp), shape = RectangleShape) { Text("View invite link") }
        TextButton(onClick = onOpenPlan, contentPadding = PaddingValues(0.dp), shape = RectangleShape) { Text("Plan & limits") }
        ExpandSection("About roles", open = rolesOpen, onOpenChange = { rolesOpen = it }, alignStart = true) {
            SectionCard("Roles") {
                ROLES.forEach { MutedText("${roleLabel(it)} · ${membershipAccessSummary(it)}") }
            }
        }
    }
    if (showToken) lastInvitation?.let { invitation ->
        FormDialog(onDismissRequest = { showToken = false }, title = { Text("Invite created") },
            text = { InviteLinkResult(invitation) },
            confirmButton = { TextButton(onClick = { showToken = false }) { Text("Done") } })
    }

    val inviteWrite = rememberCreateFormWrite(repo, fid, "invite")
    if (inviting || inviteWrite.snapshot != null) {
        // One Idempotency-Key per open form (rememberCreateKey): a Send retried after a lost
        // response replays the first invitation — no second person, no second email.
        InviteDialog(
            open = inviting,
            // Only managed people with NO login can be claimed via an invite. Exclude
            // linked (shared-in) people — they already have their own account.
            // Read-safe: an optional link to a person in the invite.
            managed = members?.getOrNull().orEmpty()
                .filter { it.user_id == null && it.linked_unit_name == null && !it.is_deceased },
            roles = grantableRoles(session),
            busy = inviteWrite.busy, error = inviteWrite.error, write = inviteWrite,
            onDismiss = { if (!inviteWrite.busy) { inviting = false } },
            onInvite = { email, role, memberId ->
                inviteWrite.runKeyed(repo, fid, memberId.orEmpty(), "units/$fid/invitations",
                    InvitationCreate(email = email, role = role, member_id = memberId),
                    write = { frozen -> sharing.runSharing { stepUp -> repo.api.inviteMember(frozen.owner.familyId, frozen.requestBody(), frozen.key, stepUp) } },
                    // The inventory's invitation list re-reads on this signal.
                    onSuccess = { invite -> lastInvitation = invite; inviting = false; showToken = true; MembershipsRefresh.bump() },
                    deadlineMs = SHARING_WRITE_DEADLINE_MS)

            },
        )
    }
}

@Composable
private fun InviteDialog(
    open: Boolean = true,
    managed: List<MemberDto>,
    roles: List<String>,
    busy: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    onDismiss: () -> Unit,
    onInvite: (email: String, role: String, memberId: String?) -> Unit,
) {
    val locked = busy || write?.editsLocked == true
    var email by remember { mutableStateOf("") }
    var role by remember { mutableStateOf("member") }
    var memberId by remember { mutableStateOf<String?>(null) }

    var leaving by remember { mutableStateOf(false) }
    val requestClose = {
        if (!busy && write?.busy != true) {
            if (write?.unconfirmed == true) leaving = true else onDismiss()
        }
    }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = { leaving = false; onDismiss() })
    if (open) FormSheet(
        write = write, onDiscard = { email = ""; role = "member"; memberId = null }, onDismissRequest = requestClose,
        confirmButton = {
            Button(
                enabled = email.isNotBlank() && !locked,
                onClick = { onInvite(email.trim(), role, memberId) },
            ) { Text("Send invite") }
        },
        dismissButton = {
            TextButton(enabled = !busy && write?.busy != true, onClick = requestClose) { Text("Cancel") }
        },
        title = { Text("Invite someone") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState())) {
                FormActionMessage(write?.error ?: error, networkFormBlockReason(OfflineState.offline), onRetry = if (write?.canRetry == true) ({ write.retry() }) else null, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
                if (managed.isNotEmpty()) {
                    MutedText("Optionally attach to an existing person, so they claim that profile on accept.")
                    val options = listOf("" to "New person") + managed.map { it.id to it.display_name }
                    ChipRow(options, memberId ?: "", enabled = !locked) { if (!locked) memberId = it.ifBlank { null } }
                }
                OutlinedTextField(
                    value = email,
                    onValueChange = { email = it },
                    enabled = !locked,
                    label = { Text("Email") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                MutedText("Role")
                ChipRow(roles.map { it to roleLabel(it) }, role, enabled = !locked) { if (!locked) role = it }
                MutedText(membershipAccessSummary(role))
                Spacer(Modifier.height(8.dp))
                MutedText(INVITE_ACCESS_NOTE)
            }
        },
    )
}
