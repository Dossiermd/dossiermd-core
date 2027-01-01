package com.dossiermd.ui

import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.Button
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.InvitationOut
import com.dossiermd.data.MembershipOut
import com.dossiermd.data.MembershipUpdate
import com.dossiermd.data.Session
import com.dossiermd.ui.design.*
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone

/*
 * The ONE "Logins and invitations" inventory: the canonical membership and
 * invitation rows, their reads (memberships for everyone; invitations ONLY for a manager), their
 * mutations (role edit, remove behind its confirmation, pending-role confirm/decline, resend with
 * the shared InviteLinkResult, cancel) and result dialogs. MOVED out of UsersScreen, never copied:
 * the Users screen and Sharing & access both render it. Creating an invitation stays on Users.
 * TWIN: iOS UI/FamilyAccessInventory.swift ↔ web components/FamilyAccessInventory.tsx.
 */

internal const val FAMILY_ACCESS_TAG = "family-access-inventory"
internal const val LOGINS_READ_HEADING = "Couldn't load the logins for this family."
internal const val LOGINS_READ_ERROR = "We couldn't check who can sign in to this family. Nothing has changed."
internal const val INVITATIONS_READ_HEADING = "Couldn't load invitations."
internal const val INVITATIONS_READ_ERROR = "We couldn't check pending invitations. Nothing has changed."

/** Invitations are a manager's read: guarded at the request AND at the rows. */
internal fun familyAccessReadsInvitations(session: Session): Boolean = canManage(session)

/** One of the four access distinctions (ACCESS_KINDS) as a labelled introduction. */
@Composable
internal fun AccessKindNote(key: String, modifier: Modifier = Modifier) {
    val kind = ACCESS_KINDS.first { it.key == key }
    Column(modifier.fillMaxWidth()) {
        Text(kind.label, style = MaterialTheme.typography.labelLarge)
        MutedText(kind.copy)
    }
}

/** Keyed to the login generation, user, family and role: a change of any of them disposes every
 *  read, dialog and in-flight mutation of the previous owner (their callbacks are retired with
 *  the composition), so an invite token or an error from family A never shows in B. */
@Composable
fun FamilyAccessInventory(
    repo: DossierMDRepository,
    session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenHelp: () -> Unit,
    onOpenSecurity: () -> Unit,
) = key(repo, sessionGeneration(repo), session.me.id, session.activeFamilyId, session.role, canManage(session)) {
    FamilyAccessInventoryContent(repo, session, onOpenPerson, onOpenHelp, onOpenSecurity)
}

@Composable
private fun FamilyAccessInventoryContent(
    repo: DossierMDRepository,
    session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenHelp: () -> Unit,
    onOpenSecurity: () -> Unit,
) {
    // Captured once for this owner: every mutation below writes to THIS family, never a live read.
    val fid = session.activeFamilyId
    val manager = familyAccessReadsInvitations(session)
    var refresh by remember { mutableIntStateOf(0) }
    var membershipRetry by remember { mutableIntStateOf(0) }
    var invitationRetry by remember { mutableIntStateOf(0) }

    val memberships by load(listOf(fid, refresh, membershipRetry, MembershipsRefresh.version)) { repo.api.memberships(fid) }
    // No manager, no request: the read is not composed at all.
    val invitationsState = if (manager) {
        load(listOf(fid, refresh, invitationRetry, MembershipsRefresh.version)) { repo.api.invitations(fid) }
    } else null
    val invitations = invitationsState?.value

    var editing by remember { mutableStateOf<MembershipOut?>(null) }
    var removing by remember { mutableStateOf<MembershipOut?>(null) }
    var cancelling by remember { mutableStateOf<InvitationOut?>(null) }
    var resent by remember { mutableStateOf<InvitationOut?>(null) }
    var manageOpen by remember { mutableStateOf(false) }
    var inviteActions by remember { mutableStateOf<InvitationOut?>(null) }
    var message by remember { mutableStateOf<String?>(null) }
    var roleResolutionError by remember { mutableStateOf<String?>(null) }
    // Every act() dialog gates its exits on busy, so the write goes through FormWriteState: it is
    // bounded by the form deadline (an unknown outcome says so) and never swallows cancellation.
    val actWrite = rememberFormWrite(listOf(fid, "users"))
    // A failed refresh cannot restore authority from an older dialog snapshot.
    var latestMemberships by remember { mutableStateOf(emptyList<MembershipOut>()) }
    fun manageableMembership(userId: String): MembershipOut? =
        (memberships?.getOrNull() ?: latestMemberships).firstOrNull {
            it.user_id == userId && !it.is_self && canManageMembership(session.role, it.role)
        }
    LaunchedEffect(memberships) {
        memberships?.getOrNull()?.let { roster ->
            latestMemberships = roster
            editing = editing?.let { manageableMembership(it.user_id) }
            removing = removing?.let { manageableMembership(it.user_id) }
        }
    }

    val sharing = rememberSharingAuth(repo, fid)
    fun act(onSuccess: () -> Unit = {}, deadlineMs: Long? = null, block: suspend () -> Unit) {
        actWrite.run("Could not save this change. Try again.", write = { block() }, onSuccess = { refresh++; onSuccess() }, deadlineMs = deadlineMs)
    }

    Column(Modifier.fillMaxWidth().testTag(FAMILY_ACCESS_TAG), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(DoctorSharingCopy.INVENTORY_HEADING, style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
        MutedText(ACCESS_KINDS.first { it.key == "logins" }.copy)
        FamilyKeyChangeOffer(repo, session, listOf(refresh, MembershipsRefresh.version), onOpenSecurity)
        message?.let { MutedText(it) }
        roleResolutionError?.let { WriteError(it) }
        ListState(
            memberships,
            empty = "No users yet.",
            // A failed read names its group and offers the retry; it never reads as "no users".
            errorContent = { SectionReadError(LOGINS_READ_ERROR, onRetry = { membershipRetry++ }, heading = LOGINS_READ_HEADING) },
        ) { list ->
            // The permission sentence is what this page is for, so it leads: an email long
            // enough to truncate the row used to take the sentence with it.
            val rows = list.map { membership -> RecordRow(
                membership.display_name + if (membership.is_self) " (you)" else "",
                membershipAccessSummary(membership.role) + " · " + membership.email,
                RowTrail.Tag(roleLabel(membership.role), roleTone(membership.role)),
                membership.member_id?.let { id -> { onOpenPerson(id) } },
                extra = if (pendingRoleNote(membership.pending_role) != null) ({
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        pendingRoleNote(membership.pending_role)?.let { MutedText(it) }
                        pendingRoleEmailNote(membership.pending_role, if (membership.is_self) session.me.email_status else membership.email_status, membership.is_self, session.role)?.let { note ->
                            if (canVerifyPendingRoleEmail(membership.pending_role, session.me.email_status, membership.is_self)) {
                                TextButton(onClick = onOpenSecurity) { Text(note) }
                            } else MutedText(note)
                        }
                        if (canResolvePendingRole(session.role, membership.pending_role)) {
                            val roleWrite = rememberFormWrite(listOf(fid, membership.user_id, "pending-role"))
                            fun resolveRole(confirm: Boolean) {
                                roleResolutionError = null
                                roleWrite.run("Could not save this change. Try again.", write = {
                                    try {
                                        if (confirm) repo.api.confirmMembershipRole(fid, membership.user_id)
                                        else repo.api.declineMembershipRole(fid, membership.user_id)
                                    } catch (error: Exception) {
                                        if (error is kotlinx.coroutines.CancellationException && error !is kotlinx.coroutines.TimeoutCancellationException) throw error
                                        val status = (error as? retrofit2.HttpException)?.code()
                                        if (status == 409 || passwordWriteOutcomeUnknown(error)) refresh++
                                        roleResolutionError = pendingRoleWriteError(error)
                                        throw IllegalStateException(roleResolutionError, error)
                                    }
                                }, onSuccess = { refresh++ })
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                TextButton(enabled = !roleWrite.busy && canConfirmPendingRole(session.role, membership.pending_role, membership.email_status), modifier = Modifier.semantics { contentDescription = "Confirm role for ${membership.display_name}" }, onClick = { resolveRole(true) }) { Text("Confirm") }
                                TextButton(enabled = !roleWrite.busy, modifier = Modifier.semantics { contentDescription = "Decline role for ${membership.display_name}" }, onClick = { resolveRole(false) }) { Text("Decline") }
                            }
                        }
                    }
                }) else null,
            ) }
            RecordListBody(listOf(RecordSection("People with access", rows)))
        }
        if (manager) {
            invitations?.onSuccess { list ->
                val pending = list.filter { it.status == "pending" }
                if (pending.isNotEmpty()) {
                    RecordListBody(listOf(RecordSection("Invitations", pending.map { invite ->
                        // Status-first ("Sent 22 Aug · not yet accepted") — the role the
                        // invitee will get still shows in the tap-through detail dialog below.
                        RecordRow(invite.email, "Sent " + fmtDate(invite.created_at) + " · " + (if (inviteExpired(invite.expires_at)) "expired" else "not yet accepted"),
                            RowTrail.Tag(if (inviteExpired(invite.expires_at)) "Expired" else "Pending", Tone.OCHRE),
                            if (canManageInvitation(session.role, invite.role)) ({ actWrite.clear(); inviteActions = invite }) else null)
                    })))
                }
            }?.onFailure {
                SectionReadError(INVITATIONS_READ_ERROR, onRetry = { invitationRetry++ }, heading = INVITATIONS_READ_HEADING)
            }
            ExpandSection("Manage access", open = manageOpen, onOpenChange = { manageOpen = it }, alignStart = true) {
                // Read-safe: the inventory above shows the failure.
                RecordListBody(listOf(RecordSection("Change access", memberships?.getOrNull().orEmpty().filter { !it.is_self && canManageMembership(session.role, it.role) }.map { member ->
                    RecordRow(member.display_name, roleLabel(member.role), RowTrail.Chevron, { actWrite.clear(); editing = member })
                })))
            }
        }
        TextButton(onClick = onOpenHelp, contentPadding = PaddingValues(0.dp), shape = RectangleShape) { Text("Learn more about members, logins & invites") }
    }

    resent?.let { invitation ->
        FormDialog(onDismissRequest = { actWrite.clear(); resent = null }, title = { Text("Invite created") },
            text = { InviteLinkResult(invitation) },
            confirmButton = { TextButton(onClick = { actWrite.clear(); resent = null }) { Text("Done") } })
    }
    inviteActions?.takeIf { manager }?.let { invitation -> FormSheet(busy = actWrite.busy, onDismissRequest = { if (!actWrite.busy) { actWrite.clear(); inviteActions = null } }, title = { Text(invitation.email) },
        text = { Column(Modifier.verticalScroll(rememberScrollState())) { MutedText("${roleLabel(invitation.role)} · expires ${fmtDate(invitation.expires_at)}"); actWrite.error?.let { WriteError(it) } } },
        // Resend mints a FRESH link and returns it once — the one way to a link for an invite whose
        // create was answered by a replay (token null) — so it is kept, not thrown away.
        confirmButton = { Button(enabled = !actWrite.busy, onClick = {
            var fresh: InvitationOut? = null
            act(onSuccess = { inviteActions = null; resent = fresh }, deadlineMs = SHARING_WRITE_DEADLINE_MS) { fresh = sharing.runSharing { stepUp -> repo.api.resendInvitation(fid, invitation.id, stepUp) } }
        }) { Text("Resend") } },
        dismissButton = { TextButton(enabled = !actWrite.busy, onClick = { actWrite.clear(); inviteActions = null; cancelling = invitation }) { Text("Cancel invitation") } }) }

    editing?.let { manageableMembership(it.user_id) }?.let { m ->
        EditMembershipDialog(
            membership = m,
            roles = grantableRoles(session),
            busy = actWrite.busy, error = actWrite.error,
            onDismiss = { if (!actWrite.busy) { actWrite.clear(); editing = null } },
            onSetRole = { role ->
                if (manageableMembership(m.user_id) != null) {
                    var sent: String? = null
                    act(onSuccess = { editing = null; message = sent }) {
                        val target = checkNotNull(manageableMembership(m.user_id)) { "Could not save this change. Try again." }
                        val result = try { repo.api.updateMembership(fid, target.user_id, MembershipUpdate(role)) }
                        catch (e: retrofit2.HttpException) {
                            // An owner raising someone whose email isn't verified yet.
                            pendingRoleError(e.code(), e.response()?.errorBody()?.source()?.peek()?.readUtf8().orEmpty())
                                ?.let { throw IllegalStateException(it) }
                            throw e
                        }
                        sent = roleChangeMessage(result.pending_role)
                    }
                }
            },
            // Removing a login is irreversible from here — the invite has to be sent again — so
            // it asks first (android/CLAUDE.md, UI conventions). Cancelling puts the membership dialog back.
            onRemove = { manageableMembership(m.user_id)?.let { target -> actWrite.clear(); editing = null; removing = target } },
        )
    }

    removing?.let { manageableMembership(it.user_id) }?.let { m ->
        ConfirmDialog(
            title = "Remove ${m.display_name}'s access?",
            body = "${m.display_name} (${m.email}) will no longer be able to sign in to this " +
                "family. Records they added stay. You can invite them again later.",
            confirmLabel = "Remove access",
            destructive = true,
            dismissLabel = "Keep access",
            busy = actWrite.busy,
            error = actWrite.error,
            onConfirm = {
                if (manageableMembership(m.user_id) != null) {
                    act(onSuccess = { removing = null; message = "${m.display_name} no longer has access." }) {
                        val target = checkNotNull(manageableMembership(m.user_id)) { "Could not save this change. Try again." }
                        // Only the login goes; the person and their records stay (never remove_placeholder).
                        repo.api.removeMembership(fid, target.user_id)
                    }
                }
            },
            onDismiss = { if (!actWrite.busy) { actWrite.clear(); removing = null; editing = manageableMembership(m.user_id) } },
        )
    }

    cancelling?.takeIf { manager }?.let { inv ->
        FormDialog(
            onDismissRequest = { if (!actWrite.busy) { actWrite.clear(); cancelling = null } },
            confirmButton = {
                TextButton(enabled = !actWrite.busy, onClick = {
                    act(onSuccess = { cancelling = null; message = "Invitation cancelled." }) { repo.api.cancelInvitation(fid, inv.id) }
                }) { Text("Cancel invitation", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(enabled = !actWrite.busy, onClick = { if (!actWrite.busy) { actWrite.clear(); cancelling = null } }) { Text("Keep") }
            },
            title = { Text("Cancel invitation?") },
            text = { Column { Text("The invite to ${inv.email} will no longer be usable."); actWrite.error?.let { WriteError(it) } } },
        )
    }
}

@Composable
private fun EditMembershipDialog(
    membership: MembershipOut,
    roles: List<String>,
    busy: Boolean = false,
    error: String? = null,
    onDismiss: () -> Unit,
    onSetRole: (String) -> Unit,
    onRemove: () -> Unit,
) {
    // A chosen role is saved at once: closing loses nothing.
    FormSheet(
        busy = busy, asksToDiscard = false,
        onDismissRequest = onDismiss,
        confirmButton = {
            OutlinedButton(onClick = onDismiss) { Text("Done") }
        },
        dismissButton = if (membership.is_self) null else ({
            TextButton(onClick = onRemove, enabled = !busy) {
                Text("Remove from family", color = MaterialTheme.colorScheme.error)
            }
        }),
        title = { Text(membership.display_name) },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState())) {
                error?.let { WriteError(it) }
                MutedText(membership.email)
                if (pendingRoleNote(membership.pending_role) != null) {
                    pendingRoleNote(membership.pending_role)?.let { MutedText(it) }
                } else {
                    MutedText("Role")
                    ChipRow(roles.map { it to roleLabel(it) }, membership.role, enabled = !busy) { if (!busy) onSetRole(it) }
                }
            }
        },
    )
}
