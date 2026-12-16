import SwiftUI

// Twin: Android ui/PlanLimitsScreen.kt; an account route without a hideable flag.
struct PlanLimitsScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    var onOpenSupport: (() -> Void)? = nil
    @StateObject private var planRead = PlanRead()
    @ObservedObject private var offline = OfflineState.shared
    @State private var refresh = 0

    var body: some View {
        let owner = planReadOwner(vm.repo, session)
        let usage = scopedRead(planRead.usage, readScope: planRead.owner, owner: owner)
        ScreenColumn("Plan & limits") {
            PlanSummaryCard(usage: usage, onRetry: { refresh += 1 }, onOpenSupport: onOpenSupport, planRead: planRead)
        }
        .task(id: "\(owner)|\(refresh)|\(offline.recoveryVersion)") {
            await planRead.refresh(vm.repo, session)
        }
    }
}
