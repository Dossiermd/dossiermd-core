package com.dossiermd.operator

import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.theme.Tone

private val ROLES = listOf("support", "admin", "super_admin").map { it to it.replace('_', ' ') }

/** TWIN: `RESET_DONE` in admin/src/pages/AdminsPage.tsx. */
internal const val RESET_DONE = "Passkey reset. Use the CLI enrollment code to add a new passkey."

/** What [OperatorsPage] asks about before it does it. */
private class Asked(
    val title: String,
    val body: String,
    val confirm: String,
    val run: suspend () -> Unit,
    val failure: String,
)

/** TWIN: admin/src/pages/AdminsPage.tsx. */
@Composable
internal fun OperatorsPage(page: PageScope) = PageBody("Admin-console accounts (separate from patient logins).") {
    val load = rememberLoad { page.api.admins() }
    var editing by remember { mutableStateOf<AdminAccountOut?>(null) }
    var creating by remember { mutableStateOf(false) }
    var asked by remember { mutableStateOf<Asked?>(null) }

    /** Runs [change] on [admin] once confirmed, then says [done]. */
    suspend fun change(purpose: String, admin: AdminAccountOut, what: String, done: String, change: suspend (String) -> Unit) {
        page.stepUp.confirm(purpose, admin.id, "$what ${admin.email}", change) ?: return
        page.say(done)
        load.reload()
    }

    Button(onClick = { creating = true }, enabled = !page.busy) { Text("New operator") }
    Loaded(load, "Couldn't load operators.") { all ->
        ListCard(null, all, "No operators.") { admin ->
            val self = admin.id == page.account.id
            Item(
                admin.display_name,
                listOfNotNull(
                    admin.role.replace('_', ' ') to Tone.TEAL,
                    if (admin.is_active) "Active" to Tone.SAGE else "Deactivated" to Tone.CLAY,
                    ("You" to Tone.MUTED).takeIf { self },
                ),
                listOf(admin.email, "Last login ${formatDateTime(admin.last_login_at)}"),
            ) {
                @Composable
                fun button(label: String, onClick: () -> Unit) = OutlinedButton(
                    onClick = onClick,
                    enabled = !page.busy,
                    modifier = Modifier.semantics { contentDescription = "$label ${admin.email}" },
                ) { Text(label) }

                button("Edit") { editing = admin }
                if (!self) {
                    button(if (admin.is_active) "Deactivate" else "Activate") {
                        page.act("Update failed.") {
                            val verb = if (admin.is_active) "deactivate" else "activate"
                            change("operator_manage", admin, verb, "${admin.email} is now ${verb}d") {
                                page.api.updateAdmin(admin.id, AdminAccountUpdate(is_active = !admin.is_active), it)
                            }
                        }
                    }
                    button("Reset passkey") {
                        asked = Asked(
                            "Reset the passkey?",
                            "This removes the passkeys and phones of ${admin.email}. They are signed out everywhere.",
                            "Reset passkey",
                            {
                                change("operator_factor_reset", admin, "reset the passkey of", RESET_DONE) {
                                    page.api.resetAdminFactor(admin.id, it)
                                }
                            },
                            "Reset failed.",
                        )
                    }
                    button("Remove") {
                        asked = Asked(
                            "Remove this operator?",
                            "${admin.email} can't sign in to the console any more.",
                            "Remove",
                            {
                                change("operator_manage", admin, "remove", "Removed ${admin.email}") {
                                    page.api.deleteAdmin(admin.id, it)
                                }
                            },
                            "Delete failed.",
                        )
                    }
                }
            }
        }
    }
    asked?.let { ask ->
        ConfirmDialog(
            ask.title, ask.body, ask.confirm, destructive = true, onDismiss = { asked = null },
            onConfirm = { asked = null; page.act(ask.failure, change = ask.run) },
        )
    }
    if (creating || editing != null) {
        OperatorDialog(page, editing, { creating = false; editing = null }) { load.reload() }
    }
}

/** Makes an operator, or changes [admin]. */
@Composable
private fun OperatorDialog(page: PageScope, admin: AdminAccountOut?, onDismiss: () -> Unit, onDone: () -> Unit) {
    var email by remember { mutableStateOf("") }
    var name by remember { mutableStateOf(admin?.display_name.orEmpty()) }
    var role by remember { mutableStateOf(admin?.role ?: "admin") }
    var password by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    val passwordFits = password.length in 12..256 || (admin != null && password.isEmpty())
    ActionDialog(
        page, if (admin == null) "New operator" else "Edit ${admin.email}", "Save", onDismiss, error = error,
        enabled = passwordFits && name.isNotBlank() && (admin != null || email.isNotBlank()),
        onConfirm = {
            error = null
            val save: suspend (String) -> AdminAccountOut = if (admin == null) {
                val body = AdminAccountCreate(email.trim(), password, name, role)
                ({ page.api.createAdmin(body, it) })
            } else {
                val body = AdminAccountUpdate(
                    // Only what was changed here, so another operator's change since is not undone.
                    display_name = name.takeIf { it != admin.display_name },
                    role = role.takeIf { it != admin.role },
                    password = password.ifEmpty { null },
                )
                ({ page.api.updateAdmin(admin.id, body, it) })
            }
            val what = if (admin == null) "create the operator ${email.trim()}" else "change the operator ${admin.email}"
            page.act("Save failed.", { error = it }) {
                val saved = page.stepUp.confirm("operator_manage", admin?.id ?: "instance", what, save) ?: return@act
                page.say(if (admin == null) "Created operator ${saved.email}" else "Updated ${saved.email}")
                onDone()
                onDismiss()
            }
        },
    ) {
        if (admin == null) DossierTextField(email, "Email", { email = it }, keyboardType = KeyboardType.Email)
        DossierTextField(name, "Display name", { name = it })
        Choice("Role", ROLES, role) { role = it }
        if (admin?.id == page.account.id) {
            MutedText("Change your own password on the Your account page.")
        } else {
            DossierTextField(
                password, if (admin == null) "Password" else "New password (optional)", { password = it },
                password = true, keyboardType = KeyboardType.Password,
            )
            MutedText("Use 12 to 256 characters. Avoid common passwords and the operator's name or email.")
        }
    }
}
