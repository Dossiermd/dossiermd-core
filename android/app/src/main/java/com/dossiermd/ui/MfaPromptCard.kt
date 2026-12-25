package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.Me

// TWIN: web components/home/MfaPromptCard.tsx ↔ iOS Screens/MfaPromptCard.swift.
/** Byte-identical with web/iOS `ONBOARDING_KEYS`; Android has no keys registry (HUBS_ONBOARDING_KEY). */
const val MFA_PROMPT_ONBOARDING_KEY = "mfa_prompt"
const val MFA_PROMPT_TITLE = "Protect your health records"
const val MFA_PROMPT_BODY = "Add a passkey or authenticator app so a stolen password isn't enough."

/** `mfa_enrolled` strictly false: an older server or an old snapshot shows nothing. The sign-in
 *  protection screen is open to every role, so only the demo hides it. */
internal fun showsMfaPrompt(me: Me): Boolean =
    !me.is_demo && me.mfa_enrolled == false && me.onboarding[MFA_PROMPT_ONBOARDING_KEY] == null

@Composable
internal fun MfaPromptCard(me: Me, onSetUp: () -> Unit, onNotNow: () -> Unit) {
    // Best-effort like every onboarding mark: "Not now" holds on screen even if the save failed.
    var dismissed by remember(me.id) { mutableStateOf(false) }
    if (dismissed || !showsMfaPrompt(me)) return
    SectionCard(MFA_PROMPT_TITLE) {
        MutedText(MFA_PROMPT_BODY)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = onSetUp) { Text("Set up") }
            TextButton(onClick = { dismissed = true; onNotNow() }) { Text("Not now") }
        }
    }
}
