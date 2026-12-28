import SwiftUI

// The SwiftUI halves of the background malware scan: the scan tag, the
// polling loop and the gated-control modifier. Port of the composable parts of android
// ui/FileScanGate.kt (`ScanPolling`, `Modifier.scanGated`) and the tag Android draws with its
// canonical `StatusTag`. The decisions themselves live in the Foundation-only FileScanGate.swift.

/// The scan tag on a document row, the document detail and a collection row: "Checking file…" /
/// "Removed", nothing for a servable file. Reuses the shared `Pill` (one tag component), with
/// foreground text on the tone tint like `BetaBadge`, never tone-on-tint (AA).
struct ScanStatusTag: View {
    let status: String?
    /// False for a metadata-only archive import: "Original not included", whatever the status.
    var fileAvailable: Bool = true

    var body: some View {
        if let label = scanStatusLabel(status, fileAvailable: fileAvailable) {
            Pill(
                text: label,
                tone: scanTagTone(label),
                foreground: Color.brandForeground
            )
            .accessibilityLabel(label)
        }
    }
}

extension View {
    /// Re-load on [scanPollDelayMs] while [anyPending]; stops when the cadence returns nil. The clock
    /// runs from the moment something is first pending and resets once nothing is (the task restarts
    /// on the key). Twin of Android `ScanPolling`. [scope] names what [reload] reads (the person, the
    /// document, the filters): the task holds the closure it started with, so a new scope restarts
    /// it rather than polling the old one (Android reads the latest closure via rememberUpdatedState).
    @MainActor
    func scanPolling(
        _ anyPending: Bool,
        scope: String,
        _ reload: @escaping @MainActor () async -> Void
    ) -> some View {
        task(id: "\(anyPending)|\(scope)") {
            guard anyPending else { return }
            var clock = ScanPollClock()
            while let wait = clock.next() {
                do { try await Task.sleep(nanoseconds: UInt64(wait) * 1_000_000) } catch { return }
                await reload()
            }
        }
    }

    /// Disabled-while-checking controls state their reason to VoiceOver too. Twin of Android
    /// `Modifier.scanGated` (stateDescription = SCAN_PENDING_HINT while CHECKING, or while LOCAL on a
    /// control that is disabled for it — Download, Share; pass `localEnabled: true` for Open).
    func scanGated(_ gate: ScanGate, localEnabled: Bool = false) -> some View {
        accessibilityHint(gate == .CHECKING || (gate == .LOCAL && !localEnabled) ? SCAN_PENDING_HINT : "")
    }
}

/// One silent poll read: a newer answer replaces the shown one, while a failed or cancelled read
/// keeps it. A poll must not re-key the screen's `loadTask`: that resets to `.loading` and the
/// list would flash back to its spinner every 5 s. A read cancelled by a new `scanPolling` scope
/// settles as nil and writes nothing. So does one asked for before the open lists were read again
/// for a private key: it lacks the private entries they now hold.
@MainActor
func scanRefresh<T>(_ state: Binding<LoadState<T>>, _ read: @escaping () async throws -> T) async {
    let rereads = PrivateOmitted.shared.rereads
    if case .loaded(let value)? = await LoadState<T>.bounded(read), !Task.isCancelled,
       PrivateOmitted.shared.rereads == rereads {
        state.wrappedValue = .loaded(value)
    }
}

@MainActor
func scanRefresh<T>(_ state: Binding<LoadState<T>>, session: Session, flags: [String],
                    currentSession: @escaping () -> Session?, _ read: @escaping @MainActor () async throws -> T) async {
    guard session.permitsCurrentRead(flags, currentSession: currentSession) else { return }
    let rereads = PrivateOmitted.shared.rereads
    if case .loaded(let value)? = await LoadState<T>.bounded({
        try await MainActor.run { try session.assertCurrentRead(flags, currentSession: currentSession) }
        return try await read()
    }), session.permitsCurrentRead(flags, currentSession: currentSession),
       PrivateOmitted.shared.rereads == rereads {
        state.wrappedValue = .loaded(value)
    }
}
