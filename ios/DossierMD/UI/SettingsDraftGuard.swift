import SwiftUI

// Twins: web components/settings/SettingsDraftGuard.tsx ↔ Android ui/SettingsDraftGuard.kt.
// Memory-only; the mounted Settings owner clears it on retirement.
// The shell and Settings share this guard for voluntary exits; forced session retirement never waits.
@MainActor final class SettingsDraftGuard: ObservableObject {
    @Published var dirty = false
    @Published var changedElsewhere = false
    @Published private(set) var pending: (() -> Void)?
    func requestLeave(_ action: @escaping () -> Void) { if dirty { pending = action } else { action() } }
    func stay() { pending = nil }
    func clear() { dirty = false; changedElsewhere = false; pending = nil }
    func discardAndLeave() { let action = pending; clear(); action?() }
}

struct SettingsDraftPrompt: View {
    @ObservedObject var guardState: SettingsDraftGuard
    var body: some View {
        Color.clear.frame(width: 0, height: 0)
            .alert("Unsaved changes", isPresented: Binding(get: { guardState.pending != nil }, set: { if !$0 { guardState.stay() } })) {
                Button("Keep editing", role: .cancel) { guardState.stay() }
                Button("Discard changes", role: .destructive) { guardState.discardAndLeave() }
            } message: { Text("Leave Settings and discard your changes?") }
    }
}
