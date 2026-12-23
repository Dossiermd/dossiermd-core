package com.dossiermd.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import com.dossiermd.data.Session

/** True while a page's first-run setup prompt should be offered: the caller can edit and the
 *  onboarding step is unstarted. Screens whose empty state is a single [BlurredPreview] can pass
 *  [PageSetup] directly (it degrades to the plain empty state when inactive); screens with a
 *  richer empty layout gate rendering [PageSetup] on this so the prompt appears only for fresh
 *  accounts, leaving their existing empty state for everyone else. */
fun onboardingActive(session: Session, pageKey: String): Boolean =
    session.canEdit && session.onboarding[pageKey] == null

/**
 * First-run per-page setup prompt — the Android twin of the web `PageSetup`. Built ON TOP of
 * the shared [BlurredPreview] (one concept, one component): a blurred sample of the filled
 * screen sits behind a focused card with a title, a one-line description, a PRIMARY action that
 * opens the page's EXISTING add/goal dialog, and a "Skip for now" secondary.
 *
 * The caller renders this ONLY in a page's empty state (no real data yet). The onboarding
 * affordances (primary + skip) appear only while the step is unstarted ([Session.onboarding]
 * has no entry for [pageKey]) AND the caller can edit. Otherwise — skipped, done, or a read-only
 * viewer — it is the plain canonical [EmptyState] with [emptyDescription] (else [description]),
 * never a second blurred preview: skipping must dismiss the overlay, not swap it for its twin.
 * [onSkip] should mark the step "skipped"; the caller marks it "done" when the primary flow
 * creates the first item (in the add dialog's onSaved). Non-blocking + skippable throughout;
 * TalkBack only sees the prompt (the blurred layer is cleared from the semantics tree by
 * [BlurredPreview]).
 */
@Composable
fun PageSetup(
    session: Session,
    pageKey: String,
    title: String,
    description: String,
    primaryLabel: String,
    onPrimary: () -> Unit,
    onSkip: () -> Unit,
    icon: ImageVector? = null,
    sample: SampleKind = SampleKind.LIST,
    emptyDescription: String? = null,
    primaryEnabled: Boolean = true,
) {
    val active = canEdit(session) && session.onboarding[pageKey] == null
    if (!active) {
        EmptyState(icon ?: Icons.Outlined.Inbox, title, emptyDescription ?: description)
        return
    }
    BlurredPreview(
        title = title,
        description = description,
        sample = sample,
        icon = icon,
        action = {
            Button(onClick = onPrimary, enabled = primaryEnabled, modifier = Modifier.fillMaxWidth()) { Text(primaryLabel) }
            TextButton(onClick = onSkip, modifier = Modifier.fillMaxWidth()) { Text("Skip for now") }
        },
    )
}
