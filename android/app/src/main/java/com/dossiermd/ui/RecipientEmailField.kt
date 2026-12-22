package com.dossiermd.ui

import com.dossiermd.data.careProviderHistory
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository

/**
 * The ONE recipient-email input for share/report links — a free-text email field that also
 * suggests the family's saved care-team contacts (providers with an email on file). Type an
 * address to use it directly, or tap a suggestion (searchable by the doctor's name too). One
 * concept, one component — reused by the document ShareLinkDialog, the member ReportLinkDialog and
 * the report ScheduleDialog. Optional [error] (shown under the field and announced as its
 * error), [onSubmit] (the keyboard's action — callers pass the SAME function their button runs),
 * [focusRequester] and [enabled]; the defaults keep every older caller unchanged.
 * TWIN: web components/RecipientEmailField.tsx ↔ iOS UI/RecipientEmailField.swift.
 */
@Composable
fun RecipientEmailField(
    repo: DossierMDRepository,
    familyId: String,
    value: String,
    label: String = "Email to (optional)",
    onReadFailure: (Throwable) -> Unit = {},
    enabled: Boolean = true,
    error: String? = null,
    focusRequester: FocusRequester? = null,
    onSubmit: (() -> Unit)? = null,
    onChange: (String) -> Unit,
) {
    val providers by load(familyId) {
        documentsOwnedRequest(onReadFailure) { repo.api.careProviderHistory(familyId).items }
    }
    // Read-safe: address suggestions; typing one always works.
    val withEmail = providers?.getOrNull().orEmpty().filter { !it.email.isNullOrBlank() }
    val q = value.trim().lowercase()
    // Once the field already equals one of the suggestions exactly, the list is just noise.
    val chosen = withEmail.any { it.email.equals(value.trim(), ignoreCase = true) }
    // Filter on email OR name so typing a doctor's name surfaces their address.
    val suggestions = withEmail.filter {
        q.isEmpty() ||
            (it.email ?: "").lowercase().contains(q) ||
            it.name.lowercase().contains(q)
    }

    val errorText = error
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        OutlinedTextField(
            value = value,
            onValueChange = onChange,
            enabled = enabled,
            label = { Text(label) },
            singleLine = true,
            isError = error != null,
            supportingText = error?.let { { Text(it) } },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email,
                imeAction = if (onSubmit != null) ImeAction.Done else ImeAction.Default),
            keyboardActions = if (onSubmit != null) KeyboardActions(onDone = { onSubmit() }) else KeyboardActions.Default,
            modifier = Modifier.fillMaxWidth()
                .then(if (focusRequester != null) Modifier.focusRequester(focusRequester) else Modifier)
                .then(if (errorText != null) Modifier.semantics { this.error(errorText) } else Modifier),
        )
        if (enabled && suggestions.isNotEmpty() && !chosen) {
            MutedText("From your care team — tap to use")
            suggestions.take(6).forEach { p ->
                val em = p.email ?: return@forEach
                RowItem(
                    title = em,
                    subtitle = listOfNotNull(p.name, p.specialty).joinToString(" · "),
                    onClick = { onChange(em) },
                )
            }
        }
    }
}
