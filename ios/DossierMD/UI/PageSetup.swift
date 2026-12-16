import SwiftUI

// Port of android ui/PageSetup.kt.

/// True while a page's first-run setup prompt should be offered: the caller can edit and the
/// onboarding step is unstarted. Screens whose empty state is a single empty state can pass
/// [PageSetup] directly (it degrades to the plain [EmptyState] when inactive); screens with a
/// richer empty layout gate rendering [PageSetup] on this so the prompt appears only for
/// fresh accounts, leaving their existing empty state for everyone else.
func onboardingActive(_ session: Session, _ pageKey: String) -> Bool {
    session.canEdit && session.onboarding[pageKey] == nil
}

/// First-run per-page setup prompt — the iOS twin of the web/Android `PageSetup`. Built ON
/// TOP of the shared [BlurredPreview] (one concept, one component): a blurred sample of the
/// filled screen sits behind a focused card with a title, a one-line description, a PRIMARY
/// action that opens the page's EXISTING add/goal dialog, and a "Skip for now" secondary.
///
/// The caller renders this ONLY in a page's empty state (no real data yet). The onboarding
/// affordances (primary + skip) appear only while the step is unstarted (`Session.onboarding`
/// has no entry for [pageKey]) AND the caller can edit; otherwise it degrades to the compact
/// canonical [EmptyState] — no blurred sample, so after "Skip for now" (or for a read-only
/// viewer) the page never shows a second overlay repeating the first. Pass [emptyDescription]
/// for that state: the prompt's own description talks about "the preview behind this".
/// [onSkip] should mark the step "skipped"; the caller marks it "done" when the primary flow
/// creates the first item (in the add dialog's onSaved). Non-blocking + skippable throughout;
/// VoiceOver only sees the prompt (the blurred layer is hidden from accessibility by
/// [BlurredPreview]).
struct PageSetup: View {
    let session: Session
    let pageKey: String
    let title: String
    let description: String
    let primaryLabel: String
    let onPrimary: () -> Void
    let onSkip: () -> Void
    /// SF Symbol name.
    var icon: String? = nil
    var sample: SampleKind = .LIST
    /// The plain empty state's hint once the prompt is gone; nil = [description].
    var emptyDescription: String? = nil

    var body: some View {
        let active = canEdit(session) && session.onboarding[pageKey] == nil
        if active {
            BlurredPreview(title: title, description: description, sample: sample, icon: icon) {
                VStack(spacing: 4) {
                    Button(action: onPrimary) {
                        Text(primaryLabel)
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    Button("Skip for now", action: onSkip)
                        .buttonStyle(.plain)
                        .font(.subheadline)
                        .foregroundStyle(Color.brandPrimary)
                }
            }
        } else {
            EmptyState(icon: icon ?? "tray", title: title, description: emptyDescription ?? description)
        }
    }
}
