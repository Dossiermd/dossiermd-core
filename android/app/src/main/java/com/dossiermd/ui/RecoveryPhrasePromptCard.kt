package com.dossiermd.ui

import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import com.dossiermd.data.Session

// TWIN: web components/home/RecoveryPhrasePromptCard.tsx ↔ iOS Screens/RecoveryPhrasePromptCard.swift.
const val RECOVERY_PROMPT_TITLE = "Make a new recovery phrase"
const val RECOVERY_PROMPT_BODY =
    "This family has no recovery phrase you can use. If you forget your password and have no other signed-in device, you could lose its records."
const val RECOVERY_PROMPT_ACTION = "Make a phrase"

/** For an owner of a family whose phrase nobody holds. No "Not now": the server drops the family
 *  from the list as soon as an owner makes a phrase. */
@Composable
internal fun RecoveryPhrasePromptCard(session: Session, onOpenSecurity: () -> Unit) {
    if (session.activeFamilyId !in session.me.recovery_phrase_needed.orEmpty()) return
    SectionCard(RECOVERY_PROMPT_TITLE) {
        MutedText(RECOVERY_PROMPT_BODY)
        Button(onClick = onOpenSecurity) { Text(RECOVERY_PROMPT_ACTION) }
    }
}
