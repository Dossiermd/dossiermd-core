import SwiftUI

// TWIN: web/src/components/onboarding/EmailInStep.tsx ↔ Android ui/onboarding/EmailInStep.kt.

let EMAIL_IN_UNAVAILABLE = "Email-in is not available on this account."

/// Email-in is offered to people who can edit; a viewer gets the plain sentence instead.
func emailInAvailable(_ canEdit: Bool) -> Bool { canEdit }

/// "Set up your email address": the Settings card, inline (no help or Inbox links: the step
/// cannot navigate), plus Done. The card's own switched-off state covers the feature flag.
struct EmailInStep: View {
    let scope: FollowUpScope

    var body: some View {
        if emailInAvailable(scope.session.canEdit) {
            EmailInSettings(repo: scope.vm.repo, session: scope.session, onOpenHelp: nil)
        } else {
            MutedText(EMAIL_IN_UNAVAILABLE)
        }
        Button { scope.onDone() } label: {
            Text("Done").frame(maxWidth: .infinity)
        }
        .buttonStyle(.borderedProminent)
    }
}
