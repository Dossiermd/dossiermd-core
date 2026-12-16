package com.dossiermd.ui.onboarding

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.dossiermd.ui.EmailInSettings
import com.dossiermd.ui.MutedText

// TWIN: web/src/components/onboarding/EmailInStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.

const val EMAIL_IN_UNAVAILABLE = "Email-in is not available on this account."

/** Email-in is offered to people who can edit; a viewer gets the plain sentence instead. */
internal fun emailInAvailable(canEdit: Boolean): Boolean = canEdit

/** "Set up your email address": the Settings card, inline (no help or Inbox links: the step
 *  cannot navigate), plus Done. The card's own switched-off state covers the feature flag. */
@Composable
internal fun EmailInStep(scope: FollowUpScope) {
    if (emailInAvailable(scope.session.canEdit)) {
        EmailInSettings(scope.vm.repo, scope.session, onOpenHelp = null)
    } else {
        MutedText(EMAIL_IN_UNAVAILABLE)
    }
    Button(onClick = scope.onDone, modifier = Modifier.fillMaxWidth()) { Text("Done") }
}
