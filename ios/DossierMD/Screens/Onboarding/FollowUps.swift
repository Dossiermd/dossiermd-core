import SwiftUI

// TWIN: web/src/components/onboarding/ (one file per step) ↔ Android ui/onboarding/FollowUps.kt.
//
// The follow-up steps the goal gate can add. One registry, one file per step: a step's file holds
// its whole form, so adding a step never touches the wizard shell.

/// A follow-up step's ONE retained keyed write, owned by the wizard (not the step) so an unconfirmed
/// save survives the sheet being left and reopened and the wizard can ask before leaving it.
/// TWIN: Android `FollowUpScope.write` (a `FormWriteState` held by `GettingStartedCard`).
final class FollowUpWrite: ObservableObject {
    @Published var submit = CreateSubmit()
}

/// What a follow-up step gets from the wizard. Follow-up steps write to the user's own profile only.
struct FollowUpScope {
    let familyId: String
    /// The signed-in user's own member id.
    let selfId: String
    /// The step saved: the wizard moves on.
    let onDone: () -> Void
    /// Report unsaved typed input (true) or a pristine form (false), for the discard guard.
    let markDirty: (Bool) -> Void
    /// Add something saved to the closing recap.
    let addRecap: (RecapItem) -> Void
    /// The app's view model (its repository, health sync and upload path) and the live session.
    /// TWIN: Android `FollowUpScope.vm`/`session`.
    let vm: MainViewModel
    let session: Session
    /// The step's retained keyed write (medication, lab, relatives and invite); nil for a step that
    /// writes through its own surface.
    var write: FollowUpWrite? = nil
}

struct FollowUpDef {
    let title: String
    let description: String
    let content: (FollowUpScope) -> AnyView
}

/// The step for a `FollowUpKey` value. An unknown key is a programming error: `followUpKeys` only
/// ever returns the keys below.
func followUpDef(_ key: String) -> FollowUpDef {
    switch key {
    case FollowUpKey.medication:
        return FollowUpDef(title: "Add a medication", description: "Add its name and how often you take it.") { AnyView(MedicationStep(scope: $0)) }
    case FollowUpKey.lab:
        return FollowUpDef(title: "Add a lab result", description: "Type in one result from a recent test. You can add the full report later.") { AnyView(LabStep(scope: $0)) }
    case FollowUpKey.relatives:
        return FollowUpDef(title: "Add your close relatives", description: "Parents and siblings help show health patterns that run in a family.") { AnyView(RelativesStep(scope: $0)) }
    case FollowUpKey.invite:
        return FollowUpDef(title: "Invite someone to join", description: "Give a partner or relative their own login to this space.") { AnyView(InviteStep(scope: $0)) }
    case FollowUpKey.moreDocuments:
        return FollowUpDef(title: "Upload more documents", description: "Letters, results and scans stay together, encrypted before they're stored.") { AnyView(MoreDocumentsStep(scope: $0)) }
    case FollowUpKey.emailIn:
        return FollowUpDef(title: "Set up your email-in address", description: "Forward letters and results to a private address and they arrive in your inbox here.") { AnyView(EmailInStep(scope: $0)) }
    case FollowUpKey.device:
        return FollowUpDef(title: "Connect a device", description: "Bring in readings from a watch, a scale or a health app.") { AnyView(DeviceStep(scope: $0)) }
    case FollowUpKey.targets:
        return FollowUpDef(title: "Set your targets", description: "Pick daily goals for steps, sleep, calories and weight. All optional.") { AnyView(TargetsStep(scope: $0)) }
    default:
        preconditionFailure("Unknown follow-up step: \(key)")
    }
}
