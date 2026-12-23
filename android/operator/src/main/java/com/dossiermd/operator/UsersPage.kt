package com.dossiermd.operator

import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone

private const val FAMILIES = 50

/** TWIN: `BLOCKERS` in admin/src/components/OwnerlessFamilies.tsx. */
internal val BLOCKERS = mapOf(
    "member_inactive" to "This login is deactivated.",
    "member_erasure_pending" to "This login is being erased.",
    "member_demo" to "A demo login can't own a family.",
    "member_email_unverified" to "They have to verify their email address first.",
    "member_has_no_key" to "They can't open the family's records yet, so they can't be its owner.",
)

/** TWIN: admin/src/pages/PatientUsersPage.tsx. */
@Composable
internal fun UsersPage(page: PageScope) = PageBody("Login accounts on this instance. Deactivating ends their sessions immediately.") {
    var typed by remember { mutableStateOf("") }
    var query by remember { mutableStateOf("") }
    var erasing by remember { mutableStateOf<AdminUserOut?>(null) }
    var erased by remember { mutableStateOf<AdminEraseOut?>(null) }
    val canErase = page.atLeast("super_admin")
    val users = rememberLoad(query) { page.api.users(query.ifEmpty { null }) }
    var changes by remember { mutableIntStateOf(0) }
    val reload: () -> Unit = { users.reload(); changes += 1 }

    val search = { query = typed.trim() }
    DossierTextField(
        typed, "Search email or name", { typed = it },
        imeAction = ImeAction.Search, keyboardActions = KeyboardActions(onSearch = { search() }),
    )
    OutlinedButton(onClick = search) { Text("Search") }
    if (canErase) OwnerlessFamilies(page, changes)
    Loaded(users, "Couldn't load users.") { all ->
        ListCard(null, all, "No users found") { user ->
            Item(
                user.display_name,
                listOfNotNull(
                    ("Legacy superuser" to Tone.TEAL).takeIf { user.is_superuser },
                    when {
                        user.erasure_pending -> "Deleting…" to Tone.CLAY
                        user.is_active -> "Active" to Tone.SAGE
                        else -> "Deactivated" to Tone.CLAY
                    },
                    ("Unverified" to Tone.OCHRE).takeIf { !user.email_verified },
                ),
                listOf(user.email, "Joined ${formatDateTime(user.created_at)}"),
            ) {
                if (page.atLeast("admin") && !user.erasure_pending) {
                    OutlinedButton(
                        enabled = !page.busy,
                        modifier = Modifier.semantics {
                            contentDescription = "${if (user.is_active) "Deactivate" else "Reactivate"} ${user.email}"
                        },
                        onClick = {
                            val active = !user.is_active
                            page.act("Update failed.") {
                                val what = "${if (active) "reactivate" else "deactivate"} the account of ${user.email}"
                                page.stepUp.confirm("destructive", user.id, what) {
                                    page.api.updateUser(user.id, AdminUserUpdate(active), it)
                                } ?: return@act
                                page.say(if (active) "Account reactivated" else "Account deactivated")
                                reload()
                            }
                        },
                    ) { Text(if (user.is_active) "Deactivate" else "Reactivate") }
                }
                if (canErase && !user.erasure_pending) {
                    Button(
                        onClick = { erasing = user },
                        enabled = !page.busy,
                        colors = dangerColors(),
                        modifier = Modifier.semantics { contentDescription = "Erase account of ${user.email}" },
                    ) { Text("Erase account") }
                }
            }
        }
    }
    erasing?.let { user ->
        EraseDialog(page, user, { erasing = null }, reload) {
            erasing = null
            erased = it
            reload()
        }
    }
    erased?.let { done ->
        ResultDialog("Deletion accepted", { erased = null }) {
            Text("Request ${done.request_id}")
            if (done.ownerless_families.isNotEmpty()) {
                Text("Families without an owner: ${done.ownerless_families.joinToString()}")
            }
        }
    }
}

@Composable
private fun EraseDialog(
    page: PageScope,
    user: AdminUserOut,
    onDismiss: () -> Unit,
    onRefused: () -> Unit,
    onDone: (AdminEraseOut) -> Unit,
) {
    var reason by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    ActionDialog(
        page, "Erase account", "Erase account", onDismiss, destructive = true, error = error,
        enabled = reason.isNotBlank() && reason.length <= 500,
        onConfirm = {
            error = null
            val body = AdminEraseRequest(reason.trim())
            page.act("Erasure failed.", { error = it; onRefused() }) {
                // Erasure has its own confirmation, never a deactivation one.
                val done = page.stepUp.confirm("patient_erase", user.id, "delete the account of ${user.email}") {
                    page.api.eraseUser(user.id, body, it)
                } ?: return@act
                onDone(done)
            }
        },
    ) {
        Text(
            "Erase the login for ${user.email} and families where it is the only login. Records in shared " +
                "families stay with those families. Access ends immediately; deletion finishes in the background. " +
                "This cannot be undone.",
        )
        DossierTextField(reason, "Reason", { reason = it }, enabled = !page.busy, isError = reason.length > 500)
        MutedText("Required for the audit log, up to 500 characters. Use a case reference; omit personal or health details.")
    }
}

/** Families whose logins have no owner among them, and the one way out: make a member the owner. Draws
 *  nothing while every family has one. TWIN: admin/src/components/OwnerlessFamilies.tsx. */
@Composable
private fun OwnerlessFamilies(page: PageScope, changes: Int) {
    var offset by remember { mutableIntStateOf(0) }
    val load = rememberLoad(offset to changes) { page.api.ownerlessFamilies(FAMILIES, offset) }
    WriteError(load.error?.let { "Couldn't check for families without an owner. $it" })
    val families = load.data ?: return
    if (families.isEmpty() && offset == 0) return
    SectionCard("Families without an owner") {
        MutedText(
            "Nobody in these families can manage them. Make one of their members the owner. You get no access to " +
                "their records. The change is recorded in the audit log, the new owner has to sign in again, and " +
                "the family is told by email if this server sends email.",
        )
        Text(
            "First ask the new owner to open the app on their phone while it is online. Signing them out deletes " +
                "entries their phone has not sent yet.",
        )
    }
    families.forEach { family ->
        ListCard("Family ${family.family_id}", family.members, "No members.") { member ->
            Item(
                member.display_name,
                listOf(member.role to Tone.MUTED),
                listOf(member.email, member.blocker?.let { BLOCKERS.name(it) }),
            ) {
                if (member.blocker == null) {
                    OutlinedButton(
                        enabled = !page.busy,
                        modifier = Modifier.semantics { contentDescription = "Make ${member.display_name} the owner" },
                        onClick = {
                            page.act("Update failed.", { page.say(it); load.reload() }) {
                                val what = "make ${member.display_name} (${member.email}) the owner of family ${family.family_id}"
                                page.stepUp.confirm("destructive", member.membership_id, what) {
                                    page.api.assignOwner(family.family_id, member.membership_id, it)
                                } ?: return@act
                                page.say("${member.display_name} is now the owner")
                                load.reload()
                            }
                        },
                    ) { Text("Make owner") }
                }
            }
        }
    }
    val next = (offset + FAMILIES).takeIf { families.size == FAMILIES }
    Pager(offset, FAMILIES, next, "Previous families", "Next families") { offset = it }
}

/** TWIN: admin/src/pages/ErasuresPage.tsx. */
@Composable
internal fun ErasuresPage(page: PageScope) =
    PageBody("Requests and side effects that stopped after repeated failures. Fix the cause, then retry.") {
        val load = rememberLoad { page.api.erasures() }
        Loaded(load, "Couldn't load erasures.") { rows ->
            ListCard(null, rows, "No stuck erasures") { row ->
                Item(
                    row.scope,
                    listOfNotNull(row.kind?.let { it.replace('_', ' ') to Tone.MUTED }, row.status to Tone.CLAY),
                    listOf(
                        row.id,
                        "Request ${row.request_id}".takeIf { row.kind != null },
                        "${row.attempts} attempts · Accepted ${formatDateTime(row.accepted_at)}",
                        row.last_error,
                    ),
                ) {
                    OutlinedButton(
                        enabled = !page.busy,
                        onClick = {
                            page.act("Retry failed.") {
                                page.stepUp.confirm("destructive", row.id, "retry this erasure") {
                                    page.api.retryErasure(row.id, it)
                                } ?: return@act
                                page.say("Retry queued")
                                load.reload()
                            }
                        },
                    ) { Text("Retry") }
                }
            }
        }
    }
