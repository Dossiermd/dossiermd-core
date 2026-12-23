package com.dossiermd.operator

import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.input.KeyboardType
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import java.io.IOException

internal const val PASSWORD_CHANGED = "Password changed. Sign in with your new password."
internal const val PASSWORD_UNCONFIRMED =
    "We couldn't confirm the change. If you are signed out, try your new password first."

/** TWIN: admin/src/pages/AccountPage.tsx. A phone shows passkeys and phones and never changes them (ADR-0084). */
@Composable
internal fun AccountPage(page: PageScope) = PageBody(page.account.email) {
    PasswordCard(page)
    Loaded(rememberLoad { page.api.passkeys() }, "Couldn't load your passkeys and phones.") { all ->
        Credentials("Passkeys", all.filter { it.kind == "passkey" }, "No passkeys.")
        Credentials("Your phones", all.filter { it.kind == "phone" }, "No phones.")
        MutedText("Add or remove a passkey or a phone in the web console, where a passkey confirms it.")
    }
}

@Composable
private fun Credentials(title: String, rows: List<AdminPasskeyOut>, empty: String) = ListCard(title, rows, empty) {
    val used = it.last_used_at?.let { at -> "last used ${formatDateTime(at)}" } ?: "not used yet"
    Item(it.label, details = listOf("Added ${formatDateTime(it.created_at)} · $used"))
}

@Composable
private fun PasswordCard(page: PageScope) = SectionCard("Password") {
    var current by remember { mutableStateOf("") }
    var next by remember { mutableStateOf("") }
    var again by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }

    @Composable
    fun entry(value: String, label: String, onChange: (String) -> Unit) = DossierTextField(
        value, label, onChange, password = true, enabled = !page.busy, keyboardType = KeyboardType.Password,
    )

    MutedText("Changing your password signs you out on every device, this one included.")
    entry(current, "Current password") { current = it }
    entry(next, "New password") { next = it }
    entry(again, "New password again") { again = it }
    MutedText("Use 12 to 256 characters. Avoid common passwords and your name or email.")
    WriteError(error)
    Button(
        enabled = !page.busy && current.isNotEmpty() && next.length in 12..256 && again.isNotEmpty(),
        onClick = {
            error = "The new passwords don't match.".takeIf { next != again }
            if (error == null) {
                val body = AdminPasswordChangeRequest(current, next)
                page.act("Couldn't change the password.", { error = it }) {
                    page.stepUp.confirm("own_password", page.account.id, "change your password") { receipt ->
                        try {
                            page.api.changePassword(body, receipt)
                        } catch (e: IOException) {
                            throw PhoneException(PASSWORD_UNCONFIRMED)
                        }
                    } ?: return@act
                    // The server ended this session too.
                    page.lock(PASSWORD_CHANGED)
                }
            }
        },
    ) { Text(if (page.busy) "Changing…" else "Change password") }
}
