import SwiftUI

// Share a hub with a clinician: a stateless preset adapter into the ONE
// DoctorSharingFlow — hub-only scope, the hub's person, and the window the hub shows (nil = its own
// default). The flow resolves the hub and its share-preview drop list under the CURRENT session's
// family, owns the review/hold, recipient, protection and result, and never mints while the native
// renderer hold is in force. The family is `session.activeFamilyId`; there is no separate family
// argument. TWIN: android ui/HubShare.kt, web HubShareDialog → ReportShareDialog.
struct HubShareDialog: View {
    let repo: DossierMDRepository
    let session: Session
    let hub: HubOut
    let window: TimeRangeSel
    let onDismiss: () -> Void

    var body: some View {
        DoctorSharingFlow(repo: repo, session: session, preset: hubDoctorSharingPreset(hub: hub, window: window),
                          onDismiss: onDismiss)
    }
}

/// The hub share's Create action key for its per-action wait (used by DoctorSharingFlow).
/// Twin: Android `HUB_SHARE_ACTION`.
let HUB_SHARE_ACTION = "hub-share"
